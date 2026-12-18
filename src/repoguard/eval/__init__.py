"""评测底座（T1-2）：数据集校验、去重匹配、指标、runner 与报告。"""

from .dataset import (
    SPLITS,
    Case,
    Dataset,
    DatasetError,
    Label,
    load_dataset,
)
from .matcher import (
    CaseMatchResult,
    NormalizedFinding,
    Prediction,
    dedupe_findings,
    match_case,
    normalize_finding,
)
from .metrics import (
    SCOPES,
    compute_all_scopes,
    compute_scope_metrics,
    nearest_rank,
)
from .report import build_eval_report, format_metric, render_markdown
from .runner import (
    RunnerError,
    detect_code_version,
    load_predictions_file,
    report_to_json,
    run_rules_eval,
)

__all__ = [
    "SPLITS",
    "SCOPES",
    "Case",
    "CaseMatchResult",
    "Dataset",
    "DatasetError",
    "Label",
    "NormalizedFinding",
    "Prediction",
    "RunnerError",
    "build_eval_report",
    "compute_all_scopes",
    "compute_scope_metrics",
    "dedupe_findings",
    "detect_code_version",
    "format_metric",
    "load_dataset",
    "load_predictions_file",
    "match_case",
    "nearest_rank",
    "normalize_finding",
    "render_markdown",
    "report_to_json",
    "run_rules_eval",
]
