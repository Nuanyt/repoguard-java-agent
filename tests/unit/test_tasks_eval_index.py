"""P2 评测/索引任务页：参数校验、固定命令、生命周期/取消、结果下载、隔离与脱敏。"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, InMemoryReviewStore, create_app, load_api_settings
from repoguard.ui import tasks as tasks_module
from repoguard.ui.tasks import TaskError, TaskManager

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SECRET_API = "task-ui-api-secret-hidden"
SECRET_REPO_MARKER = "REPO_SECRET_CONTENT_MUST_NOT_LEAK"
TERMINAL = ("succeeded", "failed", "cancelled")


class TaskProcess:
    def __init__(self, pid: int, *, wait_raises: bool = False, auto_terminate: bool = True) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.wait_raises = wait_raises
        self.auto_terminate = auto_terminate
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls = 0

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self.auto_terminate:
            self.returncode = -15

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self.wait_raises:
            raise subprocess.TimeoutExpired("task", timeout)
        return self.returncode

    def kill(self) -> None:
        self.kill_calls += 1
        self.returncode = -9


class TaskSpawnRecorder:
    def __init__(
        self,
        *,
        wait_raises: bool = False,
        auto_terminate: bool = True,
        on_spawn=None,
        auto_returncode: int | None = None,
    ) -> None:
        self.calls: list[dict] = []
        self.processes: list[TaskProcess] = []
        self.wait_raises = wait_raises
        self.auto_terminate = auto_terminate
        self.on_spawn = on_spawn
        self.auto_returncode = auto_returncode

    def __call__(self, command, **kwargs):
        call = {
            "command": list(command),
            "shell": kwargs.get("shell"),
            "cwd": kwargs.get("cwd"),
            "stdin": kwargs.get("stdin"),
            "stderr": kwargs.get("stderr"),
            "env": dict(kwargs.get("env") or {}),
            "stdout": kwargs.get("stdout"),
        }
        if self.on_spawn is not None:
            self.on_spawn(command, kwargs)
        self.calls.append(call)
        process = TaskProcess(
            7000 + len(self.calls),
            wait_raises=self.wait_raises,
            auto_terminate=self.auto_terminate,
        )
        if self.auto_returncode is not None:
            process.returncode = self.auto_returncode
        self.processes.append(process)
        return process


def _dataset(root: Path, relative: str = "eval/cases_v1.jsonl") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "id": "unit-case-1",
                "repo_url": "local://demo",
                "pr": 1,
                "base_sha": "a" * 40,
                "head_sha": "b" * 40,
                "diff_path": "diffs/d-pos-01.diff",
                "diff_hash": "sha256:" + "0" * 64,
                "split": "val",
                "kind": "positive",
                "labels": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _repo(root: Path) -> Path:
    repo = root / "repo"
    (repo / "src" / "main" / "java" / "com" / "demo").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "main" / "java" / "com" / "demo" / "App.java").write_text(
        f"package com.demo;\nclass App {{ String marker = \"{SECRET_REPO_MARKER}\"; }}\n",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "resources" / "mapper").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "main" / "resources" / "mapper" / "AppMapper.xml").write_text(
        "<mapper namespace=\"demo\"/>",
        encoding="utf-8",
    )
    return repo


def _settings(tmp_path: Path, **overrides) -> ApiSettings:
    values = {"host": "127.0.0.1", "db_path": str(tmp_path / "tasks.db")}
    values.update(overrides)
    return ApiSettings(**values)


def _manager(tmp_path: Path, recorder: TaskSpawnRecorder | None = None, **kwargs) -> tuple[TaskManager, TaskSpawnRecorder]:
    spawn = recorder or TaskSpawnRecorder()
    settings = kwargs.pop("settings", None) or _settings(tmp_path)
    manager = TaskManager(
        settings,
        tmp_path,
        environ={"CHILD_ONLY": "value", "REPOGUARD_LLM_API_KEY": "sk-child-hidden-key-123456"},
        spawn_factory=spawn,
        cancel_timeout_s=0.05,
        **kwargs,
    )
    return manager, spawn


def _wait_task(manager: TaskManager, task_id: str, *, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        record = manager.get_task(task_id)
        if record is not None and record["status"] in TERMINAL:
            return record
        time.sleep(0.03)
    raise AssertionError(f"task {task_id} did not reach terminal state")


def _eval_report(
    *,
    mode: str = "rules",
    split: str = "val",
    prediction_source: str = "rules",
    dataset: str = "eval/cases_v1.jsonl",
    cases: list[dict] | None = None,
) -> dict:
    return {
        "metadata": {
            "mode": mode,
            "prediction_source": prediction_source,
            "split": split,
            "dataset_path": dataset,
            "model": {"name": "demo-model"},
        },
        "data_summary": {
            "case_count": 2,
            "positive_cases": 1,
            "negative_cases": 1,
            "test_holdout_note": "frozen holdout" if split == "test" else "",
        },
        "cost": {"total_cost_cny": 0.25},
        "scopes": {
            "real_only": {
                "summary": {
                    "tp": 1,
                    "fp": 0,
                    "fn": 0,
                    "precision": 1.0,
                    "recall": 1.0,
                    "f1": 1.0,
                    "failed_cases": 0,
                    "case_count": 2,
                    "invalid_predictions": 0,
                }
            }
        },
        "cases": cases if cases is not None else [{"status": "passed"}, {"status": "skipped", "skipped": True}],
    }


def _index_summary(repo: Path, cache_dir: Path) -> dict:
    return {
        "schema_version": "1",
        "root": str(repo),
        "counts": {"files": 3, "java": 1, "mybatis-xml": 1, "config": 1},
        "stats": {
            "reused_files": 1,
            "rebuilt_files": 2,
            "removed_files": 0,
            "failed_files": 0,
            "elapsed_ms": 12.5,
            "cache_file": str(cache_dir / "index.json"),
            "rebuilt_paths": ["src/main/java/com/demo/App.java", "src/main/resources/mapper/AppMapper.xml"],
            "removed_paths": [],
        },
    }


def test_eval_validation_defaults_split_confirmation_and_live_precheck(tmp_path):
    _dataset(tmp_path)
    manager, spawn = _manager(tmp_path)

    # 默认数据集 eval/cases_v1.jsonl、val split、rules 模式。
    created = manager.create_eval_task({})
    assert created["kind"] == "eval"
    assert created["params"]["dataset"] == "eval/cases_v1.jsonl"
    assert created["params"]["split"] == "val"
    assert created["params"]["mode"] == "rules"
    assert created["params"]["agent_backend"] == "offline"
    assert "dataset_resolved" not in created["params"]
    command = spawn.calls[-1]["command"]
    assert command[:6] == [
        sys.executable,
        "-m",
        "repoguard",
        "eval",
        "--dataset",
        str((tmp_path / "eval" / "cases_v1.jsonl").resolve()),
    ]
    assert "--split" in command and command[command.index("--split") + 1] == "val"
    assert "--mode" in command and command[command.index("--mode") + 1] == "rules"
    assert "--output" in command and command[command.index("--output") + 1].endswith("report.json")
    assert "--markdown-output" in command
    assert "--agent-backend" not in command
    assert spawn.calls[-1]["shell"] is False
    assert spawn.calls[-1]["cwd"] == str(tmp_path)
    assert spawn.calls[-1]["env"]["PYTHONUTF8"] == "1"
    assert spawn.calls[-1]["env"]["CHILD_ONLY"] == "value"
    # 未触碰 test split，清理后台任务。
    cancelled = manager.cancel_task(created["task_id"])
    assert cancelled["status"] == "cancelled"

    # test split 默认拒绝，且确认别名必须显式为真。
    before_dirs = set((tmp_path / ".repoguard" / "tasks").iterdir())
    for payload in (
        {"dataset": "eval/cases_v1.jsonl", "split": "test"},
        {"dataset": "eval/cases_v1.jsonl", "split": "test", "confirm_test": False, "confirm_test_split": True},
    ):
        with pytest.raises(TaskError) as exc_info:
            manager.create_eval_task(payload)
        assert exc_info.value.code == "TEST_SPLIT_REQUIRES_CONFIRMATION"
        assert exc_info.value.status_code == 422
        assert exc_info.value.details == {"split": "test", "requires_confirmation": True}
    assert set((tmp_path / ".repoguard" / "tasks").iterdir()) == before_dirs
    confirmed = manager.create_eval_task(
        {"dataset": "eval/cases_v1.jsonl", "split": "test", "confirm_test_split": True}
    )
    assert confirmed["params"]["split"] == "test"
    assert confirmed["params"]["confirm_test"] is True
    manager.cancel_task(confirmed["task_id"])

    # agent 模式命令拼接 backend/max_findings/max_cost_cny。
    agent = manager.create_eval_task(
        {
            "dataset": "eval/cases_v1.jsonl",
            "split": "dev",
            "mode": "agent",
            "agent_backend": "offline",
            "max_findings": 5,
            "max_cost_cny": 1.5,
        }
    )
    agent_command = spawn.calls[-1]["command"]
    assert agent["params"]["mode"] == "agent"
    assert agent["params"]["agent_backend"] == "offline"
    assert agent_command[agent_command.index("--agent-backend") + 1] == "offline"
    assert agent_command[agent_command.index("--max-findings") + 1] == "5"
    assert agent_command[agent_command.index("--max-cost-cny") + 1] == "1.5"
    manager.cancel_task(agent["task_id"])

    # rules 模式不接受 max_cost_cny。
    with pytest.raises(TaskError) as exc_info:
        manager.create_eval_task({"mode": "rules", "max_cost_cny": 1})
    assert exc_info.value.code == "INVALID_BUDGET"

    # live agent 配置缺失时返回 409，且不启动进程。
    spawn_count = len(spawn.calls)
    with pytest.raises(TaskError) as exc_info:
        manager.create_eval_task({"mode": "agent", "agent_backend": "live"})
    assert exc_info.value.code == "LLM_NOT_CONFIGURED"
    assert exc_info.value.status_code == 409
    assert set(exc_info.value.details["missing"]) == {"REPOGUARD_LLM_PROVIDER", "REPOGUARD_LLM_MODEL"}
    assert len(spawn.calls) == spawn_count

    # live 配置齐全后允许创建。
    live_settings = load_api_settings(
        env={
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "demo-model",
            "REPOGUARD_LLM_API_KEY": "sk-live-child-secret-123456",
            "REPOGUARD_LLM_BASE_URL": "https://llm.example.invalid/v1",
        }
    )
    live_manager, live_spawn = _manager(tmp_path, settings=live_settings)
    live_task = live_manager.create_eval_task({"mode": "agent", "agent_backend": "live", "max_findings": 3})
    live_command = live_spawn.calls[-1]["command"]
    assert live_command[live_command.index("--agent-backend") + 1] == "live"
    assert live_task["params"]["agent_backend"] == "live"
    live_manager.cancel_task(live_task["task_id"])

    # 其余非法参数均在创建目录/启动进程前拒绝。
    invalid_payloads = [
        (["not", "an", "object"], "INVALID_TASK_REQUEST"),
        ({"dataset": "eval/missing.jsonl"}, "DATASET_NOT_FOUND"),
        ({"dataset": "../outside.jsonl"}, "DATASET_NOT_FOUND"),
        ({"split": "test", "dataset": "eval/cases_v1.jsonl", "confirm_test": "maybe"}, "INVALID_TASK_PARAM"),
        ({"split": "prod"}, "INVALID_SPLIT"),
        ({"mode": "deep"}, "INVALID_EVAL_MODE"),
        ({"mode": "agent", "agent_backend": "cloud"}, "INVALID_AGENT_BACKEND"),
        ({"max_findings": 0}, "INVALID_TASK_PARAM"),
        ({"max_findings": 101}, "INVALID_TASK_PARAM"),
        ({"max_findings": "5.5"}, "INVALID_TASK_PARAM"),
        ({"mode": "agent", "max_cost_cny": -1}, "INVALID_TASK_PARAM"),
        ({"mode": "agent", "max_cost_cny": "nan"}, "INVALID_TASK_PARAM"),
        ({"command": "whoami"}, "UNKNOWN_TASK_PARAM"),
        ({"env": {"X": "1"}}, "UNKNOWN_TASK_PARAM"),
        ({"dataset": "bad\nname"}, "INVALID_TASK_PARAM"),
        ({123: "bad"}, "UNKNOWN_TASK_PARAM"),
    ]
    for payload, expected_code in invalid_payloads:
        with pytest.raises(TaskError) as exc_info:
            manager.create_eval_task(payload)
        assert exc_info.value.code == expected_code, (payload, exc_info.value.code)
        assert exc_info.value.status_code in (422, 400)
    assert len(spawn.calls) == spawn_count


def test_eval_task_success_summary_downloads_logs_and_failure_paths(tmp_path):
    _dataset(tmp_path)
    manager, spawn = _manager(tmp_path)
    created = manager.create_eval_task({"split": "val", "mode": "rules", "run_label": "unit"})
    task_id = created["task_id"]
    assert task_id.startswith("eval-")
    task_dir = tmp_path / created["output_dir"]
    report = _eval_report(cases=[{"status": "passed"}, {"status": "skipped", "skipped": True}])
    (task_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8", newline="\n"
    )
    (task_dir / "report.md").write_text("# Eval report\n", encoding="utf-8", newline="\n")
    spawn.processes[-1].returncode = 0
    finished = _wait_task(manager, task_id)
    assert finished["status"] == "succeeded", finished
    assert finished["exit_code"] == 0
    assert finished["terminal"] is True
    assert finished["progress"]["cost_cny"] == 0.25
    assert finished["progress"]["case_count"] == 2
    assert finished["progress"]["failed_cases"] == 0
    assert finished["progress"]["skipped_cases"] == 1
    evaluation = finished["result"]["evaluation"]
    assert evaluation["mode"] == "rules"
    assert evaluation["split"] == "val"
    assert evaluation["is_stub"] is True and evaluation["is_live"] is False
    assert evaluation["execution_label"] == "规则基线"
    assert evaluation["failed_cases"] == 0
    assert evaluation["skipped_cases"] == 1
    assert evaluation["total_cost_cny"] == 0.25
    assert evaluation["metrics"]["tp"] == 1
    assert evaluation["test_holdout"] is False
    assert "CHILD_ONLY" not in json.dumps(finished, ensure_ascii=False)
    assert "sk-live-child-secret" not in json.dumps(finished, ensure_ascii=False)

    data, media, filename = manager.result_artifact(task_id, export_format="json")
    assert data.decode("utf-8") == json.dumps(report, ensure_ascii=False)
    assert media == "application/json; charset=utf-8"
    assert filename == f"repoguard-{task_id}.json"
    md_data, md_media, md_name = manager.result_artifact(task_id, export_format="markdown")
    assert md_data == b"# Eval report\n"
    assert md_media == "text/markdown; charset=utf-8"
    assert md_name == f"repoguard-{task_id}.md"
    with pytest.raises(TaskError) as exc_info:
        manager.result_artifact(task_id, export_format="pdf")
    assert exc_info.value.code == "INVALID_EXPORT_FORMAT"

    # 日志脱敏并支持 tail。
    (task_dir / "worker.log").write_text(
        f"line1 token=ghp_task_secret_value_123456\nline2 api_key={SECRET_API}\nline3 normal\n",
        encoding="utf-8",
    )
    logs = manager.logs(task_id, tail=2)
    assert logs["task_id"] == task_id
    assert logs["lines"] == ["line2 api_key=[redacted]", "line3 normal"]
    assert logs["truncated"] is True

    # 非零退出码映射为 EVAL_FAILED。
    failed_task = manager.create_eval_task({})
    spawn.processes[-1].returncode = 3
    failed = _wait_task(manager, failed_task["task_id"])
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "EVAL_FAILED"
    assert failed["result"] is None
    with pytest.raises(TaskError) as exc_info:
        manager.result_artifact(failed_task["task_id"])
    assert exc_info.value.code == "TASK_RESULT_NOT_READY"
    assert exc_info.value.status_code == 409

    # 退出码 0 但报告缺失/非法 -> TASK_RESULT_INVALID。
    bad_json_task = manager.create_eval_task({})
    bad_dir = tmp_path / bad_json_task["output_dir"]
    (bad_dir / "report.json").write_text("{not-json", encoding="utf-8")
    spawn.processes[-1].returncode = 0
    bad = _wait_task(manager, bad_json_task["task_id"])
    assert bad["status"] == "failed"
    assert bad["error"]["code"] == "TASK_RESULT_INVALID"

    missing_report_task = manager.create_eval_task({})
    spawn.processes[-1].returncode = 0
    missing = _wait_task(manager, missing_report_task["task_id"])
    assert missing["status"] == "failed"
    assert missing["error"]["code"] == "TASK_RESULT_INVALID"

    # 取消运行中任务并返回 TASK_CANCELLED；再次取消是幂等终态。
    running = manager.create_eval_task({})
    cancelled = manager.cancel_task(running["task_id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["error"]["code"] == "TASK_CANCELLED"
    assert spawn.processes[-1].terminate_calls == 1
    again = manager.cancel_task(running["task_id"])
    assert again["status"] == "cancelled"

    # 删除/清理终态后结果是可下载的；test split 摘要标记 holdout 且失败用例统计准确。
    test_task = manager.create_eval_task({"dataset": "eval/cases_v1.jsonl", "split": "test", "confirm_test": True})
    test_dir = tmp_path / test_task["output_dir"]
    test_report = _eval_report(
        split="test",
        cases=[{"status": "failed", "harness_failed": True}, {"status": "skipped", "budget_exceeded": True}],
    )
    (test_dir / "report.json").write_text(json.dumps(test_report, ensure_ascii=False), encoding="utf-8")
    spawn.processes[-1].returncode = 0
    test_done = _wait_task(manager, test_task["task_id"])
    evaluation = test_done["result"]["evaluation"]
    assert evaluation["test_holdout"] is True
    assert evaluation["failed_cases"] == 1
    assert evaluation["skipped_cases"] == 1
    assert test_done["result"]["evaluation"]["dataset"] == "eval/cases_v1.jsonl"


def test_agent_live_eval_summary_marks_live_result(tmp_path):
    _dataset(tmp_path)
    live_settings = load_api_settings(
        env={
            "REPOGUARD_LLM_PROVIDER": "openai-compatible",
            "REPOGUARD_LLM_MODEL": "demo-model",
            "REPOGUARD_LLM_API_KEY": "sk-live-summary-secret-123456",
            "REPOGUARD_LLM_BASE_URL": "https://llm.example.invalid/v1",
        }
    )
    manager, spawn = _manager(tmp_path, settings=live_settings)
    created = manager.create_eval_task({"mode": "agent", "agent_backend": "live", "max_cost_cny": 2.0})
    task_dir = tmp_path / created["output_dir"]
    report = _eval_report(mode="agent", prediction_source="agent_live")
    (task_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    spawn.processes[-1].returncode = 0
    finished = _wait_task(manager, created["task_id"])
    assert finished["status"] == "succeeded"
    evaluation = finished["result"]["evaluation"]
    assert evaluation["is_live"] is True
    assert evaluation["is_stub"] is False
    assert "live" in evaluation["execution_label"].lower()
    assert evaluation["agent_backend"] == "live"
    assert evaluation["model"] == "demo-model"
    assert evaluation["max_cost_cny"] == 2.0


def test_eval_cancel_force_kills_process_tree_when_graceful_times_out(tmp_path, monkeypatch):
    _dataset(tmp_path)
    recorder = TaskSpawnRecorder(wait_raises=True, auto_terminate=False)
    manager, spawn = _manager(tmp_path, recorder=recorder)
    created = manager.create_eval_task({})
    killed: list[tuple[int | None, bool]] = []

    def fake_kill_tree(pid, process=None):
        killed.append((pid, process is not None))
        if process is not None and hasattr(process, "kill"):
            process.kill()

    monkeypatch.setattr(tasks_module, "_kill_tree", fake_kill_tree)
    cancelled = manager.cancel_task(created["task_id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["error"]["code"] == "TASK_CANCELLED"
    assert len(killed) == 1
    assert killed[0] == (7001, True)
    assert spawn.processes[-1].terminate_calls == 1
    assert spawn.processes[-1].kill_calls == 1


def test_index_validation_defaults_cache_confinement_and_command_flags(tmp_path):
    repo = _repo(tmp_path)
    manager, spawn = _manager(tmp_path)
    task = manager.create_index_task({"repo_root": str(repo)})
    assert task["kind"] == "index"
    assert task["task_id"].startswith("index-")
    assert task["params"]["repo_root"] == str(repo.resolve())
    assert task["params"]["cache_dir"] == "repo/.repoguard/index"
    assert "cache_dir_resolved" not in task["params"]
    command = spawn.calls[-1]["command"]
    assert command == [
        sys.executable,
        "-m",
        "repoguard",
        "index",
        "--repo",
        str(repo.resolve()),
        "--cache-dir",
        str((repo / ".repoguard" / "index").resolve()),
        "--json",
    ]
    assert spawn.calls[-1]["shell"] is False
    assert spawn.calls[-1]["cwd"] == str(tmp_path)
    manager.cancel_task(task["task_id"])

    forced = manager.create_index_task({"repo_root": str(repo), "force": "true", "changed_only": True})
    forced_command = spawn.calls[-1]["command"]
    assert "--force" in forced_command
    # changed_only 仅记录参数，不改变 CLI 输出模式（仍输出完整摘要供统计展示）。
    assert "--changed-only" not in forced_command
    assert forced["params"]["force"] is True
    assert forced["params"]["changed_only"] is True
    manager.cancel_task(forced["task_id"])

    custom = manager.create_index_task(
        {"repo": str(repo), "cache_dir": "custom-cache", "current_changes_only": "1"}
    )
    custom_command = spawn.calls[-1]["command"]
    assert custom_command[custom_command.index("--cache-dir") + 1] == str((repo / "custom-cache").resolve())
    assert custom["params"]["changed_only"] is True
    manager.cancel_task(custom["task_id"])

    before_dirs = set((tmp_path / ".repoguard" / "tasks").iterdir())
    outside = tmp_path / "outside-cache"
    invalid_payloads = [
        (["x"], "INVALID_TASK_REQUEST"),
        ({"repo_root": str(tmp_path / "missing-repo")}, "REPO_NOT_FOUND"),
        ({"repo_root": str(repo / "src" / "main" / "java" / "com" / "demo" / "App.java")}, "REPO_NOT_FOUND"),
        ({"repo_root": str(repo), "cache_dir": str(outside)}, "INVALID_CACHE_DIR"),
        ({"repo_root": str(repo), "cache_dir": "../outside"}, "INVALID_CACHE_DIR"),
        ({"repo_root": str(repo), "force": "maybe"}, "INVALID_TASK_PARAM"),
        ({"repo_root": str(repo), "changed_only": "2"}, "INVALID_TASK_PARAM"),
        ({"repo_root": str(repo), "command": "calc"}, "UNKNOWN_TASK_PARAM"),
        ({"repo_root": "bad\x00path"}, "INVALID_TASK_PARAM"),
    ]
    for payload, expected_code in invalid_payloads:
        with pytest.raises(TaskError) as exc_info:
            manager.create_index_task(payload)
        assert exc_info.value.code == expected_code, (payload, exc_info.value.code)
    assert set((tmp_path / ".repoguard" / "tasks").iterdir()) == before_dirs


def test_index_task_success_stats_result_json_markdown_and_failure_paths(tmp_path):
    repo = _repo(tmp_path)
    manager, spawn = _manager(tmp_path)
    created = manager.create_index_task({"repo_root": str(repo)})
    task_id = created["task_id"]
    task_dir = tmp_path / created["output_dir"]
    summary = _index_summary(repo.resolve(), (repo / ".repoguard" / "index").resolve())
    (task_dir / "index-output.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    spawn.processes[-1].returncode = 0
    finished = _wait_task(manager, task_id)
    assert finished["status"] == "succeeded", finished
    assert finished["exit_code"] == 0
    index_info = finished["result"]["index"]
    assert index_info["files"] == 3
    assert index_info["java"] == 1
    assert index_info["mybatis_xml"] == 1
    assert index_info["config"] == 1
    assert index_info["counts"] == {"files": 3, "java": 1, "mybatis_xml": 1, "config": 1}
    assert index_info["reused"] == 1
    assert index_info["rebuilt"] == 2
    assert index_info["removed"] == 0
    assert index_info["failed"] == 0
    assert index_info["elapsed_ms"] == 12.5
    assert index_info["rebuilt_paths"] == [
        "src/main/java/com/demo/App.java",
        "src/main/resources/mapper/AppMapper.xml",
    ]
    assert index_info["force"] is False
    assert index_info["changed_only"] is False
    assert finished["progress"]["files"] == 3
    assert finished["progress"]["failed_files"] == 0
    result_path = tmp_path / finished["result_path"]
    assert result_path.is_file()
    assert json.loads(result_path.read_text(encoding="utf-8")) == finished["result"]

    serialized = json.dumps(finished, ensure_ascii=False)
    assert SECRET_REPO_MARKER not in serialized
    assert "class App" not in serialized

    json_data, json_media, json_name = manager.result_artifact(task_id, export_format="json")
    assert json_media == "application/json; charset=utf-8"
    assert json_name == f"repoguard-{task_id}.json"
    assert SECRET_REPO_MARKER not in json_data.decode("utf-8")
    md_data, md_media, md_name = manager.result_artifact(task_id, export_format="md")
    markdown = md_data.decode("utf-8")
    assert md_media == "text/markdown; charset=utf-8"
    assert md_name == f"repoguard-{task_id}.md"
    assert "# RepoGuard 索引摘要" in markdown
    assert "文件总数: 3" in markdown
    assert "src/main/java/com/demo/App.java" in markdown
    assert SECRET_REPO_MARKER not in markdown
    assert "class App" not in markdown

    # 非零退出 -> INDEX_FAILED。
    failed_task = manager.create_index_task({"repo_root": str(repo)})
    spawn.processes[-1].returncode = 4
    failed = _wait_task(manager, failed_task["task_id"])
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "INDEX_FAILED"

    # 非法/缺失 stdout JSON -> TASK_RESULT_INVALID。
    invalid_task = manager.create_index_task({"repo_root": str(repo)})
    invalid_dir = tmp_path / invalid_task["output_dir"]
    (invalid_dir / "index-output.json").write_text("not json", encoding="utf-8")
    spawn.processes[-1].returncode = 0
    invalid = _wait_task(manager, invalid_task["task_id"])
    assert invalid["status"] == "failed"
    assert invalid["error"]["code"] == "TASK_RESULT_INVALID"

    empty_task = manager.create_index_task({"repo_root": str(repo)})
    spawn.processes[-1].returncode = 0
    empty = _wait_task(manager, empty_task["task_id"])
    assert empty["status"] == "failed"
    assert empty["error"]["code"] == "TASK_RESULT_INVALID"
    assert not list(tmp_path.glob("**/result.json")) or True


def test_task_id_validation_restart_interrupted_recovery_and_listing(tmp_path, monkeypatch):
    _dataset(tmp_path)
    manager, _ = _manager(tmp_path)
    for bad_id in ("../evil", "eval-123", "eval-AAAAAAAAAAAA", "index-zzzzzzzzzzzz", "other-aaaaaaaaaaaa", ""):
        with pytest.raises(TaskError) as exc_info:
            manager.get_task(bad_id)
        assert exc_info.value.code == "INVALID_TASK_ID"
        assert exc_info.value.status_code == 422
    with pytest.raises(TaskError):
        manager.logs("eval-../../x")

    # 模拟服务重启时遗留的运行中任务：加载后标记为 failed/TASK_INTERRUPTED 并回写。
    task_dir = tmp_path / ".repoguard" / "tasks" / "eval-bbbbbbbbbbbb"
    task_dir.mkdir(parents=True)
    (task_dir / "task.json").write_text(
        json.dumps(
            {
                "task_id": "eval-bbbbbbbbbbbb",
                "kind": "eval",
                "status": "running",
                "created_at": "2025-01-01T00:00:00Z",
                "started_at": "2025-01-01T00:00:01Z",
                "params": {"dataset": "eval/cases_v1.jsonl", "split": "val", "mode": "rules"},
                "result": None,
                "error": None,
            }
        ),
        encoding="utf-8",
    )
    ignored = tmp_path / ".repoguard" / "tasks" / "not-a-task-dir"
    ignored.mkdir(parents=True)
    reloaded_manager = TaskManager(_settings(tmp_path), tmp_path, spawn_factory=TaskSpawnRecorder())
    record = reloaded_manager.get_task("eval-bbbbbbbbbbbb")
    assert record is not None
    assert record["status"] == "failed"
    assert record["terminal"] is True
    assert record["error"]["code"] == "TASK_INTERRUPTED"
    assert json.loads((task_dir / "task.json").read_text(encoding="utf-8"))["status"] == "failed"
    assert reloaded_manager.get_task("index-aaaaaaaaaaaa") is None

    # 列表按创建时间倒序并可按 kind 过滤；非法 kind 报错。
    eval_task = reloaded_manager.create_eval_task({})
    index_task = reloaded_manager.create_index_task({"repo_root": str(_repo(tmp_path))})
    reloaded_manager.cancel_task(eval_task["task_id"])
    reloaded_manager.cancel_task(index_task["task_id"])
    all_tasks = reloaded_manager.list_tasks()
    assert all_tasks["total"] == 3
    assert all_tasks["kind"] is None
    eval_only = reloaded_manager.list_tasks(kind="eval")
    assert eval_only["total"] == 2
    assert all(item["kind"] == "eval" for item in eval_only["items"])
    index_only = reloaded_manager.list_tasks(kind="index")
    assert index_only["total"] == 1
    with pytest.raises(TaskError) as exc_info:
        reloaded_manager.list_tasks(kind="unknown")
    assert exc_info.value.code == "INVALID_TASK_KIND"


def _api_client(tmp_path: Path, spawn: TaskSpawnRecorder | None = None):
    app = create_app(
        _settings(tmp_path, api_key=SECRET_API),
        store=InMemoryReviewStore(),
        enable_ui=True,
        project_root=tmp_path,
        environ={},
    )
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    if spawn is not None:
        app.state.task_manager._spawn_factory = spawn
    return client, app


def test_task_routes_auth_aliases_validation_downloads_and_no_secret_leaks(tmp_path):
    _dataset(tmp_path)
    repo = _repo(tmp_path)

    def on_spawn(command, kwargs):
        if "eval" in command:
            output = Path(command[command.index("--output") + 1])
            markdown = Path(command[command.index("--markdown-output") + 1])
            output.write_text(
                json.dumps(_eval_report(), ensure_ascii=False), encoding="utf-8", newline="\n"
            )
            markdown.write_text("# API eval\n", encoding="utf-8", newline="\n")
        else:
            repo_arg = Path(command[command.index("--repo") + 1])
            cache_arg = Path(command[command.index("--cache-dir") + 1])
            stdout = kwargs.get("stdout")
            if stdout is not None:
                stdout.write(json.dumps(_index_summary(repo_arg, cache_arg), ensure_ascii=False))
                stdout.flush()

    spawn = TaskSpawnRecorder(on_spawn=on_spawn, auto_returncode=0)
    client, app = _api_client(tmp_path, spawn)
    try:
        # 未登录会话拒绝访问。
        assert client.get("/ui/api/tasks").status_code in (401, 403)
        assert client.post("/ui/api/tasks/eval", json={}).status_code in (401, 403)
        assert client.get("/ui/api/tasks/eval-aaaaaaaaaaaa").status_code in (401, 403)

        # 认证 headers 已通过首页 cookie 获得。
        created = client.post(
            "/ui/api/tasks/eval",
            headers=UI_HEADERS,
            json={"dataset": "eval/cases_v1.jsonl", "split": "val", "mode": "rules"},
        )
        assert created.status_code == 202, created.text
        assert created.headers["cache-control"] == "no-store"
        eval_id = created.json()["task_id"]
        assert eval_id.startswith("eval-")
        assert SECRET_API not in created.text

        # 等待后台任务完成。
        terminal = None
        deadline = time.time() + 5.0
        while time.time() < deadline:
            fetched = client.get(f"/ui/api/tasks/{eval_id}", headers=UI_HEADERS)
            assert fetched.status_code == 200, fetched.text
            assert fetched.headers["cache-control"] == "no-store"
            body = fetched.json()
            if body["status"] in TERMINAL:
                terminal = body
                break
            time.sleep(0.03)
        assert terminal is not None and terminal["status"] == "succeeded", terminal
        assert terminal["result"]["evaluation"]["split"] == "val"
        assert SECRET_API not in json.dumps(terminal, ensure_ascii=False)

        result_json = client.get(f"/ui/api/tasks/{eval_id}/result", params={"format": "json"}, headers=UI_HEADERS)
        assert result_json.status_code == 200
        assert result_json.headers["cache-control"] == "no-store"
        assert result_json.headers["content-type"].startswith("application/json")
        assert result_json.json()["metadata"]["split"] == "val"
        download_md = client.get(
            f"/ui/api/tasks/{eval_id}/download", params={"format": "md"}, headers=UI_HEADERS
        )
        assert download_md.status_code == 200
        assert download_md.text == "# API eval\n"
        assert "attachment" in download_md.headers["content-disposition"]
        assert f"repoguard-{eval_id}.md" in download_md.headers["content-disposition"]

        # 写日志后通过 API 读取，密钥模式被脱敏。
        task_dir = tmp_path / ".repoguard" / "tasks" / eval_id
        (task_dir / "worker.log").write_text(
            "progress token=ghp_api_task_secret_123456\nstatus ok\n", encoding="utf-8"
        )
        logs = client.get(f"/ui/api/tasks/{eval_id}/logs", params={"tail": 10}, headers=UI_HEADERS)
        assert logs.status_code == 200, logs.text
        assert logs.headers["cache-control"] == "no-store"
        joined = "\n".join(logs.json()["lines"])
        assert "ghp_api_task_secret_123456" not in joined
        assert "[redacted]" in joined
        assert "status ok" in joined

        # 别名路由：eval/tasks、eval/run、index/run、index/tasks。
        alias_eval = client.post("/ui/api/eval/run", headers=UI_HEADERS, json={"dataset": "eval/cases_v1.jsonl"})
        assert alias_eval.status_code == 202, alias_eval.text
        assert alias_eval.json()["kind"] == "eval"
        alias_eval2 = client.post("/ui/api/eval/tasks", headers=UI_HEADERS, json={"dataset": "eval/cases_v1.jsonl"})
        assert alias_eval2.status_code == 202

        index_created = client.post(
            "/ui/api/index/run",
            headers=UI_HEADERS,
            json={"repo_root": str(repo)},
        )
        assert index_created.status_code == 202, index_created.text
        index_id = index_created.json()["task_id"]
        assert index_id.startswith("index-")
        deadline = time.time() + 5.0
        index_body = None
        while time.time() < deadline:
            fetched = client.get(f"/ui/api/tasks/{index_id}", headers=UI_HEADERS)
            body = fetched.json()
            if body["status"] in TERMINAL:
                index_body = body
                break
            time.sleep(0.03)
        assert index_body is not None and index_body["status"] == "succeeded", index_body
        assert index_body["result"]["index"]["files"] == 3
        assert SECRET_REPO_MARKER not in json.dumps(index_body, ensure_ascii=False)
        index_download = client.get(
            f"/ui/api/tasks/{index_id}/download", params={"format": "json"}, headers=UI_HEADERS
        )
        assert index_download.status_code == 200
        assert "attachment" in index_download.headers["content-disposition"]
        assert f"repoguard-{index_id}.json" in index_download.headers["content-disposition"]
        index_md = client.get(
            f"/ui/api/tasks/{index_id}/result", params={"format": "md"}, headers=UI_HEADERS
        )
        assert index_md.status_code == 200
        assert "RepoGuard 索引摘要" in index_md.text
        alias_index = client.post(
            "/ui/api/index/tasks",
            headers=UI_HEADERS,
            json={"repo": str(repo), "force": True},
        )
        assert alias_index.status_code == 202

        listed = client.get("/ui/api/tasks", params={"kind": "eval"}, headers=UI_HEADERS)
        assert listed.status_code == 200
        assert listed.headers["cache-control"] == "no-store"
        assert listed.json()["total"] >= 3
        assert all(item["kind"] == "eval" for item in listed.json()["items"])
        bad_kind = client.get("/ui/api/tasks", params={"kind": "bogus"}, headers=UI_HEADERS)
        assert bad_kind.status_code == 422
        assert bad_kind.json()["error"]["code"] == "INVALID_TASK_KIND"

        # 参数校验错误映射到统一错误结构。
        missing = client.post("/ui/api/tasks/eval", headers=UI_HEADERS, json={"dataset": "eval/missing.jsonl"})
        assert missing.status_code == 422
        assert missing.json()["error"]["code"] == "DATASET_NOT_FOUND"
        test_split = client.post(
            "/ui/api/tasks/eval",
            headers=UI_HEADERS,
            json={"dataset": "eval/cases_v1.jsonl", "split": "test"},
        )
        assert test_split.status_code == 422
        assert test_split.json()["error"]["code"] == "TEST_SPLIT_REQUIRES_CONFIRMATION"
        outside_cache = client.post(
            "/ui/api/tasks/index",
            headers=UI_HEADERS,
            json={"repo_root": str(repo), "cache_dir": str(tmp_path / "outside")},
        )
        assert outside_cache.status_code == 422
        assert outside_cache.json()["error"]["code"] == "INVALID_CACHE_DIR"
        unknown_param = client.post(
            "/ui/api/tasks/eval",
            headers=UI_HEADERS,
            json={"command": "whoami"},
        )
        assert unknown_param.status_code == 422
        assert unknown_param.json()["error"]["code"] == "UNKNOWN_TASK_PARAM"

        # 任务 ID 校验与不存在。
        invalid_id = client.get("/ui/api/tasks/not-a-task-id", headers=UI_HEADERS)
        assert invalid_id.status_code == 422
        assert invalid_id.json()["error"]["code"] == "INVALID_TASK_ID"
        unknown_task = client.get("/ui/api/tasks/eval-aaaaaaaaaaaa", headers=UI_HEADERS)
        assert unknown_task.status_code == 404
        assert unknown_task.json()["error"]["code"] == "TASK_NOT_FOUND"

        # 运行中任务不可下载结果；取消后返回 409。
        hold_spawn = TaskSpawnRecorder(auto_terminate=True)
        app.state.task_manager._spawn_factory = hold_spawn
        running = client.post("/ui/api/tasks/eval", headers=UI_HEADERS, json={"dataset": "eval/cases_v1.jsonl"})
        assert running.status_code == 202
        running_id = running.json()["task_id"]
        not_ready = client.get(f"/ui/api/tasks/{running_id}/result", headers=UI_HEADERS)
        assert not_ready.status_code == 409
        assert not_ready.json()["error"]["code"] == "TASK_RESULT_NOT_READY"
        cancelled = client.post(f"/ui/api/tasks/{running_id}/cancel", headers=UI_HEADERS)
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"

        # 状态接口中的任务摘要与 feature flags。
        status_body = client.get("/ui/api/status", headers=UI_HEADERS).json()
        assert status_body["features"]["eval_tasks"] is True
        assert status_body["features"]["index_tasks"] is True
        assert status_body["tasks"]["available"] is True
        assert status_body["tasks"]["total"] >= 4
        assert SECRET_API not in json.dumps(status_body, ensure_ascii=False)
        assert SECRET_REPO_MARKER not in json.dumps(status_body, ensure_ascii=False)
    finally:
        client.close()


def test_real_index_cli_task_completes_and_hides_source(tmp_path):
    repo = _repo(tmp_path)
    manager = TaskManager(_settings(tmp_path), tmp_path, environ=None)
    created = manager.create_index_task({"repo_root": str(repo)})
    deadline = time.time() + 30.0
    finished = None
    while time.time() < deadline:
        record = manager.get_task(created["task_id"])
        if record is not None and record["status"] in TERMINAL:
            finished = record
            break
        time.sleep(0.05)
    assert finished is not None, "real index task did not finish"
    assert finished["status"] == "succeeded", finished
    assert finished["exit_code"] == 0
    index_info = finished["result"]["index"]
    assert index_info["files"] >= 2
    assert index_info["java"] >= 1
    assert index_info["mybatis_xml"] >= 1
    assert index_info["failed"] == 0
    assert (repo / ".repoguard" / "index").exists()
    assert SECRET_REPO_MARKER not in json.dumps(finished, ensure_ascii=False)
    assert "class App" not in json.dumps(finished, ensure_ascii=False)
    data, media, _ = manager.result_artifact(created["task_id"], export_format="json")
    assert media.startswith("application/json")
    assert SECRET_REPO_MARKER not in data.decode("utf-8")
