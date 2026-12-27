"""本地工作台路径选择：目录只读浏览接口、会话边界与前端入口约束。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from repoguard.api import ApiSettings, InMemoryReviewStore, create_app
from repoguard.api.app import ApiError
from repoguard.ui import path_picker
from repoguard.ui.path_picker import list_local_directories

UI_BASE = "http://127.0.0.1:8000"
UI_HEADERS = {"X-RepoGuard-UI": "1", "Origin": UI_BASE}
STATIC_DIR = Path(__file__).resolve().parents[2] / "src" / "repoguard" / "ui" / "static"


def _client(tmp_path: Path):
    settings = ApiSettings(
        host="127.0.0.1",
        api_key="path-picker-secret",
        db_path=str(tmp_path / "picker.db"),
    )
    app = create_app(settings, enable_ui=True, project_root=tmp_path, environ={})
    client = TestClient(app, base_url=UI_BASE)
    assert client.get("/").status_code == 200
    return client, app


def _assert_error(response, status_code: int, code: str) -> dict:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    return error


def test_list_directories_returns_sorted_child_dirs_git_flags_and_parent(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "zeta").mkdir()
    (workspace / "alpha").mkdir()
    (workspace / "alpha" / ".git").mkdir()
    (workspace / "beta").mkdir()
    (workspace / "beta" / ".git").write_text("gitdir: ../real\n", encoding="utf-8")
    (workspace / "plain.txt").write_text("not a directory\n", encoding="utf-8")
    (workspace / ".hidden").mkdir()

    data = list_local_directories(str(workspace), home=workspace, roots=[{"name": "root", "path": "/"}])
    assert data["path"] == str(workspace.resolve())
    assert data["parent"] == str(workspace.parent.resolve())
    assert data["is_git"] is False
    assert data["truncated"] is False
    assert data["home"] == str(workspace.resolve())
    assert data["roots"] == [{"name": "root", "path": "/"}]
    assert [(entry["name"], entry["is_git"]) for entry in data["entries"]] == [
        ("alpha", True),
        ("beta", True),
        ("zeta", False),
    ]
    for entry in data["entries"]:
        assert entry["path"] == str(workspace.resolve() / entry["name"])
        assert set(entry) == {"name", "path", "is_git"}


def test_list_directories_include_files_returns_dirs_first_and_files(tmp_path):
    workspace = tmp_path / "mixed"
    workspace.mkdir()
    (workspace / "zeta-dir").mkdir()
    (workspace / "alpha-dir").mkdir()
    (workspace / "alpha-dir" / ".git").mkdir()
    (workspace / "b-note.txt").write_text("x", encoding="utf-8")
    (workspace / "a-Main.java").write_text("class A {}", encoding="utf-8")
    (workspace / ".hidden").write_text("x", encoding="utf-8")

    data = list_local_directories(str(workspace), include_files=True)
    assert [(entry["name"], entry["is_dir"], entry["is_git"]) for entry in data["entries"]] == [
        ("alpha-dir", True, True),
        ("zeta-dir", True, False),
        ("a-Main.java", False, False),
        ("b-note.txt", False, False),
    ]
    for entry in data["entries"]:
        assert set(entry) == {"name", "path", "is_git", "is_dir"}


def test_list_directories_truncates_and_defaults_to_home(tmp_path, monkeypatch):
    workspace = tmp_path / "many"
    workspace.mkdir()
    for index in range(5):
        (workspace / f"dir-{index}").mkdir()
    monkeypatch.setattr(path_picker, "_MAX_ENTRIES", 2)
    data = list_local_directories(str(workspace))
    assert [entry["name"] for entry in data["entries"]] == ["dir-0", "dir-1"]
    assert data["truncated"] is True

    empty_home = tmp_path / "home"
    empty_home.mkdir()
    default_data = list_local_directories(None, home=empty_home)
    assert default_data["path"] == str(empty_home.resolve())
    assert default_data["entries"] == []


def test_list_directories_rejects_invalid_paths_without_leaking_details(tmp_path):
    file_path = tmp_path / "plain.txt"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(ApiError) as relative:
        list_local_directories("relative/path")
    assert relative.value.status_code == 422 and relative.value.code == "INVALID_PATH"

    missing = tmp_path / "missing-dir"
    with pytest.raises(ApiError) as not_found:
        list_local_directories(str(missing))
    assert not_found.value.status_code == 422 and not_found.value.code == "PATH_NOT_FOUND"

    with pytest.raises(ApiError) as not_dir:
        list_local_directories(str(file_path))
    assert not_dir.value.status_code == 422 and not_dir.value.code == "PATH_NOT_DIRECTORY"

    with pytest.raises(ApiError) as control:
        list_local_directories(str(tmp_path) + "\x00bad")
    assert control.value.status_code == 422 and control.value.code == "INVALID_PATH"

    with pytest.raises(ApiError) as too_long:
        list_local_directories("a" * 5000)
    assert too_long.value.status_code == 422 and too_long.value.code == "INVALID_PATH"


def test_path_picker_route_requires_ui_session_and_returns_cache_headers(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "repo").mkdir(parents=True)
    (workspace / "repo" / ".git").mkdir()
    client, app = _client(tmp_path)
    try:
        client.cookies.clear()
        _assert_error(client.get("/ui/api/fs/dirs", params={"path": str(workspace)}), 403, "UI_HEADER_REQUIRED")
        _assert_error(
            client.get("/ui/api/fs/dirs", params={"path": str(workspace)}, headers=UI_HEADERS),
            401,
            "UI_SESSION_REQUIRED",
        )

        client.get("/")
        response = client.get("/ui/api/fs/dirs", params={"path": str(workspace)}, headers=UI_HEADERS)
        assert response.status_code == 200, response.text
        assert response.headers.get("cache-control") == "no-store"
        body = response.json()
        assert body["path"] == str(workspace.resolve())
        assert body["is_git"] is False
        assert body["parent"] == str(workspace.resolve().parent)
        assert body["home"]
        assert body["roots"]
        assert body["entries"] == [
            {
                "name": "repo",
                "path": str(workspace.resolve() / "repo"),
                "is_git": True,
            }
        ]
        assert body["truncated"] is False
        assert "picker-secret" not in response.text

        with_files = client.get(
            "/ui/api/fs/dirs",
            params={"path": str(workspace), "include_files": "1"},
            headers=UI_HEADERS,
        )
        assert with_files.status_code == 200
        assert set(with_files.json()["entries"][0]) == {"name", "path", "is_git", "is_dir"}

        default_response = client.get("/ui/api/fs/dirs", headers=UI_HEADERS)
        assert default_response.status_code == 200
        default_body = default_response.json()
        assert default_body["path"] == default_body["home"]
        assert Path(default_body["path"]).is_dir()

        _assert_error(
            client.get("/ui/api/fs/dirs", params={"path": str(tmp_path / "nope")}, headers=UI_HEADERS),
            422,
            "PATH_NOT_FOUND",
        )
        _assert_error(
            client.get("/ui/api/fs/dirs", params={"path": "relative"}, headers=UI_HEADERS),
            422,
            "INVALID_PATH",
        )
    finally:
        app.state.store.close()

    plain_app = create_app(ApiSettings(), store=InMemoryReviewStore())
    assert TestClient(plain_app).get("/ui/api/fs/dirs").status_code == 404


def test_path_picker_frontend_entry_and_modal_controls_present():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    for required in (
        "git-repo-pick-btn",
        "wb-local-pick-btn",
        "index-repo-pick-btn",
        "index-cache-pick-btn",
        "mcp-repo-pick-btn",
        "path-picker",
        "path-picker-title",
        "path-picker-subtitle",
        "path-picker-close-btn",
        "path-picker-up-btn",
        "path-picker-path-input",
        "path-picker-go-btn",
        "path-picker-shortcuts",
        "path-picker-error",
        "path-picker-list",
        "path-picker-hint",
        "path-picker-cancel-btn",
        "path-picker-select-btn",
    ):
        assert f'id="{required}"' in html, required
        if required != "path-picker":
            assert f'"{required}"' in js, required
    assert "/ui/api/fs/dirs" in js
    assert "include_files" in js
    assert "选择路径" in html
    assert "可直接输入路径" in html
    assert re.search(r"\son[a-z]+\s*=", html, flags=re.I) is None
    assert "EventSource" not in js
