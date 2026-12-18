"""T1-1：unified diff 解析器单测（≥10 组样例）。"""

from __future__ import annotations

import pytest

from repoguard.ingest import (
    DiffParseError,
    DiffTooLargeError,
    DiffTooManyFilesError,
    parse_diff_file,
    parse_unified_diff,
)
from repoguard.ingest.guards import canonical_repo_path, is_generated_path, is_sensitive_path, validate_git_ref


def test_parse_multi_hunk_line_numbers_and_added_lines():
    diff = """\
diff --git a/src/A.java b/src/A.java
index 1111111..2222222 100644
--- a/src/A.java
+++ b/src/A.java
@@ -1,4 +1,3 @@ public class A {
 line1
-old2
+new2
 line3
-old4
@@ -10,2 +10,3 @@ void next() {
 context10
+added11
 context12
"""
    parsed = parse_unified_diff(diff)
    assert len(parsed.files) == 1
    assert not parsed.skipped
    f = parsed.files[0]
    assert f.path == "src/A.java"
    assert f.old_path == "src/A.java" and f.new_path == "src/A.java"
    assert f.status == "modified"
    assert len(f.hunks) == 2
    h1 = f.hunks[0]
    assert (h1.old_start, h1.old_count, h1.new_start, h1.new_count) == (1, 4, 1, 3)
    assert h1.section == "public class A {"
    assert [(ln.kind, ln.old_line, ln.new_line, ln.content) for ln in h1.lines] == [
        ("context", 1, 1, "line1"),
        ("delete", 2, None, "old2"),
        ("add", None, 2, "new2"),
        ("context", 3, 3, "line3"),
        ("delete", 4, None, "old4"),
    ]
    h2 = f.hunks[1]
    assert (h2.old_start, h2.old_count, h2.new_start, h2.new_count) == (10, 2, 10, 3)
    assert [(ln.kind, ln.old_line, ln.new_line) for ln in h2.lines] == [
        ("context", 10, 10),
        ("add", None, 11),
        ("context", 11, 12),
    ]
    assert f.added_lines_set == frozenset({2, 11})
    assert f.max_new_line == 12
    assert parsed.head_paths == ("src/A.java",)
    assert parsed.added_lines_for("src/A.java") == frozenset({2, 11})
    assert parsed.added_lines_for("missing.java") == frozenset()


def test_new_file_and_deleted_file_status_and_paths():
    diff = """\
diff --git a/src/New.java b/src/New.java
new file mode 100644
index 0000000..1111111
--- /dev/null
+++ b/src/New.java
@@ -0,0 +1,2 @@
+class New {}
+// end
diff --git a/src/Old.java b/src/Old.java
deleted file mode 100644
index 1111111..0000000
--- a/src/Old.java
+++ /dev/null
@@ -1,2 +0,0 @@
-class Old {}
-// end
"""
    parsed = parse_unified_diff(diff)
    assert [f.path for f in parsed.files] == ["src/New.java", "src/Old.java"]
    new_file, deleted_file = parsed.files
    assert new_file.status == "added"
    assert new_file.old_path is None and new_file.new_path == "src/New.java"
    assert new_file.new_mode == "100644"
    assert new_file.added_lines_set == frozenset({1, 2})
    assert new_file.max_new_line == 2

    assert deleted_file.status == "deleted"
    assert deleted_file.old_path == "src/Old.java" and deleted_file.new_path is None
    assert deleted_file.path == "src/Old.java"
    assert deleted_file.added_lines_set == frozenset()
    assert deleted_file.max_new_line == 0
    assert parsed.head_paths == ("src/New.java",)
    assert parsed.head_file("src/Old.java") is None
    assert set(parsed.added_lines_by_path) == {"src/New.java"}


def test_rename_with_and_without_edits():
    diff = """\
diff --git a/src/A.java b/src/B.java
similarity index 100%
rename from src/A.java
rename to src/B.java
diff --git a/src/C.java b/src/D.java
similarity index 80%
rename from src/C.java
rename to src/D.java
index 1111111..2222222 100644
--- a/src/C.java
+++ b/src/D.java
@@ -1,2 +1,2 @@
 context
-old
+new
"""
    parsed = parse_unified_diff(diff)
    assert len(parsed.files) == 2
    pure, edited = parsed.files
    assert pure.status == "renamed"
    assert (pure.old_path, pure.new_path) == ("src/A.java", "src/B.java")
    assert pure.similarity == 100
    assert pure.hunks == ()
    assert pure.added_lines_set == frozenset()

    assert edited.status == "renamed"
    assert (edited.old_path, edited.new_path) == ("src/C.java", "src/D.java")
    assert edited.similarity == 80
    assert edited.added_lines_set == frozenset({2})
    assert edited.max_new_line == 2
    assert parsed.head_paths == ("src/B.java", "src/D.java")
    assert parsed.head_file("src/A.java") is None
    assert parsed.head_file("src/B.java") is pure


def test_no_newline_at_eof_marker_attaches_to_preceding_line():
    diff = """\
diff --git a/src/A.java b/src/A.java
--- a/src/A.java
+++ b/src/A.java
@@ -1,2 +1,2 @@
 line1
-old
\\ No newline at end of file
+new
\\ No newline at end of file
"""
    parsed = parse_unified_diff(diff)
    f = parsed.files[0]
    hunk = f.hunks[0]
    assert [(ln.kind, ln.old_line, ln.new_line, ln.content, ln.no_newline_at_eof) for ln in hunk.lines] == [
        ("context", 1, 1, "line1", False),
        ("delete", 2, None, "old", True),
        ("add", None, 2, "new", True),
    ]
    assert f.added_lines_set == frozenset({2})


def test_binary_files_and_git_binary_patch_are_skipped():
    diff = """\
diff --git a/assets/logo.png b/assets/logo.png
new file mode 100644
index 0000000..1234567
Binary files /dev/null and b/assets/logo.png differ
diff --git a/assets/data.bin b/assets/data.bin
index 1111111..2222222 100644
GIT binary patch
literal 10
Pabc123
def456

diff --git a/src/A.java b/src/A.java
--- a/src/A.java
+++ b/src/A.java
@@ -1 +1 @@
-a
+b
"""
    parsed = parse_unified_diff(diff)
    assert [f.path for f in parsed.files] == ["src/A.java"]
    assert [s.path for s in parsed.skipped] == ["assets/logo.png", "assets/data.bin"]
    assert all(s.reason == "binary" and s.is_binary for s in parsed.skipped)
    assert parsed.files[0].added_lines_set == frozenset({1})


@pytest.mark.parametrize("source", ["", "\n\n", "   \n\t\n"])
def test_empty_diff_returns_empty_result(source):
    parsed = parse_unified_diff(source)
    assert parsed.files == ()
    assert parsed.skipped == ()
    assert parsed.head_paths == ()
    assert parsed.added_lines_by_path == {}


def test_rejects_too_large_diff_bytes_and_file_bytes(tmp_path):
    # 字节上限按 UTF-8 字节精确检查
    with pytest.raises(DiffTooLargeError) as excinfo:
        parse_unified_diff("中" * 10, max_bytes=20)
    assert excinfo.value.actual_bytes == 30
    assert excinfo.value.max_bytes == 20

    diff = """\
diff --git a/src/A.java b/src/A.java
--- a/src/A.java
+++ b/src/A.java
@@ -1 +1 @@
-a
+b
"""
    ok_file = tmp_path / "ok.diff"
    ok_file.write_text(diff, encoding="utf-8")
    assert parse_diff_file(ok_file).files[0].path == "src/A.java"
    big_file = tmp_path / "big.diff"
    big_file.write_text(diff + "x" * 100, encoding="utf-8")
    with pytest.raises(DiffTooLargeError) as excinfo:
        parse_diff_file(big_file, max_bytes=len(diff.encode("utf-8")) + 1)
    assert excinfo.value.max_bytes == len(diff.encode("utf-8")) + 1


def test_rejects_too_many_files():
    one = """\
diff --git a/src/A.java b/src/A.java
--- a/src/A.java
+++ b/src/A.java
@@ -1 +1 @@
-a
+b
"""
    two = one + one.replace("A.java", "B.java")
    with pytest.raises(DiffTooManyFilesError) as excinfo:
        parse_unified_diff(two, max_files=1)
    assert (excinfo.value.actual_files, excinfo.value.max_files) == (2, 1)
    parsed = parse_unified_diff(two, max_files=2)
    assert len(parsed.files) == 2


def test_skips_generated_and_sensitive_paths():
    def add_file(path: str) -> str:
        return f"""\
diff --git a/{path} b/{path}
new file mode 100644
--- /dev/null
+++ b/{path}
@@ -0,0 +1 @@
+content
"""

    diff = "".join(
        add_file(path)
        for path in [
            "target/generated-sources/App.java",
            "package-lock.json",
            "config/.env",
            "config/server.pem",
            "config/.env.example",
        ]
    )
    parsed = parse_unified_diff(diff)
    assert [(s.path, s.reason) for s in parsed.skipped] == [
        ("target/generated-sources/App.java", "generated"),
        ("package-lock.json", "generated"),
        ("config/.env", "sensitive"),
        ("config/server.pem", "sensitive"),
    ]
    assert [f.path for f in parsed.files] == ["config/.env.example"]

    parsed_all = parse_unified_diff(diff, skip_generated=False, skip_sensitive=False)
    assert len(parsed_all.files) == 5
    assert parsed_all.skipped == ()


def test_quoted_unicode_space_paths_and_plain_git_header():
    diff = r"""diff --git "a/src/main/java/\344\270\255\346\226\207 Path.java" "b/src/main/java/\344\270\255\346\226\207 Path.java"
--- "a/src/main/java/\344\270\255\346\226\207 Path.java"
+++ "b/src/main/java/\344\270\255\346\226\207 Path.java"
@@ -1 +1 @@
-a
+b
diff --git a/my dir/My File.java b/my dir/My File.java
--- a/my dir/My File.java
+++ b/my dir/My File.java
@@ -1 +1 @@
-c
+d
"""
    parsed = parse_unified_diff(diff)
    assert [f.path for f in parsed.files] == [
        "src/main/java/中文 Path.java",
        "my dir/My File.java",
    ]
    assert all(f.added_lines_set == frozenset({1}) for f in parsed.files)


def test_plain_unified_diff_multiple_files_with_timestamps():
    diff = (
        "--- a/src/A.java\t2026-01-01 00:00:00.000000000 +0800\n"
        "+++ b/src/A.java\t2026-01-01 00:00:00.000000000 +0800\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
        "--- /dev/null\n"
        "+++ b/src/B.java\t2026-01-01 00:00:00.000000000 +0800\n"
        "@@ -0,0 +1 @@\n"
        "+class B {}\n"
    )
    parsed = parse_unified_diff(diff)
    assert [f.path for f in parsed.files] == ["src/A.java", "src/B.java"]
    a_file, b_file = parsed.files
    assert a_file.status == "modified" and a_file.added_lines_set == frozenset({1})
    assert b_file.status == "added" and b_file.old_path is None
    assert b_file.added_lines_set == frozenset({1})


def test_crlf_and_bare_empty_context_line_compat():
    diff = (
        "diff --git a/src/A.java b/src/A.java\r\n"
        "--- a/src/A.java\r\n"
        "+++ b/src/A.java\r\n"
        "@@ -1,2 +1,2 @@\r\n"
        " keep\r\n"
        "\r\n"
        "-old\r\n"
    )
    # 上面 hunk 声明 old=2/new=2 但只有 keep(1,1)+空上下文(2,2)+delete(old3) 超计数，应当拒绝
    with pytest.raises(DiffParseError):
        parse_unified_diff(diff)

    valid = (
        "diff --git a/src/A.java b/src/A.java\r\n"
        "--- a/src/A.java\r\n"
        "+++ b/src/A.java\r\n"
        "@@ -1,2 +1,2 @@\r\n"
        "\r\n"
        "-old\r\n"
        "+new\r\n"
    )
    parsed = parse_unified_diff(valid)
    hunk = parsed.files[0].hunks[0]
    assert [(ln.kind, ln.old_line, ln.new_line, ln.content) for ln in hunk.lines] == [
        ("context", 1, 1, ""),
        ("delete", 2, None, "old"),
        ("add", None, 2, "new"),
    ]
    assert parsed.files[0].added_lines_set == frozenset({2})


@pytest.mark.parametrize(
    "source",
    [
        # 截断 hunk
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\n@@ -1,2 +1,2 @@\n-a\n",
        # hunk 计数超出
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\n@@ -1 +1 @@\n-a\n+a\n+b\n",
        # 非法 hunk 头
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\n@@ -x +1 @@\n-a\n+b\n",
        # combined diff 不支持
        "diff --cc src/A.java\nindex aaa,bbb..ccc\n--- a/src/A.java\n+++ b/src/A.java\n",
        # 顶层垃圾行
        "hello world\n",
        # --- 后缺少 +++
        "--- a/src/A.java\n@@ -1 +1 @@\n-a\n+b\n",
        # 无前置行的 no-newline 标记
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\n@@ -1 +1 @@\n\\ No newline at end of file\n-a\n+b\n",
        # 路径穿越
        "diff --git a/../evil.java b/../evil.java\n--- a/../evil.java\n+++ b/../evil.java\n@@ -1 +1 @@\n-a\n+b\n",
        # 反斜杠路径
        "diff --git a/src\\A.java b/src\\A.java\n--- a/src\\A.java\n+++ b/src\\A.java\n@@ -1 +1 @@\n-a\n+b\n",
        # 绝对路径（+ /dev/null 之外的绝对路径）
        "--- /etc/passwd\n+++ /etc/passwd\n@@ -1 +1 @@\n-a\n+b\n",
        # hunk 前出现无效文件头
        "diff --git a/src/A.java b/src/A.java\n--- a/src/A.java\n+++ b/src/A.java\nnot-a-hunk\n",
    ],
)
def test_rejects_malformed_or_unsafe_diffs(source):
    with pytest.raises(DiffParseError):
        parse_unified_diff(source)


@pytest.mark.parametrize(
    "ref",
    ["HEAD", "HEAD~1", "main", "origin/main", "a1b2c3d", "v1.0.0", "feature/x-y_1"],
)
def test_validate_git_ref_accepts_common_refs(ref):
    assert validate_git_ref(ref) == ref


@pytest.mark.parametrize(
    "ref",
    ["", "a..b", "-x", "--output=/tmp/x", "a b", "a//b", "main/", "a\nb", "x" * 300],
)
def test_validate_git_ref_rejects_unsafe_refs(ref):
    with pytest.raises(ValueError):
        validate_git_ref(ref)


def test_path_guard_helpers():
    assert canonical_repo_path("./src//A.java") == "src/A.java"
    assert is_generated_path("build/classes/A.java")
    assert is_generated_path("web/app.min.js")
    assert is_sensitive_path("secrets/server.key")
    assert is_sensitive_path(".env")
    assert not is_sensitive_path(".env.example")
    for bad in ["", "../a.java", "a/../b.java", "/abs.java", "C:/x.java", "a\\b.java", "a\x00b.java", "a:b.java"]:
        with pytest.raises(ValueError):
            canonical_repo_path(bad)
