"""P2 GitHub 私有仓库：App/PAT 认证、allowlist、错误映射、脱敏与 API 集成。"""

from __future__ import annotations

import io
import json
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import ValidationError

from repoguard.api import ApiSettings, create_app
from repoguard.integrations.github_auth import (
    GitHubRepoAuthProvider,
    auth_mode_label,
    build_repo_auth_provider,
    normalize_repo_auth_mode,
)
from repoguard.integrations.github_repo import inspect_github_repo, load_github_source
from repoguard.scan.models import SourceFetchError
from repoguard.ui.schemas import UIGitHubInspectRequest, UIScanCreateRequest
from repoguard.ui.settings import SettingsManager
from repoguard.webhook import RepositoryAllowlist

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
SHA = "b" * 40
SECRET_PAT = "ghp_private_repo_hidden_pat_value_abcdef123456"
SECRET_INSTALL_TOKEN = "ghs_private_repo_installation_token_hidden_987654"
SECRET_KEY_MATERIAL = "PRIVATE_KEY_MATERIAL_P2_MUST_NOT_LEAK"
JAVA_SOURCE = """package com.demo;\nclass PrivateService {\n    void run() {}\n}\n"""


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rsa_keypair(tmp_path: Path) -> Path:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key_path = tmp_path / "github-app-private-key.pem"
    key_path.write_bytes(private_pem)
    return key_path


def _archive() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        members = [
            ("demo-private-sha/README.md", b"# private demo"),
            ("demo-private-sha/src/main/java/com/demo/PrivateService.java", JAVA_SOURCE.encode("utf-8")),
            ("demo-private-sha/.env", b"DB_PASSWORD=secret-value-in-repo\n"),
        ]
        for name, content in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return out.getvalue()


def _private_handler(
    seen: list[httpx.Request],
    *,
    metadata_overrides: dict | None = None,
    token_value: str = SECRET_INSTALL_TOKEN,
    token_status: int = 201,
):
    archive_bytes = _archive()

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/app/installations/42/access_tokens":
            if token_status != 201:
                return httpx.Response(token_status, json={"message": "hidden-token-error-body"})
            return httpx.Response(
                token_status,
                json={"token": token_value, "expires_at": _iso(time.time() + 900)},
            )
        if path == "/repos/demo/private":
            metadata = {
                "full_name": "demo/private",
                "default_branch": "main",
                "private": True,
                "size": 321,
                "permissions": {"pull": True, "push": False},
            }
            if metadata_overrides:
                metadata.update(metadata_overrides)
            return httpx.Response(200, json=metadata)
        if path == "/repos/demo/private/commits/main":
            return httpx.Response(200, json={"sha": SHA})
        if path == "/repos/demo/private/branches":
            return httpx.Response(
                200,
                json=[
                    {"name": "main", "commit": {"sha": SHA}},
                    {"name": "feature/x", "commit": {"sha": "c" * 40}},
                ],
            )
        if path == "/repos/demo/private/git/trees/" + SHA:
            return httpx.Response(
                200,
                json={
                    "truncated": False,
                    "tree": [
                        {"type": "tree", "path": "src"},
                        {"type": "tree", "path": "src/main"},
                        {
                            "type": "blob",
                            "path": "src/main/java/com/demo/PrivateService.java",
                            "size": len(JAVA_SOURCE),
                        },
                        {"type": "blob", "path": ".env", "size": 30},
                        {"type": "blob", "path": "../evil.java", "size": 10},
                    ],
                },
            )
        if path == f"/repos/demo/private/tarball/{SHA}":
            return httpx.Response(200, content=archive_bytes)
        return httpx.Response(404, json={"message": "Not Found"})

    return handle


def _error(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}
    return body["error"]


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


def test_auth_mode_normalization_labels_and_invalid_provider_configuration():
    assert normalize_repo_auth_mode("public") == "public"
    assert normalize_repo_auth_mode(" GitHub-App ") == "app"
    assert normalize_repo_auth_mode("github_app") == "app"
    assert normalize_repo_auth_mode("PAT") == "pat"
    for bad in ("", "token", None, 1, "oauth"):
        with pytest.raises(SourceFetchError) as exc_info:
            normalize_repo_auth_mode(bad)
        assert exc_info.value.code == "INVALID_AUTH_MODE"
        assert exc_info.value.status_code == 422

    assert auth_mode_label("public") == "公开访问"
    assert auth_mode_label("app") == "GitHub App"
    assert auth_mode_label("pat") == "PAT（本地）"
    assert auth_mode_label("invalid") == "公开访问"

    for bad_installation in ("abc", "0", "-1", "1.5"):
        with pytest.raises(SourceFetchError) as exc_info:
            GitHubRepoAuthProvider(mode="app", installation_id=bad_installation)
        assert exc_info.value.code == "GITHUB_CONFIG_INVALID"


def test_public_provider_allows_any_repo_and_never_needs_allowlist_or_token():
    provider = GitHubRepoAuthProvider(mode="public")
    assert provider.label == "公开访问"
    assert provider.missing_config() == []
    assert provider.token_for("demo/anything") is None
    assert provider.token_for("DEMO/Anything") is None
    with pytest.raises(SourceFetchError) as exc_info:
        provider.validate_repo("not-a-repo")
    assert exc_info.value.code == "INVALID_GITHUB_REPO"
    provider.close()


def test_private_provider_allowlist_is_fail_closed_for_app_and_pat():
    pat_provider = GitHubRepoAuthProvider(mode="pat", pat=SECRET_PAT, allowlist=RepositoryAllowlist(()))
    assert pat_provider.missing_config() == ["REPOGUARD_GITHUB_ALLOWED_REPOS"]
    with pytest.raises(SourceFetchError) as exc_info:
        pat_provider.token_for("demo/private")
    assert exc_info.value.code == "GITHUB_REPO_NOT_ALLOWED"
    assert exc_info.value.status_code == 403
    assert SECRET_PAT not in str(exc_info.value)
    assert SECRET_PAT not in json.dumps(exc_info.value.details or {}, ensure_ascii=False)

    allow = RepositoryAllowlist(("demo/private",))
    provider = GitHubRepoAuthProvider(mode="pat", pat=SECRET_PAT, allowlist=allow)
    assert provider.missing_config() == []
    assert provider.validate_repo("DEMO/Private") == "demo/private"
    with pytest.raises(SourceFetchError) as exc_info:
        provider.token_for("demo/other")
    assert exc_info.value.code == "GITHUB_REPO_NOT_ALLOWED"
    assert "demo/private" not in exc_info.value.message

    app_provider = GitHubRepoAuthProvider(mode="app", allowlist=allow, installation_id="42")
    assert set(app_provider.missing_config()) == {
        "REPOGUARD_GITHUB_APP_ID",
        "REPOGUARD_GITHUB_PRIVATE_KEY_PATH",
    }
    with pytest.raises(SourceFetchError) as exc_info:
        app_provider.token_for("demo/private")
    assert exc_info.value.code == "GITHUB_AUTH_CONFIG_MISSING"
    assert "REPOGUARD_GITHUB_APP_ID" in (exc_info.value.details or {}).get("missing", [])

    app_no_installation = GitHubRepoAuthProvider(
        mode="app",
        allowlist=allow,
        app_auth=object(),  # type: ignore[arg-type]
    )
    assert app_no_installation.missing_config() == ["REPOGUARD_GITHUB_INSTALLATION_ID"]


def test_pat_configuration_missing_and_file_validation_without_leaks(tmp_path):
    allow = RepositoryAllowlist(("demo/private",))
    missing = GitHubRepoAuthProvider(mode="pat", allowlist=allow)
    assert missing.missing_config() == ["REPOGUARD_GITHUB_PAT"]
    with pytest.raises(SourceFetchError) as exc_info:
        missing.token_for("demo/private")
    assert exc_info.value.code == "GITHUB_PAT_MISSING"
    assert SECRET_PAT not in str(exc_info.value)

    status_missing = missing.pat_file_status()
    assert status_missing == {"configured": False, "readable": False, "warning": None}

    pat_path = tmp_path / "github-pat.txt"
    file_provider = GitHubRepoAuthProvider(mode="pat", pat_file=pat_path, allowlist=allow)
    assert file_provider.pat_file_status()["configured"] is True
    assert file_provider.pat_file_status()["readable"] is False
    with pytest.raises(SourceFetchError) as exc_info:
        file_provider.token_for("demo/private")
    assert exc_info.value.code == "GITHUB_PAT_UNREADABLE"
    assert str(pat_path) not in exc_info.value.message

    # 按需读取：文件在 provider 创建后写入仍可读取，token 不出现在 repr/错误中。
    pat_path.write_text(f"{SECRET_PAT}\n", encoding="utf-8")
    status = file_provider.pat_file_status()
    assert status["configured"] is True and status["readable"] is True
    assert SECRET_PAT not in json.dumps(status, ensure_ascii=False)
    assert file_provider.token_for("demo/private") == SECRET_PAT
    assert SECRET_PAT not in repr(file_provider)
    assert SECRET_PAT not in json.dumps(file_provider.missing_config())

    oversized = tmp_path / "oversized-pat.txt"
    oversized.write_bytes(b"a" * 4097)
    with pytest.raises(SourceFetchError) as exc_info:
        GitHubRepoAuthProvider(mode="pat", pat_file=oversized, allowlist=allow).token_for("demo/private")
    assert exc_info.value.code == "GITHUB_PAT_INVALID"
    assert "a" * 64 not in exc_info.value.message

    binary = tmp_path / "binary-pat.txt"
    binary.write_bytes(b"\xff\xfe\x00secret")
    with pytest.raises(SourceFetchError) as exc_info:
        GitHubRepoAuthProvider(mode="pat", pat_file=binary, allowlist=allow).token_for("demo/private")
    assert exc_info.value.code == "GITHUB_PAT_INVALID"

    whitespace = tmp_path / "bad-pat.txt"
    invalid_secret = "ghp_invalid token with space 123"
    whitespace.write_text(invalid_secret, encoding="utf-8")
    with pytest.raises(SourceFetchError) as exc_info:
        GitHubRepoAuthProvider(mode="pat", pat_file=whitespace, allowlist=allow).token_for("demo/private")
    assert exc_info.value.code == "GITHUB_PAT_INVALID"
    assert invalid_secret not in str(exc_info.value)
    assert invalid_secret not in exc_info.value.message

    too_long = tmp_path / "long-pat.txt"
    too_long.write_text("x" * 2049, encoding="utf-8")
    with pytest.raises(SourceFetchError) as exc_info:
        GitHubRepoAuthProvider(mode="pat", pat_file=too_long, allowlist=allow).token_for("demo/private")
    assert exc_info.value.code == "GITHUB_PAT_INVALID"


def test_app_provider_fetches_cached_token_and_maps_auth_errors(tmp_path):
    key_path = _rsa_keypair(tmp_path)
    settings = ApiSettings(
        host="127.0.0.1",
        github_app_id="12345",
        github_private_key_path=str(key_path),
        github_installation_id="42",
        github_allowed_repos=("demo/private",),
    )
    seen: list[httpx.Request] = []
    provider = build_repo_auth_provider(
        settings,
        "app",
        transport=httpx.MockTransport(_private_handler(seen)),
    )
    app_client = provider._app_auth._client  # type: ignore[union-attr]
    try:
        assert provider.label == "GitHub App"
        assert provider.missing_config() == []
        first = provider.token_for("demo/private")
        second = provider.token_for("demo/private")
        assert first == second == SECRET_INSTALL_TOKEN
        token_calls = [req for req in seen if req.url.path.endswith("/access_tokens")]
        assert len(token_calls) == 1
        assert SECRET_PAT not in repr(provider)
        assert SECRET_KEY_MATERIAL not in repr(provider)
        inspect_github_repo(
            "demo/private",
            transport=httpx.MockTransport(_private_handler(seen)),
            auth_provider=provider,
        )
        repo_requests = [req for req in seen if req.url.path == "/repos/demo/private"]
        assert repo_requests and repo_requests[0].headers["authorization"] == f"Bearer {SECRET_INSTALL_TOKEN}"
    finally:
        provider.close()
    assert app_client.is_closed is True

    # App 未安装 / 认证失败 / 私钥不可读的错误映射。
    for status_code, expected_code in ((404, "GITHUB_APP_NOT_INSTALLED"), (401, "GITHUB_AUTH_FAILED"), (500, "GITHUB_AUTH_FAILED")):
        error_seen: list[httpx.Request] = []
        bad_provider = build_repo_auth_provider(
            settings,
            "app",
            transport=httpx.MockTransport(_private_handler(error_seen, token_status=status_code)),
        )
        try:
            with pytest.raises(SourceFetchError) as exc_info:
                bad_provider.token_for("demo/private")
            assert exc_info.value.code == expected_code
            assert SECRET_KEY_MATERIAL not in str(exc_info.value)
            assert "hidden-token-error-body" not in str(exc_info.value)
        finally:
            bad_provider.close()

    unreadable_settings = ApiSettings(
        host="127.0.0.1",
        github_app_id="12345",
        github_private_key_path=str(tmp_path / "missing-key.pem"),
        github_installation_id="42",
        github_allowed_repos=("demo/private",),
    )
    unreadable = build_repo_auth_provider(unreadable_settings, "app", transport=httpx.MockTransport(_private_handler([])))
    try:
        with pytest.raises(SourceFetchError) as exc_info:
            unreadable.token_for("demo/private")
        assert exc_info.value.code == "GITHUB_APP_CONFIG_INVALID"
        assert str(tmp_path / "missing-key.pem") not in exc_info.value.message
    finally:
        unreadable.close()


def test_inspect_private_repo_returns_metadata_branches_and_tree_without_source(tmp_path):
    seen: list[httpx.Request] = []
    provider = GitHubRepoAuthProvider(
        mode="pat",
        pat=SECRET_PAT,
        allowlist=RepositoryAllowlist(("demo/private",)),
    )
    result = inspect_github_repo(
        "https://github.com/demo/private",
        ref="main",
        transport=httpx.MockTransport(_private_handler(seen)),
        auth_provider=provider,
    )
    assert result["repo"] == "demo/private"
    assert result["owner"] == "demo"
    assert result["name"] == "private"
    assert result["default_branch"] == "main"
    assert result["ref"] == "main"
    assert result["commit_sha"] == SHA
    assert result["private"] is True
    assert result["public_only"] is False
    assert result["auth_mode"] == "pat"
    assert result["auth_label"] == "PAT（本地）"
    assert result["size_kb"] == 321
    assert result["branches"] == [
        {"name": "main", "commit_sha": SHA},
        {"name": "feature/x", "commit_sha": "c" * 40},
    ]
    supported = {item["file_path"] for item in result["tree"]["supported_files"]}
    assert supported == {"src/main/java/com/demo/PrivateService.java"}
    skipped = {item["file_path"]: item for item in result["tree"]["skipped_files"]}
    assert skipped[".env"]["skip_reason"] == "sensitive"
    assert skipped["../evil.java"]["skip_reason"] == "invalid_path"
    assert result["tree"]["directories"] == ["src", "src/main"]

    assert seen
    assert all(req.headers["authorization"] == f"Bearer {SECRET_PAT}" for req in seen)
    serialized = json.dumps(result, ensure_ascii=False)
    assert SECRET_PAT not in serialized
    assert JAVA_SOURCE not in serialized
    assert not any("/tarball/" in req.url.path for req in seen)


def test_github_client_error_mapping_and_permission_checks():
    allow = RepositoryAllowlist(("demo/private",))
    provider = GitHubRepoAuthProvider(mode="pat", pat=SECRET_PAT, allowlist=allow)

    def error_transport(status: int, headers: dict[str, str] | None = None):
        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/repos/demo/private":
                return httpx.Response(status, headers=headers or {}, json={"message": "hidden-error-body"})
            return httpx.Response(404)

        return httpx.MockTransport(handle)

    cases = [
        (401, None, 403, "GITHUB_AUTH_REQUIRED"),
        (451, None, 451, "GITHUB_AUTH_REQUIRED"),
        (403, None, 403, "GITHUB_FORBIDDEN"),
        (403, {"x-ratelimit-remaining": "0"}, 429, "GITHUB_RATE_LIMITED"),
        (429, None, 429, "GITHUB_RATE_LIMITED"),
        (404, None, 404, "GITHUB_REPO_NOT_FOUND"),
        (500, None, 502, "GITHUB_FETCH_FAILED"),
    ]
    for status, headers, expected_status, expected_code in cases:
        with pytest.raises(SourceFetchError) as exc_info:
            inspect_github_repo(
                "demo/private",
                transport=error_transport(status, headers),
                auth_provider=provider,
            )
        assert exc_info.value.status_code == expected_status, status
        assert exc_info.value.code == expected_code
        assert "hidden-error-body" not in str(exc_info.value)
        assert SECRET_PAT not in str(exc_info.value)
        assert "GitHub" in exc_info.value.message

    permission_denied = inspect_github_repo
    with pytest.raises(SourceFetchError) as exc_info:
        permission_denied(
            "demo/private",
            transport=httpx.MockTransport(
                _private_handler([], metadata_overrides={"permissions": {"pull": False}})
            ),
            auth_provider=provider,
        )
    assert exc_info.value.code == "GITHUB_PERMISSION_DENIED"
    assert exc_info.value.status_code == 403

    # 公开模式访问私有仓库时保持原有错误提示与指引。
    with pytest.raises(SourceFetchError) as exc_info:
        inspect_github_repo(
            "demo/private",
            transport=httpx.MockTransport(_private_handler([])),
        )
    assert exc_info.value.code == "GITHUB_PRIVATE_REPO_UNSUPPORTED"
    assert "GitHub App" in exc_info.value.message and "PAT" in exc_info.value.message


def test_load_private_github_source_records_auth_metadata_and_cleans_temp(tmp_path, monkeypatch):
    import repoguard.integrations.github_repo as github_repo_module

    created_temp_dirs: list[Path] = []
    original_mkdtemp = github_repo_module.tempfile.mkdtemp

    def tracking_mkdtemp(*args, **kwargs):
        created = Path(original_mkdtemp(*args, **kwargs))
        created_temp_dirs.append(created)
        return str(created)

    monkeypatch.setattr(github_repo_module.tempfile, "mkdtemp", tracking_mkdtemp)
    seen: list[httpx.Request] = []
    provider = GitHubRepoAuthProvider(mode="pat", pat=SECRET_PAT, allowlist=RepositoryAllowlist(("demo/private",)))
    try:
        source = load_github_source(
            "demo/private",
            ref="main",
            transport=httpx.MockTransport(_private_handler(seen)),
            auth_provider=provider,
        )
    finally:
        provider.close()
    assert source.repo == "demo/private"
    assert source.revision == SHA
    assert source.auth_mode == "pat"
    assert source.private is True
    assert source.repo_size_kb == 321
    files = {item.file_path: item for item in source.files}
    assert ".env" in files and files[".env"].skip_reason == "sensitive"
    assert "src/main/java/com/demo/PrivateService.java" in files
    assert created_temp_dirs
    assert all(not path.exists() for path in created_temp_dirs)
    assert SECRET_PAT not in repr(source)

    # 失败路径同样清理临时目录。
    failure_dirs: list[Path] = []

    def failing_mkdtemp(*args, **kwargs):
        created = Path(original_mkdtemp(*args, **kwargs))
        failure_dirs.append(created)
        return str(created)

    monkeypatch.setattr(github_repo_module.tempfile, "mkdtemp", failing_mkdtemp)

    def bad_archive_transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/demo/private":
            return httpx.Response(200, json={"full_name": "demo/private", "default_branch": "main", "private": True})
        if request.url.path.endswith("/commits/main"):
            return httpx.Response(200, json={"sha": SHA})
        if "/tarball/" in request.url.path:
            return httpx.Response(200, content=b"not-a-gzip-archive")
        return httpx.Response(404)

    with pytest.raises(SourceFetchError):
        load_github_source(
            "demo/private",
            transport=httpx.MockTransport(bad_archive_transport),
            auth_provider=provider,
        )
    assert failure_dirs and all(not path.exists() for path in failure_dirs)


def test_ui_status_and_github_inspect_api_support_private_pat_without_leaks(tmp_path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ui-api-secret",
        db_path=str(tmp_path / "private.db"),
        github_pat=SECRET_PAT,
        github_allowed_repos=("demo/private",),
    )
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    try:
        assert client.get("/").status_code == 200
        status = client.get("/ui/api/status", headers=UI_HEADERS)
        assert status.status_code == 200, status.text
        assert status.headers["cache-control"] == "no-store"
        body = status.json()
        auth = body["github_auth"]
        assert {mode["id"] for mode in auth["modes"]} == {"public", "app", "pat"}
        modes = {mode["id"]: mode for mode in auth["modes"]}
        assert modes["public"]["ready"] is True
        assert modes["pat"]["ready"] is True
        assert modes["pat"]["missing"] == []
        assert modes["app"]["ready"] is False
        assert "REPOGUARD_GITHUB_INSTALLATION_ID" in modes["app"]["missing"]
        assert auth["pat_configured"] is True
        assert auth["allowlist_size"] == 1
        assert SECRET_PAT not in status.text
        assert "ui-api-secret" not in status.text

        seen: list[httpx.Request] = []
        app.state.scan_manager.github_transport = httpx.MockTransport(_private_handler(seen))
        inspected = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"repo": "demo/private", "ref": "main", "auth_mode": "github-app"},
        )
        # github-app 别名先归一化为 app；当前 App 配置不完整，应返回可读的缺失说明。
        assert inspected.status_code == 403, inspected.text
        app_error = _error(inspected)
        assert app_error["code"] == "GITHUB_AUTH_CONFIG_MISSING"
        assert "REPOGUARD_GITHUB_APP_ID" in (app_error.get("details") or {}).get("missing", [])
        assert SECRET_PAT not in inspected.text

        pat_seen: list[httpx.Request] = []
        app.state.scan_manager.github_transport = httpx.MockTransport(_private_handler(pat_seen))
        ok = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"repo": "demo/private", "ref": "main", "auth_mode": "pat"},
        )
        assert ok.status_code == 200, ok.text
        assert ok.headers["cache-control"] == "no-store"
        inspected_body = ok.json()
        assert inspected_body["private"] is True
        assert inspected_body["auth_mode"] == "pat"
        assert inspected_body["auth_label"] == "PAT（本地）"
        assert inspected_body["commit_sha"] == SHA
        assert pat_seen and pat_seen[0].headers["authorization"] == f"Bearer {SECRET_PAT}"
        assert SECRET_PAT not in ok.text
        assert JAVA_SOURCE not in ok.text

        not_allowed = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"repo": "demo/not-allowed", "auth_mode": "pat"},
        )
        assert not_allowed.status_code == 403, not_allowed.text
        assert _error(not_allowed)["code"] == "GITHUB_REPO_NOT_ALLOWED"
        assert SECRET_PAT not in not_allowed.text

        # 公开访问私有仓库仍给出切换认证的指引。
        public_attempt = client.post(
            "/ui/api/github/repo/inspect",
            headers=UI_HEADERS,
            json={"repo": "demo/private"},
        )
        assert public_attempt.status_code == 403
        assert _error(public_attempt)["code"] == "GITHUB_PRIVATE_REPO_UNSUPPORTED"
    finally:
        client.close()


def test_ui_private_scan_records_commit_auth_label_and_never_persists_secret(tmp_path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="ui-api-secret",
        db_path=str(tmp_path / "private-scan.db"),
        github_pat=SECRET_PAT,
        github_allowed_repos=("demo/private",),
    )
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    try:
        assert client.get("/").status_code == 200
        seen: list[httpx.Request] = []
        app.state.scan_manager.github_transport = httpx.MockTransport(_private_handler(seen))
        response = client.post(
            "/ui/api/scans",
            headers=UI_HEADERS,
            json={
                "source": "github_repo",
                "repo": "demo/private",
                "ref": "main",
                "auth_mode": "pat",
                "rules": ["TX-001"],
                "mode": "rules_fast",
            },
        )
        assert response.status_code == 201, response.text
        created = response.json()
        assert created["auth_mode"] == "pat"
        assert created["auth_label"] == "PAT（本地）"
        assert SECRET_PAT not in response.text
        scan_id = created["scan_id"]

        body = _wait_terminal(client, scan_id)
        assert body["status"] == "completed", body
        assert body["source"] == "github_repo"
        assert body["repo"] == "demo/private"
        assert body["revision"] == SHA
        assert body["auth_mode"] == "pat"
        assert body["auth_label"] == "PAT（本地）"
        assert body["private"] is True
        assert any(req.headers.get("authorization") == f"Bearer {SECRET_PAT}" for req in seen)
        tarball_requests = [req for req in seen if "/tarball/" in req.url.path]
        assert len(tarball_requests) == 1 and tarball_requests[0].url.path.endswith(SHA)

        serialized = json.dumps(body, ensure_ascii=False)
        assert SECRET_PAT not in serialized
        assert "DB_PASSWORD=secret-value-in-repo" not in serialized
        assert JAVA_SOURCE not in serialized

        events = client.get(f"/ui/api/scans/{scan_id}/events", headers=UI_HEADERS)
        assert events.status_code == 200
        assert SECRET_PAT not in events.text
        assert JAVA_SOURCE not in events.text

        # 密钥不进入 SQLite 文件与 UI 日志。
        db_path = tmp_path / "private-scan.db"
        if db_path.is_file():
            data = db_path.read_bytes()
            assert SECRET_PAT.encode() not in data
            assert b"secret-value-in-repo" not in data
        log_path = tmp_path / ".repoguard" / "logs" / "ui.log"
        if log_path.is_file():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            assert SECRET_PAT not in log_text
            assert "secret-value-in-repo" not in log_text
    finally:
        client.close()


def test_github_auth_schema_aliases_conflicts_and_non_github_rejection(tmp_path):
    inspect_req = UIGitHubInspectRequest(repo="demo/private", github_auth_mode="GitHub-App")
    assert inspect_req.resolved_auth_mode() == "app"
    with pytest.raises(ValidationError):
        UIGitHubInspectRequest(repo="demo/private", auth_mode="pat", github_auth_mode="app")
    with pytest.raises(ValidationError):
        UIGitHubInspectRequest(repo="demo/private", auth_mode="oauth")

    scan_req = UIScanCreateRequest(
        source="github_repo",
        repo="demo/private",
        github_auth_mode="pat",
    )
    assert scan_req.resolved_auth_mode() == "pat"
    with pytest.raises(ValidationError):
        UIScanCreateRequest(
            source="github_repo",
            repo="demo/private",
            auth_mode="pat",
            github_auth_mode="app",
        )
    with pytest.raises(ValidationError):
        UIScanCreateRequest(source="folder", path=str(tmp_path), auth_mode="pat")
    with pytest.raises(ValidationError):
        UIScanCreateRequest(source="local_file", path=str(tmp_path / "a.java"), github_auth_mode="app")


def test_settings_github_readiness_modes_and_pat_file_warning(tmp_path):
    pat_file = tmp_path / "pat.txt"
    pat_file.write_text(SECRET_PAT, encoding="utf-8")
    key_path = _rsa_keypair(tmp_path)
    settings = ApiSettings(
        host="127.0.0.1",
        github_app_id="12345",
        github_private_key_path=str(key_path),
        github_installation_id="42",
        github_pat_file=str(pat_file),
        github_allowed_repos=("demo/private",),
    )
    manager = SettingsManager(tmp_path, environ={}, app_settings=settings)
    readiness = manager.snapshot()["readiness"]["github"]
    modes = {item["id"]: item for item in readiness["auth_modes"]}
    assert modes["public"]["ready"] is True
    assert modes["app"]["ready"] is True and modes["app"]["missing"] == []
    assert modes["pat"]["ready"] is True and modes["pat"]["missing"] == []
    assert readiness["pat_file"]["configured"] is True
    assert readiness["pat_file"]["readable"] is True
    assert readiness["private_key_path"]["readable"] is True
    assert SECRET_PAT not in json.dumps(readiness, ensure_ascii=False)

    incomplete = SettingsManager(
        tmp_path,
        environ={},
        app_settings=ApiSettings(
            host="127.0.0.1",
            github_app_id="12345",
            github_private_key_path=str(tmp_path / "missing.pem"),
            github_allowed_repos=("demo/private",),
        ),
    )
    bad = incomplete.snapshot()["readiness"]["github"]
    bad_modes = {item["id"]: item for item in bad["auth_modes"]}
    assert bad_modes["app"]["ready"] is False
    assert any("REPOGUARD_GITHUB_INSTALLATION_ID" in item for item in bad_modes["app"]["missing"])
    assert any("REPOGUARD_GITHUB_PRIVATE_KEY_PATH" in item for item in bad_modes["app"]["missing"])
    assert bad_modes["pat"]["ready"] is False
    assert "REPOGUARD_GITHUB_PAT" in bad_modes["pat"]["missing"]
    assert "REPOGUARD_GITHUB_ALLOWED_REPOS" not in bad_modes["pat"]["missing"]

    # 即使 .env/进程环境包含 PAT 或私钥路径，快照也不回显任何凭据内容。
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"REPOGUARD_GITHUB_PAT={SECRET_PAT}\n"
        f"REPOGUARD_GITHUB_PRIVATE_KEY_PATH={key_path}\n",
        encoding="utf-8",
    )
    from_env = SettingsManager(tmp_path, environ={}, app_settings=load_settings_empty())
    snap = from_env.snapshot()
    dumped = json.dumps(snap, ensure_ascii=False)
    assert SECRET_PAT not in dumped
    assert snap["fields"]["REPOGUARD_GITHUB_PAT"]["configured"] is True
    assert snap["fields"]["REPOGUARD_GITHUB_PAT"]["value"] == ""


def load_settings_empty():
    from repoguard.api import load_api_settings

    return load_api_settings(env={})
