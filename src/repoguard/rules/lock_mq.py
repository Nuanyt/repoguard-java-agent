"""锁与消息规则：LK-001 分布式锁释放，MQ-001 消费幂等。"""

from __future__ import annotations

import re

from ..index.java_ast import JavaAst, JavaCall, JavaMethod
from .base import (
    Candidate,
    FileContext,
    RuleContext,
    class_text,
    is_cache_delete_call,
    is_mapper_write_call,
    make_candidate,
    method_text,
    owner_methods,
    split_top_level,
)

_LOCK_ACQUIRE_NAMES = {"setIfAbsent", "putIfAbsent", "setNX", "setnx"}
_LUA_HINT_RE = re.compile(r"DefaultRedisScript|RedisScript|redis\.call|UNLOCK_SCRIPT|unlockScript")
_RLOCK_RE = re.compile(r"\bRLock\b|\bRedissonClient\b|\bredissonClient\b")
_STRING_LITERAL_RE = re.compile(r'^"(?:[^"\\]|\\.)*"$')

_LISTENER_ANNOTATIONS = {
    "RabbitListener",
    "KafkaListener",
    "RocketMQMessageListener",
    "JmsListener",
    "StreamListener",
}
_SIDE_EFFECT_NAME_RE = re.compile(
    r"^(?:insert|update|delete|save|remove|modify|add|deduct|decrease|increase|"
    r"decrement|increment|subtract|upsert|replace|create|batchInsert|batchUpdate|"
    r"send|publish|grant|consume|finish|complete|notify|push|write|record)",
    re.IGNORECASE,
)
_IDEMPOTENT_NAME_RE = re.compile(
    r"(?:IfAbsent|IfPending|IfMatch|IfNotExists|IfNull|compareAndSet|saveOrUpdate|"
    r"upsert|replace|idempotent|Idempotent)"
)
_IDEMPOTENT_GUARD_RE = re.compile(
    r"Dedup|dedup|idempotent|Idempotent|幂等|getMessageId\s*\(|messageId|msgId|"
    r"selectByMessageId|existsByMessageId|insertIfAbsent|putIfAbsent|setIfAbsent|"
    r"duplicateKey|DuplicateKey|已消费|重复消费"
)


def _is_hex_or_shard_key(arg: str) -> bool:
    stripped = arg.strip()
    if _STRING_LITERAL_RE.match(stripped):
        return True
    return False


def _unlock_in_finally(ast: JavaAst, owner: str, method: JavaMethod, unlock_line: int) -> bool:
    for try_node in ast.tries:
        if try_node.owner_type != owner or try_node.owner_method != method.name:
            continue
        if not try_node.has_finally or try_node.finally_line_start is None:
            continue
        if try_node.finally_line_start <= unlock_line <= (try_node.finally_line_end or 0):
            return True
    return False


def detect_lk001(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        for type_info in ast.types:
            owner = type_info.name
            if not owner:
                continue
            class_body = class_text(file_ctx, owner)
            if _RLOCK_RE.search(class_body):
                continue
            for method in owner_methods(ast, owner):
                if method.is_constructor:
                    continue
                body_text = method_text(file_ctx, method)
                if _RLOCK_RE.search(body_text):
                    continue
                calls = ast.calls_in_method(owner, method.name)
                acquires = [
                    call
                    for call in calls
                    if call.name in _LOCK_ACQUIRE_NAMES and "redis" in (call.receiver or "").lower()
                ]
                if not acquires:
                    # 非 StringRedisTemplate 风格的手写锁不在本规则范围
                    continue
                lua_present = bool(_LUA_HINT_RE.search(class_body) or _LUA_HINT_RE.search(body_text))
                deletes = [call for call in calls if is_cache_delete_call(call)]
                execute_unlocks = [
                    call
                    for call in calls
                    if call.name in {"execute", "eval", "evalSha"} and lua_present
                ]
                unlock_call = deletes[0] if deletes else (execute_unlocks[0] if execute_unlocks else None)
                unlock_line = unlock_call.line_start if unlock_call is not None else None
                unlock_in_finally = (
                    _unlock_in_finally(ast, owner, method, unlock_line)
                    if unlock_line is not None
                    else False
                )

                defects: list[str] = []
                details: list[str] = []
                acquire = min(acquires, key=lambda item: (item.line_start, item.line_end))
                args = split_top_level(acquire.arguments)
                if len(args) < 3:
                    defects.append("no_ttl")
                    details.append("加锁未设置 TTL（缺少超时参数）")
                owner_arg = args[1].strip() if len(args) >= 2 else ""
                if owner_arg and _is_hex_or_shard_key(owner_arg):
                    defects.append("fixed_owner")
                    details.append(f"锁值使用固定字面量 {owner_arg}")
                if deletes and not lua_present:
                    defects.append("plain_delete")
                    details.append("使用普通 delete 释放锁，未通过 Lua 脚本校验锁持有者")
                if unlock_call is None:
                    defects.append("no_unlock")
                    details.append("未发现释放锁调用")
                elif not unlock_in_finally:
                    defects.append("unlock_not_finally")
                    details.append("释放锁调用不在 finally 块中")

                if not defects:
                    continue
                start_line = acquire.line_start
                end_line = unlock_call.line_end if unlock_call is not None else acquire.line_end
                evidence = (
                    f"{owner}.{method.name} 使用 `{acquire.text}` 加锁"
                    + (f"（第 {acquire.line_start} 行）" if acquire.line_start != acquire.line_end else "")
                    + "，"
                    + "；".join(details)
                    + "。"
                )
                candidate = make_candidate(
                    file_ctx,
                    rule_id="LK-001",
                    line_start=start_line,
                    line_end=end_line,
                    title="Redis 分布式锁 TTL/持有者校验/释放方式存在缺陷",
                    evidence=evidence,
                    suggestion="加锁时设置合理 TTL 与唯一 token；解锁使用 Lua 脚本校验 token，并放在 finally 中。",
                    symbol=f"{owner}.{method.name}",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates


def detect_mq001(context: RuleContext) -> list[Candidate]:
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
                if not any(ann.simple_name in _LISTENER_ANNOTATIONS for ann in method.annotations):
                    continue
                body_text = method_text(file_ctx, method)
                if _IDEMPOTENT_GUARD_RE.search(body_text):
                    continue
                calls = ast.calls_in_method(owner, method.name)
                side_effects: list[JavaCall] = []
                for call in calls:
                    if call.name.startswith("get") or call.name.startswith("is"):
                        continue
                    if _IDEMPOTENT_NAME_RE.search(call.name):
                        continue
                    is_mapper_write = is_mapper_write_call(ast, owner, call)
                    is_side_effect_name = bool(_SIDE_EFFECT_NAME_RE.match(call.name))
                    if is_mapper_write or is_side_effect_name:
                        side_effects.append(call)
                if not side_effects:
                    continue
                side_effects.sort(key=lambda item: (item.line_start, item.line_end))
                first = side_effects[0]
                last = side_effects[-1]
                summary = "、".join(f"`{call.text}`（第 {call.line_start} 行）" for call in side_effects[:3])
                candidate = make_candidate(
                    file_ctx,
                    rule_id="MQ-001",
                    line_start=first.line_start,
                    line_end=last.line_end,
                    title="MQ 消费逻辑缺少幂等保护",
                    evidence=(
                        f"监听方法 {owner}.{method.name} 直接执行副作用调用 {summary}，"
                        "方法内未见去重表/唯一约束写入、消息 ID 幂等判断或条件更新等幂等保护，"
                        "消息重投或重复消费会重复产生副作用。"
                    ),
                    suggestion="基于消息 ID/业务唯一键建立幂等表或唯一约束，或使用条件更新/CAS 保证天然幂等。",
                    symbol=f"{owner}.{method.name}",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates
