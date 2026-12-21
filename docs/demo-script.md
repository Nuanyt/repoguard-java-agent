# RepoGuard 5 分钟录屏脚本与分镜

- 目标：5 分钟内讲清「问题 → 方案 → 本地 demo → 安全边界 → 评测证据 → 取舍/下一步」。
- 状态：脚本与命令已按当前仓库校验；**开发环境无图形录屏/ffmpeg 工具，视频文件需在本机按本脚本录制**（建议输出到 `docs/demo.mp4`，确认文件大小后自行决定是否提交）。
- 录屏前准备：
  1. 使用已按 README 完成安装的 `.venv`，终端字号 ≥16，窗口宽度约 120 列。
  2. `git status` 干净（或只展示预期文件）；关闭聊天软件与真实 API Key/Token 页面。
  3. 执行 `rm -rf .repoguard/reports`（Git Bash）清空上次输出，保证 demo 输出清晰。
  4. 推荐使用 PowerShell 7 或 Git Bash；以下命令用 `PYTHONUTF8=1` 保证中文输出正常。

## 时间分配

| 时间 | 段落 | 目标 |
|---|---|---|
| 0:00–0:30 | 问题 | 说明 Spring/MyBatis PR 审查的痛点与目标岗位场景 |
| 0:30–1:10 | 方案与架构 | 展示确定性 DAG + 受约束 Agent + 证据校验 |
| 1:10–2:00 | 本地 demo | 运行 `review`，展示 Markdown 报告定位 TX-001 |
| 2:00–2:50 | 安全边界 | 路径 jail、提示注入隔离、Verifier、API 最小输入 |
| 2:50–3:45 | 评测证据 | 展示 rules 基线、agent-open 消融与诚实结论 |
| 3:45–4:30 | 测试与覆盖率 | 运行安全用例与覆盖率摘要 |
| 4:30–5:00 | 取舍与下一步 | 讲清局限、真实 LLM 待办、可扩展方向 |

## 分镜与讲稿

### 0:00–0:30 问题

**画面**：终端停在仓库根目录，或一张标题页 `RepoGuard: Java/Spring Boot PR Review Agent`。

**讲稿要点**：

- 后端业务项目里，事务自调用失效、N+1、`${}` SQL 注入、缓存一致性、锁/MQ/并发等问题很常见，但通用审查工具通常只给模糊风险。
- RepoGuard 的目标不是“让 LLM 自由聊天”，而是给出**可定位证据**的 PR 审查 Agent：规则先预筛，Agent 再核实，Verifier 做确定性校验，最后输出结构化报告与可复现评测。

### 0:30–1:10 方案与架构

**画面**：打开 `README.md` 的架构图或 `docs/architecture.md` 的 Mermaid 渲染图。

**操作**：

```bash
sed -n '1,80p' docs/architecture.md
```

（或直接展示幻灯片/编辑器中的架构图。）

**讲稿要点**：

- 主链路：`diff → ingest → 12 条规则候选 → Planner → Reviewer（白名单只读工具）→ Evidence Verifier → Reporter`。
- LLM 只做规划和候选复核；最终 finding 必须通过 Schema、路径/行号/引文校验；所有降级、截断、丢弃都在报告里可见。
- `offline` stub 用于无 Key 跑通全链路与评测；`live` 通过 `LLMBackend` 适配 OpenAI-compatible / HelloAgents（隔离在 `hello_adapter.py`）。
- 不编译、不运行候选仓库代码；工具只访问由 diff head 重建的临时隔离 workspace。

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
- 说明 JSON 报告由 `schemas/report.schema.json` 约束，可被 CI/平台消费。

### 2:00–2:50 安全边界

**画面**：打开 `docs/architecture.md` 的「安全控制清单」与 `tests/unit/test_security_t5.py` 的测试名，或切换到代码片段。

**可展示命令**：

```bash
grep -n "def test_" tests/unit/test_security_t5.py tests/unit/test_mcp_server_t5.py
```

**讲稿要点**（逐条对应）：

- **路径穿越**：diff 解析/API 拒绝 `../`；工具层统一 path jail，拒绝 `..`、绝对路径、反斜杠、符号链接、`.env` 等敏感文件；连 Reviewer 模型请求读取仓库外文件的工具调用也会被 Gateway 拒绝。
- **提示注入**：代码注释里的 `</untrusted_data>` 会被 JSON Unicode 转义（`\u003c`），不能逃出数据边界；system prompt 明确数据不是指令，模型输出仍要过 Schema 与 Verifier。
- **引文与降级**：Verifier 重新核对引文是否来自真实文件行；坏 JSON、超时、预算耗尽会重试/回退并在报告中标记 `degraded`。
- **API**：`POST /review` 只接收 diff 与元数据（`extra="forbid"`），超限 413、非法请求 422、错误不回显输入/服务器路径；非 localhost 或配置 Key 时要求 `X-API-Key`。

### 2:50–3:45 评测证据与诚实边界

**画面**：打开 `docs/eval-report-v1.md` 的表格，或执行评测命令现场生成。

**可选现场命令**（几秒内完成）：

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m repoguard eval \
  --dataset eval/cases.jsonl --split val --mode rules \
  --output .repoguard/reports/rules-val.json \
  --markdown-output .repoguard/reports/rules-val.md
```

然后展示：

```bash
sed -n '1,95p' docs/eval-report-v1.md
```

**讲稿要点**：

- 基准集 v0：50 条（30 正 / 20 负；dev 30 / val 10 / test 10），正样本是按规则构造的受控合成 diff；test 为冻结留出集，规则模式冻结后仅运行一次，agent 模式开发期未运行 test。
- rules-only 在 dev/val/test 的 `with_synthetic` 上 TP/FP/FN 分别为 19/0/0、8/0/0、10/0/0，P50/P95 均 ≤2.152 ms；
- agent-offline（确定性 stub，不是真实 LLM）在 dev/val 上 Schema 首次/最终合法率 1.0（36/12 个结构化任务），P95 164.09 / 141.53 ms，但质量指标与 rules 相同，只证明链路与契约；
- **主动说明**：`real_only` 无真实正例，正向指标为 N/A；100% 合成满分不代表真实 PR 泛化能力；真实 LLM 的误报、幻觉、成本和稳定性必须 live 运行后才有结论。

### 3:45–4:30 测试与覆盖率

**画面**：终端运行安全测试与完整测试摘要。

**命令**：

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q tests/unit/test_security_t5.py tests/unit/test_mcp_server_t5.py
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
```

**预期输出**：

- 新安全/MCP 测试：`11 passed`（8 + 3；断言数按当前文件）。
- 全量：`494 passed`，覆盖率 `TOTAL 11714 1296 89%`。
- T5 新增离线测试：GitHub App JWT/token 缓存/allowlist/权限清单、Webhook 验签/超限/重放/过滤/日志脱敏，以及 T5-3 SQLite 任务队列并发领取/租约回收/幂等、GitHub API 退避、T5-4 发布器 HEAD 过期保护/摘要 upsert/行内筛选/422 降级/429/403/5xx 去重；本地另用真实 `uvicorn` + `curl` 验证 Webhook 状态码。

**讲稿要点**：

- 所有单测/集成测试离线；
- 覆盖矩阵见 `docs/test-coverage.md`：路径穿越、提示注入、密钥脱敏、非法请求、Schema 坏输出、降级路径、MCP 适配层；
- 同时讲清未验证项：本机无 Docker daemon，容器仅静态校验；演示视频需本机录制。

### 4:30–5:00 取舍与下一步

**画面**：回到终端或 README 的「已知局限 / Roadmap」。

**讲稿要点**：

- 取舍：MVP 选择确定性规则 + 证据校验 + 离线可复现评测，避免把“LLM 随便生成结论”包装成能力；代价是当前覆盖规则有限、尚无真实 PR 指标。
- 下一步：配置真实 LLM 跑 dev/val 并留档 `agent_live`；补充真实 PR 正例与人工盲评；候选冻结后一次性运行 test；V1 的 GitHub App/Webhook/持久化任务队列/Worker/评论发布/反馈入口（T5-1～T5-5）已完成并通过离线 Mock 测试，真实 App 安装与在线仓库验证需在个人 GitHub 账号中完成；后续可继续向量检索与更多 Java 框架规则。
- 结束语：RepoGuard 已具备可运行的 CLI/API/SQLite/Docker 形态、494 项离线测试与可追溯评测，是一套“后端 + Agent”组合项目。

## 备用与录制提示

- 如果终端命令执行失败：检查是否已激活 `.venv` 或改用 `python -m repoguard`；确认当前目录是仓库根目录；`eval/diffs/d-pos-01.diff` 是受控 fixture。
- 不要在录屏中出现 `.env`、真实 API Key、第三方仓库完整源码或本地 `docs/development-plan.md`（该文件不随仓库发布）。
- 本脚本提到的数字均来自 `eval/reports/`、`docs/eval-report-v1.md` 与 `docs/test-coverage.md`；若后续重跑实验数字变化，请同步更新本脚本与报告。
