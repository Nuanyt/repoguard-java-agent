"""缓存规则：CA-001 缓存穿透，CA-002 缓存击穿，CA-003 缓存一致性。"""

from __future__ import annotations

import re

from ..index.java_ast import JavaAst, JavaCall
from .base import (
    Candidate,
    FileContext,
    RuleContext,
    class_text,
    get_annotation,
    has_after_commit_guard,
    has_lock_guard,
    is_cache_delete_call,
    is_cache_read_call,
    is_cache_write_call,
    is_mapper_query_call,
    is_mapper_write_call,
    make_candidate,
    method_text,
    owner_methods,
    simple_type,
)

_NULL_PROTECTION_RE = re.compile(
    r"NULL_SENTINEL|NULL_VALUE|NullValue|EMPTY_SENTINEL|EMPTY_VALUE|"
    r"BloomFilter|BloomFilterHelper|bloomFilter|布隆"
)
_PARAM_GUARD_RE = re.compile(
    r"if\s*\([^)]*(?:<=\s*0|<\s*1)[^)]*\)[\s\S]{0,120}throw", re.IGNORECASE
)
_NON_NULL_GUARD_RE = re.compile(
    r"if\s*\([^)]*(?:!=\s*null|nonNull|isNotNull|notNull)[^)]*\)", re.IGNORECASE
)
_NULL_RETURN_GUARD_RE = re.compile(
    r"if\s*\([^)]*==\s*null[^)]*\)[\s\S]{0,160}return", re.IGNORECASE
)


def _is_list_like_return(method) -> bool:
    return_type = method.return_type or ""
    base = simple_type(return_type)
    if base in {"List", "Set", "Collection", "Map", "Page", "IPage", "Slice", "Iterable"}:
        return True
    return bool(re.search(r"(?:List|Set|Page|IPage|Collection)\s*<", return_type))


def _has_null_protection(file_ctx: FileContext, owner: str, method) -> bool:
    combined = method_text(file_ctx, method) + "\n" + class_text(file_ctx, owner)
    if _NULL_PROTECTION_RE.search(combined):
        return True
    if _PARAM_GUARD_RE.search(method_text(file_ctx, method)):
        return True
    # 显式把 null 写入缓存（set(key, null, ...)）
    for call in file_ctx.parsed_ast.calls_in_method(owner, method.name) if file_ctx.parsed_ast else ():
        if is_cache_write_call(call) and re.search(r"(?:^|,)\s*null\s*(?:,|$)", call.arguments):
            return True
    return False


def _cache_aside_chain(ast: JavaAst, owner: str, method) -> tuple[JavaCall, JavaCall, JavaCall] | None:
    """返回 (最近一次缓存读, DB 查询, 首次回写缓存) 调用链。"""
    calls = ast.calls_in_method(owner, method.name)
    db_queries = [call for call in calls if is_mapper_query_call(ast, owner, call)]
    if not db_queries or _is_list_like_return(method):
        return None
    for db_call in sorted(db_queries, key=lambda item: (item.line_start, item.line_end)):
        reads_before = [
            call
            for call in calls
            if is_cache_read_call(call) and call.line_start < db_call.line_start
        ]
        writes_after = [
            call
            for call in calls
            if is_cache_write_call(call) and call.line_start >= db_call.line_start
        ]
        if reads_before and writes_after:
            cache_read = max(reads_before, key=lambda item: (item.line_start, item.line_end))
            cache_write = min(writes_after, key=lambda item: (item.line_start, item.line_end))
            return cache_read, db_call, cache_write
    return None


def detect_ca001(context: RuleContext) -> list[Candidate]:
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
                chain = _cache_aside_chain(ast, owner, method)
                if chain is None:
                    continue
                cache_read, db_call, cache_write = chain
                if _has_null_protection(file_ctx, owner, method):
                    continue
                between = file_ctx.slice_lines(db_call.line_end, cache_write.line_start)
                non_null_guard = bool(_NON_NULL_GUARD_RE.search(between))
                early_return_guard = bool(_NULL_RETURN_GUARD_RE.search(between))
                # 只对“仅非空结果回填”的 cache-aside 路径产生 CA-001 候选；
                # 无条件 set(key, product) 属于 CA-002 场景。
                if not (non_null_guard or early_return_guard):
                    continue
                candidate = make_candidate(
                    file_ctx,
                    rule_id="CA-001",
                    line_start=db_call.line_start,
                    line_end=cache_write.line_end,
                    title="cache-aside 未缓存空值，存在缓存穿透风险",
                    evidence=(
                        f"{owner}.{method.name} 在缓存 miss（`{cache_read.text}`）后查询 "
                        f"`{db_call.text}`，仅在非空时 `{cache_write.text}` 回填，"
                        "不存在的数据没有空值/哨兵缓存、短 TTL 或布隆过滤器保护。"
                    ),
                    suggestion="对不存在的 key 缓存短 TTL 空值或接入布隆过滤器/统一参数校验。",
                    symbol=f"{owner}.{method.name}",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates


def detect_ca002(context: RuleContext) -> list[Candidate]:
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
                chain = _cache_aside_chain(ast, owner, method)
                if chain is None:
                    continue
                cache_read, db_call, cache_write = chain
                if has_lock_guard(file_ctx, method):
                    continue
                # 类级锁/单飞封装字段也视为已有保护（保守降噪）
                combined = class_text(file_ctx, owner)
                if re.search(r"singleflight|SingleFlight|logicalExpire|LogicalExpire|logical_expire", combined):
                    continue
                candidate = make_candidate(
                    file_ctx,
                    rule_id="CA-002",
                    line_start=db_call.line_start,
                    line_end=cache_write.line_end,
                    title="缓存 miss 后无互斥重建，存在缓存击穿风险",
                    evidence=(
                        f"{owner}.{method.name} 在 `{cache_read.text}` miss 后直接 `{db_call.text}` "
                        f"并 `{cache_write.text}` 回填，重建路径未见分布式锁/本地锁、double-check、"
                        "逻辑过期或 singleflight 互斥。"
                    ),
                    suggestion="重建路径加分布式锁 + double-check，或使用逻辑过期+异步重建/singleflight。",
                    symbol=f"{owner}.{method.name}",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates


def _cache_names(annotation) -> set[str]:
    if annotation is None:
        return set()
    names = set()
    for match in re.finditer(r"(?:cacheNames|value)\s*=\s*\{?\s*\"([^\"]+)\"", annotation.arguments or ""):
        names.add(match.group(1))
    return names


def detect_ca003(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        for type_info in ast.types:
            owner = type_info.name
            if not owner:
                continue
            methods = owner_methods(ast, owner)
            cached_names: set[str] = set()
            class_has_cacheable = False
            for method in methods:
                ann = method.annotation("Cacheable")
                if ann is not None:
                    class_has_cacheable = True
                    cached_names |= _cache_names(ann)
            class_calls = [call for call in ast.calls if call.owner_type == owner]
            class_has_cache_ops = any(
                is_cache_write_call(call) or is_cache_delete_call(call) for call in class_calls
            )
            class_evict_ann = get_annotation(type_info.annotations, "CacheEvict") or get_annotation(
                type_info.annotations, "CachePut"
            )
            for method in methods:
                if method.is_constructor:
                    continue
                calls = ast.calls_in_method(owner, method.name)
                db_writes = sorted(
                    [call for call in calls if is_mapper_write_call(ast, owner, call)],
                    key=lambda item: (item.line_start, item.line_end),
                )
                if not db_writes:
                    continue
                db_write = db_writes[0]
                method_cache_writes = sorted(
                    [call for call in calls if is_cache_write_call(call)],
                    key=lambda item: (item.line_start, item.line_end),
                )
                method_cache_deletes = [call for call in calls if is_cache_delete_call(call)]
                if not (class_has_cacheable or class_has_cache_ops or method_cache_writes):
                    continue
                evict_ann = (
                    method.annotation("CacheEvict")
                    or method.annotation("CachePut")
                    or class_evict_ann
                )
                if evict_ann is not None:
                    # 若能解析 cacheNames 且与 @Cacheable 的缓存名完全不相交，则仍视为缺失对应失效。
                    evict_names = _cache_names(evict_ann)
                    if not evict_names or not cached_names or (evict_names & cached_names):
                        continue
                if method_cache_deletes:
                    continue
                if has_after_commit_guard(method_text(file_ctx, method)):
                    continue
                # 延迟双删/重试或事务后置回调的其他常见写法
                if re.search(
                    r"@TransactionalEventListener|delay|Delay|schedule\s*\(|afterCommit",
                    method_text(file_ctx, method),
                ) and method_cache_deletes:
                    continue

                write_before = [
                    call for call in method_cache_writes if call.line_start < db_write.line_start
                ]
                if write_before:
                    first_write = write_before[0]
                    candidate = make_candidate(
                        file_ctx,
                        rule_id="CA-003",
                        line_start=first_write.line_start,
                        line_end=db_write.line_end,
                        title="先写缓存后写数据库，未见事务后置失效/延迟双删",
                        evidence=(
                            f"{owner}.{method.name} 先执行 `{first_write.text}`（第 {first_write.line_start} 行），"
                            f"再执行 `{db_write.text}`（第 {db_write.line_start} 行），"
                            "未见事务提交后删除缓存、@CacheEvict/@CachePut 或延迟双删重试机制。"
                        ),
                        suggestion="改为先更新 DB，再在事务提交后删除缓存，并增加删除重试/延迟双删。",
                        symbol=f"{owner}.{method.name}",
                    )
                    if candidate is not None:
                        candidates.append(candidate)
                    continue

                # 更新 DB 之后已有缓存写入（更新缓存）时，不再按“完全缺失”上报。
                writes_after = [
                    call for call in method_cache_writes if call.line_start > db_write.line_start
                ]
                if writes_after:
                    continue
                candidate = make_candidate(
                    file_ctx,
                    rule_id="CA-003",
                    line_start=db_write.line_start,
                    line_end=db_write.line_end,
                    title="更新数据库后未见对应缓存删除/更新",
                    evidence=(
                        f"{owner}.{method.name} 更新数据库 `{db_write.text}`（第 {db_write.line_start} 行）后，"
                        "同一方法及可确认的事务回调内未见 @CacheEvict/@CachePut、缓存删除或更新调用，"
                        "而该类型中存在 @Cacheable/缓存读写。"
                    ),
                    suggestion="在数据库更新后失效或更新对应缓存；事务场景使用 afterCommit 回调。",
                    symbol=f"{owner}.{method.name}",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates
