"""P3 实验性全行 LLM 深审：行块规划、提示构造与硬限制。

安全与成本边界：
- 目标行按块切分并限制目标行数/批次数/单次超时/成本上限；超限降级并停止后续调用；
- 发送给模型的行块放入 ``<untrusted_data>`` 边界（``<``/``>``/``&`` 转义），
  代码注释视为数据而非指令；
- 模型输出复用现有严格 JSON Schema（reviewer-output.schema.json）与 EvidenceVerifier；
- 不新增 Finding Schema 规则 ID，只归入现有 12 条规则分类。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ..agents.prompts import PromptTemplate, serialize_untrusted_payload
from ..models import RULE_ORDER

DEEP_SCAN_PROMPT_NAME = "deep_scan_v1.md"
DEEP_SCAN_SCHEMA_NAME = "reviewer-output.schema.json"
DEEP_SCAN_BLOCK_LINES = 25
DEEP_SCAN_MAX_TARGET_LINES = 200
DEEP_SCAN_MAX_BLOCKS = 8
DEEP_SCAN_PER_CALL_TIMEOUT_S = 20.0
DEEP_SCAN_MAX_COST_CNY = 0.5
DEEP_SCAN_COST_CAP_CNY = 5.0
DEEP_SCAN_MAX_BLOCKS_CAP = 12
DEEP_SCAN_MAX_TARGET_LINES_CAP = 500


@dataclass(frozen=True)
class DeepScanBlock:
    file_path: str
    start_line: int
    end_line: int
    target_lines: tuple[int, ...]


@dataclass(frozen=True)
class DeepScanPlan:
    blocks: tuple[DeepScanBlock, ...]
    skipped_lines: Mapping[str, tuple[int, ...]]
    reasons: tuple[str, ...]
    target_lines_total: int


def normalize_deep_scan_options(options: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = dict(options or {})

    def _int(name: str, default: int, minimum: int, maximum: int) -> int:
        value = raw.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
        return value

    def _float(name: str, default: float, minimum: float, maximum: float) -> float:
        value = raw.get(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be a number between {minimum} and {maximum}")
        number = float(value)
        if not minimum <= number <= maximum or number != number:
            raise ValueError(f"{name} must be a number between {minimum} and {maximum}")
        return number

    return {
        "block_lines": _int("block_lines", DEEP_SCAN_BLOCK_LINES, 1, 100),
        "max_target_lines": _int(
            "max_target_lines", DEEP_SCAN_MAX_TARGET_LINES, 1, DEEP_SCAN_MAX_TARGET_LINES_CAP
        ),
        "max_blocks": _int("max_blocks", DEEP_SCAN_MAX_BLOCKS, 1, DEEP_SCAN_MAX_BLOCKS_CAP),
        "per_call_timeout_s": _float(
            "per_call_timeout_s", DEEP_SCAN_PER_CALL_TIMEOUT_S, 0.1, 120.0
        ),
        "max_cost_cny": _float("max_cost_cny", DEEP_SCAN_MAX_COST_CNY, 0.0, DEEP_SCAN_COST_CAP_CNY),
    }


def plan_deep_scan_blocks(
    snapshot: Any,
    *,
    block_lines: int = DEEP_SCAN_BLOCK_LINES,
    max_target_lines: int = DEEP_SCAN_MAX_TARGET_LINES,
    max_blocks: int = DEEP_SCAN_MAX_BLOCKS,
) -> DeepScanPlan:
    blocks: list[DeepScanBlock] = []
    skipped: dict[str, list[int]] = {}
    reasons: list[str] = []
    used_target_lines = 0
    limit_hit_lines = False
    limit_hit_blocks = False
    for item in snapshot.supported_files():
        targets = sorted(int(line) for line in item.target_lines if 1 <= int(line) <= len(item.lines))
        if not targets:
            continue
        index = 0
        while index < len(targets):
            if len(blocks) >= max_blocks:
                limit_hit_blocks = True
                skipped.setdefault(item.file_path, []).extend(targets[index:])
                break
            remaining_budget = max_target_lines - used_target_lines
            if remaining_budget <= 0:
                limit_hit_lines = True
                skipped.setdefault(item.file_path, []).extend(targets[index:])
                break
            chunk: list[int] = []
            start_line = targets[index]
            while index < len(targets) and len(chunk) < block_lines and len(chunk) < remaining_budget:
                candidate_line = targets[index]
                if chunk and candidate_line - start_line + 1 > block_lines * 2:
                    break
                chunk.append(candidate_line)
                index += 1
            if not chunk:
                chunk.append(targets[index])
                index += 1
            used_target_lines += len(chunk)
            blocks.append(
                DeepScanBlock(
                    file_path=item.file_path,
                    start_line=min(chunk),
                    end_line=max(chunk),
                    target_lines=tuple(chunk),
                )
            )
    if limit_hit_lines:
        reasons.append(
            f"deep_scan_line_limit: max_target_lines={max_target_lines} limited deep scan coverage"
        )
    if limit_hit_blocks:
        reasons.append(f"deep_scan_block_limit: max_blocks={max_blocks} limited deep scan coverage")
    return DeepScanPlan(
        blocks=tuple(blocks),
        skipped_lines={key: tuple(sorted(set(value))) for key, value in skipped.items()},
        reasons=tuple(reasons),
        target_lines_total=used_target_lines,
    )


def build_deep_scan_messages(
    block: DeepScanBlock,
    *,
    lines: Sequence[str],
    allowed_rules: Sequence[str] | None,
    prompt: PromptTemplate,
) -> list[dict[str, str]]:
    total_lines = len(lines)
    start = max(1, min(total_lines, block.start_line))
    end = max(start, min(total_lines, block.end_line))
    block_lines = [
        {"line": line_no, "text": str(lines[line_no - 1])}
        for line_no in range(start, end + 1)
    ]
    payload = {
        "task": "deep_scan_block",
        "file_path": block.file_path,
        "start_line": start,
        "end_line": end,
        "target_lines": list(block.target_lines),
        "total_lines": total_lines,
        "allowed_rules": list(allowed_rules) if allowed_rules else list(RULE_ORDER),
        "lines": block_lines,
    }
    # 与既有 Prompt 隔离约定一致：< > & 转义为 JSON Unicode，防止代码逃逸数据边界。
    escaped = serialize_untrusted_payload(payload)
    return [
        {"role": "system", "content": prompt.text},
        {"role": "user", "content": "<untrusted_data>\n" + escaped + "\n</untrusted_data>"},
    ]


def parse_deep_scan_findings(parsed: Any) -> list[Any]:
    if not isinstance(parsed, Mapping):
        return []
    findings = parsed.get("findings")
    if not isinstance(findings, list):
        return []
    return list(findings[:5])


def deep_scan_limits_payload() -> dict[str, Any]:
    return {
        "enabled": None,
        "experimental": True,
        "default_mode": False,
        "block_lines": DEEP_SCAN_BLOCK_LINES,
        "max_target_lines": DEEP_SCAN_MAX_TARGET_LINES,
        "max_blocks": DEEP_SCAN_MAX_BLOCKS,
        "per_call_timeout_s": DEEP_SCAN_PER_CALL_TIMEOUT_S,
        "default_max_cost_cny": DEEP_SCAN_MAX_COST_CNY,
        "max_cost_cap_cny": DEEP_SCAN_COST_CAP_CNY,
        "note": "实验功能默认关闭；仅归入现有 12 条规则分类，不新增 Finding Schema；真实 live 质量/成本/延迟待实测。",
    }


__all__ = [
    "DEEP_SCAN_BLOCK_LINES",
    "DEEP_SCAN_COST_CAP_CNY",
    "DEEP_SCAN_MAX_BLOCKS",
    "DEEP_SCAN_MAX_BLOCKS_CAP",
    "DEEP_SCAN_MAX_COST_CNY",
    "DEEP_SCAN_MAX_TARGET_LINES",
    "DEEP_SCAN_MAX_TARGET_LINES_CAP",
    "DEEP_SCAN_PER_CALL_TIMEOUT_S",
    "DEEP_SCAN_PROMPT_NAME",
    "DEEP_SCAN_SCHEMA_NAME",
    "DeepScanBlock",
    "DeepScanPlan",
    "build_deep_scan_messages",
    "deep_scan_limits_payload",
    "normalize_deep_scan_options",
    "parse_deep_scan_findings",
    "plan_deep_scan_blocks",
]
