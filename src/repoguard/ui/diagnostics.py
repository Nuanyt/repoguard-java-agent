"""本地工作台环境自检：端口/代理/TLS 证书/模型连通性（只读、脱敏、无密钥回显）。"""

from __future__ import annotations

import os
import platform
import socket
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from ..agents.model_policy import decide_model_policy, policy_summary
from ..tls import resolve_ca_bundle


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_proxy(raw: str | None) -> dict[str, Any] | None:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    try:
        parsed = urlsplit(text if "://" in text else f"http://{text}")
        host = parsed.hostname or ""
        port = parsed.port
        scheme = parsed.scheme or "http"
    except ValueError:
        return {"configured": True, "host": "", "port": None, "scheme": "", "malformed": True}
    return {
        "configured": True,
        "scheme": scheme,
        "host": host,
        "port": port,
        "has_credentials": bool(parsed.username or parsed.password),
    }


def _proxy_diagnostics(environ: Mapping[str, str]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        raw = environ.get(key)
        if raw is None:
            raw = environ.get(key.lower())
        if key == "NO_PROXY":
            fields[key] = {"configured": bool(raw and str(raw).strip()), "value": str(raw).strip()[:200] if raw else ""}
        else:
            fields[key] = _parse_proxy(raw) or {"configured": False}
    active = any(fields[key].get("configured") for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"))
    return {
        "active": active,
        "variables": fields,
        "recommendation": (
            "检测到代理环境变量；若访问 GitHub/模型异常，请确认代理可用，或在启动工作台时清理代理变量后重试。"
            if active
            else "未检测到 HTTP(S)_PROXY 代理变量；如本机使用系统代理/VPN，可在启动脚本中显式设置或配置自定义 CA 证书。"
        ),
    }


def _tls_diagnostics(environ: Mapping[str, str], settings: Any | None) -> dict[str, Any]:
    bundle_raw = str(
        getattr(settings, "ca_bundle_path", None)
        or resolve_ca_bundle(environ)
        or environ.get("REPOGUARD_CA_BUNDLE")
        or ""
    ).strip()
    bundle_path = Path(bundle_raw).expanduser() if bundle_raw else None
    exists = bool(bundle_path and bundle_path.is_file())
    readable = bool(exists and os.access(bundle_path, os.R_OK))
    try:
        import certifi

        certifi_path = certifi.where()
    except Exception:  # noqa: BLE001
        certifi_path = ""
    env_name = None
    if environ.get("REPOGUARD_CA_BUNDLE"):
        env_name = "REPOGUARD_CA_BUNDLE"
    elif environ.get("SSL_CERT_FILE"):
        env_name = "SSL_CERT_FILE"
    effective = str(bundle_path) if readable else (certifi_path or "system-default")
    return {
        "configured_source": env_name,
        "ca_bundle_path": str(bundle_path) if bundle_path else "",
        "ca_bundle_exists": exists,
        "ca_bundle_readable": readable,
        "certifi_path": certifi_path,
        "effective_ca": effective,
        "recommendation": (
            "自定义 CA 证书可读，将用于 GitHub / LLM HTTPS 校验。"
            if readable
            else (
                "已配置自定义 CA 证书但文件不存在或不可读，请检查 REPOGUARD_CA_BUNDLE 路径。"
                if bundle_raw
                else "未配置自定义 CA；若本机 HTTPS 加速工具/代理拦截导致证书错误，请在设置 → 高级参数配置 REPOGUARD_CA_BUNDLE。"
            )
        ),
    }


def probe_tls(
    host: str = "api.github.com",
    port: int = 443,
    *,
    ca_bundle: str | Path | None = None,
    timeout_s: float = 4.0,
) -> dict[str, Any]:
    """只读 TLS 探测：验证指定主机的证书链是否被当前 CA 信任，不发送业务请求。"""
    started = time.perf_counter()
    cafile = str(ca_bundle) if ca_bundle and Path(str(ca_bundle)).is_file() else None
    try:
        context = ssl.create_default_context(cafile=cafile)
        with socket.create_connection((host, port), timeout=timeout_s) as raw:
            with context.wrap_socket(raw, server_hostname=host) as sock:
                cert = sock.getpeercert() or {}
                subject = ", ".join(f"{k}={v}" for rdn in cert.get("subject", ()) for k, v in rdn)
                issuer = ", ".join(f"{k}={v}" for rdn in cert.get("issuer", ()) for k, v in rdn)
                return {
                    "host": host,
                    "port": port,
                    "ok": True,
                    "latency_ms": max(0, int((time.perf_counter() - started) * 1000.0)),
                    "tls_version": sock.version(),
                    "subject": subject[:200],
                    "issuer": issuer[:200],
                    "error_code": None,
                    "message": "TLS 握手与证书链校验通过",
                }
    except ssl.SSLCertVerificationError as exc:
        return {
            "host": host,
            "port": port,
            "ok": False,
            "latency_ms": max(0, int((time.perf_counter() - started) * 1000.0)),
            "tls_version": None,
            "error_code": "GITHUB_TLS_ERROR",
            "message": f"TLS 证书校验失败：{type(exc).__name__}（可能由 HTTPS 加速工具/代理/安全软件拦截导致；请配置受信任 CA 或关闭拦截）"[:300],
        }
    except (socket.timeout, TimeoutError):
        return {
            "host": host,
            "port": port,
            "ok": False,
            "latency_ms": max(0, int((time.perf_counter() - started) * 1000.0)),
            "tls_version": None,
            "error_code": "GITHUB_TIMEOUT",
            "message": f"连接 {host}:{port} 超时（{timeout_s:g}s），请检查网络/代理/防火墙",
        }
    except OSError as exc:
        return {
            "host": host,
            "port": port,
            "ok": False,
            "latency_ms": max(0, int((time.perf_counter() - started) * 1000.0)),
            "tls_version": None,
            "error_code": "NETWORK_ERROR",
            "message": f"无法连接 {host}:{port}：{type(exc).__name__}（请检查网络或代理）"[:300],
        }


def _port_open(host: str, port: int | None, timeout_s: float = 0.5) -> bool | None:
    if not port:
        return None
    check_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    try:
        with socket.create_connection((check_host, int(port)), timeout=timeout_s):
            return True
    except OSError:
        return False


def collect_diagnostics(
    *,
    settings_manager: Any | None = None,
    settings: Any | None = None,
    port: int | None = None,
    environ: Mapping[str, str] | None = None,
    probe_network: bool = False,
    probe_host: str = "api.github.com",
    probe_timeout_s: float = 4.0,
) -> dict[str, Any]:
    """汇总环境自检结果；不返回任何密钥、token 或代理凭据。"""
    process_env = dict(os.environ if environ is None else environ)
    effective_env: dict[str, str] = dict(process_env)
    effective_settings = settings
    model_status: dict[str, Any] = {}
    if settings_manager is not None:
        try:
            effective_env = {**process_env, **dict(settings_manager.effective_env())}
        except Exception:  # noqa: BLE001
            effective_env = dict(process_env)
        try:
            effective_settings = settings_manager.effective_settings()
        except Exception:  # noqa: BLE001
            pass
        try:
            model_status = settings_manager.llm_test_status(effective_settings)
        except Exception:  # noqa: BLE001
            model_status = {}

    host = str(getattr(effective_settings, "host", "127.0.0.1") or "127.0.0.1")
    configured_port = int(getattr(effective_settings, "ui_port", 8000) or 8000)
    runtime_port = int(port) if port else configured_port
    port_open = _port_open(host, runtime_port)
    proxy_info = _proxy_diagnostics(effective_env)
    tls_info = _tls_diagnostics(effective_env, effective_settings)

    provider = str(getattr(effective_settings, "llm_provider", "") or "")
    model_name = str(getattr(effective_settings, "llm_model_name", "") or "")
    base_url = str(getattr(effective_settings, "llm_base_url", "") or "")
    policy = policy_summary(
        decide_model_policy(
            model_name,
            provider=provider or "openai-compatible",
            base_url=base_url,
            environ=effective_env,
        )
    )
    live_configured = bool(getattr(effective_settings, "live_llm_configured", False))
    model_section = {
        "configured": live_configured,
        "provider": provider or "offline-stub",
        "model": model_name or "deterministic-offline-stub",
        "tier": policy.get("tier"),
        "adapter": policy.get("adapter"),
        "adapter_detail": policy,
        "connection": model_status.get("connection") or ("untested" if live_configured else "offline"),
        "connection_label": model_status.get("connection_label")
        or ("已配置 · 待测试" if live_configured else "未配置真实模型（离线 stub）"),
        "last_tested_at": model_status.get("last_tested_at"),
        "latency_ms": model_status.get("latency_ms"),
        "missing": list(getattr(effective_settings, "llm_missing_config", lambda: [])()) if effective_settings is not None and hasattr(effective_settings, "llm_missing_config") else [],
        "note": "模型连通性测试请使用“设置与模型”的“测试 LLM 连接”；本页只展示当前连接状态与适配策略，不主动消耗模型调用。",
    }

    tls_probe: dict[str, Any] | None = None
    if probe_network:
        tls_probe = probe_tls(
            probe_host,
            443,
            ca_bundle=tls_info.get("ca_bundle_path") or None,
            timeout_s=probe_timeout_s,
        )

    checks: list[dict[str, Any]] = []
    checks.append(
        {
            "id": "port",
            "title": "本地端口与监听",
            "status": "ok" if port_open else "warn",
            "detail": f"服务绑定 {host}:{runtime_port}（仅回环访问）；当前探测{'可连接' if port_open else '未连接'}；配置端口 {configured_port}。",
            "hint": "" if port_open else "若端口被占用，启动脚本会自动尝试后续端口；以终端或 .repoguard/run/ui.json 的地址为准。",
        }
    )
    checks.append(
        {
            "id": "proxy",
            "title": "代理环境变量",
            "status": "warn" if proxy_info["active"] else "ok",
            "detail": (
                "检测到代理："
                + "、".join(
                    f"{key}→{value.get('host') or '已配置'}:{value.get('port') or '-'}"
                    for key, value in proxy_info["variables"].items()
                    if key != "NO_PROXY" and value.get("configured")
                )
                + f"；NO_PROXY={'已配置' if proxy_info['variables']['NO_PROXY']['configured'] else '未配置'}"
                if proxy_info["active"]
                else "未检测到 HTTP(S)_PROXY/ALL_PROXY 代理环境变量"
            ),
            "hint": proxy_info["recommendation"],
        }
    )
    tls_status = "ok"
    tls_detail = (
        f"证书来源：{tls_info['effective_ca']}；"
        + (
            f"自定义 CA 可读（{tls_info['ca_bundle_path']}）"
            if tls_info["ca_bundle_readable"]
            else ("已配置自定义 CA 但文件不可读" if tls_info["ca_bundle_path"] else "使用默认 certifi CA")
        )
    )
    tls_hint = tls_info["recommendation"]
    if tls_info["ca_bundle_path"] and not tls_info["ca_bundle_readable"]:
        tls_status = "error"
    if tls_probe is not None:
        if tls_probe.get("ok"):
            tls_detail += f"；TLS 探测 {tls_probe['host']}:443 通过（{tls_probe.get('latency_ms')} ms，{tls_probe.get('tls_version') or 'TLS'}）"
        else:
            tls_status = "error"
            tls_detail += f"；TLS 探测失败：{tls_probe.get('error_code')} {tls_probe.get('message')}"
            tls_hint = "请关闭 HTTPS 加速/代理拦截，或导出受信任根证书合并为 PEM 并配置 REPOGUARD_CA_BUNDLE；不要长期关闭证书校验。"
    else:
        tls_detail += "；未执行网络探测（点击“运行自检（含 TLS 探测）”可验证 api.github.com）"
    checks.append(
        {
            "id": "tls",
            "title": "TLS 与 CA 证书",
            "status": tls_status,
            "detail": tls_detail,
            "hint": tls_hint,
        }
    )
    model_status_level = "ok" if model_status.get("connection") == "ok" else ("error" if model_status.get("connection") == "error" else "warn")
    checks.append(
        {
            "id": "model",
            "title": "模型配置与连通性",
            "status": model_status_level,
            "detail": (
                f"当前模型：{model_section['provider']} / {model_section['model']}（档位 {policy.get('tier')}，适配 {policy.get('adapter')}）；"
                f"状态：{model_section['connection_label']}"
                + (f"（{model_section['latency_ms']} ms）" if model_section.get("latency_ms") is not None else "")
                + (f"；缺少：{'、'.join(model_section['missing'])}" if model_section["missing"] else "")
                + (f"；决策：{policy.get('decision_reason')}" if policy.get("decision_reason") else "")
            ),
            "hint": (
                "请前往“设置与模型”填写 Provider/模型/Base URL/API Key 并点击“测试 LLM 连接”。"
                if model_status_level != "ok"
                else "模型连接测试正常；规则快扫不会调用 LLM，Agent 复核/实验深审才会使用。"
            ),
        }
    )
    issues = [check for check in checks if check["status"] in ("warn", "error")]
    overall = "error" if any(check["status"] == "error" for check in checks) else ("warn" if issues else "ok")
    return {
        "schema_version": "diagnostics-0.1",
        "generated_at": _utc_now(),
        "overall": overall,
        "runtime": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "project_root": str(getattr(settings_manager, "project_root", "") or ""),
            "env_file_exists": bool(getattr(settings_manager, "env_file", None) and Path(settings_manager.env_file).exists()),
        },
        "service": {
            "host": host,
            "configured_port": configured_port,
            "runtime_port": runtime_port,
            "port_open": port_open,
            "loopback_only": host in ("127.0.0.1", "localhost", "::1"),
        },
        "proxy": proxy_info,
        "tls": tls_info,
        "tls_probe": tls_probe,
        "model": model_section,
        "checks": checks,
        "secrets_masked": True,
    }
