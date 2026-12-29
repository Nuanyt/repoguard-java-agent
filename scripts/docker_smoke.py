"""Docker Compose 冒烟测试：构建 → 启动 → 健康检查/鉴权 API → 清理。

用法：
    .venv/Scripts/python.exe scripts/docker_smoke.py [--keep] [--timeout 180]

说明：
- 需要本机 Docker Engine + Docker Compose v2；若 `docker` 不存在会明确返回 SKIP（退出码 2）。
- 自动准备临时 `.env`（不存在时从 `.env.example` 生成并写入随机 REPOGUARD_API_KEY），测试结束恢复。
- 不写公网端口：Compose 默认绑定 127.0.0.1，使用 REPOGUARD_HOST_PORT 指定随机高位端口避免冲突。
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run(cmd: list[str], *, env: dict[str, str] | None = None, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _http_get(url: str, *, headers: dict[str, str] | None = None, timeout: float = 5.0) -> tuple[int, str, dict[str, str]]:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace"), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace"), dict(exc.headers)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="失败时保留容器便于排查")
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    if not shutil.which("docker"):
        print("SKIP: 未检测到 docker 命令（需要 Docker Engine + Docker Compose v2）；本次未执行真实容器冒烟。", file=sys.stderr)
        return 2
    version = _run(["docker", "compose", "version"], timeout=20)
    if version.returncode != 0:
        print(f"SKIP: docker compose 不可用: {(version.stderr or version.stdout).strip()[:200]}", file=sys.stderr)
        return 2
    info = _run(["docker", "info"], timeout=20)
    if info.returncode != 0:
        print(f"SKIP: Docker daemon 未运行: {(info.stderr or info.stdout).strip()[:200]}", file=sys.stderr)
        return 2

    env_path = ROOT / ".env"
    env_created = False
    backup = env_path.read_bytes() if env_path.is_file() else None
    port = _free_port()
    api_key = f"smoke-{secrets.token_urlsafe(18)}"
    try:
        if backup is None:
            example = ROOT / ".env.example"
            text = example.read_text(encoding="utf-8") if example.is_file() else ""
            lines = [line for line in text.splitlines() if not line.strip().startswith("REPOGUARD_API_KEY=")]
            lines.append(f"REPOGUARD_API_KEY={api_key}")
            env_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")
            env_created = True
        else:
            # 已有 .env 时从中读取 API Key（若未配置则使用随机值覆盖为临时文件，测试后恢复）
            existing_key = ""
            for line in backup.decode("utf-8", errors="replace").splitlines():
                if line.strip().startswith("REPOGUARD_API_KEY="):
                    existing_key = line.split("=", 1)[1].strip().strip('"').strip("'")
            if existing_key and not existing_key.startswith("replace-me") and existing_key != "change-me":
                api_key = existing_key
            else:
                with env_path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(f"\nREPOGUARD_API_KEY={api_key}\n")
        env = {**os.environ, "REPOGUARD_HOST_PORT": str(port), "REPOGUARD_BIND_ADDR": "127.0.0.1"}
        up = _run(["docker", "compose", "up", "-d", "--build", "--remove-orphans"], env=env, timeout=args.timeout)
        if up.returncode != 0:
            print(f"FAIL: docker compose up 失败:\n{up.stdout[-1200:]}\n{up.stderr[-1200:]}", file=sys.stderr)
            return 1
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + args.timeout
        health_payload = ""
        while time.time() < deadline:
            try:
                status, body, _ = _http_get(f"{base}/health", timeout=3)
                if status == 200:
                    health_payload = body
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
        if not health_payload:
            print("FAIL: 容器健康检查超时（/health 未返回 200）", file=sys.stderr)
            return 1
        print("OK /health:", health_payload[:240])
        status, _, _ = _http_get(f"{base}/review/does-not-exist")
        print("OK /review 未授权状态:", status)
        if status not in (401, 403):
            print(f"FAIL: /review 期望 401/403，实际 {status}", file=sys.stderr)
            return 1
        print("Docker Compose smoke test PASSED", file=sys.stderr)
        return 0
    finally:
        if not args.keep:
            env = {**os.environ, "REPOGUARD_HOST_PORT": str(port), "REPOGUARD_BIND_ADDR": "127.0.0.1"}
            _run(["docker", "compose", "down", "-v", "--remove-orphans"], env=env, timeout=60)
        if env_created and env_path.exists():
            env_path.unlink()
        elif backup is not None and env_path.exists():
            env_path.write_bytes(backup)


if __name__ == "__main__":
    raise SystemExit(main())
