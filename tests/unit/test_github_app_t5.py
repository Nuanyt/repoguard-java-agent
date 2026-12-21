"""T5-1 GitHub App：JWT、installation token 缓存、allowlist、配置与权限清单。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from repoguard.api import ApiSettings, ApiSettingsError, load_api_settings
from repoguard.api.config import (
    DEFAULT_GITHUB_WEBHOOK_MAX_BYTES,
    GITHUB_ALLOWED_REPOS_ENV,
    GITHUB_APP_ID_ENV,
    GITHUB_PIPELINE_CONFIG_HASH_ENV,
    GITHUB_PRIVATE_KEY_PATH_ENV,
    GITHUB_WEBHOOK_MAX_BYTES_ENV,
    GITHUB_WEBHOOK_SECRET_ENV,
)
from repoguard.webhook import (
    GITHUB_APP_OPTIONAL_PERMISSIONS,
    GITHUB_APP_PERMISSIONS,
    GITHUB_APP_WEBHOOK_EVENTS,
    GitHubAppAuth,
    GitHubAppAuthError,
    GitHubAppConfig,
    GitHubAppConfigError,
    InstallationTokenCache,
    RepositoryAllowlist,
    normalize_repo_full_name,
    parse_repo_allowlist,
)

ROOT = Path(__file__).resolve().parents[2]
FIXED_NOW = 1_800_000_000.0
SECRET_TOKEN = "ghs_test_installation_secret_token_123"
PRIVATE_KEY_MARKER = "PRIVATE_KEY_MATERIAL_MUST_NOT_LEAK"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rsa_keypair(tmp_path: Path):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    key_path = tmp_path / "github-app-test-key.pem"
    key_path.write_bytes(private_pem)
    return key_path, public_pem


def _config(tmp_path: Path, **overrides) -> GitHubAppConfig:
    key_path, _ = _rsa_keypair(tmp_path)
    values = {
        "app_id": "12345",
        "private_key_path": str(key_path),
        "api_base_url": "https://api.github.test",
        "http_timeout_s": 5.0,
    }
    values.update(overrides)
    return GitHubAppConfig(**values)


def _auth(config: GitHubAppConfig, handler, clock=lambda: FIXED_NOW, **kwargs):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GitHubAppAuth(config, client=client, clock=clock, **kwargs), client


def test_app_jwt_is_short_lived_rs256_and_installation_token_is_cached(tmp_path):
    key_path, public_pem = _rsa_keypair(tmp_path)
    requests: list[httpx.Request] = []
    state = {"now": FIXED_NOW, "calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        state["calls"] += 1
        return httpx.Response(
            201,
            request=request,
            json={
                "token": f"{SECRET_TOKEN}_{state['calls']}",
                "expires_at": _iso(state["now"] + 900),
            },
        )

    config = GitHubAppConfig(
        app_id="12345",
        private_key_path=str(key_path),
        api_base_url="https://api.github.test",
    )
    auth, client = _auth(config, handler, clock=lambda: state["now"])
    try:
        token = auth.get_installation_token(42)
        assert token == f"{SECRET_TOKEN}_1"
        assert state["calls"] == 1
        assert len(requests) == 1
        sent = requests[0]
        assert sent.method == "POST"
        assert sent.url.path == "/app/installations/42/access_tokens"
        assert sent.url.host == "api.github.test"
        assert sent.headers["accept"] == "application/vnd.github+json"
        assert sent.headers["x-github-api-version"] == "2022-11-28"
        auth_header = sent.headers["authorization"]
        assert auth_header.startswith("Bearer ")
        app_jwt = auth_header.removeprefix("Bearer ")
        assert app_jwt and SECRET_TOKEN not in app_jwt

        header = jwt.get_unverified_header(app_jwt)
        assert header["alg"] == "RS256"
        claims = jwt.decode(
            app_jwt,
            public_pem,
            algorithms=["RS256"],
            options={"verify_exp": False, "verify_iat": False},
        )
        assert claims["iss"] == "12345"
        assert claims["iat"] == int(FIXED_NOW - 60)
        assert claims["exp"] == int(FIXED_NOW + 540)
        assert claims["exp"] - claims["iat"] <= 600

        # 缓存命中：同一 installation 不重复请求 GitHub。
        assert auth.get_installation_token(42) == f"{SECRET_TOKEN}_1"
        assert state["calls"] == 1

        # 不同 installation 独立缓存。
        assert auth.get_installation_token(7) == f"{SECRET_TOKEN}_2"
        assert state["calls"] == 2

        # 临近过期（有效期 < 60s 安全边距）时刷新。
        state["now"] = FIXED_NOW + 841
        assert auth.get_installation_token(42) == f"{SECRET_TOKEN}_3"
        assert state["calls"] == 3
        assert token not in repr(auth.cache)
        assert SECRET_TOKEN not in repr(config)
    finally:
        client.close()


def test_installation_token_errors_do_not_leak_response_body_jwt_or_private_key(tmp_path):
    key_path, _ = _rsa_keypair(tmp_path)
    responses = [
        ("http_error", httpx.Response(500, json={"message": "secret-in-github-body"})),
        ("bad_json", httpx.Response(201, text="<html>secret-in-html</html>")),
        ("missing_token", httpx.Response(201, json={"expires_at": _iso(FIXED_NOW + 900)})),
        ("bad_expiry", httpx.Response(201, json={"token": "t", "expires_at": "not-a-date"})),
        ("expired", httpx.Response(201, json={"token": "t", "expires_at": _iso(FIXED_NOW - 1)})),
        ("not_object", httpx.Response(201, json=["secret-in-list"])),
    ]
    seen_auth_headers: list[str] = []

    for name, response in responses:
        def handler(request: httpx.Request, response=response) -> httpx.Response:
            seen_auth_headers.append(request.headers.get("authorization", ""))
            return httpx.Response(
                response.status_code,
                request=request,
                content=response.content,
                headers={"content-type": response.headers.get("content-type", "text/plain")},
            )

        config = GitHubAppConfig(
            app_id=123,
            private_key_path=str(key_path),
            api_base_url="https://api.github.test",
        )
        auth, client = _auth(config, handler)
        try:
            with pytest.raises(GitHubAppAuthError) as excinfo:
                auth.get_installation_token(5)
            text = str(excinfo.value)
            assert name
            assert "secret-in-" not in text
            assert "PRIVATE_KEY_MATERIAL" not in text
            for header in seen_auth_headers:
                assert "eyJ" not in text
                assert header not in text
            assert "PRIVATE_KEY_MATERIAL" not in repr(auth.config)
        finally:
            client.close()


def test_missing_or_invalid_private_key_is_reported_without_key_content(tmp_path):
    missing = GitHubAppConfig(
        app_id="1",
        private_key_path=str(tmp_path / "missing.pem"),
        api_base_url="https://api.github.test",
    )
    auth, client = _auth(missing, lambda request: httpx.Response(500, request=request))
    try:
        with pytest.raises(GitHubAppAuthError) as excinfo:
            auth.create_app_jwt()
        assert "私钥" in str(excinfo.value)
        assert str(tmp_path) not in str(excinfo.value)
    finally:
        client.close()

    bad_key = tmp_path / "bad.pem"
    bad_key.write_text(PRIVATE_KEY_MARKER, encoding="utf-8")
    config = GitHubAppConfig(
        app_id="1",
        private_key_path=str(bad_key),
        api_base_url="https://api.github.test",
    )
    auth, client = _auth(config, lambda request: httpx.Response(500, request=request))
    try:
        with pytest.raises(GitHubAppAuthError) as excinfo:
            auth.create_app_jwt()
        assert PRIVATE_KEY_MARKER not in str(excinfo.value)
    finally:
        client.close()


def test_github_app_config_validation():
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="abc", private_key_path="/tmp/key.pem")
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="0", private_key_path="/tmp/key.pem")
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id=True, private_key_path="/tmp/key.pem")  # type: ignore[arg-type]
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="1", private_key_path="")
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="1", private_key_path="/tmp/bad\x00key.pem")
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="1", private_key_path="/tmp/key.pem", api_base_url="http://example.com")
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="1", private_key_path="/tmp/key.pem", api_base_url="https://u:p@example.com")
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="1", private_key_path="/tmp/key.pem", api_base_url="https://example.com?x=1")
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="1", private_key_path="/tmp/key.pem", http_timeout_s=0)
    with pytest.raises(GitHubAppConfigError):
        GitHubAppConfig(app_id="1", private_key_path="/tmp/key.pem", http_timeout_s=float("nan"))

    config = GitHubAppConfig(
        app_id=123,
        private_key_path="/tmp/key.pem ",
        api_base_url="http://127.0.0.1:9000/",
    )
    assert config.app_id == "123"
    assert config.private_key_path == "/tmp/key.pem"
    assert config.api_base_url == "http://127.0.0.1:9000"


def test_repository_allowlist_is_exact_case_insensitive_and_fail_closed():
    allowlist = RepositoryAllowlist(["Owner/Repo", " org/two ", "owner/repo"])
    assert allowlist.entries == ("org/two", "owner/repo")
    assert len(allowlist) == 2
    assert allowlist.is_allowed("owner/repo") is True
    assert allowlist.is_allowed("OWNER/REPO") is True
    assert "Org/Two" in allowlist
    assert allowlist.is_allowed("owner/repo-extra") is False
    assert allowlist.is_allowed("owner") is False
    assert allowlist.is_allowed("../owner/repo") is False
    assert allowlist.is_allowed(None) is False  # type: ignore[arg-type]

    empty = RepositoryAllowlist()
    assert len(empty) == 0
    assert empty.is_allowed("owner/repo") is False

    assert parse_repo_allowlist("Owner/Repo, org/two ,, owner/repo") == ("owner/repo", "org/two")
    assert parse_repo_allowlist("") == ()
    with pytest.raises(ValueError):
        parse_repo_allowlist("bad-repo")
    with pytest.raises(ValueError):
        parse_repo_allowlist("owner/repo, bad repo")
    with pytest.raises(ValueError):
        RepositoryAllowlist("owner/repo")
    with pytest.raises(ValueError):
        normalize_repo_full_name("owner/../repo")
    with pytest.raises(ValueError):
        RepositoryAllowlist(["owner/repo/extra"])


def test_api_settings_load_github_app_and_webhook_env_without_leaking_secrets():
    env = {
        GITHUB_APP_ID_ENV: " 98765 ",
        GITHUB_PRIVATE_KEY_PATH_ENV: " /run/secrets/github-app.pem ",
        GITHUB_WEBHOOK_SECRET_ENV: "  webhook-secret-value  ",
        GITHUB_ALLOWED_REPOS_ENV: "Owner/Repo, org/two",
        GITHUB_WEBHOOK_MAX_BYTES_ENV: "2048",
        GITHUB_PIPELINE_CONFIG_HASH_ENV: " cfg-v2 ",
    }
    settings = load_api_settings(env=env)
    assert settings.github_app_configured is True
    assert settings.webhook_configured is True
    assert settings.github_app_id == "98765"
    assert settings.github_private_key_path == "/run/secrets/github-app.pem"
    assert settings.github_webhook_secret == "webhook-secret-value"
    assert settings.github_allowed_repos == ("owner/repo", "org/two")
    assert settings.github_webhook_max_bytes == 2048
    assert settings.github_pipeline_config_hash == "cfg-v2"
    app_config = settings.github_app_config()
    assert app_config is not None
    assert app_config.app_id == "98765"
    assert app_config.private_key_path == "/run/secrets/github-app.pem"
    assert settings.github_repository_allowlist().is_allowed("OWNER/REPO")

    text = repr(settings)
    assert "webhook-secret-value" not in text
    assert "api-key-secret" not in repr(ApiSettings(api_key="api-key-secret"))

    defaults = load_api_settings(env={})
    assert defaults.github_app_configured is False
    assert defaults.webhook_configured is False
    assert defaults.github_app_config() is None
    assert defaults.github_allowed_repos == ()
    assert defaults.github_webhook_max_bytes == DEFAULT_GITHUB_WEBHOOK_MAX_BYTES == 5 * 1024 * 1024
    assert defaults.github_skip_draft is True
    assert defaults.github_repository_allowlist().is_allowed("owner/repo") is False

    skip = load_api_settings(env={"REPOGUARD_GITHUB_SKIP_DRAFT": "false"})
    assert skip.github_skip_draft is False

    invalid_envs = [
        {GITHUB_ALLOWED_REPOS_ENV: "bad repo"},
        {GITHUB_WEBHOOK_MAX_BYTES_ENV: "0"},
        {GITHUB_APP_ID_ENV: "abc"},
        {"REPOGUARD_GITHUB_SKIP_DRAFT": "maybe"},
        {"REPOGUARD_GITHUB_API_BASE_URL": "http://example.com"},
        {"REPOGUARD_GITHUB_HTTP_TIMEOUT_S": "0"},
        {GITHUB_PIPELINE_CONFIG_HASH_ENV: "bad\x07hash"},
    ]
    for env in invalid_envs:
        with pytest.raises(ApiSettingsError):
            load_api_settings(env=env)

    with pytest.raises(ValueError):
        ApiSettings(github_allowed_repos="owner/repo")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ApiSettings(github_allowed_repos=("bad",))
    with pytest.raises(ValueError):
        ApiSettings(github_webhook_secret="   ")
    with pytest.raises(ValueError):
        ApiSettings(github_webhook_max_bytes=0)
    with pytest.raises(ValueError):
        ApiSettings(github_skip_draft="true")  # type: ignore[arg-type]


def test_permission_manifest_is_minimal_and_documented_in_readme():
    assert GITHUB_APP_PERMISSIONS == {
        "contents": "read",
        "pull_requests": "write",
        "metadata": "read",
        "issues": "read",
    }
    assert "issues: write" not in str(GITHUB_APP_PERMISSIONS)
    assert "contents: write" not in str(GITHUB_APP_PERMISSIONS)
    assert GITHUB_APP_OPTIONAL_PERMISSIONS == {"issues": "read"}
    assert GITHUB_APP_WEBHOOK_EVENTS == ("pull_request", "issue_comment")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "contents: read" in readme
    assert "pull_requests: write" in readme
    assert "metadata: read" in readme
    assert "issues: write" in readme  # 明确说明不申请
    assert "issues: read" in readme  # 用于 issue_comment 反馈且只读
    assert "issue_comment" in readme
    assert "REPOGUARD_GITHUB_WEBHOOK_SECRET" in readme
    assert "REPOGUARD_GITHUB_APP_ID" in readme

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "*.pem" in gitignore and ".secrets/" in gitignore
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "*.pem" in dockerignore and ".secrets/" in dockerignore
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "REPOGUARD_GITHUB_WEBHOOK_SECRET=" in env_example
    assert not re.search(r"REPOGUARD_GITHUB_WEBHOOK_SECRET=[0-9a-fA-F]{16,}", env_example)
