"""P1 公开 GitHub 仓库获取：输入校验、SHA pin、归档安全解压与错误映射。"""

from __future__ import annotations

import io
import json
import tarfile

import httpx
import pytest

from repoguard.integrations.github_repo import (
    GitHubRepoClient,
    inspect_github_repo,
    load_github_source,
    parse_github_repo_input,
    validate_github_ref,
    validate_repo_subpath,
)
from repoguard.scan.models import ScanError, ScanLimits, SourceFetchError

SHA = "a" * 40
JAVA = """package com.demo;
public class DemoService {
    public int add(int a, int b) { return a + b; }
}
"""


def _tar_bytes(members: list[tuple[str, bytes, bytes | None]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            if kind == tarfile.SYMTYPE:
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                info.size = 0
                archive.addfile(info)
                continue
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _members(*, extra: list[tuple[str, bytes, bytes | None]] | None = None) -> list[tuple[str, bytes, bytes | None]]:
    items: list[tuple[str, bytes, bytes | None]] = [
        ("demo-sha/README.md", b"# demo", None),
        ("demo-sha/src/DemoService.java", JAVA.encode("utf-8"), None),
        ("demo-sha/.env", b"DUMMY_SECRET_VALUE=hidden", None),
        ("demo-sha/pom.xml", b"<project/>", None),
        ("demo-sha/src/Binary.java", b"class X {\x00}", None),
    ]
    if extra:
        items.extend(extra)
    return items


def _handler(
    *,
    archive: bytes | None = None,
    commit_sha: str = SHA,
    metadata: dict | None = None,
    tree: dict | None = None,
    requests_seen: list[httpx.Request] | None = None,
):
    archive_data = archive if archive is not None else _tar_bytes(_members())
    meta = metadata if metadata is not None else {
        "full_name": "demo/app",
        "default_branch": "main",
        "private": False,
        "size": 123,
    }
    tree_payload = tree if tree is not None else {
        "truncated": False,
        "tree": [
            {"type": "tree", "path": "src"},
            {"type": "blob", "path": "src/DemoService.java", "size": 120},
            {"type": "blob", "path": ".env", "size": 10},
            {"type": "blob", "path": "pom.xml", "size": 10},
            {"type": "blob", "path": "../evil.java", "size": 5},
            {"type": "blob", "path": "docs/readme.md", "size": 5},
        ],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        if requests_seen is not None:
            requests_seen.append(request)
        path = request.url.path
        if path == "/repos/demo/app":
            return httpx.Response(200, json=meta)
        if path == "/repos/demo/app/commits/main":
            return httpx.Response(200, json={"sha": commit_sha})
        if path == f"/repos/demo/app/git/trees/{commit_sha}":
            return httpx.Response(200, json=tree_payload)
        if path == f"/repos/demo/app/tarball/{commit_sha}":
            return httpx.Response(200, content=archive_data)
        return httpx.Response(404, json={"message": "Not Found"})

    return handle


def test_parse_github_repo_input_accepts_supported_forms():
    assert parse_github_repo_input("octo-org/hello.world") == ("octo-org", "hello.world")
    assert parse_github_repo_input("https://github.com/octo/hello.git") == ("octo", "hello")
    assert parse_github_repo_input("https://www.github.com/octo/hello/") == ("octo", "hello")
    assert parse_github_repo_input("github.com/octo/hello") == ("octo", "hello")


@pytest.mark.parametrize(
    "value",
    [
        None,
        123,
        "",
        "   ",
        "a b/c",
        "a/b/c",
        "a/",
        "/b",
        "a/b\\c",
        "user@host/repo",
        "http://github.com/a/b",
        "https://user:pass@github.com/a/b",
        "https://github.com:8443/a/b",
        "https://gitlab.com/a/b",
        "https://github.com/a/b?x=1",
        "https://github.com/a/b#x",
        "https://github.com/a/b/tree/main",
        "-bad/repo",
        "a/" + "b" * 101,
        "a/b\n",
        "a/..",
    ],
)
def test_parse_github_repo_input_rejects_unsafe_inputs(value):
    with pytest.raises(ScanError) as exc_info:
        parse_github_repo_input(value)
    assert exc_info.value.code == "INVALID_GITHUB_REPO"


def test_validate_github_ref_and_repo_subpath():
    assert validate_github_ref(" main ") == "main"
    assert validate_github_ref("feature/abc-1.2") == "feature/abc-1.2"
    for ref in ("", " ", "-x", "/x", "x/", "a..b", "a//b", "a\\b", "a b", "a\n", "x" * 129, None):
        with pytest.raises(ScanError) as exc_info:
            validate_github_ref(ref)
        assert exc_info.value.code == "INVALID_GITHUB_REF"

    assert validate_repo_subpath(None) is None
    assert validate_repo_subpath("") is None
    assert validate_repo_subpath("/") is None
    assert validate_repo_subpath("src/main/") == "src/main"
    for value in ("../x", "/etc/passwd", "C:/x", "a/../../b", 123, "a" * 600):
        with pytest.raises(ScanError) as exc_info:
            validate_repo_subpath(value)
        assert exc_info.value.code == "INVALID_GITHUB_PATH"


def test_client_resolves_sha_and_sends_headers_with_optional_token():
    seen: list[httpx.Request] = []
    transport = httpx.MockTransport(_handler(requests_seen=seen))
    client = GitHubRepoClient(transport=transport, token_provider=lambda: "  demo-token  ")
    try:
        target, metadata = client.resolve_target("https://github.com/demo/app", ref="main")
        tree = client.get_tree(target.owner, target.repo, target.commit_sha)
    finally:
        client.close()
    assert target.commit_sha == SHA
    assert target.full_name == "demo/app"
    assert metadata["size"] == 123
    assert tree["tree"]
    assert all(request.headers["Accept"] == "application/vnd.github+json" for request in seen)
    assert all(request.headers["User-Agent"] == "RepoGuard/0.2.0" for request in seen)
    assert all(request.headers["X-GitHub-Api-Version"] == "2022-11-28" for request in seen)
    assert all(request.headers["Authorization"] == "Bearer demo-token" for request in seen)
    assert any(request.url.path == "/repos/demo/app/commits/main" for request in seen)
    assert client._headers().get("Authorization") == "Bearer demo-token"


def test_load_github_source_pins_commit_sha_and_sanitizes_snapshot():
    seen: list[httpx.Request] = []
    transport = httpx.MockTransport(_handler(requests_seen=seen))
    source = load_github_source("demo/app", ref="main", transport=transport)
    assert source.revision == SHA
    assert source.ref == "main"
    assert source.default_branch == "main"
    assert source.scope == "repository"
    assert source.target_scope == "repository"
    assert source.primary_file == "src/DemoService.java"
    by_path = {item.file_path: item for item in source.files}
    assert by_path["src/DemoService.java"].supported is True
    assert by_path[".env"].skip_reason == "sensitive"
    assert by_path[".env"].lines == ()
    assert by_path["src/Binary.java"].skip_reason == "binary"
    assert by_path["pom.xml"].skip_reason == "unsupported"
    assert by_path["README.md"].skip_reason == "unsupported"
    assert "DUMMY_SECRET_VALUE" not in str([item.metadata() for item in source.files])
    archive_requests = [request for request in seen if "/tarball/" in request.url.path]
    assert len(archive_requests) == 1
    assert archive_requests[0].url.path == f"/repos/demo/app/tarball/{SHA}"
    assert "main" not in archive_requests[0].url.path


def test_load_github_source_directory_filter_and_missing_directory():
    transport = httpx.MockTransport(_handler())
    source = load_github_source("demo/app", ref="main", directory="src", transport=transport)
    assert source.scope == "folder"
    assert source.target_scope == "folder"
    assert source.directory == "src"
    assert {item.file_path for item in source.files} == {"src/DemoService.java", "src/Binary.java"}

    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", ref="main", directory="not-there", transport=transport)
    assert exc_info.value.code == "GITHUB_PATH_NOT_FOUND"
    assert exc_info.value.status_code == 404


def test_load_github_source_file_directory_scope():
    archive = _tar_bytes(
        [
            ("demo-sha/src/DemoService.java", JAVA.encode("utf-8"), None),
            ("demo-sha/src/Other.java", JAVA.encode("utf-8"), None),
        ]
    )
    transport = httpx.MockTransport(_handler(archive=archive))
    source = load_github_source("demo/app", ref="main", directory="src/DemoService.java", transport=transport)
    assert source.scope == "file"
    assert source.target_scope == "whole_file"
    assert [item.file_path for item in source.files] == ["src/DemoService.java"]


@pytest.mark.parametrize(
    ("members", "code"),
    [
        ([("demo-sha/../evil.java", b"x", None)], "GITHUB_ARCHIVE_UNSAFE"),
        ([("/etc/passwd", b"x", None)], "GITHUB_ARCHIVE_UNSAFE"),
        ([("C:/evil.java", b"x", None)], "GITHUB_ARCHIVE_UNSAFE"),
        ([("demo-sha/a\\b.java", b"x", None)], "GITHUB_ARCHIVE_UNSAFE"),
        ([("demo-sha/link.java", b"", tarfile.SYMTYPE)], "GITHUB_ARCHIVE_UNSAFE"),
    ],
)
def test_load_github_source_rejects_unsafe_archive_members(members, code):
    transport = httpx.MockTransport(_handler(archive=_tar_bytes(members)))
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", ref="main", transport=transport)
    assert exc_info.value.code == code
    assert exc_info.value.status_code == 422


def test_load_github_source_rejects_corrupt_and_oversized_archive():
    transport = httpx.MockTransport(_handler(archive=b"not a tar.gz"))
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", ref="main", transport=transport)
    assert exc_info.value.code == "GITHUB_ARCHIVE_INVALID"

    too_many = _tar_bytes([(f"demo-sha/F{i}.txt", b"x", None) for i in range(102)])
    transport = httpx.MockTransport(_handler(archive=too_many))
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source(
            "demo/app",
            ref="main",
            limits=ScanLimits(max_archive_files=1),
            transport=transport,
        )
    assert exc_info.value.code == "GITHUB_REPO_TOO_LARGE"

    big = _tar_bytes([("demo-sha/src/DemoService.java", JAVA.encode("utf-8"), None)])
    transport = httpx.MockTransport(_handler(archive=big))
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source(
            "demo/app",
            ref="main",
            limits=ScanLimits(max_archive_bytes=10),
            transport=transport,
        )
    assert exc_info.value.code == "GITHUB_REPO_TOO_LARGE"


@pytest.mark.parametrize(
    ("status", "headers", "expected_code", "expected_status"),
    [
        (404, {}, "GITHUB_REPO_NOT_FOUND", 404),
        (403, {}, "GITHUB_FORBIDDEN", 403),
        (403, {"x-ratelimit-remaining": "0"}, "GITHUB_RATE_LIMITED", 429),
        (429, {}, "GITHUB_RATE_LIMITED", 429),
        (401, {}, "GITHUB_AUTH_REQUIRED", 403),
        (451, {}, "GITHUB_AUTH_REQUIRED", 451),
        (413, {}, "GITHUB_REPO_TOO_LARGE", 413),
        (500, {}, "GITHUB_FETCH_FAILED", 502),
    ],
)
def test_github_error_mapping(status, headers, expected_code, expected_status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers, text="error")

    transport = httpx.MockTransport(handler)
    client = GitHubRepoClient(transport=transport)
    try:
        with pytest.raises(SourceFetchError) as exc_info:
            client.resolve_target("demo/app")
    finally:
        client.close()
    assert exc_info.value.code == expected_code
    assert exc_info.value.status_code == expected_status


def test_github_private_repo_and_invalid_json_and_timeout():
    private_transport = httpx.MockTransport(
        _handler(metadata={"full_name": "demo/private", "default_branch": "main", "private": True})
    )
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=private_transport)
    assert exc_info.value.code == "GITHUB_PRIVATE_REPO_UNSUPPORTED"
    assert exc_info.value.status_code == 403

    invalid_transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"not-json"))
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=invalid_transport)
    assert exc_info.value.code == "GITHUB_INVALID_RESPONSE"

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    timeout_transport = httpx.MockTransport(timeout_handler)
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=timeout_transport)
    assert exc_info.value.code == "GITHUB_TIMEOUT"
    assert exc_info.value.status_code == 504


def test_github_redirect_guards_and_limits():
    def unsafe_redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://evil.example/archive.tgz"})

    transport = httpx.MockTransport(unsafe_redirect)
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=transport)
    assert exc_info.value.code == "GITHUB_UNSAFE_REDIRECT"

    def loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/repos/demo/app"})

    transport = httpx.MockTransport(loop)
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", transport=transport)
    assert exc_info.value.code == "GITHUB_FETCH_FAILED"

    def large_archive(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/demo/app":
            return httpx.Response(200, json={"full_name": "demo/app", "default_branch": "main"})
        if path == "/repos/demo/app/commits/main":
            return httpx.Response(200, json={"sha": SHA})
        return httpx.Response(200, content=b"x" * 100)

    transport = httpx.MockTransport(large_archive)
    with pytest.raises(SourceFetchError) as exc_info:
        load_github_source("demo/app", limits=ScanLimits(max_archive_bytes=10), transport=transport)
    assert exc_info.value.code == "GITHUB_REPO_TOO_LARGE"


def test_github_api_base_validation():
    for base in ("", "ftp://api.github.com", "http://api.github.com", "https://u:p@api.github.com", "https://api.github.com?x=1"):
        with pytest.raises(SourceFetchError) as exc_info:
            GitHubRepoClient(api_base_url=base)
        assert exc_info.value.code == "GITHUB_CONFIG_INVALID"
    client = GitHubRepoClient(api_base_url=" http://127.0.0.1:9999/ ")
    assert client.api_base_url == "http://127.0.0.1:9999"
    client.close()


def test_inspect_github_repo_metadata_and_tree_classification():
    seen: list[httpx.Request] = []
    transport = httpx.MockTransport(_handler(requests_seen=seen))
    report = inspect_github_repo("demo/app", ref="main", transport=transport)
    assert report["repo"] == "demo/app"
    assert report["commit_sha"] == SHA
    assert report["public_only"] is True
    assert report["private"] is False
    assert report["size_kb"] == 123
    assert report["tree"]["directories"] == ["src"]
    assert {item["file_path"] for item in report["tree"]["supported_files"]} == {
        "pom.xml",
        "src/DemoService.java",
    }
    skipped = {item["file_path"]: item for item in report["tree"]["skipped_files"]}
    assert skipped[".env"]["skip_reason"] == "sensitive"
    assert skipped["docs/readme.md"]["skip_reason"] == "unsupported"
    assert skipped["../evil.java"]["skip_reason"] == "invalid_path"
    assert report["tree"]["truncated"] is False
    assert "DUMMY_SECRET_VALUE" not in json.dumps(report)
    # inspect 不下载 tarball
    assert not any("/tarball/" in request.url.path for request in seen)

    filtered = inspect_github_repo("demo/app", ref="main", directory="src", transport=transport)
    assert {item["file_path"] for item in filtered["tree"]["supported_files"]} == {"src/DemoService.java"}
    assert len(filtered["tree"]["skipped_files"]) == 0
