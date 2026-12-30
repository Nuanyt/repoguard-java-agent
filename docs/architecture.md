# RepoGuard 架构说明（MVP v0.1 + V1 T5 GitHub 入口 + P0/P1/P2/P3 本地工作台）

本文档描述 RepoGuard Java/Spring Boot PR 审查 Agent 的组件边界、核心数据流与安全模型，并补充 P1 统一扫描/逐行可视化/IDE Bridge/公开 GitHub 仓库扫描架构、P2 IntelliJ/GitHub 私有仓库/Worker/eval-index/MCP/设置架构与 P3 内置 skills/全行深审实验/只读 Docker 页/质量看板架构。口径与实现状态以仓库当前代码、[`docs/eval-report-v1.md`](eval-report-v1.md)、[`docs/p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`docs/p2-intellij-private-services.md`](p2-intellij-private-services.md)、[`docs/p3-enhancements.md`](p3-enhancements.md) 与 [`docs/test-coverage.md`](test-coverage.md) 为准。

## 1. 目标与设计原则

RepoGuard 针对 Spring/MyBatis 项目中容易被通用审查工具漏掉的高风险模式（事务自调用失效、循环 N+1、`${}` SQL 注入、缓存/锁/MQ/并发/序列化问题），给出**可定位、可复核证据**的审查报告。

设计原则：

1. **确定性 DAG 优先**：diff 解析、规则、检索、校验、报告与评测均为确定性代码；LLM 只负责候选规划与证据复核，不直接写最终报告。
2. **证据先行**：规则输出的是 `Candidate` 而非结论；Reviewer 只能复核传入候选，Verifier 在服务端重新校验路径、行号、引文是否来自真实文件文本。
3. **只读且隔离**：不编译、不运行、不安装候选仓库代码；工具只能访问由 diff head 重建的隔离临时 workspace，默认白名单只暴露只读工具。
4. **失败可见**：任何 LLM 超时、Schema 非法、预算耗尽、报告截断都会在 `status`/`degraded`/`degrade_reason`/`metrics` 中显式体现，不静默伪造结果。
5. **离线可验证**：无 API Key 时使用确定性 `offline` stub 跑通全链路与评测；所有单测/集成测试离线运行。
6. **最小权限与数据最小化**：不保存完整 diff 或源码快照；配置与日志脱敏；API 不接收服务器路径。

## 2. 系统容器与数据流

```mermaid
flowchart LR
    U[用户 / CI] --> CLI[CLI: repoguard]
    U --> API[FastAPI: /review]
    GH[GitHub App / Webhook] --> WH[POST /webhooks/github<br/>HMAC 验签 + 大小上限<br/>事件/allowlist 过滤 + 幂等记录]
    WH --> STORE
    G[GitHub PR / 本地 git diff / diff 文件] --> INGEST

    subgraph CORE[确定性核心]
        INGEST[ingest<br/>diff 解析 + 输入守卫]
        RULES[rules<br/>12 条规则候选]
        INDEX[index<br/>Java AST / XML / 配置索引 + 关系]
        RETRIEVAL[retrieval<br/>BM25 + 一跳扩展 + 上下文打包]
        TOOLS[tools<br/>5 个只读工具 + Gateway + 审计]
        VERIFIER[agents.verifier<br/>Evidence Verifier + 降级编排]
        REPORTER[agents.reporter<br/>去重/排序/Schema 报告]
        EVAL[eval<br/>数据集/匹配/指标/报告]
    end

    subgraph AGENTS[受约束的 Agent 层]
        PLANNER[Planner<br/>候选分组/优先级]
        REVIEWER[Reviewer<br/>有界工具循环]
        LLM[LLMBackend 适配层<br/>OpenAI-compatible / HelloAgents 隔离]
    end

    INGEST --> RULES --> PLANNER --> REVIEWER
    INDEX --> TOOLS
    RETRIEVAL --> TOOLS
    TOOLS --> REVIEWER
    REVIEWER --> LLM
    PLANNER --> LLM
    REVIEWER --> VERIFIER --> REPORTER
    REPORTER --> REPORT[report.json / report.md]
    REPORT --> CLI
    REPORT --> API
    API --> STORE[(SQLite WAL<br/>reports / findings / metrics / feedback / feedback_receipts<br/>webhook_deliveries / jobs / publication_comments)]
    WH -.->|验签后入队| WORKER[ReviewWorker<br/>原子领取 / 租约回收 / 有界重试]
    STORE -.->|jobs| WORKER
    WORKER -.->|拉取 diff 后审查| REVIEWER
    WORKER --> PUBLISHER[GitHubPublisher<br/>HEAD 复核 / 摘要 upsert / 行内评论]
    PUBLISHER -.->|评论状态| STORE
    REPORT --> EVAL
    EVAL --> EVALS[评测报告 JSON / Markdown]
```

一次 `review` 的主链路：

```text
diff / git diff
  → ParsedDiff（head 侧行号与文件快照，过滤敏感/生成/二进制文件）
  → run_rules（12 条确定性规则产出 Candidate）
  → Planner（LLM 可选；失败自动降级为启发式分组）
  → Reviewer（按批调用白名单只读工具，输出受限 JSON）
  → Evidence Verifier（确定性校验 + 重试/回退）
  → Reporter（确定性去重、排序、Top 3 摘要、Schema 校验）
  → report.json + report.md
```

### 2.1 编排与隔离 workspace

`run_agent_review`（`src/repoguard/agents/orchestrator.py`）是 CLI/API 共用入口：

1. 先运行确定性规则（可按 `--rules` / 请求 `rules` 过滤候选）。
2. 仅把 `ParsedDiff` 的 head 侧重构文本写入系统临时目录 `<tmp>/workspace`；任何越出该目录的路径都会在物化前被拒绝。
3. 在临时 workspace 内构建 `RepoGuardTools` 索引与 `InProcessToolGateway`，结束后自动清理临时目录。
4. 合并 Planner/Reviewer 的用量、降级原因与 Prompt hash，交给 Reporter 生成最终报告。

这样 API 即使持有服务器上的其他仓库目录，也不会按用户输入路径读取任意文件；工具调用看到的只是本次 diff 的隔离副本。

### 2.2 P1 统一扫描与逐行可视化链路

```text
IDE 扩展（VS Code，显式触发含未保存缓冲区）/ 本地文件或文件夹 / 公开 GitHub 仓库（固定 commit SHA + 安全解压）
  → 统一只读 ScanSnapshot（内存，文件元数据/内容 hash/目标行/跳过原因；不序列化源码行）
  → ScanManager 有界异步队列（状态机 + 取消/超时/预算/记录上限；SSE 事件缓冲）
  → scan_snapshot
     规则快扫 rules_fast（确定性规则 + 确定性校验/报告，不调用 LLM）
     或 agent_review（离线 stub / live，仅复核规则候选；临时隔离工作区）
  → 逐行状态（pending/scanning/clean/candidate/confirmed/rejected/skipped/error）
  → 报告持久化（既有 review_runs/findings/metrics + 新增 scan_runs 元数据；不存源码）
  → 本地工作台：SSE 进度、只读分块代码查看器（TTL 内存快照）、finding/时间线/反馈
```

P1 组件边界：

- `scan/models.py`、`scan/events.py`、`scan/scanner.py`：统一扫描模型、事件脱敏与有界缓冲、规则快扫/Agent 候选复核、逐行状态与预算降级；
- `scan/sources/local.py`、`scan/sources/common.py`：本地单文件/目录只读遍历、敏感文件不读内容、符号链接越界拒绝、大小/行数/文件数限制与跳过原因；
- `integrations/github_repo.py`：公开 GitHub 仓库元数据/树 inspect、固定 commit SHA 下载 tarball、归档安全检查、内存快照与临时目录清理；
- `scan/manager.py`：有界后台 worker、扫描生命周期、取消/超时、内存源码快照 TTL 与过期清理、历史重建、代码分块与反馈编排；
- `ui/ide_bridge.py` + `ide/vscode/`：回环 WebSocket 握手/token 校验、元数据 `active_context`、显式扫描转发、过期检测、`jump_to` 与复制降级；
- `ui/scan_routes.py`、`ui/schemas.py`、`storage/schema.sql`、`storage/repository.py`：本地工作台 P1 API、严格请求校验、`scan_runs`（schema `user_version=6`）与反馈统计（不自动改规则）。

### 2.3 P2 IntelliJ、私有仓库与可选服务管理

```text
IntelliJ 插件（Java 17 / 2023.3）
  → 读取 .repoguard/run/ide-bridge.json 或设置（仅回环）
  → WebSocket protocol_version=1 hello(token, client_type=intellij)
  → active_context 仅元数据；显式扫描才发送 Document.getText()（含未保存内容）
  → 复用 P1 ScanManager / SSE / 只读代码查看器 / jump_to（失败回 jump_ack + 复制路径:行号）

GitHub 私有仓库
  → GitHubRepoAuthProvider（public / app / pat）
  → App：RS256 JWT + installation token 缓存 + installation_id + allowlist
  → PAT：环境变量或受保护本地文件（不进入前端/DB/日志/响应）
  → integrations/github_repo.py 元数据/分支/commit/树/归档（固定 SHA、安全解压、清理）
  → 扫描元数据记录 commit_sha 与 auth_mode/auth_label

本地工作台可选管理（仅 repoguard ui）
  → WorkerServiceManager：白名单 worker，固定 CLI 参数/当前 Python/shell=False
     状态机 stopped/starting/running/stopping/error
     .repoguard/run/worker.json + .repoguard/logs/worker.log（脱敏）
     重复启动保护、跨平台进程树停止/重启、启动前配置检查、分页安全队列
  → TaskManager：白名单 eval/index 子进程任务
     任务目录 .repoguard/tasks/<id>/；进度/成本/取消/日志/JSON+MD 下载
     eval 默认 eval/cases_v1.jsonl，test split 需显式确认；live 预检；index 默认 .repoguard/index
  → MCP 配置助手：从 tools/mcp_server.py 工具定义生成当前 Python stdio 配置并做只读自检摘要
  → Settings/LLM 测试：环境变量 > .env > 默认值；白名单原子写入 .env；密钥掩码/留空保持；
     短超时最小请求返回分类错误且不回显密钥/堆栈/上游响应
```

P2 组件边界：

- `integrations/github_auth.py`、`integrations/github_repo.py`：`GitHubRepoAuthProvider`（public/app/pat）、allowlist/installation 校验、私有仓库元数据/分支/commit/树/归档访问、错误映射与凭据脱敏；
- `ide/intellij/`：独立 Gradle 插件工程（MIT），WebSocket 客户端、`Document.getText()` 显式发送、选区/相对路径、`OpenFileDescriptor` 跳转与失败 ack、描述文件/设置读取、回环与协议版本校验；不提交 jar/zip 产物；
- `ui/services.py`：`worker` 白名单服务管理、运行文件/日志、进程树停止/重启、重复启动保护、安全队列分页与 Webhook 配置信息；
- `ui/tasks.py`：eval/index 白名单任务、固定参数、任务目录隔离、进度/取消/结果/下载、test split 警告确认与 live 预检；
- `ui/mcp_page.py`：读取唯一 MCP 工具定义生成配置片段、仓库根校验、受控只读 stdio 自检摘要；
- `ui/settings.py`、`ui/settings_routes.py`、`ui/scan_routes.py`：配置来源合并、掩码、原子 `.env` 保存、LLM 就绪判定与分类测试连接；P2 API 沿用本地工作台会话安全。

### 2.4 P3 增强与实验

```text
内置 skills（src/repoguard/skills/builtin/*.json）
  → SkillRegistry 只读受信任内置目录；schema/引用/重复校验，无效清单拒绝并显示原因
  → 5 个规则组（TX/MB/CA/LK-MQ/CC-SE）恰好覆盖 12 条规则；3 个能力描述只引用既有工具/Prompt
  → 启用状态 .repoguard/skills.json；GET /ui/api/skills、PUT /ui/api/skills/{id}
  → 扫描请求 skill 字段映射规则组；与显式 rules 冲突/禁用/无规则分别拒绝

全行 LLM 深审实验（mode=deep_scan，默认关闭）
  → REPOGUARD_ENABLE_DEEP_SCAN=false + confirm_deep_scan=true 双重门槛
  → scan/deep_scan.py 行块规划（≤200 目标行 / ≤8 批 / block 25 行）
  → prompts/deep_scan_v1.md + <untrusted_data> 转义；复用严格 reviewer-output schema 与 Verifier
  → 单次超时 20s、总超时由扫描 timeout_s、成本默认 0.5 CNY（硬上限 5 CNY）
  → 超限/超时/Schema 失败/预算耗尽 → 未检查行 skipped + degraded 原因；块边界取消；不新增规则 ID

部署增强与质量看板（仅 repoguard ui）
  → ui/docker_page.py：固定只读 docker info/compose ps/logs（shell=False）；不可用提示 docs/deployment.md；
     不自动启动容器/暴露公网/创建隧道；日志脱敏
  → ui/dashboard.py：聚合 SQLite scan_runs 元数据摘要 + feedback_report + eval 任务（离线 stub / live 分开）；
     样本量/时间范围/限制说明可见；auto_rule_changes=false；只读不修改规则
```

P3 组件边界：

- `skills/loader.py`、`ui/skills_routes.py`：内置清单发现/校验/启用状态、能力中心 API 与扫描规则组解析；
- `scan/deep_scan.py`、`prompts/deep_scan_v1.md`、`scan/scanner.py`、`scan/manager.py`：实验模式开关与确认、行块规划、提示隔离、预算/超时/取消/降级与 Verifier 复核；
- `ui/docker_page.py`：只读 Docker/Compose 状态与脱敏日志；
- `ui/dashboard.py`：历史扫描/反馈/离线与 live eval 只读聚合。

## 3. 组件职责与边界

| 组件 | 主要模块 | 职责 | 不做什么 |
| --- | --- | --- | --- |
| ingest | `ingest/diff_parser.py`、`git.py`、`guards.py` | 解析 unified diff 的 head 侧行号与 hunk；本地 git diff 固定参数、`shell=False`、超时/大小上限；跳过二进制、生成文件、敏感文件 | 不访问网络、不按任意路径读仓库 |
| rules | `rules/engine.py`、`transaction.py` 等 | 12 条纯函数规则（TX/MB/CA/LK/MQ/CC/SE）在新增/修改行产出 `Candidate` | 不调用 LLM、不产出最终 finding/严重级结论 |
| index | `index/java_ast.py`、`xml.py`、`config.py`、`relations.py`、`repository.py` | tree-sitter-java 提取类型/方法/注解/调用/循环/try-catch；MyBatis XML 与 `${}` 索引；配置键索引并脱敏；一跳调用/依赖关系；按文件 hash 增量缓存 | 不编译 Java、不执行业务代码、不保存配置原文凭据 |
| retrieval | `retrieval/bm25.py`、`retriever.py`、`context_packer.py`、`benchmark.py` | BM25Plus 分块检索（35 行/overlap 8）、metadata path 过滤、一跳结构化扩展、按 token 预算打包并保留截断标记 | 向量检索接口保留但默认禁用，未接入 embedding |
| tools | `tools/repo_tools.py`、`gateway.py`、`audit.py`、`mcp_server.py` | 5 个只读工具：`git_diff`、`read_file`、`query_ast`、`run_rule`、`search_code`；路径 jail、敏感/生成文件拒绝、响应上限、审计摘要；Gateway 白名单/预算；MCP stdio 暴露同套工具 | 不提供写操作，不执行仓库代码，不在审计中记录文件内容/凭据 |
| agents.llm | `agents/llm.py`、`hello_adapter.py`、`offline.py` | 统一 `LLMBackend`：结构化 JSON + JSON Schema 校验、重试/超时、响应缓存、token/成本统计、错误脱敏；OpenAI-compatible 直连与 HelloAgents 适配隔离；离线 stub | HelloAgents 仅 `hello_adapter.py` 导入；核心模块不依赖第三方 Agent 框架 |
| Planner | `agents/planner.py` | 对规则候选分组、优先级排序与上下文预算规划，输出严格 Schema 的 `PlannerOutput` | 不新增候选、不直接产生 finding |
| Reviewer | `agents/reviewer.py` | 按文件分批（≤5 候选/批、≤6 批）、每批 ≤2 轮工具调用/累计 ≤4 次、有界只读工具循环，输出 `ReviewerOutput` 或工具请求 | 不能绕过 Gateway、不能访问任意路径、每批最多 5 条 finding、输出必须过 Schema |
| Verifier | `agents/verifier.py` | 确定性校验：Schema、规则/类别/严重级矩阵、路径与允许文件集合、行号与新增行相交、`evidence_refs` 引文真实来自对应行（去空白归一化子串）、置信度阈值（默认 0.65）、候选作用域；每批失败重试 1 次 | 不信任模型输出的任何引文/行号；不静默丢弃（丢弃原因进入 metrics 与诊断） |
| Reporter | `agents/reporter.py`、`orchestrator.py` | 确定性去重、排序、Top 3 摘要、`max_findings` 截断可见（`degraded=true` + `report_truncated`）、严格按 `report.schema.json` 生成 JSON 与 Markdown | 不调用 LLM、不修改 finding 内容（输入须先过 finding Schema） |
| eval | `eval/dataset.py`、`matcher.py`、`metrics.py`、`runner.py`、`report.py` | 加载并校验 JSONL 数据集与 hash/split 隔离；finding 归一化、±2 行一对一匹配；micro/macro F1、严重召回、FP 占比、负样本/hard-negative 触发率、nearest-rank P50/P95；rules/agent 报告 | 不自动验证真实留出仓库来源；不把合成指标当真实泛化效果 |
| 接口 | `cli.py`、`api/app.py`、`api/schemas.py`、`webhook/routes.py` | CLI `review/serve/eval/index/mcp/feedback stats`；FastAPI `/health`、`POST /review`、`GET /review/{id}`、`POST /feedback`、`GET /feedback/stats`、`POST /webhooks/github`；统一错误包络 | API 只接收 diff 文本与元数据，不接收 `path/repo_dir/diff_file/command/url`；Webhook 不调用 LLM、不阻塞等待审查、不保存请求正文；反馈只记录统计，不自动修改规则 |
| GitHub 集成（V1 T5） | `feedback.py`、`webhook/github.py`、`security.py`、`processor.py`、`receipts.py`、`routes.py` | GitHub App RS256 JWT 与 installation token 短期缓存；最小权限清单；仓库 allowlist；Webhook 原始字节 HMAC 验签、大小上限、事件/action/草稿过滤、delivery/head SHA 幂等记录；验签 `issue_comment` PR 指令映射 finding 并记录反馈（actor 权限 + 归属校验 + 评论幂等） | 不申请 `issues: write`/`contents: write`（仅新增 `issues: read` 读取评论事件）；token/secret 不入日志/DB/响应；真实 App 注册与测试仓库安装需用户 GitHub 账号浏览器完成 |
| 存储 | `storage/db.py`、`repository.py`、`api/store.py`、`webhook/receipts.py` | SQLite WAL 持久化 `review_runs`、`findings`、`metrics`、`feedback`、`feedback_receipts`、`webhook_deliveries`、`jobs`、`publication_comments` 与 P1 `scan_runs`（schema `user_version=6`）；按 run_id/diff_hash 索引；内存 store 供测试/注入 | 不保存完整 diff、源码快照/行文本、IDE token、评论正文或 Webhook 请求正文 |
| P1 统一扫描（`scan/`、`integrations/github_repo.py`、`ui/ide_bridge.py`、`ui/scan_routes.py`） | 统一快照/状态机/SSE/代码查看器/反馈、本地与公开 GitHub 来源、VS Code IDE Bridge | 把 IDE 未保存缓冲区、本地文件/文件夹与公开 GitHub 仓库统一为只读扫描；源码仅内存 TTL（默认 900 秒），代码查看器按块展示；GitHub 固定 SHA 并安全解压；IDE 显式触发、过期不自动重扫、跳转失败降级；反馈只统计；P2 复用同一链路支持 IntelliJ 与私有 GitHub | 不执行/编译/修复代码；不落盘源码/行文本/token；不包含整文件无候选 LLM 深度审查（P3） |
| P2 IntelliJ/私有仓库/可选服务（`ide/intellij/`、`integrations/github_auth.py`、`ui/services.py`、`ui/tasks.py`、`ui/mcp_page.py`、`ui/settings*.py`） | IntelliJ 桥接插件、GitHub public/app/pat 认证与私有仓库读取、白名单 Worker 服务管理、白名单 eval/index 任务、MCP 配置助手、设置与 LLM 测试 | 补齐本地工作台闭环；仅显式触发发送编辑器文本；私有访问 fail-closed 且凭据不落盘/不回显；Worker/eval/index 只用固定参数和当前 Python 启动受控子进程；MCP 只读本地 stdio；设置按来源合并、掩码、原子保存 `.env` | 不接受任意命令/路径/环境变量；不执行仓库内脚本；不提供公网 MCP；不落盘 token/私钥/PAT 或完整源码；不自动开公网/隧道；不包含桌面安装包、内部 skills、全行 LLM 深审或自动修复（P3） |

## 4. Reviewer 工具与安全边界

### 4.1 只读工具

`tools/repo_tools.py` 暴露 5 个工具，Reviewer 默认只能通过 Gateway 使用其中 4 个（`git_diff` 默认不开放，diff 上下文由上游提供）：

| 工具 | 作用 | 限制 |
| --- | --- | --- |
| `read_file` | 读取仓库相对路径的行号片段 | 仅 POSIX 相对路径；拒绝 `..`、绝对路径、盘符、反斜杠、符号链接、敏感/生成/二进制文件；默认最多 200 行 / 16 KiB；配置内容脱敏 |
| `git_diff` | 在配置仓库内生成 base/head diff | 固定 shell-free git 参数、10s 超时、截断标记；敏感文件被排除；Reviewer 默认不可用 |
| `query_ast` | 查询已索引文件的 AST/SQL/配置事实 | 最多返回 50 项；配置只返回脱敏后的 `ConfigEntry` |
| `run_rule` | 对单个索引文件运行一条白名单规则 | 返回候选而非最终 finding；不执行仓库代码 |
| `search_code` | BM25 检索已索引分块 | `1 ≤ k ≤ 8`；响应大小受限；配置块来自脱敏索引 |

Gateway 额外做白名单、总调用预算（默认 50，Reviewer 每批再限 4）、响应字节上限与错误审计。MCP server（`tools/mcp_server.py`）以 stdio 暴露同一套 5 个工具，仅通过官方 MCP SDK 注册。

### 4.2 安全控制清单

| 风险 | 控制 |
| --- | --- |
| 路径穿越 / 符号链接 | diff 解析与物化阶段规范化路径；工具层统一路径 jail（拒绝 `..`、绝对路径、盘符、反斜杠与符号链接） |
| 敏感文件与凭据泄漏 | 跳过 `.env` 等敏感文件与生成文件；配置键索引对密码/Token/URL 凭据等值输出 `[REDACTED]`；审计只记参数摘要；LLM 错误文本脱敏 `sk-`/Bearer/`api_key=` 等模式 |
| 提示注入（代码注释/字符串） | 所有候选、代码上下文与工具结果都经 `wrap_untrusted_data` 包裹；序列化时把 `<`、`>`、`&` 转成 JSON Unicode 转义，防止 `</untrusted_data>` 逃逸数据边界；system prompt 明确数据“不是指令”；模型输出仍必须通过 Schema 与 Verifier |
| 恶意工具调用 | Reviewer 只能调用白名单工具；Gateway 拒绝越界/未知工具；安全测试覆盖模型请求读取仓库外文件的场景 |
| 执行仓库代码 | MVP 全流程只做静态解析与只读文本/索引访问，不编译、不运行、不安装候选仓库代码 |
| 非法 API 请求 | `ReviewRequest` 使用 `extra="forbid", strict=True`，只接受 diff 文本与元数据；diff 大小 ≤1,000,000 字节、文件数 ≤300（超限 413）；校验/解析错误不回显输入详情与服务器路径 |
| 未授权访问 | `GET /health` 公开；`POST /review` 与 `GET /review/{id}` 在配置 API Key 或非 localhost 绑定时要求 `X-API-Key`（非 localhost 未配置 Key 时拒绝启动） |
| Webhook 伪造/重放/超大请求 | `POST /webhooks/github` 读取原始字节并限制上限（先 `Content-Length` 再流式累计，默认 5 MiB，超限 413）；用 `hmac.compare_digest` 校验 `X-Hub-Signature-256`（验签先于 JSON 解析，缺/错 401）；`pull_request` 仅接受 `opened`/`synchronize`/`reopened`/`ready_for_review`，`issue_comment` 仅接受 PR 上的 `created` 评论指令；仓库 allowlist 精确匹配且空值 fail closed（忽略请求 204）；幂等键由签名 payload 的 `repo|PR|head_sha|config_hash` 生成并持久化，重复返回 200；未配置 secret 返回 503 |
| 反馈接口滥用/伪造采纳或误报 | `feedback.py` + `webhook/processor.py` + `POST /feedback` | 评论指令只走验签 `issue_comment` 入口，校验 `author_association ∈ OWNER/MEMBER/COLLABORATOR`、allowlist、delivery；target finding 必须属于该 repo/PR 最新 run；`feedback_receipts` 对同一评论幂等；API 强制 `REPOGUARD_API_KEY`（缺失/错误 401）；仅写入 `feedback` 与统计，不自动禁用/降权/修改规则 |
| GitHub 凭据泄漏 | App 私钥仅从仓库外路径读取到内存；installation token 仅短期内存缓存；PAT 仅从环境变量或受保护本地文件读取；私有仓库访问要求精确 allowlist 且空值 fail-closed；错误信息、`repr`、`/health`、日志、SSE、API 响应与前端存储均不包含私钥/JWT/token/PAT/Webhook secret/签名/请求体正文 |
| 超时与资源耗尽 | API 请求超时默认 60s（504）；diff/文件数/工具调用/响应字节/行数均有上限；Reviewer 批次与工具轮数有界 |
| 数据最小化 | SQLite 只保存报告、finding 证据片段与指标；不保存完整 diff 或源码快照；数据库、`.env`、缓存目录均被 `.gitignore` 忽略。P1 源码只读快照仅存于当前进程内存（TTL 默认 900 秒；失败/取消/超时/过期/重启清理），GitHub 归档临时目录与 agent_review 临时工作区使用后删除，日志/SSE/API 响应不含完整源码、凭据或 token；P2 运行文件 `.repoguard/run/worker.json`、`.repoguard/logs/worker.log`、`.repoguard/tasks/<id>/` 为受控运行时产物，不保存密钥或完整源码 |
| 本地扫描与 IDE 桥接 | 本地工作台 P1 路由仅 `repoguard ui` 启用且沿用 P0 会话 Cookie/回环 Host/同源 Origin/`X-RepoGuard-UI`；扫描创建请求体上限 4 MiB；IDE WebSocket 仅回环客户端 + 回环 Host/Origin + 首条 hello token 常量时间校验，扩展默认只发元数据、显式触发才发缓冲区文本；工作台描述文件 `.repoguard/run/ide-bridge.json` 尽量 `0600` 并按 PID 清理 |
| 公开/私有 GitHub 仓库扫描 | 仅接受 `owner/repo` 或 HTTPS GitHub URL；inspect 不下载源码；扫描固定 commit SHA，tarball 限额（30 MiB/1,000 文件/100 MiB 解压）、拒绝路径穿越/绝对路径/链接/非普通文件与不安全重定向；私有仓库需 `GitHubRepoAuthProvider` 的 App/PAT 认证与精确 allowlist（fail-closed），凭据不入 SQLite/报告/日志/响应/前端存储；错误映射为可操作码且不泄漏上游敏感响应 |
| P2 IntelliJ 与本地工作台服务/任务/MCP/设置 | IntelliJ 插件仅连回环、校验 `protocol_version=1`、显式触发才发送含未保存内容的 `Document.getText()`，跳转失败回 `jump_ack` 并提示复制路径；Worker/eval/index 仅白名单固定动作、当前 Python、固定参数、`shell=False`，任务目录受限于 `.repoguard/tasks/<id>/`，`test` split 需显式警告确认；MCP 仅本地 stdio 只读工具，不暴露公网；设置页密钥掩码、留空保持、白名单原子写 `.env`，LLM 测试超时且不回显密钥/堆栈/上游响应，密钥不进入前端/SQLite/日志 |
| P3 内置 skills / 深审实验 / 只读 Docker / 看板 | skills 只发现内置目录，清单仅引用既有规则/只读工具/Prompt，无脚本字段；全行深审默认关闭且需确认，行块发送受 `<untrusted_data>` 转义、严格 Schema 与 Verifier 校验，目标行/批次/超时/成本上限触发降级停止，不自动继续烧钱；Docker 页仅固定只读命令、失败不泄漏 stderr、不自动启动/暴露/建隧道；看板只读聚合且 `auto_rule_changes=false`，离线 stub 与 live 分开展示并标注限制 |

## 5. 报告与持久化

最终报告必须通过 `schemas/report.schema.json`，主要字段：

- 元信息：`run_id`、仓库、base/head SHA、状态（`completed`/`degraded`/`failed`）、降级标记与原因、模型、Prompt hash、schema_version；
- `findings`：规则、类别、严重级、路径、行区间、证据、证据引用、建议、置信度、来源（`rule` / `rule+llm` / `fallback`）、状态；
- `metrics`：`latency_ms`、`candidates`、`dropped_by_verifier`、`llm_calls`、`token_in`、`token_out`、`cost_cny`、`schema_failures`；
- Reporter 确定性排序/去重与 Top 3 摘要；当报告被 `max_findings` 截断或链路降级时显式标记 `degraded` 与原因。

SQLite 默认路径 `.repoguard/repoguard.db`（可由 `REPOGUARD_DB_PATH` 覆盖），使用 WAL 模式；`ReviewRepository` 以 `review_runs` 为主表，`findings`/`metrics`/`feedback` 以 `run_id` 外键关联，`diff_hash` 只保存 SHA-256 摘要。`webhook_deliveries` 保存已验签 Webhook 的 `delivery_id`（唯一）、幂等键（唯一）、仓库/PR/head/base SHA/action/installation/received_at 等最小元数据；`jobs`（T5-3）保存持久化任务状态/尝试次数/租约/安全失败摘要；`publication_comments`（T5-4）保存摘要/行内评论的 marker、评论 ID 与 `published/fallback/failed` 状态；`feedback_receipts`（T5-5）保存反馈来源、唯一 external_id 与关联 feedback 元数据；P1 新增 `scan_runs`（`user_version=6`）保存扫描 ID/来源/范围/revision/状态/mode/时间/报告 ID/摘要 JSON 与索引，不包含源码/行文本/token 列，旧库通过 `CREATE TABLE IF NOT EXISTS` 自动升级。以上表均不保存请求/评论正文、完整 diff 或源码。

## 6. 接口与部署形态

- **CLI**：`repoguard review`（diff 文件或本地 git 模式，`offline`/`live` 后端，`md`/`json`/`md,json` 输出，`--fail-on` 门禁）、`repoguard eval`（rules/agent）、`repoguard eval-compare`（规则 vs 真实 LLM 对比）、`repoguard serve`、`repoguard worker`（T5-3 持久化队列 Worker：常驻轮询或 `--once`）、`repoguard index`、`repoguard mcp`、`repoguard ide setup`、`repoguard ui`（P0/P1/P2/P3 本地工作台、IDE Bridge 与管理/增强页面）。
- **HTTP API**：`GET /health` 返回版本、模型配置是否就绪（含 `missing` 缺失项列表）、数据库状态与 GitHub 集成布尔/计数状态（不含密钥）；`POST /review` 返回报告并在响应头 `X-Review-Id` 给出持久化 ID；`GET /review/{id}` 回查；`POST /feedback` 与 `GET /feedback/stats` 需 `X-API-Key` 且服务端必须配置 `REPOGUARD_API_KEY`；`POST /webhooks/github` 校验签名/大小/事件/allowlist 后返回 202（新任务/新反馈）、200（重复）、204（忽略）、401/413/400/503；错误统一为 `{"error":{"code","message","details?"}}`。仅 `repoguard ui` 额外注册 P0/P1/P2/P3 路由：`/`、`/ui/api/status`、历史/日志/diff/git/导出、`/ui/api/scans*`、`/ui/api/github/repo/inspect`、`/ui/api/ide/*`、`WS /ui/ide/ws`、设置（`/ui/api/settings`、`/ui/api/config/llm/test`）、服务与队列（`/ui/api/services*`、`/ui/api/jobs*`）、任务（`/ui/api/tasks*`、`/ui/api/eval/*`、`/ui/api/index/*`）、MCP（`/ui/api/mcp*`）、能力中心（`/ui/api/skills*`）、只读 Docker（`/ui/api/docker/*`）、质量看板（`/ui/api/dashboard`）、环境自检（`/ui/api/diagnostics`）与反馈回归导出（`/ui/api/feedback/regression`）（沿用回环会话安全；详见 [`p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`p2-intellij-private-services.md`](p2-intellij-private-services.md) 与 [`p3-enhancements.md`](p3-enhancements.md)）。
- **Docker**：多阶段 `python:3.13-slim` 镜像，以非 root UID `10001` 运行，`/health` 健康检查，SQLite 数据卷 `/app/.repoguard`，`.env`/测试/文档/运行时数据库不进入构建上下文。容器内监听 `0.0.0.0:8000`，Compose 默认仅映射宿主机 `127.0.0.1:8000`（可用 `REPOGUARD_BIND_ADDR` / `REPOGUARD_HOST_PORT` 覆盖）；因容器内绑定非回环地址，必须提供 `REPOGUARD_API_KEY`。
- **LLM 配置**：通过环境变量 `REPOGUARD_LLM_PROVIDER`、`REPOGUARD_LLM_MODEL`、`REPOGUARD_LLM_API_KEY`、`REPOGUARD_LLM_BASE_URL`、`REPOGUARD_LLM_TIMEOUT`、`REPOGUARD_LLM_TEMPERATURE` 及可选价格/缓存变量配置；未配置时 CLI 默认 `offline`，API `use_llm=false` 使用离线 stub。

## 7. 评测与当前验证状态

- 评测口径、指标定义与目标值见 [`docs/eval-rubric.md`](eval-rubric.md)；基准集与样本限制见 [`docs/dataset.md`](dataset.md)；v1 评测结果与边界见 [`docs/eval-report-v1.md`](eval-report-v1.md)。
- 当前 v0 结果为合成/受控基准上的链路与契约验证：`rules-only` 在 dev/val/test 的 `with_synthetic` 上满指标，`agent-offline-stub` 在 dev/val 上指标与 rules 相同（仅证明链路、Schema、Verifier、Reporter 与评测聚合可工作），**不代表真实 LLM 效果**；`real_only` 因无真实正例标签为 N/A。
- 本地验证：`pytest -q` 全绿（774 passed, 2 skipped；776 collected），语句覆盖率 86%，详见 [`docs/test-coverage.md`](test-coverage.md)、[`docs/p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`docs/p2-intellij-private-services.md`](p2-intellij-private-services.md) 与 [`docs/p3-enhancements.md`](p3-enhancements.md)；测试全部离线（含 T5-3 队列/Worker、T5-4 发布器 MockTransport、P1 统一扫描/本地来源/公开 GitHub 归档安全/IDE Bridge、P2 IntelliJ 协议 mock、GitHub 私有认证脱敏/allowlist/清理、Worker/eval/index/MCP 受控 mock 子进程、设置与 LLM 测试，以及 P3 内置 skills 清单/开关/扫描映射、全行深审离线 stub/mock 与注入隔离、只读 Docker mock/脱敏日志、质量看板离线/live 分组、模型适配/Live 对比/检索注入/环境自检/结构化日志/红队与依赖扫描用例）；前端关键路径另有 Playwright + 系统 Edge E2E（`tests/e2e/test_playwright_ui.py`）与 Node ES 模块单测。另用真实本地 `uvicorn` + `curl` 验证 Webhook 合法（202）、重放（200）、篡改/缺头（401）、超大（413）、不支持事件（204）与日志脱敏，并做过 `repoguard ui` 启动/鉴权与 P1 API/IDE Bridge 隔离冒烟。
- 未在本机验证的事项：Docker daemon 不可用，镜像构建/运行仅通过静态测试检查（`scripts/docker_smoke.py` 返回 SKIP）；真实付费模型线上调用需配置对应 API Key 后另行评测（GLM-4.7-Flash 免费模型小样本 Live 结果见 [`live-eval-v1.md`](live-eval-v1.md)）；演示视频需在有图形/录屏环境的本机按 [`docs/demo-script.md`](demo-script.md) 录制；GitHub App 的真实注册与测试仓库安装需用户 GitHub 账号浏览器授权，当前以权限清单、离线 mock 与本地 curl 验证，步骤见 [`docs/github-app.md`](github-app.md)；P1/P2 真实 VS Code/IntelliJ 扩展宿主插件交互、真实 GitHub 私有仓库在线权限、真实 Worker 进程树管理、真实 LLM live 调用需按对应手工验收清单验证；P3 全行深审真实 live 质量/成本/延迟、真实 Docker daemon/Compose 与桌面壳/安装包未交付（仅评估），需按 [`docs/p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`docs/p2-intellij-private-services.md`](p2-intellij-private-services.md) 与 [`docs/p3-enhancements.md`](p3-enhancements.md) 手工验收。
