"""P1 公开 GitHub 仓库接口：inspect 预览、SHA pin 扫描、归档安全与错误映射。"""

from __future__ import annotations

import io
import json
import tarfile
import time
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, create_app

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SHA = "a" * 40
SECRET_MARKER = "DUMMY_SECRET_VALUE_GITHUB"
JAVA_WITH_TX = """package com.demo;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
@Service
public class OrderServiceImpl {
    @Transactional(rollbackFor = Exception.class)
    public void createOrder() {
        this.saveOrderItem();
    }
    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public void saveOrderItem() {
        this.update();
    }
}
"""


def _new_client(tmp_path: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="github-api-secret",
        db_path=str(tmp_path / "github.db"),
    )
    app = create_app(settings, enable_ui=True)
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def _archive() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        members = [
            ("demo-sha/README.md", b"# demo"),
            ("demo-sha/src/main/java/com/demo/OrderServiceImpl.java", JAVA_WITH_TX.encode("utf-8")),
            ("demo-sha/src/main/java/com/demo/Other.java", b"package com.demo;\nclass Other {}\n"),
            ("demo-sha/.env", f"{SECRET_MARKER}=hidden\n".encode("utf-8")),
            ("demo-sha/pom.xml", b"<project/>"),
        ]
        for name, content in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return out.getvalue()


def _handler(seen: list[httpx.Request]):
    archive_bytes = _archive()

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/repos/demo/app":
            return httpx.Response(
                200,
                json={"full_name": "demo/app", "default_branch": "main", "private": False, "size": 77},
            )
        if path == "/repos/demo/app/commits/main":
            return httpx.Response(200, json={"sha": SHA})
        if path == "/repos/demo/app/git/trees/" + SHA:
            return httpx.Response(
                200,
                json={
                    "truncated": False,
                    "tree": [
                        {"type": "tree", "path": "src"},
                        {"type": "blob", "path": "src/main/java/com/demo/OrderServiceImpl.java", "size": 500},
                        {"type": "blob", "path": "src/main/java/com/demo/Other.java", "size": 40},
                        {"type": "blob", "path": ".env", "size": 30},
                        {"type": "blob", "path": "pom.xml", "size": 10},
                        {"type": "blob", "path": "docs/readme.md", "size": 5},
                        {"type": "blob", "path": "../evil.java", "size": 5},
                    ],
                },
            )
        if path == f"/repos/demo/app/tarball/{SHA}":
            return httpx.Response(200, content=archive_bytes)
        return httpx.Response(404, json={"message": "Not Found"})

    return handle


def _wait_terminal(client: TestClient, scan_id: str, *, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/ui/api/scans/{scan_id}", headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in ("completed", "degraded", "failed", "cancelled"):
            return body
        time.sleep(0.03)
    raise AssertionError(f"scan {scan_id} did not finish")


def _error(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}
    return body["error"]


def test_github_inspect_api_previews_tree_without_source_download(tmp_path):
    client, app = _new_client(tmp_path)
    seen: list[httpx.Request] = []
    app.state.scan_manager.github_transport = httpx.MockTransport(_handler(seen))
    try:
        response = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"repo": "https://github.com/demo/app", "ref": "main"},
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert body["repo"] == "demo/app"
        assert body["commit_sha"] == SHA
        assert body["public_only"] is True
        assert body["private"] is False
        assert body["tree"]["directories"] == ["src"]
        supported = {item["file_path"] for item in body["tree"]["supported_files"]}
        assert "src/main/java/com/demo/OrderServiceImpl.java" in supported
        skipped = {item["file_path"]: item for item in body["tree"]["skipped_files"]}
        assert skipped[".env"]["skip_reason"] == "sensitive"
        assert skipped["docs/readme.md"]["skip_reason"] == "unsupported"
        assert skipped["../evil.java"]["skip_reason"] == "invalid_path"
        assert SECRET_MARKER not in response.text
        assert not any("/tarball/" in request.url.path for request in seen)

        filtered = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"github_repo": "demo/app", "branch": "main", "directory": "src/main/java"},
        )
        assert filtered.status_code == 200, filtered.text
        filtered_paths = {
            item["file_path"] for item in filtered.json()["tree"]["supported_files"]
        }
        assert filtered_paths == {
            "src/main/java/com/demo/OrderServiceImpl.java",
            "src/main/java/com/demo/Other.java",
        }

        for payload in (
            {},
            {"repo": "demo/app", "github_repo": "demo/other"},
            {"repo": "https://gitlab.com/demo/app"},
            {"repo": "demo/app", "ref": "main", "branch": "dev"},
        ):
            bad = client.post("/ui/api/github/repo/inspect", headers=UI_HEADERS, json=payload)
            assert bad.status_code == 422, (payload, bad.text)
        gitlab = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"repo": "https://gitlab.com/demo/app"},
        )
        assert _error(gitlab)["code"] == "INVALID_GITHUB_REPO"

        not_found = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"repo": "demo/missing"},
        )
        assert not_found.status_code == 404
        assert _error(not_found)["code"] == "GITHUB_REPO_NOT_FOUND"
    finally:
        client.close()


def test_github_scan_api_pins_sha_and_hides_secrets_and_source(tmp_path):
    client, app = _new_client(tmp_path)
    seen: list[httpx.Request] = []
    app.state.scan_manager.github_transport = httpx.MockTransport(_handler(seen))
    try:
        response = client.post(
            "/ui/api/scans",
            headers=UI_HEADERS,
            json={
                "source": "github_repo",
                "repo": "github.com/demo/app",
                "ref": "main",
                "rules": ["TX-001"],
                "mode": "rules_fast",
                "max_findings": 5,
            },
        )
        assert response.status_code == 201, response.text
        assert response.headers["Location"].startswith("/ui/api/scans/scan-")
        assert response.headers["cache-control"] == "no-store"
        assert SECRET_MARKER not in response.text
        scan_id = response.json()["scan_id"]

        body = _wait_terminal(client, scan_id)
        assert body["status"] == "completed", body
        assert body["source"] == "github_repo"
        assert body["repo"] == "demo/app"
        assert body["revision"] == SHA
        assert body["scope"] == "repository"
        assert body["target_scope"] == "repository"
        assert body["is_dirty"] is False
        assert body["source_available"] is True
        assert body["report_id"]
        assert body["stats"]["supported_files"] >= 1
        assert body["stats"]["skipped_files"] >= 2
        assert body["report"]["findings"][0]["rule_id"] == "TX-001"
        files = {item["file_path"]: item for item in body["files"]}
        assert files[".env"]["skip_reason"] == "sensitive"
        assert files["pom.xml"]["skip_reason"] == "unsupported"
        serialized = json.dumps(body, ensure_ascii=False)
        assert SECRET_MARKER not in serialized
        assert JAVA_WITH_TX not in serialized

        events = client.get(f"/ui/api/scans/{scan_id}/events", headers=UI_HEADERS)
        assert events.status_code == 200
        assert SECRET_MARKER not in events.text
        assert JAVA_WITH_TX not in events.text

        code = client.get(
            f"/ui/api/scans/{scan_id}/code",
            params={
                "file_path": "src/main/java/com/demo/OrderServiceImpl.java",
                "start_line": 1,
                "end_line": 14,
            },
            headers=UI_HEADERS,
        )
        assert code.status_code == 200, code.text
        code_body = code.json()
        assert any(line["state"] == "confirmed" for line in code_body["lines"])
        secret = client.get(
            f"/ui/api/scans/{scan_id}/code",
            params={"file_path": ".env", "start_line": 1},
            headers=UI_HEADERS,
        )
        assert secret.status_code == 200
        assert secret.json()["supported"] is False
        assert secret.json()["lines"] == []
        assert SECRET_MARKER not in secret.text

        tarball_requests = [request for request in seen if "/tarball/" in request.url.path]
        assert len(tarball_requests) == 1
        assert tarball_requests[0].url.path == f"/repos/demo/app/tarball/{SHA}"
        assert "main" not in tarball_requests[0].url.path

        # 不存在的仓库在 worker 阶段失败并清理临时快照，不泄漏细节
        missing = client.post(
            "/ui/api/scans",
            headers=UI_HEADERS,
            json={"source": "github_repo", "repo": "demo/missing", "rules": ["TX-001"]},
        )
        assert missing.status_code == 201, missing.text
        missing_body = _wait_terminal(client, missing.json()["scan_id"])
        assert missing_body["status"] == "failed"
        assert missing_body["error"]["code"] == "GITHUB_REPO_NOT_FOUND"
        assert missing_body["source_available"] is False
        assert missing_body["source_cleaned"] is True
    finally:
        client.close()
