"""依赖漏洞扫描：调用 pip-audit 检查当前虚拟环境已安装包，并输出摘要/Markdown。

用法：
    .venv/Scripts/python.exe scripts/dependency_audit.py \\
        [--json-output .repoguard/dep-audit.json] \\
        [--markdown-output docs/dependency-audit.md]

退出码：
    0 未发现已知漏洞；1 发现漏洞；2 扫描无法完成（未安装 pip-audit 或输出不可解析）。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]


def run_pip_audit() -> tuple[int, str, str]:
    """执行 ``python -m pip_audit --format json``；不修改环境、不自动升级依赖。"""
    command = [sys.executable, "-m", "pip_audit", "--format", "json"]
    try:
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return 2, "", f"pip-audit 超时：{exc}"
    return completed.returncode, completed.stdout or "", completed.stderr or ""


def parse_audit_payload(raw: str) -> dict[str, Any]:
    """从可能混有提示文本的输出中解析 JSON；失败抛出 ValueError。"""
    text = str(raw or "")
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("pip-audit 输出不是 JSON")
    try:
        payload = json.loads(text[start : end + 1])
    except ValueError as exc:
        raise ValueError(f"pip-audit 输出解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("pip-audit 输出必须是 JSON 对象")
    return payload


def _format_fix_versions(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item or "").strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def summarize_audit(payload: Mapping[str, Any]) -> dict[str, Any]:
    """把 pip-audit JSON 归一成适合留档的结构。"""
    dependencies = payload.get("dependencies") if isinstance(payload.get("dependencies"), list) else []
    vulnerable: list[dict[str, Any]] = []
    for dependency in dependencies:
        if not isinstance(dependency, Mapping):
            continue
        vulns = dependency.get("vulns") if isinstance(dependency.get("vulns"), list) else []
        for vuln in vulns:
            if not isinstance(vuln, Mapping):
                continue
            vulnerable.append(
                {
                    "name": str(dependency.get("name") or ""),
                    "version": str(dependency.get("version") or ""),
                    "id": str(vuln.get("id") or ""),
                    "fix_versions": _format_fix_versions(vuln.get("fix_versions")),
                    "aliases": _format_fix_versions(vuln.get("aliases")),
                }
            )
    vulnerable.sort(key=lambda item: (item["name"].lower(), item["id"]))
    return {
        "dependencies": len(dependencies),
        "vulnerability_count": len(vulnerable),
        "vulnerabilities": vulnerable,
        "fixes": payload.get("fixes") if isinstance(payload.get("fixes"), list) else [],
    }


def render_markdown(summary: Mapping[str, Any], *, generated_at: str | None = None) -> str:
    stamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        "# 依赖漏洞扫描报告（pip-audit）",
        "",
        f"- 生成时间（UTC）：`{stamp}`",
        f"- 扫描对象：当前项目 `.venv` 已安装的依赖（共 {int(summary.get('dependencies') or 0)} 个包）",
        "- 扫描命令：`.venv\\Scripts\\python.exe scripts/dependency_audit.py`（内部调用 `python -m pip_audit --format json`）",
        "",
        "## 结果",
        "",
    ]
    vulnerabilities = summary.get("vulnerabilities") if isinstance(summary.get("vulnerabilities"), list) else []
    if not vulnerabilities:
        lines.append("未发现已知漏洞（pip-audit 返回 0 条漏洞记录）。")
    else:
        lines.extend(
            [
                f"发现 **{len(vulnerabilities)}** 条已知漏洞：",
                "",
                "| 包 | 当前版本 | 漏洞 ID | 修复版本 | 别名 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for item in vulnerabilities:
            fixes = ", ".join(item.get("fix_versions") or []) or "暂无"
            aliases = ", ".join(item.get("aliases") or []) or "-"
            lines.append(
                f"| {item.get('name')} | {item.get('version')} | {item.get('id')} | {fixes} | {aliases} |"
            )
    lines.extend(
        [
            "",
            "## 口径与限制",
            "",
            "- 依赖漏洞库来自 OSV/PyPI Advisory 等 pip-audit 数据源，扫描时需能访问漏洞数据库。",
            "- 只扫描当前虚拟环境已安装包，不自动升级依赖、不修改锁文件；修复需人工评估兼容性后更新 `pyproject.toml` 并重跑测试。",
            "- 未发现已知漏洞不等于没有漏洞；许可证与供应链来源仍需结合 `THIRD_PARTY_NOTICES.md` 人工复核。",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-output", type=Path, default=None, help="保存原始归一化 JSON 摘要")
    parser.add_argument("--markdown-output", type=Path, default=None, help="保存 Markdown 报告")
    args = parser.parse_args(argv)

    returncode, stdout, stderr = run_pip_audit()
    if returncode not in (0, 1):
        detail = (stderr or stdout).strip()[:400] or f"exit code {returncode}"
        print(f"依赖扫描未完成：{detail}", file=sys.stderr)
        return 2
    try:
        payload = parse_audit_payload(stdout)
    except ValueError as exc:
        print(f"依赖扫描输出不可解析：{exc}", file=sys.stderr)
        return 2
    summary = summarize_audit(payload)
    summary["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if args.json_output is not None:
        args.json_output.parent.mkdir(parents=True, exist_ok=True)
        args.json_output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.markdown_output is not None:
        args.markdown_output.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_output.write_text(
            render_markdown(summary, generated_at=str(summary["generated_at"])),
            encoding="utf-8",
            newline="\n",
        )
    vulnerable = int(summary["vulnerability_count"])
    print(f"依赖包 {summary['dependencies']} 个，已知漏洞 {vulnerable} 条")
    for item in summary["vulnerabilities"]:
        fixes = ", ".join(item["fix_versions"]) or "暂无修复版本"
        print(f"- {item['name']} {item['version']}：{item['id']}（修复：{fixes}）")
    return 1 if vulnerable else 0


if __name__ == "__main__":
    raise SystemExit(main())
