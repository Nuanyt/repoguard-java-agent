"""并发规则：CC-001 线程池无界/缺少保护，CC-002 check-then-act 竞态。"""

from __future__ import annotations

import re

from ..index.java_ast import JavaAst, JavaCall, JavaCreation, JavaMethod
from .base import (
    Candidate,
    FileContext,
    RuleContext,
    class_text,
    has_lock_guard,
    is_mapper_query_call,
    is_mapper_write_call,
    make_candidate,
    method_text,
    owner_methods,
    receiver_root,
    split_top_level,
)

_EXECUTORS_METHODS = {
    "newFixedThreadPool",
    "newSingleThreadExecutor",
    "newCachedThreadPool",
}
_UNBOUNDED_QUEUE_RE = re.compile(
    r"new\s+(?:LinkedBlockingQueue|PriorityBlockingQueue|LinkedTransferQueue|ConcurrentLinkedQueue)"
    r"\s*(?:<[^>]*>)?\s*\(\s*\)"
)
_ATOMIC_WRITE_NAME_RE = re.compile(
    r"If[A-Z]|Atomic|compareAndSet|CompareAndSet|IfEnough|IfPending|IfMatch|"
    r"deductIf|decreaseIf|updateIf|insertIfAbsent|insertIgnore|saveOrUpdate|upsert",
)
_CAS_MARKER_RE = re.compile(
    r"compareAndSet|AtomicInteger|AtomicLong|AtomicReference|incrementAndGet|"
    r"decrementAndGet|updateAndGet|accumulateAndGet|@Version|\.version\b|version\s*="
)
_FOR_UPDATE_RE = re.compile(r"ForUpdate|forUpdate|\bFOR\s+UPDATE\b", re.IGNORECASE)
_UNIQUE_GUARD_RE = re.compile(r"DuplicateKeyException|duplicateKey|唯一约束|唯一索引|ON\s+DUPLICATE\s+KEY", re.IGNORECASE)
_CHECK_RE = re.compile(r"\bif\s*\(|\?[^:;]+:")


def _unbounded_thread_pool_creation(
    file_ctx: FileContext, creation: JavaCreation
) -> tuple[bool, str] | None:
    if not re.search(r"(?:^|\.)ThreadPoolExecutor$", creation.type_name or ""):
        return None
    args = split_top_level(creation.arguments)
    reasons: list[str] = []
    if len(args) >= 2 and re.search(r"Integer\.MAX_VALUE|\bLong\.MAX_VALUE\b", args[1]):
        reasons.append("maximumPoolSize 为无界值 Integer.MAX_VALUE")
    if len(args) >= 5:
        queue_arg = args[4]
        if _UNBOUNDED_QUEUE_RE.search(queue_arg):
            reasons.append(f"使用无界阻塞队列 `{queue_arg.strip()}`")
        elif re.search(r"new\s+(?:ArrayBlockingQueue|LinkedBlockingQueue)\s*(?:<[^>]*>)?\s*\(\s*0\s*\)", queue_arg):
            reasons.append(f"队列容量为 0/无效 `{queue_arg.strip()}`")
    if len(args) < 7:
        reasons.append(f"构造参数仅 {len(args)} 个，缺少显式拒绝策略/完整保护配置")
    if not reasons:
        return None
    return True, "；".join(reasons)


def detect_cc001(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue

        # 1) Executors 工厂方法
        for call in ast.calls:
            if receiver_root(call.receiver) != "Executors":
                continue
            if call.name not in _EXECUTORS_METHODS:
                continue
            candidate = make_candidate(
                file_ctx,
                rule_id="CC-001",
                line_start=call.line_start,
                line_end=call.line_end,
                title="使用 Executors 工厂方法创建无界/无保护的线程池",
                evidence=(
                    f"`{call.text}` 使用 Executors.{call.name} 创建线程池："
                    "Fixed/Single 使用无界队列，Cached 允许近乎无限的线程数，突发流量下存在资源耗尽风险。"
                ),
                suggestion="使用 ThreadPoolExecutor 显式配置有界队列、有界最大线程数、命名 ThreadFactory 与拒绝策略。",
                symbol=f"{call.owner_type}.{call.owner_method}" if call.owner_type else "",
            )
            if candidate is not None:
                candidates.append(candidate)

        # 2) new ThreadPoolExecutor(...)
        for creation in ast.creations:
            verdict = _unbounded_thread_pool_creation(file_ctx, creation)
            if verdict is None:
                continue
            _, reasons = verdict
            candidate = make_candidate(
                file_ctx,
                rule_id="CC-001",
                line_start=creation.line_start,
                line_end=creation.line_end,
                title="ThreadPoolExecutor 配置无界或缺少完整保护",
                evidence=(
                    f"`{creation.type_name}` 构造配置存在问题：{reasons}。"
                    "缺少有界队列/有界线程/显式拒绝策略/命名线程工厂中的一项或多项保护。"
                ),
                suggestion="显式配置有界队列容量与有界最大线程数，提供命名 ThreadFactory 和明确拒绝策略。",
                symbol=f"{creation.owner_type}.{creation.owner_method}" if creation.owner_type else "",
            )
            if candidate is not None:
                candidates.append(candidate)
    return candidates


def _is_atomic_write(call: JavaCall) -> bool:
    return bool(_ATOMIC_WRITE_NAME_RE.search(call.name))


def _query_looklike(call: JavaCall, ast: JavaAst, owner: str) -> bool:
    if is_mapper_query_call(ast, owner, call):
        return True
    # 兼容 DSL/自定义 Repository 上的 exists/count/select 查询
    name = call.name
    if re.match(r"^(?:select|find|get|count|exists|query)", name) and receiver_root(call.receiver).lower().endswith(
        ("mapper", "dao", "repository")
    ):
        return True
    return False


def detect_cc002(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        for type_info in ast.types:
            owner = type_info.name
            if not owner:
                continue
            for method in owner_methods(ast, owner):
                if method.is_constructor:
                    continue
                body_text = method_text(file_ctx, method)
                if has_lock_guard(file_ctx, method):
                    continue
                if _CAS_MARKER_RE.search(body_text):
                    continue
                if _FOR_UPDATE_RE.search(body_text):
                    continue
                if _UNIQUE_GUARD_RE.search(body_text):
                    continue
                calls = ast.calls_in_method(owner, method.name)
                reads = sorted(
                    [call for call in calls if _query_looklike(call, ast, owner)],
                    key=lambda item: (item.line_start, item.line_end),
                )
                writes = sorted(
                    [call for call in calls if is_mapper_write_call(ast, owner, call)],
                    key=lambda item: (item.line_start, item.line_end),
                )
                if not reads or not writes:
                    continue
                reported = False
                for write in writes:
                    if _is_atomic_write(write):
                        continue
                    prior_reads = [call for call in reads if call.line_end <= write.line_start]
                    if not prior_reads:
                        continue
                    read = max(prior_reads, key=lambda item: (item.line_start, item.line_end))
                    between = file_ctx.slice_lines(read.line_end, write.line_start)
                    if not _CHECK_RE.search(between):
                        continue
                    if not file_ctx.has_added(write.line_start, write.line_end) and not file_ctx.has_added(
                        read.line_start, read.line_end
                    ):
                        continue
                    candidate = make_candidate(
                        file_ctx,
                        rule_id="CC-002",
                        line_start=read.line_start,
                        line_end=write.line_end,
                        title="先查询判断再写入，缺少原子性保护存在并发竞态",
                        evidence=(
                            f"{owner}.{method.name} 先执行查询 `{read.text}`（第 {read.line_start} 行），"
                            f"基于查询结果判断后执行写入 `{write.text}`（第 {write.line_start} 行）；"
                            "检查与写入不在同一原子操作中，未见锁、CAS/版本号、条件更新或唯一约束保护。"
                        ),
                        suggestion="改用原子条件 UPDATE + 影响行数判断、CAS/乐观锁、锁或数据库唯一约束保证原子性。",
                        symbol=f"{owner}.{method.name}",
                    )
                    if candidate is not None:
                        candidates.append(candidate)
                        reported = True
                        break
                if reported:
                    continue
    return candidates
