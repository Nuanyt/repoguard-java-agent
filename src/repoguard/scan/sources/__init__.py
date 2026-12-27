"""扫描源加载：本地路径、IDE 活动文档、GitHub 公共仓库。"""

from .common import (
    PreparedFile,
    build_snapshot_file_from_text,
    classify_relative_path,
    decode_utf8,
    language_for_path,
    read_text_file_limited,
    skipped_file,
)
from .local import LocalSource, load_local_source

__all__ = [
    "LocalSource",
    "PreparedFile",
    "build_snapshot_file_from_text",
    "classify_relative_path",
    "decode_utf8",
    "language_for_path",
    "load_local_source",
    "read_text_file_limited",
    "skipped_file",
]
