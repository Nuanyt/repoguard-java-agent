"""扫描任务生命周期管理：队列、取消、超时、事件流、临时快照清理与持久化。

安全边界：
- 源码行只保存在内存快照与扫描器临时 workspace 中，任务结束/取消/失败或过期后清理；
- SQLite 的 ``scan_runs`` 只保存状态与元数据摘要，不保存源码、diff 或临时快照路径；
- 事件缓冲区只输出脱敏后的进度/候选/校验摘要，不包含源码/未保存文本/密钥；
- 取消在文件/批次边界生效；正在进行的单次模型 HTTP 调用等待自然返回或超时。
"""

from __future__ import annotations

import copy
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..agents.llm import LLMConfigError
from ..ingest.guards import canonical_repo_path
from ..models import RULE_CATALOG, RULE_ORDER
from ..storage import StorageError
from .deep_scan import DEEP_SCAN_MAX_BLOCKS, DEEP_SCAN_MAX_COST_CNY
from .events import EventBuffer
from .models import (
    SCAN_MODES,
    TERMINAL_STATUSES,
    FileProgress,
    LineState,
    ScanCancelled,
    ScanError,
    ScanLimits,
    ScanSnapshot,
    compute_stats,
    iso_after,
    parse_line_range,
    utc_now_iso,
)
from .scanner import ScanRunResult, scan_snapshot
from .sources import build_snapshot_file_from_text, load_local_source

_DEFAULT_MAX_CONCURRENT = 1
_DEFAULT_MAX_FINDINGS = 20
_DEFAULT_MAX_RECORDS = 500
_MAX_FINDINGS_LIMIT = 100
_MAX_TIMEOUT_S = 600.0
_DEFAULT_TIMEOUT_S = 120.0


class _ScanTimeout(Exception):
    """扫描超时（内部信号，映射为 failed / SCAN_TIMEOUT）。"""


def _validate_rules(rules: Sequence[str] | None) -> tuple[str, ...] | None:
    if rules is None:
        return None
    if isinstance(rules, (str, bytes)) or not isinstance(rules, Sequence):
        raise ScanError("INVALID_RULES", "rules 必须是规则 ID 列表")
    if not rules:
        raise ScanError("INVALID_RULES", "rules 不能为空列表")
    if len(rules) > len(RULE_ORDER):
        raise ScanError("INVALID_RULES", "rules 数量超过可用规则数")
    cleaned: list[str] = []
    unknown: list[str] = []
    for item in rules:
        if not isinstance(item, str) or item not in RULE_CATALOG:
            unknown.append(str(item))
            continue
        if item not in cleaned:
            cleaned.append(item)
    if unknown:
        raise ScanError("INVALID_RULES", "包含未知规则 ID", details={"unknown": unknown})
    return tuple(cleaned)


def _validate_mode(mode: Any) -> str:
    if not isinstance(mode, str) or mode not in SCAN_MODES:
        raise ScanError("INVALID_SCAN_MODE", "不支持的扫描模式")
    return mode


def _validate_max_findings(max_findings: Any) -> int:
    if (
        isinstance(max_findings, bool)
        or not isinstance(max_findings, int)
        or not 1 <= max_findings <= _MAX_FINDINGS_LIMIT
    ):
        raise ScanError("INVALID_MAX_FINDINGS", f"max_findings 必须在 1-{_MAX_FINDINGS_LIMIT} 之间")
    return max_findings


def _validate_budget(max_cost_cny: Any, max_llm_calls: Any) -> tuple[float | None, int | None]:
    cost: float | None = None
    if max_cost_cny is not None:
        if isinstance(max_cost_cny, bool) or not isinstance(max_cost_cny, (int, float)):
            raise ScanError("INVALID_BUDGET", "max_cost_cny 必须为非负数字")
        value = float(max_cost_cny)
        if value != value or value in (float("inf"), float("-inf")) or value < 0:
            raise ScanError("INVALID_BUDGET", "max_cost_cny 必须为有限非负数字")
        if value > 1000:
            raise ScanError("INVALID_BUDGET", "max_cost_cny 超过上限（1000 CNY）")
        cost = value
    calls: int | None = None
    if max_llm_calls is not None:
        if (
            isinstance(max_llm_calls, bool)
            or not isinstance(max_llm_calls, int)
            or max_llm_calls < 1
            or max_llm_calls > 100
        ):
            raise ScanError("INVALID_BUDGET", "max_llm_calls 必须在 1-100 之间")
        calls = max_llm_calls
    return cost, calls


def _validate_agent_backend(agent_backend: Any) -> str:
    if agent_backend is None:
        return "offline"
    if not isinstance(agent_backend, str) or agent_backend not in ("offline", "live"):
        raise ScanError("INVALID_AGENT_BACKEND", "agent_backend 仅支持 offline 或 live")
    return agent_backend


def _validate_timeout(timeout_s: Any, default_timeout_s: float) -> float:
    if timeout_s is None:
        return float(default_timeout_s)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        raise ScanError("INVALID_TIMEOUT", "timeout_s 必须为正数")
    value = float(timeout_s)
    if value != value or value in (float("inf"), float("-inf")) or value <= 0:
        raise ScanError("INVALID_TIMEOUT", "timeout_s 必须为正数")
    if value > _MAX_TIMEOUT_S:
        raise ScanError("INVALID_TIMEOUT", f"timeout_s 不得超过 {int(_MAX_TIMEOUT_S)} 秒")
    return value


@dataclass
class _ScanRecord:
    scan_id: str
    source: str
    scope: str
    revision: str
    mode: str
    created_at: str
    status: str = "queued"
    allowed_rules: tuple[str, ...] | None = None
    max_findings: int = _DEFAULT_MAX_FINDINGS
    agent_backend: str = "offline"
    max_cost_cny: float | None = None
    max_llm_calls: int | None = None
    timeout_s: float = _DEFAULT_TIMEOUT_S
    snapshot: ScanSnapshot | None = None
    snapshot_meta: dict[str, Any] = field(default_factory=dict)
    buffer: EventBuffer | None = None
    report: dict[str, Any] | None = None
    report_id: str | None = None
    degraded: bool = False
    degrade_reason: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    cancelled: bool = False
    cancel_requested: bool = False
    started: bool = False
    finished_at: str | None = None
    expires_at: str = ""
    source_available: bool = False
    source_cleaned: bool = False
    progress: dict[str, FileProgress] = field(default_factory=dict)
    timeline: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    model: dict[str, Any] = field(default_factory=dict)
    prompt_hash: str = ""
    backend_kind: str = "rules"
    llm_called: bool = False
    warnings: list[str] = field(default_factory=list)
    reporter_audit: dict[str, Any] = field(default_factory=dict)
    current_file: str = ""
    created_monotonic: float = field(default_factory=time.monotonic)
    finished_monotonic: float | None = None
    temp_cleanup: Callable[[], None] | None = None
    github_repo: str | None = None
    github_ref: str | None = None
    github_path: str | None = None
    github_auth_mode: str = "public"
    github_auth_label: str = "公开访问"
    github_private: bool = False


class ScanManager:
    """本地扫描任务管理器：默认并发 1（可配置为 2），支持取消/超时/过期清理。"""

    def __init__(
        self,
        store: Any,
        backend_factory: Callable[[bool], Any],
        *,
        max_concurrent: int = _DEFAULT_MAX_CONCURRENT,
        default_timeout_s: float = _DEFAULT_TIMEOUT_S,
        limits: ScanLimits | None = None,
        max_records: int = _DEFAULT_MAX_RECORDS,
        max_events: int = 2000,
        github_api_base_url: str | None = None,
        github_http_timeout_s: float = 10.0,
        github_transport: Any | None = None,
        github_ca_bundle_provider: Callable[[], str | None] | None = None,
        enable_deep_scan: bool = False,
        structured_log_root: str | Path | None = None,
    ) -> None:
        if (
            isinstance(max_concurrent, bool)
            or not isinstance(max_concurrent, int)
            or not 1 <= max_concurrent <= 2
        ):
            raise ValueError("max_concurrent must be 1 or 2")
        self.store = store
        self.backend_factory = backend_factory
        self.max_concurrent = max_concurrent
        self.default_timeout_s = float(default_timeout_s)
        self.limits = limits or ScanLimits()
        self.max_records = max(10, int(max_records))
        self.max_events = max(10, int(max_events))
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._records: dict[str, _ScanRecord] = {}
        self._pending: deque[str] = deque()
        self._workers: list[threading.Thread] = []
        self._stopping = False
        self._repository = self._resolve_repository(store)
        self.github_api_base_url = github_api_base_url
        self.github_http_timeout_s = float(github_http_timeout_s)
        self.github_transport = github_transport
        self.github_ca_bundle_provider = github_ca_bundle_provider
        self.enable_deep_scan = bool(enable_deep_scan)
        self.structured_log_root = structured_log_root
        self.recover_interrupted()

    def _structured_log(self, event: str, *, level: str = "info", **fields: Any) -> None:
        """结构化运行日志（仅元数据，不写源码/diff/密钥）；未配置目录或失败时静默。"""
        if self.structured_log_root is None:
            return
        try:
            from ..ui.logging import append_structured_log

            append_structured_log(
                event,
                level=level,
                fields=fields,
                project_root=self.structured_log_root,
            )
        except Exception:  # noqa: BLE001 - 日志失败不影响扫描
            return

    def _ensure_mode_allowed(self, mode: str) -> None:
        if mode == "deep_scan" and not self.enable_deep_scan:
            raise ScanError(
                "DEEP_SCAN_DISABLED",
                "全行 LLM 深审为实验功能，默认关闭；请设置 REPOGUARD_ENABLE_DEEP_SCAN=true 并重启本地工作台后重试",
                status_code=403,
            )

    # ------------------------------------------------------------------ 基础
    @staticmethod
    def _resolve_repository(store: Any) -> Any | None:
        repository = getattr(store, "repository", None)
        if repository is None:
            return None
        if callable(getattr(repository, "save_scan_run", None)) and callable(
            getattr(repository, "get_scan_run", None)
        ):
            return repository
        return None

    def recover_interrupted(self) -> list[str]:
        """把上次进程遗留的非终态扫描标记为 failed（不伪造运行中）。"""
        if self._repository is None:
            return []
        try:
            mark = getattr(self._repository, "mark_unfinished_scans_failed", None)
            if callable(mark):
                return list(mark())
        except Exception:  # noqa: BLE001 - 恢复失败不能阻止服务启动
            return []
        return []

    def _new_scan_id(self) -> str:
        return f"scan-{secrets.token_hex(8)}"

    def _ensure_workers(self) -> None:
        with self._condition:
            if self._workers and not self._stopping:
                return
            self._stopping = False
            self._workers = []
            for index in range(self.max_concurrent):
                thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"repoguard-scan-worker-{index + 1}",
                    daemon=True,
                )
                thread.start()
                self._workers.append(thread)

    def close(self) -> None:
        """停止工作线程（不删除已有报告）；正在运行任务由取消检查结束。"""
        with self._condition:
            self._stopping = True
            for record in self._records.values():
                if record.status not in TERMINAL_STATUSES:
                    record.cancel_requested = True
            self._condition.notify_all()

    # ------------------------------------------------------------------ 进度
    @staticmethod
    def _init_progress(snapshot: ScanSnapshot) -> dict[str, FileProgress]:
        progress: dict[str, FileProgress] = {}
        for item in snapshot.files:
            if not item.supported or item.is_skipped:
                progress[item.file_path] = FileProgress(
                    file_path=item.file_path,
                    language=item.language,
                    supported=False,
                    skip_reason=item.skip_reason or "unsupported",
                    content_hash=item.content_hash,
                    is_dirty=bool(item.is_dirty),
                    total_lines=0,
                    target_lines=0,
                    checked_lines=0,
                    skipped_lines=0,
                    status="skipped",
                    error=item.error,
                )
            else:
                progress[item.file_path] = FileProgress(
                    file_path=item.file_path,
                    language=item.language,
                    supported=True,
                    skip_reason=None,
                    content_hash=item.content_hash,
                    is_dirty=bool(item.is_dirty),
                    total_lines=len(item.lines),
                    target_lines=len(item.target_lines),
                    status="pending",
                )
        return progress

    @staticmethod
    def _safe_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _mark_live_range(
        self,
        record: _ScanRecord,
        file_path: str,
        start: int,
        end: int,
        state: str,
        reason: str = "",
    ) -> None:
        progress = record.progress.get(file_path)
        if progress is None or not progress.supported or progress.total_lines <= 0:
            return
        lo = max(1, min(progress.total_lines, int(start)))
        hi = max(lo, min(progress.total_lines, int(end)))
        for line_no in range(lo, hi + 1):
            progress.line_states[line_no] = LineState(state=state, reason=reason)

    def _sync_progress_from_event(self, record: _ScanRecord, event: str, data: Mapping[str, Any]) -> None:
        if event == "file_started":
            file_path = str(data.get("file_path") or "")
            record.current_file = file_path
            progress = record.progress.get(file_path)
            if progress is not None and progress.supported:
                progress.status = "scanning"
                snapshot_item = (
                    record.snapshot.file_map().get(file_path) if record.snapshot is not None else None
                )
                if snapshot_item is not None:
                    for line_no in snapshot_item.target_lines:
                        current = progress.line_states.get(line_no)
                        if current is None or current.state == "pending":
                            progress.line_states[line_no] = LineState(state="scanning")
        elif event == "candidate_found":
            file_path = str(data.get("file_path") or "")
            progress = record.progress.get(file_path)
            if progress is not None and progress.supported:
                start = self._safe_int(data.get("line_start"), 1)
                end = self._safe_int(data.get("line_end"), start)
                self._mark_live_range(
                    record,
                    file_path,
                    start,
                    end,
                    "candidate",
                    str(data.get("rule_id") or ""),
                )
        elif event in ("file_progress", "file_completed"):
            file_path = str(data.get("file_path") or "")
            progress = record.progress.get(file_path)
            if progress is not None:
                progress.status = str(data.get("status") or progress.status)
                for attr in (
                    "total_lines",
                    "target_lines",
                    "checked_lines",
                    "skipped_lines",
                    "candidate_count",
                    "confirmed_count",
                    "rejected_count",
                ):
                    if attr in data:
                        setattr(progress, attr, max(0, self._safe_int(data.get(attr), 0)))
                if data.get("error"):
                    progress.error = str(data.get("error"))
                if event == "file_completed" and record.current_file == file_path:
                    record.current_file = ""
        elif event == "finding_verified":
            file_path = str(data.get("file_path") or "")
            start = self._safe_int(data.get("line_start"), 1)
            end = self._safe_int(data.get("line_end"), start)
            self._mark_live_range(
                record,
                file_path,
                start,
                end,
                "confirmed",
                str(data.get("rule_id") or ""),
            )
            if record.status == "scanning":
                self._set_status_locked(record, "verifying")
        elif event == "finding_rejected":
            file_path = str(data.get("file_path") or "")
            start = self._safe_int(data.get("line_start"), 1)
            end = self._safe_int(data.get("line_end"), start)
            reasons = data.get("reason_codes") or []
            reason = "verifier:" + ",".join(str(item) for item in reasons)
            self._mark_live_range(record, file_path, start, end, "rejected", reason)
            if record.status == "scanning":
                self._set_status_locked(record, "verifying")
        elif event == "agent_step":
            step = str(data.get("step") or "")
            if step in ("verifier", "reporter") and record.status in ("scanning", "indexing"):
                self._set_status_locked(record, "verifying")
        if record.progress:
            record.stats = compute_stats(record.progress.values()).to_dict()

    # ------------------------------------------------------------------ 持久化
    def _persist_summary(self, record: _ScanRecord) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "scan": copy.deepcopy(record.snapshot_meta),
            "stats": copy.deepcopy(record.stats),
            "files": [
                item.to_dict(include_line_states=False)
                for item in sorted(record.progress.values(), key=lambda entry: entry.file_path)
            ],
            "timeline": copy.deepcopy(record.timeline[-200:]),
            "model": copy.deepcopy(record.model),
            "prompt_hash": record.prompt_hash,
            "backend_kind": record.backend_kind,
            "llm_called": bool(record.llm_called),
            "degraded": bool(record.degraded),
            "degrade_reason": record.degrade_reason,
            "allowed_rules": list(record.allowed_rules) if record.allowed_rules is not None else None,
            "max_findings": record.max_findings,
            "mode": record.mode,
            "experimental": record.mode == "deep_scan",
            "agent_backend": record.agent_backend,
            "warnings": list(record.warnings),
            "reporter_audit": copy.deepcopy(record.reporter_audit),
            "budget": self._budget_info(record),
            "expires_at": record.expires_at,
            "source_available": bool(record.source_available),
            "source_cleaned": bool(record.source_cleaned),
            "auth_mode": record.github_auth_mode if record.source == "github_repo" else None,
            "auth_label": record.github_auth_label if record.source == "github_repo" else None,
            "private": bool(record.github_private) if record.source == "github_repo" else None,
            "cancelled": bool(record.cancelled),
            "error": (
                {"code": record.error_code, "message": record.error_message}
                if record.error_code
                else None
            ),
        }
        if record.report is not None:
            summary["report_summary"] = copy.deepcopy(record.report.get("summary") or {})
        return summary

    def _budget_info(self, record: _ScanRecord) -> dict[str, Any]:
        metrics = (record.report or {}).get("metrics") or {}
        cost = float(metrics.get("cost_cny") or 0.0)
        calls = self._safe_int(metrics.get("llm_calls"), 0)
        exceeded = False
        if record.max_cost_cny is not None and cost > float(record.max_cost_cny) + 1e-12:
            exceeded = True
        if record.max_llm_calls is not None and calls > int(record.max_llm_calls):
            exceeded = True
        return {
            "max_cost_cny": record.max_cost_cny,
            "max_llm_calls": record.max_llm_calls,
            "cost_cny": cost,
            "llm_calls": calls,
            "exceeded": exceeded,
        }

    def _persist_locked(self, record: _ScanRecord, *, status: str | None = None) -> None:
        if self._repository is None:
            return
        try:
            self._repository.save_scan_run(
                record.scan_id,
                source=record.source,
                scope=record.scope,
                revision=record.revision or "working-tree",
                status=status or record.status,
                mode=record.mode,
                created_at=record.created_at,
                finished_at=record.finished_at,
                report_id=record.report_id,
                summary=self._persist_summary(record),
            )
        except Exception:  # noqa: BLE001 - 持久化失败不泄漏源码/堆栈
            if "persistence_failed" not in record.warnings:
                record.warnings.append("persistence_failed")

    def _set_status_locked(self, record: _ScanRecord, status: str) -> None:
        record.status = status
        self._persist_locked(record, status=status)

    # ------------------------------------------------------------------ 事件
    def _emit_locked(self, record: _ScanRecord, event: str, data: Mapping[str, Any]) -> None:
        if record.buffer is not None:
            try:
                record.buffer.publish(event, dict(data))
            except Exception:  # noqa: BLE001 - 事件失败不影响扫描
                pass

    def _scanner_emit(self, record: _ScanRecord, event: str, data: Mapping[str, Any]) -> None:
        with self._lock:
            if record.cancel_requested:
                raise ScanCancelled()
            self._sync_progress_from_event(record, event, data)
            if event == "agent_step":
                record.timeline.append(copy.deepcopy(dict(data)))
            self._emit_locked(record, event, data)

    def _check_cancelled(self, record: _ScanRecord, deadline: float | None) -> None:
        if record.cancel_requested:
            raise ScanCancelled()
        if deadline is not None and time.monotonic() > deadline:
            raise _ScanTimeout()

    def _cleanup_source_locked(self, record: _ScanRecord) -> None:
        record.snapshot = None
        record.source_available = False
        record.source_cleaned = True
        cleanup = record.temp_cleanup
        record.temp_cleanup = None
        if cleanup is not None:
            try:
                cleanup()
            except Exception:  # noqa: BLE001 - 清理失败不覆盖主结果
                pass

    def cleanup_expired(self, *, now: datetime | None = None) -> list[str]:
        """清理已过期任务的源码快照；返回被清理的 scan_id 列表。"""
        current = now or datetime.now(timezone.utc)
        cleaned: list[str] = []
        with self._lock:
            for record in self._records.values():
                if record.status not in TERMINAL_STATUSES:
                    continue
                if record.snapshot is None and not record.source_available:
                    continue
                expires = self._parse_iso(record.expires_at)
                if expires is not None and current >= expires:
                    self._cleanup_source_locked(record)
                    record.expires_at = record.expires_at
                    self._persist_locked(record)
                    cleaned.append(record.scan_id)
        return cleaned

    @staticmethod
    def _parse_iso(value: str | None) -> datetime | None:
        if not value or not isinstance(value, str):
            return None
        try:
            parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
        return parsed.replace(tzinfo=timezone.utc)

    # ------------------------------------------------------------------ 创建
    def _prepare_record(
        self,
        *,
        source: str,
        scope: str,
        revision: str,
        mode: str,
        allowed_rules: tuple[str, ...] | None,
        max_findings: int,
        agent_backend: str,
        max_cost_cny: float | None,
        max_llm_calls: int | None,
        timeout_s: float,
        snapshot: ScanSnapshot | None,
        cleanup: Callable[[], None] | None = None,
    ) -> _ScanRecord:
        scan_id = snapshot.scan_id if snapshot is not None else self._new_scan_id()
        created_at = utc_now_iso()
        record = _ScanRecord(
            scan_id=scan_id,
            source=source,
            scope=scope,
            revision=revision,
            mode=mode,
            created_at=created_at,
            allowed_rules=allowed_rules,
            max_findings=max_findings,
            agent_backend=agent_backend,
            max_cost_cny=max_cost_cny,
            max_llm_calls=max_llm_calls,
            timeout_s=timeout_s,
            snapshot=snapshot,
            buffer=EventBuffer(scan_id, max_events=self.max_events),
            temp_cleanup=cleanup,
            expires_at=iso_after(self.limits.source_cache_ttl_s),
        )
        if snapshot is not None:
            record.snapshot_meta = snapshot.to_metadata()
            record.progress = self._init_progress(snapshot)
            record.stats = compute_stats(record.progress.values()).to_dict()
            record.warnings = list(snapshot.warnings)
            record.model = (
                {"provider": "rules", "name": "deterministic-rules-engine", "temperature": 0.0}
                if mode == "rules_fast"
                else {"provider": "offline-stub", "name": "deterministic-offline-stub", "temperature": 0.0}
            )
            record.backend_kind = "rules" if mode == "rules_fast" else "offline_stub"
            record.source_available = True
        with self._lock:
            self._prune_records_locked()
            self._records[scan_id] = record
            self._persist_locked(record)
            self._pending.append(scan_id)
            self._condition.notify_all()
        self._ensure_workers()
        return record

    def _prune_records_locked(self) -> None:
        if len(self._records) < self.max_records:
            return
        terminal = [
            record
            for record in self._records.values()
            if record.status in TERMINAL_STATUSES
        ]
        terminal.sort(key=lambda entry: entry.created_at)
        for record in terminal:
            if len(self._records) < self.max_records:
                break
            self._cleanup_source_locked(record)
            self._records.pop(record.scan_id, None)

    def create_local_scan(
        self,
        raw_path: str,
        *,
        repo_label: str | None = None,
        selection: tuple[int, int] | None = None,
        rules: Sequence[str] | None = None,
        mode: str = "rules_fast",
        max_findings: int = _DEFAULT_MAX_FINDINGS,
        agent_backend: str = "offline",
        max_cost_cny: float | None = None,
        max_llm_calls: int | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """加载本地文件/文件夹快照并创建异步扫描任务。"""
        if selection is not None:
            try:
                selection = parse_line_range(selection[0], selection[1])
            except ValueError as exc:
                raise ScanError("INVALID_LINE_RANGE", "选区行号非法") from exc
        resolved_mode = _validate_mode(mode)
        self._ensure_mode_allowed(resolved_mode)
        resolved_rules = _validate_rules(rules)
        resolved_max_findings = _validate_max_findings(max_findings)
        resolved_backend = _validate_agent_backend(agent_backend)
        resolved_cost, resolved_calls = _validate_budget(max_cost_cny, max_llm_calls)
        if resolved_mode == "deep_scan":
            resolved_cost = DEEP_SCAN_MAX_COST_CNY if resolved_cost is None else resolved_cost
            resolved_calls = min(
                DEEP_SCAN_MAX_BLOCKS if resolved_calls is None else resolved_calls,
                DEEP_SCAN_MAX_BLOCKS,
            )
        resolved_timeout = _validate_timeout(timeout_s, self.default_timeout_s)
        source = load_local_source(
            raw_path,
            limits=self.limits,
            selection=selection,
            repo_label=repo_label,
        )
        is_dir = bool(getattr(source, "is_directory", False))
        scope = "selection" if selection is not None else ("folder" if is_dir else "file")
        target_scope = "selection" if selection is not None else ("folder" if is_dir else "whole_file")
        index_cache_file = ""
        if is_dir:
            try:
                candidate_cache = Path(raw_path).expanduser().resolve() / ".repoguard" / "index" / "index.json"
                if candidate_cache.is_file():
                    index_cache_file = str(candidate_cache)
            except OSError:
                index_cache_file = ""
        scan_id = self._new_scan_id()
        snapshot = ScanSnapshot(
            scan_id=scan_id,
            source="local_folder",
            repo=source.repo,
            project_root=source.project_root,
            revision=source.revision,
            scope=scope,
            target_scope=target_scope,
            files=source.files,
            primary_file=source.primary_file,
            content_hash=source.content_hash,
            is_dirty=source.is_dirty,
            expires_at=iso_after(self.limits.source_cache_ttl_s),
            limits=self.limits,
            warnings=source.warnings,
            index_cache_file=index_cache_file,
        )
        record = self._prepare_record(
            source=snapshot.source,
            scope=scope,
            revision=snapshot.revision,
            mode=resolved_mode,
            allowed_rules=resolved_rules,
            max_findings=resolved_max_findings,
            agent_backend=resolved_backend,
            max_cost_cny=resolved_cost,
            max_llm_calls=resolved_calls,
            timeout_s=resolved_timeout,
            snapshot=snapshot,
        )
        return self.get_scan(record.scan_id)  # type: ignore[return-value]

    def create_ide_scan(
        self,
        *,
        source: str,
        project_root: str,
        file_path: str,
        text: str,
        document_version: Any = None,
        is_dirty: bool = False,
        selection: tuple[int, int] | None = None,
        rules: Sequence[str] | None = None,
        mode: str = "rules_fast",
        max_findings: int = _DEFAULT_MAX_FINDINGS,
        agent_backend: str = "offline",
        max_cost_cny: float | None = None,
        max_llm_calls: int | None = None,
        timeout_s: float | None = None,
        repo_label: str | None = None,
    ) -> dict[str, Any]:
        """从 IDE 文档（含未保存文本）创建快照并提交扫描。"""
        if source not in ("ide_vscode", "ide_intellij"):
            raise ScanError("INVALID_SCAN_SOURCE", "IDE 扫描来源非法")
        if not isinstance(text, str):
            raise ScanError("INVALID_DOCUMENT_TEXT", "文档内容必须为文本")
        resolved_mode = _validate_mode(mode)
        self._ensure_mode_allowed(resolved_mode)
        resolved_rules = _validate_rules(rules)
        resolved_max_findings = _validate_max_findings(max_findings)
        resolved_backend = _validate_agent_backend(agent_backend)
        resolved_cost, resolved_calls = _validate_budget(max_cost_cny, max_llm_calls)
        if resolved_mode == "deep_scan":
            resolved_cost = DEEP_SCAN_MAX_COST_CNY if resolved_cost is None else resolved_cost
            resolved_calls = min(
                DEEP_SCAN_MAX_BLOCKS if resolved_calls is None else resolved_calls,
                DEEP_SCAN_MAX_BLOCKS,
            )
        resolved_timeout = _validate_timeout(timeout_s, self.default_timeout_s)
        root_path = self._validate_project_root(project_root)
        canonical = self._canonical_ide_path(file_path)
        if selection is not None:
            try:
                selection = parse_line_range(selection[0], selection[1])
            except ValueError as exc:
                raise ScanError("INVALID_LINE_RANGE", "选区行号非法") from exc
        # 验证真实路径不越界（仅校验路径关系，不读取磁盘内容）。
        self._ensure_inside_root(root_path, canonical)
        target_mode = "whole_file"
        prepared = build_snapshot_file_from_text(
            canonical,
            text,
            is_dirty=bool(is_dirty),
            selection=selection,
            target_mode=target_mode,
            limits=self.limits,
            size_bytes=len(text.encode("utf-8", errors="surrogatepass")),
        )
        snapshot_file = prepared.file
        root_name = root_path.name or "ide-project"
        version_text = str(document_version) if document_version is not None else ""
        revision = (
            f"doc-v{version_text}-{snapshot_file.content_hash[:12]}"
            if version_text
            else (snapshot_file.content_hash[:12] or "unsaved-document")
        )
        scan_id = self._new_scan_id()
        scope = "selection" if selection is not None else "file"
        target_scope = "selection" if selection is not None else "whole_file"
        snapshot = ScanSnapshot(
            scan_id=scan_id,
            source=source,
            repo=repo_label or root_name,
            project_root=root_name,
            revision=revision,
            scope=scope,
            target_scope=target_scope,
            files=(snapshot_file,),
            primary_file=canonical,
            content_hash=snapshot_file.content_hash,
            is_dirty=bool(is_dirty),
            expires_at=iso_after(self.limits.source_cache_ttl_s),
            limits=self.limits,
        )
        record = self._prepare_record(
            source=source,
            scope=scope,
            revision=revision,
            mode=resolved_mode,
            allowed_rules=resolved_rules,
            max_findings=resolved_max_findings,
            agent_backend=resolved_backend,
            max_cost_cny=resolved_cost,
            max_llm_calls=resolved_calls,
            timeout_s=resolved_timeout,
            snapshot=snapshot,
        )
        return self.get_scan(record.scan_id)  # type: ignore[return-value]

    def create_github_scan(
        self,
        repo_input: str,
        *,
        ref: str | None = None,
        directory: str | None = None,
        rules: Sequence[str] | None = None,
        mode: str = "rules_fast",
        max_findings: int = _DEFAULT_MAX_FINDINGS,
        agent_backend: str = "offline",
        max_cost_cny: float | None = None,
        max_llm_calls: int | None = None,
        timeout_s: float | None = None,
        api_base_url: str | None = None,
        http_timeout_s: float | None = None,
        transport: Any | None = None,
        auth_mode: str = "public",
        auth_provider: Any | None = None,
    ) -> dict[str, Any]:
        """校验 GitHub 仓库输入与认证配置并创建异步扫描任务（获取/解压在 worker preparing 阶段）。"""
        from ..integrations.github_auth import auth_mode_label, normalize_repo_auth_mode
        from ..integrations.github_repo import (
            DEFAULT_GITHUB_API_BASE_URL,
            parse_github_repo_input,
            validate_github_ref,
            validate_repo_subpath,
        )

        owner, repo = parse_github_repo_input(repo_input)
        resolved_ref = validate_github_ref(ref) if ref is not None and str(ref).strip() else None
        resolved_path = validate_repo_subpath(directory)
        resolved_auth_mode = normalize_repo_auth_mode(auth_mode)
        if auth_provider is not None:
            resolved_auth_mode = normalize_repo_auth_mode(getattr(auth_provider, "mode", resolved_auth_mode))
            full_name_for_auth = f"{owner}/{repo}"
            auth_provider.validate_repo(full_name_for_auth)
            missing_auth = auth_provider.missing_config()
            if missing_auth:
                from ..scan.models import SourceFetchError

                raise SourceFetchError(
                    "GITHUB_AUTH_CONFIG_MISSING",
                    "GitHub 仓库访问认证配置不完整，请先在设置中补齐：" + "、".join(missing_auth),
                    status_code=403,
                    details={"missing": missing_auth},
                )
        resolved_mode = _validate_mode(mode)
        self._ensure_mode_allowed(resolved_mode)
        resolved_rules = _validate_rules(rules)
        resolved_max_findings = _validate_max_findings(max_findings)
        resolved_backend = _validate_agent_backend(agent_backend)
        resolved_cost, resolved_calls = _validate_budget(max_cost_cny, max_llm_calls)
        if resolved_mode == "deep_scan":
            resolved_cost = DEEP_SCAN_MAX_COST_CNY if resolved_cost is None else resolved_cost
            resolved_calls = min(
                DEEP_SCAN_MAX_BLOCKS if resolved_calls is None else resolved_calls,
                DEEP_SCAN_MAX_BLOCKS,
            )
        resolved_timeout = _validate_timeout(timeout_s, self.default_timeout_s)
        scan_id = self._new_scan_id()
        full_name = f"{owner}/{repo}"
        scope = "repository" if resolved_path is None else "folder"
        target_scope = "repository" if resolved_path is None else "folder"
        meta = {
            "scan_id": scan_id,
            "source": "github_repo",
            "repo": full_name,
            "project_root": full_name,
            "revision": resolved_ref or "default-branch",
            "scope": scope,
            "target_scope": target_scope,
            "primary_file": "",
            "content_hash": "",
            "manifest_hash": "",
            "is_dirty": False,
            "auth_mode": resolved_auth_mode,
            "auth_label": auth_mode_label(resolved_auth_mode),
        }
        record = _ScanRecord(
            scan_id=scan_id,
            source="github_repo",
            scope=scope,
            revision=resolved_ref or "default-branch",
            mode=resolved_mode,
            created_at=utc_now_iso(),
            allowed_rules=resolved_rules,
            max_findings=resolved_max_findings,
            agent_backend=resolved_backend,
            max_cost_cny=resolved_cost,
            max_llm_calls=resolved_calls,
            timeout_s=resolved_timeout,
            snapshot=None,
            snapshot_meta=meta,
            buffer=EventBuffer(scan_id, max_events=self.max_events),
            expires_at=iso_after(self.limits.source_cache_ttl_s),
            github_repo=full_name,
            github_ref=resolved_ref,
            github_path=resolved_path,
            github_auth_mode=resolved_auth_mode,
            github_auth_label=auth_mode_label(resolved_auth_mode),
            model=(
                {"provider": "rules", "name": "deterministic-rules-engine", "temperature": 0.0}
                if resolved_mode == "rules_fast"
                else {"provider": "offline-stub", "name": "deterministic-offline-stub", "temperature": 0.0}
            ),
            backend_kind="rules" if resolved_mode == "rules_fast" else "offline_stub",
        )
        # 允许单任务级覆盖（仅内部测试/受信调用使用，不来自用户请求体）。
        if (
            api_base_url is not None
            or http_timeout_s is not None
            or transport is not None
            or auth_provider is not None
        ):
            record_override = {
                "api_base_url": api_base_url or self.github_api_base_url or DEFAULT_GITHUB_API_BASE_URL,
                "http_timeout_s": float(http_timeout_s) if http_timeout_s is not None else self.github_http_timeout_s,
                "transport": transport if transport is not None else self.github_transport,
            }
            setattr(record, "_github_override", record_override)
        if auth_provider is not None:
            setattr(record, "_github_auth_provider", auth_provider)
        with self._lock:
            self._prune_records_locked()
            self._records[scan_id] = record
            self._persist_locked(record)
            self._pending.append(scan_id)
            self._condition.notify_all()
        self._ensure_workers()
        return self.get_scan(scan_id)  # type: ignore[return-value]

    @staticmethod
    def _validate_project_root(project_root: Any) -> Path:
        if not isinstance(project_root, str) or not project_root.strip():
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录不能为空")
        cleaned = project_root.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录包含非法字符")
        try:
            root = Path(cleaned).expanduser()
            if root.is_symlink():
                raise ScanError("SYMLINK_NOT_ALLOWED", "项目根目录不允许为符号链接")
            resolved = root.resolve(strict=True)
        except ScanError:
            raise
        except OSError as exc:
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录不存在或不可访问", status_code=422) from exc
        if not resolved.is_dir():
            raise ScanError("INVALID_PROJECT_ROOT", "项目根目录必须是目录")
        return resolved

    @staticmethod
    def _canonical_ide_path(file_path: Any) -> str:
        if not isinstance(file_path, str) or not file_path.strip():
            raise ScanError("INVALID_IDE_FILE_PATH", "IDE 文件路径不能为空")
        try:
            return canonical_repo_path(file_path.strip())
        except (ValueError, TypeError) as exc:
            raise ScanError("INVALID_IDE_FILE_PATH", "IDE 文件路径必须为项目内相对 POSIX 路径") from exc

    @staticmethod
    def _ensure_inside_root(root: Path, canonical: str) -> None:
        try:
            candidate = (root / canonical).resolve(strict=False)
        except OSError as exc:
            raise ScanError("INVALID_IDE_FILE_PATH", "IDE 文件路径非法") from exc
        if candidate != root and root not in candidate.parents:
            raise ScanError("PATH_OUTSIDE_ROOT", "IDE 文件路径超出项目根目录")
        # 已存在的文件若为符号链接且解析后越界，同样拒绝。
        try:
            original = root / canonical
            if original.is_symlink():
                raise ScanError("PATH_OUTSIDE_ROOT", "IDE 文件路径不允许通过符号链接越界")
        except OSError:
            pass

    # ------------------------------------------------------------------ 队列/执行
    def _worker_loop(self) -> None:
        while True:
            with self._condition:
                while not self._pending and not self._stopping:
                    self._condition.wait(0.5)
                if self._stopping and not self._pending:
                    return
                if not self._pending:
                    continue
                scan_id = self._pending.popleft()
                record = self._records.get(scan_id)
                if record is None:
                    continue
                if record.cancel_requested:
                    record.started = True
                    self._finalize_cancelled_locked(record)
                    continue
                record.started = True
            self._run_record(record)

    def _fetch_github_snapshot(self, record: _ScanRecord, deadline: float | None = None) -> ScanSnapshot:
        """在 worker preparing 阶段拉取并安全解压公开仓库归档到内存快照。"""
        from ..integrations.github_auth import auth_mode_label
        from ..integrations.github_repo import DEFAULT_GITHUB_API_BASE_URL, load_github_source

        override = getattr(record, "_github_override", None) or {}
        api_base = override.get("api_base_url") or self.github_api_base_url or DEFAULT_GITHUB_API_BASE_URL
        timeout_s = override.get("http_timeout_s") if override.get("http_timeout_s") is not None else self.github_http_timeout_s
        transport = override.get("transport") if "transport" in override else self.github_transport
        auth_provider = getattr(record, "_github_auth_provider", None)
        ca_bundle = None
        if callable(self.github_ca_bundle_provider):
            try:
                ca_bundle = self.github_ca_bundle_provider()
            except Exception:  # noqa: BLE001 - 配置读取失败时回退默认证书库
                ca_bundle = None
        try:
            source = load_github_source(
                record.github_repo or "",
                ref=record.github_ref,
                directory=record.github_path,
                limits=self.limits,
                api_base_url=api_base,
                timeout_s=timeout_s,
                transport=transport,
                auth_provider=auth_provider,
                auth_mode=record.github_auth_mode,
                ca_bundle=ca_bundle,
            )
        finally:
            if auth_provider is not None:
                close_provider = getattr(auth_provider, "close", None)
                if callable(close_provider):
                    try:
                        close_provider()
                    except Exception:  # noqa: BLE001
                        pass
                setattr(record, "_github_auth_provider", None)
        self._check_cancelled(record, deadline)
        snapshot = ScanSnapshot(
            scan_id=record.scan_id,
            source="github_repo",
            repo=source.repo,
            project_root=source.project_root,
            revision=source.revision,
            scope=source.scope,
            target_scope=source.target_scope,
            files=source.files,
            primary_file=source.primary_file,
            content_hash=source.content_hash,
            is_dirty=False,
            expires_at=iso_after(self.limits.source_cache_ttl_s),
            limits=self.limits,
            warnings=source.warnings,
        )
        metadata = snapshot.to_metadata()
        metadata["auth_mode"] = source.auth_mode
        metadata["private"] = bool(source.private)
        metadata["auth_label"] = auth_mode_label(source.auth_mode)
        with self._lock:
            record.scope = source.scope
            record.revision = source.revision
            record.github_auth_mode = source.auth_mode
            record.github_auth_label = auth_mode_label(source.auth_mode)
            record.github_private = bool(source.private)
            record.snapshot = snapshot
            record.snapshot_meta = metadata
            record.progress = self._init_progress(snapshot)
            record.stats = compute_stats(record.progress.values()).to_dict()
            record.warnings = list(source.warnings)
            record.expires_at = snapshot.expires_at
            record.source_available = True
            self._persist_locked(record)
        return snapshot

    def _run_record(self, record: _ScanRecord) -> None:
        deadline = time.monotonic() + float(record.timeout_s)
        backend: Any | None = None
        result: ScanRunResult | None = None
        try:
            with self._lock:
                if record.cancel_requested:
                    raise ScanCancelled()
                self._set_status_locked(record, "preparing")
                snapshot = record.snapshot
            if snapshot is None:
                if record.source == "github_repo" and record.github_repo:
                    snapshot = self._fetch_github_snapshot(record, deadline)
                else:
                    raise ScanError("SOURCE_NOT_AVAILABLE", "扫描快照不可用", status_code=410)
            with self._lock:
                self._check_cancelled(record, deadline)
                self._set_status_locked(record, "indexing")
                self._set_status_locked(record, "scanning")
            if record.mode in ("agent_review", "deep_scan"):
                try:
                    backend = self.backend_factory(record.agent_backend == "live")
                except LLMConfigError as exc:
                    raise ScanError(
                        "LLM_NOT_CONFIGURED",
                        "LLM 后端未配置或不可用；请配置环境变量或使用离线 stub",
                        status_code=503,
                    ) from exc
            result = scan_snapshot(
                snapshot,
                allowed_rules=record.allowed_rules,
                mode=record.mode,
                max_findings=record.max_findings,
                backend=backend,
                emit=lambda event, data: self._scanner_emit(record, event, data),
                cancel_check=lambda: self._check_cancelled(record, deadline),
                max_llm_calls=record.max_llm_calls,
                max_cost_cny=record.max_cost_cny,
            )
            with self._lock:
                self._check_cancelled(record, deadline)
            self._finalize_success(record, result)
        except ScanCancelled:
            with self._lock:
                self._finalize_cancelled_locked(record)
        except _ScanTimeout:
            with self._lock:
                self._finalize_failed_locked(
                    record,
                    code="SCAN_TIMEOUT",
                    message=f"扫描超过时间上限（{record.timeout_s:g} 秒），已终止并清理临时快照",
                )
        except ScanError as exc:
            with self._lock:
                self._finalize_failed_locked(record, code=exc.code, message=exc.message)
        except Exception:  # noqa: BLE001 - 不向事件/响应泄漏异常细节或源码
            with self._lock:
                self._finalize_failed_locked(record, code="SCAN_FAILED", message="扫描执行失败")
        finally:
            if backend is not None:
                try:
                    close = getattr(backend, "close", None)
                    if callable(close):
                        close()
                except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                    pass
            with self._lock:
                if record.buffer is not None:
                    record.buffer.close()

    def _finalize_success(self, record: _ScanRecord, result: ScanRunResult) -> None:
        with self._lock:
            record.progress = {item.file_path: item for item in result.progress}
            record.stats = result.stats_dict()
            record.timeline = [copy.deepcopy(dict(item)) for item in result.timeline]
            record.model = copy.deepcopy(result.model)
            record.prompt_hash = result.prompt_hash
            record.backend_kind = result.backend_kind
            record.llm_called = bool(result.llm_called)
            record.report = copy.deepcopy(result.report)
            record.warnings = list(result.warnings)
            record.reporter_audit = copy.deepcopy(result.reporter_audit)
            report_status = str(result.report.get("status") or "failed")
            record.degraded = bool(result.report.get("degraded"))
            record.degrade_reason = result.report.get("degrade_reason")
            report_id = str(result.report.get("run_id") or "")
            try:
                stored_id = self.store.put(
                    result.report,
                    diff_hash=record.snapshot.manifest_hash() if record.snapshot is not None else None,
                )
                if isinstance(stored_id, str) and stored_id:
                    report_id = stored_id
            except Exception as exc:  # noqa: BLE001
                # 存储失败：记录错误并清理源码，但不暴露底层异常。
                del exc
                self._finalize_failed_locked(
                    record,
                    code="STORAGE_ERROR",
                    message="扫描结果保存失败",
                    persist=False,
                )
                return
            record.report_id = report_id or None
            record.finished_at = utc_now_iso()
            record.finished_monotonic = time.monotonic()
            if report_status == "degraded":
                record.status = "degraded"
            elif report_status == "failed":
                record.status = "failed"
                record.error_code = "SCAN_FAILED"
                record.error_message = str(result.report.get("degrade_reason") or "扫描失败")
            else:
                record.status = "completed"
            record.cancel_requested = False
            if record.status in ("completed", "degraded"):
                record.expires_at = iso_after(self.limits.source_cache_ttl_s)
                if record.snapshot is not None:
                    record.snapshot = replace(record.snapshot, expires_at=record.expires_at)
                record.source_available = record.snapshot is not None
            else:
                self._cleanup_source_locked(record)
                record.expires_at = ""
            self._persist_locked(record)
            elapsed_ms = int((time.monotonic() - record.created_monotonic) * 1000.0)
            budget_info = self._budget_info(record)
            model_info = record.model if isinstance(record.model, dict) else {}
            adapter_info = model_info.get("adapter") if isinstance(model_info.get("adapter"), dict) else {}
            self._structured_log(
                "scan_completed",
                level="warning" if record.status == "degraded" else "info",
                scan_id=record.scan_id,
                source=record.source,
                mode=record.mode,
                status=record.status,
                report_id=record.report_id,
                elapsed_ms=elapsed_ms,
                candidates=int((record.stats or {}).get("candidates", 0) or 0),
                confirmed=int((record.stats or {}).get("confirmed", 0) or 0),
                skipped_files=int((record.stats or {}).get("skipped_files", 0) or 0),
                degraded=bool(record.degraded),
                degrade_reason=record.degrade_reason,
                llm_called=bool(record.llm_called),
                llm_calls=int(budget_info.get("llm_calls", 0) or 0),
                cost_cny=float(budget_info.get("cost_cny", 0.0) or 0.0),
                model=model_info.get("name"),
                adapter=adapter_info.get("adapter"),
                tier=adapter_info.get("tier"),
            )
            self._emit_locked(
                record,
                "scan_completed",
                {
                    "scan_id": record.scan_id,
                    "status": record.status,
                    "report_id": record.report_id,
                    "stats": copy.deepcopy(record.stats),
                    "degraded": bool(record.degraded),
                    "degrade_reason": record.degrade_reason,
                    "mode": record.mode,
                    "backend_kind": record.backend_kind,
                    "llm_called": bool(record.llm_called),
                    "model": copy.deepcopy(record.model),
                    "prompt_hash": record.prompt_hash,
                    "elapsed_ms": elapsed_ms,
                    "warnings": list(record.warnings),
                    "expires_at": record.expires_at,
                },
            )
            if record.buffer is not None:
                record.buffer.close()

    def _finalize_cancelled_locked(self, record: _ScanRecord) -> None:
        if record.status == "cancelled":
            return
        record.cancel_requested = True
        record.cancelled = True
        record.finished_at = utc_now_iso()
        record.finished_monotonic = time.monotonic()
        record.status = "cancelled"
        record.expires_at = ""
        self._cleanup_source_locked(record)
        self._persist_locked(record)
        elapsed_ms = int((time.monotonic() - record.created_monotonic) * 1000.0)
        self._structured_log(
            "scan_cancelled",
            level="warning",
            scan_id=record.scan_id,
            source=record.source,
            mode=record.mode,
            status="cancelled",
            elapsed_ms=elapsed_ms,
        )
        self._emit_locked(
            record,
            "scan_cancelled",
            {
                "scan_id": record.scan_id,
                "status": "cancelled",
                "elapsed_ms": elapsed_ms,
                "message": "扫描已取消，临时快照已清理",
            },
        )
        if record.buffer is not None:
            record.buffer.close()

    def _finalize_failed_locked(
        self,
        record: _ScanRecord,
        *,
        code: str,
        message: str,
        persist: bool = True,
    ) -> None:
        record.status = "failed"
        record.error_code = code
        record.error_message = message
        record.finished_at = utc_now_iso()
        record.finished_monotonic = time.monotonic()
        record.expires_at = ""
        self._cleanup_source_locked(record)
        if persist:
            self._persist_locked(record)
        elapsed_ms = int((time.monotonic() - record.created_monotonic) * 1000.0)
        self._structured_log(
            "scan_failed",
            level="error",
            scan_id=record.scan_id,
            source=record.source,
            mode=record.mode,
            status="failed",
            code=code,
            elapsed_ms=elapsed_ms,
        )
        self._emit_locked(
            record,
            "error",
            {
                "scan_id": record.scan_id,
                "code": code,
                "message": message,
                "status": "failed",
                "elapsed_ms": elapsed_ms,
            },
        )
        if record.buffer is not None:
            record.buffer.close()

    # ------------------------------------------------------------------ 查询/取消
    def cancel_scan(self, scan_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._records.get(str(scan_id))
            if record is None:
                persisted = self._get_persisted_locked(str(scan_id))
                if persisted is None:
                    raise ScanError("SCAN_NOT_FOUND", "扫描任务不存在", status_code=404)
                return persisted
            if record.status in TERMINAL_STATUSES:
                return self._serialize_record_locked(record)
            record.cancel_requested = True
            if not record.started and record.status == "queued":
                # 尚未开始执行：移出队列并立即标记取消，不占用后续任务。
                try:
                    self._pending.remove(record.scan_id)
                except ValueError:
                    pass
                record.started = True
                self._finalize_cancelled_locked(record)
            else:
                self._persist_locked(record)
            return self._serialize_record_locked(record)

    def get_scan(self, scan_id: str) -> dict[str, Any] | None:
        self.cleanup_expired()
        key = str(scan_id)
        with self._lock:
            record = self._records.get(key)
            if record is not None:
                return self._serialize_record_locked(record)
            return self._get_persisted_locked(key)

    def get_event_buffer(self, scan_id: str) -> EventBuffer | None:
        with self._lock:
            record = self._records.get(str(scan_id))
            return record.buffer if record is not None else None

    def get_record_status(self, scan_id: str) -> dict[str, Any] | None:
        return self.get_scan(scan_id)

    def _serialize_record_locked(self, record: _ScanRecord) -> dict[str, Any]:
        progress_items = sorted(record.progress.values(), key=lambda entry: entry.file_path)
        elapsed_ms = (
            int((record.finished_monotonic - record.created_monotonic) * 1000.0)
            if record.finished_monotonic is not None
            else int((time.monotonic() - record.created_monotonic) * 1000.0)
        )
        meta = copy.deepcopy(record.snapshot_meta)
        files_payload = [item.to_dict(include_line_states=True) for item in progress_items]
        payload: dict[str, Any] = {
            "scan_id": record.scan_id,
            "source": record.source,
            "scope": record.scope,
            "target_scope": meta.get("target_scope", record.scope),
            "mode": record.mode,
            "experimental": record.mode == "deep_scan",
            "status": record.status,
            "created_at": record.created_at,
            "finished_at": record.finished_at,
            "report_id": record.report_id,
            "repo": meta.get("repo", ""),
            "project_root": meta.get("project_root", ""),
            "revision": meta.get("revision", record.revision),
            "auth_mode": (
                record.github_auth_mode
                if record.source == "github_repo"
                else None
            ),
            "auth_label": (
                record.github_auth_label
                if record.source == "github_repo"
                else None
            ),
            "private": bool(record.github_private) if record.source == "github_repo" else None,
            "primary_file": meta.get("primary_file", ""),
            "content_hash": meta.get("content_hash", ""),
            "manifest_hash": meta.get("manifest_hash", ""),
            "is_dirty": bool(meta.get("is_dirty", False)),
            "snapshot": meta,
            "files": files_payload,
            "progress": {
                "phase": record.status,
                "current_file": record.current_file,
                "elapsed_ms": elapsed_ms,
                "files": files_payload,
                "stats": copy.deepcopy(record.stats),
            },
            "stats": copy.deepcopy(record.stats),
            "summary": copy.deepcopy((record.report or {}).get("summary") or {}),
            "report": copy.deepcopy(record.report) if record.report is not None else None,
            "timeline": copy.deepcopy(record.timeline),
            "model": copy.deepcopy(record.model),
            "backend_kind": record.backend_kind,
            "llm_called": bool(record.llm_called),
            "prompt_hash": record.prompt_hash,
            "allowed_rules": list(record.allowed_rules) if record.allowed_rules is not None else None,
            "max_findings": record.max_findings,
            "agent_backend": record.agent_backend,
            "degraded": bool(record.degraded),
            "degrade_reason": record.degrade_reason,
            "cancelled": bool(record.cancelled),
            "cancel_requested": bool(record.cancel_requested),
            "error": (
                {"code": record.error_code, "message": record.error_message}
                if record.error_code
                else None
            ),
            "warnings": list(record.warnings),
            "reporter_audit": copy.deepcopy(record.reporter_audit),
            "budget": self._budget_info(record),
            "expires_at": record.expires_at,
            "source_available": bool(record.source_available and record.snapshot is not None),
            "source_cleaned": bool(record.source_cleaned),
        }
        return payload

    def _get_persisted_locked(self, scan_id: str) -> dict[str, Any] | None:
        if self._repository is None:
            return None
        try:
            row = self._repository.get_scan_run(scan_id)
        except StorageError:
            return None
        if row is None:
            return None
        summary = row.get("summary") if isinstance(row.get("summary"), dict) else {}
        report: dict[str, Any] | None = None
        report_id = row.get("report_id")
        if report_id:
            try:
                report = self.store.get(str(report_id))
            except Exception:  # noqa: BLE001
                report = None
        meta = summary.get("scan") if isinstance(summary.get("scan"), dict) else {}
        files = summary.get("files") if isinstance(summary.get("files"), list) else []
        stats = summary.get("stats") if isinstance(summary.get("stats"), dict) else {}
        timeline = summary.get("timeline") if isinstance(summary.get("timeline"), list) else []
        error = summary.get("error") if isinstance(summary.get("error"), dict) else None
        elapsed_ms = 0
        if row.get("created_at") and row.get("finished_at"):
            created = self._parse_iso(str(row.get("created_at")))
            finished = self._parse_iso(str(row.get("finished_at")))
            if created is not None and finished is not None:
                elapsed_ms = max(0, int((finished - created).total_seconds() * 1000.0))
        payload: dict[str, Any] = {
            "scan_id": row.get("scan_id"),
            "source": row.get("source"),
            "scope": row.get("scope"),
            "target_scope": meta.get("target_scope", row.get("scope")),
            "mode": row.get("mode"),
            "experimental": row.get("mode") == "deep_scan",
            "status": row.get("status"),
            "created_at": row.get("created_at"),
            "finished_at": row.get("finished_at"),
            "report_id": report_id,
            "repo": meta.get("repo", ""),
            "project_root": meta.get("project_root", ""),
            "revision": row.get("revision") or meta.get("revision", ""),
            "primary_file": meta.get("primary_file", ""),
            "content_hash": meta.get("content_hash", ""),
            "manifest_hash": meta.get("manifest_hash", ""),
            "is_dirty": bool(meta.get("is_dirty", False)),
            "snapshot": meta,
            "files": files,
            "progress": {
                "phase": row.get("status"),
                "current_file": "",
                "elapsed_ms": elapsed_ms,
                "files": files,
                "stats": stats,
            },
            "stats": stats,
            "summary": copy.deepcopy((report or {}).get("summary") or summary.get("report_summary") or {}),
            "report": report,
            "timeline": timeline,
            "model": summary.get("model") or {},
            "backend_kind": summary.get("backend_kind") or "rules",
            "llm_called": bool(summary.get("llm_called", False)),
            "prompt_hash": summary.get("prompt_hash") or "",
            "allowed_rules": summary.get("allowed_rules"),
            "max_findings": self._safe_int(summary.get("max_findings"), _DEFAULT_MAX_FINDINGS),
            "agent_backend": summary.get("agent_backend") or "offline",
            "degraded": bool(summary.get("degraded", False)),
            "degrade_reason": summary.get("degrade_reason"),
            "cancelled": bool(summary.get("cancelled", False) or row.get("status") == "cancelled"),
            "cancel_requested": False,
            "error": error,
            "warnings": summary.get("warnings") if isinstance(summary.get("warnings"), list) else [],
            "reporter_audit": summary.get("reporter_audit") or {},
            "budget": summary.get("budget") or {
                "max_cost_cny": None,
                "max_llm_calls": None,
                "cost_cny": 0.0,
                "llm_calls": 0,
                "exceeded": False,
            },
            "expires_at": summary.get("expires_at") or "",
            "source_available": False,
            "source_cleaned": True,
            "interrupted": bool(summary.get("interrupted", False)),
        }
        return payload

    # ------------------------------------------------------------------ 源码查看
    def get_code_chunk(
        self,
        scan_id: str,
        file_path: str,
        *,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> dict[str, Any]:
        """返回只读代码查看器所需的分块源码与逐行状态（不写库、不写事件）。"""
        self.cleanup_expired()
        with self._lock:
            record = self._records.get(str(scan_id))
            if record is None:
                if self._get_persisted_locked(str(scan_id)) is None:
                    raise ScanError("SCAN_NOT_FOUND", "扫描任务不存在", status_code=404)
                raise ScanError(
                    "SOURCE_EXPIRED",
                    "扫描源码快照已清理或过期，请重新扫描",
                    status_code=410,
                )
            if record.snapshot is None:
                raise ScanError(
                    "SOURCE_EXPIRED",
                    "扫描源码快照已清理或过期，请重新扫描",
                    status_code=410,
                )
            snapshot = record.snapshot
            try:
                canonical = canonical_repo_path(file_path)
            except (ValueError, TypeError) as exc:
                raise ScanError("INVALID_FILE_PATH", "文件路径非法", status_code=422) from exc
            item = snapshot.file_map().get(canonical)
            if item is None:
                raise ScanError("FILE_NOT_FOUND", "文件不在当前扫描快照中", status_code=404)
            progress = record.progress.get(canonical)
            if item.is_skipped or not item.supported:
                return {
                    "scan_id": record.scan_id,
                    "file_path": canonical,
                    "content_hash": item.content_hash,
                    "is_dirty": bool(item.is_dirty),
                    "language": item.language,
                    "supported": False,
                    "skip_reason": item.skip_reason,
                    "skip_reason_label": (item.metadata().get("skip_reason_label") or ""),
                    "total_lines": 0,
                    "target_line_count": 0,
                    "start_line": 0,
                    "end_line": 0,
                    "lines": [],
                    "has_more": False,
                    "source_expires_at": record.expires_at,
                }
            total = len(item.lines)
            if isinstance(start_line, bool) or not isinstance(start_line, int) or start_line < 1:
                raise ScanError("INVALID_LINE_RANGE", "start_line 必须为正整数")
            if end_line is None:
                end = min(total, start_line + self.limits.max_chunk_lines - 1)
            else:
                if isinstance(end_line, bool) or not isinstance(end_line, int):
                    raise ScanError("INVALID_LINE_RANGE", "end_line 必须为整数")
                if end_line < start_line:
                    raise ScanError("INVALID_LINE_RANGE", "end_line 不能小于 start_line")
                end = min(total, end_line)
            if start_line > total:
                raise ScanError("INVALID_LINE_RANGE", "start_line 超出文件行数")
            max_chunk = self.limits.max_chunk_lines
            if end - start_line + 1 > max_chunk:
                end = start_line + max_chunk - 1
            lines: list[dict[str, Any]] = []
            for line_no in range(start_line, end + 1):
                state = progress.line_states.get(line_no) if progress is not None else None
                if state is None:
                    if line_no in item.target_lines:
                        if record.status in TERMINAL_STATUSES:
                            state_value, reason = "clean", ""
                        elif record.status in ("scanning", "verifying") and record.current_file == canonical:
                            state_value, reason = "scanning", ""
                        else:
                            state_value, reason = "pending", ""
                    else:
                        state_value, reason = "skipped", "not_target"
                else:
                    state_value, reason = state.state, state.reason
                lines.append(
                    {
                        "line": line_no,
                        "text": item.lines[line_no - 1],
                        "state": state_value,
                        "reason": reason,
                        "target": line_no in item.target_lines,
                    }
                )
            return {
                "scan_id": record.scan_id,
                "file_path": canonical,
                "content_hash": item.content_hash,
                "is_dirty": bool(item.is_dirty),
                "language": item.language,
                "supported": True,
                "skip_reason": None,
                "skip_reason_label": "",
                "total_lines": total,
                "target_line_count": len(item.target_lines),
                "start_line": start_line,
                "end_line": end,
                "lines": lines,
                "has_more": end < total,
                "source_expires_at": record.expires_at,
                "status": record.status,
                "stale": False,
            }


__all__ = ["ScanManager"]
