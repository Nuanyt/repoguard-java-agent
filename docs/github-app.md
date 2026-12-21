# GitHub App 与 Webhook 配置（V1 / T5-1、T5-2）

RepoGuard 通过 GitHub App 接收 PR Webhook，并使用 installation token 访问被允许的仓库。当前代码实现了 GitHub App 认证、仓库 allowlist 与 Webhook 安全入口；**真实 GitHub App 的注册与测试仓库安装需要在你的 GitHub 账号中完成**，本仓库不包含任何真实私钥、Webhook secret 或安装 token。

## 1. 最小权限清单

创建 GitHub App 时只勾选以下权限：

| 权限 | 级别 | 用途 |
| --- | --- | --- |
| `metadata: read` | Read-only | GitHub App 强制要求的最小元数据权限 |
| `contents: read` | Read-only | 读取 PR diff、变更文件与只读工具需要的代码上下文 |
| `pull_requests: write` | Read & write | 发布 PR 摘要评论与行内 review comment |

- 不申请 `issues: write`：PR 摘要评论与行内评论均由 `pull_requests: write` 覆盖。
- 不申请 `contents: write`：RepoGuard 不修改仓库代码，也不自动修复。
- `issues: read` 仅在启用 `issue_comment` 评论指令反馈（`/rg accept` 等，后续任务）时才追加；当前默认**不启用**，也不订阅 `issue_comment` 事件。
- Webhook 事件当前只订阅 **Pull request**。

代码中的权限常量位于 `src/repoguard/webhook/github.py` 的 `GITHUB_APP_PERMISSIONS`，单测 `tests/unit/test_github_app_t5.py` 会校验权限清单与 README 一致。

## 2. 创建 App 与安装到测试仓库

1. 打开 GitHub `Settings → Developer settings → GitHub Apps → New GitHub App`。
2. 填写名称、Homepage URL；Webhook URL 填写本服务地址（本地演示可用 tunnel，例如 `https://<your-tunnel>/webhooks/github`）。
3. Webhook secret 填一个高熵随机值（与 `REPOGUARD_GITHUB_WEBHOOK_SECRET` 一致），不要写进仓库。
4. 按上表设置 Repository permissions；Subscribe to events 只勾选 `Pull request`。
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
```

- `REPOGUARD_GITHUB_ALLOWED_REPOS` 是精确的 `owner/repo` 逗号分隔 allowlist，大小写不敏感；**为空时拒绝所有仓库**（fail closed）。
- `REPOGUARD_GITHUB_SKIP_DRAFT=true` 时跳过 `draft=true` 的 PR；可用 `false` 关闭跳过逻辑。
- Webhook secret 未配置时 `POST /webhooks/github` 返回 `503 WEBHOOK_NOT_CONFIGURED`，不会接受任何请求。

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
4. 校验 `X-GitHub-Event` 与 `action`：仅处理 `pull_request` 的 `opened`、`synchronize`、`reopened`、`ready_for_review`；其他事件/动作记录日志后返回 `204`；草稿 PR（默认配置）同样忽略并返回 `204`。
5. 校验仓库在 allowlist 中；不在 allowlist 记录日志后返回 `204`（空 allowlist 拒绝所有）。
6. 以签名保护的 payload 生成幂等键 `sha256(repo|pr_number|head_sha|pipeline_config_hash)` 并写入 SQLite `webhook_deliveries`（内存实现用于测试）；重复 delivery/重复提交返回 `200` 且不重复记录；新任务返回 `202`。
7. Handler 不调用 LLM、不拉取仓库、不阻塞等待审查；真正的异步任务队列由 T5-3 接入。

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
