"""T5-4 GitHub 评论发布器：摘要 upsert + 最多 3 条行内评论 + 过期保护。

安全与幂等约束：
- 发布前至少复核一次 PR 当前 HEAD 与任务 ``head_sha`` 是否一致；摘要更新同样需要
  复核，不一致时不发任何评论（由 Worker 标记 ``superseded``）；
- 摘要评论使用隐藏 marker ``<!-- repoguard:summary repo=... pr=... -->``，存在则
  PATCH 更新、不存在则创建，不重复创建摘要评论；
- 行内评论只选取 ``CRITICAL/HIGH`` 且置信度 >= 0.80 的最多 3 条 finding，位置必须
  落在最新 PR diff 的新增行（``side=RIGHT``、``line=<new line>``）；
- 同一 head/fingerprint 不重复发行内评论（状态表 + 评论内隐藏 marker 双重去重）；
- 行内评论遇到 GitHub 422 时不再重试该位置，记录 fallback 状态并把该条合并进摘要；
- 429/403 rate-limit/5xx 由客户端有限重试，耗尽后抛出可重试错误交由 Worker 重试；
- 评论正文不包含完整源码、完整 diff、token 或原始 API 响应。
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..ingest.diff_parser import (
    DiffParseError,
    DiffTooLargeError,
    DiffTooManyFilesError,
    ParsedDiff,
    parse_unified_diff,
)
from ..models import SEVERE_SEVERITIES
from ..storage import finding_fingerprint
from .github import normalize_repo_full_name
from .github_api import (
    DEFAULT_MAX_DIFF_BYTES,
    DEFAULT_MAX_FILES,
    GitHubAPIClient,
    GitHubAPIError,
)
from .publication import (
    InMemoryPublicationState,
    PublicationRecord,
    SUMMARY_FINGERPRINT,
)

logger = logging.getLogger("repoguard.webhook.publisher")

DEFAULT_MAX_INLINE_COMMENTS = 3
DEFAULT_MIN_INLINE_CONFIDENCE = 0.80
_SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}


class PublicationPermanentError(RuntimeError):
    """发布阶段不可重试的本地错误（如最新 diff 非法/超限）。"""


def summary_marker(repo: str, pr_number: int) -> str:
    normalized_repo = normalize_repo_full_name(repo)
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        raise ValueError("pr_number must be a positive integer")
    return f"<!-- repoguard:summary repo={normalized_repo} pr={pr_number} -->"


def inline_marker(repo: str, pr_number: int, head_sha: str, fingerprint: str) -> str:
    normalized_repo = normalize_repo_full_name(repo)
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        raise ValueError("pr_number must be a positive integer")
    if not isinstance(head_sha, str) or not head_sha.strip():
        raise ValueError("head_sha must be a non-empty string")
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        raise ValueError("fingerprint must be a non-empty string")
    return (
        f"<!-- repoguard:inline repo={normalized_repo} pr={pr_number} "
        f"head={head_sha.strip().lower()} fp={fingerprint.strip()} -->"
    )


@dataclass(frozen=True)
class PublishResult:
    """一次发布尝试的结果；``status`` 为 ``published`` 或 ``superseded``。"""

    status: str
    reason: str | None = None
    summary_comment_id: int | None = None
    summary_action: str | None = None
    inline_comment_ids: tuple[int, ...] = ()
    fallback_fingerprints: tuple[str, ...] = ()
    skipped_fingerprints: tuple[str, ...] = ()


@dataclass(frozen=True)
class _InlineCandidate:
    fingerprint: str
    finding: Mapping[str, Any]
    path: str
    line: int
    severity: str
    confidence: float
    title: str
    rule_id: str
    suggestion: str


@dataclass(frozen=True)
class _FallbackItem:
    fingerprint: str
    candidate: _InlineCandidate | None = None
    reason: str | None = None


def _clean_text(value: Any, *, limit: int = 500) -> str:
    text = "" if value is None else str(value)
    text = "".join(ch if (ord(ch) >= 32 or ch in "\n\t") and ord(ch) != 127 else " " for ch in text)
    text = " ".join(text.split())
    text = text.replace("<!--", "&lt;!--")
    return text[:limit]


def _render_inline_body(
    *,
    marker: str,
    candidate: _InlineCandidate,
    repo: str,
    pr_number: int,
) -> str:
    title = _clean_text(candidate.title, limit=200) or candidate.rule_id
    suggestion = _clean_text(candidate.suggestion, limit=500)
    lines = [
        marker,
        f"**[{candidate.severity}] {title}**",
        "",
        f"- 规则: `{_clean_text(candidate.rule_id, limit=64)}`",
        f"- 置信度: {candidate.confidence:.2f}",
        f"- 位置: `{_clean_text(candidate.path, limit=300)}:{candidate.line}`",
    ]
    if suggestion:
        lines.append(f"- 建议: {suggestion}")
    lines.extend(
        [
            "",
            "_RepoGuard 已校验证据与变更行；完整证据与报告保存在部署端，本条评论不上传私有源码或完整 diff。_",
        ]
    )
    return "\n".join(lines)


def _render_summary_body(
    *,
    marker: str,
    report: Mapping[str, Any],
    repo: str,
    pr_number: int,
    head_sha: str,
    fallback_items: list[_FallbackItem],
) -> str:
    status = _clean_text(report.get("status") or "unknown", limit=32)
    degraded = bool(report.get("degraded", False))
    degrade_reason = report.get("degrade_reason")
    run_id = _clean_text(report.get("run_id") or "", limit=128)
    summary = report.get("summary")
    summary_map = summary if isinstance(summary, Mapping) else {}

    raw_counts = summary_map.get("counts_by_severity")
    counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0}
    if isinstance(raw_counts, Mapping):
        for severity in counts:
            value = raw_counts.get(severity, 0)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                counts[severity] = value

    top_findings = summary_map.get("top_findings")
    top_items: list[str] = []
    if isinstance(top_findings, (list, tuple)):
        for item in top_findings:
            if isinstance(item, str) and item.strip():
                top_items.append(_clean_text(item, limit=400))
            if len(top_items) >= 3:
                break

    lines = [
        marker,
        "## RepoGuard 审查摘要",
        "",
        f"- **运行状态**: `{status}` (degraded=`{'true' if degraded else 'false'}`)",
        f"- **仓库/PR**: `{repo}` #{pr_number}",
        f"- **Commit**: `{head_sha}`",
    ]
    if run_id:
        lines.append(f"- **Run ID**: `{run_id}`")
    if degraded and degrade_reason:
        lines.append(f"- **降级原因**: {_clean_text(degrade_reason, limit=400)}")

    lines.extend(
        [
            "",
            "### 严重级别统计",
            "",
            f"- CRITICAL: {counts['CRITICAL']}",
            f"- HIGH: {counts['HIGH']}",
            f"- MEDIUM: {counts['MEDIUM']}",
            f"- LOW: {counts['LOW']}",
            "",
            "### Top 3 发现摘要",
            "",
        ]
    )
    if top_items:
        for index, item in enumerate(top_items, start=1):
            lines.append(f"{index}. {item}")
    else:
        lines.append("无已校验发现。")

    if fallback_items:
        lines.extend(
            [
                "",
                "### 行内评论降级（GitHub 422，已合并到摘要）",
                "",
            ]
        )
        for item in fallback_items:
            if item.candidate is not None:
                candidate = item.candidate
                title = _clean_text(candidate.title, limit=200) or candidate.rule_id
                lines.append(
                    f"- **[{candidate.severity}] {title}** "
                    f"(`{_clean_text(candidate.rule_id, limit=64)}`, "
                    f"confidence {candidate.confidence:.2f}, "
                    f"`{_clean_text(candidate.path, limit=300)}:{candidate.line}`): "
                    "GitHub 拒绝了该行内位置，不再重试该位置。"
                )
            else:
                lines.append(
                    f"- fingerprint `{_clean_text(item.fingerprint, limit=64)}`: "
                    "GitHub 拒绝了该行内位置，已记录降级状态。"
                )

    lines.extend(
        [
            "",
            "### 说明",
            "",
            "- 完整 JSON/Markdown 报告与运行日志保存在 RepoGuard 部署端，可通过 API 或部署端报告目录查看。",
            "- 本评论仅包含统计与摘要，不上传私有源码、完整 diff 或仓库快照。",
            "- 同一 PR 重跑会通过隐藏 marker 更新本摘要评论，不会重复创建。",
        ]
    )
    return "\n".join(lines)


class GitHubPublisher:
    """将 ReviewReport 发布为 GitHub PR 摘要评论与受限行内评论。"""

    def __init__(
        self,
        *,
        api: GitHubAPIClient,
        state_store: Any | None = None,
        max_inline_comments: int = DEFAULT_MAX_INLINE_COMMENTS,
        min_inline_confidence: float = DEFAULT_MIN_INLINE_CONFIDENCE,
        max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES,
        max_files: int = DEFAULT_MAX_FILES,
        clock: Callable[[], float] = time.time,
        log: logging.Logger | None = None,
    ) -> None:
        if not isinstance(api, GitHubAPIClient):
            raise TypeError("api must be a GitHubAPIClient")
        if state_store is not None and not (
            hasattr(state_store, "get") and hasattr(state_store, "put")
        ):
            raise TypeError("state_store must provide get() and put()")
        if (
            isinstance(max_inline_comments, bool)
            or not isinstance(max_inline_comments, int)
            or max_inline_comments < 1
            or max_inline_comments > DEFAULT_MAX_INLINE_COMMENTS
        ):
            raise ValueError(
                f"max_inline_comments must be an integer between 1 and {DEFAULT_MAX_INLINE_COMMENTS}"
            )
        if (
            isinstance(min_inline_confidence, bool)
            or not isinstance(min_inline_confidence, (int, float))
            or not math.isfinite(float(min_inline_confidence))
            or not 0.0 <= float(min_inline_confidence) <= 1.0
        ):
            raise ValueError("min_inline_confidence must be a finite number in [0, 1]")
        if isinstance(max_diff_bytes, bool) or not isinstance(max_diff_bytes, int) or max_diff_bytes < 1:
            raise ValueError("max_diff_bytes must be a positive integer")
        if isinstance(max_files, bool) or not isinstance(max_files, int) or max_files < 1:
            raise ValueError("max_files must be a positive integer")
        self._api = api
        self._state = state_store if state_store is not None else InMemoryPublicationState(clock=clock)
        self._max_inline_comments = max_inline_comments
        self._min_inline_confidence = float(min_inline_confidence)
        self._max_diff_bytes = max_diff_bytes
        self._max_files = max_files
        self._clock = clock
        self._logger = log or logger

    # ------------------------------------------------------------------ 筛选
    def _select_inline_candidates(
        self,
        report: Mapping[str, Any],
        parsed_diff: ParsedDiff,
    ) -> list[_InlineCandidate]:
        added_by_path = parsed_diff.added_lines_by_path
        findings = report.get("findings")
        if not isinstance(findings, (list, tuple)):
            return []
        candidates: list[_InlineCandidate] = []
        seen: set[str] = set()
        for raw in findings:
            if not isinstance(raw, Mapping):
                continue
            severity = str(raw.get("severity") or "").strip().upper()
            if severity not in SEVERE_SEVERITIES:
                continue
            confidence = raw.get("confidence")
            if (
                isinstance(confidence, bool)
                or not isinstance(confidence, (int, float))
                or not math.isfinite(float(confidence))
                or float(confidence) < self._min_inline_confidence
            ):
                continue
            finding_status = raw.get("status")
            if finding_status is not None and finding_status != "open":
                continue
            path = raw.get("file_path")
            if not isinstance(path, str) or not path.strip():
                continue
            path = path.strip()
            line_start = raw.get("line_start")
            if isinstance(line_start, bool) or not isinstance(line_start, int) or line_start < 1:
                continue
            line_end = raw.get("line_end")
            if isinstance(line_end, bool) or not isinstance(line_end, int) or line_end < line_start:
                line_end = line_start
            added_lines = added_by_path.get(path) or frozenset()
            valid_lines = sorted(line for line in added_lines if line_start <= line <= line_end)
            if not valid_lines:
                continue
            fingerprint = finding_fingerprint(raw)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            candidates.append(
                _InlineCandidate(
                    fingerprint=fingerprint,
                    finding=dict(raw),
                    path=path,
                    line=valid_lines[0],
                    severity=severity,
                    confidence=float(confidence),
                    title=str(raw.get("title") or raw.get("rule_id") or ""),
                    rule_id=str(raw.get("rule_id") or ""),
                    suggestion=str(raw.get("suggestion") or ""),
                )
            )
        candidates.sort(
            key=lambda item: (
                _SEVERITY_ORDER.get(item.severity, 99),
                -item.confidence,
                item.path,
                item.line,
                item.fingerprint,
            )
        )
        return candidates[: self._max_inline_comments]

    # ------------------------------------------------------------------ 状态辅助
    def _state_get(
        self,
        repo: str,
        pr_number: int,
        kind: str,
        fingerprint: str,
    ) -> PublicationRecord | None:
        return self._state.get(repo, pr_number, kind, fingerprint)

    def _state_put(
        self,
        *,
        repo: str,
        pr_number: int,
        kind: str,
        fingerprint: str,
        marker: str,
        head_sha: str,
        comment_id: int | None,
        status: str,
        reason: str | None = None,
        run_id: str | None = None,
    ) -> PublicationRecord:
        return self._state.put(
            repo=repo,
            pr_number=pr_number,
            kind=kind,
            fingerprint=fingerprint,
            marker=marker,
            head_sha=head_sha,
            comment_id=comment_id,
            status=status,
            reason=reason,
            run_id=run_id,
        )

    # ------------------------------------------------------------------ 发布
    def publish(self, job: Any, report: Mapping[str, Any]) -> PublishResult:
        repo = normalize_repo_full_name(str(getattr(job, "repo", "")))
        pr_number = int(getattr(job, "pr_number"))
        head_sha = str(getattr(job, "head_sha")).strip().lower()
        installation_id = int(getattr(job, "installation_id"))
        run_id = report.get("run_id")
        run_id_text = str(run_id) if isinstance(run_id, str) and run_id.strip() else None
        if not head_sha:
            raise ValueError("job.head_sha must be a non-empty string")

        # 1) 发布前 HEAD 复核：不一致不发任何评论。
        current = self._api.get_pull_request(installation_id, repo, pr_number)
        if current.head_sha.lower() != head_sha:
            return PublishResult(status="superseded", reason="head_changed")

        # 2) 拉取最新 diff，校验行内位置仍属于当前新增行。
        diff_text = self._api.get_pull_request_diff(installation_id, repo, pr_number)
        try:
            parsed_diff = parse_unified_diff(
                diff_text,
                max_bytes=self._max_diff_bytes,
                max_files=self._max_files,
            )
        except (DiffParseError, DiffTooLargeError, DiffTooManyFilesError) as exc:
            raise PublicationPermanentError(f"diff_rejected:{type(exc).__name__}") from None

        # 3) 真正写入评论前再复核一次 HEAD，缩小并发推进造成的过期窗口。
        recheck = self._api.get_pull_request(installation_id, repo, pr_number)
        if recheck.head_sha.lower() != head_sha:
            return PublishResult(status="superseded", reason="head_changed")

        selected = self._select_inline_candidates(report, parsed_diff)
        issue_comments = self._api.list_issue_comments(installation_id, repo, pr_number)
        review_comments = self._api.list_review_comments(installation_id, repo, pr_number)
        existing_review_markers: dict[str, int] = {}
        for comment in review_comments:
            body = comment.get("body")
            comment_id = comment.get("id")
            if not isinstance(body, str) or not isinstance(comment_id, int):
                continue
            if "<!-- repoguard:inline " in body:
                existing_review_markers.setdefault(body, comment_id)

        inline_ids: list[int] = []
        fallback_items: list[_FallbackItem] = []
        fallback_by_fp: dict[str, _FallbackItem] = {}
        skipped: set[str] = set()

        # 4) 行内评论：按 head/fingerprint 去重，422 降级合并摘要。
        for candidate in selected:
            marker = inline_marker(repo, pr_number, head_sha, candidate.fingerprint)
            existing_state = self._state_get(repo, pr_number, "inline", candidate.fingerprint)
            if existing_state is not None and existing_state.head_sha == head_sha:
                if existing_state.status == "published":
                    skipped.add(candidate.fingerprint)
                    continue
                if existing_state.status == "fallback":
                    item = _FallbackItem(
                        fingerprint=candidate.fingerprint,
                        candidate=candidate,
                        reason=existing_state.reason,
                    )
                    fallback_items.append(item)
                    fallback_by_fp[candidate.fingerprint] = item
                    skipped.add(candidate.fingerprint)
                    continue

            existing_comment_id = None
            for body, comment_id in existing_review_markers.items():
                if marker in body:
                    existing_comment_id = comment_id
                    break
            if existing_comment_id is not None:
                self._state_put(
                    repo=repo,
                    pr_number=pr_number,
                    kind="inline",
                    fingerprint=candidate.fingerprint,
                    marker=marker,
                    head_sha=head_sha,
                    comment_id=existing_comment_id,
                    status="published",
                    run_id=run_id_text,
                )
                skipped.add(candidate.fingerprint)
                continue

            body = _render_inline_body(
                marker=marker,
                candidate=candidate,
                repo=repo,
                pr_number=pr_number,
            )
            try:
                comment_id = self._api.create_review_comment(
                    installation_id,
                    repo,
                    pr_number,
                    body=body,
                    commit_id=head_sha,
                    path=candidate.path,
                    line=candidate.line,
                    side="RIGHT",
                )
            except GitHubAPIError as exc:
                if exc.status_code == 422:
                    reason = exc.safe_summary()
                    self._state_put(
                        repo=repo,
                        pr_number=pr_number,
                        kind="inline",
                        fingerprint=candidate.fingerprint,
                        marker=marker,
                        head_sha=head_sha,
                        comment_id=None,
                        status="fallback",
                        reason=reason,
                        run_id=run_id_text,
                    )
                    item = _FallbackItem(
                        fingerprint=candidate.fingerprint,
                        candidate=candidate,
                        reason=reason,
                    )
                    fallback_items.append(item)
                    fallback_by_fp[candidate.fingerprint] = item
                    self._logger.warning(
                        "inline comment rejected: repo=%s pr=%s fingerprint=%s status=422",
                        repo,
                        pr_number,
                        candidate.fingerprint[:16],
                    )
                    continue
                try:
                    self._state_put(
                        repo=repo,
                        pr_number=pr_number,
                        kind="inline",
                        fingerprint=candidate.fingerprint,
                        marker=marker,
                        head_sha=head_sha,
                        comment_id=None,
                        status="failed",
                        reason=exc.safe_summary(),
                        run_id=run_id_text,
                    )
                except Exception:  # noqa: BLE001 - 不覆盖原始发布错误
                    pass
                raise

            self._state_put(
                repo=repo,
                pr_number=pr_number,
                kind="inline",
                fingerprint=candidate.fingerprint,
                marker=marker,
                head_sha=head_sha,
                comment_id=comment_id,
                status="published",
                run_id=run_id_text,
            )
            inline_ids.append(comment_id)

        # 补充历史 422 fallback（同一 head 重跑时摘要保持合并条目）。
        if hasattr(self._state, "list_for_pr"):
            for record in self._state.list_for_pr(repo, pr_number):
                if (
                    record.kind != "inline"
                    or record.head_sha != head_sha
                    or record.status != "fallback"
                    or record.fingerprint in fallback_by_fp
                ):
                    continue
                item = _FallbackItem(fingerprint=record.fingerprint, reason=record.reason)
                fallback_items.append(item)
                fallback_by_fp[record.fingerprint] = item

        # 5) 摘要评论 marker upsert（存在则更新，不存在则创建）。
        marker = summary_marker(repo, pr_number)
        existing_summary_id: int | None = None
        for comment in issue_comments:
            body = comment.get("body")
            comment_id = comment.get("id")
            if isinstance(body, str) and isinstance(comment_id, int) and marker in body:
                existing_summary_id = comment_id
                break
        summary_body = _render_summary_body(
            marker=marker,
            report=report,
            repo=repo,
            pr_number=pr_number,
            head_sha=head_sha,
            fallback_items=fallback_items,
        )
        try:
            if existing_summary_id is not None:
                summary_id = self._api.update_issue_comment(
                    installation_id,
                    repo,
                    existing_summary_id,
                    summary_body,
                )
                summary_action = "updated"
            else:
                summary_id = self._api.create_issue_comment(
                    installation_id,
                    repo,
                    pr_number,
                    summary_body,
                )
                summary_action = "created"
        except GitHubAPIError as exc:
            try:
                self._state_put(
                    repo=repo,
                    pr_number=pr_number,
                    kind="summary",
                    fingerprint=SUMMARY_FINGERPRINT,
                    marker=marker,
                    head_sha=head_sha,
                    comment_id=existing_summary_id,
                    status="failed",
                    reason=exc.safe_summary(),
                    run_id=run_id_text,
                )
            except Exception:  # noqa: BLE001 - 不覆盖原始发布错误
                pass
            raise

        self._state_put(
            repo=repo,
            pr_number=pr_number,
            kind="summary",
            fingerprint=SUMMARY_FINGERPRINT,
            marker=marker,
            head_sha=head_sha,
            comment_id=summary_id,
            status="published",
            run_id=run_id_text,
        )
        fallback_fps = tuple(item.fingerprint for item in fallback_items)
        return PublishResult(
            status="published",
            reason="inline_422_fallback" if fallback_fps else None,
            summary_comment_id=summary_id,
            summary_action=summary_action,
            inline_comment_ids=tuple(inline_ids),
            fallback_fingerprints=fallback_fps,
            skipped_fingerprints=tuple(sorted(skipped)),
        )


__all__ = [
    "DEFAULT_MAX_INLINE_COMMENTS",
    "DEFAULT_MIN_INLINE_CONFIDENCE",
    "GitHubPublisher",
    "PublicationPermanentError",
    "PublishResult",
    "inline_marker",
    "summary_marker",
]
