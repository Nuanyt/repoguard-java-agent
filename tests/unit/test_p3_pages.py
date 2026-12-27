"""P3 增强页面与接口：Docker 只读管理、质量看板、能力中心入口与前端静态约束。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app
from repoguard.ui.docker_page import DockerInspector

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
STATIC_DIR = Path(__file__).resolve().parents[2] / "src" / "repoguard" / "ui" / "static"


def _client(tmp_path: Path, *, enable_deep_scan: bool = False):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="p3-api-secret",
        db_path=str(tmp_path / "p3.db"),
        enable_deep_scan=enable_deep_scan,
    )
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


# --------------------------------------------------------------------------- Docker
def test_docker_inspector_unavailable_and_running_states_with_sanitized_logs(tmp_path):
    unavailable = DockerInspector(tmp_path, docker_binary="")
    status = unavailable.status()
    assert status["available"] is False
    assert status["state"] == "unavailable"
    assert status["deployment_doc"] == "docs/deployment.md"
    assert status["auto_tunnel"] is False and status["auto_expose_public"] is False
    assert "docs/deployment.md" in status["message"]
    logs = unavailable.logs()
    assert logs["available"] is False and logs["lines"] == []

    calls: list[list[str]] = []

    def runner(args, cwd, timeout):
        calls.append(list(args))
        if args[1:3] == ["info", "--format"]:
            return 0, "27.1.0\n", ""
        if "compose" in args and "ps" in args:
            payload = [
                {"Service": "app", "Name": "repoguard-app", "State": "running", "Status": "Up 2 minutes"},
                {"Service": "worker", "Name": "repoguard-worker", "State": "running", "Status": "Up 1 minute"},
            ]
            return 0, "\n".join(json.dumps(item) for item in payload), ""
        if "compose" in args and "logs" in args:
            return 0, "app | started\nworker | Authorization: Bearer secret-token-123456\n", ""
        return None

    inspector = DockerInspector(tmp_path, runner=runner, docker_binary="docker")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    running = inspector.status()
    assert running["available"] is True
    assert running["daemon_available"] is True
    assert running["state"] == "running"
    assert running["services"] == [
        {"service": "app", "name": "repoguard-app", "state": "running", "status": "Up 2 minutes"},
        {"service": "worker", "name": "repoguard-worker", "state": "running", "status": "Up 1 minute"},
    ]
    assert running["auto_tunnel"] is False and running["auto_expose_public"] is False
    log_payload = inspector.logs(tail=100)
    assert log_payload["available"] is True
    assert log_payload["lines"] == ["app | started", "worker | [redacted]"] or (
        log_payload["lines"][0] == "app | started" and "secret-token-123456" not in json.dumps(log_payload)
    )
    for args in calls:
        assert args[0] == "docker"
        assert args[1] in {"info", "compose"}
        if args[1] == "compose":
            assert args[2] in {"ps", "logs"}
    # logs 使用固定参数与整数 tail，不接受用户自定义服务/命令。
    logs_call = [args for args in calls if "logs" in args][0]
    assert logs_call == ["docker", "compose", "logs", "--no-color", "--tail", "100"]


def test_docker_inspector_daemon_down_partial_and_unknown(tmp_path):
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")

    def down_runner(args, cwd, timeout):
        return 1, "", "permission denied"

    down = DockerInspector(tmp_path, runner=down_runner, docker_binary="docker")
    status = down.status()
    assert status["cli_available"] is True
    assert status["daemon_available"] is False
    assert status["state"] == "unavailable"
    assert "permission denied" not in status["message"]
    assert down.logs()["available"] is False

    def partial_runner(args, cwd, timeout):
        if "info" in args:
            return 0, "27.0.0", ""
        if "ps" in args:
            return 0, json.dumps({"Service": "app", "Name": "a", "State": "exited", "Status": "Exited"}), ""
        return 0, "logs\n", ""

    partial = DockerInspector(tmp_path, runner=partial_runner, docker_binary="docker")
    payload = partial.status()
    assert payload["state"] == "stopped"
    assert payload["services"][0]["state"] == "exited"

    def partial_mixed(args, cwd, timeout):
        if "info" in args:
            return 0, "27.0.0", ""
        if "ps" in args:
            payload = [
                {"Service": "app", "Name": "a", "State": "running", "Status": "Up"},
                {"Service": "worker", "Name": "w", "State": "exited", "Status": "Exited"},
            ]
            return 0, "\n".join(json.dumps(item) for item in payload), ""
        return 0, "", ""

    assert DockerInspector(tmp_path, runner=partial_mixed, docker_binary="docker").status()["state"] == "partial"


def test_docker_routes_auth_and_inspector_injection(tmp_path):
    client, app = _client(tmp_path)

    def runner(args, cwd, timeout):
        if "info" in args:
            return 0, "27.0.0", ""
        if "ps" in args:
            return 0, json.dumps({"Service": "app", "Name": "repoguard-app", "State": "running", "Status": "Up"}), ""
        if "logs" in args:
            return 0, "line token=ghp_abcdefgh12345678\n", ""
        return None

    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    app.state.docker_inspector = DockerInspector(tmp_path, runner=runner, docker_binary="docker")
    assert client.get("/ui/api/docker/status").status_code != 200
    status = client.get("/ui/api/docker/status", headers=UI_HEADERS)
    assert status.status_code == 200
    body = status.json()
    assert body["available"] is True and body["state"] == "running"
    logs = client.get("/ui/api/docker/logs?tail=50", headers=UI_HEADERS)
    assert logs.status_code == 200
    assert "ghp_abcdefgh12345678" not in logs.text
    assert client.get("/ui/api/docker/logs?tail=0", headers=UI_HEADERS).status_code == 422


# --------------------------------------------------------------------------- Dashboard
def test_dashboard_api_aggregates_scans_feedback_and_separates_offline_live_evals(tmp_path):
    client, app = _client(tmp_path)
    repository = app.state.store.repository
    repository.save_scan_run(
        "scan-dash-1",
        source="github_repo",
        scope="repository",
        revision="a" * 40,
        status="completed",
        mode="rules_fast",
        created_at="2026-12-27T10:00:00Z",
        finished_at="2026-12-27T10:00:05Z",
        summary={"stats": {"confirmed": 2, "candidates": 3, "warnings": []}},
    )
    repository.save_scan_run(
        "scan-dash-2",
        source="local_folder",
        scope="file",
        revision="working-tree",
        status="degraded",
        mode="deep_scan",
        created_at="2026-12-27T11:00:00Z",
        finished_at="2026-12-27T11:00:09Z",
        summary={"stats": {"confirmed": 0, "candidates": 0}},
    )
    repository.add_feedback("accepted", run_id=None, actor="local")
    app.state.task_manager = SimpleNamespace(
        list_tasks=lambda kind=None: {
            "items": [
                {
                    "task_id": "eval-offline-1",
                    "status": "succeeded",
                    "created_at": "2026-12-27T10:10:00Z",
                    "finished_at": "2026-12-27T10:10:20Z",
                    "params": {"mode": "rules", "split": "val"},
                    "result": {
                        "evaluation": {
                            "mode": "rules",
                            "agent_backend": "offline",
                            "is_live": False,
                            "is_stub": True,
                            "split": "val",
                            "case_count": 24,
                            "failed_cases": 0,
                            "skipped_cases": 0,
                            "total_cost_cny": 0.0,
                            "metrics": {"f1": 1.0},
                        }
                    },
                },
                {
                    "task_id": "eval-live-1",
                    "status": "succeeded",
                    "created_at": "2026-12-27T10:20:00Z",
                    "finished_at": "2026-12-27T10:21:00Z",
                    "params": {"mode": "agent", "split": "val", "agent_backend": "live"},
                    "result": {
                        "evaluation": {
                            "mode": "agent",
                            "agent_backend": "live",
                            "is_live": True,
                            "is_stub": False,
                            "split": "val",
                            "case_count": 24,
                            "failed_cases": 1,
                            "skipped_cases": 0,
                            "total_cost_cny": 0.42,
                            "metrics": {"f1": 0.9},
                        }
                    },
                },
            ]
        }
    )
    assert client.get("/ui/api/dashboard").status_code != 200
    response = client.get("/ui/api/dashboard", headers=UI_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["auto_rule_changes"] is False
    assert body["time_range"] == {"from": "2026-12-27T10:00:00Z", "to": "2026-12-27T11:00:09Z"}
    scans = body["scans"]
    assert scans["available"] is True
    assert scans["total"] == 2
    assert scans["by_status"] == {"completed": 1, "degraded": 1}
    assert scans["by_source"] == {"github_repo": 1, "local_folder": 1}
    assert scans["by_mode"] == {"rules_fast": 1, "deep_scan": 1}
    assert scans["confirmed_findings"] == 2
    assert body["feedback"]["available"] is True
    assert body["feedback"]["total_feedback"] == 1
    assert body["feedback"]["auto_rule_changes"] is False
    evaluations = body["evaluations"]
    assert evaluations["offline"]["task_count"] == 1
    assert evaluations["live"]["task_count"] == 1
    assert evaluations["offline"]["tasks"][0]["is_stub"] is True
    assert evaluations["live"]["tasks"][0]["is_live"] is True
    assert evaluations["live"]["tasks"][0]["total_cost_cny"] == 0.42
    assert any("离线 stub" in text for text in body["limitations"])
    assert any("test" in text for text in body["limitations"])


def test_status_exposes_p3_features_and_skills_summary(tmp_path):
    client, app = _client(tmp_path)
    body = client.get("/ui/api/status", headers=UI_HEADERS).json()
    assert body["features"]["skills"] is True
    assert body["features"]["deep_scan"] is False
    assert body["features"]["docker_page"] is True
    assert body["features"]["quality_dashboard"] is True
    assert body["skills"]["total"] == 8
    assert body["skills"]["rejected_count"] == 0
    assert body["experimental"]["deep_scan"]["enabled"] is False
    assert body["experimental"]["deep_scan"]["default_mode"] is False
    assert "待实测" in body["experimental"]["deep_scan"]["note"]
    assert "p3-api-secret" not in json.dumps(body)


# --------------------------------------------------------------------------- Static UI
P3_HTML_IDS = (
    "view-skills",
    "view-quality",
    "view-docker",
    "wb-skill-select",
    "wb-mode-deep",
    "wb-deep-scan-panel",
    "wb-deep-confirm",
    "skills-refresh-btn",
    "skills-summary",
    "skills-error",
    "skills-list",
    "skills-rejected",
    "quality-refresh-btn",
    "quality-error",
    "quality-meta",
    "quality-scan-summary",
    "quality-feedback",
    "quality-eval-offline",
    "quality-eval-live",
    "quality-limitations",
    "docker-refresh-btn",
    "docker-error",
    "docker-status-summary",
    "docker-services",
    "docker-note",
    "docker-logs-tail",
    "docker-logs-refresh-btn",
    "docker-logs-output",
)


def test_p3_static_pages_controls_and_safety_copy():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    ids = re.findall(r'id="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    id_set = set(ids)
    for name in ("skills", "quality", "docker"):
        assert f'data-view="{name}"' in html
    for required in P3_HTML_IDS:
        assert required in id_set, required
    for endpoint in (
        "/ui/api/skills",
        "/ui/api/skills/",
        "/ui/api/dashboard",
        "/ui/api/docker/status",
        "/ui/api/docker/logs?tail=",
    ):
        assert endpoint in js, endpoint
    for text in (html, js, css):
        assert "http://" not in text and "https://" not in text
    assert re.search(r"\son[a-z]+\s*=", html, flags=re.I) is None
    assert "eval(" not in js
    for phrase in (
        "能力中心",
        "不执行清单脚本",
        "不会修改代码中的规则实现",
        "质量看板",
        "离线 stub",
        "auto_rule_changes=false",
        "docs/deployment.md",
        "不自动暴露端口",
        "不创建公网隧道",
        "实验功能：全行 LLM 深审（默认关闭）",
        "预算上限",
    ):
        assert phrase in html, phrase
    assert "experimental" in js and "deep_scan" in js
    assert "打开能力中心" in html
