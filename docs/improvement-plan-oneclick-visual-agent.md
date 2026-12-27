# RepoGuard 一键启动与可视化代码审查改进方案

> 文档性质：现状检查 + 改进设计，只描述目标和方案，不包含实现代码改动。
> 检查基线：当前仓库 v0.2.0（最新提交 `f5569a8`，另含本地已有的使用说明文档）。本文提到的“现有功能”均以仓库内代码、配置、测试与文档为依据；未在本机执行真实 GitHub App、真实 LLM 或 Docker 运行的项会明确标注。

## 0. 一句话结论

RepoGuard 目前是一个**面向开发和 CI 的命令行/接口型 PR 审查工具**：审查引擎、规则、AST 索引、只读工具、大模型适配层、SQLite、GitHub Webhook/Worker 都已经具备，但**没有图形界面，也没有一键启动脚本或 IDE 插件**。

本项目已经接入大模型调用能力，但默认使用离线 stub，真实 LLM 需要手工配置环境变量；项目**没有找到正式的 skills 目录、清单或加载机制**，现有审查能力以“12 条规则 + 两个 Prompt + 5 个只读工具 + 4 个 Agent 角色”的形式写在代码里。要做“一键启动 + 图形化展示 + 对 IDE 和 GitHub 代码逐行排查”，建议在保留现有引擎和 CLI 的前提下，新增**本地 Web 工作台 + 启动中心 + 统一扫描入口 + IDE 桥接 + GitHub 仓库获取层**，分阶段落地。

---

## 1. 现状分析

### 1.1 项目定位与已有能力

RepoGuard 针对 Java/Spring Boot 项目中的典型业务缺陷（事务自调用、MyBatis `${}` 注入、循环 N+1、缓存一致性、分布式锁、MQ 幂等、线程池、Long 精度等），采用“确定性规则预筛 → Planner → Reviewer/只读工具 → Verifier → Reporter”的链路，输出带有文件、行号、证据、建议和置信度的 JSON/Markdown 审查报告。

核心原则：

- 不编译、不运行、不安装候选仓库代码，不自动修复；
- 规则只产生候选，LLM 只做候选复核和分组，最终报告由确定性 Reporter 生成；
- 证据由 Verifier 重新校验路径、行号和引文；
- 没有 API Key 时使用离线 stub 跑通完整链路；
- 测试全部离线运行，现有文档记录为 **524 passed、89% 覆盖率**（`docs/test-coverage.md`、`docs/release-v0.2.0.md`）。

### 1.2 代码结构

| 目录/文件 | 作用 | 与本次改进的关系 |
| --- | --- | --- |
| `src/repoguard/ingest/` | 解析 unified diff、调用本地 `git diff`、输入大小/文件数/敏感路径守卫 | 现有审查只从 diff 进入，需要扩展“整文件/选区/仓库扫描”的输入方式 |
| `src/repoguard/rules/` | 12 条确定性规则，输出 `Candidate`；规则要求主区间与 diff 新增/修改行相交（`rules/base.py`） | 是逐行扫描的核心资产；整文件扫描需要把“目标行”视为检查范围 |
| `src/repoguard/index/` | tree-sitter Java AST、MyBatis XML、配置项、一跳关系、按文件 hash 增量缓存；发现 `.java`、`.xml` 和应用配置 | 已有本地目录索引能力，可作为本地/ GitHub 仓库扫描的上下文层 |
| `src/repoguard/retrieval/` | BM25Plus 分块检索、上下文打包；向量检索接口保留但默认关闭 | 可用于给 Reviewer 补充上下文 |
| `src/repoguard/tools/` | 5 个只读工具：`git_diff`、`read_file`、`query_ast`、`run_rule`、`search_code`；路径 jail、审计、MCP stdio 服务 | 现有 `run_rule` 已能对单个 Java/XML 文件按全量行运行规则；是关键复用点 |
| `src/repoguard/agents/` | `llm.py` 大模型适配层、`hello_adapter.py` HelloAgents 适配、`offline.py` 离线 stub、Planner/Reviewer/Verifier/Reporter、`orchestrator.py` 编排 | 扫描 Agent 可以直接复用这条流水线 |
| `src/repoguard/eval/` | 数据集加载、切分校验、匹配、指标、报告；v1 基准 120 条 | 后续在图形界面中作为可选任务展示 |
| `src/repoguard/api/` | FastAPI：`/health`、`/review`、`/review/{id}`、`/feedback`、`/feedback/stats`、`/webhooks/github`；SQLite store | 图形界面后端可在同一服务上扩展 |
| `src/repoguard/storage/` | SQLite WAL schema：`review_runs`、`findings`、`metrics`、`feedback`、`webhook_deliveries`、`jobs`、`publication_comments`、`feedback_receipts` | 保存报告和 finding 元数据，不保存完整 diff/源码快照 |
| `src/repoguard/webhook/` | GitHub App 认证、Webhook 验签/去重/入队、持久化任务队列、Worker、PR 评论发布器、反馈指令处理 | 现有 GitHub 集成只覆盖 PR diff 和评论，不包含完整仓库浏览/扫描 |
| `src/repoguard/cli.py` | Typer CLI：`review`、`serve`、`worker`、`eval`、`index`、`mcp`、`feedback stats` | 现有主要操作入口，后续可新增 `ui` 子命令并保持原命令兼容 |
| `src/repoguard/feedback.py` | 解析 `/rg accept|false-positive|ignore`、渲染反馈统计 | 图形界面可复用反馈记录能力 |
| `prompts/`、`schemas/` | Planner/Reviewer Prompt 模板、JSON Schema 示例与校验定义 | 可视化 Agent 的协议和报告继续沿用 |
| `docker-compose.yml`、`Dockerfile` | 本地 Compose 部署、非 root 镜像、SQLite 命名卷、可选 `github` profile Worker | 一键启动可提供“本地 Python 模式”和“Docker 模式”两种选择 |
| `.github/workflows/` | PR CI（lint/test/rules eval）与手动/定时 live eval | 与本地图形界面无直接关系，但继续保留 |
| `docs/`、`eval/`、`fixtures/`、`tests/` | 文档、评测集、夹具仓库、离线测试 | 质量基线与验收素材 |

**不存在的内容（已检查仓库文件）**：

- 没有前端工程文件：无 HTML/CSS/JS/TS/React/Vue 页面，无 `package.json`、Vite/Electron/Tauri 配置；
- 没有桌面程序、`.bat`/`.ps1`/`.sh` 一键启动脚本、托盘程序或安装包；
- 没有 VS Code 扩展、IntelliJ IDEA 插件、LSP 服务或 IDE 桥接代码；
- 没有 `skills/` 目录、`SKILL.md`、Skill 清单、加载器或 `skills` 子命令；
- 没有 `list reviews` 等历史列表接口，也没有服务/任务状态总览接口。

### 1.3 现有启动方式与使用方式

#### 方式一：源码 + 虚拟环境 + CLI（主要方式）

README 和 `docs/user-guide.md` 的现有步骤是：

1. 创建并激活 Python 3.12/3.13 虚拟环境；
2. `python -m pip install -e .` 安装项目；
3. Windows 终端设置 `PYTHONUTF8=1`；
4. 执行 `repoguard ...` 或 `python -m repoguard ...`；
5. 使用真实 LLM 时，还要在**当前终端**手工 `export` 或 `$env:` 设置 `REPOGUARD_LLM_PROVIDER`、`REPOGUARD_LLM_MODEL`、`REPOGUARD_LLM_API_KEY` 等环境变量。

常用命令：

```bash
repoguard review --diff-file eval/diffs/d-pos-01.diff --format md,json --output .repoguard/reports/
repoguard review --repo . --base main --head HEAD --format md --output .repoguard/reports/pr.md
repoguard eval --dataset eval/cases_v1.jsonl --split val --mode rules
repoguard index --repo . --json
repoguard mcp --repo-root .
repoguard serve --host 127.0.0.1 --port 8000
repoguard worker --once
repoguard feedback stats --format md
```

特点是：命令功能完整、参数多、输出到终端或文件；适合开发者和 CI，不适合作为普通用户的日常操作入口。

#### 方式二：FastAPI 服务

`repoguard serve` 启动 FastAPI，提供：

- `GET /health`：公开健康检查，返回版本、模型配置摘要、数据库状态、GitHub 配置布尔值；
- `POST /review`：只接受 `repo/base_sha/head_sha/diff/rules/max_findings/use_llm`，不接受服务器路径；返回报告并带 `X-Review-Id`；
- `GET /review/{id}`：按 ID 回查保存的报告；
- `POST /feedback`、`GET /feedback/stats`：反馈记录与统计，需要服务端配置并校验 `REPOGUARD_API_KEY`；
- `POST /webhooks/github`：HMAC 验签和幂等入队，不调用 LLM。

FastAPI 默认提供 `/docs`（Swagger UI）和 `/redoc` 供接口调试。但那只是框架自带的接口测试页，不是项目业务界面：没有项目首页、文件树、代码高亮、审查进度、结果卡片或服务管理页面。

#### 方式三：Docker Compose

现有 `docker-compose.yml` 有：

- 默认 `app` 服务：FastAPI + SQLite 命名卷 `repoguard-data`，只读根文件系统、`tmpfs /tmp`、`cap_drop: ALL`、`no-new-privileges`，默认映射 `127.0.0.1:8000`；
- 可选 `worker` 服务：`--profile github` 开启，共享同一 SQLite 卷并只读挂载 `./.secrets:/run/secrets:ro`；
- 启动前需要 `cp .env.example .env` 并手工填写 `REPOGUARD_API_KEY` 等变量，再执行 `docker compose up -d --build`。

注意：当前开发环境没有 Docker daemon，仓库文档明确记录 Compose/Dockerfile 仅做过静态校验，尚未在本机实际 `docker compose up`。所以不能把它当作已经验证过的一键启动体验。

#### 方式四：GitHub Actions 与 MCP

- `.github/workflows/ci.yml`：在 PR、push main、手动触发时运行 lint、离线测试和规则评测；
- `.github/workflows/live-eval.yml`：只有手动或每周定时触发，使用仓库 Secret 运行 live eval，并带 `--max-cost-cny` 预算上限；
- `repoguard mcp`：通过 stdio 启动 MCP server，需要外部 MCP 客户端自己配置命令、工作目录和环境，不是普通用户可以直接打开的图形服务。

#### 现有启动方式汇总

| 启动方式 | 启动步骤 | 能做什么 | 主要不足 |
| --- | --- | --- | --- |
| 源码 CLI | 建 venv → 安装 → 激活 → 设 UTF-8 → 执行命令；live 还要导出环境变量 | 所有审查、评测、索引、反馈、服务、MCP | 步骤多、命令多、面向开发者；没有引导和状态管理 |
| `repoguard serve` | 同上 + 执行 serve 命令 | HTTP API、Swagger 接口调试、Webhook 入口 | 没有业务界面；`POST /review` 要手拼 JSON diff；没有历史列表界面 |
| Docker Compose | 安装 Docker → 复制并编辑 `.env` → Compose 命令；GitHub Worker 另加 profile | 容器化 API + SQLite + 可选 Worker | 需要 Docker 和手工配置；本环境未实际验证；容器内访问本机 IDE 文件不方便 |
| GitHub Actions | 推送到 GitHub 或在网页手动触发 | CI、规则评测、live eval | 只用于仓库自动化和评测，不是本地工具入口 |
| MCP stdio | 手工写客户端配置并启动外部客户端 | 让 MCP 客户端调用 5 个只读工具 | 不是可视化界面；普通用户不知道如何配置 |
| 直接执行 Python 文件 | `python scripts/...` 方式 | 开发调试 | 没有统一入口；项目内也未提供正式脚本入口 |

补充：项目依赖中列出了 `python-dotenv`，但当前 `src/` 中没有发现 `load_dotenv`/`dotenv` 调用；Python 程序是通过 `os.environ` 读取进程环境变量。`.env` 目前主要由 Docker Compose 的 `env_file` 使用。因此源码模式下直接写 `.env` 并不会自动生效，必须激活环境后导出变量。

### 1.4 当前命令行与展示效果

#### 命令行输出

- `review` 默认输出 Markdown（`--format md`）或 JSON（`--format json`）；多格式用 `--format md,json --output 目录`，写入 `report.md` / `report.json`；
- 状态提示走 stderr，JSON 模式 stdout 可被程序解析；
- Markdown 报告包含元信息、严重级别汇总、Top 3、逐条 finding（规则 ID、级别、文件:行号、标题、证据、证据引用、建议、置信度、来源）和运行指标；
- `--fail-on HIGH` 等可用退出码 3 做 CI 门禁；
- `eval` 输出 JSON/Markdown 报告；
- `index` 输出一行统计或 JSON 摘要；
- `worker --once` 输出一行 JSON（`processed`、`job_id`、`status`、`run_id`、`error`）；
- `feedback stats` 输出 Markdown 或 JSON。

#### 实际展示局限

1. **没有交互**：报告是静态文本/JSON，不能点击文件行号打开对应源码，不能直接在代码上高亮问题行。
2. **没有逐行覆盖概念**：报告只列出命中的 finding，不告诉用户“哪些行已经检查过、哪些被跳过、为什么没有结果”。
3. **没有实时进度**：`review` 是同步等待结果，终端最多看到最后输出；长任务没有文件级/行级进度、阶段状态或取消按钮。
4. **历史记录不可浏览**：SQLite 里有 `review_runs`、`findings`、`jobs`，但 API 只有 `GET /review/{id}`，没有按仓库/时间分页列出 run 的接口，也没有界面；必须知道 run_id 才能回查。
5. **配置和状态不可视**：`/health` 只返回少量摘要；没有显示 Webhook 收到多少请求、队列中有多少任务、Worker 是否运行、当前用哪个 LLM、MCP 是否可用等页面。
6. **IDE 与 GitHub 没有展示上下文**：用户拿到 `src/.../OrderService.java:19` 后，需要自己打开 IDE 找文件；GitHub 仓库的代码也只能通过外部工具查看。

### 1.5 现有文件是否已接入大模型

**结论：已经接入大模型调用层，并且 Planner/Reviewer 流水线会使用它；但默认不启用，当前不是“开箱即用”的真实 LLM 产品，真实 live 效果也尚未验收。**

判断依据：

| 判断项 | 证据位置 | 说明 |
| --- | --- | --- |
| 有 LLM 依赖 | `pyproject.toml` | 依赖包含 `openai==1.109.1`、`hello-agents==1.0.1` |
| 有统一后端接口和真实调用实现 | `src/repoguard/agents/llm.py` | 定义 `BaseLLMBackend`、`OpenAICompatibleBackend`；支持 JSON Schema 输出校验、超时/重试、缓存、token 与成本统计、错误脱敏 |
| 有环境变量创建入口 | `src/repoguard/agents/llm.py:964` `create_llm_backend_from_env` | 读取 `REPOGUARD_LLM_PROVIDER`、`REPOGUARD_LLM_MODEL`、`REPOGUARD_LLM_API_KEY`、`REPOGUARD_LLM_BASE_URL` 等；provider 支持 `openai-compatible` 和 `helloagents`（未填写时默认 `helloagents`），模型名必填 |
| 有 HelloAgents 隔离适配 | `src/repoguard/agents/hello_adapter.py` | 只有该文件导入 `hello_agents`，通过 `HelloAgentsLLM.invoke` 调用；符合 ADR 0002 的隔离约束 |
| CLI 可选择 live | `src/repoguard/cli.py` | `review --agent-backend live`、`eval --mode agent --agent-backend live` 会调用 `create_llm_backend_from_env()` |
| API 可选择 live | `src/repoguard/api/app.py`、`api/schemas.py` | `POST /review` 的 `use_llm: bool` 决定是否调用真实 LLM；`/health` 返回 `model.live_configured` |
| Worker 可选择 live | `src/repoguard/webhook/worker.py`、`cli.py` | 服务端 `live_llm_configured` 为真时使用真实 LLM，否则使用离线 stub |
| 有 Prompt 模板 | `prompts/planner_v1.md`、`prompts/reviewer_v1.md`、`agents/prompts.py` | Planner 负责任务分组/优先级，Reviewer 负责在限定候选内复核并输出严格 JSON；包含防提示注入的 `<untrusted_data>` 包装 |
| 有 Agent 流水线 | `agents/planner.py`、`reviewer.py`、`verifier.py`、`reporter.py`、`orchestrator.py` | LLM 只参与 Planner/Reviewer；Verifier 与 Reporter 是确定性代码 |
| 默认是离线 stub | `agents/offline.py` | `OfflineStubBackend` 明确声明“不是 LLM”，不访问网络，token 和成本恒为 0；CLI `--agent-backend` 默认 `offline`，API `use_llm` 默认 `false` |
| 真实 LLM 尚未验收 | `docs/eval-report-v2.md`、`docs/release-v0.2.0.md` | v1 评测的 Agent 指标来自 `agent-offline-stub`；真实 LLM 的召回/F1/成本/P95 仍标注为待配置 Key 后实测 |

需要特别注意的当前边界：

- 现有 Prompt 明确要求 Reviewer **只能核实 Planner 传入的规则候选，不能报告候选之外的新问题**（`prompts/reviewer_v1.md`）。因此它目前不是“随便读取整个仓库后自由找问题”的通用聊天式审查 Agent；
- 现有规则候选来自 diff 新增/修改行（`rules/base.py` 的 `has_added` 校验），不是整文件所有行；要支持 IDE 整文件/选区或 GitHub 全仓库逐行排查，必须扩展扫描输入和候选生成范围，而不仅仅是在界面上放一个按钮；
- 服务端 `live_llm_configured` 目前只根据 `REPOGUARD_LLM_MODEL` 是否非空判断（`api/config.py`），没有验证 API Key、Base URL 或连通性；界面应提供更可靠的“测试连接”和缺失项提示；
- 源码模式不会自动读取 `.env`，所以用户就算复制了 `.env.example`，还需要手动导出变量。

### 1.6 是否包含代码审查相关 skills

**结论：没有正式的 skills 机制；但包含多组可直接包装成 skills 的代码审查能力模块。**

判断依据：

- 仓库文件列表中没有 `skills/`、`SKILL.md`、技能清单（manifest）、技能注册表/加载器，也没有 `repoguard skills` 子命令；
- 在 `src/` 中搜索未发现 skill 相关实现或配置；CLI 子命令只有 `review`、`serve`、`worker`、`eval`、`index`、`mcp`、`feedback`；
- 现有代码是“硬编码/显式注册”的模块：
  - **规则**：`rules/engine.py` 中 `DETECTORS` 明确注册 12 条规则（TX-001、TX-002、MB-001、MB-002、CA-001、CA-002、CA-003、LK-001、MQ-001、CC-001、CC-002、SE-001）；
  - **Prompt**：`prompts/planner_v1.md`、`prompts/reviewer_v1.md` 两个模板，由 `agents/prompts.py` 加载并计算 Prompt hash；
  - **工具**：`tools/repo_tools.py` 定义 5 个只读工具，并通过 `tools/mcp_server.py` 以 MCP stdio 暴露；
  - **角色**：Planner、Reviewer、Verifier、Reporter 是明确类，不是可插拔技能包；
  - **评测**：`eval/` 有数据集、指标、报告模块，也没有 skills 封装。
- 如果按“像 Claude Code/Codex 的 SKILL.md 那样自动发现和加载技能”的标准，本项目目前不具备；如果按“项目里是否已有可复用的代码审查能力”理解，则规则、Prompt、工具、Agent 流程就是已有的能力资产。后续应把它们包装成内部 skill 适配层（例如 `java-rule-scanner`、`ast-context`、`evidence-verifier`、`github-repo-fetcher`），而不是从零重写。

### 1.7 IDE 与 GitHub 仓库代码接入现状

#### IDE 代码

- 没有 VS Code 扩展、IntelliJ 插件、LSP 服务或 IDE 进程桥接；
- `review` 只能接收 `--diff-file` 或本地 git 的 `--repo/--base/--head` diff；`--repo-dir` 在 diff 模式下只用于校验目录和仓库名称元数据，不是“读取整个本地仓库进行审查”的开关（见 `cli.py`）；
- 主审查链路会把 diff 的 head 侧文本物化到临时 workspace（`agents/orchestrator.py` 的 `run_agent_review` / `materialize_workspace`），工具只能看到这个隔离副本；
- 但它已经有可复用的全文件扫描基础：`tools/repo_tools.py` 的 `run_rule` 会在单文件上下文中把 `added_lines` 设为全部行（`frozenset(range(1, len(lines) + 1))`），然后运行指定规则；`repoguard index` 也能对本地目录建立 Java/XML/配置索引。这说明“把现有规则用于整文件逐行扫描”在技术上可行，只是还没有开放成主流程和界面。

#### GitHub 仓库代码

- 已有 GitHub App 认证、installation token 缓存、GitHub API 客户端（`webhook/github.py`、`webhook/github_api.py`）以及 Webhook → 队列 → Worker → PR 评论发布链路；
- 但现有 GitHub API 客户端的方法集中在 PR 信息、PR diff、PR 文件列表和评论读写（`get_pull_request`、`get_pull_request_diff`、`list_pull_request_files`、评论相关方法），没有“列出仓库目录树、拉取任意分支/commit 的完整源码、浏览仓库文件”的接口；
- 当前 GitHub 集成的作用是“PR 触发审查并评论”，不是“用户在界面上选择一个 GitHub repository 后逐行检查整个仓库代码”。

---

## 2. 问题总结

| 编号 | 问题 | 具体表现 | 对用户的影响 |
| --- | --- | --- | --- |
| P1 | 启动门槛高 | 需要手工建 venv、安装、激活、设置 UTF-8；live 还要逐项导出环境变量；`.env` 不会被源码程序自动读取；没有 `start.bat`/`start.sh`/桌面入口 | 第一次使用容易卡在环境配置；不能“双击就能用” |
| P2 | 功能分散，缺少统一入口 | 7 个 CLI 子命令各有参数，服务、Worker、MCP、索引、评测需要分别启动；没有启动中心、状态面板和停止/重启控制 | 用户需要记住很多命令，不知道当前哪些功能在运行 |
| P3 | 展示效果弱 | 只有终端文本、Markdown/JSON 文件；没有代码高亮、行级定位、问题悬停/侧栏、筛选、历史列表和图表 | 看报告需要自己打开 IDE 找文件和行号，体验割裂 |
| P4 | 输入范围只覆盖 diff | 主流程 `review` 的 `ParsedDiff` 驱动；规则要求命中新增/修改行；不能直接读取 IDE 当前文件、未保存内容、选区，或对本地仓库/ GitHub 仓库做整文件逐行扫描 | 无法满足“检查屏幕上打开的代码”和“检查 GitHub repository 代码”的核心需求 |
| P5 | IDE 与 GitHub 仓库接入缺失 | 没有 VS Code/IntelliJ 插件、没有 IDE 桥接协议、没有 GitHub 仓库树/拉取/扫描 API | 只能人工复制 diff 或在命令行指定 git 仓库，离“在 IDE 里用完整体验”差距大 |
| P6 | 大模型能力有代码但未产品化 | 默认 offline stub；live 需要手写环境变量；无配置页面和连接测试；`live_llm_configured` 只检查模型名；真实 live 评测未完成 | 用户容易把离线 stub 当成真实模型结果，或配置后才发现缺 Key/地址 |
| P7 | 没有 skills 机制 | 规则、Prompt、工具、角色均硬编码在代码中；没有技能目录、发现/加载、开关或扩展接口 | 无法在界面上按需勾选/扩展审查能力，也不便于后续增加规则或新语言 |
| P8 | 运行状态与进度不可见 | `/health` 只有少量摘要；没有任务/队列/Worker/扫描进度接口；没有取消任务；长审查只能等终端结束 | 用户不知道程序是在运行、卡住还是失败，也无法中途取消 |
| P9 | 本地文件访问与安全边界需要重新设计 | 现有 `/review` 刻意只接收 diff，不接受服务器路径；如果为了 IDE/本地扫描直接开放任意路径读取，会破坏现有安全模型 | 图形界面必须在“能读用户选择的本地文件”和“不能任意读取服务器文件”之间建立清晰的授权边界 |

**核心矛盾**：现有系统是“给开发者和 CI 用的 PR diff 审查引擎”，需求是“给普通用户在本地使用的、可一键启动的可视化代码检查工作台”。只加一个前端页面不够，需要同时补齐**输入适配（IDE/文件夹/GitHub）、扫描编排（全文件逐行）、进度与结果协议、启动与状态管理**。

---

## 3. 改进目标

### 3.1 总目标

做成本地优先、可一键启动的 RepoGuard 工作台：

1. 用户双击启动脚本（或执行一条命令）后，自动准备环境、启动服务和界面、打开浏览器；
2. 在界面中可视化选择要启动的功能，看到各服务/任务的运行状态，并查看结构化结果；
3. 核心功能是一个**可视化扫描 Agent**：
   - 能读取 VS Code、IntelliJ IDEA 当前打开文件的**内存文本（包括未保存修改）**和选区/行号；
   - 能选择本地项目目录或 GitHub repository（指定分支/commit/PR），对目标代码做逐行排查；
   - 在界面中逐行显示检查状态、高亮问题行、展示证据/建议/置信度，并能一键跳回 IDE 对应文件行；
4. 保留现有 CLI、HTTP API、Docker 部署和 GitHub App 能力，不破坏现有测试与离线评测。

### 3.2 分目标

| 目标 | 具体描述 | 可观察结果 |
| --- | --- | --- |
| G1 一键启动 | 提供 `repoguard ui` 和 Windows/macOS/Linux 启动脚本；自动检查/创建 venv、安装依赖、生成默认配置、启动本地服务、打开浏览器；支持停止 | 干净目录下按说明操作即可打开工作台，无需手工激活环境和 export 变量 |
| G2 启动中心 | 首页展示 API/UI、数据库、LLM、GitHub App/Webhook、Worker、索引、评测、MCP 的状态；可选功能可启动/停止/查看日志 | 每个功能都有“运行中/未配置/已停止/失败”等明确状态和原因 |
| G3 可选启动 | 核心 UI/API 默认启动；Worker、实时 LLM、评测任务、索引任务、MCP 配置、Docker 部署等按需启用；条件不满足时禁用并说明缺少什么 | 不会因为未配置 GitHub 或未填 LLM Key 就导致整个项目启动失败 |
| G4 可视化扫描 Agent | 支持 IDE 当前文件/选区、本地文件夹、GitHub 仓库、本地 diff/git PR 四类来源；逐行进度、代码高亮、finding 详情、Agent 过程时间线、跳转 IDE | 用户能在同一界面完成“选代码 → 扫描 → 看到问题 → 定位到行” |
| G5 真实与诚实的模型展示 | 离线 stub 与真实 LLM 使用明显不同的标签；真实 LLM 配置可测试；显示耗时、token、成本、降级/丢弃原因 | 不会把离线 stub 结果当成真实大模型效果；出错时能知道原因 |
| G6 安全与兼容 | 本地默认回环绑定；保留路径 jail、敏感文件过滤、只读工具、不执行代码；不破坏原有 CLI/API/评测/测试 | 原有命令仍可用，现有测试基线持续通过，界面不新增密钥泄漏面 |

### 3.3 明确不做（本轮范围外）

- 不做自动修复、自动提交代码、自动提 PR；
- 不编译、不运行、不安装被检查仓库的代码或依赖；
- 不以屏幕截图 OCR 作为读取 IDE 代码的主要方式（不可靠、无法处理未保存内容、行号映射不稳、隐私风险大）；
- 不做完整 IDE 替代品，不在浏览器中实现 Java 智能补全/调试；
- 不默认把用户源码上传云端；只在用户选择真实 LLM 并发送必要上下文时，按现有脱敏和边界调用模型；
- 不因反馈自动修改、禁用规则（保持 `auto_rule_changes=false`）；
- 不在界面中默认允许任意服务器文件路径读取或执行 shell 命令；
- 不把 `test` split 当做开发调参入口；界面运行评测时默认只提供 `dev`/`val`，`test` 需明确警告/确认。

### 3.4 设计原则

1. **复用现有引擎**：规则、Verifier、Reporter、索引、只读工具、SQLite 和 LLM 适配层尽量不改写；
2. **输入统一、规则共用**：IDE、文件夹、GitHub、diff 最终都归一化为统一的扫描快照，再进入同一条流水线；
3. **本地优先、显式授权**：IDE 当前文件/本地文件夹由用户点击“扫描当前文件/选择文件夹”后读取；GitHub 凭据由用户显式配置；
4. **过程可见**：文件/行/阶段/Agent 工具调用/丢弃原因都能被界面看到；
5. **结果可验证**：行号、引文必须对当前快照重新校验；快照变更后结果必须标记过期，不能假装仍然有效；
6. **增量落地**：先把本地 Web 工作台和 VS Code/本地/GitHub 公共扫描链路跑通，再做 IntelliJ 插件和高级功能。

---

## 4. 核心功能范围

### 4.1 功能清单

| 功能 | 现有状态 | 改进后目标 | 优先级 |
| --- | --- | --- | --- |
| 启动脚本/启动中心 | 无 | 双击启动、状态卡片、可选服务启停、日志 | P0 |
| 本地 diff / git 审查界面 | 只有 CLI/API | 界面选择 diff 文件或本地 git 仓库，展示报告 | P0 |
| 审查结果/历史列表 | 只有 `GET /review/{id}` | 列表、筛选、详情、报告导出 | P0 |
| 本地项目文件夹扫描 | `index` 和 `run_rule` 有基础能力 | 选择文件夹/文件，全文件逐行规则扫描 + 进度 | P1 |
| GitHub repository 扫描 | 只有 PR webhook | 输入 public/private 仓库、分支/commit、文件树、扫描、定位 | P1（public）/ P2（private 完善） |
| VS Code 当前文件/选区扫描 | 无 | 扩展读取活动/未保存文档，回传行定位 | P2 |
| IntelliJ IDEA 当前文件/选区扫描 | 无 | 插件桥接活动编辑器、未保存文档、跳转 | P2 |
| LLM 复核与配置界面 | CLI/API 可用，无界面 | 设置页、测试连接、离线/live 标签、预算显示 | P0（状态）/ P1（扫描接入） |
| 可选任务：eval/index | 只有 CLI | 界面创建任务、进度、结果和报告下载 | P2 |
| Worker / 队列管理 | CLI/Compose profile | 界面显示状态、配置检查、启停、任务/日志 | P2 |
| MCP 配置助手 | 只有 stdio 命令 | 界面展示 5 个工具、生成客户端配置、测试 | P2 |
| 内部 skill 包装 | 无正式 skills | 将规则/Prompt/工具包装为可展示、可配置的内部能力模块 | P3 |
| 全行 LLM 深审 | 无 | 实验性按块校验，必须设置成本/时间上限 | P3 |

### 4.2 核心可视化 Agent 方案（重点）

#### 4.2.1 总体架构

可视化 Agent 分为三层，**不让前端直接调用 LLM 或读取文件系统**：

```text
┌──────────────────────────── 入口适配层 ────────────────────────────┐
│ 本地 diff/git │ VS Code 扩展 │ IntelliJ 插件 │ 本地文件夹 │ GitHub 仓库 │
└───────────────┬──────────────┬───────────────┬──────────────┬────────┘
                │              │               │              │
                └──────────────┴───────┬───────┴──────────────┘
                                       ▼
                          统一扫描快照 ScanSnapshot
                     （路径/文本/目标行/来源/版本/哈希/是否未保存）
                                       │
┌──────────────────────────── 扫描与 Agent 层 ──────────────────────┐
│ 路径与敏感文件守卫 → 临时隔离快照/索引 → 目标行规则候选（12 条规则）  │
│ → Planner（可选 LLM）→ Reviewer（可选 LLM + 只读工具）              │
│ → Evidence Verifier（行号/引文/作用域重新校验）→ Reporter（确定性）  │
│ → 逐行状态/事件流 + 最终报告                                        │
└───────────────────────────────┬───────────────────────────────────┘
                                ▼
┌──────────────────────────── 展示与交互层 ─────────────────────────┐
│ 本地 Web 工作台（进度、代码高亮、问题列表、证据、Agent 时间线）       │
│ WebSocket/SSE 事件；HTTP 结果查询；IDE Bridge 跳转命令             │
└───────────────────────────────────────────────────────────────────┘
```

关键点：

- 所有来源最终都变成同一个“扫描快照”，后面的规则、Verifier、Reporter 只依赖快照，不关心来源是 IDE 还是 GitHub；
- 前端只和本地 FastAPI 通信，由后端做快照、规则、工具和 LLM 调用；
- 扫描进度通过事件流逐步推送给前端，而不是等全部结束才返回一个文件。

#### 4.2.2 统一扫描输入：ScanSnapshot

每个扫描任务生成一个 `scan_id`，保存以下元数据（不默认保存源码全文到 SQLite）：

| 字段 | 含义 | 示例/说明 |
| --- | --- | --- |
| `scan_id` | 本次扫描唯一 ID | 用于查询状态、结果、取消 |
| `source` | 来源类型 | `ide_vscode` / `ide_intellij` / `local_folder` / `github_repo` / `diff_file` / `git_range` |
| `repo` / `project_root` | 仓库或项目标识 | GitHub 用 `owner/repo`；本地只记录用户选择后的路径标识，不向前端泄露其他路径 |
| `revision` | 代码版本 | git commit SHA / 分支；IDE 文档版本或内容 hash；diff 的 base/head |
| `file_path` | 仓库相对路径 | 统一 POSIX 路径；IDE 通过项目根计算 |
| `content_hash` | 内容 SHA-256 | 用于判断扫描结果是否已过期 |
| `is_dirty` | 是否含未保存修改 | IDE 为 true 时以内存文档文本为准 |
| `target_scope` | 检查范围 | `whole_file` / `selection` / `changed_lines` / `folder` / `repository` |
| `target_lines` | 目标行集合 | 整文件为全部行；选区为选区范围；PR diff 为新增/修改行 |
| `lines` | 快照行文本 | 只存在后端临时 workspace 或内存中，不默认写入数据库 |
| `language` | 语言/文件类型 | 当前规则主要支持 Java 和 MyBatis XML；其他类型标注“暂不支持规则扫描” |
| `created_at` / `expires_at` | 生命周期 | 临时快照在任务结束后清理 |

范围处理规则：

- `diff_file` / `git_range`：完全沿用现有行为，目标行是 diff 的新增/修改行；
- `selection` / `whole_file` / `local_folder` / `github_repo`：目标行是用户选择的整文件、选区或仓库内支持的文件行；规则引擎需要一个“目标行模式”，不能因为不是 diff 就不检查；
- 对非目标语言/非 Java/XML 文件，明确显示“已跳过，原因：当前规则只支持 Java/MyBatis XML 等”，不能显示为“检查通过”。

#### 4.2.3 “逐行排查”的具体执行流程

对 IDE 当前文件、本地文件夹、GitHub 仓库和 diff 使用同一条流水线：

1. **准备快照**：从 IDE 扩展/插件或 GitHub 获取源码，做路径规范化、大小/文件数限制、敏感文件和生成文件过滤；计算内容 hash；建立只读临时 workspace（或内存快照）。
2. **建索引和上下文**：复用 `index/` 为 Java/XML/配置建立 AST/XML/索引；复用 BM25/关系图准备相邻上下文；不编译、不执行代码。
3. **规则逐文件预扫**：对每个支持文件，在目标行范围内运行 12 条规则，产生 `Candidate`；对每个文件记录“已检查行数、候选数、跳过行数、跳过原因”。
4. **按文件/批次规划**：复用 Planner 对候选分组排序；无候选的文件直接进入“无命中”状态，避免无意义调用 LLM。
5. **Reviewer 复核**：选择离线 stub 或 live LLM；Reviewer 只能通过 Gateway 调用白名单只读工具（`read_file`、`query_ast`、`search_code`、`run_rule`），不能读任意路径、不能执行命令；工具调用次数和上下文预算沿用现有上限。
6. **证据校验**：Verifier 针对当前扫描快照重新检查路径、行号范围、目标行相交、引文子串、置信度和规则/严重级别；伪造或越界的 finding 被丢弃并记录原因。
7. **生成结果与事件**：Reporter 生成兼容现有报告结构的 `Report`；同时输出每个文件的逐行状态和最终汇总；前端实时展示阶段、进度和 finding。
8. **完成/降级/失败**：输出状态必须区分 `completed`、`degraded`、`failed`、`cancelled`，失败或降级要给出原因和建议动作。

##### 扫描模式

| 模式 | 说明 | 适用场景 | 默认 |
| --- | --- | --- | --- |
| 规则快扫 | 只用现有 12 条确定性规则扫描目标行；不调用 LLM；快、可复现、免费 | IDE 当前文件、快速检查、无 API Key | 是 |
| 规则 + LLM 复核 | 先用规则产出候选，再用 Planner/Reviewer（离线 stub 或 live LLM）复核候选与必要上下文 | 想验证候选、生成更完整解释；已有 Key | 可选 |
| 全行 LLM 深审（实验） | 把目标文件按行块切分，逐块让 LLM 检查并受预算/行数上限约束 | 规则覆盖范围之外的问题探索；成本高、延迟大 | P3 才考虑，默认关闭 |

必须向用户解释清楚：**“逐行检查”不等于“每行都调用大模型”**。规则快扫可以做到覆盖所有目标行、成本低且稳定；LLM 复核聚焦规则候选和上下文，避免每行一次请求导致费用和延迟失控。后续若做“全行 LLM 深审”，必须单独标注为实验模式，并显示 token/成本/取消状态。界面上的“已检查”应理解为“已按当前启用的规则/模型检查，未命中当前规则”，不能表述为“绝对无缺陷”。

##### 逐行状态定义

| 状态 | 界面含义 | 颜色建议 |
| --- | --- | --- |
| `pending` | 还未开始检查 | 灰色 |
| `scanning` | 正在检查当前行/区块 | 蓝色进度 |
| `clean` | 已检查，当前规则/模型未发现问题 | 绿色或普通背景 + 勾选标记 |
| `candidate` | 规则命中候选，等待 Agent/Verifier 确认 | 黄色 |
| `confirmed` | 通过 Verifier 的最终 finding | 按严重级别着色（红/橙/黄） |
| `rejected` | 曾有候选但被 Verifier 丢弃/模型放弃 | 灰色删除线或“已排除”徽标 |
| `skipped` | 未检查，例如非支持语言、敏感文件、生成文件、超出大小/行数限制 | 灰色斜纹并显示原因 |
| `error` | 读取或执行失败 | 红色错误标记 |

每个文件的进度条显示：`目标行数 / 已检查行数 / 候选数 / 已确认 finding 数 / 跳过数`；页面顶部显示扫描总进度、当前阶段、耗时、当前使用的后端（离线 stub 或 live 模型名）、token/成本（如使用 live）。

#### 4.2.4 IDE 接入方案（VS Code 与 IntelliJ IDEA）

##### 基本原则：读“文档内容”，不做屏幕 OCR

“屏幕上打开的 IDE 中的代码”定义为：当前活动编辑器/用户选中的文件内容、选区或光标行、项目根目录，以及**包括未保存修改在内的文档文本**。推荐通过 IDE 扩展/插件读取，不采用截图识别：

- 截图无法准确拿到文件路径、未保存变更和真实行号；
- 截图可能把无关窗口、密钥和隐私内容带入；
- 无法稳定实现“点击问题跳回正确行”。

##### IDE Bridge 本地桥接协议

- 后端在 `127.0.0.1` 上提供一个仅本机可用的 WebSocket/HTTP 桥接入口，使用一次性/本地 token 鉴权；
- VS Code 扩展和 IntelliJ 插件启动后连接该入口，上报能力（IDE 类型、项目、版本、当前活动文件路径）；
- 只有用户点击“扫描当前文件/扫描选区”时才发送文档内容；不默认持续上传编辑内容；
- 界面显示“IDE 已连接/当前文件/是否未保存/内容 hash”；用户编辑后，当前结果自动标记“已过期”，可一键重新扫描；
- 后端需要“跳转到 IDE”时，通过桥接发送 `jump_to(file, line)`；未连接时提供降级命令。

协议消息草案（实现时再定具体字段名）：

| 消息 | 方向 | 作用 |
| --- | --- | --- |
| `hello` / `capabilities` | IDE → 后端 | 注册插件、IDE 类型、项目根、支持的能力 |
| `active_context` | IDE → 后端 | 活动文件相对路径、文档版本、是否未保存、选区/光标行（不含全文） |
| `scan_current_file` / `scan_selection` | IDE → 后端 | 用户触发扫描并附带当前文档文本（包括未保存内容）和行范围 |
| `jump_to` | 后端 → IDE | 打开文件并定位到第 N 行、高亮范围 |
| `ping` / `pong` | 双向 | 连接状态、超时检测 |

##### VS Code 扩展（优先做，成本较低）

- 在 VS Code 扩展中提供命令面板和编辑器右键菜单：“RepoGuard：扫描当前文件”“RepoGuard：扫描选区”；
- 使用 VS Code 扩展 API 读取 `TextDocument.getText()`（可拿到未保存内容）、`uri.fsPath`、`workspaceFolder`、`selection`，记录 `document.version`；
- 显示方式：优先在本地 Web 工作台展示；扩展内可额外使用 Diagnostics/装饰显示问题行、悬停查看证据；
- 跳转：收到 `jump_to` 后使用 `window.showTextDocument` 定位到 `Position(line-1, 0)` 并调用 `revealRange`；
- 扩展只连接 `127.0.0.1`，不向远程发送源码；扩展本身不做审查逻辑，只做桥接和定位。

##### IntelliJ IDEA 插件（第二个 IDE，工作量高于 VS Code）

- 使用 IntelliJ Platform 插件（Kotlin/Java）实现一个工具窗口或 Action；
- 读取当前编辑器的 `VirtualFile` 路径、`Document` 文本（包含未保存修改）、项目根、`SelectionModel` 选区/光标行；
- 通过同一本地桥接协议发送扫描请求；收到 `jump_to` 时使用 `OpenFileDescriptor(project, virtualFile, line-1, column-1).navigate(true)` 打开并定位；
- 不修改用户文件内容；不调用构建/运行配置；
- 降级：插件尚未安装时，允许先使用“本地项目文件夹扫描”，并通过 JetBrains 命令行/URI 或 IDE 外部工具尝试打开文件行；该降级方式不能保证读取未保存内容，界面上要明确提示“未连接 IntelliJ 插件，只扫描了磁盘文件”。

##### 未安装插件时的可用降级

- 本地文件夹模式：用户在界面选择项目文件夹（或输入路径并确认授权），后端用 `index` + 规则扫描文件，结果可显示并导出；跳转通过 `code -g <file>:<line>`（VS Code）或 JetBrains 可用的命令行/URI 尝试实现；失败时提供“复制文件路径:行号”按钮；
- 明确标注降级模式的限制：无法感知未保存修改，不能自动定位到 IDE 中的未保存文件，不能替代插件体验。

#### 4.2.5 GitHub repository 代码接入方案

目标：用户可以在界面输入 GitHub 仓库（如 `owner/repo` 或仓库 URL），选择分支/commit/PR，浏览文件树并对所选文件/整个仓库运行逐行检查。

现有能力与缺口：

- 可复用：`webhook/github.py` 的 `GitHubAppAuth`（App JWT、installation token 缓存）、`webhook/github_api.py` 的认证/重试基础、`contents: read` 权限、`index/` 本地索引和规则引擎；
- 需新增：仓库元数据/分支/commit/目录树查询、仓库内容获取到隔离临时目录、GitHub 仓库扫描任务和状态接口；当前 `worker` 只拉取 PR diff，不拉取完整仓库。

两种模式：

1. **公开仓库**：无需用户 token，可先通过 GitHub API 获取仓库树和默认分支/指定分支内容，或使用固定参数浅克隆（`--depth 1`、`shell=False`、禁止 submodule/LFS 大文件）到系统临时隔离目录；注意未认证 API 有速率限制，界面要显示“限流/请配置 GitHub 登录”的提示。
2. **私有仓库**：优先复用 GitHub App（安装到目标仓库，使用 `contents: read` installation token）；也允许用户提供 PAT（个人访问令牌），但必须保存在本地安全位置（环境变量/系统凭据存储/本地 secrets 文件），前端只显示“已配置”，不回显完整 token，不写日志、不写 SQLite、不写 localStorage。

扫描流程：

1. 用户输入仓库、分支/commit（默认分支可自动读取），选择“整个仓库”或“指定目录/文件”；
2. 后端校验仓库标识，记录目标 commit SHA；用固定命令/API 下载到临时目录（不执行任何仓库脚本、不编译、不安装依赖）；
3. 复用现有文件守卫：排除 `.git`、构建产物、`node_modules`、二进制、敏感文件，仅保留支持扫描的文件（首期 Java/MyBatis XML/配置）；
4. 建立索引并生成 `ScanSnapshot`，对目标行运行规则快扫；如选择 live 复核，则走同一条 Agent 流水线；
5. 前端显示文件树、当前文件/行、进度、报告；finding 点击定位到代码查看器对应行；
6. 任务结束/取消后删除临时仓库副本；报告按现有原则只保存元数据与 finding，不保存完整源码/仓库快照（用户主动导出除外）。

限制与失败提示：

- 默认限制支持文件数、单文件大小和总扫描行数（可配置）；超限时明确显示跳过的文件和原因，不静默忽略；
- GitHub 404（仓库不存在/无权限）、403/429（权限或限流）、网络超时、默认分支变化都要给出可操作提示；
- 显示扫描时的 commit SHA；仓库在扫描期间发生变化时标记结果过期，不声称对“最新代码”有效；
- 不自动 clone 任意 URL 以外的地址；只接受合法的 GitHub 仓库标识/URL，防止任意 git 协议/命令注入。

#### 4.2.6 结果模型、事件流与持久化

### 结果结构

- 复用现有 `report.json` 的核心字段：`run_id`、repo、base/head、`status`、`degraded`、`degrade_reason`、`findings`、`metrics`、`model`、`prompt_hash`；
- 新增 `scan` 包装层（不破坏现有 `/review` 和 CLI 报告 Schema）：`scan_id`、`source`、`scope`、`revision`、`file_progress`、`line_coverage`、`agent_steps`、`cancelled` 等；
- 每个 finding 继续保留：`rule_id`、`category`、`severity`、`file_path`、`line_start`、`line_end`、`title`、`evidence`、`evidence_refs`、`suggestion`、`confidence`、`source`、`status`；新增来源字段用于界面展示（如 `snapshot_hash`、`scan_source`），旧字段保持兼容。

### 扫描任务状态

```text
queued → preparing → indexing → scanning → verifying → completed
                                  │            │
                                  ├→ cancelled │
                                  └→ degraded / failed
```

界面在每个阶段显示当前文件/批次、已检查行数、预计剩余时间或当前耗时；取消操作在文件/批次边界生效，并清理临时快照。

### 事件流（供 WebSocket/SSE 推送）

| 事件 | 关键数据 | 用途 |
| --- | --- | --- |
| `scan_started` | `scan_id`、来源、范围、目标后端 | 初始化界面，显示离线/live 标签 |
| `file_started` | 相对路径、总行数、目标行范围 | 更新文件列表和代码查看器 |
| `file_progress` | 已检查行/总行、当前行范围 | 更新进度条、行状态（可合并节流） |
| `candidate_found` | 规则、行区间、标题 | 高亮候选行（未确认，黄色） |
| `agent_step` | Planner/Reviewer/工具名/预算/耗时 | 更新 Agent 时间线 |
| `finding_verified` / `finding_rejected` | finding 摘要或拒绝原因 | 高亮确认行、显示丢弃原因 |
| `file_completed` | 文件统计、跳过原因 | 标记文件完成/跳过 |
| `scan_completed` | 总统计、报告 ID、降级/失败原因 | 展示最终结果和导出按钮 |
| `scan_cancelled` / `error` | 原因、建议动作 | 明确结束状态，不留下假进度 |

事件中不传输无关源码和密钥；日志/审计只记录元数据。

#### 4.2.7 安全与权限边界

| 风险 | 设计控制 |
| --- | --- |
| 本地界面被其他网页调用 | 默认只绑定 `127.0.0.1`；使用本地会话 token + `Origin`/`Host` 校验；不接受任意跨站请求；非 localhost 绑定沿用现有 API Key 约束 |
| 任意路径读取 | 本地文件夹/GitHub 仓库必须由用户显式选择或输入；后端校验路径/仓库标识；不把用户输入的任意路径直接传给 `read_file` |
| 敏感文件/密钥外泄 | 沿用并扩展 `ingest/guards.py`、`tools/repo_tools.py` 的敏感/生成/二进制文件过滤与脱敏；IDE 未保存内容不上传到云端（除非用户选择 live 模型且只发送必要上下文）；日志/接口/数据库不保存密钥 |
| 提示注入 | 继续使用 `<untrusted_data>` 包装代码和工具结果；代码注释/字符串视为数据；模型输出必须通过 Schema 和 Verifier |
| 工具越权/执行代码 | 保持 5 个只读工具白名单；路径 jail、响应上限、超时、调用预算；不提供运行 shell、写文件、编译/安装依赖、自动修复 |
| GitHub 凭据泄漏 | App 私钥只从仓库外路径读取到内存；installation token 不落盘；PAT 存本地安全存储并脱敏显示；不写入日志/SQLite/前端持久化 |
| IDE 连接伪造 | 桥接 token 每次启动生成/绑定本地会话；只接受本机回环连接；插件显示连接目标；不监听公网 |
| 过期结果误导 | 保存 `content_hash`/commit SHA/文档版本；IDE 编辑或 GitHub 仓库刷新后提示“结果已过期”，不继续显示为最新结论 |

---

## 5. 界面与启动设计

### 5.1 总体形态：本地 Web 工作台优先，桌面壳后置

建议第一步做成**本地 Web 工作台**：

- 后端：FastAPI（复用现有 `src/repoguard/api/`，增加 UI 静态资源、扫描任务、状态、事件流、IDE Bridge、GitHub 仓库服务）；
- 前端：浏览器访问 `http://127.0.0.1:<port>/`；前端不直接读文件系统、不直接访问 GitHub/LLM；
- 启动：新增 `repoguard ui` 命令和 `start.bat`（Windows）/`start.sh`（macOS/Linux）启动脚本；
- 后续 P3 再评估 Tauri/Electron/pywebview 桌面壳（托盘、原生文件夹选择、自动更新），不把桌面壳作为第一阶段前置条件。

原因：项目已有完整 FastAPI 和 SQLite；本地 Web UI 跨平台、开发成本低、易于测试；IDE 扩展/插件只需要连接本地 WebSocket 即可复用同一后端。Docker 模式仍然保留，但“读取本机 IDE 当前文件”应以本地 Python 模式为主（容器内访问宿主 IDE 文件和插件连接更复杂）。

### 5.2 一键启动设计

#### 启动入口

- 新命令：`repoguard ui`（设计目标，**当前尚未实现**）；
- Windows：仓库根目录 `start.bat`，可双击运行；
- macOS/Linux：`start.sh`；
- 保留现有 `repoguard serve`、`repoguard review` 等命令不变；Docker Compose 不变。

#### 启动流程（本地模式）

1. **环境检查**：检测 Python 版本是否为 3.12/3.13；不存在 `.venv` 时创建；检查项目是否已安装（通过版本标记或导入检查），缺失时执行安装；
2. **配置准备**：若没有 `.env`，从 `.env.example` 生成默认配置，并自动生成一个随机 `REPOGUARD_API_KEY`（仅写入本地 `.env`，不回显到日志）；已有配置不覆盖；
3. **加载配置**：启动器读取 `.env` 和当前进程环境变量，按“进程环境 > `.env` > 默认值”的优先级注入子进程；界面设置修改配置时写入本地 `.env` 或安全存储，并提示需要重启的服务；
4. **端口与单实例检查**：默认尝试 `127.0.0.1:8000`，被占用时自动尝试后续端口或提示选择；检测已有 RepoGuard 实例，避免重复启动；
5. **启动核心服务**：启动 FastAPI + UI；等待 `/health` 成功；把 PID、端口、启动时间写入 `.repoguard/run/`，日志写入 `.repoguard/logs/`；
6. **打开浏览器**：自动打开 `http://127.0.0.1:<port>/`，进入启动中心；
7. **按需启动可选服务**：前端读取状态中心，根据配置显示 Worker、LLM、GitHub、MCP 等卡片；用户点击启动时再由后端启动对应子进程/任务；
8. **停止**：页面“停止所有服务”或关闭启动脚本时，按顺序停止 Worker/任务/API，清理 PID 和临时快照；不删除用户数据库和报告。

#### 配置与密钥

- `.env` 只存在本地并保持 gitignore；启动器/界面不把 key 写进前端日志、SQLite 或报告；
- LLM 设置项：provider、model、base URL、API Key（密码框，只显示掩码）、温度、超时、输入/输出价格；提供“测试连接”按钮（调用最小请求并显示成功/失败原因，不把 Key 回显）；
- GitHub 设置项：App ID、私钥路径（文件选择/校验可读）、Webhook secret、allowlist；PAT 如使用则放本地安全存储；显示配置是否齐全，而不是让用户自己猜；
- 缺失配置时的状态：`未配置（缺少 REPOGUARD_LLM_API_KEY）`、`未配置（缺少 GitHub App 私钥）` 等，而不是直接报错退出；
- 对 `live_llm_configured` 的改进：界面/后端 readiness 至少检查 provider/model/key（或明确的本地无 Key 配置），并通过测试连接验证，而不是只看模型名。

#### 本地模式与 Docker 模式

| 模式 | 启动方式 | 适用场景 | 注意 |
| --- | --- | --- | --- |
| 本地 Python 模式（默认） | `start.bat` / `start.sh` / `repoguard ui` | 使用 IDE 当前文件、本地文件夹扫描、快速体验 | 启动器可直接管理本机进程与 IDE 桥接 |
| Docker Compose 模式 | `docker compose up -d --build` / `--profile github` | API、GitHub Worker、服务器部署 | 容器读取宿主机 IDE 文件需要额外挂载/桥接，不作为 IDE 扫描首选；本机 Docker 不可用时显示原因和部署文档链接 |

### 5.3 界面信息架构

顶部栏始终显示：RepoGuard 版本、当前模式（离线 stub/真实 LLM）、当前扫描任务状态、连接状态（IDE/API/数据库）、帮助/文档入口。

左侧导航建议：

1. **启动中心（首页）**
2. **代码扫描**
3. **历史记录/报告**
4. **评测**
5. **索引**
6. **GitHub 与 Worker**
7. **MCP 集成**
8. **设置**

#### 首页：启动中心

用卡片显示每个功能的当前状态和可执行操作：

- **本地服务（API + 界面）**：运行中/端口/版本/启动时间/健康检查；提供重启、查看日志；
- **SQLite**：数据库路径、可用状态、已有报告数；
- **大模型**：`离线 stub` 或 `真实 LLM：provider/model`；是否配置齐全；测试连接；
- **IDE Bridge**：未连接/VS Code 已连接/IntelliJ 已连接；当前文件；刷新连接；
- **GitHub App / Webhook**：App 已配置？Webhook 已配置？allowlist 数量；未配置时显示缺失项；
- **Worker / 任务队列**：运行中/已停止/未配置；队列表格（queued/running/succeeded/failed/superseded）；启动/停止/单次执行；
- **索引**：最近构建时间、文件统计、缓存路径；
- **MCP**：外部客户端配置状态/复制配置入口；
- **Docker**：是否检测到 Docker、Compose 是否可用（可选信息）。

每个卡片都有“为什么不可用”的一句话提示，例如“Worker 未配置：缺少 GitHub App ID/私钥，请到设置页填写”。

#### 页面：代码扫描（核心页面）

布局建议（桌面浏览器）：

```text
┌────────────────────────────────────────────────────────────────────┐
│ 顶部：来源选择 | 范围 | 规则/模式（离线/真实 LLM） | 开始 | 取消   │
├───────────────┬──────────────────────────────────┬─────────────────┤
│ 左侧           │ 中间：代码查看器                  │ 右侧             │
│ 文件/目录树     │ 行号 + 语法高亮 + 逐行状态色       │ Finding 详情      │
│ 目标文件列表    │ 当前扫描行/行状态/问题行           │ - 规则/级别/标题  │
│ 进度/统计       │ 可点击问题行                       │ - 证据/引文/建议  │
│                │                                  │ - 置信度/模型信息  │
│                │                                  │ - 定位到 IDE /导出 │
│                │                                  │ Agent 时间线      │
├───────────────┴──────────────────────────────────┴─────────────────┤
│ 底部状态栏：阶段 | 文件 x/y | 已检查行 z/total | 耗时 | 降级/错误提示 │
└────────────────────────────────────────────────────────────────────┘
```

来源选择区支持四类入口：

- **IDE 当前文件/选区**：显示连接的 IDE、文件路径、是否未保存、选区行范围；按钮“扫描当前文件/扫描选区”；未连接时说明如何安装/连接扩展；
- **本地文件夹/文件**：原生目录选择或路径输入（明确授权提示）；可勾选“扫描整个文件夹/仅支持语言”；
- **GitHub 仓库**：输入 `owner/repo` 或 URL，选择分支/commit/目录；显示“公开仓库”或“使用 GitHub App/Token”状态；
- **本地 diff / git PR**：上传/选择 `.diff` 文件，或填写本地仓库路径和 base/head，兼容现有功能。

扫描选项区：

- 规则选择：默认全选 12 条，可按类别/规则 ID 过滤；
- 模式：`规则快扫`（离线，推荐默认）或 `规则 + LLM 复核`；若选择后者但未配置 live，明确提示将使用离线 stub 或要求先配置；
- 范围：整文件/选区/变更行/文件夹/仓库；
- `max_findings`、live 模式下的预算上限（CNY，参考 eval 的 `--max-cost-cny` 思路，在批次之间检查和停止）；
- 开始/暂停/取消按钮。

代码查看器：

- 行号从 1 开始，显示目标行、未保存标记和内容 hash 短码；
- 行背景色对应 4.2.3 的状态图例；右侧边栏列出 findings，点击定位到行并展开证据；
- 对“跳过”行显示原因 tooltip（例如“非 Java/XML，当前规则不支持”）；
- 空结果不能显示空白页：显示“已检查 X 行，未命中当前规则；跳过 Y 行”以及覆盖统计。

Finding 详情：

- 规则 ID、严重级别、类别、文件:行号范围、标题；
- `evidence`、`evidence_refs`（真实引文）、`suggestion`、`confidence`、`source`（rule/rule+llm/fallback/llm）、模型与 Prompt hash（折叠）；
- 操作：**在 IDE 中定位**、接受/误报/忽略（复用现有反馈模型；反馈只统计，不自动改规则）、复制路径和行号、查看原始 JSON；
- **Agent 时间线**：展示 Planner 分组、Reviewer 批次、工具调用（工具名、参数摘要、耗时，不展示敏感内容）、Verifier 丢弃原因、Reporter 去重/截断信息。没有工具调用时显示“仅规则扫描”。

#### 页面：历史记录与报告

- 列表字段：时间、来源（IDE/文件夹/GitHub/diff）、仓库/项目、提交或内容 hash、模式（离线/live）、状态、严重级别统计、耗时、成本；
- 筛选：仓库、严重级别、规则、日期、状态；
- 点击查看详情：复用扫描结果页面（只读）；支持导出 Markdown/JSON；
- 反馈统计：展示各规则 accepted/false_positive/ignored 数量和比例，始终显示“仅统计，不自动修改规则”。

#### 页面：评测

- 选项：数据集（默认 `eval/cases_v1.jsonl`）、split（`dev`/`val`；`test` 灰显并提示冻结集不可调参）、模式（rules/agent）、后端（offline/live）、`max_findings`、`max-cost-cny`；
- 运行前预检：数据集存在、live 配置是否完整、预算是否合理；
- 过程：显示当前 case 进度、已处理数量、成本累计、取消；
- 结果：展示 F1、Recall、Severe Recall、FP、P95、成本、降级/丢弃、失败 case 列表，支持下载现有 JSON/Markdown 报告；明确显示离线 stub 与 live 的区别和 `real_only` 限制。

#### 页面：索引

- 选择仓库根目录和缓存目录；
- 操作：增量更新、强制重建、只输出变更；
- 显示统计：文件数、Java/XML/配置数量、重用/重建/移除/失败数、耗时；
- 不显示源码全文；配置项只显示脱敏值。

#### 页面：GitHub 与 Worker

- GitHub App 配置状态和安装说明链接（`docs/github-app.md`）；
- Webhook 接收/过滤/重复计数（需要新增状态接口，数据来自现有 `webhook_deliveries`/`jobs` 表）；
- 任务队列表格：job id、repo、PR、head SHA、状态、尝试次数、最后错误摘要；
- Worker 启停：仅配置完整时可启动；没有配置时禁用并显示缺失项；
- Webhook 公网地址提示：说明本地需要 cloudflared/ngrok 或 VPS + Caddy，不在界面中自动开放公网；提供复制 Webhook URL 和部署文档入口。

#### 页面：MCP 集成

- 展示 5 个只读工具及用途：`git_diff`、`read_file`、`query_ast`、`run_rule`、`search_code`；
- 当前 MCP 是 stdio 模式，无法由浏览器直接挂载一个共享长连接；界面提供：
  - 选择仓库根目录；
  - 生成常见 MCP 客户端配置片段（命令、参数、工作目录），一键复制；
  - 一键在当前仓库运行只读工具自检（不执行代码），显示结果摘要；
- 后续如需要真正的常驻 MCP 服务，再增加 HTTP/SSE 传输并纳入启动中心管理。

#### 页面：设置

- LLM 配置（provider/model/base URL/API Key/超时/温度/价格）+ 测试连接；
- GitHub App/Webhook/allowlist/私钥路径；
- API Key、监听地址/端口、diff/文件上限、存储路径；
- 界面显示当前生效配置和来源（环境变量/`.env`/默认值），敏感值只显示是否存在或末几位；
- 保存后提示哪些服务需要重启。

### 5.4 可选启动矩阵

| 功能 | 当前启动方式 | 界面/启动中心设计 | 前置条件 | 状态展示 | 阶段 |
| --- | --- | --- | --- | --- | --- |
| UI + 本地 API | `repoguard serve` | 一键启动默认开启；始终作为核心服务 | Python/依赖/端口 | 运行中、端口、版本、健康、日志 | P0 |
| 规则/Agent 审查 | `repoguard review` | “代码扫描”页直接触发；保存为任务/报告 | 扫描来源、规则/模式 | 队列/准备/扫描/校验/完成/失败/取消 | P0（diff/git）/ P1（文件夹/GitHub） |
| IDE Bridge | 无 | 随 UI 启动本地桥接监听；等待 VS Code/IntelliJ 插件连接 | 安装并打开扩展/插件 | 未连接/已连接/IDE 类型/当前文件 | P2 |
| Worker | `repoguard worker` / Compose profile | 可选开关；启动/停止/重启；显示队列 | GitHub App + 私钥 + 数据库 | 已停止/启动中/运行中/错误/日志 | P2 |
| 实时 LLM | 环境变量 + `--agent-backend live` | 设置页配置 + 测试连接；扫描页可选“规则+LLM 复核” | provider/model/key（必要时 base URL） | 未配置/已配置/测试成功/测试失败/调用中/成本 | P0 状态 + P1 扫描使用 |
| 索引 | `repoguard index` | 独立页面或后台任务，手动触发 | 仓库/文件夹路径授权 | 未运行/运行中/完成/失败 + 统计 | P2 |
| 评测 | `repoguard eval` | 评测页面创建任务，可取消；显示进度和结果 | 数据集、split、模式、live 配置（若 live） | 排队/运行中/完成/失败/预算耗尽 | P2 |
| MCP | `repoguard mcp` | 集成页生成配置、复制命令、自检工具 | 仓库根目录 | 未配置/配置已复制/自检成功/失败 | P2 |
| 反馈统计 | `repoguard feedback stats` / API | 历史/报告页图表与表格 | SQLite、API Key | 实时/刷新 | P1（只读展示） |
| Docker Compose | `docker compose up` | 可选部署模式页：检测 Docker、显示说明/状态；不强制 | Docker Engine、`.env` | 不可用/可用/未运行/运行中/日志 | P2/P3 |

### 5.5 需要新增的后端接口与数据（概念设计）

不改变现有 `/review`、`/feedback` 等接口的语义；为 UI 增加独立命名空间（例如 `/ui/api/...`），默认只绑定本地或与现有 API 一样受鉴权保护：

| 接口（建议） | 方法 | 用途 |
| --- | --- | --- |
| `/ui/api/status` | GET | 聚合服务状态：版本、模型、数据库、GitHub 配置、Worker、队列、IDE 连接、任务、限额（不返回密钥） |
| `/ui/api/reviews` | GET | 分页列出历史报告摘要（需要新增查询，不改数据库核心表） |
| `/ui/api/reviews/{id}` | GET | 复用现有报告或返回扫描详情 |
| `/ui/api/scans` | POST | 创建扫描任务（来源、范围、规则、模式、预算等） |
| `/ui/api/scans/{id}` | GET | 查询扫描状态、统计、报告 ID |
| `/ui/api/scans/{id}/events` | GET（SSE 或 WebSocket） | 订阅进度/Agent 事件流 |
| `/ui/api/scans/{id}/cancel` | POST | 取消扫描并在安全边界清理 |
| `/ui/api/tasks` | GET/POST | 通用后台任务（index/eval/scan）状态与创建 |
| `/ui/api/services/{name}/start|stop|restart` | POST | 启动/停止可选服务（Worker 等）；只允许白名单服务 |
| `/ui/api/services/{name}/logs` | GET | 返回脱敏后的最近日志 |
| `/ui/api/ide/bridge` | WebSocket/HTTP | VS Code/IntelliJ 插件连接、活动上下文、`jump_to` |
| `/ui/api/github/repositories` | GET | 查询仓库元数据/分支/文件树（需要用户授权的 GitHub 凭据） |
| `/ui/api/github/repositories/scan` | POST | 创建 GitHub 仓库扫描任务 |
| `/ui/api/config/llm/test` | POST | 测试 LLM 配置连通性，不回显密钥 |
| `/ui/api/settings` | GET/PUT | 读取/保存非敏感配置；敏感值单独处理并掩码 |
| `/ui/api/feedback/stats` | GET | 复用现有反馈统计，供图表展示 |

数据与存储：

- 现有 SQLite 表继续使用；扫描任务/进度可放内存任务管理器 + 必要的元数据表，临时快照放隔离临时目录，任务结束清理；
- 默认不保存 IDE 未保存文本、完整 GitHub 源码、Webhook 请求正文、LLM 原始请求/响应；
- 如需保存报告详情，沿用最小化原则（finding/evidence_refs/指标即可）；用户主动导出 JSON/Markdown 时才写入文件；
- 新增表或字段必须做迁移兼容（当前 schema `user_version=5`），不能破坏已有数据库。

本地 UI 安全：

- 界面自身使用本地会话 token + `Origin`/`Host` 校验；不把 API Key 放进 URL 参数、日志或前端分析；
- `/ui/api/services/*` 只允许启动/停止白名单子进程，拒绝任意命令；
- 静态资源由项目提供，不加载远程脚本；外链使用 `rel="noopener noreferrer"`；
- 任何“选择本地文件夹/文件”的请求都必须来自用户在本地界面上的明确操作，后端记录审计摘要。

### 5.6 兼容性设计

- 现有 CLI 的 `review`、`eval`、`serve`、`worker`、`index`、`mcp`、`feedback stats` 命令和输出格式保持兼容；
- 现有 `POST /review`、`GET /review/{id}`、反馈 API、Webhook 状态码和安全限制不变；
- 现有 report JSON Schema 不被破坏：新模式用 `scan` 包装层或新增独立 schema 扩展，不强迫旧消费者改字段；
- 现有 `.env.example`、Docker Compose、CI 工作流继续可用；`start.bat`/`repoguard ui` 只是新增入口；
- 已有 524 项离线测试作为回归基线，新增扫描、IDE 桥接、GitHub 获取、UI API 需补对应测试。

---

## 6. 优先级与验收标准

### 6.1 分期优先级

| 阶段 | 目标 | 包含内容 | 依赖 | 粗略工作量（人日，供排期参考） |
| --- | --- | --- | --- | --- |
| **P0 基础可用** | 先做到“一键启动 + 图形界面查看现有审查结果” | `repoguard ui` + 启动脚本；自动环境/配置引导；启动中心；状态 API；本地 diff/git 审查表单；报告查看/历史列表；离线/live 状态标识；本地 UI 安全基线 | 现有 CLI/API/SQLite 可复用 | 3～5 |
| **P1 核心扫描** | 让“逐行排查”真正落地（不含复杂 IDE 插件） | 统一 ScanSnapshot/事件流/行状态；本地文件夹扫描；VS Code 插件；公共 GitHub 仓库获取与扫描；代码查看器/行高亮/finding 详情/导出；反馈操作；基础进度/取消 | P0 | 6～9 |
| **P2 完整体验** | 覆盖 IntelliJ 和可选功能启动 | IntelliJ 插件（活动文件/未保存/选区/跳转）；GitHub 私有仓库（App/PAT）；启动中心管理 Worker（启停/队列/日志）；eval/index 任务页面；MCP 配置助手；LLM 设置/测试连接；live 调用预算显示 | P1 | 8～12 |
| **P3 增强扩展** | 打磨与扩展 | 桌面壳/安装包/托盘；内部 skill 适配层；全行 LLM 深审实验（带严格预算）；更多语言/规则技能；Docker 管理页面；图表对比/质量看板；自动更新 | P2 | 持续迭代 |

工作量只是用于比较优先级的初步估算，实际排期需在确认 UI 技术栈、IntelliJ 插件分发方式和 GitHub 认证方式后细化；不建议在 P0 同时做 IntelliJ 插件和全行 LLM 深审，否则风险集中且难以验收。

### 6.2 P0 验收标准

1. **一键启动**
   - 在已安装 Python 3.12/3.13 的 Windows 机器上，双击 `start.bat` 或执行一条命令，能自动创建/复用 `.venv`、安装依赖（若缺失）、生成不覆盖已有 `.env` 的本地配置、启动服务并打开浏览器；
   - 用户不需要手动 `activate`、不需要手动 `export` 环境变量、不需要手动设置 `PYTHONUTF8` 才能看到界面；
   - 打开后首页显示 UI/API 运行状态、端口、版本、SQLite 状态、离线/LLM 状态；`curl /health` 返回 200；
   - 停止服务后进程退出，不遗留占用端口的后台进程；端口被占用时有自动换端口或明确提示。
2. **可选启动与状态**
   - 未配置 GitHub App 时 Worker 卡片显示“未配置”及缺失项，点击启动不会导致整个应用崩溃；
   - 未配置 LLM 时明确显示“离线 stub”，不显示“真实模型已就绪”；
   - 提供日志查看入口（仅脱敏摘要），不出现 API Key、PEM、Webhook secret。
3. **现有审查图形化**
   - 在界面选择 `eval/diffs/d-pos-01.diff` 或本地 git 仓库 base/head，能运行审查并展示 Markdown 等价的内容（严重级别、finding、证据、建议）；
   - 结果页面可筛选/查看详情，并导出 JSON/Markdown；
   - 历史记录页面能列出已有报告（无需手动复制 `run_id`），刷新后仍可读取 SQLite 中的记录。
4. **安全与回归**
   - 本地 UI 接口有本机 token/Origin 校验；不能通过 UI 请求任意服务器路径或任意命令；
   - 现有 CLI `review/serve/worker/eval/index/mcp/feedback` 行为不变；
   - 现有离线测试全部通过（当前基线 524 passed，89% 覆盖率），ruff 与 compileall 通过；新增 P0 接口/启动器测试通过。

### 6.3 P1 验收标准（可视化扫描核心）

1. **逐行规则扫描**
   - 选择一个本地 Java 项目文件夹，包含 `fixtures/java-fixture-repo` 或同类夹具，能扫描整文件/选区/文件夹；
   - 对包含 TX-001 的 Java 文件（例如 `eval/diffs/d-pos-01.diff` 对应内容），离线规则快扫能在正确行号报告 finding；
   - 对没有命中的文件，界面显示“已检查行数/总行数/0 个 finding”，不是空白页；对 XML/非支持文件显示跳过原因；
   - 支持取消扫描，取消后状态为 `cancelled`，临时快照清理，不残留运行中任务。
2. **VS Code 插件**
   - 在 VS Code 中打开一个 Java 文件，修改内容但**不保存**；
   - 点击扩展命令“扫描当前文件”后，界面显示该文件路径、“未保存”标记、准确行数，并基于未保存内容给出正确结果（磁盘文件仍是旧内容也能证明读取的是编辑器缓冲区）；
   - 在界面点击 finding 的“在 IDE 中定位”，VS Code 自动打开对应文件并定位到准确行；
   - 在扫描过程中继续编辑文件，界面能提示“内容已变更/结果过期”，不会继续把旧结果当成当前版本；
   - 插件不扫描时不发送源码；未连接插件时本地文件夹扫描仍可用并明确提示降级。
3. **GitHub 公共仓库**
   - 输入公开的测试仓库（例如本仓库或包含 Java 夹具的小型公开仓库），选择默认分支/指定 commit；
   - 显示 commit SHA、支持的文件树和扫描范围；能完成整仓库/指定目录的规则扫描；
   - finding 的文件路径和行号与所显示的仓库 commit 一致；点击在代码查看器中定位正确；
   - GitHub 限流、404、网络超时、仓库过大时显示明确错误/跳过原因，不显示假进度；
   - 扫描结束或取消后临时克隆目录被清理；不在 SQLite/日志中保存完整仓库源码。
4. **结果与过程展示**
   - 扫描时能看到阶段进度、文件/行覆盖、候选/确认/排除数量；流式事件不卡死页面；
   - 每条 finding 包含现有报告要求的证据/引用/建议/置信度；Verifier 丢弃时能在 Agent 时间线看到原因；
   - 离线 stub 与 live LLM 在界面标签、报告导出中明确区分；live 模式显示 token、成本、耗时，并支持设置本次扫描的预算上限；
   - 界面可执行接受/误报/忽略操作，写入现有反馈模型，统计页显示结果，并明确 `auto_rule_changes=false`。

### 6.4 P2 验收标准（IDE 与可选功能）

1. **IntelliJ IDEA 插件**
   - 在 IntelliJ IDEA 中打开 Java 文件，修改但不保存；通过插件触发“扫描当前文件/扫描选区”；
   - 本地工作台显示连接状态、文件路径、未保存标记和准确行范围；规则结果行号正确；
   - 从界面点击“在 IDEA 中定位”可打开文件并跳转到指定行；
   - 插件未安装时，本地文件夹扫描仍可用，界面明确提示“未连接 IntelliJ 插件，仅扫描磁盘文件”；
   - 插件连接必须走本地回环和会话 token，不接受公网连接。
2. **GitHub 私有仓库**
   - 通过 GitHub App（或本地保存的 PAT）访问一个有权限的私有测试仓库，能显示分支/commit 并扫描；无权限仓库返回明确的 403/404 提示；
   - token/PAT/私钥不出现在界面明文、日志、报告、SQLite 或浏览器本地存储中；
   - 凭据被撤销/过期时显示配置失效提示，不泄露底层敏感响应。
3. **可选服务管理**
   - Worker 在配置齐全时可从启动中心启动/停止；队列页面能看到 job 状态变化（`queued → running → succeeded/failed/superseded`）和最近错误摘要；
   - eval 页面可运行 `dev`/`val` 的 rules/offline agent 评测并展示结果；live 评测需显式配置 Key 和预算，`test` 需警告确认；
   - index 页面可构建/重建/增量更新索引并显示统计；
   - MCP 页面能正确生成 stdio 配置并完成 5 个只读工具的自检；不提供未经授权的远程 MCP 暴露；
   - 设置页可保存 LLM 配置并测试连接；测试失败时显示可操作原因（缺 Key、URL 错误、超时等），不显示密钥。
4. **回归与兼容**
   - CLI/API/Docker Compose 原有行为保持；旧数据库可正常读取；现有及新增测试通过；
   - 新增安全用例覆盖：路径穿越、敏感文件跳过、IDE token 伪造、GitHub 凭据脱敏、扫描取消、快照过期、事件不泄露源码。

### 6.5 质量、性能与安全验收基线

| 维度 | 验收标准 |
| --- | --- |
| 正确性 | 用现有 12 条规则夹具和 v1 评测集验证：规则快扫的 findings 规则 ID、文件、行号、证据与现有引擎一致；不改变已有评测口径 |
| 回归 | 现有离线测试基线与新增测试全部通过；`ruff check src tests` 和 `compileall` 通过；原有 CLI/API 未被破坏 |
| 性能（目标需实测记录） | 本机开发环境（建议记录 CPU/内存）下，单个 ≤1000 行 Java 文件的离线规则快扫从点击到首屏结果 ≤ 3 秒；≥ 300 行文件进度事件有可见更新；完整仓库扫描不得阻塞 UI，超限时显示跳过原因 |
| 稳定性 | 扫描可取消、可重试；服务崩溃/重启后历史报告仍可读；端口冲突、IDE 断连、GitHub 限流/超时都有明确状态，不静默失败 |
| 安全 | 默认仅监听 `127.0.0.1`；敏感文件/生成文件/二进制跳过；日志、事件、API 响应、SQLite 不包含 API Key、PEM、Webhook secret、PAT、完整源码/未保存内容；不执行仓库代码；提示注入隔离与证据校验保持 |
| 诚实性 | 离线 stub 与真实 LLM 标识、降级/丢弃/截断/跳过原因、预算消耗在界面和报告中都可见；不把规则未命中写成“绝对无缺陷” |

### 6.6 建议验收演示脚本

1. 双击 `start.bat`（或运行 `repoguard ui`），浏览器自动进入启动中心：确认 API、SQLite、离线 stub、GitHub/Worker 状态卡片正确显示；不配置任何 Key 也能启动；
2. 打开“代码扫描”，选择 `eval/diffs/d-pos-01.diff` 运行，结果页显示 TX-001 的正确文件/行号/证据/建议，并导出 Markdown/JSON；
3. 在 VS Code 打开 Java 夹具，制造未保存修改后点击“扫描当前文件”，确认工作台显示未保存标记、逐行进度和 finding；点击“在 IDE 中定位”验证跳转；
4. 在“GitHub 仓库”输入一个公开测试仓库和分支，确认显示 commit SHA、文件树、扫描进度与行级结果；
5. 刷新历史记录，确认 SQLite 中的报告可重新打开；执行一次“误报/忽略”反馈，确认统计变化且规则文件未改变；
6. 在设置页故意填错 LLM Key 并点击测试连接，确认出现明确失败原因且不显示密钥；再使用离线 stub 运行一次，确认界面明确标注“离线，非真实模型”；
7. 停止所有服务，确认端口释放且无残留子进程。

### 6.7 待确认但可先按默认推进的决策

- **首期语言范围**：按现有项目定位，先支持 Java/MyBatis XML 和配置索引；其他语言在界面显示“暂不支持规则扫描”，后续通过 skill 扩展；
- **IDE 模块优先级**：先做 VS Code 扩展（成本低、验证快），再做 IntelliJ 插件；两者共用本地桥接协议；
- **GitHub 认证**：公开仓库免认证；私有仓库优先 GitHub App，PAT 作为可选本地配置；
- **前端技术栈**：不在本设计文档中锁死，选择能支持 SSE/WebSocket、代码高亮和本地打包的轻量方案；后端接口先按本文概念设计稳定下来；
- **UI 与 Docker 的关系**：本地 Python 模式作为“一键启动 + IDE 扫描”默认；Docker 保留用于 API/Worker 部署，不在首期强行把 IDE 读取塞进容器。
