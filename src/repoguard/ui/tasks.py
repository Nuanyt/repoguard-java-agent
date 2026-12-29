"""P2 通用任务管理：eval 与 index 页面后台任务。

安全边界：
- 仅按白名单字段构造固定 CLI 参数，``shell=False``，不接受用户自定义命令/环境变量；
- 任务 ID、状态、时间与输出目录保存在 ``.repoguard/tasks/<id>/``，日志/结果均限制在该目录；
- eval 的 ``test`` split 必须显式确认；live agent 需通过配置就绪预检；
- index 结果只返回统计与相对路径，不返回源码全文或敏感配置值；任务日志读取时脱敏。
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from fastapi import Body, FastAPI, Path as PathParam, Query, Request
from fastapi.responses import JSONResponse, Response

from ..api.app import ApiError
from ..api.config import ApiSettings
from .logging import append_ui_log, sanitize_ui_log_line
from .paths import project_runtime_root

TASKS_DIR_NAME = "tasks"
TASK_ID_RE = re.compile(r"^(?:eval|index)-[0-9a-f]{12}$")
TERMINAL_TASK_STATUSES = ("succeeded", "failed", "cancelled")
_DEFAULT_DATASET = "eval/cases_v1.jsonl"
_SPLITS = ("dev", "val", "test")
_EVAL_MODES = ("rules", "agent")
_AGENT_BACKENDS = ("offline", "live")
_MAX_LOG_TAIL = 500


class TaskError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 422,
        details: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(value: Any, field_name: str, *, max_length: int = 4096) -> str:
    if not isinstance(value, str):
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为字符串")
    cleaned = value.strip()
    if not cleaned:
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 不能为空")
    if len(cleaned) > max_length:
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 过长")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 不能包含控制字符")
    return cleaned


def _parse_bool(value: Any, field_name: str, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off", ""):
            return False
    raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为布尔值")


def _parse_optional_int(value: Any, field_name: str, *, minimum: int = 1, maximum: int = 1000) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为整数") from exc
    if isinstance(value, float) and not value.is_integer():
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为整数")
    if number < minimum or number > maximum:
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须在 {minimum}-{maximum} 之间")
    return number


def _parse_optional_float(value: Any, field_name: str) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为非负数")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为非负数") from exc
    if not math.isfinite(number) or number < 0:
        raise TaskError("INVALID_TASK_PARAM", f"{field_name} 必须为有限非负数")
    return number


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + f".{os.getpid()}.tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass


def _wait_process(process: Any, timeout: float) -> bool:
    wait = getattr(process, "wait", None)
    if callable(wait):
        try:
            wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False
        except TypeError:
            pass
        except Exception:  # noqa: BLE001
            pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        poll = getattr(process, "poll", None)
        if callable(poll):
            try:
                if poll() is not None:
                    return True
            except Exception:  # noqa: BLE001
                return True
        time.sleep(0.05)
    return False


def _kill_tree(pid: int | None, process: Any | None = None) -> None:
    if pid is not None and pid > 0:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    shell=False,
                    check=False,
                    capture_output=True,
                    timeout=5.0,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            import signal

            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
    if process is not None:
        kill = getattr(process, "kill", None)
        if callable(kill):
            try:
                kill()
            except Exception:  # noqa: BLE001
                pass


def _summary_from_eval_report(report: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    metadata = report.get("metadata") if isinstance(report.get("metadata"), Mapping) else {}
    data_summary = report.get("data_summary") if isinstance(report.get("data_summary"), Mapping) else {}
    cost = report.get("cost") if isinstance(report.get("cost"), Mapping) else {}
    diagnostics = report.get("diagnostics") if isinstance(report.get("diagnostics"), Mapping) else {}
    latency = report.get("latency") if isinstance(report.get("latency"), Mapping) else {}
    scopes = report.get("scopes") if isinstance(report.get("scopes"), Mapping) else {}
    real_scope = scopes.get("real_only") if isinstance(scopes.get("real_only"), Mapping) else {}
    scope_summary = real_scope.get("summary") if isinstance(real_scope.get("summary"), Mapping) else {}
    cases_raw = report.get("cases") if isinstance(report.get("cases"), list) else []
    failed_in_cases = 0
    skipped_in_cases = 0
    for item in cases_raw:
        if not isinstance(item, Mapping):
            continue
        status = str(item.get("status") or "").lower()
        if item.get("skipped") or status in ("skipped", "budget_exceeded", "budget_skipped"):
            skipped_in_cases += 1
        elif item.get("harness_failed") or status in ("failed", "timeout", "error"):
            failed_in_cases += 1
        elif isinstance(item.get("failure_reason"), str) and item.get("failure_reason"):
            reason = item.get("failure_reason").lower()
            if "skip" in reason or "budget" in reason:
                skipped_in_cases += 1
    failed_cases = int(scope_summary.get("failed_cases") or 0)
    if failed_cases < failed_in_cases:
        failed_cases = failed_in_cases
    mode = str(metadata.get("mode") or params.get("mode") or "rules")
    prediction_source = str(metadata.get("prediction_source") or "")
    agent_backend = str(params.get("agent_backend") or "offline")
    is_live = prediction_source == "agent_live" or (mode == "agent" and agent_backend == "live")
    is_stub = not is_live
    model_meta = metadata.get("model") if isinstance(metadata.get("model"), Mapping) else {}
    selected = {
        key: scope_summary.get(key)
        for key in (
            "tp",
            "fp",
            "fn",
            "precision",
            "recall",
            "f1",
            "severe_recall",
            "negative_trigger_rate",
            "failed_cases",
            "case_count",
            "invalid_predictions",
        )
        if key in scope_summary
    }
    split = str(metadata.get("split") or params.get("split") or "")
    dataset_path = str(metadata.get("dataset_path") or params.get("dataset") or "")
    result = {
        "evaluation": {
            "mode": mode,
            "agent_backend": agent_backend,
            "prediction_source": prediction_source or ("rules" if mode == "rules" else "agent_offline_stub"),
            "is_stub": is_stub,
            "is_live": is_live,
            "execution_label": "真实 LLM（live）" if is_live else ("规则基线" if mode == "rules" else "离线 stub（非真实模型）"),
            "split": split,
            "dataset": dataset_path,
            "case_count": int(data_summary.get("case_count") or scope_summary.get("case_count") or 0),
            "positive_cases": int(data_summary.get("positive_cases") or 0),
            "negative_cases": int(data_summary.get("negative_cases") or 0),
            "failed_cases": failed_cases,
            "skipped_cases": skipped_in_cases,
            "total_cost_cny": float(cost.get("total_cost_cny") or 0.0),
            "avg_cost_per_case_cny": cost.get("avg_cost_per_case_cny"),
            "llm_calls": int(cost.get("llm_calls") or 0),
            "token_in": int(cost.get("token_in") or 0),
            "token_out": int(cost.get("token_out") or 0),
            "latency_p50_ms": latency.get("p50_ms"),
            "latency_p95_ms": latency.get("p95_ms"),
            "degraded_runs": int(diagnostics.get("degraded_runs") or 0),
            "schema_valid_rate_final": diagnostics.get("schema_valid_rate_final"),
            "schema_valid_rate_first": diagnostics.get("schema_valid_rate_first"),
            "max_cost_cny": params.get("max_cost_cny"),
            "model": str(model_meta.get("name") or ""),
            "test_holdout": split == "test",
            "test_holdout_note": str(data_summary.get("test_holdout_note") or ""),
            "metrics": selected,
        }
    }
    return result


def _summary_from_index_output(summary: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    counts_raw = summary.get("counts") if isinstance(summary.get("counts"), Mapping) else {}
    stats_raw = summary.get("stats") if isinstance(summary.get("stats"), Mapping) else {}

    def _int(mapping: Mapping[str, Any], key: str) -> int:
        try:
            return int(mapping.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    def _float(mapping: Mapping[str, Any], key: str) -> float:
        try:
            value = float(mapping.get(key) or 0.0)
            return value if math.isfinite(value) else 0.0
        except (TypeError, ValueError):
            return 0.0

    def _paths(key: str) -> list[str]:
        raw = stats_raw.get(key)
        if not isinstance(raw, list):
            return []
        cleaned: list[str] = []
        for item in raw[:200]:
            if isinstance(item, str):
                safe = item.replace("\\", "/")
                if len(safe) <= 512 and "\x00" not in safe:
                    cleaned.append(safe)
        return cleaned

    cache_file = stats_raw.get("cache_file") if isinstance(stats_raw.get("cache_file"), str) else ""
    root = summary.get("root") if isinstance(summary.get("root"), str) else params.get("repo_root", "")
    result = {
        "index": {
            "schema_version": str(summary.get("schema_version") or ""),
            "root": str(root),
            "files": _int(counts_raw, "files"),
            "java": _int(counts_raw, "java"),
            "mybatis_xml": _int(counts_raw, "mybatis-xml"),
            "config": _int(counts_raw, "config"),
            "counts": {
                "files": _int(counts_raw, "files"),
                "java": _int(counts_raw, "java"),
                "mybatis_xml": _int(counts_raw, "mybatis-xml"),
                "config": _int(counts_raw, "config"),
            },
            "reused": _int(stats_raw, "reused_files"),
            "rebuilt": _int(stats_raw, "rebuilt_files"),
            "removed": _int(stats_raw, "removed_files"),
            "failed": _int(stats_raw, "failed_files"),
            "elapsed_ms": round(_float(stats_raw, "elapsed_ms"), 3),
            "cache_file": cache_file.replace("\\", "/"),
            "rebuilt_paths": _paths("rebuilt_paths"),
            "removed_paths": _paths("removed_paths"),
            "force": bool(params.get("force")),
            "changed_only": bool(params.get("changed_only")),
        }
    }
    return result


class TaskManager:
    """管理 eval/index 后台任务、取消、日志和受限结果下载。"""

    def __init__(
        self,
        settings: ApiSettings,
        project_root: str | Path | None = None,
        *,
        settings_provider: Callable[[], Any] | None = None,
        environ_provider: Callable[[], Mapping[str, str]] | None = None,
        environ: Mapping[str, str] | None = None,
        spawn_factory: Callable[..., Any] | None = None,
        cancel_timeout_s: float = 3.0,
    ) -> None:
        self.settings = settings
        self.project_root = Path(project_root) if project_root is not None else Path.cwd()
        self._settings_provider = settings_provider
        self._environ_provider = environ_provider
        self._environ = environ
        self._spawn_factory = spawn_factory
        self.cancel_timeout_s = float(cancel_timeout_s)
        self.tasks_dir = project_runtime_root(self.project_root) / TASKS_DIR_NAME
        self._lock = threading.RLock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._processes: dict[str, Any] = {}
        self._handles: dict[str, list[Any]] = {}
        self._cancelled: set[str] = set()
        self._load_existing()

    # ------------------------------------------------------------------ 基础
    def _current_settings(self) -> Any:
        if self._settings_provider is not None:
            try:
                candidate = self._settings_provider()
                if candidate is not None:
                    return candidate
            except Exception:  # noqa: BLE001
                pass
        return self.settings

    def _child_env(self) -> dict[str, str]:
        base = dict(os.environ if self._environ is None else self._environ)
        if self._environ_provider is not None:
            try:
                extra = self._environ_provider()
                if isinstance(extra, Mapping):
                    for key, value in extra.items():
                        if isinstance(key, str) and isinstance(value, str) and value.strip():
                            base.setdefault(key, value)
            except Exception:  # noqa: BLE001
                pass
        base["PYTHONUTF8"] = "1"
        base["PYTHONIOENCODING"] = "utf-8"
        base["PYTHONUNBUFFERED"] = "1"
        return base

    def _task_dir(self, task_id: str) -> Path:
        if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
            raise TaskError("INVALID_TASK_ID", "任务 ID 非法", status_code=422)
        directory = (self.tasks_dir / task_id).resolve()
        root = self.tasks_dir.resolve()
        try:
            directory.relative_to(root)
        except ValueError as exc:
            raise TaskError("INVALID_TASK_ID", "任务 ID 非法", status_code=422) from exc
        return directory

    def _relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.project_root).as_posix()
        except ValueError:
            return path.as_posix()

    def _persist(self, record: dict[str, Any]) -> None:
        task_id = str(record.get("task_id") or "")
        if not task_id:
            return
        directory = self._task_dir(task_id)
        payload = {key: value for key, value in record.items() if not key.startswith("_")}
        _write_json(directory / "task.json", payload)

    def _load_existing(self) -> None:
        if not self.tasks_dir.is_dir():
            return
        try:
            directories = sorted(self.tasks_dir.iterdir(), key=lambda item: item.name)
        except OSError:
            return
        for directory in directories:
            if not directory.is_dir() or not TASK_ID_RE.match(directory.name):
                continue
            task_file = directory / "task.json"
            if not task_file.is_file():
                continue
            try:
                raw = json.loads(task_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict) or raw.get("task_id") != directory.name:
                continue
            record = {
                "task_id": directory.name,
                "kind": raw.get("kind") if raw.get("kind") in ("eval", "index") else "eval",
                "status": raw.get("status") if raw.get("status") in ("queued", "running", "succeeded", "failed", "cancelled") else "failed",
                "created_at": raw.get("created_at") if isinstance(raw.get("created_at"), str) else _utc_now_iso(),
                "started_at": raw.get("started_at") if isinstance(raw.get("started_at"), str) else None,
                "finished_at": raw.get("finished_at") if isinstance(raw.get("finished_at"), str) else None,
                "output_dir": self._relative(directory),
                "log_path": self._relative(directory / "worker.log"),
                "result_path": raw.get("result_path") if isinstance(raw.get("result_path"), str) else None,
                "markdown_path": raw.get("markdown_path") if isinstance(raw.get("markdown_path"), str) else None,
                "params": raw.get("params") if isinstance(raw.get("params"), dict) else {},
                "result": raw.get("result") if isinstance(raw.get("result"), dict) else None,
                "error": raw.get("error") if isinstance(raw.get("error"), dict) else None,
                "exit_code": raw.get("exit_code") if isinstance(raw.get("exit_code"), int) else None,
                "cancel_requested": bool(raw.get("cancel_requested")),
                "pid": None,
            }
            if record["status"] in ("queued", "running"):
                record["status"] = "failed"
                record["finished_at"] = _utc_now_iso()
                record["error"] = {"code": "TASK_INTERRUPTED", "message": "服务重启导致任务中断"}
                _write_json(directory / "task.json", record)
            self._tasks[directory.name] = record

    def _public_task(self, record: Mapping[str, Any]) -> dict[str, Any]:
        status = str(record.get("status") or "queued")
        started_at = record.get("started_at")
        finished_at = record.get("finished_at")
        elapsed_ms: int | None = None
        if isinstance(started_at, str) and started_at:
            try:
                start_dt = datetime.strptime(started_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                end_dt = (
                    datetime.strptime(finished_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                    if isinstance(finished_at, str) and finished_at
                    else datetime.now(timezone.utc)
                )
                elapsed_ms = max(0, int((end_dt - start_dt).total_seconds() * 1000))
            except ValueError:
                elapsed_ms = None
        progress = {
            "stage": status,
            "elapsed_ms": elapsed_ms,
            "cost_cny": None,
            "max_cost_cny": (record.get("params") or {}).get("max_cost_cny") if isinstance(record.get("params"), Mapping) else None,
        }
        result = record.get("result") if isinstance(record.get("result"), Mapping) else None
        if result and isinstance(result.get("evaluation"), Mapping):
            evaluation = result["evaluation"]
            progress["cost_cny"] = evaluation.get("total_cost_cny")
            progress["case_count"] = evaluation.get("case_count")
            progress["failed_cases"] = evaluation.get("failed_cases")
            progress["skipped_cases"] = evaluation.get("skipped_cases")
        if result and isinstance(result.get("index"), Mapping):
            index_info = result["index"]
            progress["files"] = index_info.get("files")
            progress["failed_files"] = index_info.get("failed")
        payload = {
            "task_id": record.get("task_id"),
            "kind": record.get("kind"),
            "status": status,
            "created_at": record.get("created_at"),
            "started_at": started_at,
            "finished_at": finished_at,
            "output_dir": record.get("output_dir"),
            "log_path": record.get("log_path"),
            "result_path": record.get("result_path"),
            "markdown_path": record.get("markdown_path"),
            "params": dict(record.get("params") or {}),
            "progress": progress,
            "result": result,
            "error": record.get("error"),
            "exit_code": record.get("exit_code"),
            "cancel_requested": bool(record.get("cancel_requested")),
            "terminal": status in TERMINAL_TASK_STATUSES,
            "logs_url": f"/ui/api/tasks/{record.get('task_id')}/logs",
            "result_url": f"/ui/api/tasks/{record.get('task_id')}/result",
            "download_url": f"/ui/api/tasks/{record.get('task_id')}/download",
        }
        return payload

    # ------------------------------------------------------------------ 参数预检
    def _validate_eval_payload(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise TaskError("INVALID_TASK_REQUEST", "评测请求体必须为 JSON 对象")
        allowed = {
            "dataset", "dataset_path", "split", "mode", "agent_backend", "backend",
            "max_findings", "max_cost_cny", "confirm_test", "confirm_test_split",
            "test_confirmed", "acknowledge_test_warning", "run_label",
        }
        unknown = sorted(set(payload.keys()) - allowed)
        if unknown:
            raise TaskError("UNKNOWN_TASK_PARAM", f"不支持的评测参数: {', '.join(str(item) for item in unknown)}")
        raw_dataset = payload.get("dataset", payload.get("dataset_path", _DEFAULT_DATASET))
        dataset_text = _clean_text(raw_dataset if raw_dataset is not None else _DEFAULT_DATASET, "dataset")
        dataset_path = Path(dataset_text).expanduser()
        if not dataset_path.is_absolute():
            dataset_path = self.project_root / dataset_path
        try:
            dataset_path = dataset_path.resolve()
        except OSError as exc:
            raise TaskError("DATASET_NOT_FOUND", "评测数据集路径非法或不可访问") from exc
        if not dataset_path.is_file():
            raise TaskError("DATASET_NOT_FOUND", "评测数据集文件不存在，请检查 --dataset 路径")
        split = payload.get("split", "val")
        if not isinstance(split, str) or split.strip().lower() not in _SPLITS:
            raise TaskError("INVALID_SPLIT", "split 必须为 dev、val 或 test")
        split = split.strip().lower()
        confirm_raw = payload.get("confirm_test")
        if confirm_raw is None:
            confirm_raw = payload.get("confirm_test_split", payload.get("test_confirmed", payload.get("acknowledge_test_warning")))
        confirm_test = _parse_bool(confirm_raw, "confirm_test", default=False)
        if split == "test" and not confirm_test:
            raise TaskError(
                "TEST_SPLIT_REQUIRES_CONFIRMATION",
                "test split 为冻结测试集，默认禁止运行；确认仅用于最终评估并显式勾选警告后才可启动",
                status_code=422,
                details={"split": "test", "requires_confirmation": True},
            )
        mode = payload.get("mode", "rules")
        if not isinstance(mode, str) or mode.strip().lower() not in _EVAL_MODES:
            raise TaskError("INVALID_EVAL_MODE", "mode 必须为 rules 或 agent")
        mode = mode.strip().lower()
        raw_backend = payload.get("agent_backend", payload.get("backend", "offline"))
        if not isinstance(raw_backend, str) or raw_backend.strip().lower() not in _AGENT_BACKENDS:
            raise TaskError("INVALID_AGENT_BACKEND", "agent_backend 必须为 offline 或 live")
        backend = raw_backend.strip().lower()
        max_findings = _parse_optional_int(payload.get("max_findings"), "max_findings", minimum=1, maximum=100)
        max_cost_cny = _parse_optional_float(payload.get("max_cost_cny"), "max_cost_cny")
        if max_cost_cny is not None and mode != "agent":
            raise TaskError("INVALID_BUDGET", "max_cost_cny 仅支持 agent 模式")
        if mode == "agent" and backend == "live":
            settings = self._current_settings()
            missing = settings.llm_missing_config() if hasattr(settings, "llm_missing_config") else ["REPOGUARD_LLM_PROVIDER"]
            if not (hasattr(settings, "llm_ready") and settings.llm_ready()):
                raise TaskError(
                    "LLM_NOT_CONFIGURED",
                    "live agent 缺少 LLM 配置，请先在设置中补齐：" + "、".join(missing),
                    status_code=409,
                    details={"missing": list(missing)},
                )
        params: dict[str, Any] = {
            "dataset": self._relative(dataset_path) if self._is_within(dataset_path, self.project_root) else dataset_path.name,
            "dataset_resolved": str(dataset_path),
            "split": split,
            "mode": mode,
            "agent_backend": backend if mode == "agent" else "offline",
            "max_findings": max_findings,
            "max_cost_cny": max_cost_cny,
            "confirm_test": confirm_test,
        }
        return params

    @staticmethod
    def _is_within(path: Path, root: Path) -> bool:
        try:
            path.resolve().relative_to(root.resolve())
            return True
        except (OSError, ValueError):
            return False

    def _validate_index_payload(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise TaskError("INVALID_TASK_REQUEST", "索引请求体必须为 JSON 对象")
        allowed = {
            "repo", "repo_root", "path", "repository", "force", "changed_only",
            "current_changes_only", "only_changes", "cache_dir",
        }
        unknown = sorted(set(payload.keys()) - allowed)
        if unknown:
            raise TaskError("UNKNOWN_TASK_PARAM", f"不支持的索引参数: {', '.join(str(item) for item in unknown)}")
        raw_repo = payload.get("repo_root", payload.get("repo", payload.get("path", payload.get("repository", "."))))
        if raw_repo is None or (isinstance(raw_repo, str) and not raw_repo.strip()):
            raw_repo = "."
        repo_text = _clean_text(raw_repo, "repo_root")
        repo_path = Path(repo_text).expanduser()
        if not repo_path.is_absolute():
            repo_path = self.project_root / repo_path
        try:
            repo_path = repo_path.resolve(strict=True)
        except OSError as exc:
            raise TaskError("REPO_NOT_FOUND", "索引仓库根目录不存在或不可访问") from exc
        if not repo_path.is_dir():
            raise TaskError("REPO_NOT_FOUND", "索引仓库根目录不存在或不是目录")
        if not os.access(repo_path, os.R_OK):
            raise TaskError("REPO_NOT_READABLE", "索引仓库根目录不可读")
        force = _parse_bool(payload.get("force"), "force", default=False)
        changed_raw = payload.get("changed_only")
        if changed_raw is None:
            changed_raw = payload.get("current_changes_only", payload.get("only_changes"))
        changed_only = _parse_bool(changed_raw, "changed_only", default=False)
        raw_cache = payload.get("cache_dir")
        default_cache = repo_path / ".repoguard" / "index"
        if raw_cache is None or (isinstance(raw_cache, str) and not raw_cache.strip()):
            cache_path = default_cache
        else:
            cache_text = _clean_text(raw_cache, "cache_dir")
            candidate = Path(cache_text).expanduser()
            if not candidate.is_absolute():
                candidate = repo_path / candidate
            try:
                cache_path = candidate.resolve()
            except OSError as exc:
                raise TaskError("INVALID_CACHE_DIR", "索引缓存目录非法") from exc
            if not self._is_within(cache_path, repo_path):
                raise TaskError("INVALID_CACHE_DIR", "索引缓存目录必须位于所选仓库根目录内（默认 .repoguard/index）")
        params: dict[str, Any] = {
            "repo_root": str(repo_path),
            "force": force,
            "changed_only": changed_only,
            "cache_dir": self._relative(cache_path) if self._is_within(cache_path, self.project_root) else str(cache_path),
            "cache_dir_resolved": str(cache_path),
        }
        return params

    # ------------------------------------------------------------------ 创建任务
    def _new_task_id(self, kind: str) -> str:
        return f"{kind}-{secrets.token_hex(6)}"

    def _spawn_task(
        self,
        kind: str,
        params: dict[str, Any],
        command: list[str],
        *,
        stdout_path: Path,
        stderr_path: Path,
    ) -> dict[str, Any]:
        task_id = self._new_task_id(kind)
        directory = self._task_dir(task_id)
        try:
            directory.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise TaskError("TASK_DIR_FAILED", "无法创建任务输出目录", status_code=500) from exc
        record: dict[str, Any] = {
            "task_id": task_id,
            "kind": kind,
            "status": "queued",
            "created_at": _utc_now_iso(),
            "started_at": None,
            "finished_at": None,
            "output_dir": self._relative(directory),
            "log_path": self._relative(directory / "worker.log"),
            "result_path": None,
            "markdown_path": None,
            "params": params,
            "result": None,
            "error": None,
            "exit_code": None,
            "cancel_requested": False,
            "pid": None,
        }
        with self._lock:
            self._tasks[task_id] = record
            self._persist(record)
        handles: list[Any] = []
        spawn = subprocess.Popen
        try:
            stdout_handle = stdout_path.open("w", encoding="utf-8", newline="\n")
            handles.append(stdout_handle)
            stderr_handle = stderr_path.open("a", encoding="utf-8", newline="\n")
            handles.append(stderr_handle)
        except OSError as exc:
            record["status"] = "failed"
            record["finished_at"] = _utc_now_iso()
            record["error"] = {"code": "TASK_LOG_UNAVAILABLE", "message": "无法打开任务日志文件"}
            self._persist(record)
            raise TaskError("TASK_LOG_UNAVAILABLE", "无法打开任务日志文件", status_code=500) from exc
        kwargs: dict[str, Any] = {
            "cwd": str(self.project_root),
            "env": self._child_env(),
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "stdout": stderr_handle,
            "stderr": subprocess.STDOUT,
        }
        if stdout_path != stderr_path:
            kwargs["stdout"] = stdout_handle
            kwargs["stderr"] = stderr_handle
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        record["started_at"] = _utc_now_iso()
        record["status"] = "running"
        try:
            factory = self._spawn_factory or spawn
            try:
                process = factory(command, **kwargs)
            except TypeError as exc:
                if "unexpected keyword" in str(exc):
                    process = factory(command)
                else:
                    raise
        except Exception as exc:  # noqa: BLE001
            for handle in handles:
                try:
                    handle.close()
                except OSError:
                    pass
            record["status"] = "failed"
            record["finished_at"] = _utc_now_iso()
            record["error"] = {"code": "TASK_START_FAILED", "message": "任务子进程启动失败"}
            with self._lock:
                self._persist(record)
            append_ui_log(f"任务 {task_id} 启动失败", project_root=self.project_root)
            raise TaskError("TASK_START_FAILED", "任务子进程启动失败", status_code=500) from exc
        record["pid"] = getattr(process, "pid", None)
        with self._lock:
            self._processes[task_id] = process
            self._handles[task_id] = handles
            self._persist(record)
        append_ui_log(f"任务 {task_id}（{kind}）已启动", project_root=self.project_root)
        monitor = threading.Thread(
            target=self._monitor,
            args=(task_id, process, handles, stdout_path, stderr_path),
            name=f"repoguard-task-{task_id}",
            daemon=True,
        )
        monitor.start()
        return self._public_task(record)

    def create_eval_task(self, payload: Any) -> dict[str, Any]:
        params = self._validate_eval_payload(payload)
        dataset_path = Path(params.pop("dataset_resolved"))
        directory_hint = self._new_task_id("eval")
        # 子进程结果文件路径要先知道 task_id；先生成 ID 并传入覆盖。
        # 为避免重复 ID，直接构造路径并内联创建逻辑。
        task_id = directory_hint
        directory = self._task_dir(task_id)
        try:
            directory.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise TaskError("TASK_DIR_FAILED", "无法创建任务输出目录", status_code=500) from exc
        report_json = directory / "report.json"
        report_md = directory / "report.md"
        command = [
            sys.executable,
            "-m",
            "repoguard",
            "eval",
            "--dataset",
            str(dataset_path),
            "--split",
            str(params["split"]),
            "--mode",
            str(params["mode"]),
            "--output",
            str(report_json),
            "--markdown-output",
            str(report_md),
        ]
        if params["mode"] == "agent":
            command.extend(["--agent-backend", str(params["agent_backend"])])
            if params.get("max_findings") is not None:
                command.extend(["--max-findings", str(params["max_findings"])])
            if params.get("max_cost_cny") is not None:
                command.extend(["--max-cost-cny", f"{float(params['max_cost_cny']):g}"])
        return self._start_prepared_task(
            task_id=task_id,
            directory=directory,
            kind="eval",
            params=params,
            command=command,
            stdout_path=directory / "eval.stdout.log",
            stderr_path=directory / "worker.log",
            result_json_path=report_json,
            markdown_path=report_md,
        )

    def create_index_task(self, payload: Any) -> dict[str, Any]:
        params = self._validate_index_payload(payload)
        repo_root = Path(str(params.get("repo_root")))
        cache_dir = Path(str(params.pop("cache_dir_resolved")))
        task_id = self._new_task_id("index")
        directory = self._task_dir(task_id)
        try:
            directory.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise TaskError("TASK_DIR_FAILED", "无法创建任务输出目录", status_code=500) from exc
        command = [
            sys.executable,
            "-m",
            "repoguard",
            "index",
            "--repo",
            str(repo_root),
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
        if params.get("force"):
            command.append("--force")
        return self._start_prepared_task(
            task_id=task_id,
            directory=directory,
            kind="index",
            params=params,
            command=command,
            stdout_path=directory / "index-output.json",
            stderr_path=directory / "worker.log",
            result_json_path=None,
            markdown_path=None,
        )

    def _start_prepared_task(
        self,
        *,
        task_id: str,
        directory: Path,
        kind: str,
        params: dict[str, Any],
        command: list[str],
        stdout_path: Path,
        stderr_path: Path,
        result_json_path: Path | None,
        markdown_path: Path | None,
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "task_id": task_id,
            "kind": kind,
            "status": "running",
            "created_at": _utc_now_iso(),
            "started_at": _utc_now_iso(),
            "finished_at": None,
            "output_dir": self._relative(directory),
            "log_path": self._relative(directory / "worker.log"),
            "result_path": self._relative(result_json_path) if result_json_path is not None else None,
            "markdown_path": self._relative(markdown_path) if markdown_path is not None else None,
            "params": params,
            "result": None,
            "error": None,
            "exit_code": None,
            "cancel_requested": False,
            "pid": None,
        }
        handles: list[Any] = []
        try:
            stdout_handle = stdout_path.open("w", encoding="utf-8", newline="\n")
            handles.append(stdout_handle)
            if stderr_path == stdout_path:
                stderr_handle = stdout_handle
            else:
                stderr_handle = stderr_path.open("a", encoding="utf-8", newline="\n")
                handles.append(stderr_handle)
        except OSError as exc:
            record["status"] = "failed"
            record["finished_at"] = _utc_now_iso()
            record["error"] = {"code": "TASK_LOG_UNAVAILABLE", "message": "无法打开任务日志文件"}
            self._persist(record)
            raise TaskError("TASK_LOG_UNAVAILABLE", "无法打开任务日志文件", status_code=500) from exc
        kwargs: dict[str, Any] = {
            "cwd": str(self.project_root),
            "env": self._child_env(),
            "shell": False,
            "stdin": subprocess.DEVNULL,
            "stdout": stdout_handle,
            "stderr": stderr_handle,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            factory = self._spawn_factory or subprocess.Popen
            try:
                process = factory(command, **kwargs)
            except TypeError as exc:
                if "unexpected keyword" in str(exc):
                    process = factory(command)
                else:
                    raise
        except Exception as exc:  # noqa: BLE001
            for handle in handles:
                try:
                    handle.close()
                except OSError:
                    pass
            record["status"] = "failed"
            record["finished_at"] = _utc_now_iso()
            record["error"] = {"code": "TASK_START_FAILED", "message": "任务子进程启动失败"}
            with self._lock:
                self._tasks[task_id] = record
                self._persist(record)
            raise TaskError("TASK_START_FAILED", "任务子进程启动失败", status_code=500) from exc
        record["pid"] = getattr(process, "pid", None)
        with self._lock:
            self._tasks[task_id] = record
            self._processes[task_id] = process
            self._handles[task_id] = handles
            self._persist(record)
        append_ui_log(f"任务 {task_id}（{kind}）已启动", project_root=self.project_root)
        monitor = threading.Thread(
            target=self._monitor,
            args=(task_id, process, handles, stdout_path, stderr_path),
            name=f"repoguard-task-{task_id}",
            daemon=True,
        )
        monitor.start()
        return self._public_task(record)

    # ------------------------------------------------------------------ 监控与取消
    def _monitor(
        self,
        task_id: str,
        process: Any,
        handles: list[Any],
        stdout_path: Path,
        stderr_path: Path,
    ) -> None:
        code: int | None = None
        try:
            poll = getattr(process, "poll", None)
            if callable(poll):
                while True:
                    try:
                        code = poll()
                    except Exception:  # noqa: BLE001
                        code = None
                    if code is not None:
                        break
                    time.sleep(0.05)
            else:
                wait = getattr(process, "wait", None)
                if callable(wait):
                    code = wait()
        except Exception:  # noqa: BLE001
            code = None
        finally:
            for handle in handles:
                try:
                    handle.close()
                except OSError:
                    pass
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None or record.get("status") in TERMINAL_TASK_STATUSES:
                self._processes.pop(task_id, None)
                self._handles.pop(task_id, None)
                return
            self._finalize_locked(record, code, stdout_path, stderr_path)
            self._processes.pop(task_id, None)
            self._handles.pop(task_id, None)

    def _finalize_locked(
        self,
        record: dict[str, Any],
        code: int | None,
        stdout_path: Path,
        stderr_path: Path,
    ) -> None:
        task_id = str(record["task_id"])
        kind = str(record["kind"])
        directory = self._task_dir(task_id)
        record["exit_code"] = code if isinstance(code, int) else None
        record["finished_at"] = _utc_now_iso()
        if task_id in self._cancelled or record.get("cancel_requested"):
            record["status"] = "cancelled"
            record["error"] = {"code": "TASK_CANCELLED", "message": "任务已取消"}
            self._persist(record)
            append_ui_log(f"任务 {task_id} 已取消", project_root=self.project_root)
            return
        if code != 0:
            record["status"] = "failed"
            message = f"{'评测' if kind == 'eval' else '索引'}任务执行失败（退出码 {code}）"
            record["error"] = {"code": "EVAL_FAILED" if kind == "eval" else "INDEX_FAILED", "message": message}
            self._persist(record)
            append_ui_log(f"任务 {task_id} 失败（退出码 {code}）", project_root=self.project_root)
            return
        try:
            if kind == "eval":
                report_path = directory / "report.json"
                raw = json.loads(report_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("report must be object")
                result = _summary_from_eval_report(raw, record.get("params") or {})
                record["result"] = result
                record["result_path"] = self._relative(report_path)
                md_path = directory / "report.md"
                record["markdown_path"] = self._relative(md_path) if md_path.is_file() else None
            else:
                raw_text = stdout_path.read_text(encoding="utf-8", errors="replace").strip()
                if not raw_text:
                    raise ValueError("index output empty")
                summary = json.loads(raw_text)
                if not isinstance(summary, dict):
                    raise ValueError("index output must be object")
                result = _summary_from_index_output(summary, record.get("params") or {})
                result_path = directory / "result.json"
                _write_json(result_path, result)
                record["result"] = result
                record["result_path"] = self._relative(result_path)
            record["status"] = "succeeded"
            record["error"] = None
            self._persist(record)
            append_ui_log(f"任务 {task_id} 已完成", project_root=self.project_root)
        except (OSError, ValueError, TypeError) as exc:
            record["status"] = "failed"
            record["error"] = {
                "code": "TASK_RESULT_INVALID",
                "message": f"{'评测' if kind == 'eval' else '索引'}任务结果解析失败",
            }
            self._persist(record)
            append_ui_log(f"任务 {task_id} 结果解析失败", project_root=self.project_root)
            _ = exc

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        self._task_dir(task_id)
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            return self._public_task(record)

    def list_tasks(self, *, kind: str | None = None) -> dict[str, Any]:
        kind_filter = kind.strip().lower() if isinstance(kind, str) and kind.strip() else None
        if kind_filter is not None and kind_filter not in ("eval", "index"):
            raise TaskError("INVALID_TASK_KIND", "任务类型过滤值非法")
        with self._lock:
            records = [
                record
                for record in self._tasks.values()
                if kind_filter is None or record.get("kind") == kind_filter
            ]
        records.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        return {
            "items": [self._public_task(record) for record in records],
            "total": len(records),
            "kind": kind_filter,
        }

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        self._task_dir(task_id)
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                raise TaskError("TASK_NOT_FOUND", "任务不存在", status_code=404)
            status = record.get("status")
            if status in TERMINAL_TASK_STATUSES:
                return self._public_task(record)
            record["cancel_requested"] = True
            self._cancelled.add(task_id)
            process = self._processes.get(task_id)
            pid = getattr(process, "pid", None) if process is not None else record.get("pid")
            self._persist(record)
        if process is not None:
            terminate = getattr(process, "terminate", None)
            if callable(terminate):
                try:
                    terminate()
                except Exception:  # noqa: BLE001
                    pass
            exited = _wait_process(process, self.cancel_timeout_s)
            if not exited:
                _kill_tree(pid if isinstance(pid, int) else None, process)
                _wait_process(process, 1.0)
        elif isinstance(pid, int) and pid > 0:
            _kill_tree(pid, None)
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                raise TaskError("TASK_NOT_FOUND", "任务不存在", status_code=404)
            if record.get("status") not in TERMINAL_TASK_STATUSES:
                record["status"] = "cancelled"
                record["finished_at"] = _utc_now_iso()
                record["error"] = {"code": "TASK_CANCELLED", "message": "任务已取消"}
                record["exit_code"] = None
                self._persist(record)
                append_ui_log(f"任务 {task_id} 已取消", project_root=self.project_root)
            self._processes.pop(task_id, None)
            handles = self._handles.pop(task_id, None) or []
            for handle in handles:
                try:
                    handle.close()
                except OSError:
                    pass
            return self._public_task(record)

    def cancel(self, task_id: str) -> dict[str, Any]:
        return self.cancel_task(task_id)

    def logs(self, task_id: str, *, tail: int = 200) -> dict[str, Any]:
        directory = self._task_dir(task_id)
        with self._lock:
            if task_id not in self._tasks:
                raise TaskError("TASK_NOT_FOUND", "任务不存在", status_code=404)
        count = max(1, min(_MAX_LOG_TAIL, int(tail)))
        path = directory / "worker.log"
        lines: list[str] = []
        if path.is_file():
            try:
                with path.open("rb") as handle:
                    handle.seek(0, os.SEEK_END)
                    size = handle.tell()
                    handle.seek(max(0, size - 65536))
                    raw = handle.read().decode("utf-8", errors="replace")
            except OSError:
                raw = ""
            for line in raw.splitlines()[-count:]:
                cleaned = sanitize_ui_log_line(line)
                if len(cleaned) > 1000:
                    cleaned = cleaned[:1000] + "…"
                lines.append(cleaned)
        return {
            "task_id": task_id,
            "path": self._relative(path),
            "lines": lines,
            "tail": count,
            "truncated": len(lines) >= count,
        }

    def result_artifact(self, task_id: str, *, export_format: str = "json") -> tuple[bytes, str, str]:
        directory = self._task_dir(task_id)
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                raise TaskError("TASK_NOT_FOUND", "任务不存在", status_code=404)
            status = record.get("status")
            if status != "succeeded":
                raise TaskError("TASK_RESULT_NOT_READY", "任务尚未成功完成，暂无可下载结果", status_code=409)
            kind = str(record.get("kind") or "eval")
            result = record.get("result") if isinstance(record.get("result"), dict) else {}
        normalized = (export_format or "json").strip().lower()
        if normalized == "markdown":
            normalized = "md"
        if normalized not in ("json", "md"):
            raise TaskError("INVALID_EXPORT_FORMAT", "导出格式仅支持 json 或 md", status_code=422)
        if kind == "eval":
            if normalized == "json":
                path = directory / "report.json"
                media = "application/json; charset=utf-8"
                filename = f"repoguard-{task_id}.json"
            else:
                path = directory / "report.md"
                media = "text/markdown; charset=utf-8"
                filename = f"repoguard-{task_id}.md"
            try:
                resolved = path.resolve()
                resolved.relative_to(directory.resolve())
                content = resolved.read_bytes()
            except (OSError, ValueError) as exc:
                raise TaskError("TASK_RESULT_MISSING", "任务结果文件不存在", status_code=404) from exc
            return content, media, filename
        # index
        if normalized == "md":
            text = _render_index_markdown(task_id, result, record_params=self._task_params(task_id))
            return text.encode("utf-8"), "text/markdown; charset=utf-8", f"repoguard-{task_id}.md"
        path = directory / "result.json"
        try:
            resolved = path.resolve()
            resolved.relative_to(directory.resolve())
            content = resolved.read_bytes()
        except (OSError, ValueError) as exc:
            raise TaskError("TASK_RESULT_MISSING", "任务结果文件不存在", status_code=404) from exc
        return content, "application/json; charset=utf-8", f"repoguard-{task_id}.json"

    def _task_params(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._tasks.get(task_id) or {}
            params = record.get("params")
            return dict(params) if isinstance(params, dict) else {}

    def artifact_for_download(self, task_id: str, *, export_format: str = "json") -> tuple[bytes, str, str]:
        return self.result_artifact(task_id, export_format=export_format)


def _render_index_markdown(task_id: str, result: Mapping[str, Any], *, record_params: Mapping[str, Any] | None = None) -> str:
    index_info = result.get("index") if isinstance(result.get("index"), Mapping) else {}
    lines = [
        "# RepoGuard 索引摘要",
        "",
        f"- task_id: `{task_id}`",
        f"- 仓库: `{index_info.get('root') or ''}`",
        f"- 文件总数: {index_info.get('files', 0)}",
        f"- Java: {index_info.get('java', 0)}",
        f"- MyBatis XML: {index_info.get('mybatis_xml', 0)}",
        f"- 配置: {index_info.get('config', 0)}",
        f"- 重用: {index_info.get('reused', 0)} / 重建: {index_info.get('rebuilt', 0)} / 移除: {index_info.get('removed', 0)} / 失败: {index_info.get('failed', 0)}",
        f"- 耗时: {index_info.get('elapsed_ms', 0)} ms",
        f"- 缓存文件: `{index_info.get('cache_file', '')}`",
        "",
    ]
    rebuilt = index_info.get("rebuilt_paths") if isinstance(index_info.get("rebuilt_paths"), list) else []
    removed = index_info.get("removed_paths") if isinstance(index_info.get("removed_paths"), list) else []
    if rebuilt:
        lines.append("## 本次重建路径")
        lines.extend(f"- `{item}`" for item in rebuilt[:200])
        lines.append("")
    if removed:
        lines.append("## 本次移除路径")
        lines.extend(f"- `{item}`" for item in removed[:200])
        lines.append("")
    _ = record_params
    return "\n".join(lines) + "\n"


# 兼容常见命名
EvalIndexTaskManager = TaskManager


def _task_manager(request: Request) -> TaskManager:
    manager = getattr(request.app.state, "task_manager", None)
    if not isinstance(manager, TaskManager):
        raise ApiError(503, "TASK_MANAGER_UNAVAILABLE", "本地任务管理未启用")
    return manager


def _raise_task_error(exc: TaskError) -> None:
    raise ApiError(exc.status_code, exc.code, exc.message, details=exc.details) from exc


def register_task_routes(api: FastAPI) -> None:
    @api.get("/ui/api/tasks", response_model=None)
    def ui_list_tasks(
        request: Request,
        kind: str | None = Query(default=None, max_length=16),
    ) -> JSONResponse:
        manager = _task_manager(request)
        try:
            content = manager.list_tasks(kind=kind)
        except TaskError as exc:
            _raise_task_error(exc)
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    def _create_eval(payload: Any, request: Request) -> JSONResponse:
        manager = _task_manager(request)
        try:
            content = manager.create_eval_task(payload)
        except TaskError as exc:
            _raise_task_error(exc)
        return JSONResponse(status_code=202, content=content, headers={"Cache-Control": "no-store"})

    def _create_index(payload: Any, request: Request) -> JSONResponse:
        manager = _task_manager(request)
        try:
            content = manager.create_index_task(payload)
        except TaskError as exc:
            _raise_task_error(exc)
        return JSONResponse(status_code=202, content=content, headers={"Cache-Control": "no-store"})

    @api.post("/ui/api/tasks/eval", response_model=None)
    def ui_create_eval_task(request: Request, payload: Any = Body(...)) -> JSONResponse:
        return _create_eval(payload, request)

    @api.post("/ui/api/eval/tasks", response_model=None)
    def ui_create_eval_task_alias(request: Request, payload: Any = Body(...)) -> JSONResponse:
        return _create_eval(payload, request)

    @api.post("/ui/api/eval/run", response_model=None)
    def ui_create_eval_run_alias(request: Request, payload: Any = Body(...)) -> JSONResponse:
        return _create_eval(payload, request)

    @api.post("/ui/api/tasks/index", response_model=None)
    def ui_create_index_task(request: Request, payload: Any = Body(...)) -> JSONResponse:
        return _create_index(payload, request)

    @api.post("/ui/api/index/tasks", response_model=None)
    def ui_create_index_task_alias(request: Request, payload: Any = Body(...)) -> JSONResponse:
        return _create_index(payload, request)

    @api.post("/ui/api/index/run", response_model=None)
    def ui_create_index_run_alias(request: Request, payload: Any = Body(...)) -> JSONResponse:
        return _create_index(payload, request)

    @api.get("/ui/api/tasks/{task_id}", response_model=None)
    def ui_get_task(request: Request, task_id: str = PathParam(min_length=1, max_length=64)) -> JSONResponse:
        manager = _task_manager(request)
        try:
            content = manager.get_task(task_id)
        except TaskError as exc:
            _raise_task_error(exc)
        if content is None:
            raise ApiError(404, "TASK_NOT_FOUND", "任务不存在")
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.post("/ui/api/tasks/{task_id}/cancel", response_model=None)
    def ui_cancel_task(request: Request, task_id: str = PathParam(min_length=1, max_length=64)) -> JSONResponse:
        manager = _task_manager(request)
        try:
            content = manager.cancel_task(task_id)
        except TaskError as exc:
            _raise_task_error(exc)
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/tasks/{task_id}/logs", response_model=None)
    def ui_task_logs(
        request: Request,
        task_id: str = PathParam(min_length=1, max_length=64),
        tail: int = Query(default=200, ge=1, le=500),
    ) -> JSONResponse:
        manager = _task_manager(request)
        try:
            content = manager.logs(task_id, tail=tail)
        except TaskError as exc:
            _raise_task_error(exc)
        return JSONResponse(status_code=200, content=content, headers={"Cache-Control": "no-store"})

    @api.get("/ui/api/tasks/{task_id}/result", response_model=None)
    def ui_task_result(
        request: Request,
        task_id: str = PathParam(min_length=1, max_length=64),
        export_format: str = Query(default="json", alias="format", pattern="^(json|md|markdown)$"),
    ) -> Response:
        manager = _task_manager(request)
        try:
            content, media_type, filename = manager.result_artifact(task_id, export_format=export_format)
        except TaskError as exc:
            _raise_task_error(exc)
        download = request.query_params.get("download", "").strip().lower() in ("1", "true", "yes")
        headers = {"Cache-Control": "no-store"}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return Response(content=content, media_type=media_type, headers=headers)

    @api.get("/ui/api/tasks/{task_id}/download", response_model=None)
    def ui_task_download(
        request: Request,
        task_id: str = PathParam(min_length=1, max_length=64),
        export_format: str = Query(default="json", alias="format", pattern="^(json|md|markdown)$"),
    ) -> Response:
        manager = _task_manager(request)
        try:
            content, media_type, filename = manager.result_artifact(task_id, export_format=export_format)
        except TaskError as exc:
            _raise_task_error(exc)
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )


__all__ = [
    "EvalIndexTaskManager",
    "TASKS_DIR_NAME",
    "TERMINAL_TASK_STATUSES",
    "TaskError",
    "TaskManager",
    "register_task_routes",
]
