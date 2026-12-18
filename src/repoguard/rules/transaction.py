"""事务规则：TX-001 自调用/非代理事务，TX-002 受检异常不回滚。"""

from __future__ import annotations

import re

from ..index.java_ast import JavaAnnotation, JavaAst, JavaMethod
from .base import (
    Candidate,
    RuleContext,
    get_annotation,
    make_candidate,
    owner_methods,
    simple_type,
)

_ASPECTJ_RE = re.compile(r"AdviceMode\.ASPECTJ|@EnableTransactionManagement\s*\([^)]*ASPECTJ")


def _tx_annotation(ast: JavaAst, owner: str, method: JavaMethod) -> JavaAnnotation | None:
    method_ann = get_annotation(method.annotations, "Transactional")
    if method_ann is not None:
        return method_ann
    type_info = ast.type_named(owner)
    if type_info is not None:
        return get_annotation(type_info.annotations, "Transactional")
    return None


def _normalize_tx_args(args: str) -> str:
    text = args or ""
    text = text.replace("Propagation.", "").replace("Isolation.", "")
    text = re.sub(r"\s+", "", text)
    return text


def _tx_semantics_key(annotation: JavaAnnotation | None) -> str:
    if annotation is None:
        return ""
    return _normalize_tx_args(annotation.arguments)


def detect_tx001(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    aspectj = bool(_ASPECTJ_RE.search(context.all_java_text()))
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        for type_info in ast.types:
            owner = type_info.name
            if not owner:
                continue
            class_tx_ann = get_annotation(type_info.annotations, "Transactional")
            for method in owner_methods(ast, owner):
                if method.is_constructor:
                    continue
                method_tx_ann = get_annotation(method.annotations, "Transactional")
                if (
                    method_tx_ann is not None
                    and (method.is_private or method.is_final)
                    and not aspectj
                ):
                    reason = "private" if method.is_private else "final"
                    candidate = make_candidate(
                        file_ctx,
                        rule_id="TX-001",
                        line_start=method_tx_ann.line_start,
                        line_end=method.name_line,
                        title=f"{reason} 方法上的 @Transactional 不会被 Spring 代理拦截",
                        evidence=(
                            f"{owner}.{method.name} 是 {reason} 方法但声明了 @Transactional，"
                            "基于代理的 Spring 事务无法增强该调用。"
                        ),
                        suggestion="将事务注解移到可通过代理调用的 public 方法，或改用 AspectJ/显式事务模板。",
                        symbol=f"{owner}.{method.name}",
                    )
                    if candidate is not None:
                        candidates.append(candidate)
                    continue

                if aspectj:
                    continue

                caller_tx_ann = method_tx_ann or class_tx_ann
                caller_has_tx = caller_tx_ann is not None
                reported_targets: set[str] = set()
                for call in ast.calls_in_method(owner, method.name):
                    if call.receiver.strip() not in {"", "this"}:
                        continue
                    if call.name == method.name:
                        continue
                    if call.name in reported_targets:
                        continue
                    targets = [
                        item
                        for item in owner_methods(ast, owner)
                        if item.name == call.name and not item.is_constructor
                    ]
                    target: JavaMethod | None = None
                    target_ann: JavaAnnotation | None = None
                    for item in targets:
                        ann = item.annotation("Transactional") or class_tx_ann
                        if ann is not None:
                            target = item
                            target_ann = ann
                            break
                    if target is None or target_ann is None:
                        continue
                    # 外层无事务，或内层传播/回滚等语义与外层不同，才会产生实际行为变化。
                    if caller_has_tx and _tx_semantics_key(caller_tx_ann) == _tx_semantics_key(target_ann):
                        continue
                    evidence_target = target.annotation("Transactional") or target_ann
                    candidate = make_candidate(
                        file_ctx,
                        rule_id="TX-001",
                        line_start=call.line_start,
                        line_end=call.line_end,
                        title="同类自调用未经过 Spring 事务代理",
                        evidence=(
                            f"{owner}.{method.name} 通过 `{call.text}` 自调用本类方法 {target.name}；"
                            f"被调方法声明于第 {target.name_line} 行，事务注解为 "
                            f"`@{evidence_target.name}({evidence_target.arguments})`，"
                            "自调用不会触发代理事务增强。"
                        ),
                        suggestion=(
                            "通过注入的 self 代理/另一个 Bean 调用，或拆分事务方法到独立 Bean；"
                            "确认是否需要 REQUIRES_NEW 等独立事务语义。"
                        ),
                        symbol=f"{owner}.{method.name}->{target.name}",
                    )
                    if candidate is not None:
                        candidates.append(candidate)
                        reported_targets.add(call.name)
    return candidates


_UNCHECKED_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "RuntimeException",
        "Error",
        "Exception",  # 仅用于占位，实际 Exception 视为受检，见下
        "IllegalArgumentException",
        "IllegalStateException",
        "NullPointerException",
        "IndexOutOfBoundsException",
        "ArrayIndexOutOfBoundsException",
        "StringIndexOutOfBoundsException",
        "UnsupportedOperationException",
        "ArithmeticException",
        "ClassCastException",
        "NumberFormatException",
        "ConcurrentModificationException",
        "NoSuchElementException",
        "SecurityException",
        "NegativeArraySizeException",
        "IllegalMonitorStateException",
    }
)
_UNCHECKED_EXCEPTIONS = _UNCHECKED_EXCEPTIONS - {"Exception"}

_ROLLBACK_OVERRIDE_RE = re.compile(
    r"\b(?:rollbackFor|rollbackForClassName|noRollbackFor|noRollbackForClassName)\b"
)


def _is_checked(exception_type: str, runtime_types: frozenset[str]) -> bool:
    name = simple_type(exception_type)
    if not name:
        return False
    if name in runtime_types:
        return False
    if name in _UNCHECKED_EXCEPTIONS:
        return False
    if name.endswith("RuntimeException") or name.endswith("Error"):
        return False
    return True


def _runtime_exception_types(ast: JavaAst) -> frozenset[str]:
    names: set[str] = set()
    for type_info in ast.types:
        superclass = simple_type(type_info.superclass)
        if superclass in {"RuntimeException", "Error"} or superclass.endswith("RuntimeException") or superclass.endswith("Error"):
            names.add(type_info.name)
    return frozenset(names)


def detect_tx002(context: RuleContext) -> list[Candidate]:
    candidates: list[Candidate] = []
    for file_ctx in context.java_files:
        ast = file_ctx.parsed_ast
        if ast is None:
            continue
        runtime_types = _runtime_exception_types(ast)
        for type_info in ast.types:
            owner = type_info.name
            if not owner:
                continue
            class_tx_ann = get_annotation(type_info.annotations, "Transactional")
            for method in owner_methods(ast, owner):
                if method.is_constructor:
                    continue
                tx_ann = method.annotation("Transactional") or class_tx_ann
                if tx_ann is None:
                    continue
                if _ROLLBACK_OVERRIDE_RE.search(tx_ann.arguments or ""):
                    continue

                method_throws = [
                    item
                    for item in ast.throws
                    if item.owner_type == owner
                    and item.owner_method == method.name
                    and method.body_start <= item.line_start <= method.body_end
                ]
                method_catches = [
                    item
                    for item in ast.catches
                    if item.owner_type == owner
                    and item.owner_method == method.name
                    and method.body_start <= item.line_start <= method.body_end
                ]
                explicit_throw_checked: set[str] = set()
                for thrown in method_throws:
                    if thrown.exception_type and _is_checked(thrown.exception_type, runtime_types):
                        explicit_throw_checked.add(simple_type(thrown.exception_type))

                catch_rethrow_checked: set[str] = set()
                for catch in method_catches:
                    checked_caught = [
                        simple_type(item)
                        for item in catch.exception_types
                        if _is_checked(item, runtime_types)
                    ]
                    if not checked_caught:
                        continue
                    for thrown in method_throws:
                        if not (catch.line_start <= thrown.line_start <= catch.line_end):
                            continue
                        if not thrown.exception_type:
                            # 重新抛出捕获变量（throw e）
                            catch_rethrow_checked.update(checked_caught)
                        elif _is_checked(thrown.exception_type, runtime_types):
                            catch_rethrow_checked.add(simple_type(thrown.exception_type))

                escape_types: set[str] = set(explicit_throw_checked) | set(catch_rethrow_checked)
                for declared in method.throws:
                    if not _is_checked(declared, runtime_types):
                        continue
                    declared_simple = simple_type(declared)
                    if declared_simple in catch_rethrow_checked:
                        escape_types.add(declared_simple)
                        continue
                    catching = [
                        catch
                        for catch in method_catches
                        if any(
                            simple_type(item) in {declared_simple, "Exception"}
                            for item in catch.exception_types
                        )
                    ]
                    if not catching:
                        escape_types.add(declared_simple)
                    else:
                        # 捕获后吞噬（无重新抛出）且方法体无显式抛出，视为没有逃逸路径。
                        if declared_simple in explicit_throw_checked:
                            escape_types.add(declared_simple)

                if not escape_types:
                    continue
                escaped = ", ".join(sorted(escape_types))
                candidate = make_candidate(
                    file_ctx,
                    rule_id="TX-002",
                    line_start=tx_ann.line_start,
                    line_end=method.name_line,
                    title="@Transactional 未配置 rollbackFor 且存在受检异常逃逸路径",
                    evidence=(
                        f"{owner}.{method.name} 的 @Transactional({tx_ann.arguments}) 未声明 rollbackFor/"
                        f"rollbackForClassName，但受检异常 [{escaped}] 可逃逸出方法；"
                        "Spring 默认仅在 RuntimeException/Error 时回滚。"
                    ),
                    suggestion="显式声明 @Transactional(rollbackFor = Exception.class) 或处理/包装受检异常。",
                    symbol=f"{owner}.{method.name}",
                )
                if candidate is not None:
                    candidates.append(candidate)
    return candidates
