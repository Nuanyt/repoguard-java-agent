"""RepoGuard CLI 入口。"""

from __future__ import annotations

import json
import math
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
    ReportError,
    ReviewAgent,
    ReviewPipeline,
    Reviewer,
    create_llm_backend_from_env,
    materialize_workspace,
    run_agent_review,
)
from .eval.dataset import SPLITS, Dataset, DatasetError, load_dataset
from .eval.live_compare import (
    build_live_comparison,
    comparison_to_json,
    describe_live_model,
    render_live_comparison_markdown,
)
from .eval.report import render_markdown
from .eval.runner import (
    RunnerError,
    detect_code_version,
    load_predictions_file,
    report_to_json,
    run_agent_eval,
    run_rules_eval,
)
from .feedback import render_feedback_markdown
from .index import IndexBuildError, build_index
from .ingest.diff_parser import (
    DiffParseError,
    DiffTooLargeError,
    DiffTooManyFilesError,
    parse_unified_diff,
)
from .ingest.git import GitDiffError, git_diff_text
from .ingest.guards import DEFAULT_MAX_DIFF_BYTES, DEFAULT_MAX_FILES
from .models import RULE_CATALOG, SEVERITIES, severity_rank
from .rules import run_rules
from .tools import InProcessToolGateway, RepoGuardTools

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="RepoGuard：Java/Spring Boot PR 审查 Agent（CLI / 评测 / API / MCP）。",
)

feedback_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="反馈记录与规则统计（仅记录，不自动修改规则）。",
)
app.add_typer(feedback_app, name="feedback")

ide_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="IDE 免插件集成：一键配置 VS Code / IntelliJ，或从 IDE 任务触发当前文件/选区扫描。",
)
app.add_typer(ide_app, name="ide")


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
            retriever = None
            try:
                from .retrieval.scan_context import build_hybrid_retriever, retrieval_context_enabled

                if retrieval_context_enabled():
                    retriever = build_hybrid_retriever(tools.index)
            except Exception:  # noqa: BLE001
                retriever = None
            planner = Planner(backend)
            reviewer = Reviewer(backend, gateway, retriever=retriever)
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


def _parse_formats(raw: str) -> tuple[str, ...]:
    if not isinstance(raw, str) or not raw.strip():
        _fail("--format 不能为空；可选 md、json 或 md,json。", 2)
    formats: list[str] = []
    for part in raw.split(","):
        token = part.strip().lower()
        if token == "markdown":
            token = "md"
        if not token:
            _fail(f"--format 格式非法: {raw!r}；可选 md、json 或 md,json。", 2)
        if token not in ("md", "json"):
            _fail(f"未知输出格式 {token!r}；可选 md 或 json。", 2)
        if token not in formats:
            formats.append(token)
    if not formats:
        _fail("--format 至少需要一个格式（md 或 json）。", 2)
    return tuple(formats)


def _parse_rules_option(raw: str | None) -> tuple[str, ...] | None:
    if raw is None:
        return None
    parts = [part.strip().upper() for part in raw.split(",") if part.strip()]
    if not parts:
        _fail("--rules 不能为空；请传入逗号分隔的规则 ID，如 TX-001,MB-001。", 2)
    unknown = [rule_id for rule_id in parts if rule_id not in RULE_CATALOG]
    if unknown:
        _fail(f"未知规则 ID: {', '.join(unknown)}；可选 {', '.join(RULE_CATALOG)}。", 2)
    return tuple(dict.fromkeys(parts))


def _emit_report_outputs(
    *,
    json_text: str,
    markdown_text: str,
    formats: tuple[str, ...],
    output: Path | None,
    label: str,
) -> None:
    """按 --format/--output 写出 JSON/Markdown。

    stdout 约定：只有被选中的单格式内容会写到 stdout；所有状态提示都走 stderr，
    因此 ``--format json`` 在无 ``--output`` 时 stdout 始终是可直接解析的 JSON。
    """
    payload_by_format = {"json": json_text, "md": markdown_text}
    filename_by_format = {"json": "report.json", "md": "report.md"}

    if output is None:
        if len(formats) > 1:
            _fail(
                "--format 包含多种输出格式时必须用 --output 指定输出目录或文件。",
                2,
            )
        typer.echo(payload_by_format[formats[0]], nl=False)
        return

    output_text = str(output)
    is_existing_dir = output.is_dir()
    suffix = output.suffix.lower()
    if is_existing_dir:
        file_like = False
    elif suffix in (".json", ".md") or output.is_file():
        file_like = True
    else:
        file_like = not (suffix == "" or output_text.endswith(("/", "\\")))

    try:
        if len(formats) > 1:
            if file_like:
                _fail(
                    "--format 包含多种输出格式时 --output 必须是目录（写入 report.json 与 report.md）。",
                    2,
                )
            output.mkdir(parents=True, exist_ok=True)
            for fmt in formats:
                target = output / filename_by_format[fmt]
                target.write_text(payload_by_format[fmt], encoding="utf-8", newline="\n")
                typer.echo(f"{label} {fmt.upper()} report written to {target}", err=True)
            return

        fmt = formats[0]
        if file_like:
            expected_suffix = ".json" if fmt == "json" else ".md"
            if suffix in (".json", ".md") and suffix != expected_suffix:
                _fail(
                    f"输出路径后缀 {suffix!r} 与 --format {fmt} 不匹配。",
                    2,
                )
            target = output
        else:
            output.mkdir(parents=True, exist_ok=True)
            target = output / filename_by_format[fmt]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload_by_format[fmt], encoding="utf-8", newline="\n")
        typer.echo(f"{label} {fmt.upper()} report written to {target}", err=True)
    except OSError as exc:
        _fail(f"无法写入报告到 {output}: {exc}", 1)


@app.command("review")
def review_command(
    diff_file: Optional[Path] = typer.Option(
        None,
        "--diff-file",
        help="已保存的 unified diff 文件路径（与 --repo 互斥）。",
    ),
    repo: Optional[Path] = typer.Option(
        None,
        "--repo",
        help="本地 git 仓库目录（与 --base/--head 配合；默认当前目录）。",
    ),
    repo_dir: Optional[Path] = typer.Option(
        None,
        "--repo-dir",
        help="diff 文件对应的仓库目录（仅用于校验与报告仓库标识，不执行代码）。",
    ),
    base: str = typer.Option("main", "--base", help="git diff 基准 ref（仅 git 模式）。"),
    head: str = typer.Option("HEAD", "--head", help="git diff 目标 ref（仅 git 模式）。"),
    base_sha: Optional[str] = typer.Option(
        None,
        "--base-sha",
        help="报告中记录的 base SHA（省略时 git 模式用 --base，diff 模式为 unknown）。",
    ),
    head_sha: Optional[str] = typer.Option(
        None,
        "--head-sha",
        help="报告中记录的 head SHA（省略时 git 模式用 --head，diff 模式为 unknown）。",
    ),
    repo_name: Optional[str] = typer.Option(
        None,
        "--repo-name",
        help="报告中记录的仓库标识（默认取仓库目录名）。",
    ),
    rules: Optional[str] = typer.Option(
        None,
        "--rules",
        help="仅运行指定规则候选过滤（逗号分隔，如 TX-001,MB-001）。",
    ),
    agent_backend: str = typer.Option(
        "offline",
        "--agent-backend",
        help="审查后端：offline（确定性离线 stub，不访问网络）或 live（需配置真实 LLM 环境变量）。",
    ),
    max_findings: int = typer.Option(
        10,
        "--max-findings",
        help="报告中最多保留的 findings 数。",
    ),
    output_format: str = typer.Option(
        "md",
        "--format",
        help="输出格式：md、json 或 md,json（多格式需配合 --output 目录）。",
    ),
    output: Optional[Path] = typer.Option(
        None,
        "--output",
        help="输出文件（单格式 .json/.md）或输出目录（写入 report.json/report.md）。",
    ),
    fail_on: Optional[str] = typer.Option(
        None,
        "--fail-on",
        help="可选 CI 门禁：发现达到或高于该级别时退出码 3（CRITICAL/HIGH/MEDIUM/LOW）。",
    ),
) -> None:
    """对本地 git 变更或 diff 文件运行完整审查并输出 JSON/Markdown 报告。"""
    formats = _parse_formats(output_format)
    backend_normalized = agent_backend.strip().lower()
    if backend_normalized not in ("offline", "live"):
        _fail(f"未知 agent 后端 {agent_backend!r}；可选 offline 或 live。", 2)
    if max_findings < 1:
        _fail("--max-findings 必须为正整数。", 2)
    if diff_file is not None and repo is not None:
        _fail("--diff-file 与 --repo 不能同时使用。", 2)
    if repo_dir is not None and diff_file is None:
        _fail("--repo-dir 仅用于 --diff-file 模式；git 模式请使用 --repo。", 2)

    fail_severity: str | None = None
    if fail_on is not None:
        normalized_fail_on = fail_on.strip().upper()
        if normalized_fail_on not in SEVERITIES:
            _fail(f"未知 --fail-on 级别 {fail_on!r}；可选 {', '.join(SEVERITIES)}。", 2)
        fail_severity = normalized_fail_on
    allowed_rules = _parse_rules_option(rules)

    if diff_file is None:
        repo_path = repo if repo is not None else Path(".")
        if not repo_path.is_dir():
            _fail(f"仓库目录不存在: {repo_path}", 2)
        try:
            diff_text = git_diff_text(repo_path, base, head, max_bytes=DEFAULT_MAX_DIFF_BYTES)
        except DiffTooLargeError as exc:
            _fail(f"diff 超过大小限制: {exc}", 1)
        except GitDiffError as exc:
            _fail(f"git diff 生成失败: {exc}", 1)
        diff_source: str | bytes = diff_text
        metadata_repo = repo_name or repo_path.resolve().name or "repo"
        metadata_base = base_sha or base
        metadata_head = head_sha or head
    else:
        if not diff_file.is_file():
            _fail(f"diff 文件不存在: {diff_file}", 2)
        if repo_dir is not None and not repo_dir.is_dir():
            _fail(f"仓库目录不存在: {repo_dir}", 2)
        try:
            size_bytes = diff_file.stat().st_size
        except OSError as exc:
            _fail(f"无法读取 diff 文件 {diff_file}: {exc}", 1)
        if size_bytes > DEFAULT_MAX_DIFF_BYTES:
            _fail(
                f"diff 文件过大: {size_bytes} 字节，超过上限 {DEFAULT_MAX_DIFF_BYTES} 字节。",
                1,
            )
        try:
            diff_source = diff_file.read_bytes()
        except OSError as exc:
            _fail(f"无法读取 diff 文件 {diff_file}: {exc}", 1)
        fallback_repo = repo_dir.resolve().name if repo_dir is not None else (diff_file.stem or "local-diff")
        metadata_repo = repo_name or fallback_repo
        metadata_base = base_sha or "unknown"
        metadata_head = head_sha or "unknown"

    try:
        parsed_diff = parse_unified_diff(
            diff_source,
            max_bytes=DEFAULT_MAX_DIFF_BYTES,
            max_files=DEFAULT_MAX_FILES,
        )
    except DiffTooLargeError as exc:
        _fail(f"diff 超过大小限制: {exc}", 1)
    except DiffTooManyFilesError as exc:
        _fail(f"diff 文件数超过限制: {exc}", 1)
    except DiffParseError as exc:
        _fail(f"diff 解析失败: {exc}", 1)

    backend = None
    try:
        if backend_normalized == "offline":
            backend = OfflineStubBackend()
        else:
            try:
                backend = create_llm_backend_from_env()
            except LLMConfigError as exc:
                _fail(f"live agent 后端配置错误: {exc}", 2)
        try:
            result = run_agent_review(
                parsed_diff,
                backend=backend,
                repo=metadata_repo,
                base_sha=metadata_base,
                head_sha=metadata_head,
                allowed_rules=allowed_rules,
                max_findings=max_findings,
            )
        except ReportError as exc:
            _fail(f"报告生成失败: {exc}", 1)
        except ValueError as exc:
            _fail(f"审查参数或输入错误: {exc}", 1)
        except Exception as exc:  # noqa: BLE001 - CLI 统一错误码，不输出堆栈
            _fail(f"审查执行失败: {type(exc).__name__}: {exc}", 1)
    except typer.Exit:
        raise
    finally:
        if backend is not None:
            try:
                backend.close()
            except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                pass

    report = result.report
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    _emit_report_outputs(
        json_text=json_text,
        markdown_text=result.markdown,
        formats=formats,
        output=output,
        label="Review",
    )
    if fail_severity is not None and any(
        severity_rank(str(finding["severity"])) >= severity_rank(fail_severity)
        for finding in report["findings"]
    ):
        _fail(f"存在达到 --fail-on {fail_severity} 级别的发现。", 3)


@app.command("serve")
def serve_command(
    host: Optional[str] = typer.Option(
        None,
        "--host",
        help="监听地址（默认取环境变量 REPOGUARD_API_HOST，否则 127.0.0.1）；非 localhost 绑定时必须设置 REPOGUARD_API_KEY。",
    ),
    port: int = typer.Option(8000, "--port", help="监听端口（1-65535）。"),
    log_level: str = typer.Option(
        "info",
        "--log-level",
        help="uvicorn 日志级别：critical/error/warning/info/debug/trace。",
    ),
) -> None:
    """启动 FastAPI 服务（/health、/review、/review/{id}）。"""
    if host is not None and not host.strip():
        _fail("--host 不能为空。", 2)
    if not 1 <= port <= 65535:
        _fail("--port 必须在 1-65535 之间。", 2)
    normalized_level = log_level.strip().lower()
    if normalized_level not in ("critical", "error", "warning", "info", "debug", "trace"):
        _fail(f"未知日志级别 {log_level!r}。", 2)

    from .api import ApiSettingsError, create_app, load_api_settings
    from .storage import StorageError

    try:
        settings = load_api_settings(host=host)
        settings.ensure_serve_safe()
    except ApiSettingsError as exc:
        _fail(str(exc), 2)

    try:
        api_app = create_app(settings)
    except StorageError as exc:
        _fail(f"无法初始化 SQLite 存储: {exc}", 1)
    import uvicorn

    try:
        uvicorn.run(api_app, host=settings.host, port=port, log_level=normalized_level)
    except KeyboardInterrupt:
        return
    except Exception as exc:  # noqa: BLE001 - 启动失败转为 CLI 错误码
        _fail(f"服务启动失败: {exc}", 1)


@app.command("ui")
def ui_command(
    host: str = typer.Option(
        "127.0.0.1",
        "--host",
        help="本地工作台监听地址（仅支持回环地址：127.0.0.1 / localhost / ::1）。",
    ),
    port: int = typer.Option(
        8000,
        "--port",
        help="首选端口（被占用时自动尝试后续端口，1-65535）。",
    ),
    log_level: str = typer.Option(
        "info",
        "--log-level",
        help="uvicorn 日志级别：critical/error/warning/info/debug/trace。",
    ),
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help="不自动打开默认浏览器（适合脚本/远程终端）。",
    ),
) -> None:
    """启动一键本地图形工作台（首次运行自动生成本地 .env，不覆盖已有配置）。"""
    from .ui.env import UIEnvError
    from .ui.launcher import UILauncherError, run_ui

    try:
        run_ui(
            host=host,
            port=port,
            log_level=log_level,
            open_browser=not no_browser,
        )
    except (UILauncherError, UIEnvError) as exc:
        _fail(str(exc), 2)
    except KeyboardInterrupt:
        return
    except Exception as exc:  # noqa: BLE001 - 启动失败转为 CLI 错误码
        _fail(f"本地工作台启动失败: {exc}", 1)


@ide_app.command("setup")
def ide_setup_command(
    project: Path = typer.Option(
        Path("."),
        "--project",
        help="Java 项目根目录（默认当前目录）。",
    ),
    ide: str = typer.Option(
        "all",
        "--ide",
        help="配置目标：all（默认，同时写 VS Code 与 IntelliJ）、vscode 或 intellij。",
    ),
) -> None:
    """一键写入目标项目的 VS Code 任务与 IntelliJ 外部工具（免插件）。"""
    from .ui.ide_local import IDELocalError, configure_project

    try:
        summary = configure_project(project, ide=ide)
    except IDELocalError as exc:
        _fail(str(exc), 2)
    typer.echo(f"已写入免插件 IDE 配置：{summary['project_root']}")
    for item in summary["files"]:
        typer.echo(f"  - {item}")
    for name, detail in summary["configured"].items():
        typer.echo(f"  {name}: {detail.get('shortcut', '')}")
    typer.echo("下一步：在 Java 项目根目录运行 python -m repoguard ui 启动工作台，然后在 IDE 中触发 RepoGuard 任务/外部工具。")


@ide_app.command("scan")
def ide_scan_command(
    ide: str = typer.Option(..., "--ide", help="IDE 类型：vscode 或 intellij。"),
    file: Path = typer.Option(..., "--file", help="当前打开的文件路径。"),
    project: Path = typer.Option(Path("."), "--project", help="项目根目录（默认当前目录）。"),
    line_start: Optional[int] = typer.Option(None, "--line-start", help="选区起始行（1 基）。"),
    line_end: Optional[int] = typer.Option(None, "--line-end", help="选区结束行（1 基）。"),
    selected_text: Optional[str] = typer.Option(None, "--selected-text", help="VS Code 选区文本。"),
    cursor_line: Optional[int] = typer.Option(None, "--cursor-line", help="VS Code 光标所在行（1 基）。"),
    mode: str = typer.Option("rules_fast", "--mode", help="扫描模式：rules_fast 或 agent_review。"),
    max_findings: int = typer.Option(20, "--max-findings", help="最大发现数（1-100）。"),
    rules: Optional[str] = typer.Option(None, "--rules", help="可选：逗号分隔的规则 ID。"),
    no_open: bool = typer.Option(False, "--no-open", help="不自动打开浏览器结果页。"),
    timeout: float = typer.Option(10.0, "--timeout", help="等待本地工作台请求超时秒数。"),
) -> None:
    """读取当前文件并通过本地工作台发起 IDE 来源扫描（通常由 IDE 任务自动调用）。"""
    from .ui.ide_local import IDELocalError, run_scan

    try:
        result = run_scan(
            ide=ide,
            file=file,
            project=project,
            line_start=line_start,
            line_end=line_end,
            selected_text=selected_text,
            cursor_line=cursor_line,
            mode=mode,
            max_findings=max_findings,
            rules=[item.strip() for item in rules.split(",") if item.strip()] if rules else None,
            no_open=no_open,
            timeout=timeout,
        )
    except IDELocalError as exc:
        _fail(str(exc), 2)
    location = result["file_path"]
    if result.get("selection"):
        location += f":{result['selection'][0]}-{result['selection'][1]}"
    typer.echo(f"已提交扫描：{result['scan_id']}（{result['source']} · {location}）")
    typer.echo(f"结果页面：{result['url']}")


@app.command("worker")
def worker_command(
    once: bool = typer.Option(
        False,
        "--once",
        help="只领取并处理一个任务后退出（无任务时输出 processed=false）。",
    ),
    poll_interval: Optional[float] = typer.Option(
        None,
        "--poll-interval",
        help="轮询间隔秒数（覆盖 REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S）。",
    ),
    worker_id: Optional[str] = typer.Option(
        None,
        "--worker-id",
        help="写入 jobs.locked_by 的 worker 标识（默认自动生成）。",
    ),
) -> None:
    """启动独立 Worker：轮询 SQLite jobs 队列，拉取 PR diff 并执行审查。"""
    import math

    from .api import ApiSettingsError, load_api_settings
    from .api.store import SqliteReviewStore
    from .storage import StorageError
    from .webhook import (
        GitHubAPIClient,
        GitHubAppAuth,
        GitHubPublisher,
        ReviewWorker,
        SqliteJobQueue,
        SqlitePublicationState,
    )

    try:
        settings = load_api_settings()
    except ApiSettingsError as exc:
        _fail(str(exc), 2)

    if settings.github_app_config() is None:
        _fail(
            "未配置 GitHub App（需要 REPOGUARD_GITHUB_APP_ID 与 REPOGUARD_GITHUB_PRIVATE_KEY_PATH）。",
            2,
        )
    interval = (
        float(settings.github_worker_poll_interval_s)
        if poll_interval is None
        else float(poll_interval)
    )
    if not math.isfinite(interval) or interval <= 0:
        _fail("--poll-interval 必须为正数。", 2)
    if worker_id is not None and (not worker_id.strip() or len(worker_id) > 128):
        _fail("--worker-id 必须为 1-128 个字符的非空字符串。", 2)

    review_store = None
    queue = None
    try:
        review_store = SqliteReviewStore(settings.db_path)
        queue = SqliteJobQueue(
            review_store.repository.database,
            max_attempts=settings.github_job_max_attempts,
            lease_timeout_s=settings.github_job_lease_s,
            retry_base_delay_s=settings.github_job_retry_base_s,
        )
        auth = GitHubAppAuth(settings.github_app_config())
        api_client = GitHubAPIClient(
            auth,
            max_diff_bytes=settings.max_diff_bytes,
            max_files=settings.max_files,
        )
        publisher = GitHubPublisher(
            api=api_client,
            state_store=SqlitePublicationState(review_store.repository.database),
            max_diff_bytes=settings.max_diff_bytes,
            max_files=settings.max_files,
        )
        if settings.live_llm_configured:
            backend_factory = lambda: create_llm_backend_from_env()  # noqa: E731
        else:
            backend_factory = lambda: OfflineStubBackend()  # noqa: E731
        worker = ReviewWorker(
            queue=queue,
            api=api_client,
            review_store=review_store,
            backend_factory=backend_factory,
            publisher=publisher,
            max_diff_bytes=settings.max_diff_bytes,
            max_files=settings.max_files,
            worker_id=worker_id.strip() if worker_id else None,
        )
        if once:
            result = worker.run_once()
            payload = {
                "processed": result is not None,
                "job_id": result.job_id if result is not None else None,
                "status": result.status if result is not None else None,
                "run_id": result.run_id if result is not None else None,
                "error": result.error if result is not None else None,
            }
            typer.echo(json.dumps(payload, ensure_ascii=False))
        else:
            worker.run_forever(poll_interval_s=interval)
    except KeyboardInterrupt:
        return
    except StorageError as exc:
        _fail(f"Worker SQLite 存储失败: {exc}", 1)
    except Exception:  # noqa: BLE001 - 不向终端泄漏 token/响应体/堆栈
        _fail("Worker 运行失败。", 1)
    finally:
        if queue is not None:
            try:
                queue.close()
            except Exception:  # noqa: BLE001
                pass
        if review_store is not None:
            try:
                review_store.close()
            except Exception:  # noqa: BLE001
                pass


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
    output_format: Optional[str] = typer.Option(
        None,
        "--format",
        help="可选输出格式：md、json 或 md,json（显式指定时配合 --output 文件/目录；省略时保持 --output/--markdown-output 原行为）。",
    ),
    max_cost_cny: Optional[float] = typer.Option(
        None,
        "--max-cost-cny",
        help="agent 模式评测预算上限（CNY，非负）；在 case 间检查累计 LLM 成本，达到后跳过剩余 case 并记失败。",
    ),
) -> None:
    """在指定 split 上运行 rules 或 agent 模式评测并输出 JSON/Markdown 报告。"""
    mode_normalized = mode.strip().lower()
    backend_normalized = agent_backend.strip().lower()
    explicit_formats: tuple[str, ...] | None = None
    if output_format is not None:
        if markdown_output is not None:
            _fail("--format 与 --markdown-output 不能同时使用。", 2)
        explicit_formats = _parse_formats(output_format)
    if mode_normalized not in ("rules", "agent"):
        _fail(f"未知评测模式 {mode!r}；仅支持 --mode rules 或 --mode agent。", 2)
    if mode_normalized == "agent" and backend_normalized not in ("offline", "live"):
        _fail(f"未知 agent 后端 {agent_backend!r}；可选 offline 或 live。", 2)
    if mode_normalized == "agent" and predictions is not None:
        _fail("--predictions 仅支持 --mode rules；agent 模式请使用 --agent-backend offline|live。", 2)
    if max_findings is not None and max_findings < 1:
        _fail("--max-findings 必须为正整数。", 2)
    if max_cost_cny is not None:
        if mode_normalized != "agent":
            _fail("--max-cost-cny 仅支持 --mode agent。", 2)
        if not math.isfinite(max_cost_cny) or max_cost_cny < 0:
            _fail("--max-cost-cny 必须为有限非负数。", 2)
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
                    max_cost_cny=max_cost_cny,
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
    if explicit_formats is not None:
        _emit_report_outputs(
            json_text=json_text,
            markdown_text=render_markdown(report),
            formats=explicit_formats,
            output=output,
            label="Eval",
        )
    else:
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


@app.command("eval-compare")
def eval_compare_command(
    dataset: Path = typer.Option(
        Path("eval/cases_v1.jsonl"),
        "--dataset",
        help="JSONL 评测数据集路径（默认 eval/cases_v1.jsonl）。",
    ),
    split: str = typer.Option(
        "val",
        "--split",
        help="评测 split：dev / val / test（建议使用 val；test 为冻结留出集）。",
    ),
    limit: Optional[int] = typer.Option(
        None,
        "--limit",
        help="可选：仅取前 N 个 case 做快速冒烟（正式报告请留空跑完整 split）。",
    ),
    max_findings: Optional[int] = typer.Option(
        None,
        "--max-findings",
        help="agent 模式报告最多保留的 findings 数（省略时使用 Reporter 默认 10）。",
    ),
    max_cost_cny: Optional[float] = typer.Option(
        None,
        "--max-cost-cny",
        help="agent 模式评测预算上限（CNY，非负）；在 case 之间检查累计成本，达到后跳过剩余 case。",
    ),
    output_dir: Path = typer.Option(
        Path("eval/reports/live-compare"),
        "--output-dir",
        help="对比报告输出目录（写入 comparison.json 与 comparison.md 以及子报告）。",
    ),
) -> None:
    """同一 split 依次运行纯规则基线与真实 LLM Agent 全链路，输出可复核 Live 对比报告。"""
    if split not in SPLITS:
        _fail(f"未知 split {split!r}；可选 {', '.join(SPLITS)}。", 2)
    if not dataset.is_file():
        _fail(f"数据集文件不存在: {dataset}", 2)
    if limit is not None and limit < 1:
        _fail("--limit 必须为正整数。", 2)
    if max_findings is not None and max_findings < 1:
        _fail("--max-findings 必须为正整数。", 2)
    if max_cost_cny is not None and (not math.isfinite(max_cost_cny) or max_cost_cny < 0):
        _fail("--max-cost-cny 必须为有限非负数。", 2)
    try:
        loaded_dataset = load_dataset(dataset)
    except DatasetError as exc:
        _fail(str(exc), 1)
    selected = loaded_dataset.cases_for_split(split)
    if not selected:
        _fail(f"split {split!r} 不包含任何 case。", 1)
    if limit is not None:
        selected = selected[:limit]
        run_dataset = Dataset(
            path=loaded_dataset.path,
            cases=tuple(selected),
            sha256=loaded_dataset.sha256,
        )
    else:
        run_dataset = loaded_dataset

    code_version = detect_code_version()
    try:
        rules_report = run_rules_eval(
            run_dataset,
            split,
            rule_producer=_rule_producer,
            mode="rules",
            code_version=code_version,
        )
    except RunnerError as exc:
        _fail(f"规则基线评测失败: {exc}", 1)

    try:
        from .ui.settings import SettingsError, SettingsManager

        try:
            effective_env = SettingsManager(Path.cwd(), environ=dict(os.environ)).effective_env()
        except SettingsError as exc:
            _fail(f"读取本地 .env 配置失败: {exc.message}", 2)
        backend = None
        try:
            try:
                backend = create_llm_backend_from_env(effective_env)
            except LLMConfigError as exc:
                _fail(
                    f"live agent 后端配置错误（请先在设置页或 .env 配置模型与 API Key）: {exc}",
                    2,
                )
            price_env_keys = (
                "REPOGUARD_LLM_INPUT_CNY_PER_1K",
                "REPOGUARD_LLM_OUTPUT_CNY_PER_1K",
            )
            price_table_version = (
                "env-configured"
                if any(str(effective_env.get(key, "")).strip() for key in price_env_keys)
                else None
            )
            agent_note = (
                "真实 LLM Agent 全链路（规则候选→Planner→Reviewer/Verifier→Reporter）；"
                "结果受模型版本、思考参数、限流与网络影响；degraded 表示规则兜底而非真实模型收益。"
            )
            agent_report = run_agent_eval(
                run_dataset,
                split,
                agent_runner=_build_agent_case_runner(backend, max_findings=max_findings),
                prediction_source="agent_live",
                price_table_version=price_table_version,
                code_version=code_version,
                agent_note=agent_note,
                max_cost_cny=max_cost_cny,
            )
        except RunnerError as exc:
            _fail(f"live agent 评测失败: {exc}", 1)
        finally:
            if backend is not None:
                try:
                    backend.close()
                except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                    pass
    except typer.Exit:
        raise

    comparison = build_live_comparison(
        rules_report=rules_report,
        agent_report=agent_report,
        model=describe_live_model(effective_env),
        dataset_label=str(dataset),
    )
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "comparison.json").write_text(
            comparison_to_json(comparison), encoding="utf-8", newline="\n"
        )
        (output_dir / "comparison.md").write_text(
            render_live_comparison_markdown(comparison), encoding="utf-8", newline="\n"
        )
        (output_dir / "rules-report.json").write_text(
            report_to_json(rules_report), encoding="utf-8", newline="\n"
        )
        (output_dir / "agent-live-report.json").write_text(
            report_to_json(agent_report), encoding="utf-8", newline="\n"
        )
    except OSError as exc:
        _fail(f"无法写入 Live 对比报告 {output_dir}: {exc}", 1)
    typer.echo(f"Live comparison written to {output_dir / 'comparison.md'} and comparison.json", err=True)
    typer.echo(
        json.dumps(
            {
                "split": split,
                "cases": comparison.get("sample_count"),
                "model": comparison.get("model"),
                "rules": {k: comparison["rules"].get(k) for k in ("f1", "recall", "precision", "fp")},
                "agent_live": {
                    k: comparison["agent_live"].get(k)
                    for k in ("f1", "recall", "precision", "fp", "degraded_runs", "schema_valid_rate_final", "llm_calls")
                },
            },
            ensure_ascii=False,
        ),
        err=True,
    )


@feedback_app.command("stats")
def feedback_stats_command(
    db_path: Optional[Path] = typer.Option(
        None,
        "--db",
        help="SQLite 数据库路径（默认 REPOGUARD_DB_PATH 或 .repoguard/repoguard.db）。",
    ),
    output_format: str = typer.Option(
        "md",
        "--format",
        help="输出格式：md 或 json。",
    ),
    output: Optional[Path] = typer.Option(
        None,
        "--output",
        help="输出文件路径；省略时打印到 stdout。",
    ),
) -> None:
    """输出每规则 accepted / false_positive / ignored 统计（仅记录，不自动修改规则）。"""
    from .api import ApiSettingsError, load_api_settings
    from .storage import StorageError
    from .storage.repository import ReviewRepository

    normalized = output_format.strip().lower()
    if normalized == "markdown":
        normalized = "md"
    if normalized not in ("md", "json"):
        _fail(f"未知输出格式 {output_format!r}；可选 md 或 json。", 2)
    if db_path is not None:
        resolved_db = str(db_path)
    else:
        try:
            settings = load_api_settings()
        except ApiSettingsError as exc:
            _fail(str(exc), 2)
        resolved_db = settings.db_path

    repository = None
    try:
        repository = ReviewRepository(resolved_db)
        report = repository.feedback_report()
        if normalized == "json":
            text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        else:
            text = render_feedback_markdown(report)
        if output is not None:
            try:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(text, encoding="utf-8", newline="\n")
            except OSError as exc:
                _fail(f"无法写入反馈统计报告 {output}: {exc}", 1)
            typer.echo(f"Feedback report written to {output}", err=True)
        else:
            sys.stdout.write(text)
    except StorageError as exc:
        _fail(f"读取反馈统计失败: {exc}", 1)
    finally:
        if repository is not None:
            try:
                repository.close()
            except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                pass


@feedback_app.command("export-regression")
def feedback_export_regression_command(
    db_path: Optional[Path] = typer.Option(
        None,
        "--db",
        help="SQLite 数据库路径（默认 REPOGUARD_DB_PATH 或 .repoguard/repoguard.db）。",
    ),
    actions: str = typer.Option(
        "false_positive,accepted",
        "--actions",
        help="逗号分隔的反馈动作：false_positive / accepted / ignored。",
    ),
    output_format: str = typer.Option(
        "jsonl",
        "--format",
        help="输出格式：jsonl（每行一个回归候选）或 json（汇总对象）。",
    ),
    output: Optional[Path] = typer.Option(
        None,
        "--output",
        help="输出文件路径；省略时打印到 stdout。",
    ),
) -> None:
    """将反馈沉淀为回归候选 JSONL（仅元数据，不自动修改规则或评测集）。"""
    from .api import ApiSettingsError, load_api_settings
    from .storage import StorageError
    from .storage.repository import FEEDBACK_ACTIONS, ReviewRepository

    normalized_format = output_format.strip().lower()
    if normalized_format not in ("jsonl", "json"):
        _fail(f"未知输出格式 {output_format!r}；可选 jsonl 或 json。", 2)
    requested = tuple(
        action.strip().lower() for action in actions.split(",") if action.strip()
    )
    if not requested:
        _fail("--actions 不能为空。", 2)
    invalid = [action for action in requested if action not in FEEDBACK_ACTIONS]
    if invalid:
        _fail(f"未知反馈动作: {', '.join(invalid)}；可选 {', '.join(FEEDBACK_ACTIONS)}。", 2)
    if db_path is not None:
        resolved_db = str(db_path)
    else:
        try:
            settings = load_api_settings()
        except ApiSettingsError as exc:
            _fail(str(exc), 2)
        resolved_db = settings.db_path

    repository = None
    try:
        repository = ReviewRepository(resolved_db)
        payload = repository.feedback_regression_candidates(actions=tuple(dict.fromkeys(requested)))
        if normalized_format == "json":
            text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        else:
            text = "".join(
                json.dumps(record, ensure_ascii=False) + "\n" for record in payload["records"]
            )
        if output is not None:
            try:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(text, encoding="utf-8", newline="\n")
            except OSError as exc:
                _fail(f"无法写入反馈回归文件 {output}: {exc}", 1)
            typer.echo(
                f"Feedback regression candidates written to {output} "
                f"(total={payload['total']}, counts={payload['counts']}, auto_rule_changes=false)",
                err=True,
            )
        else:
            sys.stdout.write(text)
    except StorageError as exc:
        _fail(f"导出反馈回归候选失败: {exc}", 1)
    finally:
        if repository is not None:
            try:
                repository.close()
            except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                pass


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
    changed_only: bool = typer.Option(
        False,
        "--changed-only",
        help="只输出本次新增/重建/移除的文件路径（仍更新完整增量缓存）。",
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
    stats = summary["stats"]
    if as_json:
        if changed_only:
            changed_payload = {
                "rebuilt_paths": list(stats.get("rebuilt_paths", [])),
                "removed_paths": list(stats.get("removed_paths", [])),
            }
            typer.echo(json.dumps(changed_payload, ensure_ascii=False, indent=2))
            return
        typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    if changed_only:
        rebuilt = list(stats.get("rebuilt_paths", []))
        removed = list(stats.get("removed_paths", []))
        if not rebuilt and not removed:
            typer.echo("no changes")
            return
        for path in rebuilt:
            typer.echo(f"rebuilt {path}")
        for path in removed:
            typer.echo(f"removed {path}")
        return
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
