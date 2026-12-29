"""ingest 层共用的输入限制、路径规范化与跳过规则。"""

from __future__ import annotations

import re

DEFAULT_MAX_DIFF_BYTES = 1_000_000
DEFAULT_MAX_FILES = 300

# 生成/构建产物目录（按路径段匹配，大小写不敏感）。
GENERATED_DIR_SEGMENTS = frozenset(
    {
        "target",
        "build",
        "dist",
        "out",
        "node_modules",
        ".idea",
        ".gradle",
        "__pycache__",
        ".pytest_cache",
        ".venv",
        "venv",
        "coverage",
        "htmlcov",
    }
)

GENERATED_FILENAMES = frozenset(
    {
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "composer.lock",
        "cargo.lock",
        "poetry.lock",
        ".ds_store",
    }
)

GENERATED_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".map",
    ".class",
    ".jar",
    ".war",
    ".ear",
    ".pyc",
    ".pyo",
    ".o",
    ".so",
    ".dll",
    ".exe",
    ".bin",
    ".generated.java",
    ".generated.js",
    ".generated.ts",
)

SENSITIVE_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".secret",
)

SENSITIVE_FILENAMES = frozenset(
    {
        ".env",
        "id_rsa",
        "id_ed25519",
        "id_dsa",
        "credentials.json",
        "secrets.json",
        "secrets.yml",
        "secrets.yaml",
    }
)

_ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template")
_SENSITIVE_DIR_SEGMENTS = frozenset({".git", ".hg", ".svn", ".repoguard"})
_GIT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@{}~^:-]*$")


def canonical_repo_path(path: str) -> str:
    """规范化为仓库相对 POSIX 路径；非法路径抛出 ValueError。

    允许并去掉前导 ``./`` 与重复斜杠；拒绝空路径、绝对路径、盘符/冒号、
    反斜杠、控制字符和任何 ``..`` 路径段。
    """
    if not isinstance(path, str):
        raise ValueError("path must be a string")
    if not path or len(path) > 1024:
        raise ValueError("path length must be between 1 and 1024")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise ValueError("path contains control characters")
    if "\\" in path:
        raise ValueError("path must use POSIX separators")
    if path.startswith("/"):
        raise ValueError("absolute paths are not allowed")
    if ":" in path:
        raise ValueError("drive letters / URI schemes are not allowed")

    segments: list[str] = []
    for segment in path.split("/"):
        if segment in {"", "."}:
            continue
        if segment == "..":
            raise ValueError("parent directory traversal is not allowed")
        segments.append(segment)
    if not segments:
        raise ValueError("path must contain at least one segment")
    return "/".join(segments)


def is_generated_path(path: str) -> bool:
    """判断路径是否属于应忽略的生成/构建产物。"""
    normalized = canonical_repo_path(path)
    lowered = normalized.lower()
    parts = lowered.split("/")
    if any(segment in GENERATED_DIR_SEGMENTS for segment in parts[:-1]):
        return True
    name = parts[-1]
    if name in GENERATED_FILENAMES:
        return True
    return any(name.endswith(suffix) for suffix in GENERATED_SUFFIXES)


def is_sensitive_path(path: str) -> bool:
    """判断路径是否属于不应送入模型/日志的密钥或凭证文件。"""
    normalized = canonical_repo_path(path)
    lowered = normalized.lower()
    parts = lowered.split("/")
    if any(segment in _SENSITIVE_DIR_SEGMENTS for segment in parts[:-1]):
        # .git/config、.git-credentials 所在的仓库元数据目录可能含远端凭据。
        return True
    name = parts[-1]
    if name in SENSITIVE_FILENAMES:
        return True
    if name.startswith(".env."):
        # .env.example / .env.sample / .env.template 是模板文件，不含真实密钥。
        return not name.endswith(_ENV_TEMPLATE_SUFFIXES)
    return any(name.endswith(suffix) for suffix in SENSITIVE_SUFFIXES)


def skip_reason_for_path(path: str) -> str | None:
    """返回文件被 ingest 跳过的原因；无需跳过时返回 None。"""
    if is_generated_path(path):
        return "generated"
    if is_sensitive_path(path):
        return "sensitive"
    return None


def validate_git_ref(ref: str) -> str:
    """校验 git revision/commit-ish，避免被解析为命令行选项或范围表达式。"""
    if not isinstance(ref, str) or not ref:
        raise ValueError("git ref must be a non-empty string")
    if len(ref) > 256:
        raise ValueError("git ref is too long")
    if ".." in ref or " " in ref or ref.endswith("/") or "//" in ref:
        raise ValueError(f"invalid git ref: {ref!r}")
    if ref.startswith("-") or not _GIT_REF_RE.fullmatch(ref):
        raise ValueError(f"invalid git ref: {ref!r}")
    return ref
