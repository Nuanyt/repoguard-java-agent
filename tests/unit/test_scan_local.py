"""P1 本地文件/文件夹扫描源：路径校验、跳过原因、限制与只读快照。"""

from __future__ import annotations


import pytest

from repoguard.scan.models import ScanError, ScanLimits
from repoguard.scan.sources import load_local_source

JAVA = """package com.demo;
public class DemoService {
    public int add(int a, int b) {
        return a + b;
    }
}
"""
MAPPER = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
<mapper namespace="com.demo.DemoMapper">
  <select id="findAll" resultType="com.demo.Demo">select * from demo</select>
</mapper>
"""


def test_local_single_file_snapshot_selection_and_repo_label(tmp_path):
    path = tmp_path / "DemoService.java"
    path.write_text(JAVA, encoding="utf-8", newline="\n")
    source = load_local_source(str(path), repo_label="my-repo")
    assert source.repo == "my-repo"
    assert source.primary_file == "DemoService.java"
    assert source.files[0].supported is True
    assert source.files[0].total_lines == 6
    assert source.files[0].target_lines == frozenset(range(1, 7))
    assert source.content_hash == source.files[0].content_hash
    assert "return a + b;" not in str(source.files[0].metadata())

    selected = load_local_source(str(path), selection=(2, 3))
    assert selected.files[0].target_lines == frozenset({2, 3})
    with pytest.raises(ScanError) as exc_info:
        load_local_source(str(path), selection=(1, 99))
    assert exc_info.value.code == "INVALID_LINE_RANGE"
    with pytest.raises(ScanError) as exc_info:
        load_local_source(str(path), selection=(0, 2))
    assert exc_info.value.code == "INVALID_LINE_RANGE"


def test_local_directory_reports_skipped_reasons_without_reading_secrets(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "DemoService.java").write_text(JAVA, encoding="utf-8", newline="\n")
    (tmp_path / "src" / "DemoMapper.xml").write_text(MAPPER, encoding="utf-8", newline="\n")
    (tmp_path / "src" / "plain.xml").write_text("<project><name>demo</name></project>", encoding="utf-8")
    (tmp_path / "pom.xml").write_text("<project/>", encoding="utf-8")
    (tmp_path / ".env").write_text("DUMMY_SECRET_VALUE=hidden\n", encoding="utf-8")
    (tmp_path / "src" / "Binary.java").write_bytes(b"class A {\x00\x01}")
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "Generated.java").write_text(JAVA, encoding="utf-8")
    (tmp_path / "src" / "notes.txt").write_text("hello", encoding="utf-8")

    source = load_local_source(str(tmp_path))
    assert source.is_directory is True
    by_path = {item.file_path: item for item in source.files}
    assert by_path["src/DemoService.java"].supported is True
    assert by_path["src/DemoMapper.xml"].supported is True
    assert by_path["src/DemoMapper.xml"].language == "mybatis_xml"
    assert by_path["src/plain.xml"].skip_reason == "unsupported"
    assert by_path["pom.xml"].skip_reason == "unsupported"
    assert by_path[".env"].skip_reason == "sensitive"
    assert by_path[".env"].lines == ()
    assert by_path["src/Binary.java"].skip_reason == "binary"
    assert by_path["target/"].skip_reason == "generated"
    assert by_path["target/"].language == "directory"
    assert by_path["src/notes.txt"].skip_reason == "unsupported"
    assert "target/Generated.java" not in by_path
    assert "DUMMY_SECRET_VALUE" not in str(source.files[0].metadata())
    assert source.primary_file == "src/DemoMapper.xml"  # sorted first supported file
    assert source.repo == tmp_path.name
    assert all(item.skip_reason is not None for item in source.files if item.file_path == ".env")


def test_local_directory_applies_file_size_line_and_count_limits(tmp_path):
    (tmp_path / "A.java").write_text(JAVA, encoding="utf-8")
    (tmp_path / "B.java").write_text(JAVA, encoding="utf-8")
    (tmp_path / "Big.java").write_text("x" * 300, encoding="utf-8")
    (tmp_path / "Long.java").write_text("class L {\n" + "// x\n" * 20 + "}\n", encoding="utf-8")

    by_count = {item.file_path: item for item in load_local_source(str(tmp_path), limits=ScanLimits(max_files=1)).files}
    assert by_count["A.java"].supported is True
    assert by_count["B.java"].skip_reason == "too_many_files"

    size_dir = tmp_path / "size"
    size_dir.mkdir()
    (size_dir / "A.java").write_text(JAVA, encoding="utf-8")
    (size_dir / "Big.java").write_text("x" * 300, encoding="utf-8")
    by_size = {item.file_path: item for item in load_local_source(str(size_dir), limits=ScanLimits(max_file_bytes=150)).files}
    assert by_size["A.java"].supported is True
    assert by_size["Big.java"].skip_reason == "too_large"

    lines_dir = tmp_path / "lines"
    lines_dir.mkdir()
    (lines_dir / "A.java").write_text(JAVA, encoding="utf-8")
    (lines_dir / "Long.java").write_text("class L {\n" + "// x\n" * 20 + "}\n", encoding="utf-8")
    by_lines = {item.file_path: item for item in load_local_source(str(lines_dir), limits=ScanLimits(max_total_lines=10)).files}
    assert by_lines["A.java"].supported is True
    assert by_lines["Long.java"].skip_reason == "too_many_lines"

def test_local_source_rejects_bad_paths_missing_and_folder_selection(tmp_path):
    for raw in ("", "   ", "bad\x00path"):
        with pytest.raises(ScanError) as exc_info:
            load_local_source(raw)
        assert exc_info.value.code == "INVALID_LOCAL_PATH"
    missing = tmp_path / "missing"
    with pytest.raises(ScanError) as exc_info:
        load_local_source(str(missing))
    assert exc_info.value.code == "LOCAL_PATH_NOT_FOUND"
    assert exc_info.value.status_code == 404
    with pytest.raises(ScanError) as exc_info:
        load_local_source(str(tmp_path), selection=(1, 2))
    assert exc_info.value.code == "INVALID_LINE_RANGE"


def test_local_source_skips_sensitive_single_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text("DUMMY_SECRET_VALUE=hidden\n", encoding="utf-8")
    source = load_local_source(str(path))
    item = source.files[0]
    assert item.supported is False
    assert item.skip_reason == "sensitive"
    assert item.lines == ()
    assert item.content_hash == ""


def test_local_source_rejects_symlink_root_when_supported(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "A.java").write_text(JAVA, encoding="utf-8")
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this platform")
    with pytest.raises(ScanError) as exc_info:
        load_local_source(str(link))
    assert exc_info.value.code == "SYMLINK_NOT_ALLOWED"
