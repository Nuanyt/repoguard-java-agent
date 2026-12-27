"""T1-5 规则引擎：注册 12 条确定性规则并产出候选。"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from ..eval.matcher import Prediction
from ..ingest.diff_parser import ParsedDiff
from ..models import RULE_ORDER
from .base import Candidate, RuleContext, build_rule_context
from .cache import detect_ca001, detect_ca002, detect_ca003
from .concurrency import detect_cc001, detect_cc002
from .lock_mq import detect_lk001, detect_mq001
from .mybatis import detect_mb001, detect_mb002
from .serialization import detect_se001
from .transaction import detect_tx001, detect_tx002

Detector = Callable[[RuleContext], list[Candidate]]

DETECTORS: dict[str, Detector] = {
    "TX-001": detect_tx001,
    "TX-002": detect_tx002,
    "MB-001": detect_mb001,
    "MB-002": detect_mb002,
    "CA-001": detect_ca001,
    "CA-002": detect_ca002,
    "CA-003": detect_ca003,
    "LK-001": detect_lk001,
    "MQ-001": detect_mq001,
    "CC-001": detect_cc001,
    "CC-002": detect_cc002,
    "SE-001": detect_se001,
}

_RULE_INDEX = {rule_id: index for index, rule_id in enumerate(RULE_ORDER)}


def run_rules_on_context(
    context: RuleContext,
    *,
    allowed_rules: Sequence[str] | None = None,
) -> list[Candidate]:
    """在给定上下文上运行规则，返回稳定排序且按 (规则, 文件, 区间) 去重后的候选。

    ``allowed_rules`` 为空/None 时运行全部规则（保持既有行为）；提供时只运行
    目录内且被选中的规则，未知规则 ID 会被忽略并由上层做参数校验。
    """
    selected: set[str] | None = None
    if allowed_rules is not None:
        selected = {str(rule_id) for rule_id in allowed_rules}
    candidates: list[Candidate] = []
    seen: set[tuple[str, str, int, int]] = set()
    for rule_id in RULE_ORDER:
        if selected is not None and rule_id not in selected:
            continue
        detector = DETECTORS.get(rule_id)
        if detector is None:
            continue
        for candidate in detector(context):
            key = (candidate.rule_id, candidate.file_path, candidate.line_start, candidate.line_end)
            if key in seen:
                continue
            seen.add(key)
            candidates.append(candidate)
    candidates.sort(
        key=lambda item: (
            _RULE_INDEX.get(item.rule_id, len(_RULE_INDEX)),
            item.file_path,
            item.line_start,
            item.line_end,
            item.rule_id,
        )
    )
    return candidates


def run_rules(parsed_diff: ParsedDiff) -> list[Candidate]:
    return run_rules_on_context(build_rule_context(parsed_diff))


def produce_predictions(parsed_diff: ParsedDiff) -> list[Prediction]:
    return [candidate.to_prediction() for candidate in run_rules(parsed_diff)]
