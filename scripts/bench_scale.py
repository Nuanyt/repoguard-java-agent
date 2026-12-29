"""端到端规模/性能基准：文件上限、跳过原因、耗时、内存峰值与索引缓存优化前后对比。

用法（Git Bash）：
    .venv/Scripts/python.exe scripts/bench_scale.py \
      --repo <sky-take-out 路径> \
      --repo .repoguard/bench/spring-petclinic \
      --output-dir eval/reports/scale-benchmark \
      --markdown docs/scale-benchmark.md

说明：
- 使用规则快扫（rules_fast，不调用 LLM、0 成本）测端到端规模与耗时；
- 使用离线 stub 的 Agent 复核流程测“冷索引（无缓存）vs 预建索引缓存复用”的优化前后差异；
- 所有仓库都会复制到临时目录执行，不修改源项目；不记录任何源码正文或密钥。
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from repoguard.agents import OfflineStubBackend  # noqa: E402
from repoguard.api import InMemoryReviewStore  # noqa: E402
from repoguard.index import build_index  # noqa: E402
from repoguard.scan.manager import ScanManager  # noqa: E402
from repoguard.scan.models import ScanLimits  # noqa: E402

_COPY_IGNORE = shutil.ignore_patterns(".git", "target", "build", ".repoguard", "node_modules")


def _rss_mb() -> float | None:
    if sys.platform != "win32":
        return None
    try:
        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _PMC()
        counters.cb = ctypes.sizeof(_PMC)
        psapi = ctypes.windll.psapi
        kernel32 = ctypes.windll.kernel32
        if not psapi.GetProcessMemoryInfo(int(kernel32.GetCurrentProcess()), ctypes.byref(counters), counters.cb):
            return None
        return round(counters.WorkingSetSize / (1024 * 1024), 2)
    except Exception:  # noqa: BLE001
        return None


def _git_head(path: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return result.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def _copy_repo(source: Path, target: Path) -> Path:
    shutil.copytree(source, target, ignore=_COPY_IGNORE)
    return target


def _wait_scan(manager: ScanManager, scan_id: str, timeout_s: float = 180.0) -> dict[str, Any]:
    deadline = time.perf_counter() + timeout_s
    while True:
        payload = manager.get_scan(scan_id)
        if payload and payload.get("status") in ("completed", "degraded", "failed", "cancelled"):
            return payload
        if time.perf_counter() > deadline:
            raise TimeoutError(f"scan {scan_id} did not finish within {timeout_s}s")
        time.sleep(0.05)


def _run_scan(
    repo: Path,
    *,
    mode: str,
    max_findings: int = 100,
    max_llm_calls: int | None = None,
    memory: bool = False,
) -> dict[str, Any]:
    gc.collect()
    manager = ScanManager(
        InMemoryReviewStore(),
        backend_factory=lambda offline: OfflineStubBackend(),
        limits=ScanLimits(),
    )
    if memory:
        tracemalloc.start()
    started = time.perf_counter()
    try:
        created = manager.create_local_scan(
            str(repo),
            mode=mode,
            max_findings=max_findings,
            agent_backend="offline",
            max_llm_calls=max_llm_calls,
        )
        payload = _wait_scan(manager, created["scan_id"])
        wall_ms = round((time.perf_counter() - started) * 1000.0, 2)
        peak = tracemalloc.get_traced_memory()[1] if memory else 0
    finally:
        if memory:
            tracemalloc.stop()
    stats = payload.get("stats") or {}
    files = payload.get("files") or []
    skip_reasons = Counter(
        str(item.get("skip_reason") or "unknown")
        for item in files
        if item.get("status") == "skipped" or item.get("supported") is False
    )
    timeline = payload.get("timeline") or []
    retrieval_ready = next(
        (step for step in timeline if step.get("step") == "retrieval_context" and step.get("status") in ("ready", "skipped")),
        {},
    )
    return {
        "mode": mode,
        "status": payload.get("status"),
        "wall_ms": wall_ms,
        "python_peak_mb": round(peak / (1024 * 1024), 2),
        "rss_mb": _rss_mb(),
        "stats": {
            "total_files": stats.get("total_files"),
            "supported_files": stats.get("supported_files"),
            "skipped_files": stats.get("skipped_files"),
            "total_lines": stats.get("total_lines"),
            "target_lines": stats.get("target_lines"),
            "checked_lines": stats.get("checked_lines"),
            "candidates": stats.get("candidates"),
            "confirmed": stats.get("confirmed"),
            "rejected": stats.get("rejected"),
        },
        "skip_reasons": dict(sorted(skip_reasons.items())),
        "skip_reason_labels": dict(
            sorted(
                {
                    str(item.get("skip_reason") or "unknown"): item.get("skip_reason_label") or ""
                    for item in files
                    if item.get("status") == "skipped" or item.get("supported") is False
                }.items()
            )
        ),
        "findings_returned": len((payload.get("report") or {}).get("findings") or []),
        "report_id": payload.get("report_id"),
        "budget": payload.get("budget"),
        "retrieval_index": retrieval_ready.get("index"),
        "retrieval_enabled": retrieval_ready.get("enabled"),
    }


def _measure_repo(source: Path, work_root: Path) -> dict[str, Any]:
    name = source.name
    repo = _copy_repo(source, work_root / name)
    head = _git_head(source)
    # 1) 规则快扫 3 次干净计时取中位数 + 单独内存峰值采样（tracemalloc 会拖慢执行，不用于计时）
    rules_runs = [_run_scan(repo, mode="rules_fast") for _ in range(3)]
    rules_memory = _run_scan(repo, mode="rules_fast", memory=True)
    rules_median = round(statistics.median(run["wall_ms"] for run in rules_runs), 2)
    rules_sample = min(rules_runs, key=lambda run: abs(run["wall_ms"] - rules_median))

    # 2) 冷索引：清空 .repoguard/index 后运行 agent_review（OfflineStub）→ 所有文件重建
    repo_cache = repo / ".repoguard" / "index"
    if repo_cache.exists():
        shutil.rmtree(repo_cache)
    cold_agent = _run_scan(repo, mode="agent_review", max_llm_calls=100)
    cold_agent_memory = _run_scan(repo, mode="agent_review", max_llm_calls=100, memory=True)

    # 3) 预建索引任务（相当于界面/CLI 的 index 任务），再运行同一 agent_review → 复用缓存
    t = time.perf_counter()
    build_index(repo)
    index_task_ms = round((time.perf_counter() - t) * 1000.0, 2)
    warm_agent = _run_scan(repo, mode="agent_review", max_llm_calls=100)
    warm_agent_memory = _run_scan(repo, mode="agent_review", max_llm_calls=100, memory=True)

    cold_index = cold_agent.get("retrieval_index") or {}
    warm_index = warm_agent.get("retrieval_index") or {}
    improvement = None
    if isinstance(cold_index.get("elapsed_ms"), (int, float)) and cold_index.get("elapsed_ms", 0) > 0:
        warm_ms = warm_index.get("elapsed_ms", 0.0) or 0.0
        improvement = {
            "index_cold_ms": cold_index.get("elapsed_ms"),
            "index_warm_ms": warm_ms,
            "index_saved_ms": round(float(cold_index["elapsed_ms"]) - float(warm_ms), 2),
            "index_speedup_pct": round((1.0 - float(warm_ms) / float(cold_index["elapsed_ms"])) * 100.0, 1),
            "scan_cold_wall_ms": cold_agent["wall_ms"],
            "scan_warm_wall_ms": warm_agent["wall_ms"],
            "scan_saved_ms": round(float(cold_agent["wall_ms"]) - float(warm_agent["wall_ms"]), 2),
        }
    return {
        "name": name,
        "source_path": str(source.resolve()),
        "git_head": head,
        "limits": {
            "max_files": ScanLimits().max_files,
            "max_file_bytes": ScanLimits().max_file_bytes,
            "max_total_lines": ScanLimits().max_total_lines,
            "max_candidates": ScanLimits().max_candidates,
        },
        "rules_fast": {
            "runs_ms": [run["wall_ms"] for run in rules_runs],
            "median_wall_ms": rules_median,
            "status": rules_sample["status"],
            "stats": rules_sample["stats"],
            "skip_reasons": rules_sample["skip_reasons"],
            "skip_reason_labels": rules_sample["skip_reason_labels"],
            "findings_returned": rules_sample["findings_returned"],
            "python_peak_mb": rules_memory["python_peak_mb"],
            "rss_mb": rules_memory["rss_mb"],
            "budget": rules_sample["budget"],
        },
        "agent_review_cache": {
            "cold_no_cache": {
                "wall_ms": cold_agent["wall_ms"],
                "python_peak_mb": cold_agent_memory["python_peak_mb"],
                "rss_mb": cold_agent_memory["rss_mb"],
                "status": cold_agent["status"],
                "retrieval_index": cold_index,
                "budget": cold_agent["budget"],
            },
            "index_task_build_ms": index_task_ms,
            "warm_prebuilt_cache": {
                "wall_ms": warm_agent["wall_ms"],
                "python_peak_mb": warm_agent_memory["python_peak_mb"],
                "rss_mb": warm_agent_memory["rss_mb"],
                "status": warm_agent["status"],
                "retrieval_index": warm_index,
                "budget": warm_agent["budget"],
            },
            "improvement": improvement,
        },
    }


def _render_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# 规模与性能基准报告",
        "",
        f"- 生成时间：`{payload['generated_at']}`",
        f"- 环境：`{payload['environment']['platform']}` · Python `{payload['environment']['python']}` · CPU `{payload['environment']['cpu_count']}` 核",
        f"- 扫描限制：max_files `{ScanLimits().max_files}` · max_file_bytes `{ScanLimits().max_file_bytes}` · max_total_lines `{ScanLimits().max_total_lines}` · max_candidates `{ScanLimits().max_candidates}`",
        "- 说明：规则快扫（rules_fast）不调用 LLM，成本恒为 0；Agent 复核使用离线 stub 验证索引缓存优化前后耗时，不包含真实网络/模型耗时。",
        "",
        "## 1. 规则快扫规模与耗时（3 次中位数）",
        "",
        "| 仓库 | git HEAD | 发现/支持/跳过 | 跳过原因 | 总行数 | 候选/确认 | 发现数 | 耗时 P50 (ms) | Python 峰值 (MB) | 状态 |",
        "|---|---|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    for item in payload["repos"]:
        rf = item["rules_fast"]
        st = rf["stats"]
        skip_text = "、".join(f"{key}×{value}" for key, value in rf["skip_reasons"].items()) or "-"
        lines.append(
            f"| `{item['name']}` | `{(item['git_head'] or 'N/A')[:10]}` | "
            f"{st['total_files']}/{st['supported_files']}/{st['skipped_files']} | {skip_text} | "
            f"{st['total_lines']} | {st['candidates']}/{st['confirmed']} | {rf['findings_returned']} | "
            f"{rf['median_wall_ms']} | {rf['python_peak_mb']} | {rf['status']} |"
        )
    lines.extend(
        [
            "",
            "> 跳过原因口径：`unsupported` 表示当前仅检查 `.java` 与 MyBatis Mapper `.xml`（配置/脚本等跳过）；`generated` 表示构建/IDE 生成目录（如 `.idea`/`.vscode`/`target`）。",
            "",
            "## 2. 索引缓存优化前后（Agent 复核离线 stub，同仓库同参数）",
            "",
            "| 仓库 | 阶段 | 扫描耗时 (ms) | 索引耗时 (ms) | 重建/复用文件 | 缓存复用 | Python 峰值 (MB) | 降级状态 |",
            "|---|---|---:|---:|---:|---|---:|---|",
        ]
    )
    for item in payload["repos"]:
        cache = item["agent_review_cache"]
        for label, key in (("优化前：无预建缓存（冷重建）", "cold_no_cache"), ("优化后：复用索引任务缓存", "warm_prebuilt_cache")):
            stage = cache[key]
            idx = stage.get("retrieval_index") or {}
            lines.append(
                f"| `{item['name']}` | {label} | {stage['wall_ms']} | {idx.get('elapsed_ms', 'N/A')} | "
                f"{idx.get('rebuilt_files', 0)}/{idx.get('reused_files', 0)} | "
                f"{'是' if idx.get('cache_reused') else '否'} | {stage['python_peak_mb']} | {stage['status']} |"
            )
    lines.extend(["", "### 索引缓存优化汇总", ""])
    for item in payload["repos"]:
        imp = item["agent_review_cache"].get("improvement")
        if not imp:
            lines.append(f"- `{item['name']}`：无有效索引耗时对比数据。")
            continue
        lines.append(
            f"- `{item['name']}`：索引构建 {imp['index_cold_ms']} ms → {imp['index_warm_ms']} ms"
            f"（节省 {imp['index_saved_ms']} ms，{imp['index_speedup_pct']}% 加速）；"
            f"Agent 扫描整体 {imp['scan_cold_wall_ms']} ms → {imp['scan_warm_wall_ms']} ms"
            f"（节省 {imp['scan_saved_ms']} ms）。"
        )
    lines.extend(
        [
            "",
            "## 3. 文件上限与成本说明",
            "",
            f"- 文件上限：`ScanLimits.max_files={ScanLimits().max_files}`；超出上限后文件会以 `max_files` 原因跳过（本次基准两仓库均在 200 以内，未触发文件上限；此前的开源算法仓库 `TheAlgorithms/Java` 1711 个文件中仅前 200 个可检查，属于上限保护）。",
            "- 成本：规则快扫与离线 stub Agent 不调用外部 LLM，`llm_calls=0` / `cost=0.00 CNY`；真实 LLM 成本取决于模型单价与候选批次（见 `docs/live-eval-v1.md`）。",
            "- 内存：`Python 峰值`为 `tracemalloc` 记录的 Python 分配峰值（不包含 C 扩展/解释器固定开销），仅用于同机前后对比。",
            "- 优化点：`index/repository.py` 的缓存键改为 LF 规范化文本哈希，解决 Windows CRLF 文件与 Linux/快照文本哈希不一致导致的 0 命中；`scan/scanner.py` 复制预建 `.repoguard/index/index.json` 到隔离临时缓存并在 `index.elapsed_ms` 时间线中披露。",
            "- 复现：`python scripts/bench_scale.py --repo <sky-take-out> --repo .repoguard/bench/spring-petclinic`（开源仓库 `spring-projects/spring-petclinic` 可用 `git clone --depth 1` 获取）。",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", action="append", required=True, help="待测 Spring 仓库路径，可重复传入")
    parser.add_argument("--output-dir", default="eval/reports/scale-benchmark")
    parser.add_argument("--markdown", default="docs/scale-benchmark.md")
    args = parser.parse_args()
    sources = [Path(item) for item in args.repo]
    for source in sources:
        if not source.is_dir():
            print(f"repo not found: {source}", file=sys.stderr)
            return 2
    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with tempfile.TemporaryDirectory(prefix="repoguard-bench-") as temp_dir:
        work_root = Path(temp_dir)
        repos = [_measure_repo(source, work_root) for source in sources]
    payload = {
        "schema_version": "scale-benchmark-0.1",
        "generated_at": generated,
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": __import__("os").cpu_count(),
        },
        "repos": repos,
    }
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "benchmark.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    markdown = _render_markdown(payload)
    markdown_path = Path(args.markdown)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(markdown, encoding="utf-8", newline="\n")
    print(f"benchmark written to {output_dir / 'benchmark.json'} and {markdown_path}")
    for item in repos:
        rf = item["rules_fast"]
        imp = item["agent_review_cache"].get("improvement") or {}
        print(
            f"{item['name']}: rules_median={rf['median_wall_ms']}ms files={rf['stats']['total_files']}/"
            f"{rf['stats']['supported_files']}/{rf['stats']['skipped_files']} candidates={rf['stats']['candidates']} "
            f"index_speedup={imp.get('index_speedup_pct')}% scan_cold={imp.get('scan_cold_wall_ms')}ms "
            f"scan_warm={imp.get('scan_warm_wall_ms')}ms"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
