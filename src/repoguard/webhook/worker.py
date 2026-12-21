"""T5-3 Worker：从 SQLite jobs 队列领取任务、拉取 PR diff、审查并保存报告。

Worker 可作为独立进程运行（``repoguard worker``），与 API 共享同一个 SQLite
数据库与 GitHub App 配置。安全约束：
- 拉取 diff 前先查询 PR 当前 head，与任务 ``head_sha`` 不一致即标记 superseded；
- diff 在隔离临时 workspace 中重建并交给只读工具，不执行仓库代码；
- 日志与 ``jobs.last_error`` 只记录安全的错误摘要，不记录 token、diff 或源码。
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from ..agents import run_agent_review
from ..ingest.diff_parser import (
    DiffParseError,
    DiffTooLargeError,
    DiffTooManyFilesError,
    parse_unified_diff,
)
from ..ingest.guards import DEFAULT_MAX_DIFF_BYTES, DEFAULT_MAX_FILES
from .github import GitHubAppAuthError
from .github_api import GitHubAPIClient, GitHubAPIError
from .jobs import JobRecord
from .publisher import PublicationPermanentError

logger = logging.getLogger("repoguard.webhook.worker")


class JobPermanentError(RuntimeError):
    """不需要重试的任务级错误（如远端 diff 非法/超限或为空）。"""


@dataclass(frozen=True)
class WorkerResult:
    job_id: int
    status: str
    run_id: str | None = None
    error: str | None = None
    publication: Any | None = None


def _safe_log(value: object, limit: int = 160) -> str:
    text = "" if value is None else str(value)
    cleaned = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127)
    return cleaned[:limit]


class ReviewWorker:
    """单任务领取-执行循环；依赖可注入以便离线测试。"""

    def __init__(
        self,
        *,
        queue: Any,
        api: GitHubAPIClient,
        review_store: Any,
        backend_factory: Callable[[], Any],
        publisher: Any | None = None,
        max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES,
        max_files: int = DEFAULT_MAX_FILES,
        worker_id: str | None = None,
        clock: Callable[[], float] = time.time,
        log: logging.Logger | None = None,
    ) -> None:
        if queue is None or not hasattr(queue, "claim"):
            raise TypeError("queue must provide claim()")
        if not isinstance(api, GitHubAPIClient):
            raise TypeError("api must be a GitHubAPIClient")
        if review_store is None or not hasattr(review_store, "put"):
            raise TypeError("review_store must provide put()")
        if not callable(backend_factory):
            raise TypeError("backend_factory must be callable")
        if isinstance(max_diff_bytes, bool) or not isinstance(max_diff_bytes, int) or max_diff_bytes < 1:
            raise ValueError("max_diff_bytes must be a positive integer")
        if isinstance(max_files, bool) or not isinstance(max_files, int) or max_files < 1:
            raise ValueError("max_files must be a positive integer")
        self._queue = queue
        self._api = api
        self._review_store = review_store
        self._backend_factory = backend_factory
        self._publisher = publisher
        self._max_diff_bytes = max_diff_bytes
        self._max_files = max_files
        self._worker_id = worker_id or f"worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._clock = clock
        self._logger = log or logger

    def _execute(self, job: JobRecord) -> WorkerResult:
        pr = self._api.get_pull_request(job.installation_id, job.repo, job.pr_number)
        if pr.head_sha != job.head_sha:
            self._queue.mark_superseded(job.id, "head_changed", now=self._clock())
            return WorkerResult(
                job_id=job.id,
                status="superseded",
                error="head_changed",
                publication=None,
            )

        diff_text = self._api.get_pull_request_diff(
            job.installation_id, job.repo, job.pr_number
        )
        if not diff_text.strip():
            raise JobPermanentError("empty_diff")
        try:
            parsed_diff = parse_unified_diff(
                diff_text,
                max_bytes=self._max_diff_bytes,
                max_files=self._max_files,
            )
        except (DiffParseError, DiffTooLargeError, DiffTooManyFilesError) as exc:
            raise JobPermanentError(f"diff_rejected:{type(exc).__name__}") from None

        backend: Any | None = None
        try:
            backend = self._backend_factory()
            review = run_agent_review(
                parsed_diff,
                backend=backend,
                repo=job.repo,
                base_sha=job.base_sha,
                head_sha=job.head_sha,
            )
            report = review.report
        finally:
            if backend is not None and hasattr(backend, "close"):
                try:
                    backend.close()
                except Exception:  # noqa: BLE001 - 关闭失败不覆盖主结果
                    pass

        diff_hash = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
        run_id = self._review_store.put(
            report,
            diff_hash=diff_hash,
            pr_number=job.pr_number,
        )

        publication = None
        if self._publisher is not None:
            publication = self._publisher.publish(job, report)
            if getattr(publication, "status", None) == "superseded":
                reason = getattr(publication, "reason", None) or "head_changed"
                self._queue.mark_superseded(
                    job.id,
                    reason,
                    run_id=run_id,
                    now=self._clock(),
                )
                return WorkerResult(
                    job_id=job.id,
                    status="superseded",
                    run_id=run_id,
                    error=reason,
                    publication=publication,
                )

        self._queue.complete(job.id, run_id=run_id, now=self._clock())
        return WorkerResult(
            job_id=job.id,
            status="succeeded",
            run_id=run_id,
            publication=publication,
        )

    def _handle_failure(self, job: JobRecord, exc: Exception) -> WorkerResult:
        if isinstance(exc, (JobPermanentError, PublicationPermanentError)):
            error = str(exc)
            record = self._queue.mark_failed(job.id, error, now=self._clock())
        elif isinstance(exc, GitHubAPIError):
            error = exc.safe_summary()
            if exc.retryable:
                record = self._queue.requeue_or_fail(job.id, error, now=self._clock())
            else:
                record = self._queue.mark_failed(job.id, error, now=self._clock())
        elif isinstance(exc, GitHubAppAuthError):
            error = "github_auth_error"
            record = self._queue.requeue_or_fail(job.id, error, now=self._clock())
        else:
            error = f"worker_error:{type(exc).__name__}"
            record = self._queue.requeue_or_fail(job.id, error, now=self._clock())
        status = record.status if record is not None else "failed"
        self._logger.warning(
            "github job failed: job=%s repo=%s pr=%s status=%s error=%s",
            job.id,
            _safe_log(job.repo),
            job.pr_number,
            status,
            _safe_log(error),
        )
        return WorkerResult(job_id=job.id, status=status, error=error)

    def run_once(self) -> WorkerResult | None:
        """领取并处理一个任务；没有可领取任务时返回 ``None``。"""
        job = self._queue.claim(self._worker_id, now=self._clock())
        if job is None:
            return None
        self._logger.info(
            "github job claimed: job=%s repo=%s pr=%s head=%s attempt=%s",
            job.id,
            _safe_log(job.repo),
            job.pr_number,
            _safe_log(job.head_sha),
            job.attempts,
        )
        try:
            result = self._execute(job)
        except Exception as exc:  # noqa: BLE001 - 统一记录失败并有限重试
            return self._handle_failure(job, exc)
        self._logger.info(
            "github job finished: job=%s repo=%s pr=%s status=%s run_id=%s",
            job.id,
            _safe_log(job.repo),
            job.pr_number,
            result.status,
            _safe_log(result.run_id),
        )
        return result

    def run_forever(
        self,
        *,
        poll_interval_s: float = 5.0,
        stop_event: threading.Event | None = None,
    ) -> None:
        """轮询任务直到收到停止信号（CLI/独立进程使用）。"""
        if poll_interval_s <= 0:
            raise ValueError("poll_interval_s must be positive")
        event = stop_event or threading.Event()
        while not event.is_set():
            result = self.run_once()
            if result is None:
                if stop_event is not None:
                    if event.wait(poll_interval_s):
                        break
                else:
                    time.sleep(poll_interval_s)


__all__ = [
    "JobPermanentError",
    "ReviewWorker",
    "WorkerResult",
]
