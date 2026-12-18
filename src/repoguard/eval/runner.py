"""rules 模式评测 runner（T1-2）；T1-5 规则引擎通过 ``rule_producer`` 接入。"""

from __future__ import annotations

import json
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .dataset import SPLITS, Case, Dataset
from .matcher import Prediction, match_case
from .report import build_eval_report


class RunnerError(ValueError):
    """runner 参数、预测文件或输入状态错误。"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def detect_code_version(repo_dir: str | Path | None = None) -> str:
    cwd = str(repo_dir) if repo_dir is not None else str(Path.cwd())
    try:
        head = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if head.returncode != 0 or not head.stdout.strip():
            return "unknown"
        version = head.stdout.strip()
        status = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if status.returncode == 0 and status.stdout.strip():
            version += "+dirty"
        return version
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def load_predictions_file(path: str | Path) -> dict[str, list[Any]]:
    """读取 JSONL 回放预测：每行 ``{"case_id": "...", "findings": [...]}``。"""
    pred_path = Path(path)
    try:
        raw_bytes = pred_path.read_bytes()
    except OSError as exc:
        raise RunnerError(f"cannot read predictions file {pred_path}: {exc}") from exc
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RunnerError(f"predictions file is not valid UTF-8: {exc}") from exc

    predictions: dict[str, list[Any]] = {}
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RunnerError(f"predictions line {line_no}: invalid JSON: {exc}") from exc
        if not isinstance(obj, dict) or set(obj) != {"case_id", "findings"}:
            raise RunnerError(
                f"predictions line {line_no}: expected object with exact keys 'case_id' and 'findings'"
            )
        case_id = obj["case_id"]
        findings = obj["findings"]
        if not isinstance(case_id, str) or not case_id:
            raise RunnerError(f"predictions line {line_no}: 'case_id' must be a non-empty string")
        if not isinstance(findings, list):
            raise RunnerError(f"predictions line {line_no}: 'findings' must be an array")
        if case_id in predictions:
            raise RunnerError(f"predictions line {line_no}: duplicate case_id {case_id!r}")
        predictions[case_id] = findings
    return predictions


def _coerce_produced(produced: Any) -> list[Any]:
    if produced is None:
        return []
    if isinstance(produced, (str, bytes, Mapping)):
        raise TypeError(
            "rule_producer must return a sequence of Prediction/finding mappings, "
            f"got {type(produced).__name__}"
        )
    if not isinstance(produced, Sequence):
        try:
            return list(produced)
        except TypeError as exc:
            raise TypeError(
                "rule_producer must return a sequence of Prediction/finding mappings, "
                f"got {type(produced).__name__}"
            ) from exc
    return [item.to_finding() if isinstance(item, Prediction) else item for item in produced]


def run_rules_eval(
    dataset: Dataset,
    split: str,
    *,
    predictions_by_case: Mapping[str, Sequence[Any]] | None = None,
    rule_producer: Callable[[Case], Any] | None = None,
    run_id: str | None = None,
    created_at: str | None = None,
    code_version: str | None = None,
    mode: str = "rules",
    prediction_source: str | None = None,
) -> dict[str, Any]:
    if split not in SPLITS:
        raise RunnerError(f"unknown split: {split!r}; expected one of {list(SPLITS)}")
    if predictions_by_case is not None and rule_producer is not None:
        raise RunnerError("predictions_by_case and rule_producer are mutually exclusive")

    selected = dataset.cases_for_split(split)
    if not selected:
        raise RunnerError(f"split {split!r} contains no cases")

    if predictions_by_case is not None:
        known_ids = {case.id for case in dataset.cases}
        unknown = sorted(set(predictions_by_case) - known_ids)
        if unknown:
            raise RunnerError(f"predictions reference unknown case_id(s): {unknown}")
        for case_id, findings in predictions_by_case.items():
            if not isinstance(findings, (list, tuple)):
                raise RunnerError(f"predictions for case {case_id!r} must be a list")

    if prediction_source is None:
        if predictions_by_case is not None:
            prediction_source = "predictions_file"
        elif rule_producer is not None:
            prediction_source = "rules"
        else:
            prediction_source = "empty"

    if run_id is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"{stamp}-{split}-{mode}-{uuid.uuid4().hex[:8]}"
    if created_at is None:
        created_at = utc_now_iso()
    if code_version is None:
        code_version = detect_code_version()

    results = []
    latency_samples: list[float] = []
    failed_latency_samples: list[float] = []
    wall_start = time.perf_counter()

    for case in selected:
        case_start = time.perf_counter()
        failed = False
        error: str | None = None
        raw_findings: list[Any] = []
        try:
            if rule_producer is not None:
                raw_findings = _coerce_produced(rule_producer(case))
            elif predictions_by_case is not None:
                raw_findings = list(predictions_by_case.get(case.id, []))
        except Exception as exc:  # noqa: BLE001 - 单 case 失败需要计入失败率而非终止整次评测
            failed = True
            error = f"{type(exc).__name__}: {exc}"
            raw_findings = []

        if failed:
            result = match_case(case, [], failed=True, error=error)
        else:
            result = match_case(case, raw_findings)
        elapsed_ms = (time.perf_counter() - case_start) * 1000.0
        result.latency_ms = elapsed_ms
        if failed:
            failed_latency_samples.append(elapsed_ms)
        else:
            latency_samples.append(elapsed_ms)
        results.append(result)

    wall_ms = (time.perf_counter() - wall_start) * 1000.0
    report = build_eval_report(
        results=results,
        dataset_path=str(dataset.path),
        dataset_hash=dataset.dataset_hash,
        split=split,
        split_manifest_hash=dataset.manifest_hash(split),
        run_id=run_id,
        created_at=created_at,
        mode=mode,
        prediction_source=prediction_source,
        code_version=code_version,
        latency_samples_ms=latency_samples,
        failed_latency_samples_ms=failed_latency_samples,
        wall_ms=wall_ms,
        annotation_versions=sorted({case.annotation_version for case in selected}),
    )
    return report


def report_to_json(report: Mapping[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
