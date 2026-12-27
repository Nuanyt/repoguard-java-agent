-- RepoGuard SQLite schema (T4-3)
-- 约定：只保存 ReviewReport 元数据、finding 证据片段与指标；不保存完整 diff 或源码快照。

CREATE TABLE IF NOT EXISTS review_runs (
    id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL DEFAULT '0.1',
    repo TEXT NOT NULL,
    pr_number INTEGER,
    base_sha TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'degraded', 'failed')),
    degraded INTEGER NOT NULL CHECK (degraded IN (0, 1)),
    degrade_reason TEXT,
    model TEXT NOT NULL,
    model_provider TEXT,
    model_name TEXT,
    prompt_hash TEXT NOT NULL,
    dataset_version TEXT,
    latency_ms INTEGER,
    token_in INTEGER,
    token_out INTEGER,
    cost_cny REAL,
    diff_hash TEXT,
    summary_json TEXT,
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_review_runs_created_at
    ON review_runs (created_at);
CREATE INDEX IF NOT EXISTS idx_review_runs_repo
    ON review_runs (repo);
CREATE INDEX IF NOT EXISTS idx_review_runs_diff_hash
    ON review_runs (diff_hash);

CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES review_runs (id) ON DELETE CASCADE,
    finding_index INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    category TEXT,
    severity TEXT NOT NULL,
    file_path TEXT NOT NULL,
    line_start INTEGER,
    line_end INTEGER,
    title TEXT,
    evidence TEXT,
    evidence_refs_json TEXT,
    suggestion TEXT,
    confidence REAL,
    source TEXT,
    status TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (run_id, finding_index)
);

CREATE INDEX IF NOT EXISTS idx_findings_run_id
    ON findings (run_id);
CREATE INDEX IF NOT EXISTS idx_findings_fingerprint
    ON findings (fingerprint);
CREATE INDEX IF NOT EXISTS idx_findings_rule_id
    ON findings (rule_id);

CREATE TABLE IF NOT EXISTS metrics (
    run_id TEXT PRIMARY KEY REFERENCES review_runs (id) ON DELETE CASCADE,
    latency_ms INTEGER,
    candidates INTEGER,
    dropped_by_verifier INTEGER,
    llm_calls INTEGER,
    token_in INTEGER,
    token_out INTEGER,
    cost_cny REAL,
    schema_failures INTEGER
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    finding_id INTEGER REFERENCES findings (id) ON DELETE SET NULL,
    run_id TEXT REFERENCES review_runs (id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('accepted', 'false_positive', 'ignored')),
    actor TEXT,
    comment TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_finding_id
    ON feedback (finding_id);
CREATE INDEX IF NOT EXISTS idx_feedback_run_id
    ON feedback (run_id);

-- T5-2 Webhook 安全入口的 delivery 幂等记录；不保存 webhook 原始正文。
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
    repo TEXT NOT NULL,
    pr_number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    action TEXT NOT NULL,
    installation_id INTEGER NOT NULL,
    sender_login TEXT,
    received_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_repo
    ON webhook_deliveries (repo);


-- T5-3 持久化任务队列：webhook 验签通过后异步入队；不保存 diff 或源码正文。
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
    repo TEXT NOT NULL,
    pr_number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    action TEXT NOT NULL,
    installation_id INTEGER NOT NULL,
    sender_login TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'superseded')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TEXT NOT NULL,
    locked_at TEXT,
    locked_by TEXT,
    last_error TEXT,
    run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_claim
    ON jobs (status, available_at, id);
CREATE INDEX IF NOT EXISTS idx_jobs_repo_pr
    ON jobs (repo, pr_number);

-- T5-4 评论发布幂等状态：记录摘要评论 ID 与按 head/fingerprint 去重的行内评论状态；
-- 只保存 marker 与评论 ID/状态，不保存评论正文、diff 或源码。
CREATE TABLE IF NOT EXISTS publication_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    pr_number INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('summary', 'inline')),
    fingerprint TEXT NOT NULL,
    marker TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    comment_id INTEGER,
    status TEXT NOT NULL CHECK (status IN ('published', 'fallback', 'failed')),
    reason TEXT,
    run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (repo, pr_number, kind, fingerprint)
);

CREATE INDEX IF NOT EXISTS idx_publication_comments_repo_pr
    ON publication_comments (repo, pr_number);

-- T5-5 反馈指令幂等记录：同一验签评论只记录一次反馈；不保存评论正文或源码。
CREATE TABLE IF NOT EXISTS feedback_receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL CHECK (source IN ('github_comment', 'api')),
    external_id TEXT NOT NULL,
    feedback_id INTEGER NOT NULL REFERENCES feedback (id) ON DELETE CASCADE,
    repo TEXT,
    pr_number INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE (source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_feedback_receipts_feedback_id
    ON feedback_receipts (feedback_id);

-- P1 统一扫描运行元数据：只存状态、来源摘要与报告 ID；不保存源码、diff 或临时快照。
CREATE TABLE IF NOT EXISTS scan_runs (
    scan_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    scope TEXT NOT NULL,
    revision TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'preparing', 'indexing', 'scanning', 'verifying',
        'completed', 'cancelled', 'degraded', 'failed'
    )),
    mode TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    report_id TEXT,
    summary_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_scan_runs_created_at
    ON scan_runs (created_at);
CREATE INDEX IF NOT EXISTS idx_scan_runs_status
    ON scan_runs (status);

PRAGMA user_version = 6;
