"""ingest 层：diff 解析、本地 git diff 与输入守卫。"""

from .diff_parser import (
    DiffError,
    DiffFile,
    DiffLine,
    DiffParseError,
    DiffTooLargeError,
    DiffTooManyFilesError,
    Hunk,
    ParsedDiff,
    SkippedFile,
    parse_diff_file,
    parse_unified_diff,
)
from .git import GitDiffError, git_diff_text, parse_git_diff
from .guards import (
    DEFAULT_MAX_DIFF_BYTES,
    DEFAULT_MAX_FILES,
    canonical_repo_path,
    is_generated_path,
    is_sensitive_path,
    skip_reason_for_path,
    validate_git_ref,
)

__all__ = [
    "DEFAULT_MAX_DIFF_BYTES",
    "DEFAULT_MAX_FILES",
    "DiffError",
    "DiffFile",
    "DiffLine",
    "DiffParseError",
    "DiffTooLargeError",
    "DiffTooManyFilesError",
    "GitDiffError",
    "Hunk",
    "ParsedDiff",
    "SkippedFile",
    "canonical_repo_path",
    "git_diff_text",
    "is_generated_path",
    "is_sensitive_path",
    "parse_diff_file",
    "parse_git_diff",
    "parse_unified_diff",
    "skip_reason_for_path",
    "validate_git_ref",
]
