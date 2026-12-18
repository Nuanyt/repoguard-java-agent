"""跨模块共享的规则目录与严重级别定义（口径来源：docs/rules.md v0.1）。"""

from __future__ import annotations

from dataclasses import dataclass

SEVERITIES: tuple[str, ...] = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
SEVERITY_RANK: dict[str, int] = {
    "CRITICAL": 4,
    "HIGH": 3,
    "MEDIUM": 2,
    "LOW": 1,
}
SEVERE_SEVERITIES: frozenset[str] = frozenset({"CRITICAL", "HIGH"})


@dataclass(frozen=True)
class RuleSpec:
    rule_id: str
    category: str
    severity: str


RULE_ORDER: tuple[str, ...] = (
    "TX-001",
    "TX-002",
    "MB-001",
    "MB-002",
    "CA-001",
    "CA-002",
    "CA-003",
    "LK-001",
    "MQ-001",
    "CC-001",
    "CC-002",
    "SE-001",
)

RULE_CATALOG: dict[str, RuleSpec] = {
    "TX-001": RuleSpec("TX-001", "transaction", "HIGH"),
    "TX-002": RuleSpec("TX-002", "transaction", "HIGH"),
    "MB-001": RuleSpec("MB-001", "persistence", "HIGH"),
    "MB-002": RuleSpec("MB-002", "persistence", "CRITICAL"),
    "CA-001": RuleSpec("CA-001", "cache", "MEDIUM"),
    "CA-002": RuleSpec("CA-002", "cache", "MEDIUM"),
    "CA-003": RuleSpec("CA-003", "cache", "HIGH"),
    "LK-001": RuleSpec("LK-001", "lock", "HIGH"),
    "MQ-001": RuleSpec("MQ-001", "messaging", "HIGH"),
    "CC-001": RuleSpec("CC-001", "concurrency", "HIGH"),
    "CC-002": RuleSpec("CC-002", "concurrency", "HIGH"),
    "SE-001": RuleSpec("SE-001", "serialization", "MEDIUM"),
}

assert tuple(RULE_CATALOG) == RULE_ORDER


def severity_rank(severity: str) -> int:
    """返回严重级别排序权重；未知级别视为最低，便于确定性排序。"""
    return SEVERITY_RANK.get(severity, 0)
