"""T1-5 纯规则引擎（12 条确定性规则）。"""

from .base import Candidate, FileContext, RuleContext, build_rule_context, make_candidate
from .engine import DETECTORS, RULE_ORDER, produce_predictions, run_rules, run_rules_on_context

__all__ = [
    "Candidate",
    "DETECTORS",
    "FileContext",
    "RULE_ORDER",
    "RuleContext",
    "build_rule_context",
    "make_candidate",
    "produce_predictions",
    "run_rules",
    "run_rules_on_context",
]
