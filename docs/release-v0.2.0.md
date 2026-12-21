# RepoGuard v0.2.0（V1）发布说明与 Gate G5 核对

- 发布时间：2026-12-21
- Tag：`v0.2.0`
- 范围：Phase 5 / V1（T5-1 ～ T5-8）：GitHub App 与权限、Webhook 安全入口、持久化任务队列与 Worker、评论发布器、反馈入口、评测扩容、Docker Compose/CI/部署文档、测试与文档收尾。
- 状态：**离线可验证部分已完成，真实 GitHub 安装与真实 LLM 实测尚未在开发环境完成**（原因见下）。非生产就绪。

## 1. 本版本新增能力

| 任务 | 交付 |
| --- | --- |
| T5-1 | GitHub App 最小权限（`metadata: read` / `contents: read` / `pull_requests: write` / `issues: read`）、RS256 短时 JWT、installation token 内存缓存与刷新、精确 allowlist（空值 fail closed）、错误脱敏 |
| T5-2 | `POST /webhooks/github`：原始字节大小上限、HMAC-SHA256 常量时间验签先于 JSON 解析、事件/动作/草稿过滤、delivery + 幂等键去重、SQLite 持久化 receipt 且不保存正文 |
| T5-3 | SQLite `jobs` 持久化队列（`BEGIN IMMEDIATE` 原子领取、租约回收、有限重试与退避）、`repoguard worker [--once]`、GitHub API 客户端（429/403 rate-limit/5xx 退避、HEAD 复核） |
| T5-4 | PR 摘要评论 marker upsert、最多 3 条行内评论（仅 `CRITICAL/HIGH`、置信度 ≥0.80、命中最新 diff 新增行、`side=RIGHT`）、HEAD 过期保护、行内 422 合并进摘要、发布状态幂等表 |
| T5-5 | 验签 `issue_comment` 评论指令（`/rg accept` / `/rg false-positive` / `/rg ignore`，仅 PR `created` + `OWNER/MEMBER/COLLABORATOR`）、finding 归属最新 run 校验、幂等 receipt、鉴权 `POST /feedback` / `GET /feedback/stats` 与 `repoguard feedback stats`；只统计不自动改规则 |
| T5-6 | 基准集 v1.0：120 条（70 正 / 50 负，82 标签；dev 72 / val 24 / test 24；5 仓库、60 合成 PR 切片组），test 留出仓库并冻结；重跑 rules 与 offline agent 报告 |
| T5-7 | `docker-compose.yml`（回环端口、只读根文件系统、`cap_drop: ALL`、命名 SQLite 卷、可选 `github` profile Worker）、GitHub Actions `ci.yml`（lint / 单测覆盖率 / 确定性 rules eval dev+val）与 `live-eval.yml`（仅手动/定时 + repo guard + `--max-cost-cny` 预算上限）、`docs/deployment.md`、eval 预算上限与成本清洗 |
| T5-8 | 版本升至 `0.2.0`、V1 端到端离线联调测试、部署/发布/演示/覆盖率文档收尾、`v0.2.0` tag |

## 2. Gate G5 核对

| Gate G5 验收项 | 当前状态 | 证据 / 说明 |
| --- | --- | --- |
| 真实仓库 PR 能触发 | **部分验证（离线）** | Webhook → SQLite 队列 → Worker → 发布器 → 反馈统计的端到端离线链路见 `tests/unit/test_v1_e2e.py`；真实 GitHub App 注册、测试仓库安装与在线 PR 触发需要 GitHub 账号浏览器授权，本开发环境未执行 |
| 非法签名 / 重放 / 草稿 / 非 allowlist / HEAD 推进正确处理 | 通过（离线测试） | `tests/unit/test_webhook_t5.py`、`test_worker_t5.py`、`test_publisher_t5.py`；非法签名 401 先于解析、重放 200 duplicate、草稿/非 allowlist 204、HEAD 推进 `superseded` 且不发评论 |
| 重跑不产生重复评论 | 通过（离线测试） | 摘要 marker upsert、行内 marker + `publication_comments` 去重；`test_publisher_posts_summary_and_selected_inline_comments_then_rerun_is_idempotent` 与 `test_worker_with_sqlite_publisher_posts_once_and_persists_state` |
| 行内评论 ≤3 条且只落在新增行 | 通过（离线测试） | `test_publisher_inline_confidence_boundary_and_added_line_range_selection`：仅 `CRITICAL/HIGH`、置信度 ≥0.80、命中新增行、`side=RIGHT`、上限 3 |
| 发布失败降级到摘要 | 通过（离线测试） | 行内 422 不重试该位置并合并进摘要；`test_publisher_inline_422_falls_back_into_summary_and_is_not_retried` |
| 120 条评测达到 V1 线或如实记录 | 通过（如实记录） | [`docs/eval-report-v2.md`](eval-report-v2.md)：受控合成集 `with_synthetic` 满分；`real_only` 无真实正例为 N/A；offline stub 不代表真实 LLM；未宣称真实指标达标 |
| P95 ≤ 30s 与环境说明 | 已记录（离线口径） | rules P95 1.18 / 1.39 / 2.20 ms；offline agent P95 148.75 / 147.48 / 146.08 ms（离线本地环境，不含真实 LLM 网络/排队耗时；真实 LLM P95 未测） |
| 安全测试通过 | 通过 | 离线全量 **524 passed**、语句覆盖率 **89%**（12184 stmts / 1361 miss），见 [`docs/test-coverage.md`](test-coverage.md)；覆盖路径穿越、提示注入、密钥脱敏、非法请求、Schema 降级、GitHub App/Webhook/队列/发布器/反馈安全边界、部署静态校验与 V1 端到端联调 |
| 无密钥泄漏 | 通过（离线测试） | 权限清单、日志、响应、报告与 SQLite 不含 API Key / Webhook secret / 私钥 / installation token / 评论正文；`.env`、`.secrets/`、`*.pem` 已 gitignore 并排除出 Docker 构建上下文 |
| 成本可控并记录 | 已实现，live 未运行 | `repoguard eval --max-cost-cny` 在 case 间检查累计 LLM 成本，超限跳过并记失败，报告 `cost.note` 如实披露；live workflow 仅手动/定时、repo guard、environment 审批（可选）与 `timeout-minutes: 30`，默认预算 2 CNY；真实模型成本尚未产生账单记录 |

## 3. 尚未在本环境完成、需后续在个人环境执行的事项

- **真实 GitHub App 安装与在线 PR 验证**：按 [`docs/github-app.md`](github-app.md) 创建 App、安装到测试仓库、配置 Webhook URL（本地可用 [`docs/deployment.md`](deployment.md) 的 cloudflared/ngrok tunnel），观察一次真实 PR 的 202 入队、Worker 发布摘要/行内评论与评论指令反馈。
- **真实 LLM live eval**：配置仓库 Secrets `REPOGUARD_LLM_API_KEY` 与 Variables `REPOGUARD_LLM_MODEL` 等，在 Actions 手动触发 `Live Eval`，将 `live-eval-reports` artifact 与成本记录补入评测报告；未配置前 V1 目标线召回/F1/误报/真实成本仍为“待实测”。
- **演示视频**：按更新后的 [`docs/demo-script.md`](demo-script.md) 在本机录制 5 分钟视频。
- **Docker 实际构建运行**：在有 Docker Engine 的宿主机执行 `docker compose config` 与 `docker compose up -d --build` 并验证 `/health`；本环境仅做 Dockerfile/Compose/Workflow 静态与 YAML 解析校验。
- **GitHub Issues 更新**：本环境没有 `gh` CLI / GitHub 认证会话，未自动修改仓库 Issues；请按 Phase 5 验收清单在 GitHub 手动同步状态与上述未完成项。

## 4. 复现验证命令

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q \
  --cov=repoguard --cov-report=term-missing:skip-covered
.venv/Scripts/python.exe -m ruff check src tests
.venv/Scripts/python.exe -m compileall -q src tests
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests/unit/test_v1_e2e.py -q
```

结果以 [`docs/test-coverage.md`](test-coverage.md) 中最新记录为准。
