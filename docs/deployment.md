# 部署与 CI 指南（T5-7）

本文覆盖三种部署形态：

1. **本地 Docker Compose（默认）**：只启动 FastAPI + SQLite 数据卷，适合本地验收与内网使用；
2. **本地 + Tunnel**：通过 `cloudflared` / `ngrok` 把本机服务临时暴露为 HTTPS，供 GitHub Webhook 回调；
3. **小 VPS + 反向代理**：在单台 Linux 服务器上以 Compose 常驻运行 API 与 Worker，由 Caddy/Nginx 终止 TLS。

> 当前开发环境没有 Docker daemon，因此仓库中的 `docker-compose.yml` 与 Dockerfile 只做了静态与 YAML 解析校验，**未在本机实际 `docker compose up`**；首次部署请按本文步骤在宿主机验证。

## 1. 前置条件与密钥准备

- Docker Engine 24+ 与 Docker Compose v2（`docker compose version`）。
- 从模板生成本地 `.env`（**不要提交 `.env`**）：

```bash
cp .env.example .env
# 生成强随机 API Key，替换 REPOGUARD_API_KEY=replace-with-a-long-random-token
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

- `.env` 中至少确认：
  - `REPOGUARD_API_KEY`：API 鉴权 Key（容器内绑定 `0.0.0.0`，缺失会被 `repoguard serve` 拒绝启动）；
  - `REPOGUARD_DB_PATH=.repoguard/repoguard.db`（Compose 会覆盖为容器内 `/app/.repoguard/repoguard.db`）；
  - 可选 `REPOGUARD_LLM_*`：不配置时 API/Worker 使用离线 stub。
- 若启用 GitHub App，再把 `REPOGUARD_GITHUB_APP_ID`、`REPOGUARD_GITHUB_WEBHOOK_SECRET`、`REPOGUARD_GITHUB_ALLOWED_REPOS` 写入 `.env`，并把下载的 `.pem` 私钥放到仓库外的 `./.secrets/github-app.pem`（`.gitignore` 已忽略 `.secrets/`、`*.pem`、`.env`）。容器内路径固定为 `/run/secrets/github-app.pem`，因此：

```dotenv
REPOGUARD_GITHUB_PRIVATE_KEY_PATH=/run/secrets/github-app.pem
```

- 容器以非 root UID `10001` 运行，挂载私钥时需保证该 UID 可读（例如 Unix 上 `chown 10001:10001 .secrets/github-app.pem && chmod 400 .secrets/github-app.pem`）。

## 2. Docker Compose 一键启动（本地默认）

```bash
docker compose config          # 校验 Compose 与服务展开（不需要 daemon）
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:8000/health
```

默认行为：

- `app` 服务构建镜像 `repoguard:0.2.0`（可用 `REPOGUARD_IMAGE` 覆盖），端口仅绑定宿主机回环 `127.0.0.1:8000`（可用 `REPOGUARD_BIND_ADDR` / `REPOGUARD_HOST_PORT` 覆盖）；
- SQLite 持久化在命名卷 `repoguard-data` 的 `/app/.repoguard`，容器重建不丢数据；
- 容器使用只读根文件系统、`tmpfs /tmp`、`cap_drop: ALL`、`no-new-privileges`，以非 root `10001:10001` 运行；
- `app` 带 `/health` 健康检查；`/health` 公开，`/review`、`/feedback` 等接口需要请求头 `X-API-Key`。

常用操作：

```bash
docker compose logs -f app
docker compose pull 2>/dev/null || true
docker compose up -d --build --force-recreate   # 更新镜像后重建
docker compose down                              # 停止并删除容器，保留 repoguard-data 卷
```

### 2.1 启用 GitHub App Worker（可选 profile）

`worker` 默认放在 `github` profile 中，避免未配置 GitHub 凭据时默认启动即失败；启用后会与 `app` 共享同一 SQLite 卷并读取只读私钥目录 `./.secrets`：

```bash
# 确认 .env 已配置 GitHub App 与 Webhook，且 .secrets/github-app.pem 存在
docker compose --profile github up -d --build
docker compose --profile github ps
docker compose logs -f worker
```

- Webhook 入口 `POST /webhooks/github` 由 `app` 提供，只验签、过滤并写入 SQLite `jobs` 表；真正拉取 PR diff、审查、发布评论和写入反馈由 `worker` 消费任务完成。
- 若只启动 `app` 而不启用 `github` profile，Webhook 仍可返回 202 入队，但任务会停留在 SQLite 队列中直到 Worker 启动。
- 不申请 `issues: write` 或 `contents: write`；权限清单与 GitHub App 创建步骤见 [`docs/github-app.md`](github-app.md)。

## 3. SQLite 备份与恢复

SQLite 使用 WAL 模式。推荐在容器内用 Python `sqlite3` 的在线 backup API 生成一致性副本，再复制出容器：

```bash
docker compose exec app python -c "import sqlite3; s=sqlite3.connect('/app/.repoguard/repoguard.db'); d=sqlite3.connect('/app/.repoguard/backup.db'); s.backup(d); d.close(); s.close()"
docker compose cp app:/app/.repoguard/backup.db ./repoguard-backup-$(date +%Y%m%d%H%M%S).db
```

恢复时先 `docker compose down`，把备份文件复制回卷并覆盖 `repoguard.db`（同时删除旧的 `-wal`/`-shm` 文件），再 `docker compose up -d`。备份文件与数据库同样可能包含评审元数据，按内部数据保管，不要提交到 Git。

## 4. 本地 Tunnel 暴露给 GitHub Webhook

GitHub 需要公网 HTTPS 地址才能投递 Webhook。临时演示可用 Tunnel，把本机 `127.0.0.1:8000` 暴露出去：

### 4.1 cloudflared

```bash
# 安装 cloudflared 后，快速临时隧道（URL 每次随机，仅适合临时演示）
cloudflared tunnel --url http://127.0.0.1:8000
# 或使用已配置的命名隧道，获得稳定域名
cloudflared tunnel run <your-tunnel-name>
```

### 4.2 ngrok

```bash
ngrok http 8000
```

然后在 GitHub App 设置中把 Webhook URL 配为：

```text
https://<tunnel-host>/webhooks/github
```

安全注意事项：

- Webhook 入口只使用 HMAC-SHA256 验签，不要求 `X-API-Key`；必须设置强随机 `REPOGUARD_GITHUB_WEBHOOK_SECRET`，未配置时入口返回 503；
- `REPOGUARD_GITHUB_ALLOWED_REPOS` 只填写测试仓库的精确 `owner/repo`，空值全部拒绝；
- 临时隧道地址变更后需同步更新 GitHub App Webhook URL；演示结束及时关闭隧道；
- 不要把 `.env`、私钥或真实 token 贴到终端录屏、日志或 Issue 中；若怀疑泄漏，立即轮换 Webhook secret、API Key 与 GitHub App 私钥。

## 5. 小 VPS 常驻部署

适用于 1 核 2G 以上的 Linux 小主机（Ubuntu 22.04/24.04 示例），单实例 + SQLite 足够低流量 GitHub App 使用。

### 5.1 基础步骤

```bash
# 1) 以普通用户部署，创建目录并克隆仓库
sudo mkdir -p /opt/repoguard && sudo chown "$USER":"$USER" /opt/repoguard
git clone https://github.com/Nuanyt/repoguard-java-agent.git /opt/repoguard
cd /opt/repoguard

# 2) 准备 .env 与 GitHub App 私钥（权限收紧）
cp .env.example .env
chmod 600 .env
mkdir -p .secrets && chmod 700 .secrets
# 将 github-app.pem 放入 .secrets/，确保容器 UID 10001 可读
chown 10001:10001 .secrets/github-app.pem && chmod 400 .secrets/github-app.pem

# 3) 启动 app + worker
docker compose --profile github up -d --build
curl http://127.0.0.1:8000/health
```

- 防火墙只开放 `22/80/443`（以及按需的 SSH 来源限制），**不要**把 `8000` 直接暴露到公网；Compose 默认只绑定 `127.0.0.1:8000`。
- 为 Webhook 配置反向代理与 TLS。以 Caddy 为例（自动申请 Let's Encrypt 证书）：

```caddyfile
rg.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

- 若用 Nginx，请转发到 `http://127.0.0.1:8000` 并配置 TLS；建议仅对 `/webhooks/github` 放开 GitHub 来源，或对 `/review`、`/feedback` 额外加 IP allowlist/限流，同时保留 `X-API-Key` 鉴权。
- GitHub App Webhook URL 配置为 `https://rg.example.com/webhooks/github`。
- 建议定期备份 `repoguard-data` 卷（见第 3 节），并配置日志轮转（Docker `json-file` `max-size`/`max-file`）；容器日志只记录元数据与安全摘要，不打印 secret、签名、diff 或评论正文。

## 6. GitHub Actions CI 与 Live Eval

仓库包含两条工作流：

### 6.1 `.github/workflows/ci.yml`（PR 上运行）

- 触发：`pull_request`、`push` 到 `main`、`workflow_dispatch`；权限仅 `contents: read`，不使用任何 Secrets；
- `lint`：安装 `.[dev]` 后执行 `python -m ruff check src tests` 与 `python -m compileall -q src tests`；
- `test`：执行离线全量测试与覆盖率，`--cov-fail-under=70`，上传 `coverage.xml` artifact；
- `rules-eval`：在 `eval/cases_v1.jsonl` 的 `dev` 与 `val` 上运行确定性 `--mode rules` 评测，上传 JSON/Markdown 报告 artifact（不运行 `test` split，不调用 LLM）。

### 6.2 `.github/workflows/live-eval.yml`（手动 / 定时）

- **不会在 PR 或 fork PR 上触发**：触发条件只有 `workflow_dispatch` 与每周一次 `schedule`，并额外限制 `github.repository == 'Nuanyt/repoguard-java-agent'`，避免 fork 烧钱或读取 Secrets；
- 需要配置：
  - Secrets：`REPOGUARD_LLM_API_KEY`；
  - Variables：`REPOGUARD_LLM_MODEL`、`REPOGUARD_LLM_PROVIDER`（默认 `openai-compatible`）、可选 `REPOGUARD_LLM_BASE_URL`、`REPOGUARD_LLM_INPUT_CNY_PER_1K`、`REPOGUARD_LLM_OUTPUT_CNY_PER_1K`、`LIVE_EVAL_MAX_COST_CNY`；
  - 可选 GitHub Environment `live-eval` 用于要求人工审批（仓库 Settings → Environments 中开启 Required reviewers）。
- 预算上限：工作流向 `repoguard eval` 传入 `--max-cost-cny`（默认 `2.0` CNY，可由手动输入覆盖）。runner 在每个 case 之间检查累计 LLM 成本，达到上限后跳过剩余 case 并标记为失败，报告 `cost.note` 会记录上限、累计成本与跳过数量；同时设置 `timeout-minutes: 30` 限制总运行时间。预算在 case 边界检查，单个 case 执行中可能小幅超出上限，建议首次先跑 `val` 并设置较小上限。
- 运行产物上传为 `live-eval-reports` artifact，报告不包含 API Key。
