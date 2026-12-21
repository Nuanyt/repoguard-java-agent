# GitHub App 与权限配置（V1 / T5-1）

RepoGuard 通过 GitHub App 接收 PR Webhook，并使用 installation token 访问被允许的仓库。T5-1 实现 GitHub App 认证、最小权限清单与仓库 allowlist（Webhook 安全入口在 T5-2 接入）；**真实 GitHub App 的注册与测试仓库安装需要在你的 GitHub 账号中完成**，本仓库不包含任何真实私钥、Webhook secret 或安装 token。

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
- Webhook secret 用于 T5-2 `POST /webhooks/github` 验签入口；未配置时该入口拒绝请求。

## 4. 认证与 token 安全

- App JWT：RS256，`iss=App ID`，`iat=now-60s`（容忍时钟偏差），`exp=now+540s`（GitHub 要求不超过 10 分钟）。
- Installation token：调用 `POST /app/installations/{installation_id}/access_tokens` 获取，进程内按 installation ID 缓存；到期前 60 秒（安全边距）自动刷新。
- 私钥只从本地文件读取到内存用于签名；token 只存在内存缓存，不写入 SQLite、日志、报告或 HTTP 响应。
- 认证失败错误只包含 HTTP 状态码等通用信息，不回显 GitHub 响应体、JWT、token 或私钥内容。
- `/health` 不返回任何密钥/token 值。
