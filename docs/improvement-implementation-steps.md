# RepoGuard 分阶段改进实施步骤

> 依据：[RepoGuard 一键启动与可视化代码审查改进方案](improvement-plan-oneclick-visual-agent.md)
> 文档性质：实施步骤与验收计划，不包含实现代码；本轮不修改源码、不执行提交。
> 总体原则：保留现有 CLI、HTTP API、Docker Compose 和离线评测语义；先打通“本地可用”，再扩展 IDE/GitHub，最后做桌面壳、skills 和实验性深度审查。

## 0. 总体路线与推进方式

| 阶段 | 核心目标 | 主要交付 | 进入条件 | 退出条件 |
| --- | --- | --- | --- | --- |
| P0 基础可用 | 一键启动 + 图形化查看现有审查 | 启动脚本、`repoguard ui`、启动中心、状态/历史接口、diff/git 审查界面、报告查看 | 现有测试基线通过 | 文档 6.2 全部满足 |
| P1 核心扫描 | 可视化逐行扫描落地 | 统一扫描模型、事件流、本地目录扫描、VS Code 插件、公开 GitHub 仓库扫描、行级代码查看器 | P0 验收通过 | 文档 6.3 全部满足 |
| P2 完整体验 | 覆盖 IntelliJ 与可选服务 | IntelliJ 插件、GitHub 私有仓库、Worker 启停/队列、eval/index 任务页、MCP 配置助手、设置与 LLM 测试连接 | P1 验收通过 | 文档 6.4 全部满足 |
| P3 增强扩展 | 打磨与高级能力 | 桌面壳、内部 skill 包装、全行 LLM 深审实验、Docker 管理页、质量看板 | P2 验收通过 | 各实验能力有独立开关、预算与验收记录 |

每个阶段统一按以下顺序推进，避免“先做页面、后补核心”导致返工：

1. **先定契约**：数据模型、接口、事件名、错误码、安全边界；
2. **再做后端核心**：复用现有规则/Agent/存储，不复制一套审查实现；
3. **再做界面/插件**：界面只调用本地后端；
4. **补测试和安全用例**：每个阶段都包含旧功能回归；
5. **跑验收演示脚本**：满足阶段验收后再进入下一阶段。

---

## 1. P0：一键启动与图形化基础

### 1.1 目标与边界

目标：让用户在 Windows/macOS/Linux 上通过双击脚本或一条命令打开本地工作台，查看服务状态，选择 diff 或本地 git 范围执行审查并浏览历史报告。

P0 **不做**：本地文件夹整文件扫描、IDE 插件、GitHub 仓库整库扫描、Worker 启停、IntelliJ 插件、全行 LLM 深审。现有 diff 审查引擎和报告 Schema 保持兼容。

### 1.2 步骤 1：建立基线与架构决策记录

1. 记录当前基线：运行现有测试、ruff、compileall，保存结果；确认当前工作区已有未提交文档不被误覆盖或纳入本次实现提交。
2. 新增 ADR：`docs/adr/0004-local-ui-architecture.md`，明确：
   - 本地 Web 工作台由 FastAPI 托管静态资源，不把审查逻辑放前端；
   - 默认只绑定 `127.0.0.1`，本地 UI 接口使用会话 token + `Host`/`Origin` 校验；
   - 读取 IDE 内容不做屏幕 OCR，后续通过 VS Code/IntelliJ 插件桥接；
   - 不把完整源码/未保存内容/密钥写入 SQLite、日志或前端存储；
   - 本地 Python 模式是 IDE 扫描默认模式，Docker 模式继续用于部署。
3. 确定 P0 前端形态：默认使用**零构建静态 HTML/CSS/原生 ES Module**，不加载远程 CDN、不引入 Node 构建链；如后续决定使用框架，再单独补充构建产物与许可证检查。
4. 在 `docs/roadmap.md` 或新文档中记录本阶段范围，避免与本计划外的桌面壳、IntelliJ 插件混在一起。

### 1.3 步骤 2：本地配置与启动器

涉及文件（新增/修改）：

| 文件 | 任务 |
| --- | --- |
| `.env.example` | 核对默认项；保留现有 `REPOGUARD_*` 变量；补充 UI 扫描/端口相关默认值的说明注释（不填真实密钥） |
| `src/repoguard/ui/env.py`（新）或 `runtime/config.py` | 读取 `.env` 的辅助逻辑，优先级：进程环境变量 > `.env` > 默认值；不记录敏感值 |
| `start.bat`（新） | Windows 双击入口：定位仓库根目录、检查/创建 `.venv`、必要时安装项目、设置 UTF-8、运行 `python -m repoguard ui`；出错时暂停显示可读原因 |
| `start.sh`（新） | macOS/Linux 等价入口：定位 Python 3.12/3.13、创建 venv、安装、执行 UI |
| `src/repoguard/cli.py` | 新增 `ui` 子命令：`--host`（默认 `127.0.0.1`）、`--port`（默认 8000）、`--no-browser`、`--log-level`；保留 `serve` 原行为 |
| `src/repoguard/ui/launcher.py`（新） | 端口占用检测与自动换端口、启动 uvicorn、等待健康检查、打开浏览器、写入运行描述文件、Ctrl+C 清理 |

具体步骤：

1. **启动脚本职责**：
   - 检测 Python 版本（3.12/3.13，与 `pyproject.toml` 要求一致），不存在 `.venv` 时创建；
   - 若依赖未安装或 `pyproject.toml` 变更，执行可编辑安装（`pip install -e .`）；安装过程输出清晰，不打印环境变量和密钥；
   - 设置 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`；
   - 调用 `.venv` 中的 Python 执行 `-m repoguard ui`，而不是依赖全局 `repoguard` 命令；
   - 启动失败时保留窗口并提示查看 `.repoguard/logs/` 下日志。
2. **`repoguard ui` 职责**：
   - 仅用于本机工作台：默认只允许 loopback；若用户显式传非 loopback 地址，沿用 `ensure_serve_safe` 的 API Key 约束或拒绝启动；
   - 首次启动若仓库根目录没有 `.env`：从 `.env.example` 生成，自动把占位符 `REPOGUARD_API_KEY` 替换为随机值；已存在 `.env` 时**不覆盖**；只打印生成位置，不打印 key；
   - 端口被占用时尝试后续端口（如 8000～8010）或给出明确错误；写入 `.repoguard/run/ui.json`（端口、PID、启动时间、临时 UI token 的摘要/位置说明），文件权限尽量收紧；`.repoguard/` 已在 gitignore 中；
   - 启动成功后自动打开 `http://127.0.0.1:<port>/`，等待 `/health` 再打开浏览器；浏览器打开失败不阻塞服务；
   - 日志写入 `.repoguard/logs/ui.log`（不打印 API Key、PEM、Webhook secret）；
   - 收到 Ctrl+C 或停止信号时清理运行描述文件，退出进程。
3. **配置加载边界**：
   - 只有启动器/UI 子命令负责加载 `.env` 并注入子进程；现有测试的 `load_api_settings()` 仍由显式环境变量控制，避免测试受开发者本机 `.env` 污染；
   - 为测试提供隔离方式（临时工作目录/显式环境字典/`REPOGUARD_DISABLE_DOTENV` 之类的测试开关名称在实现时确定并写入测试）。

### 1.4 步骤 3：UI 后端路由与本地安全

涉及文件：

| 文件 | 任务 |
| --- | --- |
| `src/repoguard/ui/__init__.py`（新） | UI 模块入口 |
| `src/repoguard/ui/security.py`（新） | 本地 UI 会话 token、`Host`/`Origin` 校验、错误响应，不泄漏内部细节 |
| `src/repoguard/ui/router.py`（新） | `/ui` 静态页和 `/ui/api/*` 路由，挂载到 FastAPI |
| `src/repoguard/api/app.py` | `create_app` 增加可选参数（如 `enable_ui: bool = False`），默认关闭以保持现有 API 行为；`ui` 启动时开启 |
| `src/repoguard/api/store.py` | `InMemoryReviewStore`、`SqliteReviewStore` 增加历史列表查询方法 |
| `src/repoguard/storage/schema.sql` | P0 原则上**不需要改表**；若列表查询发现缺字段/索引，作为单独迁移（schema version 升级）并补迁移测试 |

具体步骤：

1. **认证边界**：
   - 首次打开页面时由服务端建立只读本地会话（HttpOnly + SameSite=Strict Cookie 或本地会话 token，实现时二选一并固定协议）；
   - 所有 `/ui/api/*` 做 `Host`、`Origin`（存在时）与本机会话校验；SSE 不使用会把 token 放进日志/Referer 的 URL；
   - 现有 `/review`、`/feedback` 等 API 的 `X-API-Key` 行为保持不变；UI 调用核心审查服务时通过后端内部函数或等价封装，不把 API Key 暴露给浏览器。
2. **状态接口 `GET /ui/api/status`**：
   - 返回：版本、监听地址/端口、数据库可用状态、`reviews` 数量、LLM provider/model/是否配置/缺失项摘要、GitHub App/Webhook/allowlist 是否配置（布尔值或缺失字段名）、Worker 配置是否就绪、现有队列计数概要、可选功能是否可用及原因；
   - 绝不返回 API Key、私钥内容、Webhook secret、PAT、完整环境变量；
   - 复用 `api/config.py` 的配置对象，不复制一套配置读取逻辑。
3. **历史列表接口**：
   - `GET /ui/api/reviews?limit=&offset=&repo=&status=`：返回摘要（run_id、时间、repo、base/head、status、degraded、模型、finding 数/严重级别统计、成本/耗时），按时间倒序；限制最大分页大小；
   - `GET /ui/api/reviews/{id}`：复用现有存储读取报告；不存在返回与现有 API 一致风格的 404 错误；
   - 不返回完整 diff/源码；报告 JSON 本身沿用现有最小化存储原则。
4. **P0 审查入口**：
   - `POST /ui/api/reviews/diff`：接收 diff 文本或上传的 `.diff` 文件内容（受现有 diff 大小/文件数限制），校验后调用与现有 `POST /review` 相同的核心执行流程；
   - `POST /ui/api/reviews/git`：接收本地 git 仓库路径、base、head，先校验路径存在且为 git 仓库，校验 ref（复用 `ingest/guards.py` 的 `validate_git_ref`），调用 `ingest/git.py` 的 `git_diff_text`/`parse_git_diff`，再进入同一审查流程；不执行用户仓库代码；
   - 请求/响应使用现有 Schema 风格；错误转换为清晰中文错误码，不返回堆栈。
5. **静态资源**：
   - `GET /`（仅 `enable_ui=True`）返回工作台首页；
   - 静态文件从 `src/repoguard/ui/static/` 提供，不使用远程脚本；对 HTML 报告/LLM 文本做安全渲染（禁止直接注入未转义 HTML）；
   - 更新 `pyproject.toml` 的打包配置，确保静态资源随包安装（验证可编辑安装与构建产物均能访问）。

### 1.5 步骤 4：P0 图形界面

新增目录：`src/repoguard/ui/static/`（`index.html`、`app.js`、`styles.css`，按页面可拆分模块）。

页面与交互：

1. **启动中心**：
   - 顶部显示版本、离线/live 标签、服务连接状态；
   - 卡片：API/界面（运行中、端口、版本）、SQLite（可用、报告数）、大模型（未配置/离线 stub/已配置；P0 只展示，不做真实容量测试）、GitHub 配置状态、Worker 状态（P0 只读显示，启停按钮禁用并说明 P2 提供）、历史报告统计；
   - 失败的卡片展示可操作原因，不显示密钥。
2. **代码扫描（P0 仅 diff/git）**：
   - 入口表单：选择上传 `.diff` 文件，或填写本地仓库路径 + base/head；
   - 规则选择（默认 12 条全选，P0 可先简单多选/全选）、`max_findings`、`use_llm` 开关；
   - 明确提示：P0 为 PR/diff 审查；整文件/文件夹/IDE/GitHub 仓库扫描在 P1/P2 提供；`use_llm` 未配置时说明将使用离线 stub；
   - 运行中显示等待状态，完成后跳转报告详情；错误显示中文原因。
3. **历史记录页**：
   - 显示列表、筛选、刷新、分页；点击进入报告详情；
   - 状态（completed/degraded/failed）和严重级别统计清晰可见。
4. **报告详情页**：
   - 展示元信息（repo、base/head、模型、状态、降级原因、耗时、token、成本）；
   - 按严重级别分组/筛选 finding；展示证据、证据引用、建议、置信度、来源；
   - 提供导出 JSON/Markdown（可由后端基于保存的 report 生成或复用现有渲染逻辑）；
   - P0 暂不做代码高亮和 IDE 跳转，但预留 finding 中的文件/行号展示和后续跳转按钮位置。
5. **P0 明确不显示的假功能**：不展示不可点击的 IDE 连接状态或 GitHub 仓库扫描入口；不可用功能只能显示“计划中/未配置及原因”，避免误导。

### 1.6 步骤 5：P0 测试与验收

建议测试文件：

- `tests/unit/test_ui_env.py`：`.env` 缺失自动生成、不覆盖已有 `.env`、随机 API Key 不出现在输出/日志、进程环境变量优先；
- `tests/unit/test_ui_launcher.py`：端口回退/冲突、运行描述文件写入与清理、单实例/清理行为（使用临时目录和 mock 浏览器）；
- `tests/unit/test_ui_p0.py`：`enable_ui=False` 时原 API 不受影响；静态首页可访问；状态接口不含密钥；`Host`/`Origin`/token 校验；历史列表分页与过滤；diff/git 审查入口；报告读取；
- `tests/unit/test_api_t4.py` 等既有测试保持通过；必要时只为新增参数补兼容断言。

P0 完成检查：

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
.venv/Scripts/python.exe -m ruff check src tests
.venv/Scripts/python.exe -m compileall -q src tests
```

手工验收：按改进文档 6.2 执行，包括干净环境双击 `start.bat`、首页状态、上传 `eval/diffs/d-pos-01.diff` 查看报告、历史列表刷新后仍在、停止后端口释放。

**建议提交拆分（仅在用户授权提交时）**：

1. ADR + 配置/安全/启动器基础设施 + 测试；
2. `create_app` UI 挂载 + 状态/历史/审查入口接口 + 存储列表查询 + 测试；
3. 静态工作台页面/报告页 + 打包配置 + P0 验收文档更新；
4. 启动脚本与一键启动验证修补（如需要单独提交）。

---

## 2. P1：统一扫描与逐行可视化

### 2.1 目标与边界

目标：实现统一 `ScanSnapshot` 和事件流；支持本地文件夹/文件、VS Code 当前文件/选区（含未保存）、GitHub 公开仓库的逐行扫描；在界面中展示行状态、finding、Agent 时间线和 IDE 跳转。

P1 **不做**：IntelliJ 插件、GitHub 私有仓库完整流程、Worker 启停、eval/index 页面、MCP 配置页、全行 LLM 深审。实时 LLM 复核复用现有适配层，仅能在现有 Prompt/Schema 能力范围内复核规则候选；没有规则候选的行不调用 LLM 自由发散。

### 2.2 步骤 1：定义统一扫描领域模型与接口契约

新增包：`src/repoguard/scan/`（建议结构，可按实现微调）：

| 文件 | 职责 |
| --- | --- |
| `models.py` | `ScanSource`、`ScanScope`、`ScanRequest`、`ScanSnapshot`、`LineState`、`FileProgress`、`ScanEvent`、`ScanReport` 等模型和校验 |
| `events.py` | 每个扫描任务的有界事件缓冲、订阅/重放、事件脱敏、进度节流 |
| `manager.py` | 扫描任务生命周期、并发上限（建议同时 1～2 个）、`cancelled` 处理、超时、临时快照清理 |
| `service.py` | 编排：快照准备 → 索引 → 规则候选 → 可选 Agent 复核 → Verifier → Reporter → 持久化摘要 |
| `rule_scanner.py` | 整文件/选区/文件夹的目标行规则扫描，复用 12 条规则 |
| `agent_adapter.py` | 将 `ScanSnapshot` 适配到现有 Planner/Reviewer/Verifier/Reporter 流水线 |

具体任务：

1. 按改进文档 4.2.2 固定 `ScanSnapshot` 字段：`scan_id`、`source`、`repo/project_root`、`revision`、`file_path`、`content_hash`、`is_dirty`、`target_scope`、`target_lines`、语言类型、大小限制等；`lines` 只保存在临时内存/隔离 workspace，不默认写库。
2. 固定事件名和状态机：`scan_started`、`file_started`、`file_progress`、`candidate_found`、`agent_step`、`finding_verified`、`finding_rejected`、`file_completed`、`scan_completed`、`scan_cancelled`、`error`；状态 `queued → preparing → indexing → scanning → verifying → completed/cancelled/degraded/failed`。
3. 固定错误码与跳过原因枚举：`unsupported_language`、`sensitive_file`、`generated_file`、`binary_file`、`too_large`、`outside_root`、`not_found`、`auth_required`、`rate_limited` 等，界面直接映射为中文说明。
4. 设计报告包装：保留现有 `report.json` 字段，在其外增加 `scan` 元信息（或并存 `ScanReport`），旧消费者和现有 store 不受破坏；只在 SQLite 中保存扫描摘要/报告元数据，不含源码。
5. 约定取消语义：在文件边界、规则扫描循环、批次/工具调用边界检查取消标记；正在进行的单次 HTTP 模型调用只能等待超时或自然返回，不假装立即中止；清理临时目录后再标记最终状态。

### 2.3 步骤 2：把规则引擎从“仅 diff 行”扩展为目标行扫描

涉及文件：

- `src/repoguard/rules/base.py`：当前 `RuleContext`/`FileContext` 与 `make_candidate` 依赖 diff 的 added/modified 行。计划引入“扫描目标行”抽象：diff 模式仍传入新增/修改行，整文件/选区模式传入选中的行集合；保持默认行为和现有构造函数兼容，避免全量改检测器。
- `src/repoguard/rules/engine.py`：保持 `DETECTORS` 作为 12 条规则唯一注册源；可抽出“扫描单个文件上下文”的公共入口，避免 `rules/engine.py`、`tools/repo_tools.py`、新扫描器三套逻辑。
- `src/repoguard/scan/rule_scanner.py`：调用检测器，按文件大小/语言/敏感规则过滤，统计目标行覆盖、候选数、跳过原因；复用现有 `ToolLimits`/规则候选上限或定义扫描专用限制并记录在配置中。
- `src/repoguard/agents/verifier.py`、`agents/reporter.py`：确认 finding 的目标行校验可接受扫描目标行范围；不要破坏现有 diff 审查的校验语义。
- `src/repoguard/tools/repo_tools.py`：参考其 `run_rule` 的全行 `added_lines` 做法，但不把工具层路径 jail 逻辑和扫描服务耦合；必要时抽出纯函数供两者共用。

具体任务：

1. 先写**行为对照测试**：对现有 diff 夹具运行现有 `review` 与新的目标行规则扫描，确认 diff 模式下候选/finding 规则 ID、文件、行号、证据一致；现有规则单测和评测口径不变。
2. 增加支持范围声明：P1 规则扫描支持 Java/MyBatis XML（以及现有规则实际支持的配置类型）；其他语言返回 `skip` + 原因，不产生“已通过”的误导结果。
3. 设计两种扫描模式输出：
   - `rules_fast`（规则快扫，不调用 LLM）：直接基于候选执行确定性证据校验/报告生成，界面明确标注“离线规则快扫”；
   - `agent_review`：规则候选 → Planner/Reviewer（离线 stub 或 live LLM）→ Verifier → Reporter，复用现有 Prompt/工具上限；报告标注实际后端。
4. 行状态映射：规则扫描时目标行先标记 `pending`，扫描后按候选/确认/跳过更新；未命中的已检查目标行为 `clean`，但界面同时显示“已检查，未命中当前规则”的口径说明。

### 2.4 步骤 3：实现本地目录/文件扫描

涉及文件：`src/repoguard/scan/sources/local.py`（新）、`src/repoguard/index/repository.py`（必要时抽公共文件发现函数）、`src/repoguard/ingest/guards.py`（复用/扩展跳过原因）。

具体任务：

1. 输入授权：用户在本地 UI 中明确选择/填写文件夹或文件；后端执行路径规范化、存在性、目录类型和权限检查；仅允许本次会话用户选择的根目录内文件，禁止通过 `..`、符号链接或 API 参数越界读取其他路径；为后续 IDE 插件桥接保留同一路径校验函数。
2. 文件发现：复用 `index/repository.py` 的目录遍历/忽略规则；过滤 `.git`、构建产物、二进制、敏感/生成文件；对跳过文件记录数量和原因。
3. 限制：配置文件数、单文件大小（参考现有 `512_000` 字节限制和可配置上限）、总扫描行数、并发；超限文件在界面显示 `skipped` 及原因，不静默丢弃。
4. 快照/隔离：将待扫描文件复制到任务临时 workspace 或内存快照，任务结束/取消清理；不编译、不执行代码、不安装依赖。
5. 进度：按文件/批次发出 `file_started`、`file_progress`、`file_completed`；大文件按行区间分块，事件做节流，避免每个行事件都刷屏。
6. 可选性：P1 文件夹扫描先支持规则快扫和离线/live 复核；`index` 缓存可按仓库根目录复用，但缓存与临时 workspace 的路径隔离要清楚。

### 2.5 步骤 4：GitHub 公开仓库获取与扫描

新增模块：`src/repoguard/integrations/github_repo.py`（或放入 `webhook/` 但独立于 PR webhook 逻辑）。

具体任务：

1. 输入解析：只接受合法 GitHub 仓库标识/URL（`owner/repo` 或 `https://github.com/owner/repo`），拒绝任意 git 协议、本地文件 URL、带凭据的 URL；校验 owner/repo 字符集。
2. 获取方式：优先使用 GitHub API（仓库信息、分支、commit、tarball/zipball 或 tree/blob）下载指定 ref 到系统临时目录；不直接 `git clone` 任意仓库，避免触发本地 git 配置/过滤器/子模块；若必须调用 git，必须固定参数、`shell=False`、禁用 hooks/子模块/LFS，并在 ADR 中说明理由。
3. 版本固定：解析分支为具体 commit SHA，记录在扫描元数据与界面中；后续内容读取使用该 SHA 的归档，确保结果与实际代码版本一致。
4. 安全解压：对归档条目做路径穿越检查、大小/文件数限制、拒绝绝对路径和越界符号链接；解压后再次按敏感/生成/二进制规则过滤。
5. 官方限流处理：未认证公开 API 可能 403/429；显示限流提示并建议配置 GitHub 认证（P2 私有仓库方案复用同一 token provider 接口）；404、网络超时、归档损坏分别映射为清晰错误。
6. 清理：成功、失败、取消都要删除临时仓库目录；测试断言临时目录清理和日志中不含源码/敏感文件内容。
7. 测试：用 mock GitHub HTTP 响应和本地构造的仓库归档 fixture 做单元/集成测试，不依赖真实外网；覆盖非法 URL、越界文件、限流、提交 SHA 固定、跳过统计。

### 2.6 步骤 5：VS Code 扩展与 IDE Bridge

新增目录：`ide/vscode/`；后端新增 `src/repoguard/ui/ide_bridge.py`。

后端桥接：

1. 启动 `repoguard ui` 时在本地生成 IDE Bridge 会话 token，通过运行描述文件/本地握手把连接信息提供给扩展（不写日志/不放入 URL 查询参数长期暴露）。
2. 提供本地 WebSocket（或等价长连接）端点；消息带 `protocol_version`、`type`、请求 ID；先 `hello/capabilities` 注册 IDE 类型、项目根、能力，再接收/发送后续消息。
3. 消息类型至少包括：`active_context`（路径、文档版本、未保存标记、选区/光标行，不含全文）、`scan_current_file`、`scan_selection`（用户显式触发时附带文本和范围）、`jump_to`、`ping/pong`。
4. 后端校验：只接受本机会话 token；文件路径必须在插件声明的项目根内；校验行号范围；记录连接状态供 `/ui/api/status` 和安全 UI 展示；事件/日志中不写源码内容。
5. 过期机制：后端保存文档内容 hash 与 version；扩展在活动文档变更时发送轻量 `active_context`，同一文件 hash 变化后将相关扫描结果标记为“已过期”，界面提供重新扫描按钮，不自动后台重扫。
6. 跳转：后端生成 `jump_to(file_path, line_start, line_end)`，扩展定位后回执成功/失败；未连接时界面降级为复制路径:行号。

VS Code 扩展：

1. 在 `ide/vscode/package.json` 声明命令：连接状态、扫描当前文件、扫描选区；扩展右键菜单/命令面板可触发。
2. 读取文档：使用 VS Code 文档 API 获取 `getText()`（含未保存内容）、文件路径、项目根、选区/光标行、`document.version`；仅在用户触发命令时发送内容。
3. 连接：仅连接 `127.0.0.1` Bridge；未启动 RepoGuard 时给出“请先运行 `start.bat`/`start.sh`”提示；不在日志中打印源码。
4. 定位：收到 `jump_to` 时打开文件并 `revealRange` 到目标行（注意 1 基/0 基行号转换）。
5. 可选诊断展示可在 P1 后段加，但本地 Web 工作台是主要结果页；扩展不要复制一套报告 UI。
6. 构建与文档：提供扩展打包/开发运行说明和许可证信息；扩展不引入远程遥测。

测试：Python 侧用模拟 WebSocket 客户端测试握手、未授权拒绝、路径越界拒绝、过期判定、跳转消息；手动验收按改进文档 6.3 第 2 项执行，必须用“修改但未保存”的 Java 文件证明读取的是编辑器缓冲区。

### 2.7 步骤 6：扫描 API、事件流与持久化

路由建议放在 `src/repoguard/ui/scan_routes.py`（挂载到 UI 路由）：

| 接口 | 方法 | 说明 |
| --- | --- | --- |
| `/ui/api/scans` | POST | 创建扫描（source、路径/仓库/IDE 上下文、范围、规则、模式、预算等） |
| `/ui/api/scans/{id}` | GET | 查询状态、统计、报告 ID/详情摘要 |
| `/ui/api/scans/{id}/events` | GET SSE（或 WebSocket） | 订阅阶段/进度/finding 事件，支持 `Last-Event-ID` 重放缓冲 |
| `/ui/api/scans/{id}/cancel` | POST | 请求取消并返回当前状态 |
| `/ui/api/ide/status` | GET | IDE 连接状态、项目根、当前文件摘要（不含源码） |
| `/ui/api/ide/jump` | POST | UI 发起跳转到 IDE，未连接返回明确错误/降级信息 |
| `/ui/api/github/repo/inspect` | POST | 公开仓库信息/文件树预览（P1 不包含私有授权完整流程） |

具体任务：

1. 选择 SSE 作为浏览器进度流（原生 `EventSource` 简单、支持断线重连）；IDE Bridge 单独用 WebSocket；若实现时发现需要双向浏览器交互再评估 WebSocket，不混用。
2. 事件缓冲：每任务保留最近 N 条事件（有界），新订阅可重放；任务结束保留摘要供刷新后查询，不保留源码在事件中。
3. 状态持久化：复用 `review_runs` 保存报告，新增最小 `scan_runs` 元数据表（schema version 升级，含 scan_id、source、scope、revision、status、created_at、finished_at、report_id、summary_json 等；不存源码/完整 diff），并补迁移/旧库兼容测试。若实现时确认现有字段足够，可不新增表而存于 `review_runs` 扩展列，但必须在 ADR/迁移测试中记录选择。
4. 并发与资源：同一用户默认同时只跑一个扫描任务（或限制为 2 个并排队），防止多个大仓库同时占满 CPU/内存；任务队列/状态在重启后行为明确（未完成任务标记 `failed` 或 `interrupted`，不显示假“运行中”）。
5. 取消/超时：`cancel` 立即置取消标记并返回 202/200；文件/批次边界停止后发出 `scan_cancelled`；超时按任务上限终止并清理临时文件。
6. 成本预算（live 模式）：在批次之间检查累计 LLM 成本，参考现有 `eval --max-cost-cny` 的“case 边界检查”做法，超限标记 `degraded` 并说明；UI 可设置本次扫描预算上限，默认值在设置中可配。

### 2.8 步骤 7：逐行代码查看器与扫描结果界面

新增/调整静态前端页面：

1. **来源选择区**：
   - 四个页签/入口：IDE 当前文件/选区、本地文件夹/文件、GitHub 仓库、diff/git（保留 P0）；
   - IDE 未连接、GitHub 未授权/限流、本地路径无效时展示可操作提示；
   - 扫描选项：规则多选、模式（规则快扫/规则+LLM 复核）、`max_findings`、live 预算上限、开始/取消。
2. **只读代码查看器**：
   - 行号 + 等宽字体逐行渲染；P1 先做安全转义和行状态背景，不引入在线 CDN；如加语法高亮必须本地打包并检查许可证；
   - 行状态颜色/图例对应改进文档 4.2.3：pending、scanning、clean、confirmed、candidate、rejected、skipped、error；
   - 大文件按块渲染或限制首屏行数并支持加载更多，避免浏览器卡死；
   - 顶部显示文件路径、是否未保存、内容 hash 短码、扫描模式/模型标签、进度（已检查行/目标行/跳过数）。
3. **文件树/进度面板**：
   - 显示目标文件、已检查/跳过/错误数量；点击文件切换查看器；
   - 跳过文件显示原因，不显示成空结果。
4. **Finding 侧栏**：
   - 列出 finding（严重级别、规则、标题、行号）；点击定位行并展开详情；
   - 展示证据、`evidence_refs` 真实引文、建议、置信度、来源；折叠显示模型/Prompt hash；
   - 操作：在 IDE 中定位（未连接时降级为复制路径:行号）、接受/误报/忽略（复用现有反馈写入逻辑并带正确 API 鉴权）、导出报告。
5. **Agent 时间线**：
   - 展示 Planner 分组、Reviewer 批次、工具调用摘要、Verifier 丢弃原因、Reporter 去重/截断；
   - 规则快扫显示“未调用 LLM/规则快扫”；离线 stub 与 live 必须明显区分；不展示工具读到的敏感全文。
6. **空/异常状态**：
   - 全部跳过：说明原因及支持语言范围；
   - 0 finding：展示“已检查 X 行/跳过 Y 行，未命中当前规则”，不显示“代码绝对安全”；
   - 内容 hash 变化：横幅提示“结果已过期”，提供重新扫描；
   - 任务失败/取消/降级：显示原因、阶段和可重试操作。

### 2.9 步骤 8：P1 测试、安全与验收

建议测试文件（名称可按实现调整）：

- `tests/unit/test_scan_models.py`：模型校验、目标行、行状态、路径/大小限制；
- `tests/unit/test_scan_rules.py`：整文件/选区规则扫描、diff 行为对照、跳过原因、候选上限；
- `tests/unit/test_scan_events.py`：事件顺序、重放、节流、脱敏、禁用源码字段；
- `tests/unit/test_scan_local.py`：目录选择/路径越界/符号链接/敏感生成文件/取消/清理；
- `tests/unit/test_scan_github_repo.py`：合法/非法仓库输入、mock API/归档、路径穿越、限流、commit SHA 固定、清理；
- `tests/unit/test_ide_bridge.py`：握手、鉴权、路径范围、过期 hash、jump_to；
- `tests/unit/test_ui_scan_api.py`：创建/查询/取消/SSE 事件、并发/队列、历史持久化、live 预算上限；
- 前端不引入浏览器自动化依赖时，至少执行手工验收清单；关键渲染/转义逻辑如抽成纯函数则补单测。

P1 必须重点验证的安全用例：

- 通过本地目录/归档参数构造 `../`、绝对路径、符号链接越界，必须拒绝并记录原因；
- GitHub URL/分支输入不得导致命令注入、任意 URL 拉取或本地文件协议访问；
- 事件、扫描状态、日志、SQLite 不含完整源码/未保存内容/密钥；
- IDE 未授权连接、伪造 token、项目根外路径全部拒绝；
- 报告/证据文本中的 HTML/脚本字符在前端按文本显示，不执行；
- 规则快扫与现有离线规则结果对照无回归。

P1 完成检查：运行全量测试、ruff、compileall；另跑现有规则/离线评测确认规则行为未改变。按改进文档 6.3 执行 VS Code 未保存文件、本地夹具目录、公开 GitHub 仓库、取消/过期/预算、历史刷新演示。

**建议提交拆分**：

1. `scan` 领域模型、事件缓冲、目标行规则扫描与对照测试；
2. 本地目录扫描 + 扫描 API/任务管理/事件流 + 迁移；
3. GitHub 公开仓库获取/扫描 + 安全测试；
4. IDE Bridge 协议 + VS Code 扩展；
5. 行级代码查看器/扫描工作台/Agent 时间线 + 前端安全与手工验收；
6. 文档更新与 P1 缺陷修复。

---

## 3. P2：IntelliJ、私有仓库与可选服务管理

### 3.1 目标与边界

目标：补齐 IntelliJ IDEA 插件、GitHub 私有仓库、Worker 管理、eval/index 页面、MCP 配置助手、设置页与 LLM 测试连接，形成完整本地工作台。

P2 **不做**：桌面安装包（P3）、内部 skills 注册机制（P3）、全行 LLM 深审（P3）、自动修复/执行仓库代码。

### 3.2 步骤 1：IntelliJ IDEA 插件

新增目录：`ide/intellij/`（独立插件工程，按 IntelliJ Platform 插件方式管理，具体构建工具在实现时确认）。

具体任务：

1. 插件最小功能：
   - 工具窗口/操作：“连接 RepoGuard”“扫描当前文件”“扫描选区”“查看连接状态”；
   - 从本地运行描述文件/设置获取 Bridge 地址与 token；仅连接 `127.0.0.1`；
   - 使用编辑器 `Document.getText()` 读取包括未保存修改的文本，读取 `VirtualFile` 路径、项目根、`SelectionModel` 选区/光标行；
   - 发送扫描请求前提示或明确由用户点击触发，不自动上传/扫描所有打开文件。
2. 定位实现：接收 `jump_to` 后使用 `OpenFileDescriptor(project, virtualFile, line-1, column-1).navigate(true)` 打开并定位；处理文件已关闭、路径不存在、行号变化等失败回执。
3. 协议兼容：Bridge 消息增加 `protocol_version`；插件与后端都校验版本，不兼容时返回明确提示，避免旧插件静默失败。
4. 降级：插件未安装或未连接时，本地工作台仍可用本地文件夹扫描；界面明确提示“仅扫描磁盘文件，无法读取未保存内容”，不把降级结果冒充 IDE 内存内容。
5. 测试与交付：
   - Python 侧用模拟 IntelliJ 客户端补协议测试（中文路径、未保存、选区、跳转）；
   - 插件侧做最小构建/静态检查，并准备手工安装说明（从磁盘安装插件 zip）；
   - 更新 `docs/user-guide.md` 的插件安装/连接/故障排查章节，不包含任何密钥或真实仓库凭证。

### 3.3 步骤 2：GitHub 私有仓库支持

涉及模块：`src/repoguard/integrations/github_repo.py`、`src/repoguard/webhook/github.py`、`webhook/github_api.py`、`ui/settings` 相关模块。

具体任务：

1. **认证抽象**：定义 `GitHubRepoAuthProvider` 类似接口，支持：
   - GitHub App：复用现有 `GitHubAppAuth` 的 App JWT 与 installation token 缓存逻辑，要求 installation 对目标仓库有 `contents: read` 权限；校验 allowlist/安装关系，无权限时返回可读原因；
   - PAT（可选）：仅本地使用，`contents:read` 最小权限；不得写入 SQLite/前端 localStorage/日志/报告；优先存系统凭据库，若环境不支持则存 gitignore 的本地 secrets 文件并给出权限提示与风险说明。
2. **仓库 API 扩展**：在独立仓库客户端中补充仓库信息、分支、commit、树/归档获取方法，复用现有客户端重试、超时、错误脱敏约定；不要破坏现有 PR webhook 客户端行为。
3. **UI 流程**：
   - GitHub 仓库入口增加认证单选（公开/App/PAT）与配置状态；
   - 认证成功后显示仓库树/分支/commit 预览；认证失败显示 401/403/404、限流、App 未安装等可操作信息；
   - 扫描结果记录 commit SHA 和认证方式标签（不显示 token）；支持凭据撤销/过期后的重新配置。
4. **安全测试**：mock GitHub App/PAT 成功/失败；断言 token 不出现在响应、日志、SQLite、异常文本；验证 allowlist 与仓库权限边界；取消/失败时清理临时仓库。

### 3.4 步骤 3：Worker 启停与队列状态

新增模块：`src/repoguard/ui/services.py`（或 `runtime/services.py`）；复用 `webhook/jobs.py`、`webhook/worker.py`、`webhook/receipts.py`。

具体任务：

1. **白名单服务管理**：
   - 只允许管理 `worker` 进程；固定命令行参数，使用当前 Python 解释器和与 UI 相同的数据库/环境配置，`shell=False`，不接受任意命令或任意环境变量；
   - 状态机：`stopped / starting / running / stopping / error`；写入 `.repoguard/run/worker.json` 与 `.repoguard/logs/worker.log`；启动前检测配置齐全（GitHub App ID/私钥路径/allowlist/DB 可用），缺失时禁止启动并返回缺失项；
   - 停止/重启：跨平台处理进程树（Windows 注意子进程清理），等待退避超时，不误杀其他进程；重启后不重复启动多个受管 Worker；记录退出码和最近错误摘要（脱敏）。
2. **状态/队列接口**：
   - `/ui/api/status` 增加 Worker 状态、队列计数、Webhook 接收/拒收摘要；
   - `/ui/api/services/worker/start|stop|restart`；
   - `/ui/api/services/worker/logs?tail=`：返回脱敏后的最近日志，不返回请求正文/签名/token；
   - 队列列表接口分页查询 `jobs` 表，仅返回任务 ID、repo/PR、状态、尝试次数、时间、脱敏后的错误摘要。
3. **UI 页面“GitHub 与 Worker”**：
   - 配置状态卡片（App/Webhook/allowlist/私钥路径可读性）；
   - Worker 启停按钮及状态、最近日志；
   - 队列表格与状态筛选；
   - Webhook 公网地址说明与文档链接（不自动开放公网/不自动建隧道）。
4. 测试：在测试中用临时 SQLite 和 mock 子进程验证启停、重复启动保护、配置缺失拒绝、日志脱敏、退出状态同步；不依赖真实 GitHub 网络。

### 3.5 步骤 4：eval 与 index 任务页面

新增通用任务模块：`src/repoguard/ui/tasks.py`（或复用 `scan.manager` 的通用任务抽象）。

具体任务：

1. **任务执行方式**：通过固定参数的白名单调用现有核心函数或 CLI 子进程执行 `eval`/`index`；不使用 `shell=True`；任务 ID、状态、开始/结束时间、输出目录、取消状态存入任务管理器；日志/结果路径限定在 `.repoguard/tasks/<id>/`。
2. **评测页面**：
   - 数据集默认 `eval/cases_v1.jsonl`；split 提供 `dev`/`val`；`test` 灰显/需显式警告确认，遵守冻结测试集约束；
   - 模式 rules/agent、后端 offline/live、`max_findings`、`max-cost-cny`；live 未配置时禁止启动并说明缺失项；
   - 运行前预检路径/参数/预算；运行中显示进度和累计成本（若可从输出/核心接口获取）；取消后终止任务并标记状态；
   - 结果展示复用现有评测报告的 JSON/Markdown 内容，提供下载；界面明确离线 stub 与真实 LLM 区别、test split 限制与失败/跳过 case。
3. **索引页面**：
   - 选择已授权本地仓库根目录；支持增量/强制重建/仅输出变更；
   - 默认缓存目录 `.repoguard/index`；任务结束展示文件数、Java/XML/配置统计、重用/重建/移除/失败数、耗时；必要时支持取消（文件边界/进程终止）；
   - 不展示源码全文，配置项脱敏。
4. 测试：mock/夹具仓库运行 index 任务；eval 使用小型测试数据集或现有 eval fixtures，离线运行；路径/参数校验与取消测试；确保不触发真实付费模型调用。

### 3.6 步骤 5：MCP 配置助手

涉及：`src/repoguard/ui/mcp_page.py`（或路由内实现）、`tools/mcp_server.py`、`tools/repo_tools.py`。

具体任务：

1. 单一事实来源：从现有 MCP server/tool 定义处读取 5 个只读工具名称与描述（或导出一个只读清单函数），不要在前端硬编码一份可能与代码不一致的列表。
2. 页面功能：
   - 选择仓库根目录（本地授权检查）；
   - 生成常见 MCP 客户端可用的 JSON 配置片段，包含当前 Python 解释器、`-m repoguard mcp --repo-root <路径>` 等准确命令；提供复制按钮和配置说明；
   - 提供“只读自检”按钮：以受控子进程启动 MCP stdio 服务，完成 MCP 初始化/工具列表/一个只读调用（如对允许目录的 `search_code` 或 `query_ast`），结果只显示摘要；不执行仓库代码。
3. 明确当前仅 stdio：不向公网暴露 MCP；不加入自动修改文件/执行命令工具。
4. 测试：配置片段与工具清单一致；自检流程在 mock/夹具上成功与失败路径；不泄漏路径外的敏感信息。

### 3.7 步骤 6：设置页与 LLM 配置/测试连接

涉及：`src/repoguard/ui/settings.py`、`api/config.py`、`agents/llm.py`（尽量复用，不改 Provider 协议）。

具体任务：

1. **配置读写**：
   - 读取配置时显示来源（进程环境变量 / `.env` / 默认值）和“是否需要重启”；
   - 保存时按白名单写入本地 `.env`（保留未修改项和注释、原子替换、文件权限收紧），或使用统一本地配置文件并在启动器加载；禁止把密钥写入前端存储、SQLite、日志；
   - 保存后返回掩码状态（如“已配置（****）”），绝不回显完整密钥；对已配置但用户未重新填写的密钥保持原值。
2. **字段范围**：
   - LLM：provider、model、base URL、API Key（密码框）、超时/温度、输入/输出价格（CNY/1K）；名称与现有 `REPOGUARD_LLM_*` 完全兼容；
   - GitHub：App ID、私钥路径（校验可读、不要自动把 PEM 复制进仓库）、Webhook secret、allowlist；PAT 按 P2 安全策略处理；
   - 本地服务：端口/监听（仅 UI 启动器）、diff/文件/扫描大小限制、live 扫描预算默认值；敏感 API Key 只提供掩码/重新生成选项。
3. **就绪判断修正**：
   - 改进 `live_llm_configured` 的判定：不能只看 model 名；至少检查 provider、model 和该 provider 所需凭据（例如 openai-compatible 需要 API Key，必要时 base URL），返回缺失字段列表；
   - 保留 `/health` 原有字段的兼容性，新增字段用于解释缺失项；现有调用方不会被破坏。
4. **测试连接**：
   - 新增 `/ui/api/config/llm/test`：仅使用表单当前值或已保存配置发起最小请求，设短超时；成功返回模型名/耗时/基础统计，失败返回分类错误（缺配置、鉴权失败、网络超时、响应不符合预期），不返回堆栈和密钥；
   - 测试用本地 mock HTTP 服务，不调用真实付费 API。
5. 测试：配置保存/掩码/不覆盖密钥/原子写入；缺失 key 时 `live_configured=false`；测试连接成功/失败/超时；密钥不出现在日志/响应/SQLite；现有 `test_agents_llm`、`test_api_t4` 兼容。

### 3.8 步骤 7：P2 测试与验收

重点测试：

- `tests/unit/test_intellij_bridge.py`（协议模拟）、插件手工验收清单；
- `tests/unit/test_github_private.py`（App/PAT mock、凭据脱敏、权限错误）；
- `tests/unit/test_worker_service.py`（启停状态机、配置门槛、日志脱敏、跨平台进程清理）；
- `tests/unit/test_tasks_eval_index.py`（任务创建/取消/结果、test split 保护、预算）；
- `tests/unit/test_mcp_page.py`（配置生成、自检）；
- `tests/unit/test_settings_llm.py`（配置来源、原子保存、掩码、就绪判定、测试连接）。

验收：按改进文档 6.4 执行 IntelliJ 未保存文件/选区/跳转、私有 GitHub 仓库、Worker 启停与队列、eval/index 页面、MCP 配置/自检、LLM 配置/测试连接和安全回归；全量旧测试仍通过。

**建议提交拆分**：

1. IntelliJ 插件工程 + Bridge 协议兼容/测试；
2. GitHub 私有仓库认证/获取/脱敏测试；
3. Worker 服务管理 + 队列/日志接口/UI；
4. eval/index 任务管理 + 页面 + 测试；
5. MCP 配置助手 + 测试；
6. 设置页 + LLM 就绪修正/测试连接 + 测试；
7. 文档与 P2 验收修补。

---

## 4. P3：增强与实验

### 4.1 目标与进入条件

进入条件：P0～P2 验收通过，核心扫描链路稳定，现有 CLI/API/Docker 兼容；P3 每项能力都必须独立开关，失败不影响主流程。

### 4.2 内部 skill 适配层

1. 先写 ADR 明确“skills”定义：**内置能力描述与配置层**，不是执行任意第三方代码的插件系统；不复制 HelloAgents 或其他受限许可证源码，保留现有归属声明。
2. 初始只包装已有能力：
   - `spring-tx`（对应 TX-001/TX-002）、`mybatis-sql`（MB-001/MB-002）、`cache-consistency`（CA-001/002/003）、`lock-mq`（LK-001/MQ-001）、`concurrency-config`（CC-001/CC-002/SE-001），或按规则类别组织；
   - `ast-context`、`evidence-verifier`、`github-repo-source` 等工具/能力描述；
   - 清单只引用代码中已注册的规则 ID、只读工具名和 Prompt 路径，不执行清单内任意脚本。
3. 加载器只发现受信任内置目录（如随包发布的 `skills/` 清单），校验版本/Schema/引用是否存在；UI“能力中心”展示可用技能、覆盖规则和启用开关；未知/无效清单拒绝并显示原因。
4. 扫描页可按技能选择对应规则组；保持与现有规则全选等价；增加清单/加载器/UI 映射测试。

### 4.3 全行 LLM 深审（实验）

1. 只在独立 feature flag 开启，默认关闭；界面显示实验标签、费用/时间警告和预算上限。
2. 采用分批行块 + 有限上下文，不一次性发送全文件；沿用严格 JSON Schema、`<untrusted_data>`、提示注入隔离和 Verifier 重新校验；输出仍必须通过行号/引文校验。
3. 设置硬限制：目标行数上限、最大批次、单次/总超时、成本上限、取消语义；超限时 `degraded` 并说明，不自动继续烧钱。
4. 先在离线 stub/模拟响应与 `dev`/`val` 上验证，不在开发调参期间使用 `test` split；记录与规则快扫/现有 Agent 复核的质量、成本和延迟对比，如实写入评测文档，不宣称未实测指标。
5. 只有实验指标、稳定性、成本可控后再评估是否开放为正式模式。

### 4.4 桌面壳与部署增强

1. 评估桌面壳（Tauri/Electron/pywebview）打包体积、Python 运行时、Windows 签名、自动更新、许可证和安全边界；在本地 Web 工作台稳定后再立项。
2. 桌面壳只封装启动、托盘、窗口和更新，不复制业务逻辑；仍使用本地 FastAPI 与同一会话安全模型，绝不默认监听公网。
3. 可选 Docker 管理页：仅在检测到 Docker 可用时显示 Compose 状态/日志/说明；不自动暴露端口或创建公网隧道；本机 Docker 不可用时明确提示并链接 `docs/deployment.md`。
4. 质量看板：汇总历史扫描、反馈统计、eval 结果（离线/live 分开显示），明确样本量、时间范围和离线 stub 限制；不自动修改规则。

### 4.5 P3 验收要求

- skill 清单/加载器/能力中心可展示且只引用内置规则/工具；无效清单被拒绝；
- 全行 LLM 深审默认关闭、有预算/取消/降级/实验标签、测试无真实外网依赖；未完成真实 live 评测前文档保持“待实测”；
- 桌面壳/安装包若交付，需通过干净机器安装、启动、卸载、升级和证书/许可证检查；
- 全量测试、ruff、compileall、既有 CLI/API 回归持续通过；相关文档（ADR、用户指南、评测报告、安全说明）同步更新。

---

## 5. 跨阶段质量门禁、测试与提交原则

### 5.1 每阶段统一验证命令

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
.venv/Scripts/python.exe -m ruff check src tests
.venv/Scripts/python.exe -m compileall -q src tests
```

另外按改动范围补充：

- 规则/提示/评测相关：运行规则与离线评测（仅 `dev`/`val`，不把 `test` 当调参集）；
- API/存储/迁移相关：现有 `test_api_t4.py`、`test_storage_t4.py` 及迁移测试；
- 启动脚本/UI/打包相关：干净临时目录/虚拟环境冒烟；静态资源安装后可访问；
- 安全相关：路径穿越、敏感/生成文件跳过、密钥脱敏、提示注入、越权接口、日志/事件/数据库无源码泄漏；
- 真实 GitHub/真实 LLM/Docker 相关：代码侧只做 mock/离线测试；真实环境验证记录到文档并标注未实测项，不伪造结果。

### 5.2 每阶段安全检查清单

- [ ] 新接口都有鉴权/本地会话校验，错误响应不泄漏堆栈、密钥、路径外信息；
- [ ] 新入口不接受任意命令/任意服务启动，只允许白名单；
- [ ] 任何本地文件/GitHub 仓库读取都经用户明确选择、路径/URL 校验和范围限制；
- [ ] 临时工作区/仓库副本在成功、失败、取消、超时后清理；
- [ ] 日志、SSE/WS 事件、SQLite、前端存储、导出文件均不含 API Key/PEM/Webhook secret/PAT/完整源码（用户主动导出报告除外）；
- [ ] 不编译/不运行/不安装监听仓库代码，不自动修复/提交；
- [ ] 不改变现有 `.env`、`.secrets/`、`*.pem`、`.repoguard/`、数据库文件的 gitignore 规则；不提交 `docs/development-plan.md` 等本地规划文件。

### 5.3 提交拆分原则

- 仅在用户明确要求提交/推送时执行；每阶段按“契约/后端/前端或插件/测试文档”拆成可独立评审、测试通过的小提交；
- 提交前检查 `git status`，只添加本任务相关文件，绝不包括 `.env`、数据库、私钥、真实 token、临时缓存或用户未授权的文档改动；
- 每完成一个可独立验收的里程碑更新对应文档与验收记录；未完成真实环境验证的项目明确标注，不写成已通过。

---

## 6. 主要风险与应对

| 风险 | 高发阶段 | 应对 |
| --- | --- | --- |
| 把“逐行检查”误解为每行都调用 LLM，导致成本/延迟失控 | P1/P3 | 默认规则快扫覆盖目标行；LLM 仅复核规则候选；全行 LLM 深审 P3 默认关闭并设预算/行数/超时上限 |
| 前端代码与后端真实能力脱节，出现假按钮/假状态 | P0～P2 | 状态由后端接口驱动；未实现功能显示禁用+原因；每阶段按验收脚本演示 |
| 开放本地路径/IDE 桥接引入越权读取或跨站调用 | P0～P2 | 本机会话 token + Host/Origin 校验；路径授权根限制；符号链接/归档越界检查；安全测试先行 |
| IDE 插件/扩展读取未保存内容造成过期结果或隐私外泄 | P1/P2 | 仅用户触发发送；保存 hash/version 并标过期；不自动后台扫描；日志/事件不含源码 |
| GitHub 仓库获取触发命令注入、恶意归档或限流 | P1/P2 | 严格解析 owner/repo；优先 HTTPS API 归档并做安全解压；不执行 clone 钩子/子模块；mock 测试错误与限流 |
| 规则引擎为适配整文件扫描破坏现有 diff 行为/评测口径 | P1 | 目标行抽象保持 diff 默认语义；先补行为对照测试；现有规则与离线评测作为回归门禁 |
| 真实 LLM 未验收却被界面展示为可用 | P0～P2 | 明确区分离线 stub/live，就绪判断检查完整配置；测试连接不 mock 成功；文档保留待实测标注 |
| Windows/macOS/Linux 启动、进程停止、路径兼容问题 | P0/P2 | 启动脚本和进程管理做跨平台路径/编码/终止测试；保留日志与明确错误；不依赖 shell 注入命令 |
| 前端依赖/静态资源打包遗漏，安装后页面 404 | P0/P1 | 更新 package-data 并在构建产物/干净安装中验证静态资源可访问；P0 不依赖 Node 构建 |
| 范围膨胀拖延核心链路 | 全阶段 | 严格按 P0→P1→P2→P3 推进；IntelliJ/私有仓库/桌面壳/深审不提前混入；每阶段有明确退出条件 |
