"""RepoGuard CLI 入口。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

import typer

from .agents import (
    LLMConfigError,
    OfflineStubBackend,
    Planner,
    ReviewAgent,
    ReviewPipeline,
    Reviewer,
    create_llm_backend_from_env,
    materialize_workspace,
)
from .eval.dataset import SPLITS, DatasetError, load_dataset
from .eval.report import render_markdown
from .eval.runner import (
    RunnerError,
    detect_code_version,
    load_predictions_file,
    report_to_json,
    run_agent_eval,
    run_rules_eval,
)
from .index import IndexBuildError, build_index
from .rules import run_rules
from .tools import InProcessToolGateway, RepoGuardTools

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="RepoGuard：Java/Spring Boot PR 审查 Agent（评测底座与规则基线）。",
)


@app.callback()
def _root() -> None:
    """RepoGuard 命令行工具。"""


def _fail(message: str, code: int) -> None:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(code=code)


def _rule_producer(case):
    """默认 rules 模式生产者：对每个 case 的 diff 运行 T1-5 规则引擎。"""
    return [candidate.to_prediction() for candidate in run_rules(case.diff)]


def _build_agent_case_runner(backend, *, max_findings: int | None):
    """为每个 case 构造隔离 workspace + 只读工具 + Planner/Reviewer/Verifier/Reporter。"""

    def run_case(case):
        with tempfile.TemporaryDirectory(prefix="repoguard-agent-") as temp_dir:
            root = Path(temp_dir)
            workspace = materialize_workspace(case.diff, root / "workspace")
            tools = RepoGuardTools(workspace, cache_dir=root / "cache")
            gateway = InProcessToolGateway(tools)
            planner = Planner(backend)
            reviewer = Reviewer(backend, gateway)
            pipeline = ReviewPipeline(reviewer)
            agent = ReviewAgent(planner, pipeline)
            return agent.review(
                case.diff,
                repo=case.repo_url,
                base_sha=case.base_sha,
                head_sha=case.head_sha,
                max_findings=max_findings,
            )

    return run_case


@app.command("eval")
def eval_command(
    dataset: Path = typer.Option(
        Path("eval/cases.jsonl"),
        "--dataset",
        help="JSONL 评测数据集路径（默认 eval/cases.jsonl）。",
    ),
    split: str = typer.Option(
        "val",
        "--split",
        help="评测 split：dev / val / test。",
    ),
    mode: str = typer.Option(
        "rules",
        "--mode",
        help="评测模式：rules（纯规则基线）或 agent（Planner→Reviewer/Verifier→Reporter 全链路）。",
    ),
    agent_backend: str = typer.Option(
        "offline",
        "--agent-backend",
        help="agent 模式后端：offline（确定性离线 stub，仅验证链路/契约）或 live（需配置真实 LLM 环境变量）。",
    ),
    max_findings: Optional[int] = typer.Option(
        None,
        "--max-findings",
        help="agent 模式报告最多保留的 findings 数（省略时使用 Reporter 默认 10）。",
    ),
    output: Optional[Path] = typer.Option(
        None,
        "--output",
        help="JSON 报告输出路径；省略时打印到 stdout。",
    ),
    predictions: Optional[Path] = typer.Option(
        None,
        "--predictions",
        help="可选回放预测 JSONL（仅 rules 模式；每行 {case_id, findings}），省略时使用内置 T1-5 规则引擎。",
    ),
    markdown_output: Optional[Path] = typer.Option(
        None,
        "--markdown-output",
        help="可选 Markdown 报告输出路径。",
    ),
) -> None:
    """在指定 split 上运行 rules 或 agent 模式评测并输出 JSON/Markdown 报告。"""
    mode_normalized = mode.strip().lower()
    backend_normalized = agent_backend.strip().lower()
    if mode_normalized not in ("rules", "agent"):
        _fail(f"未知评测模式 {mode!r}；仅支持 --mode rules 或 --mode agent。", 2)
    if mode_normalized == "agent" and backend_normalized not in ("offline", "live"):
        _fail(f"未知 agent 后端 {agent_backend!r}；可选 offline 或 live。", 2)
    if mode_normalized == "agent" and predictions is not None:
        _fail("--predictions 仅支持 --mode rules；agent 模式请使用 --agent-backend offline|live。", 2)
    if max_findings is not None and max_findings < 1:
        _fail("--max-findings 必须为正整数。", 2)
    if split not in SPLITS:
        _fail(f"未知 split {split!r}；可选 {', '.join(SPLITS)}。", 2)
    if not dataset.is_file():
        _fail(f"数据集文件不存在: {dataset}", 2)
    if predictions is not None and not predictions.is_file():
        _fail(f"预测文件不存在: {predictions}", 2)

    try:
        loaded_dataset = load_dataset(dataset)
    except DatasetError as exc:
        _fail(str(exc), 1)

    predictions_by_case = None
    if predictions is not None:
        try:
            predictions_by_case = load_predictions_file(predictions)
        except RunnerError as exc:
            _fail(str(exc), 1)

    if mode_normalized == "agent":
        backend = None
        try:
            if backend_normalized == "offline":
                backend = OfflineStubBackend()
                prediction_source = "agent_offline_stub"
                price_table_version = None
            else:
                try:
                    backend = create_llm_backend_from_env()
                except LLMConfigError as exc:
                    _fail(f"live agent 后端配置错误: {exc}", 2)
                prediction_source = "agent_live"
                price_env_keys = (
                    "REPOGUARD_LLM_INPUT_CNY_PER_1K",
                    "REPOGUARD_LLM_OUTPUT_CNY_PER_1K",
                )
                price_table_version = (
                    "env-configured"
                    if any(os.environ.get(key, "").strip() for key in price_env_keys)
                    else None
                )
            try:
                report = run_agent_eval(
                    loaded_dataset,
                    split,
                    agent_runner=_build_agent_case_runner(backend, max_findings=max_findings),
                    prediction_source=prediction_source,
                    price_table_version=price_table_version,
                    code_version=detect_code_version(),
                )
            except RunnerError as exc:
                _fail(str(exc), 1)
        except typer.Exit:
            raise
        finally:
            if backend is not None:
                try:
                    backend.close()
                except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                    pass
    else:
        try:
            report = run_rules_eval(
                loaded_dataset,
                split,
                predictions_by_case=predictions_by_case,
                rule_producer=None if predictions_by_case is not None else _rule_producer,
                mode=mode_normalized,
                code_version=detect_code_version(),
            )
        except RunnerError as exc:
            _fail(str(exc), 1)

    json_text = report_to_json(report)
    if output is not None:
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json_text, encoding="utf-8", newline="\n")
        except OSError as exc:
            _fail(f"无法写入 JSON 报告 {output}: {exc}", 1)
        typer.echo(f"JSON report written to {output}", err=True)
    else:
        typer.echo(json_text, nl=False)

    if markdown_output is not None:
        try:
            markdown_output.parent.mkdir(parents=True, exist_ok=True)
            markdown_output.write_text(render_markdown(report), encoding="utf-8", newline="\n")
        except OSError as exc:
            _fail(f"无法写入 Markdown 报告 {markdown_output}: {exc}", 1)
        typer.echo(f"Markdown report written to {markdown_output}", err=True)


@app.command("index")
def index_command(
    repo: Path = typer.Option(
        Path("."),
        "--repo",
        help="待索引仓库根目录（默认当前目录）。",
    ),
    cache_dir: Optional[Path] = typer.Option(
        None,
        "--cache-dir",
        help="索引缓存目录（默认 <repo>/.repoguard/index）。",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="忽略已有缓存，重新解析全部文件。",
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="以 JSON 输出索引摘要（不包含源码内容）。",
    ),
) -> None:
    """建立/增量更新仓库 AST 索引并输出统计。"""
    if not repo.is_dir():
        _fail(f"仓库目录不存在: {repo}", 2)
    try:
        index = build_index(repo, cache_dir=cache_dir, force_rebuild=force)
    except IndexBuildError as exc:
        _fail(str(exc), 1)
    summary = index.summary()
    if as_json:
        typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    stats = summary["stats"]
    counts = summary["counts"]
    typer.echo(f"indexed {counts['files']} files -> {stats['cache_file']}")
    typer.echo(
        f"java={counts['java']} mybatis-xml={counts['mybatis-xml']} config={counts['config']} "
        f"reused={stats['reused_files']} rebuilt={stats['rebuilt_files']} "
        f"removed={stats['removed_files']} failed={stats['failed_files']} "
        f"elapsed_ms={stats['elapsed_ms']:.1f}"
    )


@app.command("mcp")
def mcp_command(
    repo_root: Path = typer.Option(
        Path("."),
        "--repo-root",
        help="待索引并限制访问的仓库根目录（默认当前目录）。",
    ),
    cache_dir: Optional[Path] = typer.Option(
        None,
        "--cache-dir",
        help="索引缓存目录（默认 <repo>/.repoguard/index）。",
    ),
    audit_log: Optional[Path] = typer.Option(
        None,
        "--audit-log",
        help="可选 JSONL 审计日志路径（不记录源码内容或凭据）。",
    ),
) -> None:
    """以 stdio 启动只读 MCP 工具服务（5 个工具）。"""
    if not repo_root.is_dir():
        _fail(f"仓库目录不存在: {repo_root}", 2)
    from .tools.mcp_server import run_mcp_server_stdio
    from .tools.repo_tools import ToolInitError

    try:
        run_mcp_server_stdio(repo_root, cache_dir=cache_dir, audit_log=audit_log)
    except ToolInitError as exc:
        _fail(str(exc), 1)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass
    app()


if __name__ == "__main__":
    main()
