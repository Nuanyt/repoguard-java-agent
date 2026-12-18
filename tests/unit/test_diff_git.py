"""T1-1：本地 git diff 生成与解析集成测试。"""

from __future__ import annotations

import subprocess

import pytest

from repoguard.ingest import DiffTooLargeError, GitDiffError, git_diff_text, parse_git_diff


def _git(repo, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _init_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "RepoGuard Test")
    _git(repo, "config", "core.autocrlf", "false")
    return repo


def test_parse_git_diff_modified_added_and_renamed(tmp_path):
    repo = _init_repo(tmp_path)
    src = repo / "src"
    src.mkdir()
    (src / "A.java").write_text(
        "class A {\n    void a() {}\n    void b() {}\n}\n", encoding="utf-8", newline="\n"
    )
    (src / "Old.java").write_text("class Old {\n}\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")

    (src / "A.java").write_text(
        "class A {\n    void added() {}\n    void a() {}\n    void b() {}\n}\n",
        encoding="utf-8",
        newline="\n",
    )
    _git(repo, "mv", "src/Old.java", "src/New.java")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")

    text = git_diff_text(repo, "HEAD~1", "HEAD")
    assert text.startswith("diff --git ")
    assert "rename to src/New.java" in text

    parsed = parse_git_diff(repo, "HEAD~1", "HEAD")
    by_path = {f.path: f for f in parsed.files}
    assert set(by_path) == {"src/A.java", "src/New.java"}
    assert by_path["src/A.java"].status == "modified"
    assert by_path["src/A.java"].added_lines_set == frozenset({2})
    renamed = by_path["src/New.java"]
    assert renamed.status == "renamed"
    assert renamed.old_path == "src/Old.java"
    assert renamed.new_path == "src/New.java"
    assert parsed.head_file("src/Old.java") is None
    assert parsed.head_file("src/New.java") is renamed
    assert parsed.added_lines_for("src/A.java") == frozenset({2})

    # 同一 commit 的空 diff
    empty_parsed = parse_git_diff(repo, "HEAD", "HEAD")
    assert empty_parsed.files == () and empty_parsed.skipped == ()


def test_git_diff_text_context_lines_and_limits(tmp_path):
    repo = _init_repo(tmp_path)
    target = repo / "A.java"
    target.write_text(
        "".join(f"line{i}\n" for i in range(1, 21)), encoding="utf-8", newline="\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    target.write_text(
        "".join(f"line{i}\n" for i in range(1, 11))
        + "changed\n"
        + "".join(f"line{i}\n" for i in range(11, 21)),
        encoding="utf-8",
        newline="\n",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "edit")

    diff3 = git_diff_text(repo, "HEAD~1", "HEAD", context_lines=3)
    diff0 = git_diff_text(repo, "HEAD~1", "HEAD", context_lines=0)
    assert " changed" not in diff3
    assert "\n+changed\n" in diff3
    assert len(diff0) < len(diff3)
    assert " line8" in diff3
    assert " line8" not in diff0

    with pytest.raises(DiffTooLargeError):
        git_diff_text(repo, "HEAD~1", "HEAD", max_bytes=10)


def test_git_diff_argument_and_repo_validation(tmp_path):
    repo = _init_repo(tmp_path)
    with pytest.raises(ValueError):
        git_diff_text(repo, "HEAD", "HEAD", context_lines=101)
    with pytest.raises(ValueError):
        git_diff_text(repo, "HEAD", "HEAD", max_bytes=0)
    with pytest.raises(ValueError):
        git_diff_text(repo, "HEAD", "HEAD", timeout=0)
    with pytest.raises(GitDiffError):
        git_diff_text(tmp_path / "missing-repo", "HEAD", "HEAD")
    with pytest.raises(GitDiffError):
        git_diff_text(repo, "a..b", "HEAD")
    with pytest.raises(GitDiffError):
        git_diff_text(repo, "HEAD", "--output=/tmp/x")
    with pytest.raises(GitDiffError):
        parse_git_diff(tmp_path / "missing-repo", "HEAD", "HEAD")
