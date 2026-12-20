"""确定性离线 Reviewer/Planner stub（T3-6 端到端联调与留档）。

该后端**不是 LLM**：它只解析 Planner/Reviewer 已构造的真实 Prompt payload，
按规则候选和上下文窗口生成合法的 PlannerOutput / ReviewerOutput，用于：
- 在没有 API Key 的环境验证完整链路（Planner → Reviewer 工具/校验 → Verifier → Reporter）；
- 为 eval 提供可复现的 agent 模式管线对照（报告中必须标注 ``agent_offline_stub``）。

它不会调用工具、不会请求网络、token/费用恒为 0；不得把其结果当作真实模型指标。
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from .llm import BaseLLMBackend, RawCompletion, TokenPricing


def _extract_untrusted_payload(text: str) -> dict[str, Any]:
    if not isinstance(text, str):
        return {}
    start = text.find("<untrusted_data>")
    end = text.rfind("</untrusted_data>")
    if start < 0 or end <= start:
        return {}
    body = text[start + len("<untrusted_data>") : end].strip()
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _first_user_payload(messages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    for message in messages:
        if message.get("role") != "user":
            continue
        payload = _extract_untrusted_payload(str(message.get("content", "")))
        if payload:
            return payload
    return {}


class OfflineStubBackend(BaseLLMBackend):
    """不访问网络的确定性 stub，覆盖 Planner structured 与 Reviewer complete 两条路径。"""

    provider = "offline-stub"

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("model", "deterministic-offline-stub")
        kwargs.setdefault("provider", "offline-stub")
        kwargs.setdefault("pricing", TokenPricing(0.0, 0.0))
        kwargs.setdefault("max_retries", 0)
        kwargs.setdefault("sleep", lambda _: None)
        super().__init__(**kwargs)

    def _invoke_provider(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: Mapping[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        timeout: float,
    ) -> RawCompletion:
        system_text = "\n".join(
            str(message.get("content", "")) for message in messages if message.get("role") == "system"
        )
        payload = _first_user_payload(messages)
        if "审查规划器" in system_text or payload.get("task") == "plan_candidates":
            output = self._planner_output(payload)
        else:
            output = self._reviewer_output(payload)
        return RawCompletion(
            json.dumps(output, ensure_ascii=False, separators=(",", ":")),
            token_in=0,
            token_out=0,
            finish_reason="stop",
            model=self.model,
        )

    @staticmethod
    def _planner_output(payload: Mapping[str, Any]) -> dict[str, Any]:
        candidates = payload.get("candidates")
        if not isinstance(candidates, list):
            candidates = []
        by_file: dict[str, list[str]] = {}
        order: list[str] = []
        for item in candidates:
            if not isinstance(item, Mapping):
                continue
            file_path = item.get("file_path")
            candidate_id = item.get("candidate_id")
            if not isinstance(file_path, str) or not isinstance(candidate_id, str):
                continue
            if file_path not in by_file:
                by_file[file_path] = []
                order.append(file_path)
            by_file[file_path].append(candidate_id)
        groups: list[dict[str, Any]] = []
        priority = 1
        for file_path in order:
            ids = by_file[file_path]
            for chunk_start in range(0, len(ids), 5):
                chunk = ids[chunk_start : chunk_start + 5]
                if len(groups) >= 6 or not chunk:
                    break
                groups.append(
                    {
                        "group_id": f"g{priority}",
                        "priority": priority,
                        "file_path": file_path,
                        "candidate_ids": chunk,
                        "verification_questions": [
                            "核对候选证据链是否成立，并检查是否存在反向安全条件或既有修复。"
                        ],
                        "context_budget_tokens": 4000,
                    }
                )
                priority += 1
            if len(groups) >= 6:
                break
        return {"plan_version": "1", "groups": groups}

    @staticmethod
    def _reviewer_output(payload: Mapping[str, Any]) -> dict[str, Any]:
        raw_candidates = payload.get("candidates")
        if not isinstance(raw_candidates, list):
            raw_candidates = []

        windows_by_path: dict[str, dict[int, str]] = {}
        raw_windows = payload.get("context_windows")
        if isinstance(raw_windows, list):
            for window in raw_windows:
                if not isinstance(window, Mapping):
                    continue
                file_path = window.get("file_path")
                lines = window.get("lines")
                if not isinstance(file_path, str) or not isinstance(lines, list):
                    continue
                line_map = windows_by_path.setdefault(file_path, {})
                for entry in lines:
                    if not isinstance(entry, Mapping):
                        continue
                    line_no = entry.get("line")
                    text = entry.get("text")
                    if isinstance(line_no, int) and not isinstance(line_no, bool) and isinstance(text, str):
                        line_map[line_no] = text

        findings: list[dict[str, Any]] = []
        for raw in raw_candidates:
            if not isinstance(raw, Mapping) or len(findings) >= 5:
                continue
            rule_id = raw.get("rule_id")
            file_path = raw.get("file_path")
            line_start = raw.get("line_start")
            line_end = raw.get("line_end")
            if (
                not isinstance(rule_id, str)
                or not isinstance(file_path, str)
                or not isinstance(line_start, int)
                or isinstance(line_start, bool)
                or not isinstance(line_end, int)
                or isinstance(line_end, bool)
            ):
                continue
            line_map = windows_by_path.get(file_path, {})
            ref_line: int | None = None
            quote: str | None = None
            for line_no in range(line_start, max(line_start, line_end) + 1):
                text = line_map.get(line_no, "").strip()
                if text:
                    ref_line, quote = line_no, text
                    break
            if ref_line is None and line_map:
                # 主区间可能由规则命中空行边界；选取最近的非空上下文行作为证据引用。
                best_key: tuple[int, int] | None = None
                for line_no, text in sorted(line_map.items()):
                    stripped = text.strip()
                    if not stripped:
                        continue
                    distance = min(abs(line_no - line_start), abs(line_no - line_end))
                    key = (distance, line_no)
                    if best_key is None or key < best_key:
                        best_key = key
                        ref_line, quote = line_no, stripped
            if ref_line is None or not quote:
                continue

            title = str(raw.get("title") or f"{rule_id} 规则候选复核")
            evidence = str(
                raw.get("evidence")
                or f"{rule_id} 在 {file_path}:{line_start}-{line_end} 命中确定性规则候选，离线复核确认。"
            )
            suggestion = str(raw.get("suggestion") or "").strip()
            if len(suggestion) < 3:
                suggestion = (
                    f"请按 {rule_id} 规则修正 {file_path}:{line_start}-{line_end} 的实现，"
                    "并补充覆盖该缺陷模式的回归测试。"
                )
            findings.append(
                {
                    "rule_id": rule_id,
                    "category": str(raw.get("category") or ""),
                    "severity": str(raw.get("severity") or ""),
                    "file_path": file_path,
                    "line_start": line_start,
                    "line_end": max(line_start, line_end),
                    "title": title,
                    "evidence": evidence,
                    "evidence_refs": [
                        {
                            "file_path": file_path,
                            "line_start": ref_line,
                            "line_end": ref_line,
                            "quote": quote,
                        }
                    ],
                    "suggestion": suggestion,
                    "confidence": 0.88,
                    "source": "rule+llm",
                    "status": "open",
                }
            )
        return {"findings": findings}


__all__ = ["OfflineStubBackend"]
