# RepoGuard：可验证的 Java / Spring Boot PR Review Agent

> 面向 Java / Spring Boot 的只读代码审查工作台：**规则预筛 → Agent 复核 → 服务端证据校验 → 结构化报告**；支持付费 API、免费 API 与本地模型，适配决策可见、结果可复核、过程不执行仓库代码。

> 状态：v0.2.0 + 本地工作台（主线收束为「扫描 → 结果 → 历史/质量」，其余能力收进「高级与实验室」）。离线基准 120 条（test 冻结）；真实 LLM 小样本 Live 评测见 [`docs/live-eval-v1.md`](docs/live-eval-v1.md)（24 条 val 集，适配后 Schema 合法率 92.9%、降级率 20.8%，**样本小、非真实 PR 泛化结论**）；模型适配见 [`docs/model-adaptation.md`](docs/model-adaptation.md)。

## 一句话定位

**给 Java/Spring Boot 仓库用的、能解释证据的本地 PR 审查 Agent**：普通工具只提示“可能有风险”，RepoGuard 先由 12 条业务语义规则精确定位候选，再让 Agent 拆解任务、选择模型适配策略、调用只读工具核实证据，最后由服务端 Verifier 逐条校验路径/行号/引文，只把站得住脚的发现写进报告。

## 三个核心结果

1. **可验证的审查链路**：规则候选 + 有界只读工具 + 提示注入隔离 + 引文校验 + 严格 JSON Schema；模型编造的行号/引文会被 Verifier 丢弃并在报告中披露原因；全程不执行候选仓库代码、不自动修复。
2. **真实模型可用且结果可核对**：同一套核心功能支持付费 API（DeepSeek / 通义 / Kimi / OpenAI / 付费 GLM）、免费 API（GLM-4.7-Flash 等）与本地 Ollama；免费思考模型自动关闭 thinking、支持 429 退避与截断扩容。val 24 条小样本 Live 对比中，适配后 Schema 合法率从 21.4% 提升到 92.9%、降级率从 58.3% 降到 20.8%、输出 token 降低约 78%（[`docs/live-eval-v1.md`](docs/live-eval-v1.md)）。
3. **可落地的工程完整度**：770+ 自动化测试（含 Playwright 浏览器 E2E 与 Node 模块单测，约 86% 语句覆盖率）、ruff/compileall、本地回环 UI 安全、SQLite 队列/Worker（并发写锁瞬时错误自动重试）、GitHub App/PAT、MCP、IDE 免插件任务、Docker 只读页、环境自检、结构化日志与质量看板；所有降级、截断、丢弃与费用均有可见记录。

## 持续改进落地（P0 / P1 / P2）

按“可信评测 → 模型适配 → 主线收束 → 检索增强 → Agent 流程 → 规模基准 → 前端与测试 → 部署体验 → 安全可观测”顺序逐项落地，每项均有可复现命令、测试或报告：

| 优先级 | 方向 | 落地结果与证据 |
|---|---|---|
| P0 | 可信 Live 评测 | 新增 `repoguard eval-compare`，在 val 24 条上对比规则基线与规则+Agent 真实模型；记录 P/R/F1、Schema 失败率、降级率、P50/P95、token/成本与样本局限 → [`docs/live-eval-v1.md`](docs/live-eval-v1.md) |
| P0 | 付费/免费模型适配 | 新增 `model_policy.py`：按模型档位决策（付费 API / 免费 API / 本地），免费思考模型关闭 thinking、429 指数退避、截断扩容重试、reasoning token 计入预算；设置页显示适配策略并可一键切换模板 → [`docs/model-adaptation.md`](docs/model-adaptation.md) |
| P0 | 主线剪枝与叙事 | 主导航收束为「启动中心 / 代码扫描 / 历史与质量 / 高级与实验室」，低频与实验能力收进高级页签；README 以定位、架构、核心结果和真实排障故事开头 |
| P1 | 索引/RAG 服务扫描 | Reviewer 注入基于 AST/BM25 的相关代码上下文（事务边界、调用链、相关类/配置），扫描复用预建索引缓存；无检索 vs 有检索对照见 [`docs/retrieval-ablation.md`](docs/retrieval-ablation.md) |
| P1 | 强化 Agent 流程 | 扫描页展示四阶段 Agent 执行摘要：任务拆解 → 模型适配决策 → 执行推进 → 结果校验；时间线包含 Planner 重试/降级、Reviewer 反思、Verifier 丢弃原因；质量看板可导出反馈回归候选集（只导出、不自动改规则）→ [`docs/agent-flow.md`](docs/agent-flow.md) |
| P1 | 规模与性能基准 | `scripts/bench_scale.py` 对 `sky-take-out` 与 `spring-petclinic` 做端到端基准：文件上限、耗时、跳过原因、内存、成本、冷/热索引对比 → [`docs/scale-benchmark.md`](docs/scale-benchmark.md) |
| P2 | 前端与测试现代化 | 前端拆出 ES 模块（`ui-shared.js`、`agent-flow.js`）+ Node 模块单测；Playwright 驱动系统 Edge 覆盖导航、路径弹窗、本地 Agent 扫描、设置/质量看板/环境自检；行为/静态/E2E 测试占比见 [`docs/test-modernization.md`](docs/test-modernization.md) |
| P2 | 部署与体验 | 新增「环境自检」页（端口、代理、TLS/CA 探测、模型配置与连接状态）；`uv tool install --editable .` 安装脚本、Docker Compose 冒烟脚本 → [`docs/install-and-diagnostics.md`](docs/install-and-diagnostics.md) |
| P2 | 安全与可观测性 | 威胁模型/红队回归、`pip-audit` 依赖扫描（91 包 0 已知漏洞）、结构化 `ui.jsonl` 日志与质量看板成本/降级率/平均耗时/P95 → [`docs/security-threat-model.md`](docs/security-threat-model.md)、[`docs/observability.md`](docs/observability.md)、[`docs/dependency-audit.md`](docs/dependency-audit.md) |

## 为什么做这个项目

Spring/MyBatis 项目里，事务自调用失效、循环 N+1、MyBatis `${}` 注入、缓存一致性、分布式锁未释放、MQ 消费不幂等、线程池无界、Long 精度丢失等问题，通用审查工具往往只给“可能有风险”，缺少可定位证据和项目上下文。

RepoGuard 的做法是：

- **先确定性预筛**：12 条纯规则只在 diff 新增/修改行产出候选，结果可复现；
- **再让 Agent 核实**：Agent 先做任务拆解（Planner 规划优先级与批次），再按模型档位做适配决策（免费推理模型关闭思考、429 退避、截断扩容），随后由 Reviewer 通过白名单只读工具查代码/索引/规则；Verifier 在服务端做结果校验；
- **最后确定性出报告**：Reporter 生成严格符合 JSON Schema 的 `report.json` 与 `report.md`，降级/截断/丢弃原因全部可见；
- **不执行候选仓库代码**：只做静态解析与只读文本/索引访问，不编译、不运行、不自动修复。

## 30 秒 Demo

安装完成后，在仓库根目录执行（Windows Git Bash 可加 `PYTHONUTF8=1`）：

```bash
repoguard review --diff-file eval/diffs/d-pos-01.diff --format md,json --output .repoguard/reports/
```

输出 `.repoguard/reports/report.md` 与 `report.json`，其中会定位到：

```text
TX-001 HIGH  src/main/java/com/repoguard/shop/order/OrderServiceImpl.java:19-19
同类自调用未经过 Spring 事务代理
证据: OrderServiceImpl.createOrder 通过 `this.saveOrderItem(order)` 自调用本类方法 saveOrderItem...
```

默认使用确定性 `offline` stub，不访问网络、不需要 API Key，可完整跑通 Planner → Reviewer/工具 → Verifier → Reporter 链路。

## 快速开始（Quick Start，本地 10 分钟内跑通 `review`）

要求：Python `3.12` 或 `3.13`（`pyproject.toml` 要求 `>=3.12,<3.14`）。以下命令在仓库根目录执行。完整操作说明（CLI、配置、评测、API、GitHub App、部署、排错）见 [`docs/user-guide.md`](docs/user-guide.md)。

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Windows Git Bash:  source .venv/Scripts/activate
# macOS / Linux:     source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e .

# 验证安装并运行本地 review
repoguard --help
repoguard review --diff-file eval/diffs/d-pos-01.diff --format md,json --output .repoguard/reports/
```

- 如果激活虚拟环境后 `repoguard` 不在 PATH，可统一使用 `python -m repoguard ...`。
- Windows 终端如遇中文乱码，先设置 `PYTHONUTF8=1`（Git Bash）或 `$env:PYTHONUTF8="1"`（PowerShell）。
- 也可对本地 git 仓库运行（不改动工作区）：

```bash
repoguard review --repo . --base main --head HEAD --format md --output .repoguard/reports/pr.md
```

- 开发/测试依赖（可选）：

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

- 运行评测（不访问网络；`test` 为冻结留出集，开发期请只用 `dev`/`val`）：

```bash
repoguard eval --dataset eval/cases_v1.jsonl --split val --mode rules \
  --output .repoguard/reports/rules-v1-val.json --markdown-output .repoguard/reports/rules-v1-val.md

repoguard eval --dataset eval/cases_v1.jsonl --split val --mode agent --agent-backend offline \
  --output .repoguard/reports/agent-offline-v1-val.json --markdown-output .repoguard/reports/agent-offline-v1-val.md
```

配置变量见 [`.env.example`](.env.example)。`repoguard ui` 与 `repoguard eval-compare` 会读取仓库根目录 `.env`（优先级：进程环境变量 > `.env` > 默认值，已有 `.env` 不会被覆盖）；`review` / `serve` / `worker` / `eval` 等其余 CLI 仅读取进程环境变量，不自动加载 `.env`。真实 LLM 需设置 `REPOGUARD_LLM_PROVIDER`、`REPOGUARD_LLM_MODEL`、`REPOGUARD_LLM_API_KEY`（以及可选 `REPOGUARD_LLM_BASE_URL` 等；`ui` / `eval-compare` 也可写入 `.env`），再使用 `--agent-backend live`。**不要提交真实 `.env` 或 API Key。**

## 本地图形工作台（主线：扫描 → 结果 → 历史/质量）

无需记忆命令行参数，可直接启动仅本机回环访问的图形工作台：

```bash
# Windows：双击仓库根目录 start.bat，或在命令行运行
start.bat

# macOS / Linux / Git Bash
./start.sh

# 也可手工启动（与 serve 独立，默认仅绑定 127.0.0.1:8000）
python -m repoguard ui --host 127.0.0.1 --port 8000
python -m repoguard ui --no-browser   # 脚本/远程终端不自动打开浏览器
```

- 启动脚本会检查 Python 3.12/3.13、按需创建 `.venv` / 安装依赖并设置 UTF-8；默认端口被占用时自动尝试后续端口，启动成功并确认 `/health` 就绪后再打开默认浏览器。
- 首次运行若没有 `.env`，从 `.env.example` 生成并在本地生成随机 `REPOGUARD_API_KEY`（只写文件，不打印/不返回给浏览器）；已有 `.env` 永不覆盖。UI 仅允许回环地址，浏览器通过 `HttpOnly` + `SameSite=Strict` 会话 Cookie、`Host`/`Origin` 与自定义请求头访问 `/ui/api/*`，不持有 API Key；原 `/review` 的 `X-API-Key` 校验保持不变。
- **P0** 包含：启动中心（服务/模型/存储/GitHub/Worker 状态与脱敏日志）、diff 上传/粘贴与本地 git 提交范围审查、历史记录筛选与分页、报告详情（按严重级别筛选 finding、证据与修复建议）以及 JSON/Markdown 导出。
- **P1** 包含：
  - **统一扫描**：IDE 当前文件/选区（默认使用免插件任务/外部工具：VS Code `.vscode/tasks.json` + IntelliJ `.idea/tools/External Tools.xml`，由 `ide/repoguard_task.py` 调用本地工作台；原 VS Code 扩展/IntelliJ 插件仍可选并支持未保存缓冲区与过期检测）、本地文件/文件夹（Java 与 MyBatis XML，安全上限与跳过原因可见）、公开 GitHub 仓库（inspect 只读文件树；扫描固定 commit SHA，安全解压归档后立即清理临时目录）；
  - **逐行可视化**：扫描状态机与取消/超时/预算降级、SSE 事件流、文件/跳过统计、逐行状态（`pending/scanning/clean/candidate/confirmed/rejected/skipped/error`）、只读分块代码查看器、finding 详情、Agent 时间线与反馈（`auto_rule_changes=false`）；
  - **模式与边界**：`rules_fast` 确定性规则快扫（`backend_kind=rules`、`llm_called=false`），`agent_review` 可选离线 stub 或需配置的真实 LLM（未配置返回 503）；通常只复核规则候选，不做整文件无候选 LLM 深度审查；
  - **数据最小化**：源码只读快照仅保存在当前进程内存（TTL 默认 900 秒），失败/取消/超时/过期/重启后清理或不可用；日志、SSE 事件与 API 响应不输出完整源码/密钥/token；SQLite 新增 `scan_runs` 元数据表（`user_version=6`），不保存源码正文或行文本。
- **P2** 包含：
  - **IDE 免插件集成（推荐，无需安装扩展/插件）**：运行 `setup-ide.bat` 或 `python -m repoguard ide setup --project <Java项目>`，一键写入 VS Code 任务（`Ctrl+Shift+B` 扫描当前文件，`Tasks: Run Task` 扫描选区，`task.saveBeforeRun=always`）与 IntelliJ 外部工具（`Tools → External Tools → RepoGuard: 扫描当前文件/选区`），任务调用 `ide/repoguard_task.py` 读取已保存文件并通过本地工作台 `/ui/api/scans` 扫描，浏览器自动打开结果页；`/ui/api/ide/jump` 在未连接插件时按已配置 IDE 调用 `code`/`idea64` 定位并保留复制降级；详见 [`docs/ide-zero-plugin.md`](docs/ide-zero-plugin.md)；
  - **IntelliJ IDEA 插件（可选，安装失败时不影响使用）**（[`ide/intellij/`](ide/intellij/README.md)）：独立 Gradle 插件工程（Java 17 / IntelliJ 2023.3，MIT），回环 Bridge 连接、扫描当前文件/选区（含未保存 `Document.getText()` 缓冲区）、协议 `protocol_version=1` 校验、`OpenFileDescriptor.navigate(true)` 跳转与失败回执；未连接/未安装时仍可扫描磁盘文件并明确提示；
  - **GitHub 私有仓库**：`GitHubRepoAuthProvider` 支持公开 / GitHub App / 本地 PAT（`contents: read`），App 需要 installation ID 与精确 allowlist（私有访问 fail-closed），支持分支/commit/文件树/归档，扫描结果记录 commit SHA 与认证标签；token/私钥/PAT 不写入 SQLite、报告、日志、事件、API 响应或浏览器存储；
  - **可选 Worker 服务管理**：只允许管理白名单 `worker`，固定当前 Python CLI 参数、`shell=False`；启动前配置预检、状态机 `stopped/starting/running/stopping/error`、跨平台进程树停止/重启与重复启动保护、`.repoguard/run/worker.json` 与 `.repoguard/logs/worker.log`、脱敏日志/队列分页；
  - **eval / index 任务页面**：固定白名单任务，任务目录 `.repoguard/tasks/<id>/`；eval 默认 `eval/cases_v1.jsonl`、`test` split 需显式警告确认、live 预检/预算/进度/取消、stub/live 与 failed/skipped case 区分、JSON/Markdown 下载；index 默认缓存 `.repoguard/index`，支持 `force`/`changed-only`、统计/取消/下载，不展示源码全文或敏感配置；
  - **MCP 配置助手**：基于同一份 5 个只读工具定义生成当前 Python `-m repoguard mcp --repo-root <路径>` 的 stdio 客户端 JSON 配置并复制，提供受控只读自检（initialize / list_tools / 一次安全只读调用摘要），仅 stdio、不暴露公网；
  - **设置与 LLM 测试**：配置来源（进程环境变量 > `.env` > 默认值）、密钥掩码、留空保持已有密钥、原子写入 `.env` 并保留注释/未修改条目；修正 `live_llm_configured` 判定（provider + model + 所需凭据/Base URL）并提供 `/ui/api/config/llm/test` 分类结果。
- **P3** 包含：
  - **内部 skills 适配层**（[`docs/p3-enhancements.md`](docs/p3-enhancements.md)、[ADR 0007](docs/adr/0007-p3-enhancements-experiments.md)）：随包发布的内置能力清单（5 个规则组覆盖 12 条规则 + 3 个能力描述），只引用既有规则/只读工具/Prompt，不执行清单脚本；只发现受信任内置目录，非法/未知/重复清单拒绝并显示原因；能力中心展示与启用开关（`.repoguard/skills.json`），扫描页可按技能选择规则组，全部启用与现有规则全选等价；
  - **全行 LLM 深审（实验，默认关闭）**：独立开关 `REPOGUARD_ENABLE_DEEP_SCAN=false`，API/界面需显式确认 `confirm_deep_scan`；按行块发送受限上下文，提示注入隔离、严格 Schema 与 Verifier 重新校验；硬限制目标行 200、最大批次 8、单次 20s、默认成本 0.5 CNY（硬上限 5 CNY），超限/超时/Schema 失败/预算耗尽降级并停止后续调用、取消在块边界生效；仅归入现有 12 条规则分类，真实 live 质量/成本/延迟待实测（[`docs/p3-experimental-report.md`](docs/p3-experimental-report.md)）；
  - **可选 Docker 管理页（只读）**：检测 Docker/Compose 可用性并展示状态与脱敏日志；Docker 不可用时明确提示并指向 `docs/deployment.md`；固定只读命令、`shell=False`，不自动启动容器、不自动暴露端口或创建隧道；
  - **质量看板**：汇总历史扫描元数据、反馈统计（`auto_rule_changes=false`）与 eval 结果（规则/离线 stub 与 live 分开展示），明确样本量、时间范围与离线 stub 限制，不自动修改规则；
  - **桌面壳评估**：仅完成 Tauri/Electron/pywebview 的体积、Python 运行时、Windows 签名、自动更新、许可证与安全边界评估（ADR 0007），P3 不交付桌面壳/安装包。
- P3 **不包含**：桌面安装包/壳交付、第三方可执行 skill/插件系统、自动修复、执行仓库代码/构建；界面不会展示不可用的假按钮；全行深审仅实验模式且默认关闭。
- **IDE 免插件配置**：`setup-ide.bat` / `setup-ide.sh` 或 `python -m repoguard ide setup --project <Java项目目录>`（`--ide all|vscode|intellij`）生成 `.vscode/tasks.json`、`.vscode/settings.json`、`.idea/tools/External Tools.xml` 与 `.repoguard/ide-setup.json`；在 Java 项目根目录启动 `python -m repoguard ui` 后，在 IDE 中触发 RepoGuard 任务/外部工具即可自动打开扫描结果页，无需安装任何扩展或插件；详见 [`docs/ide-zero-plugin.md`](docs/ide-zero-plugin.md)。
- 运行时摘要写入 `.repoguard/run/ui.json`，IDE Bridge 描述文件（含一次性会话 token、权限尽量 `0600`、按 PID 清理）写入 `.repoguard/run/ide-bridge.json`，Worker 运行状态/日志写入 `.repoguard/run/worker.json` 与 `.repoguard/logs/worker.log`，日志写入 `.repoguard/logs/ui.log`（均 gitignore，不含密钥/token）；完整操作、接口、手工验收清单与未验证项见 [`docs/user-guide.md`](docs/user-guide.md)、[`docs/p1-scan-and-ide.md`](docs/p1-scan-and-ide.md)、[`docs/p2-intellij-private-services.md`](docs/p2-intellij-private-services.md) 与 [`docs/p3-enhancements.md`](docs/p3-enhancements.md)，IntelliJ 插件说明见 [`ide/intellij/README.md`](ide/intellij/README.md)，VS Code 扩展说明见 [`ide/vscode/README.md`](ide/vscode/README.md)，架构决策见 [`docs/adr/0004-local-ui-architecture.md`](docs/adr/0004-local-ui-architecture.md)、[`docs/adr/0005-p1-scan-and-ide-bridge.md`](docs/adr/0005-p1-scan-and-ide-bridge.md)、[`docs/adr/0006-p2-intellij-private-services.md`](docs/adr/0006-p2-intellij-private-services.md) 与 [`docs/adr/0007-p3-enhancements-experiments.md`](docs/adr/0007-p3-enhancements-experiments.md)。

## 架构

```mermaid
flowchart LR
    subgraph SRC[输入来源]
      D[PR/本地 git diff 或 diff 文件]
      F[IDE 当前文件/选区 · 本地文件/文件夹 · GitHub 公开/私有仓库]
    end
    D --> I[ingest<br/>diff 解析 + 输入守卫]
    F --> S[统一扫描快照<br/>只读内存 TTL]
    I --> R[rules<br/>12 条确定性规则候选]
    S --> R
    R --> P[Agent · 任务拆解 Planner<br/>分组/优先级/批次]
    P --> MP[模型适配决策 ModelAdaptationPolicy<br/>付费/免费/本地 · thinking/JSON/重试/并发]
    MP --> RV[Agent · 执行推进 Reviewer<br/>有界只读工具循环 + 批量执行]
    IDX[index + retrieval<br/>AST/XML/配置索引 + BM25] --> T[tools + Gateway<br/>只读工具/白名单/审计]
    T --> RV
    RV --> LLM[LLMBackend 适配层<br/>offline stub / live LLM]
    RV --> V[Agent · 结果校验 Verifier<br/>Schema/行号/引文/作用域校验]
    V --> RP[Reporter<br/>确定性去重/排序/报告 Schema]
    RP --> OUT[report.json / report.md / 逐行结果]
    OUT --> W[本地工作台<br/>扫描 → 结果 → 历史/质量]
    OUT --> CLI[CLI: review/serve/eval-compare]
    OUT --> API[FastAPI /review + SQLite WAL]
```

更完整的组件职责、数据流、安全控制与边界见 [`docs/architecture.md`](docs/architecture.md)。模型适配策略矩阵见 [`docs/model-adaptation.md`](docs/model-adaptation.md)。

## 真实排障故事（工程判断示例）

| 现场问题 | 根因定位 | 修复与验证 |
|---|---|---|
| GitHub 仓库扫描弹 `GITHUB_FETCH_FAILED · 网络请求失败`，但浏览器能访问 GitHub | 本机 HTTPS 加速工具用自签根证书拦截 `api.github.com`，Python `httpx` 只信任 certifi，TLS 校验失败；并非仓库或认证问题 | 新增 `tls.py` 支持 `REPOGUARD_CA_BUNDLE`；GitHub 请求错误细分为 `GITHUB_TLS_ERROR`/`GITHUB_PROXY_ERROR` 并给出可操作提示；用合并 CA bundle 实测 inspect 与真实仓库扫描通过 |
| 设置页保存 DeepSeek/GLM 后状态仍显示离线或 `live_llm_configured=false` | `.env` 空值行保存正则把换行吞进分组导致值错位；扫描器/状态接口只读启动时配置，设置保存未即时生效 | 修复 `.env` 生成正则；`SettingsManager.effective_env()` 动态构建 live 后端与状态；本地 mock OpenAI 端到端验证保存、连接测试、状态与界面一致 |
| `glm-4.7-flash` 连接成功但 Agent 复核真实调用 429/JSON 截断，Schema 合法率仅 21% | GLM-4.7-Flash 默认深度思考占满 `max_tokens`，`content` 为空；免费通道限流且只有 1 次立即重试 | 新增 `model_policy.py`：免费思考模型关闭 `thinking`、429 指数退避（含 Retry-After）、并发 1、截断自动扩容；val 24 条 Live 复测 Schema 合法率 92.9%、降级率 20.8% |
| 左侧菜单点击无反应、二级页签显示为原生按钮 | 首页 `no-store` 但静态资源被浏览器缓存：新版 HTML 配旧 `app.js`/`styles.css` | 静态资源加 `no-store` 与基于 mtime 的 `?v=` 版本号；真实无头浏览器点击主导航、高级页签与路径弹窗回归通过 |
| IDE 菜单没有 External Tools / 顶部显示 IDE 未连接但扫描成功 | 配置在 IDEA 项目已打开时写入未热加载；免插件任务通过一次性 HTTP 提交，不建立 WebSocket 长连接 | 文档明确需 Close Project 重开或手动添加；顶栏在免插件任务扫描后显示 `IDE：免插件已扫描` 并解释与实时桥接的区别 |

### 安全边界（摘要）

- **路径 jail**：工具只接受仓库内 POSIX 相对路径，拒绝 `..`、绝对路径、盘符、反斜杠、符号链接、敏感/生成文件；
- **提示注入隔离**：候选、上下文与工具结果统一放入 `<untrusted_data>`，`<`/`>`/`&` 做 JSON Unicode 转义，不能通过 `</untrusted_data>` 逃逸；system prompt 明确数据不是指令；
- **引文校验**：Verifier 重新从 head 文件核对 `evidence_refs` 行号与引文子串，伪造引文会被丢弃并披露；
- **API 最小输入**：`POST /review` 只接收 diff 文本与元数据（`extra="forbid"`），拒绝 `path/repo_dir/diff_file/command/url`；diff 上限 1,000,000 字节、300 文件；错误不回显输入与服务器路径；
- **脱敏**：配置索引值、工具输出、LLM 错误文本中的密钥/Token/凭据脱敏；SQLite 不保存完整 diff 或源码快照；
- **鉴权**：`/health` 公开；配置 `REPOGUARD_API_KEY` 或非 localhost 绑定时 `/review` 相关接口要求 `X-API-Key`。

## 评测结果（离线基准截至 2026-12-21；Live 小样本见 `docs/live-eval-v1.md`）

> 真实模型 Live 对比已补充：规则基线 vs 规则 + Agent（GLM-4.7-Flash，val 24 条）见 [`docs/live-eval-v1.md`](docs/live-eval-v1.md)。适配前 Schema 合法率 21.4% / 降级率 58.3%，适配后 92.9% / 20.8%；该结果仅代表受控小样本，不能外推为真实 PR 泛化效果。

口径：[`docs/eval-rubric.md`](docs/eval-rubric.md) v0.1；基准集 v1.0：**120 条**（70 正 / 50 负，82 个标签；dev 72 / val 24 / test 24；5 仓库、60 合成 PR 切片组），正样本全为按规则 v0.1 构造的**受控合成 diff**，test 24 条来自留出仓库并在评估前冻结。完整报告、V1 目标线核对与失败分析见 [`docs/eval-report-v2.md`](docs/eval-report-v2.md)；v0 历史记录见 [`docs/eval-report-v1.md`](docs/eval-report-v1.md)。

### 纯规则基线（`with_synthetic` 口径）

| split | TP / FP / FN | Precision / Recall / F1 | Severe Recall | 负样本 / hard-negative 触发率 | P50 / P95 (ms) | 失败 case |
|---|---:|---:|---:|---:|---:|---:|
| dev (72) | 46 / 0 / 0 | 1.0000 / 1.0000 / 1.0000 | 1.0000 | 0 / 0 | 0.54 / 1.18 | 0 |
| val (24) | 17 / 0 / 0 | 1.0000 / 1.0000 / 1.0000 | 1.0000 | 0 / 0 | 0.69 / 1.39 | 0 |
| test (24，冻结后) | 19 / 0 / 0 | 1.0000 / 1.0000 / 1.0000 | 1.0000 | 0 / 0 | 0.51 / 2.20 | 0 |

### Agent 离线全链路（`agent-offline-stub`，不是真实 LLM）

| split | 模式 | TP / FP / FN | F1 / Severe Recall | Schema 首次 / 最终 | 结构化任务 | 降级 / 丢弃 / 超时 | P95 (ms) |
|---|---|---:|---:|---:|---:|---|---:|
| dev | rules-only | 46 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / 0 / 0 | 1.18 |
| dev | agent-offline | 46 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 84 | 0 / 0 / 0 | 148.75 |
| val | rules-only | 17 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / 0 / 0 | 1.39 |
| val | agent-offline | 17 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 28 | 0 / 0 / 0 | 147.48 |
| test | rules-only | 19 / 0 / 0 | 1.0000 / 1.0000 | N/A | N/A | 0 / 0 / 0 | 2.20 |
| test | agent-offline | 19 / 0 / 0 | 1.0000 / 1.0000 | 1.0000 / 1.0000 | 28 | 0 / 0 / 0 | 146.08 |

- `real_only` 主口径在 v1 上仍没有真实正例标签，Precision / Recall / F1 / Severe Recall / FP ratio 为 **N/A**；负样本与 hard-negative 触发率为 0。
- 100% 满分只说明规则引擎、Agent 链路、Schema 契约与评测聚合在受控样本上可复现，**不能代表真实 PR 泛化效果**；v1 的 `pr` 为合成切片编号，不是真实 GitHub PR。
- 离线 stub 直接消费规则候选并复用上下文引文，因此在 v1 上与 rules-only 质量指标相同；仅证明链路可工作，**不证明真实 LLM 能力、幻觉率或成本**。V1 目标线中的召回/F1/误报/真实成本仍需配置 `REPOGUARD_LLM_*` 做 live 评估；BM25 检索 val 基线仍为 v0 记录（Recall@1 0.8750、Recall@3/5 1.0000、MRR 0.9375，向量检索默认关闭）。

## HTTP API 与持久化

```bash
repoguard serve --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/health
```

- `POST /review`：请求体只接受 `repo`、`base_sha`、`head_sha`、`diff`、可选 `rules`/`max_findings`/`use_llm`；返回报告并在响应头 `X-Review-Id` 返回 ID。
- `GET /review/{id}`：从默认 SQLite（`.repoguard/repoguard.db`，WAL）回查持久化报告。
- `POST /feedback`：提交 `accepted/false_positive/ignored`（需 `X-API-Key` 且服务端必须配置 `REPOGUARD_API_KEY`）；校验 finding 属于指定 `repo`/`pr_number` 的最新 run 后写入。
- `GET /feedback/stats`：鉴权后输出按规则的反馈统计 JSON（`auto_rule_changes=false`，不修改规则）。
- P1/P2/P3 本地工作台接口仅在 `repoguard ui` 启用：`POST/GET /ui/api/scans`、`GET /ui/api/scans/{id}/events`（SSE）、`POST /ui/api/scans/{id}/cancel`、`GET /ui/api/scans/{id}/code`（只读分块源码）、`POST /ui/api/scans/{id}/feedback`、`GET /ui/api/feedback/stats`、`GET /ui/api/feedback/regression`（反馈回归候选导出）、`POST /ui/api/github/repo/inspect`、`GET /ui/api/ide/status`、`POST /ui/api/ide/scan`、`POST /ui/api/ide/jump`、`WS /ui/ide/ws`；P2 新增 `GET/PUT /ui/api/settings`、`POST /ui/api/config/llm/test`、`/ui/api/mcp/*`（配置/工具/只读自检）、`/ui/api/services/worker/*`（status/start/stop/restart/logs）与 `/ui/api/jobs`、`/ui/api/tasks/*`（eval/index 创建/查询/取消/日志/下载）；P3 新增 `GET /ui/api/skills`、`PUT /ui/api/skills/{skill_id}`、`GET /ui/api/docker/status`、`GET /ui/api/docker/logs`、`GET /ui/api/dashboard`、`GET /ui/api/diagnostics`（环境自检），扫描请求新增 `skill`/`confirm_deep_scan` 与实验模式 `deep_scan`（默认关闭）；详见 [`docs/p1-scan-and-ide.md`](docs/p1-scan-and-ide.md)、[`docs/p2-intellij-private-services.md`](docs/p2-intellij-private-services.md) 与 [`docs/p3-enhancements.md`](docs/p3-enhancements.md)。
- 错误统一为 `{"error":{"code","message","details?"}}`；常见状态码：401 未授权、413 diff/请求体超限、422 请求/ diff 非法、503 未配置 LLM、504 审查超时、500 存储/内部错误。
- 通过 `REPOGUARD_DB_PATH` 可覆盖数据库路径；运行时数据库、`.env` 与 `.repoguard/` 均已被 `.gitignore` 忽略。

## GitHub App 与 Webhook（V1 / T5）

RepoGuard 的 GitHub 集成采用最小权限 GitHub App：**只申请 `contents: read`、`pull_requests: write`、`metadata: read`、`issues: read`**。PR 摘要评论与行内 review comment 均由 `pull_requests: write` 覆盖；`issues: read` 仅用于订阅 `issue_comment` 事件接收 PR 评论指令反馈（只读），**不申请 `issues: write`**，也不申请 `contents: write`。

| 权限 | 级别 | 说明 |
| --- | --- | --- |
| `metadata: read` | Read-only | GitHub App 必需 |
| `contents: read` | Read-only | 读取 PR diff 与只读上下文 |
| `pull_requests: write` | Read & write | PR 摘要评论与行内评论 |
| `issues: read` | Read-only | 订阅 `issue_comment` 事件，接收 PR 评论指令反馈 |

主要环境变量（完整模板见 [`.env.example`](.env.example)）：

- `REPOGUARD_GITHUB_APP_ID`、`REPOGUARD_GITHUB_PRIVATE_KEY_PATH`：App ID 与仓库外的私钥 `.pem` 路径；JWT 为 RS256，有效期 9 分钟；installation token 在进程内短期缓存（到期前 60 秒刷新），不写入日志、SQLite 或响应。
- `REPOGUARD_GITHUB_WEBHOOK_SECRET`：Webhook HMAC-SHA256 密钥；未配置时 `POST /webhooks/github` 返回 `503`。
- `REPOGUARD_GITHUB_ALLOWED_REPOS`：逗号分隔精确 `owner/repo` allowlist，大小写不敏感，空值拒绝所有仓库（fail closed）。
- `REPOGUARD_GITHUB_WEBHOOK_MAX_BYTES`：原始请求体上限，默认 5 MiB。
- `POST /webhooks/github`：GitHub Webhook 安全入口（使用签名鉴权，不要求 `X-API-Key`）：限制原始请求体大小（默认 5 MiB）、读取原始字节校验 `X-Hub-Signature-256`（HMAC-SHA256 + `hmac.compare_digest`，验签先于 JSON 解析），仅接受 `pull_request` 的 `opened`/`synchronize`/`reopened`/`ready_for_review`（以及 `issue_comment` 的 `created` 评论指令反馈分支），校验仓库 allowlist，并按 delivery + `repo|PR|head_sha|pipeline_config_hash` 幂等写入 `webhook_deliveries`。状态码：新任务 `202`、重复 `200`、不支持事件/动作/草稿/非 allowlist 仓库 `204`、签名非法 `401`、请求体超限 `413`、JSON/payload/头非法 `400`、未配置 secret `503`。
- Webhook 入口只做验签、过滤与幂等入队记录，不调用 LLM、不拉取仓库、不阻塞等待审查；验签通过后与 `webhook_deliveries` 同事务写入 SQLite `jobs` 表（唯一 `delivery_id` 与 `idempotency_key`，重复 delivery/同 head 重放不产生重复任务）。
- **T5-3 持久化任务队列与 Worker**：`repoguard worker`（常驻轮询，或 `--once` 处理一个任务后退出）通过 SQLite `BEGIN IMMEDIATE` 原子领取任务并设置 `locked_at`/`locked_by`；租约超时自动回收，最多尝试 3 次（`REPOGUARD_GITHUB_JOB_MAX_ATTEMPTS`），重试按指数退避（`REPOGUARD_GITHUB_JOB_RETRY_BASE_S`），轮询间隔与租约由 `REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S`、`REPOGUARD_GITHUB_JOB_LEASE_S` 配置。Worker 先核对 PR 当前 head 与任务 `head_sha`，不一致标记 `superseded`；拉取 diff 后在隔离临时 workspace 审查并持久化报告，不执行仓库代码。GitHub API 429/403 rate-limit/5xx 按 `Retry-After`/`X-RateLimit-Reset` 或指数退避有限重试。
- **T5-4 评论发布器**：发布前（以及写入评论前）复核 PR 当前 HEAD 仍等于任务 `head_sha`，否则丢弃本次结果且不发任何评论。摘要评论使用隐藏 marker `<!-- repoguard:summary repo=... pr=... -->` 做存在则更新、不存在则创建；内容包含运行状态/降级原因、严重级别统计、Top 3 摘要与报告/日志说明（不上传私有源码或完整 diff）。行内评论只选 `CRITICAL/HIGH` 且置信度 ≥0.80 的 finding（最多 3 条），位置必须命中最新 diff 的新增行（`side=RIGHT`、`line=<新行号>`）；遇到 GitHub 422 时不再重试该位置，将条目合并进摘要评论。反馈与发布评论分别使用 `feedback`/`feedback_receipts` 与 `publication_comments`（当前 SQLite schema `user_version=6`，包含 P1 新增 `scan_runs`）确保重放/重跑不重复写入。
- **T5-5 反馈入口**：只接受验签后的 PR 评论指令（`/rg accept <finding_id|fingerprint>`、`/rg false-positive ...`、`/rg ignore ...`，仅 `issue_comment` 的 `created` 且 `issue.pull_request` 存在）或带 `X-API-Key` 的 `POST /feedback`。评论者 `author_association` 仅允许 `OWNER`/`MEMBER`/`COLLABORATOR`，目标 finding 必须属于该 repo/PR 最新一次 run；外部用户、未知指令、伪造签名、错误归属均不写入。反馈与 `feedback_receipts` 同事务写入，同一评论重放返回 `200 duplicate` 且只记一次。`GET /feedback/stats` 与 `repoguard feedback stats [--db ...] [--format md|json] [--output ...]` 输出按规则的 `accepted / false_positive / ignored` 统计；**仅记录并统计，不自动禁用、降权或修改任何规则**。反馈 API 强制要求服务端配置 `REPOGUARD_API_KEY`（即使 localhost）。
- `/health` 的 `github` 字段只返回 `app_configured`、`webhook_configured`、`allowlist_size` 布尔/计数信息，不返回任何密钥或 token。
- 详细创建 App、安装到测试仓库、权限、队列/Worker/发布器与本地 curl 验证步骤见 [`docs/github-app.md`](docs/github-app.md)。

> 说明：GitHub App 的真实注册与测试仓库安装需要在有 GitHub 账号授权的浏览器中完成；仓库内只提供权限清单、配置代码与离线/本地测试，不包含真实私钥、Webhook secret 或 token。

## V1 交付与发布（v0.2.0）

- 已完成 T5-1 ～ T5-8：GitHub App 最小权限、Webhook 安全入口、SQLite 任务队列与 Worker、PR 摘要/行内评论发布器、评论指令与鉴权 API 反馈入口、120 条基准集 v1、Docker Compose、PR CI、带预算上限的手动/定时 live eval、部署文档与 V1 端到端离线联调测试。
- 发布说明与 **Gate G5 核对表**见 [`docs/release-v0.2.0.md`](docs/release-v0.2.0.md)，后续规划见 [`docs/roadmap.md`](docs/roadmap.md)。
- Gate G5 中离线可验证项已通过；**真实 GitHub App 安装与在线 PR 触发、真实 LLM live eval、演示视频录制与 Docker daemon 实际构建**需在个人环境完成（本开发环境无 GitHub 浏览器授权/LLM Key/Docker daemon，如实标注为待验证，不伪造完成）。
- 端到端离线联调（签名 Webhook → 队列 → Worker 审查并发布 → 评论指令反馈 → 鉴权统计 API）见 `tests/unit/test_v1_e2e.py`。

## Docker 与 Docker Compose

```bash
# 方式一：Docker Compose 一键启动（API + SQLite 命名卷，默认仅绑定 127.0.0.1:8000）
cp .env.example .env    # edit REPOGUARD_API_KEY (and optional LLM / GitHub App settings)
docker compose config
docker compose up -d --build
curl http://127.0.0.1:8000/health

# 需要 GitHub App Worker 时再启用 github profile（需先准备 .secrets/github-app.pem）
docker compose --profile github up -d --build

# 方式二：直接 docker build / docker run
docker build -t repoguard:0.2.0 .
docker run --rm --name repoguard -p 8000:8000 \
  --env-file .env \
  -v repoguard-data:/app/.repoguard \
  repoguard:0.2.0

curl http://127.0.0.1:8000/health
# POST /review and GET /review/{id} require the X-API-Key header.
```

镜像采用多阶段 `python:3.13-slim` 构建，以非 root（`non-root`）UID `10001` 运行，带 `/health` `HEALTHCHECK`，SQLite 数据位于 `/app/.repoguard` 卷；`.env`、测试、文档与运行时数据库不进入构建上下文。Compose 中 `app` 使用只读根文件系统、`tmpfs /tmp`、`cap_drop: ALL` 与 `no-new-privileges`；容器内监听 `0.0.0.0:8000`，Compose 默认仅映射宿主机 `127.0.0.1:8000`（可用 `REPOGUARD_BIND_ADDR` / `REPOGUARD_HOST_PORT` 覆盖），因容器内绑定非回环地址，必须提供 `REPOGUARD_API_KEY`；`/health` 保持公开，审查接口要求 `X-API-Key`。

部署方式（本地 Compose / cloudflared 或 ngrok tunnel / 小 VPS + Caddy TLS）、SQLite 备份、GitHub App Worker 与 CI/live eval 说明见 [`docs/deployment.md`](docs/deployment.md)。仓库 CI（`.github/workflows/ci.yml`）在 PR 上运行 lint、离线单测/覆盖率与确定性 rules eval（dev/val）；live LLM 评测（`.github/workflows/live-eval.yml`）仅在手动或定时触发，并带 `--max-cost-cny` 预算上限，不会在 fork PR 上运行或消耗密钥。

## 测试与覆盖率

```bash
python -m pytest -q
python -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
```

当前结果：**774 passed, 2 skipped**（776 collected），Python 语句覆盖率 **86%**（22004 stmts / 3013 miss）；所有单测与集成测试离线运行（LLM 使用离线 stub/本地 mock，GitHub API 使用 `httpx.MockTransport`）；前端关键路径另有 Playwright + 系统 Edge E2E 与 Node ES 模块单测。安全用例覆盖路径穿越、提示注入边界、密钥脱敏、`.git` 等元数据目录拒绝读取、非法 API 请求、Schema 坏输出与降级路径、GitHub App JWT/token 缓存与权限清单、Webhook 验签/超限/重放/allowlist 日志脱敏、SQLite 任务队列并发领取/租约回收/幂等/Windows WAL 瞬时锁重试、发布器 HEAD 过期保护/摘要 upsert/422 降级/429/403/5xx 退避与去重、反馈评论指令解析/验签/权限/归属/重放幂等/鉴权 API 与统计、Compose/CI/部署静态校验、live eval 预算上限、V1 端到端离线联调，以及 P0 本地图形工作台的 Host/Origin/会话 Cookie/自定义请求头/API 边界、.env 生成与密钥不落日志、diff/Git 范围审查、历史筛选与导出测试；P1 覆盖统一扫描模型/事件脱敏、规则快扫与逐行状态、本地目录跳过原因与限制、GitHub 公开仓库 SHA 固定/归档安全/错误映射、扫描 API 生命周期/SSE/取消/超时/过期/恢复/反馈、IDE Bridge 握手/token/未保存/选区/过期/跳转与 VS Code 扩展静态边界；P2 覆盖 IntelliJ 模拟客户端协议/中文路径/未保存/选区/跳转与插件静态安全、GitHub 私有仓库 App/PAT/allowlist/脱敏、Worker 服务状态机/进程树/队列、eval/index 任务白名单/test split 确认/取消/下载、MCP 单一事实来源/只读自检、设置来源/掩码/原子保存/LLM 测试连接及 P2 前端静态约束；P3 覆盖内置 skills 清单引用校验/无效拒绝/启用持久化/API/扫描规则组映射、全行深审默认关闭/确认/提示注入隔离/有效与伪造证据/行块与成本限制/取消/Schema 失败降级/离线 stub 与 mock、Docker 只读状态与脱敏日志、质量看板离线/live 分组及 P3 前端静态约束；后续改进路线另覆盖真实模型适配/小样本 Live 对比、索引检索注入与 A/B、Agent 四阶段摘要/反思轨迹/反馈回归导出、环境自检、结构化日志脱敏与看板成本/降级率/耗时、红队用例与依赖扫描。本地另用真实 `uvicorn` + `curl` 验证了 Webhook 合法（202）、重放（200）、篡改/缺头（401）、超大（413）与不支持事件（204），并在隔离目录冒烟验证了 `repoguard ui` 启动、页面/接口鉴权与优雅退出。详见 [`docs/test-coverage.md`](docs/test-coverage.md)、[`docs/p1-scan-and-ide.md`](docs/p1-scan-and-ide.md)、[`docs/p2-intellij-private-services.md`](docs/p2-intellij-private-services.md) 与 [`docs/p3-enhancements.md`](docs/p3-enhancements.md)。

## 已知局限

- **评测样本为受控合成数据**：v1 的 120 条虽有 5 仓库与 60 个合成 PR 切片组，但 70 条正样本仍为受控合成 diff，没有真实 PR 正例，`real_only` 正向指标为 N/A；不能用 `with_synthetic` 满分声称真实效果。
- **真实 LLM Live 评测样本仍小**：已留档 val 24 条（GLM-4.7-Flash 免费通道，规则 vs 规则+Agent），适配后 Schema 合法率 92.9%、降级率 20.8%；尚未覆盖真实 PR 盲标、多模型/付费模型对比与更大规模仓库，不能把该结果外推为真实泛化效果（[`docs/live-eval-v1.md`](docs/live-eval-v1.md)）。
- **MVP 范围有限**：仅 Java/Spring Boot（含 MyBatis XML）静态分析（diff、本地文件/文件夹与 GitHub 仓库只读扫描）；不编译/运行仓库代码，不做自动修复，不处理纯文本/Python/Go 等项目；向量检索未启用。
- **上下文受限**：索引/检索基于 diff head 重构文本与一跳关系，不等价于完整仓库构建/类型解析；Planner 可能因候选上限省略部分候选（在报告中可见）。
- **演示视频**：5 分钟录屏脚本见 [`docs/demo-script.md`](docs/demo-script.md)；由于当前开发环境无图形录屏/ffmpeg 工具，仓库暂未附带录制好的视频文件，需按脚本在本机录制。
- **API 安全模型**：提供单 API Key 与最小输入边界，不是多租户/细粒度权限系统；公网部署需自行加 TLS、网关与限流。
- **GitHub App 真实安装与在线发布**：本环境无法完成需要 GitHub 账号浏览器授权的 App 注册与测试仓库安装；已提供最小权限清单、配置、认证/allowlist/验签/幂等、SQLite 任务队列/Worker、摘要与行内评论发布器、评论指令反馈入口及离线 MockTransport 测试（含 422/403/429/5xx、HEAD 推进与反馈权限/幂等场景），真实安装与在线评论发布步骤见 [`docs/github-app.md`](docs/github-app.md)。
- **Docker 验证**：镜像构建/运行依赖本机 Docker daemon；当前开发环境无 Docker，`scripts/docker_smoke.py` 会明确返回 SKIP（退出码 2），已完成 Compose YAML/安全选项静态校验但未在本机实际构建运行。
- **P1 真实环境未验证项**：真实 VS Code 扩展宿主中的连接/右键扫描/跳转交互与真实 IntelliJ 宿主插件仍需按手工清单验证；真实 GitHub 在线网络/限流已在本地验证公开仓库 inspect/扫描（自定义 CA 场景），但未做持续在线回归。前端关键路径已由 `tests/e2e/test_playwright_ui.py`（Playwright + 系统 Edge）覆盖，不再是“仅静态约束”。
- **P2 真实环境未验证项**：真实 IntelliJ IDEA 宿主中的插件构建/安装/界面交互与跳转（本机 JDK 8、无 IntelliJ Platform 构建缓存，仅做 Java 源码/描述符/Gradle 静态检查与模拟客户端协议测试）、真实 GitHub 私有仓库 App/PAT 在线权限、真实 Worker 进程树启停仍需按 [`docs/p2-intellij-private-services.md`](docs/p2-intellij-private-services.md) 第 9 节手工验收；真实模型连通性已通过本地 mock 服务端到端验证，GLM 免费通道的小样本实测见 [`docs/live-eval-v1.md`](docs/live-eval-v1.md)。
- **P2 范围限制**：Worker 启停仅管理白名单 `worker`，任务页仅接受固定白名单 eval/index 参数；源码快照/临时归档仍按 P1 生命周期清理，不写入 SQLite/日志。
- **P3 实验与未验证项**：全行 LLM 深审默认关闭且仅归入现有 12 条规则分类，真实 live 质量/成本/延迟待实测；内部 skills 仅为内置清单描述层，不支持第三方可执行插件；Docker 管理页只读且当前环境无 Docker daemon，仅以 mock 测试验证不可用/可用/日志脱敏路径；桌面壳/安装包仅完成评估未交付，需未来立项后按干净机器安装/升级/证书检查验收；详见 [`docs/adr/0007-p3-enhancements-experiments.md`](docs/adr/0007-p3-enhancements-experiments.md) 与 [`docs/p3-experimental-report.md`](docs/p3-experimental-report.md)。
- **安全与可观测性残余风险**：本地回环鉴权不是多用户认证，不要把工作台暴露公网；自定义 CA bundle 只应信任明确的本地证书；结构化日志尚未自动轮转；`pip-audit` 只覆盖当前虚拟环境已知漏洞；完整清单见 [`docs/security-threat-model.md`](docs/security-threat-model.md) 与 [`docs/observability.md`](docs/observability.md)。

## 演示脚本

5 分钟录屏脚本（问题 → 方案 → 30 秒 demo → 报告/安全 → 评测证据 → 取舍与下一步，含准确命令与讲稿）见 [`docs/demo-script.md`](docs/demo-script.md)。

## License 与第三方声明

RepoGuard 自身代码采用 MIT License（见 [`LICENSE`](LICENSE)）。

第三方依赖与评测数据来源的署名/许可证见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。其中 Agent 后端将 `hello-agents==1.0.1` 作为依赖使用（CC-BY-NC-SA-4.0，[jjyaoao/HelloAgents](https://github.com/jjyaoao/HelloAgents)），不复制其源码，且仅通过隔离的适配层访问；本仓库不包含真实 API Key 或完整第三方/私有仓库代码，评测数据只保留固定 commit 归属说明与最小 diff/片段。
