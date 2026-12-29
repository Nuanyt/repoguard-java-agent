"""自定义 CA 证书配置（REPOGUARD_CA_BUNDLE > SSL_CERT_FILE > 默认证书库）。

本地/企业网络中的 HTTPS 加速工具、安全网关或杀毒软件可能在 TLS 层替换证书
（例如 SteamTools / Watt Toolkit、公司代理或 HTTPS 扫描）。Python 的 httpx 默认
只信任 certifi 的公共根证书，遇到此类中间证书会报 CERTIFICATE_VERIFY_FAILED。
可通过 ``REPOGUARD_CA_BUNDLE`` 指向包含信任根证书的 PEM bundle（通常是 certifi 的
cacert.pem 加上组织根证书）来恢复 GitHub / LLM 访问。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

CA_BUNDLE_ENV = "REPOGUARD_CA_BUNDLE"
CA_BUNDLE_FALLBACK_ENVS = ("SSL_CERT_FILE",)


def resolve_ca_bundle(env: Mapping[str, str] | None = None) -> str | None:
    """返回自定义 CA bundle 路径；未配置时返回 None（使用默认证书库）。"""
    source = os.environ if env is None else env
    for key in (CA_BUNDLE_ENV, *CA_BUNDLE_FALLBACK_ENVS):
        raw = source.get(key)
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            return text
    return None


def ca_bundle_verify(env: Mapping[str, str] | None = None) -> Any:
    """返回可直接传给 ``httpx.Client(verify=...)`` 的取值。"""
    path = resolve_ca_bundle(env)
    return path if path else True


__all__ = ["CA_BUNDLE_ENV", "CA_BUNDLE_FALLBACK_ENVS", "resolve_ca_bundle", "ca_bundle_verify"]
