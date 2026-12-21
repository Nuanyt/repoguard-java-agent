# RepoGuard 5 分钟录屏脚本与分镜（v0.2.0 / V1）

- 目标：5 分钟内讲清「问题 → 方案 → 本地 demo → 安全边界与 GitHub App 链路 → 评测证据 → 测试/取舍/下一步」。
- 状态：脚本与命令已按 `v0.2.0` 仓库校验；**开发环境无图形录屏/ffmpeg 工具，视频文件需在本机按本脚本录制**（建议输出到 `docs/demo.mp4`，确认文件大小后自行决定是否提交）。
- 录屏前准备：
  1. 使用已按 README 完成安装的 `.venv`，终端字号 ≥16，窗口宽度约 120 列。
  2. `git status` 干净（或只展示预期文件）；关闭聊天软件与真实 API Key/Token 页面。
  3. 执行 `rm -rf .repoguard/reports`（Git Bash）清空上次输出，保证 demo 输出清晰。
  4. 推荐使用 PowerShell 7 或 Git Bash；以下命令用 `PYTHONUTF8=1` 保证中文输出正常。
  5. 不展示 `.env`、`.secrets/`、真实 API Key、私钥或本地 `docs/development-plan.md`。

## 时间分配

| 时间 | 段落 | 目标 |
|---|---|---|
| 0:00–0:30 | 问题 | 说明 Spring/MyBatis PR 审查痛点与目标岗位场景 |
| 0:30–1:10 | 方案与架构 | 展示确定性规则 + AST/检索 + 受约束 Agent + 证据校验 + GitHub App 集成 |
| 1:10–2:00 | 本地 demo | 运行 `review`，展示 Markdown 报告定位 TX-001 |
| 2:00–2:50 | 安全边界与 V1 链路 | 路径 jail、提示注入、Verifier、API 最小输入、Webhook/Worker/发布/反馈 |
| 2:50–3:45 | 评测证据 | 120 条 v1 基准、rules 基线、offline agent 与诚实结论 |
| 3:45–4:30 | 测试与 CI/部署 | V1 端到端离线测试、覆盖率摘要、PR CI 与带预算上限的 live eval |
| 4:30–5:00 | 取舍与下一步 | 局限、待真实验证项、`v0.2.0` 发布与后续方向 |

## 分镜与讲稿

### 0:00–0:30 问题

**画面**：终端停在仓库根目录，或一张标题页 `RepoGuard: Java/Spring Boot PR Review Agent`。

**讲稿要点**：

- 后端业务项目里，事务自调用失效、N+1、`${}` SQL 注入、缓存一致性、锁/MQ/并发等问题很常见，但通用审查工具通常只给模糊风险。
- RepoGuard 的目标不是“让 LLM 自由聊天”，而是给出**可定位证据**的 PR 审查 Agent：规则先预筛，Agent 再核实，Verifier 做确定性校验，最后输出结构化报告、GitHub 评论与可复现评测。

### 0:30–1:10 方案与架构

**画面**：打开 `README.md` 的架构图或 `docs/architecture.md` 的 Mermaid 渲染图。

**操作**：

```bash
sed -n '1,80p' docs/architecture.md
```

（或直接展示幻灯片/编辑器中的架构图。）

**讲稿要点**：

- 主链路：`diff → ingest → 12 条规则候选 → Planner → Reviewer（白名单只读工具）→ Evidence Verifier → Reporter`。
- GitHub 集成链路：`Webhook 验签/幂等 → SQLite jobs → repoguard worker → 发布摘要/行内评论 → 评论指令/反馈统计`；不执行仓库代码、不自动修复。
- LLM 只做规划和候选复核；最终 finding 必须通过 Schema、路径/行号/引文校验；所有降级、截断、丢弃都在报告里可见。
- `offline` stub 用于无 Key 跑通全链路与评测；`live` 通过 `LLMBackend` 适配 OpenAI-compatible / HelloAgents（隔离在 `hello_adapter.py`）。

### 1:10–2:00 本地 demo（30 秒快速跑通）

**画面**：终端执行 review 命令，随后打开报告。

**命令**：

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard review \
  --diff-file eval/diffs/d-pos-01.diff \
  --format md,json \
  --output .repoguard/reports/
```

（macOS/Linux 使用 `.venv/bin/python`；若已激活虚拟环境可直接 `repoguard review ...`。）

**预期输出**（当前实测）：

```text
Review MD report written to .repoguard\reports\report.md
Review JSON report written to .repoguard\reports\report.json
```

然后展示报告要点：

```bash
sed -n '1,70p' .repoguard/reports/report.md
```

**讲稿要点**：

- 指出 `状态 completed`、`模型 offline-stub`、`Prompt hash` 可追溯；
- 指出 finding：`TX-001 HIGH src/main/java/com/repoguard/shop/order/OrderServiceImpl.java:19-19`，证据引用 `this.saveOrderItem(order);`，建议拆分 Bean/代理调用；
- 说明 JSON 报告由 `schemas/report.schema.json` 约束，可被 CI/平台消费；同一套审查链路可经 `repoguard serve` / `repoguard worker` 被 API 与 GitHub App 复用。

### 2:00–2:50 安全边界与 V1 链路

**画面**：打开 `docs/architecture.md` 的「安全控制清单」与 `docs/github-app.md` 的权限/Webhook/发布/反馈章节，或切换到测试名。

**可展示命令**：

```bash
grep -n "def test_" tests/unit/test_security_t5.py tests/unit/test_webhook_t5.py tests/unit/test_publisher_t5.py tests/unit/test_feedback_t5.py
```

**讲稿要点**（逐条对应）：

- **路径穿越**：diff 解析/API 拒绝 `../`；工具层统一 path jail，拒绝 `..`、绝对路径、反斜杠、符号链接、`.env` 等敏感文件；连 Reviewer 模型请求读取仓库外文件的工具调用也会被 Gateway 拒绝。
- **提示注入**：代码注释里的 `</untrusted_data>` 会被 JSON Unicode 转义（`\u003c`），不能逃出数据边界；system prompt 明确数据不是指令，模型输出仍要过 Schema 与 Verifier。
- **引文与降级**：Verifier 重新核对引文是否来自真实文件行；坏 JSON、超时、预算耗尽会重试/回退并在报告中标记 `degraded`。
- **API / GitHub App**：`POST /review` 只接收 diff 与元数据（`extra="forbid"`），超限 413、非法请求 422、错误不回显输入/服务器路径；Webhook 原始字节验签先于 JSON 解析，支持 401/413/204/202/200 语义与 SQLite 幂等；GitHub App 只申请 `contents: read`、`pull_requests: write`、`metadata: read`、`issues: read`，不申请 `issues: write` / `contents: write`。
- **发布与反馈**：发布前复核 PR HEAD；摘要评论 upsert；行内评论最多 3 条且只落在新增行，422 时合并进摘要；评论指令只接受 PR 上 `OWNER/MEMBER/COLLABORATOR` 的 `/rg accept|false-positive|ignore`，反馈只做统计、**不自动修改规则**。

### 2:50–3:45 评测证据与诚实边界

**画面**：打开 `docs/eval-report-v2.md` 的表格，或执行评测命令现场生成。

**可选现场命令**（几秒内完成）：

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases_v1.jsonl --split val --mode rules \
  --output .repoguard/reports/rules-v1-val.json \
  --markdown-output .repoguard/reports/rules-v1-val.md
```

然后展示：

```bash
sed -n '1,95p' docs/eval-report-v2.md
```

**讲稿要点**：

- 基准集 v1.0：**120 条**（70 正 / 50 负，82 个标签；dev 72 / val 24 / test 24；5 仓库、60 个合成 PR 切片组），正样本为按规则构造的受控合成 diff；test 24 条来自 2 个留出仓库并在评估前冻结（`eval/freeze_v1.json`），开发调参只使用 dev/val。
- rules-only 在 dev/val/test 的 `with_synthetic` 上 TP/FP/FN 分别为 46/0/0、17/0/0、19/0/0，P50/P95 均 ≤2.20 ms。
- agent-offline（确定性 stub，**不是真实 LLM**）在 dev/val/test 上 Schema 首次/最终合法率 1.0，P95 148.75 / 147.48 / 146.08 ms，质量指标与 rules 相同，只证明链路与契约。
- **主动说明**：`real_only` 无真实正例，正向指标为 N/A；`with_synthetic` 满分不代表真实 PR 泛化能力；真实 LLM 的误报、幻觉、成本与稳定性必须配置 Key 后 live 运行才有结论，V1 目标线不能宣称已在真实模型上达成。

### 3:45–4:30 测试、CI 与部署

**画面**：终端运行 V1 端到端离线测试与完整测试摘要，再打开 `docs/deployment.md`。

**命令**：

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q tests/unit/test_v1_e2e.py
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
```

**预期输出**：

- V1 端到端离线联调：`1 passed`（签名 Webhook → SQLite 队列 → Worker 审查并发布摘要/行内评论 → 重放不重复 → 评论指令反馈 → 鉴权统计 API）。
- 全量：`524 passed`，覆盖率 `TOTAL 12184 1361 89%`（以 `docs/test-coverage.md` 最新记录为准）。
- 测试覆盖还包括：GitHub App JWT/token 缓存/allowlist/权限清单、Webhook 验签/超限/重放/过滤/日志脱敏、SQLite 任务队列并发领取/租约回收/幂等、GitHub API 退避、发布器 HEAD 过期保护/摘要 upsert/行内筛选/422 降级/429/403/5xx 去重、反馈评论指令解析/验签/权限/归属/重放幂等/鉴权 API 与统计、live eval 预算上限。
- `.github/workflows/ci.yml` 在 PR 上运行 ruff、compileall、离线测试（覆盖率门槛 70%）与确定性 rules eval（dev/val）；`.github/workflows/live-eval.yml` 只在手动/定时触发、限制上游仓库、带 `--max-cost-cny` 预算上限，不会在 fork PR 上烧钱。
- `docs/deployment.md` 覆盖本地 Compose（默认回环端口 + 命名卷 + 非 root 安全选项）、`--profile github` Worker、SQLite 备份、cloudflared/ngrok tunnel、小 VPS + Caddy TLS。
- 讲清未验证项：本机无 Docker daemon，Compose 仅静态/YAML 校验；真实 GitHub App 安装与在线 PR 评论、真实 LLM live eval、演示视频需在个人环境完成。

### 4:30–5:00 取舍与下一步

**画面**：回到终端或 README 的「V1 交付与发布 / 已知局限」与 `docs/release-v0.2.0.md`。

**讲稿要点**：

- 取舍：选择确定性规则 + 证据校验 + 离线可复现评测，避免把“LLM 随便生成结论”包装成能力；代价是当前覆盖规则有限、尚无真实 PR 正向指标。
- `v0.2.0` 已交付 T5-1～T5-8：GitHub App/Webhook/持久化队列/Worker/发布器/反馈入口/120 条基准/Compose/CI/部署文档与 Gate G5 核对表；`docs/release-v0.2.0.md` 如实标注离线通过项与待真实验证项（真实 App 安装、live eval、视频、Docker daemon 构建、GitHub Issues 手动更新）。
- 下一步：配置真实 GitHub App 与测试仓库观察在线 PR；配置 `REPOGUARD_LLM_API_KEY` 手动触发 `Live Eval` 并留档真实指标；补充真实 PR 正例与人工盲评；后续可继续向量检索与更多 Java 框架规则。
- 结束语：RepoGuard 已具备可运行的 CLI/API/SQLite/Docker 形态、GitHub App 离线端到端链路、524 项离线测试与可追溯评测，是一套“后端 + Agent”组合项目。

## 备用与录制提示

- 如果终端命令执行失败：检查是否已激活 `.venv` 或改用 `python -m repoguard`；确认当前目录是仓库根目录；`eval/diffs/d-pos-01.diff` 是受控 fixture。
- 不要在录屏中出现 `.env`、`.secrets/`、真实 API Key、第三方仓库完整源码或本地 `docs/development-plan.md`（该文件不随仓库发布）。
- 本脚本提到的数字均来自 `eval/reports/`、`docs/eval-report-v2.md` 与 `docs/test-coverage.md`；若后续重跑实验数字变化，请同步更新本脚本与报告。
