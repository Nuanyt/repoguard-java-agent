"""P2 本地配置管理：读取来源、脱敏展示、白名单保存与 LLM 连通性测试。

安全边界：
- 只返回密钥是否已配置与掩码状态，绝不回显 API Key、PAT、Webhook Secret；
- `.env` 更新采用白名单、原子替换与 600 权限，保留未修改条目与注释；
- 留空密钥字段表示保持已有值；保存不写入 SQLite/日志；
- LLM 测试连接只做一次最小请求，错误分类不包含堆栈、上游响应体或密钥。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, MutableMapping

import httpx
from dotenv import dotenv_values

from ..agents.model_policy import decide_model_policy, policy_summary
from ..api.config import (
    API_HOST_ENV,
    API_KEY_ENV,
    DB_PATH_ENV,
    DEFAULT_GITHUB_JOB_LEASE_S,
    DEFAULT_GITHUB_JOB_MAX_ATTEMPTS,
    DEFAULT_GITHUB_JOB_RETRY_BASE_S,
    DEFAULT_GITHUB_WORKER_POLL_INTERVAL_S,
    DEFAULT_GITHUB_WEBHOOK_MAX_BYTES,
    DEFAULT_LIVE_BUDGET_CNY,
    DEFAULT_LLM_TEMPERATURE,
    DEFAULT_LLM_TIMEOUT_S,
    DEFAULT_UI_PORT,
    ENABLE_DEEP_SCAN_ENV,
    GITHUB_ALLOWED_REPOS_ENV,
    GITHUB_API_BASE_URL_ENV,
    GITHUB_APP_ID_ENV,
    GITHUB_HTTP_TIMEOUT_ENV,
    GITHUB_INSTALLATION_ID_ENV,
    GITHUB_JOB_LEASE_ENV,
    GITHUB_JOB_MAX_ATTEMPTS_ENV,
    GITHUB_JOB_RETRY_BASE_ENV,
    GITHUB_PAT_ENV,
    GITHUB_PAT_FILE_ENV,
    GITHUB_PIPELINE_CONFIG_HASH_ENV,
    GITHUB_PRIVATE_KEY_PATH_ENV,
    GITHUB_SKIP_DRAFT_ENV,
    GITHUB_WEBHOOK_MAX_BYTES_ENV,
    GITHUB_WEBHOOK_SECRET_ENV,
    GITHUB_WORKER_POLL_INTERVAL_ENV,
    LIVE_BUDGET_DEFAULT_ENV,
    LLM_API_KEY_ENV,
    LLM_BASE_URL_ENV,
    LLM_INPUT_PRICE_ENV,
    LLM_MODEL_ENV,
    LLM_OUTPUT_PRICE_ENV,
    LLM_PROVIDER_ENV,
    LLM_TEMPERATURE_ENV,
    LLM_TIMEOUT_ENV,
    MAX_DIFF_BYTES_ENV,
    MAX_FILES_ENV,
    MAX_STORED_REVIEWS_ENV,
    OPENAI_COMPATIBLE_PROVIDERS,
    REVIEW_TIMEOUT_ENV,
    UI_PORT_ENV,
    ApiSettings,
    ApiSettingsError,
    load_api_settings,
)
from ..ingest.guards import DEFAULT_MAX_DIFF_BYTES, DEFAULT_MAX_FILES
from ..tls import CA_BUNDLE_ENV, resolve_ca_bundle

_API_KEY_FIELD = "REPOGUARD_API_KEY"
_ENV_LINE_RE = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=[ \t]*)(.*?)(\r?\n)?$")


@dataclass(frozen=True)
class SettingField:
    env_key: str
    key: str
    section: str
    label: str
    kind: str = "string"
    default: str = ""
    secret: bool = False
    help: str = ""

    def default_value(self) -> str:
        return str(self.default) if self.default is not None else ""


SETTING_FIELDS: tuple[SettingField, ...] = (
    # LLM
    SettingField(LLM_PROVIDER_ENV, "llm_provider", "llm", "LLM Provider", "string", "helloagents", help="provider 名称，例如 openai-compatible 或 helloagents"),
    SettingField(LLM_MODEL_ENV, "llm_model", "llm", "LLM 模型", "string", "", help="模型名称，例如 gpt-4o-mini"),
    SettingField(LLM_BASE_URL_ENV, "llm_base_url", "llm", "LLM Base URL", "string", "", help="OpenAI-compatible 的基础地址，不含 /chat/completions"),
    SettingField(LLM_API_KEY_ENV, "llm_api_key", "llm", "LLM API Key", "secret", "", secret=True, help="仅保存在本地 .env，不回显"),
    SettingField(LLM_TIMEOUT_ENV, "llm_timeout", "llm", "LLM 超时（秒）", "float", str(DEFAULT_LLM_TIMEOUT_S)),
    SettingField(LLM_TEMPERATURE_ENV, "llm_temperature", "llm", "LLM 温度（0-2）", "float", str(DEFAULT_LLM_TEMPERATURE)),
    SettingField(LLM_INPUT_PRICE_ENV, "llm_input_cny_per_1k", "llm", "输入价格（元/1K tokens）", "float", "0"),
    SettingField(LLM_OUTPUT_PRICE_ENV, "llm_output_cny_per_1k", "llm", "输出价格（元/1K tokens）", "float", "0"),
    # GitHub / 私有仓库 / Worker
    SettingField(GITHUB_APP_ID_ENV, "github_app_id", "github", "GitHub App ID", "string", ""),
    SettingField(GITHUB_PRIVATE_KEY_PATH_ENV, "github_private_key_path", "github", "GitHub App 私钥路径", "path", ""),
    SettingField(GITHUB_INSTALLATION_ID_ENV, "github_installation_id", "github", "Installation ID", "string", ""),
    SettingField(GITHUB_WEBHOOK_SECRET_ENV, "github_webhook_secret", "github", "Webhook Secret", "secret", "", secret=True),
    SettingField(GITHUB_ALLOWED_REPOS_ENV, "github_allowed_repos", "github", "仓库 Allowlist", "list", "", help="逗号分隔 owner/repo；私有仓库认证时必填"),
    SettingField(GITHUB_PAT_ENV, "github_pat", "github", "本地 GitHub PAT", "secret", "", secret=True, help="可选，仅保存在本地 .env 或受保护文件"),
    SettingField(GITHUB_PAT_FILE_ENV, "github_pat_file", "github", "PAT 文件路径（可选）", "path", "", help="建议 chmod 600 并加入 .gitignore"),
    SettingField(GITHUB_API_BASE_URL_ENV, "github_api_base_url", "github", "GitHub API Base URL", "string", "https://api.github.com"),
    SettingField(GITHUB_SKIP_DRAFT_ENV, "github_skip_draft", "github", "跳过草稿 PR", "bool", "true"),
    SettingField(GITHUB_PIPELINE_CONFIG_HASH_ENV, "github_pipeline_config_hash", "github", "流水线配置哈希", "string", "mvp-v1"),
    SettingField(GITHUB_HTTP_TIMEOUT_ENV, "github_http_timeout_s", "github", "GitHub HTTP 超时（秒）", "float", "10"),
    SettingField(GITHUB_WEBHOOK_MAX_BYTES_ENV, "github_webhook_max_bytes", "github", "Webhook 最大字节数", "int", str(DEFAULT_GITHUB_WEBHOOK_MAX_BYTES)),
    SettingField(GITHUB_WORKER_POLL_INTERVAL_ENV, "github_worker_poll_interval_s", "service", "Worker 轮询间隔（秒）", "float", str(DEFAULT_GITHUB_WORKER_POLL_INTERVAL_S)),
    SettingField(GITHUB_JOB_LEASE_ENV, "github_job_lease_s", "service", "任务租约（秒）", "float", str(DEFAULT_GITHUB_JOB_LEASE_S)),
    SettingField(GITHUB_JOB_MAX_ATTEMPTS_ENV, "github_job_max_attempts", "service", "任务最大尝试次数", "int", str(DEFAULT_GITHUB_JOB_MAX_ATTEMPTS)),
    SettingField(GITHUB_JOB_RETRY_BASE_ENV, "github_job_retry_base_s", "service", "任务重试基础退避（秒）", "float", str(DEFAULT_GITHUB_JOB_RETRY_BASE_S)),
    # Service / local workbench
    SettingField(API_HOST_ENV, "api_host", "service", "监听地址", "string", "127.0.0.1", help="本地工作台仅允许回环地址"),
    SettingField(UI_PORT_ENV, "ui_port", "service", "工作台端口", "int", str(DEFAULT_UI_PORT)),
    SettingField(API_KEY_ENV, "api_key", "service", "API Key", "secret", "", secret=True),
    SettingField(DB_PATH_ENV, "db_path", "service", "SQLite 数据库路径", "path", ".repoguard/repoguard.db"),
    SettingField(MAX_DIFF_BYTES_ENV, "max_diff_bytes", "service", "最大 diff 字节数", "int", str(DEFAULT_MAX_DIFF_BYTES)),
    SettingField(MAX_FILES_ENV, "max_files", "service", "最大 diff 文件数", "int", str(DEFAULT_MAX_FILES)),
    SettingField(REVIEW_TIMEOUT_ENV, "review_timeout_s", "service", "Review 超时（秒）", "float", "60"),
    SettingField(MAX_STORED_REVIEWS_ENV, "max_stored_reviews", "service", "最大存储 Review 数", "int", "1000"),
    SettingField(LIVE_BUDGET_DEFAULT_ENV, "live_budget_default_cny", "service", "Live 默认预算（元）", "float", str(DEFAULT_LIVE_BUDGET_CNY)),
    SettingField(ENABLE_DEEP_SCAN_ENV, "enable_deep_scan", "service", "启用全行 LLM 深审（实验，默认关闭）", "bool", "false", help="仅在显式开启后允许实验模式 deep_scan；需要重启工作台，仍受预算/超时/取消限制"),
    SettingField(CA_BUNDLE_ENV, "ca_bundle_path", "service", "自定义 CA 证书（PEM 路径）", "path", "", help="访问被 HTTPS 加速工具/代理拦截的 GitHub 或私有模型网关时使用；留空使用默认证书库"),
)

_FIELD_BY_ENV: dict[str, SettingField] = {item.env_key: item for item in SETTING_FIELDS}
_SECRET_ENVS: frozenset[str] = frozenset(item.env_key for item in SETTING_FIELDS if item.secret)
# 非表单字段但需从 .env / 进程环境透传给 LLM 适配层与连接测试的可选覆盖项。
_PASSTHROUGH_ENV_KEYS: frozenset[str] = frozenset(
    {
        "REPOGUARD_LLM_THINKING",
        "REPOGUARD_LLM_MAX_RETRIES",
        "REPOGUARD_LLM_RETRY_BACKOFF_S",
        "REPOGUARD_LLM_MAX_BACKOFF_S",
        "REPOGUARD_LLM_CONCURRENCY",
        "REPOGUARD_LLM_MAX_TOKENS_CAP",
        "REPOGUARD_LLM_CACHE_PATH",
    }
)

_ALIASES: dict[str, str] = {item.env_key: item.env_key for item in SETTING_FIELDS}
for _item in SETTING_FIELDS:
    _ALIASES[_item.key] = _item.env_key

_ALIASES.update(
    {
        "provider": LLM_PROVIDER_ENV,
        "model": LLM_MODEL_ENV,
        "base_url": LLM_BASE_URL_ENV,
        "timeout": LLM_TIMEOUT_ENV,
        "temperature": LLM_TEMPERATURE_ENV,
        "input_cny_per_1k": LLM_INPUT_PRICE_ENV,
        "output_cny_per_1k": LLM_OUTPUT_PRICE_ENV,
        "llm": LLM_MODEL_ENV,
        "llm_provider_name": LLM_PROVIDER_ENV,
        "llm_model_name": LLM_MODEL_ENV,
        "github_app_private_key_path": GITHUB_PRIVATE_KEY_PATH_ENV,
        "private_key_path": GITHUB_PRIVATE_KEY_PATH_ENV,
        "installation_id": GITHUB_INSTALLATION_ID_ENV,
        "webhook_secret": GITHUB_WEBHOOK_SECRET_ENV,
        "allowed_repos": GITHUB_ALLOWED_REPOS_ENV,
        "pat": GITHUB_PAT_ENV,
        "pat_file": GITHUB_PAT_FILE_ENV,
        "host": API_HOST_ENV,
        "listen": API_HOST_ENV,
        "port": UI_PORT_ENV,
        "max_cost_cny": LIVE_BUDGET_DEFAULT_ENV,
        "live_budget_cny": LIVE_BUDGET_DEFAULT_ENV,
        "deep_scan": ENABLE_DEEP_SCAN_ENV,
    }
)

_SECTION_PREFIX = {
    "llm": {
        "provider": LLM_PROVIDER_ENV,
        "model": LLM_MODEL_ENV,
        "base_url": LLM_BASE_URL_ENV,
        "api_key": LLM_API_KEY_ENV,
        "timeout": LLM_TIMEOUT_ENV,
        "timeout_s": LLM_TIMEOUT_ENV,
        "temperature": LLM_TEMPERATURE_ENV,
        "input_cny_per_1k": LLM_INPUT_PRICE_ENV,
        "output_cny_per_1k": LLM_OUTPUT_PRICE_ENV,
    },
    "github": {
        "app_id": GITHUB_APP_ID_ENV,
        "private_key_path": GITHUB_PRIVATE_KEY_PATH_ENV,
        "installation_id": GITHUB_INSTALLATION_ID_ENV,
        "webhook_secret": GITHUB_WEBHOOK_SECRET_ENV,
        "allowed_repos": GITHUB_ALLOWED_REPOS_ENV,
        "pat": GITHUB_PAT_ENV,
        "pat_file": GITHUB_PAT_FILE_ENV,
        "api_base_url": GITHUB_API_BASE_URL_ENV,
        "skip_draft": GITHUB_SKIP_DRAFT_ENV,
    },
    "service": {
        "host": API_HOST_ENV,
        "listen": API_HOST_ENV,
        "port": UI_PORT_ENV,
        "api_key": API_KEY_ENV,
        "db_path": DB_PATH_ENV,
        "max_diff_bytes": MAX_DIFF_BYTES_ENV,
        "max_files": MAX_FILES_ENV,
        "review_timeout_s": REVIEW_TIMEOUT_ENV,
        "live_budget_default_cny": LIVE_BUDGET_DEFAULT_ENV,
        "live_budget_cny": LIVE_BUDGET_DEFAULT_ENV,
        "enable_deep_scan": ENABLE_DEEP_SCAN_ENV,
        "worker_poll_interval_s": GITHUB_WORKER_POLL_INTERVAL_ENV,
        "job_lease_s": GITHUB_JOB_LEASE_ENV,
        "job_max_attempts": GITHUB_JOB_MAX_ATTEMPTS_ENV,
        "job_retry_base_s": GITHUB_JOB_RETRY_BASE_ENV,
        "ca_bundle": CA_BUNDLE_ENV,
        "ca_bundle_path": CA_BUNDLE_ENV,
    },
}


class SettingsError(ValueError):
    """设置更新校验错误；消息不包含配置值。"""

    def __init__(self, code: str, message: str, *, details: Any | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _stringify_value(value: Any, field: SettingField) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set, frozenset)):
        return ",".join(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, int):
        return str(value)
    text = str(value)
    if "\x00" in text or "\n" in text or "\r" in text:
        raise SettingsError("INVALID_SETTING_VALUE", f"{field.env_key} 不能包含换行或 NUL 字符")
    return text.strip()


def _format_env_assignment(env_key: str, value: str) -> str:
    if value == "" or any(ch.isspace() for ch in value) or any(ch in value for ch in '#"\'`$\\'):
        encoded = json.dumps(value, ensure_ascii=False)
        return f"{env_key}={encoded}"
    return f"{env_key}={value}"


def _atomic_write_env(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix=".env.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
            try:
                os.chmod(temp_name, 0o600)
            except OSError:
                pass
            os.replace(temp_name, path)
            temp_name = None
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
    except OSError as exc:
        raise SettingsError("SETTINGS_WRITE_FAILED", "无法写入本地 .env 配置") from exc
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _safe_key(raw_key: Any) -> str:
    if not isinstance(raw_key, str) or not raw_key.strip() or len(raw_key.strip()) > 128:
        raise SettingsError("INVALID_SETTINGS_FIELD", "配置字段非法")
    key = raw_key.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise SettingsError("INVALID_SETTINGS_FIELD", "配置字段非法")
    return key


def normalize_settings_updates(payload: Any) -> dict[str, Any]:
    """把 PUT/测试请求体展开为 ``ENV_KEY -> value``；拒绝未知字段。"""
    if not isinstance(payload, Mapping):
        raise SettingsError("INVALID_SETTINGS", "配置请求体必须为 JSON 对象")
    flattened: dict[str, Any] = {}
    for raw_section, raw_value in payload.items():
        section = _safe_key(raw_section)
        if section in _SECTION_PREFIX:
            if not isinstance(raw_value, Mapping):
                raise SettingsError("INVALID_SETTINGS", f"{section} 必须为对象")
            for raw_child, child_value in raw_value.items():
                child = _safe_key(raw_child)
                env_key = _SECTION_PREFIX[section].get(child)
                if env_key is None:
                    raise SettingsError("UNKNOWN_SETTINGS_FIELD", f"不支持的配置字段: {section}.{child}")
                flattened[env_key] = child_value
            continue
        env_key = _ALIASES.get(section)
        if env_key is None:
            raise SettingsError("UNKNOWN_SETTINGS_FIELD", f"不支持的配置字段: {section}")
        if env_key in flattened:
            raise SettingsError("DUPLICATE_SETTINGS_FIELD", f"配置字段重复: {env_key}")
        flattened[env_key] = raw_value
    return flattened


class SettingsManager:
    """本地 `.env` 配置读取/更新与 LLM 测试连接管理器。"""

    def __init__(
        self,
        project_root: str | Path | None = None,
        *,
        environ: MutableMapping[str, str] | None = None,
        env_file: str | Path | None = None,
        app_settings: ApiSettings | None = None,
    ) -> None:
        self.project_root = Path(project_root) if project_root is not None else Path.cwd()
        self._environ = environ
        self.env_file = Path(env_file) if env_file is not None else self.project_root / ".env"
        self.app_settings = app_settings
        self._pending_restart = False
        self._last_saved_keys: tuple[str, ...] = ()
        self._last_llm_test: dict[str, Any] | None = None

    # ------------------------------------------------------------------ 读取
    def _process_env(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    def read_env_file(self) -> dict[str, str]:
        if not self.env_file.is_file():
            return {}
        try:
            parsed = dotenv_values(self.env_file, interpolate=False)
        except Exception as exc:  # noqa: BLE001
            raise SettingsError("SETTINGS_READ_FAILED", "无法读取本地 .env 配置") from exc
        result: dict[str, str] = {}
        for key, value in parsed.items():
            if not isinstance(key, str) or value is None:
                continue
            cleaned = key.strip()
            if cleaned in _FIELD_BY_ENV or cleaned in _PASSTHROUGH_ENV_KEYS:
                result[cleaned] = str(value)
        return result

    def _app_value(self, field: SettingField) -> str | None:
        settings = self.app_settings
        if settings is None:
            return None
        attr = {
            LLM_PROVIDER_ENV: "llm_provider",
            LLM_MODEL_ENV: "llm_model_name",
            LLM_BASE_URL_ENV: "llm_base_url",
            LLM_API_KEY_ENV: "llm_api_key",
            LLM_TIMEOUT_ENV: "llm_timeout_s",
            LLM_TEMPERATURE_ENV: "llm_temperature",
            LLM_INPUT_PRICE_ENV: "llm_input_cny_per_1k",
            LLM_OUTPUT_PRICE_ENV: "llm_output_cny_per_1k",
            GITHUB_APP_ID_ENV: "github_app_id",
            GITHUB_PRIVATE_KEY_PATH_ENV: "github_private_key_path",
            GITHUB_INSTALLATION_ID_ENV: "github_installation_id",
            GITHUB_WEBHOOK_SECRET_ENV: "github_webhook_secret",
            GITHUB_ALLOWED_REPOS_ENV: "github_allowed_repos",
            GITHUB_PAT_ENV: "github_pat",
            GITHUB_PAT_FILE_ENV: "github_pat_file",
            GITHUB_API_BASE_URL_ENV: "github_api_base_url",
            GITHUB_SKIP_DRAFT_ENV: "github_skip_draft",
            GITHUB_PIPELINE_CONFIG_HASH_ENV: "github_pipeline_config_hash",
            GITHUB_HTTP_TIMEOUT_ENV: "github_http_timeout_s",
            GITHUB_WEBHOOK_MAX_BYTES_ENV: "github_webhook_max_bytes",
            GITHUB_WORKER_POLL_INTERVAL_ENV: "github_worker_poll_interval_s",
            GITHUB_JOB_LEASE_ENV: "github_job_lease_s",
            GITHUB_JOB_MAX_ATTEMPTS_ENV: "github_job_max_attempts",
            GITHUB_JOB_RETRY_BASE_ENV: "github_job_retry_base_s",
            API_HOST_ENV: "host",
            UI_PORT_ENV: "ui_port",
            API_KEY_ENV: "api_key",
            DB_PATH_ENV: "db_path",
            MAX_DIFF_BYTES_ENV: "max_diff_bytes",
            MAX_FILES_ENV: "max_files",
            REVIEW_TIMEOUT_ENV: "review_timeout_s",
            MAX_STORED_REVIEWS_ENV: "max_stored_reviews",
            LIVE_BUDGET_DEFAULT_ENV: "live_budget_default_cny",
            ENABLE_DEEP_SCAN_ENV: "enable_deep_scan",
            CA_BUNDLE_ENV: "ca_bundle_path",
        }.get(field.env_key)
        if attr is None or not hasattr(settings, attr):
            return None
        value = getattr(settings, attr)
        if value is None:
            return None
        if isinstance(value, (list, tuple, set, frozenset)):
            return ",".join(str(item) for item in value)
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)

    def _resolved_fields(self) -> dict[str, dict[str, Any]]:
        process_env = self._process_env()
        file_env = self.read_env_file()
        result: dict[str, dict[str, Any]] = {}
        for field in SETTING_FIELDS:
            source = "default"
            raw_value: str | None = None
            proc_raw = process_env.get(field.env_key)
            if proc_raw is not None and str(proc_raw).strip() != "":
                raw_value = str(proc_raw)
                source = "process_env"
            elif field.env_key in file_env and str(file_env[field.env_key]).strip() != "":
                raw_value = file_env[field.env_key]
                source = "env_file"
            elif self._app_value(field) is not None:
                raw_value = self._app_value(field)
                source = "default"
            else:
                raw_value = field.default_value()
                source = "default"
            configured = raw_value is not None and str(raw_value).strip() != ""
            entry: dict[str, Any] = {
                "key": field.env_key,
                "field": field.key,
                "section": field.section,
                "label": field.label,
                "kind": field.kind,
                "secret": field.secret,
                "source": source,
                "source_label": {
                    "process_env": "进程环境变量",
                    "env_file": ".env",
                    "default": "默认值",
                }.get(source, source),
                "default": field.default_value(),
                "configured": bool(configured),
                "requires_restart": True,
                "help": field.help,
                "editable": True,
            }
            if field.secret:
                entry["value"] = ""
                entry["masked_value"] = "已配置（******）" if configured else ""
                entry["display"] = entry["masked_value"]
            else:
                entry["value"] = raw_value or ""
                entry["display"] = raw_value or ""
            result[field.env_key] = entry
        return result

    def effective_env(self) -> dict[str, str]:
        """返回合并后的配置环境：进程环境变量 > .env > 空（由 load_api_settings 填默认值）。"""
        process_env = self._process_env()
        file_env = self.read_env_file()
        merged: dict[str, str] = {}
        for field in SETTING_FIELDS:
            proc_raw = process_env.get(field.env_key)
            if proc_raw is not None and str(proc_raw).strip() != "":
                merged[field.env_key] = str(proc_raw)
            elif field.env_key in file_env and str(file_env[field.env_key]).strip() != "":
                merged[field.env_key] = str(file_env[field.env_key])
            else:
                app_value = self._app_value(field)
                if app_value is not None and str(app_value).strip() != "":
                    merged[field.env_key] = str(app_value)
        for key in sorted(_PASSTHROUGH_ENV_KEYS):
            proc_raw = process_env.get(key)
            file_raw = file_env.get(key)
            if proc_raw is not None and str(proc_raw).strip() != "":
                merged[key] = str(proc_raw)
            elif file_raw is not None and str(file_raw).strip() != "":
                merged[key] = str(file_raw)
        # 保留非受管但影响 load_api_settings 的别名（例如 LLM_PROVIDER）由默认值/进程环境处理。
        for key, value in process_env.items():
            if key not in merged and key in ("LLM_PROVIDER", "LLM_MODEL_ID", "LLM_API_KEY", "LLM_BASE_URL"):
                merged[key] = str(value)
        return merged

    def effective_settings(self) -> ApiSettings:
        try:
            return load_api_settings(env=self.effective_env())
        except ApiSettingsError as exc:
            raise SettingsError("SETTINGS_INVALID", str(exc)) from exc

    def _github_readiness(self, settings: ApiSettings | None, fields: Mapping[str, Any]) -> dict[str, Any]:
        missing_app: list[str] = []
        if not fields[GITHUB_APP_ID_ENV]["configured"]:
            missing_app.append(GITHUB_APP_ID_ENV)
        key_path = fields[GITHUB_PRIVATE_KEY_PATH_ENV]["value"]
        if not key_path:
            missing_app.append(GITHUB_PRIVATE_KEY_PATH_ENV)
        if not fields[GITHUB_INSTALLATION_ID_ENV]["configured"]:
            missing_app.append(GITHUB_INSTALLATION_ID_ENV)
        if not fields[GITHUB_ALLOWED_REPOS_ENV]["configured"]:
            missing_app.append(GITHUB_ALLOWED_REPOS_ENV)
        # 私有仓库 App 认证需要 App ID、私钥路径、Installation ID 与 allowlist。
        app_missing = list(missing_app)
        key_path_status: dict[str, Any] = {"configured": bool(key_path), "readable": False}
        if key_path:
            resolved = Path(key_path).expanduser()
            key_path_status["readable"] = resolved.is_file() and os.access(resolved, os.R_OK)
            key_path_status["warning"] = (
                None if key_path_status["readable"] else "私钥文件不可读，请检查路径与权限"
            )
        pat_file_path = fields[GITHUB_PAT_FILE_ENV]["value"]
        pat_file_status: dict[str, Any] = {"configured": bool(pat_file_path), "readable": False, "warning": None}
        if pat_file_path:
            resolved_pat = Path(pat_file_path).expanduser()
            readable = resolved_pat.is_file() and os.access(resolved_pat, os.R_OK)
            pat_file_status["readable"] = readable
            if not readable:
                pat_file_status["warning"] = "PAT 文件不可读，请检查路径与权限"
            elif os.name != "nt":
                try:
                    import stat as _stat

                    if _stat.S_IMODE(resolved_pat.stat().st_mode) & 0o077:
                        pat_file_status["warning"] = "PAT 文件权限过宽，建议 chmod 600 并确保已加入 .gitignore"
                except OSError:
                    pass
        pat_configured = bool(fields[GITHUB_PAT_ENV]["configured"] or fields[GITHUB_PAT_FILE_ENV]["configured"])
        pat_ready = bool(fields[GITHUB_PAT_ENV]["configured"] or pat_file_status["readable"])
        pat_missing: list[str] = []
        if not pat_configured:
            pat_missing.append(GITHUB_PAT_ENV)
        if not fields[GITHUB_ALLOWED_REPOS_ENV]["configured"]:
            pat_missing.append(GITHUB_ALLOWED_REPOS_ENV)
        app_ready = not app_missing and bool(key_path_status["readable"])
        if key_path and not key_path_status["readable"]:
            app_missing = [item for item in app_missing if item != GITHUB_PRIVATE_KEY_PATH_ENV] + [
                "REPOGUARD_GITHUB_PRIVATE_KEY_PATH (不可读)"
            ]
        modes = [
            {"id": "public", "label": "公开访问", "ready": True, "missing": []},
            {"id": "app", "label": "GitHub App", "ready": app_ready, "missing": app_missing},
            {"id": "pat", "label": "PAT（本地）", "ready": pat_ready and not pat_missing, "missing": pat_missing},
        ]
        worker_missing: list[str] = []
        if not fields[GITHUB_APP_ID_ENV]["configured"]:
            worker_missing.append(GITHUB_APP_ID_ENV)
        if not key_path:
            worker_missing.append(GITHUB_PRIVATE_KEY_PATH_ENV)
        elif not key_path_status["readable"]:
            worker_missing.append("REPOGUARD_GITHUB_PRIVATE_KEY_PATH (不可读)")
        if not fields[GITHUB_ALLOWED_REPOS_ENV]["configured"]:
            worker_missing.append(GITHUB_ALLOWED_REPOS_ENV)
        return {
            "app_configured": bool(fields[GITHUB_APP_ID_ENV]["configured"] and key_path),
            "private_key_path": key_path_status,
            "installation_id_configured": bool(fields[GITHUB_INSTALLATION_ID_ENV]["configured"]),
            "webhook_configured": bool(fields[GITHUB_WEBHOOK_SECRET_ENV]["configured"]),
            "allowlist_size": len(settings.github_allowed_repos) if settings is not None else 0,
            "allowlist": list(settings.github_allowed_repos) if settings is not None else [],
            "pat_configured": pat_configured,
            "pat_file": pat_file_status,
            "auth_modes": modes,
            "worker_ready": not worker_missing,
            "worker_missing": worker_missing,
            "missing": app_missing,
        }

    @staticmethod
    def _llm_signature(provider: str | None, model: str | None, base_url: str | None) -> str:
        return "|".join(
            [
                (provider or "").strip().lower(),
                (model or "").strip(),
                (base_url or "").strip().rstrip("/"),
            ]
        )

    def _remember_llm_test(self, settings: ApiSettings, status_code: int, payload: Mapping[str, Any]) -> None:
        ok = status_code == 200 and bool(payload.get("ok") or payload.get("success"))
        raw_error = payload.get("error")
        error = raw_error if isinstance(raw_error, Mapping) else {}
        self._last_llm_test = {
            "signature": self._llm_signature(
                settings.llm_provider, settings.llm_model_name, settings.llm_base_url
            ),
            "ok": ok,
            "provider": settings.llm_provider or "",
            "model": str(payload.get("model") or settings.llm_model_name or ""),
            "configured_model": (settings.llm_model_name or "").strip(),
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "latency_ms": payload.get("latency_ms"),
            "category": None if ok else str(payload.get("category") or error.get("code") or ""),
            "code": None if ok else str(error.get("code") or ""),
            "message": str(payload.get("message") or ("LLM 连接测试成功" if ok else "LLM 连接测试失败")),
        }

    def _llm_adapter_for(self, provider: str | None, model: str | None, base_url: str | None) -> dict[str, Any]:
        try:
            env = self.effective_env()
        except Exception:  # noqa: BLE001 - 适配摘要失败不影响主流程
            env = {}
        policy = decide_model_policy(
            model or "",
            provider=provider or "openai-compatible",
            base_url=base_url or "",
            environ=env,
        )
        return policy_summary(policy)

    def llm_test_status(self, settings: ApiSettings | None = None) -> dict[str, Any]:
        """返回当前生效模型的连接状态摘要（不包含任何密钥）。"""
        effective = settings
        if effective is None:
            try:
                effective = self.effective_settings()
            except SettingsError:
                effective = None
        adapter = self._llm_adapter_for(
            effective.llm_provider if effective else None,
            effective.llm_model_name if effective else None,
            effective.llm_base_url if effective else None,
        )
        if effective is None or not effective.live_llm_configured:
            return {
                "connection": "offline",
                "connection_label": "未配置真实模型（离线 stub）",
                "ok": None,
                "provider": (effective.llm_provider if effective else "") or "",
                "model": (effective.llm_model_name if effective else "") or "",
                "base_url_configured": bool(effective.llm_base_url) if effective else False,
                "last_tested_at": None,
                "latency_ms": None,
                "category": None,
                "code": None,
                "message": "",
                "adapter": adapter,
            }
        signature = self._llm_signature(
            effective.llm_provider, effective.llm_model_name, effective.llm_base_url
        )
        test = self._last_llm_test
        if not isinstance(test, dict) or test.get("signature") != signature:
            return {
                "connection": "untested",
                "connection_label": "已配置 · 待测试",
                "ok": None,
                "provider": effective.llm_provider or "",
                "model": (effective.llm_model_name or "").strip(),
                "base_url_configured": bool(effective.llm_base_url),
                "last_tested_at": None,
                "latency_ms": None,
                "category": None,
                "code": None,
                "message": "",
                "adapter": adapter,
            }
        if test.get("ok"):
            return {
                "connection": "ok",
                "connection_label": "连接正常",
                "ok": True,
                "provider": str(test.get("provider") or effective.llm_provider or ""),
                "model": str(test.get("model") or effective.llm_model_name or ""),
                "configured_model": (effective.llm_model_name or "").strip(),
                "base_url_configured": bool(effective.llm_base_url),
                "last_tested_at": test.get("checked_at"),
                "latency_ms": test.get("latency_ms"),
                "category": None,
                "code": None,
                "message": "LLM 连接测试成功",
                "adapter": adapter,
            }
        return {
            "connection": "error",
            "connection_label": "连接失败",
            "ok": False,
            "provider": str(test.get("provider") or effective.llm_provider or ""),
            "model": str(test.get("model") or effective.llm_model_name or ""),
            "configured_model": (effective.llm_model_name or "").strip(),
            "base_url_configured": bool(effective.llm_base_url),
            "last_tested_at": test.get("checked_at"),
            "latency_ms": test.get("latency_ms"),
            "category": test.get("category"),
            "code": test.get("code"),
            "message": test.get("message") or "LLM 连接测试失败",
            "adapter": adapter,
        }

    def snapshot(self) -> dict[str, Any]:
        fields = self._resolved_fields()
        try:
            settings: ApiSettings | None = self.effective_settings()
            config_error: str | None = None
        except SettingsError as exc:
            settings = None
            config_error = "本地配置无效，请检查设置字段格式"
            _ = exc
        llm_missing = settings.llm_missing_config() if settings is not None else [LLM_PROVIDER_ENV]
        llm_ready = bool(settings is not None and settings.llm_ready())
        llm_section = {
            "ready": llm_ready,
            "missing": llm_missing,
            "provider": (settings.llm_provider if settings is not None else fields[LLM_PROVIDER_ENV]["value"]) or "",
            "model": (settings.llm_model_name if settings is not None else fields[LLM_MODEL_ENV]["value"]) or "",
            "base_url": (settings.llm_base_url if settings is not None else fields[LLM_BASE_URL_ENV]["value"]) or "",
            "api_key_configured": bool(settings.llm_api_key) if settings is not None else bool(fields[LLM_API_KEY_ENV]["configured"]),
            "adapter": self._llm_adapter_for(
                (settings.llm_provider if settings is not None else fields[LLM_PROVIDER_ENV]["value"]) or "",
                (settings.llm_model_name if settings is not None else fields[LLM_MODEL_ENV]["value"]) or "",
                (settings.llm_base_url if settings is not None else fields[LLM_BASE_URL_ENV]["value"]) or "",
            ),
            "requires_restart": True,
        }
        github_section = {"requires_restart": True, **self._github_readiness(settings, fields)}
        values: dict[str, Any] = {}
        for key, entry in fields.items():
            values[key] = "" if entry["secret"] else entry["value"]
        sections: dict[str, dict[str, Any]] = {}
        for section in ("llm", "github", "service"):
            keys = [field.env_key for field in SETTING_FIELDS if field.section == section]
            sections[section] = {
                "fields": keys,
                "requires_restart": True,
                "ready": llm_ready if section == "llm" else (github_section["app_configured"] if section == "github" else config_error is None),
            }
            if section == "llm":
                sections[section].update(llm_section)
            elif section == "github":
                sections[section].update(github_section)
        return {
            "env_file": str(self.env_file),
            "env_file_exists": self.env_file.is_file(),
            "fields": fields,
            "values": values,
            "sections": sections,
            "readiness": {
                "llm": llm_section,
                "github": github_section,
                "service": {"ready": config_error is None, "config_valid": config_error is None, "issues": [] if config_error is None else [config_error]},
            },
            "secrets_masked": True,
            "restart_required": bool(self._pending_restart),
            "last_saved_keys": list(self._last_saved_keys),
            "llm_test": self.llm_test_status(),
            "notice": "密钥仅显示是否已配置，不回显明文；模型配置保存后即时生效，其余配置变更通常需要重启工作台或受管 Worker。",
        }

    # ------------------------------------------------------------------ 更新
    def save(self, payload: Any) -> dict[str, Any]:
        updates = normalize_settings_updates(payload)
        if not updates:
            raise SettingsError("EMPTY_SETTINGS", "没有可保存的配置字段")
        file_env = self.read_env_file()
        process_env = self._process_env()
        file_updates: dict[str, str | None] = {}
        keep_secret_keys: list[str] = []
        cleared_secret_attempts: list[str] = []
        for env_key, raw_value in updates.items():
            field = _FIELD_BY_ENV[env_key]
            if field.secret and _is_blank(raw_value):
                keep_secret_keys.append(env_key)
                continue
            if not field.secret and _is_blank(raw_value):
                file_updates[env_key] = None
                continue
            value_text = _stringify_value(raw_value, field)
            if field.secret and value_text == "":
                keep_secret_keys.append(env_key)
                continue
            file_updates[env_key] = value_text
        # 构造保存后的候选环境用于整体校验（进程环境变量优先）。
        candidate_env: dict[str, str] = {}
        candidate_env.update(self.effective_env())
        for env_key, value in file_updates.items():
            if value is None:
                if env_key not in process_env:
                    candidate_env.pop(env_key, None)
            elif env_key not in process_env:
                candidate_env[env_key] = value
        for env_key in keep_secret_keys:
            if env_key not in candidate_env and env_key in file_env:
                candidate_env[env_key] = file_env[env_key]
        try:
            load_api_settings(env=candidate_env)
        except (ApiSettingsError, ValueError) as exc:
            message = str(exc)
            for env_key, value in file_updates.items():
                if value and _FIELD_BY_ENV[env_key].secret:
                    message = message.replace(value, "[redacted]")
            raise SettingsError("SETTINGS_INVALID", message or "配置校验失败") from exc
        updated_content = self._render_env_content(file_updates)
        _atomic_write_env(self.env_file, updated_content)
        self._pending_restart = True
        self._last_saved_keys = tuple(sorted(list(file_updates.keys()) + keep_secret_keys))
        saved_result: dict[str, Any] = {
            "saved": True,
            "updated_keys": sorted(file_updates.keys()),
            "kept_secret_keys": sorted(keep_secret_keys),
            "restart_required": True,
        }
        _ = cleared_secret_attempts
        return saved_result

    def _render_env_content(self, file_updates: Mapping[str, str | None]) -> str:
        existing = ""
        if self.env_file.is_file():
            try:
                existing = self.env_file.read_text(encoding="utf-8")
            except OSError as exc:
                raise SettingsError("SETTINGS_READ_FAILED", "无法读取本地 .env 配置") from exc
        lines = existing.splitlines(keepends=True)
        remaining = dict(file_updates)
        output: list[str] = []
        for line in lines:
            stripped = line.strip()
            match = _ENV_LINE_RE.match(line)
            if not match or stripped.startswith("#"):
                output.append(line)
                continue
            prefix, raw_key, sep, _old_value, ending = match.groups()
            key = raw_key.strip()
            if key in remaining:
                new_value = remaining.pop(key)
                if new_value is None:
                    # 删除非密钥字段行（保留文件其余内容）
                    continue
                newline = ending or "\n"
                output.append(f"{prefix}{key}{sep}{_format_env_assignment(key, new_value).split('=', 1)[1]}{newline}")
                continue
            output.append(line)
        if remaining:
            if output and not output[-1].endswith(("\n", "\r")):
                output.append("\n")
            for key in sorted(remaining):
                value = remaining[key]
                if value is None:
                    continue
                output.append(_format_env_assignment(key, value) + "\n")
        return "".join(output)

    # ------------------------------------------------------------------ LLM 测试连接
    def _build_test_settings(self, overrides: Any | None) -> ApiSettings:
        env = dict(self.effective_env())
        if overrides:
            normalized = normalize_settings_updates(overrides)
            file_env = self.read_env_file()
            for env_key, raw_value in normalized.items():
                if env_key not in _FIELD_BY_ENV:
                    continue
                field = _FIELD_BY_ENV[env_key]
                if field.secret and _is_blank(raw_value):
                    # 留空使用已保存/进程环境中的密钥
                    if env_key not in env and file_env.get(env_key):
                        env[env_key] = file_env[env_key]
                    continue
                if _is_blank(raw_value):
                    env.pop(env_key, None)
                    continue
                value = _stringify_value(raw_value, field)
                env[env_key] = value
        # 测试连接不应受服务端口/数据库等非 LLM 配置无效的影响：仅保留 LLM 相关键校验。
        allowed_prefixes = ("REPOGUARD_LLM_",)
        filtered = {key: value for key, value in env.items() if key.startswith(allowed_prefixes) or key in ("LLM_PROVIDER", "LLM_MODEL_ID", "LLM_API_KEY", "LLM_BASE_URL")}
        try:
            return load_api_settings(env=filtered)
        except ApiSettingsError as exc:
            raise SettingsError("LLM_CONFIG_INVALID", str(exc)) from exc

    def test_llm_connection(
        self,
        overrides: Any | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_override_s: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        try:
            settings = self._build_test_settings(overrides)
        except SettingsError as exc:
            return 400, _llm_error_payload(400, "LLM_CONFIG_INVALID", "missing_config", exc.message)
        status_code, payload = self._run_llm_test(
            settings, transport=transport, timeout_override_s=timeout_override_s
        )
        self._remember_llm_test(settings, status_code, payload)
        return status_code, payload

    def _run_llm_test(
        self,
        settings: ApiSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_override_s: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        missing = settings.llm_missing()
        if missing:
            return 400, _llm_error_payload(
                400,
                "LLM_CONFIG_MISSING",
                "missing_config",
                "LLM 配置不完整，请补齐：" + "、".join(missing),
                missing=missing,
            )
        provider = (settings.llm_provider or "").strip().lower()
        if provider not in OPENAI_COMPATIBLE_PROVIDERS:
            return 400, _llm_error_payload(
                400,
                "LLM_CONNECTION_UNSUPPORTED",
                "unsupported_provider",
                "当前 Provider 不支持本地连通性测试；请使用 openai-compatible 或直接在审查时验证",
            )
        base_url = (settings.llm_base_url or "").rstrip("/")
        if base_url.endswith("/chat/completions"):
            endpoint = base_url
        else:
            endpoint = base_url + "/chat/completions"
        timeout_s = float(timeout_override_s if timeout_override_s is not None else min(float(settings.llm_timeout_s), 15.0))
        if timeout_s <= 0:
            timeout_s = 1.0
        policy = decide_model_policy(
            settings.llm_model_name,
            provider=provider,
            base_url=base_url,
            environ=self.effective_env(),
        )
        payload: dict[str, Any] = {
            "model": settings.llm_model_name,
            "messages": [{"role": "user", "content": "ping"}],
        }
        if policy.send_temperature:
            payload["temperature"] = float(settings.llm_temperature)
        payload[policy.token_param] = 16 if policy.thinking_disabled else 5
        payload["stream"] = False
        if policy.send_thinking_param:
            payload["thinking"] = {"type": "disabled" if policy.thinking_disabled else "enabled"}
        headers = {
            "Authorization": f"Bearer {settings.llm_api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        started = time.monotonic()
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(timeout_s),
            "follow_redirects": False,
        }
        ca_bundle = settings.ca_bundle_path or resolve_ca_bundle(self.effective_env())
        if ca_bundle:
            client_kwargs["verify"] = ca_bundle
        if transport is not None:
            client_kwargs["transport"] = transport
        try:
            with httpx.Client(**client_kwargs) as client:
                response = client.post(endpoint, json=payload, headers=headers)
        except httpx.TimeoutException:
            return 504, _llm_error_payload(504, "LLM_TIMEOUT", "timeout", "LLM 连接测试超时，请检查网络或增大超时时间")
        except httpx.ConnectError as exc:
            text = str(exc).lower()
            if any(marker in text for marker in ("certificate", "cert verify", "ssl", "tls")):
                return 502, _llm_error_payload(
                    502,
                    "LLM_TLS_ERROR",
                    "tls_error",
                    "LLM HTTPS 证书校验失败：请关闭 HTTPS 加速/代理拦截，或在设置 → 高级参数配置受信任的 CA 证书（REPOGUARD_CA_BUNDLE）",
                )
            return 502, _llm_error_payload(502, "LLM_NETWORK_ERROR", "network_error", "无法连接 LLM 服务，请检查 Base URL、代理与网络")
        except httpx.HTTPError:
            return 502, _llm_error_payload(502, "LLM_NETWORK_ERROR", "network_error", "无法连接 LLM 服务，请检查 Base URL 与网络")
        latency_ms = int(round((time.monotonic() - started) * 1000))
        if response.status_code in (401, 403):
            return 502, _llm_error_payload(
                502,
                "LLM_AUTH_FAILED",
                "auth_failed",
                "LLM 认证失败（HTTP 401/403），请检查 API Key 与模型权限",
                latency_ms=latency_ms,
            )
        if response.status_code == 429:
            return 502, _llm_error_payload(
                502,
                "LLM_RATE_LIMITED",
                "rate_limited",
                "LLM 服务限流（HTTP 429），请稍后重试",
                latency_ms=latency_ms,
            )
        if response.status_code >= 400:
            return 502, _llm_error_payload(
                502,
                "LLM_REQUEST_FAILED",
                "request_failed",
                f"LLM 服务返回错误（HTTP {response.status_code}）",
                latency_ms=latency_ms,
            )
        try:
            data = response.json()
        except (ValueError, TypeError):
            return 502, _llm_error_payload(502, "LLM_UNEXPECTED_RESPONSE", "unexpected_response", "LLM 返回了非 JSON 响应", latency_ms=latency_ms)
        if not isinstance(data, dict):
            return 502, _llm_error_payload(502, "LLM_UNEXPECTED_RESPONSE", "unexpected_response", "LLM 返回了无法识别的响应格式", latency_ms=latency_ms)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return 502, _llm_error_payload(502, "LLM_UNEXPECTED_RESPONSE", "unexpected_response", "LLM 响应缺少 choices 字段", latency_ms=latency_ms)
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        model_name = data.get("model") if isinstance(data.get("model"), str) and data.get("model") else settings.llm_model_name
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        prompt_tokens = usage.get("prompt_tokens") if isinstance(usage.get("prompt_tokens"), int) else 0
        completion_tokens = usage.get("completion_tokens") if isinstance(usage.get("completion_tokens"), int) else 0
        total_tokens = usage.get("total_tokens") if isinstance(usage.get("total_tokens"), int) else prompt_tokens + completion_tokens
        estimate = (
            (prompt_tokens / 1000.0) * float(settings.llm_input_cny_per_1k)
            + (completion_tokens / 1000.0) * float(settings.llm_output_cny_per_1k)
        )
        content = message.get("content") if isinstance(message.get("content"), str) else ""
        return 200, {
            "success": True,
            "ok": True,
            "status": "ok",
            "provider": settings.llm_provider,
            "model": model_name,
            "latency_ms": latency_ms,
            "adapter": policy_summary(policy),
            "stats": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "estimated_cost_cny": round(estimate, 6),
                "response_chars": len(content),
            },
            "message": "LLM 连接测试成功",
        }


def _llm_error_payload(
    status_code: int,
    code: str,
    category: str,
    message: str,
    *,
    missing: list[str] | None = None,
    latency_ms: int | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if missing:
        error["details"] = {"missing": missing}
    payload: dict[str, Any] = {
        "success": False,
        "ok": False,
        "status": "error",
        "category": category,
        "error": error,
        "message": message,
    }
    if missing:
        payload["missing"] = list(missing)
    if latency_ms is not None:
        payload["latency_ms"] = latency_ms
    _ = status_code
    return payload


def test_llm_connection(
    settings: ApiSettings,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """直接基于 ApiSettings 做最小 LLM 连通性测试（供测试与路由复用）。"""
    manager = SettingsManager(environ={}, app_settings=settings)
    # 绕过 app_settings 默认来源，直接用给定 settings 的字段构造 overrides。
    overrides: dict[str, Any] = {
        LLM_PROVIDER_ENV: settings.llm_provider or "",
        LLM_MODEL_ENV: settings.llm_model_name or "",
        LLM_BASE_URL_ENV: settings.llm_base_url or "",
        LLM_TIMEOUT_ENV: settings.llm_timeout_s,
        LLM_TEMPERATURE_ENV: settings.llm_temperature,
        LLM_INPUT_PRICE_ENV: settings.llm_input_cny_per_1k,
        LLM_OUTPUT_PRICE_ENV: settings.llm_output_cny_per_1k,
    }
    if settings.llm_api_key:
        overrides[LLM_API_KEY_ENV] = settings.llm_api_key
    return manager.test_llm_connection(overrides, transport=transport, timeout_override_s=timeout_s)


__all__ = [
    "SETTING_FIELDS",
    "SettingField",
    "SettingsError",
    "SettingsManager",
    "normalize_settings_updates",
    "test_llm_connection",
]
