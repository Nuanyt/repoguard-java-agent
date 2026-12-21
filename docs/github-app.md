# GitHub App 与 Webhook 配置（V1 / T5-1～T5-5，v0.2.0）

RepoGuard 通过 GitHub App 接收 PR Webhook，并使用 installation token 访问被允许的仓库。当前代码实现了 GitHub App 认证、仓库 allowlist、Webhook 安全入口、SQLite 持久化任务队列/Worker、PR 摘要/行内评论发布器与评论指令反馈入口（使用 Docker Compose/tunnel/VPS 部署与 CI/live eval 见 [`docs/deployment.md`](deployment.md)，发布与 Gate G5 核对见 [`docs/release-v0.2.0.md`](release-v0.2.0.md)）；**真实 GitHub App 的注册、测试仓库安装与在线评论发布需要在你的 GitHub 账号中完成**，本仓库不包含任何真实私钥、Webhook secret 或安装 token。

## 1. 最小权限清单

创建 GitHub App 时只勾选以下权限：

| 权限 | 级别 | 用途 |
| --- | --- | --- |
| `metadata: read` | Read-only | GitHub App 强制要求的最小元数据权限 |
| `contents: read` | Read-only | 读取 PR diff、变更文件与只读工具需要的代码上下文 |
| `pull_requests: write` | Read & write | 发布 PR 摘要评论与行内 review comment |
| `issues: read` | Read-only | 订阅 `issue_comment` 事件，接收 PR 评论指令反馈（T5-5） |

- 不申请 `issues: write`：PR 摘要评论与行内评论均由 `pull_requests: write` 覆盖，反馈入口只读取评论事件。
- 不申请 `contents: write`：RepoGuard 不修改仓库代码，也不自动修复。
- Webhook 事件订阅 **Pull request** 与 **Issue comment**（只处理 PR 上的 `created` 评论指令）。

代码中的权限常量位于 `src/repoguard/webhook/github.py` 的 `GITHUB_APP_PERMISSIONS`，单测 `tests/unit/test_github_app_t5.py` 会校验权限清单与 README 一致。

## 2. 创建 App 与安装到测试仓库

1. 打开 GitHub `Settings → Developer settings → GitHub Apps → New GitHub App`。
2. 填写名称、Homepage URL；Webhook URL 填写本服务地址（本地演示可用 tunnel，例如 `https://<your-tunnel>/webhooks/github`）。
3. Webhook secret 填一个高熵随机值（与 `REPOGUARD_GITHUB_WEBHOOK_SECRET` 一致），不要写进仓库。
4. 按上表设置 Repository permissions；Subscribe to events 勾选 `Pull request` 和 `Issue comment`。
5. 创建后点击 `Generate a private key`，把下载的 `.pem` 放到仓库**之外**（例如 `~/.secrets/repoguard-github-app.pem` 或容器 secret 挂载路径），并限制文件权限（Unix 上 `chmod 600`）。仓库 `.gitignore` 已忽略 `*.pem`、`*.key`、`.secrets/`，`.dockerignore` 也排除了这些文件。
6. 在 App 页面点击 `Install App`，只安装到用于验证的测试仓库。

## 3. 环境变量

复制 `.env.example` 后填写（不要提交真实 `.env`）：

```bash
REPOGUARD_GITHUB_APP_ID=123456
REPOGUARD_GITHUB_PRIVATE_KEY_PATH=/run/secrets/repoguard-github-app.pem
REPOGUARD_GITHUB_WEBHOOK_SECRET=replace-with-a-long-random-secret
REPOGUARD_GITHUB_ALLOWED_REPOS=your-org/your-test-repo
REPOGUARD_GITHUB_WEBHOOK_MAX_BYTES=5242880
REPOGUARD_GITHUB_API_BASE_URL=https://api.github.com
REPOGUARD_GITHUB_HTTP_TIMEOUT_S=10
REPOGUARD_GITHUB_SKIP_DRAFT=true
REPOGUARD_GITHUB_PIPELINE_CONFIG_HASH=mvp-v1
REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S=5
REPOGUARD_GITHUB_JOB_LEASE_S=300
REPOGUARD_GITHUB_JOB_MAX_ATTEMPTS=3
REPOGUARD_GITHUB_JOB_RETRY_BASE_S=5
```

- `REPOGUARD_GITHUB_ALLOWED_REPOS` 是精确的 `owner/repo` 逗号分隔 allowlist，大小写不敏感；**为空时拒绝所有仓库**（fail closed）。
- `REPOGUARD_GITHUB_SKIP_DRAFT=true` 时跳过 `draft=true` 的 PR；可用 `false` 关闭跳过逻辑。
- Webhook secret 未配置时 `POST /webhooks/github` 返回 `503 WEBHOOK_NOT_CONFIGURED`，不会接受任何请求。
- `REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S` 为 Worker 空闲轮询间隔（秒）；`REPOGUARD_GITHUB_JOB_LEASE_S` 为运行中任务的租约超时（秒）；`REPOGUARD_GITHUB_JOB_MAX_ATTEMPTS` 为任务最大尝试次数（默认 3）；`REPOGUARD_GITHUB_JOB_RETRY_BASE_S` 为可重试失败后的指数退避基数（秒）。

## 4. 认证与 token 安全

- App JWT：RS256，`iss=App ID`，`iat=now-60s`（容忍时钟偏差），`exp=now+540s`（GitHub 要求不超过 10 分钟）。
- Installation token：调用 `POST /app/installations/{installation_id}/access_tokens` 获取，进程内按 installation ID 缓存；到期前 60 秒（安全边距）自动刷新。
- 私钥只从本地文件读取到内存用于签名；token 只存在内存缓存，不写入 SQLite、日志、报告或 HTTP 响应。
- 认证失败错误只包含 HTTP 状态码等通用信息，不回显 GitHub 响应体、JWT、token 或私钥内容。
- `/health` 不返回任何密钥/token 值。

## 5. Webhook 安全入口

`POST /webhooks/github` 按以下顺序处理（默认请求体上限 5 MiB）：

1. 读取原始请求体并强制大小上限（先检查 `Content-Length`，再流式累计；超限返回 `413 WEBHOOK_TOO_LARGE`）。
2. 用原始字节校验 `X-Hub-Signature-256`：要求 `sha256=` 前缀，HMAC-SHA256，使用 `hmac.compare_digest` 常量时间比较；缺失或错误返回 `401 INVALID_SIGNATURE`。
3. **验签通过后才解析 JSON**（非法 JSON 返回 `400 INVALID_PAYLOAD`）。
4. 校验 `X-GitHub-Event` 与 `action`：`pull_request` 仅处理 `opened`、`synchronize`、`reopened`、`ready_for_review`；`issue_comment` 仅处理 PR issue 上的 `created`（评论指令反馈，见第 8 节）；其他事件/动作记录日志后返回 `204`；草稿 PR（默认配置）同样忽略并返回 `204`。
5. 校验仓库在 allowlist 中；不在 allowlist 记录日志后返回 `204`（空 allowlist 拒绝所有）。
6. 以签名保护的 payload 生成幂等键 `sha256(repo|pr_number|head_sha|pipeline_config_hash)`，并在同一个 SQLite `BEGIN IMMEDIATE` 事务中写入 `webhook_deliveries` 与 `jobs`；重复 delivery/同一幂等键返回 `200` 且不产生重复任务；新任务返回 `202`。
7. Handler 不调用 LLM、不拉取仓库、不阻塞等待审查；异步审查由独立 Worker 进程（`repoguard worker`）从 `jobs` 表领取执行。

`X-GitHub-Delivery` 在需要入队/去重时校验：缺失或格式非法返回 `400`（不支持的 event/action 或不在 allowlist 的仓库仍按上面的规则返回 `204`）。`/webhooks/github` 使用 Webhook 签名鉴权，不要求 `X-API-Key`，而 `/review` 系列接口仍按原有 API Key 规则鉴权。

| 场景 | HTTP 状态码 | 错误码/响应 |
| --- | --- | --- |
| 未配置 `REPOGUARD_GITHUB_WEBHOOK_SECRET` | `503` | `WEBHOOK_NOT_CONFIGURED` |
| 请求体超过 `REPOGUARD_GITHUB_WEBHOOK_MAX_BYTES` | `413` | `WEBHOOK_TOO_LARGE` |
| 缺少/错误/格式非法 `X-Hub-Signature-256`（先于 JSON 解析） | `401` | `INVALID_SIGNATURE` |
| 验签通过但 JSON/payload 非法、缺少 event/action/delivery | `400` | `INVALID_PAYLOAD` / `MISSING_EVENT` / `MISSING_DELIVERY` / `INVALID_DELIVERY` |
| 不支持的事件/action、草稿 PR、仓库不在 allowlist | `204` | 空响应体，仅记录日志元数据 |
| 新任务 | `202` | `{"status":"accepted", ...}` |
| 重复 delivery 或同一 `repo+PR+head_sha+config_hash` | `200` | `{"status":"duplicate", ...}`，不重复记录 |

本地已用真实 `uvicorn` + `curl` 覆盖合法（202）、重放（200 duplicate）、篡改（401）、缺签名头（401）、超大（413）、不支持事件（204）与不同 head SHA 新提交（202），并验证服务日志不含 secret、签名或请求体正文。

### 本地 curl 验证

```bash
# 准备测试载荷并独立计算 HMAC-SHA256 签名
export REPOGUARD_GITHUB_WEBHOOK_SECRET=local-test-webhook-secret
BODY='{"action":"opened","number":7,"pull_request":{"number":7,"draft":false,"head":{"sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},"base":{"sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}},"repository":{"full_name":"octo-org/shop"},"installation":{"id":99},"sender":{"login":"alice"}}'
SIG="sha256=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$REPOGUARD_GITHUB_WEBHOOK_SECRET" -hex | awk '{print $NF}')"

# 合法请求 -> 202（重复发送同一 delivery 返回 200 duplicate）
curl -i -X POST http://127.0.0.1:8000/webhooks/github \
  -H 'Content-Type: application/json' \
  -H 'X-GitHub-Event: pull_request' \
  -H 'X-GitHub-Delivery: local-demo-1' \
  -H "X-Hub-Signature-256: $SIG" \
  --data-raw "$BODY"

# 篡改 body 但复用旧签名 -> 401
curl -i -X POST http://127.0.0.1:8000/webhooks/github \
  -H 'Content-Type: application/json' -H 'X-GitHub-Event: pull_request' \
  -H 'X-GitHub-Delivery: local-demo-2' -H "X-Hub-Signature-256: $SIG" \
  --data-raw "${BODY/alice/mallory}"

# 缺少签名头 -> 401
curl -i -X POST http://127.0.0.1:8000/webhooks/github \
  -H 'Content-Type: application/json' -H 'X-GitHub-Event: pull_request' \
  -H 'X-GitHub-Delivery: local-demo-3' --data-raw "$BODY"
```

## 6. 持久化任务队列与 Worker（T5-3）

- 存储：`jobs` 表（schema `user_version=5`）保存 `delivery_id`（唯一）、`idempotency_key`（唯一）、`repo`、`pr_number`、`head_sha`、`base_sha`、`action`、`installation_id`、`status`（`queued/running/succeeded/failed/superseded`）、`attempts`、`available_at`、`locked_at`、`locked_by`、`last_error`、`run_id` 与时间戳；不保存 diff 或源码。
- 入队幂等：Webhook 的 `webhook_deliveries` 与 `jobs` 在同一事务写入，重复 delivery 或同 `repo+pr+head_sha+config_hash` 重放（即使换了 delivery ID）不会产生重复任务。
- 原子领取：SQLite `BEGIN IMMEDIATE` 事务内先回收过期租约，再用 `status='queued' AND available_at <= now AND attempts < max_attempts` 选取最旧任务，写入 `running`、`attempts+1`、`locked_at`/`locked_by`；并发 Worker 不会重复领取（单测用 4 线程领取 10 个任务验证）。
- 超时回收与有限重试：运行中任务超过 `REPOGUARD_GITHUB_JOB_LEASE_S` 未完成会在下次领取时被回收；`attempts >= max_attempts`（默认 3）直接标记 `failed` 并记录安全 `last_error`；可重试失败重新排队并按 `retry_base_delay_s * 2^(attempts-1)` 延迟。Worker 重启后可直接从 SQLite 恢复 `queued` 任务。
- 执行流程：先 `GET /repos/{owner}/{repo}/pulls/{number}` 核对 PR 当前 `head_sha`，与任务不一致立即标记 `superseded`（不拉 diff、不审查）；否则拉取 PR diff、解析并在隔离临时 workspace 内执行只读审查链路，报告与 `diff_hash`/`pr_number` 写入 `review_runs`。不执行候选仓库代码、不自动修复。
- GitHub API 退避：429、带 rate-limit 标记的 403、5xx 与网络错误按 `Retry-After`（数字或 HTTP-date）优先，其次 `X-RateLimit-Reset`，否则指数退避；重试有上限，错误只暴露 `safe_summary()`（不含 token、响应体或仓库内容）。非 rate-limit 的 403/404/422 与非法 diff 视为永久失败。

启动方式（需要先配置好 GitHub App 环境变量）：

```bash
# 常驻轮询（推荐与 API 作为同容器不同进程运行）
repoguard worker

# 只领取一个任务后退出（无任务时输出 processed=false）
repoguard worker --once --worker-id local-worker-1
```

## 7. 评论发布器（T5-4）

Worker 在报告持久化后调用 `GitHubPublisher` 发布 PR 评论：

- **HEAD 过期保护**：发布前查询 PR 当前 HEAD，与任务 `head_sha` 不一致则丢弃本次结果（Worker 标记 `superseded`）；拉取最新 diff 后、真正写入评论前还会再复核一次 HEAD。HEAD 不一致时摘要更新同样不会执行，不发任何评论。
- **摘要评论 upsert**：PR issue comment 隐藏 marker 为 `<!-- repoguard:summary repo=<owner/repo> pr=<number> -->`；先读取 issue comments 按 marker 查找，存在则 `PATCH` 更新、不存在则 `POST` 创建。正文包含运行状态（`completed/degraded/failed` 与 `degraded` 标记及降级原因）、严重级别统计、Top 3 摘要、行内 422 降级合并条目，以及“完整报告/日志保存在部署端、不上传私有源码或完整 diff”的说明。
- **行内评论筛选**：只从报告中筛选 `severity ∈ {CRITICAL, HIGH}` 且 `confidence >= 0.80`、`status=open` 的 finding，按严重级别与置信度排序，最多 3 条；评论位置必须命中**最新 PR diff** 的新增行，取 finding 行区间内最小的新增行号，使用 `side=RIGHT`、`line=<新文件行号>`、`commit_id=<job head_sha>`。未命中新增行、路径不在 diff 或重复 fingerprint 的 finding 不会发行内评论。
- **422 降级**：GitHub 对不可评论位置返回 422 时不再重试该位置，记录 `fallback` 状态，并把该 finding 合并进摘要评论的“行内评论降级（GitHub 422，已合并到摘要）”小节；同一 head 后续重跑不会再次尝试该位置。
- **幂等去重**：行内评论正文包含隐藏 marker `<!-- repoguard:inline repo=... pr=... head=... fp=<fingerprint> -->`；SQLite `publication_comments` 表记录摘要/行内评论的 marker、`comment_id`、`head_sha` 与 `status`（`published/fallback/failed`）。同一 `head_sha`/fingerprint 重跑时已发布的跳过（同时用评论内 marker 兜底扫描），摘要评论只更新不新增；已有行内评论不会被重复创建。
- **失败与重试**：429/403 rate-limit/5xx 耗尽后记录 `failed` 状态并抛出可重试错误，Worker 按任务最大尝试次数重试（无死循环）；下次重试会继续未完成的发布且不会重复已发布的评论。非 rate-limit 的 403/404 属于永久失败，Worker 标记任务 `failed`。错误与状态表只保存安全摘要，不保存 token、响应体、评论正文或源码。

发布器不新增 GitHub App 权限：PR 摘要 issue comment 与行内 review comment 均由已申请的 `pull_requests: write` 覆盖；仍不申请 `issues: write` 或 `contents: write`。

## 8. 评论指令反馈与规则统计（T5-5）

反馈入口只记录人工判断用于统计，**不会自动禁用、降权或修改任何规则**。

### 8.1 验签 PR 评论指令

只处理 `issue_comment` 事件中满足以下条件的评论，否则记录元数据日志并返回 `204` 且不写入：

1. `action == "created"`，且 `issue.pull_request` 存在（普通 issue 评论忽略）；
2. 仓库在 allowlist 中，`X-GitHub-Delivery` 合法（缺失/非法返回 `400`）；
3. 评论者 `author_association` 属于 `OWNER` / `MEMBER` / `COLLABORATOR`（外部用户、`CONTRIBUTOR`、`NONE` 等一律忽略）；
4. 评论首行是以下指令之一：
   - `/rg accept <finding_id|fingerprint> [note]`
   - `/rg false-positive <finding_id|fingerprint> [note]`（兼容 `false_positive` / `fp`）
   - `/rg ignore <finding_id|fingerprint> [note]`
   
   target 可以是当前 PR 最新 run 的 finding 数字 ID（可带 `#`），或 8–64 位十六进制 fingerprint（可带 `sha256:` / `fp:` / `fingerprint:` 前缀，允许唯一前缀匹配）；
5. 目标 finding 必须属于该 `repo + pr_number` **最新一次 run**；找不到或不唯一时忽略。

通过后以 `external_id = "<repo>|<pr>|comment:<comment_id>"` 幂等写入 `feedback` 与 `feedback_receipts`（同事务）：新反馈返回 `202 {"status":"accepted", ...}`，同一评论重放返回 `200 {"status":"duplicate", ...}` 且只记录一次。日志与响应不包含评论正文、note 或签名。

### 8.2 鉴权 API 与 CLI 统计

- `REPOGUARD_API_KEY` 必须配置，否则反馈接口一律 `401`（即使绑定 localhost）。
- `POST /feedback`（`X-API-Key`）请求体：`{"action":"accepted|false_positive|ignored","finding_id":<int>,"repo":"owner/repo","pr_number":<int>,"actor":"...","comment":"可选"}`；`extra="forbid"`，同样校验 finding 属于该 repo/PR 最新 run（否则 `404 FINDING_NOT_FOUND`），新记录返回 `201`。
- `GET /feedback/stats`（`X-API-Key`）：返回 `feedback-report-0.1` JSON，按规则输出 `total / accepted / false_positive / ignored / accepted_rate / false_positive_rate / distinct_findings`，`auto_rule_changes` 恒为 `false`。
- 内存 store 不持久化反馈，返回 `503 FEEDBACK_STORE_UNAVAILABLE`。
- CLI：

```bash
repoguard feedback stats --db .repoguard/repoguard.db --format md
repoguard feedback stats --db .repoguard/repoguard.db --format json --output .repoguard/reports/feedback.json
```

- 存储：`feedback_receipts`（schema `user_version=5`）只保存 `source`（`github_comment`/`api`）、`external_id`（唯一）、`feedback_id`、`repo`、`pr_number`、`created_at`，不保存评论正文、diff 或源码。
- 安全约束：伪造签名在 JSON 解析前返回 `401`；外部用户/未知指令/错误归属不写入；反馈只进入统计报告，任何规则阈值或启停调整都需人工评审后按代码变更流程处理。
