# RepoGuard 使用说明（v0.2.0 / V1 + P0/P1/P2/P3 本地工作台）

本文面向首次使用与日常操作，按「安装 → 本地审查 → 配置 → 评测 → API/服务 → GitHub App → 部署/CI → 测试 → 排错」说明 v0.2.0 的现有功能。更深入的架构、权限、部署与评测口径分别见文末[相关文档](#相关文档)。

> 重要边界：RepoGuard 只做 Java/Spring Boot diff 与本地/公开/私有仓库文件的静态分析与只读上下文访问，**不编译、不运行候选仓库代码，不自动修复**；反馈入口只统计、不自动修改规则。真实 GitHub App 安装、真实 LLM live eval 与演示视频需在个人环境完成。P1 详细说明见 [`p1-scan-and-ide.md`](p1-scan-and-ide.md)，P2（IntelliJ 插件、GitHub 私有仓库、Worker 启停、eval/index 任务、MCP 配置、设置与 LLM 测试）见 [`p2-intellij-private-services.md`](p2-intellij-private-services.md)，P3（内置 skills、全行 LLM 深审实验、只读 Docker 页、质量看板）见 [`p3-enhancements.md`](p3-enhancements.md)。

## 1. 环境要求与安装

要求 Python `3.12` 或 `3.13`（`pyproject.toml` 限制 `>=3.12,<3.14`）。以下命令均在仓库根目录执行。

### 1.1 创建虚拟环境并安装

```bash
python -m venv .venv
# Windows Git Bash:
source .venv/Scripts/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

python -m pip install -U pip
python -m pip install -e .
```

如需运行测试、lint 与覆盖率：

```bash
python -m pip install -e ".[dev]"
```

### 1.2 验证安装

```bash
repoguard --help
```

如果激活虚拟环境后 `repoguard` 不在 PATH，统一使用 `python -m repoguard ...`。Windows 终端中文乱码时先设置 UTF-8：

```bash
# Git Bash
export PYTHONUTF8=1
# PowerShell
# $env:PYTHONUTF8="1"
```

CLI 子命令总览：

| 子命令 | 用途 |
| --- | --- |
| `repoguard review` | 对本地 git 变更或 unified diff 文件运行完整审查，输出 JSON/Markdown |
| `repoguard eval` | 在 `dev`/`val`/`test` 上运行 rules 或 agent 模式评测 |
| `repoguard eval-compare` | 在同一 split 上依次运行规则基线与真实 LLM Agent，输出可复核 Live 对比报告 |
| `repoguard index` | 建立/增量更新仓库 AST/XML/配置索引 |
| `repoguard serve` | 启动 FastAPI 服务（`/health`、`/review`、`/feedback`、`/webhooks/github`） |
| `repoguard ui` | 一键启动仅本机回环的图形工作台（P0 diff/git 审查 + P1 统一逐行扫描/IDE Bridge/公开 GitHub + P2 IntelliJ/私有仓库/Worker/eval/index/MCP/设置，默认自动打开浏览器） |
| `repoguard worker` | 独立 Worker：轮询 SQLite 任务队列，拉取 PR diff 并审查/发布 |
| `repoguard feedback stats` | 输出每规则反馈统计（Markdown/JSON） |
| `repoguard mcp` | 以 stdio 启动只读 MCP 工具服务（5 个工具） |
| `repoguard ide setup` | 为 Java 项目生成 VS Code 任务与 IntelliJ External Tools 免插件配置（`--ide all\|vscode\|intellij`） |

## 2. 快速体验：本地审查

### 2.1 使用 diff 文件（无需网络、无需 API Key）

```bash
repoguard review --diff-file eval/diffs/d-pos-01.diff \
  --format md,json \
  --output .repoguard/reports/
```

默认使用确定性 `offline` stub，可完整跑通 `规则候选 → Planner → Reviewer/工具 → Verifier → Reporter` 链路。输出为 `.repoguard/reports/report.md` 与 `.repoguard/reports/report.json`，Markdown 中会定位到类似：

```text
TX-001 HIGH  src/main/java/com/repoguard/shop/order/OrderServiceImpl.java:19-19
同类自调用未经过 Spring 事务代理
```

### 2.2 审查本地 git 仓库变更

```bash
repoguard review --repo . --base main --head HEAD \
  --format md --output .repoguard/reports/pr.md
```

- `--repo` 指定本地 git 仓库目录，`--base`/`--head` 指定 diff 的基准与目标 ref；该过程只读取 git diff，不改动工作区。
- `--diff-file` 与 `--repo`/`--base`/`--head` 互斥；`--repo-dir` 用于指定 diff 对应的仓库目录。
- `--repo-name`、`--base-sha`、`--head-sha` 用于写入报告元数据（省略时有默认值）。

### 2.3 常用审查选项

| 选项 | 说明 |
| --- | --- |
| `--rules TX-001,MB-001` | 仅运行指定规则候选过滤（逗号分隔）；省略时运行全部 12 条规则 |
| `--agent-backend offline\|live` | `offline` 确定性 stub（默认）；`live` 调用真实 LLM，需先配置 `REPOGUARD_LLM_*` |
| `--max-findings N` | 报告中最多保留的 findings 数（默认 10；截断会在报告中可见） |
| `--format md\|json\|md,json` | 输出格式；多格式需配合 `--output` 目录 |
| `--output PATH` | 单格式时为输出文件；多格式时为输出目录（写 `report.md`/`report.json`） |
| `--fail-on CRITICAL\|HIGH\|MEDIUM\|LOW` | CI 门禁：发现达到或高于该严重级别时退出码为 `3` |

12 条规则覆盖事务、MyBatis、缓存、锁、MQ、并发与序列化类别，ID 为：`TX-001`、`TX-002`、`MB-001`、`MB-002`、`CA-001`、`CA-002`、`CA-003`、`LK-001`、`MQ-001`、`CC-001`、`CC-002`、`SE-001`；触发条件与正反例见 [`rules.md`](rules.md)。

### 2.4 接入真实 LLM（可选）

除 `repoguard ui` 与 `repoguard eval-compare` 会读取仓库 `.env` 外，其余 CLI（`review` / `serve` / `worker` / `eval`）仍只读取**进程环境变量**，不会自动读取仓库里的 `.env` 文件。先按 `.env.example` 准备变量，再在终端导出，例如 Git Bash：

```bash
export REPOGUARD_LLM_PROVIDER=openai-compatible   # 支持 openai-compatible 或 helloagents（默认 helloagents）
export REPOGUARD_LLM_MODEL=your-model-name
export REPOGUARD_LLM_API_KEY=your-api-key
export REPOGUARD_LLM_BASE_URL=https://your-endpoint/v1   # 可选
export REPOGUARD_LLM_TIMEOUT=30
export REPOGUARD_LLM_TEMPERATURE=0
export REPOGUARD_LLM_INPUT_CNY_PER_1K=0
export REPOGUARD_LLM_OUTPUT_CNY_PER_1K=0
repoguard review --diff-file eval/diffs/d-pos-01.diff --agent-backend live \
  --format md,json --output .repoguard/reports/live/
```

- 真实 LLM 未配置或配置非法时，`--agent-backend live` 会以配置错误退出；`/health` 的 `model.live_configured` 可判断服务端是否已配置 live LLM。
- 不要把真实 `.env`、API Key 或私钥写入仓库、日志或截图；`.env`、`.repoguard/`、`.secrets/`、`*.pem` 已 gitignore。

### 2.5 本地图形工作台（P0/P1/P2/P3，一键启动）

P0 新增仅本机回环访问的本地图形工作台，适合不熟悉命令行时查看状态、运行 diff/git 审查和浏览历史报告；P1 在同一工作台新增统一逐行扫描（IDE/本地/公开 GitHub 仓库）、只读逐行代码查看器、Agent 时间线与反馈入口；P2 补齐 IntelliJ 集成、GitHub 私有仓库认证、Worker 启停/队列/日志、eval/index 任务、MCP 配置助手与设置/LLM 测试。**IDE 集成默认推荐免插件方式**（VS Code 任务 + IntelliJ 外部工具，一键配置，无需安装扩展/插件，详见 [`ide-zero-plugin.md`](ide-zero-plugin.md)），原扩展/插件为可选方式。

```bash
# Windows：双击仓库根目录 start.bat，或
start.bat

# macOS / Linux / Git Bash
./start.sh

# 手工启动等价命令
python -m repoguard ui --host 127.0.0.1 --port 8000
python -m repoguard ui --no-browser --port 8010
```

- 启动脚本会定位仓库根目录、检查 Python 3.12/3.13（不兼容时给出错误）、按需创建 `.venv` 并安装依赖、设置 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`，再执行 `python -m repoguard ui`。Windows 脚本失败时会暂停窗口方便查看原因；可查看 `.repoguard/logs/ui.log`。
- `--host` 默认 `127.0.0.1`，仅接受 `127.x.x.x`、`localhost`、`::1` 等回环地址（传 `0.0.0.0` 会被拒绝）；`--port` 默认 8000，被占用时在后续 10 个端口内自动回退并写日志提示；`--no-browser` 关闭自动打开浏览器；`--log-level` 控制 uvicorn 日志级别。
- 首次启动若仓库根目录没有 `.env`：从 `.env.example` 复制并把 `REPOGUARD_API_KEY` 占位符替换为随机值，采用私有权限原子写入且**永不覆盖已有 `.env`**。优先级为：当前进程环境变量 > `.env` > 代码默认值；密钥不会打印在终端、日志、页面或 `/ui/api/status` 响应中。
- 启动成功后先轮询 `/health` 返回 200，再打开默认浏览器；运行摘要写入 `.repoguard/run/ui.json`（PID、端口、版本、会话 Cookie 元信息，不存 token），正常退出（Ctrl+C）时清理该文件；日志追加到 `.repoguard/logs/ui.log` 并逐行脱敏。

工作台页面（4 个主入口 + 页内二级页签；主线为「扫描 → 结果 → 历史/质量」）：

左侧主导航收束为 4 个主入口：**启动中心**、**代码扫描**、**历史与质量**、**高级与实验室**；评测、索引、Worker、MCP、Docker、能力中心与设置统一收进「高级与实验室」页签组，按需使用。

| 主入口 | 页签 / 页面 | 能力 |
| --- | --- | --- |
| 启动中心 | 启动中心 | 服务版本/监听地址、存储可用性与报告数、离线 stub/真实 LLM 标签、IDE Bridge 状态、GitHub 与 Worker 状态及队列计数、扩展能力摘要、脱敏后的最近日志（6 张状态卡片按 3 列对齐） |
| 代码扫描 | diff / git 范围（P0） | 上传/粘贴 `.diff` 或 `.patch` 文本；或填写本地 git 仓库路径与 `base`/`head` 引用（也可点击“选择路径”在只读文件夹浏览器中选择包含 `.git` 的仓库目录，手动输入路径同样有效）；选择规则（默认 12 条全选）、`max_findings`、`use_llm`；完成后跳转报告详情 |
| 代码扫描 | 逐行扫描（P1/P2） | 来源切换：IDE 当前文件/选区（**页面内免插件磁盘扫描**：选择已保存的 `.java` / MyBatis `.xml` 文件并可填起止行扫描选区；也支持 `setup-ide` 写入的 VS Code 任务与 IntelliJ 外部工具调用 `ide/repoguard_task.py`；可选扩展/插件 Bridge 未连接时按钮禁用）、本地文件/文件夹、GitHub 仓库（公开 / GitHub App / 本地 PAT，可先 inspect 文件树与分支/commit）；选择规则、`rules_fast`/`agent_review`、离线 stub/真实 LLM、最大发现数、可选 live 预算；查看扫描进度/取消/过期提示、文件与跳过统计、只读分块代码查看器、逐行状态、finding 详情、Agent 时间线与反馈统计 |
| 历史与质量 | 审查记录 | SQLite/内存报告摘要列表、按仓库名片段与状态过滤、刷新、分页（摘要接口不读取完整 `report_json` 或 diff 原文） |
| 历史与质量 | 质量看板（P3） | 时间范围/样本范围/历史扫描/反馈统计/离线与 live 评测汇总卡片；新增“运行可观测性（成本 / 降级 / 耗时）”卡片：扫描成本/降级率/平均耗时/P95、live 评测成本/降级/平均延迟/Schema 合法率；支持导出反馈回归候选集（仅导出，不自动改规则）；历史扫描与反馈、评测结果合并为分组面板，口径与限制单独展示 |
| 高级与实验室 | 设置与模型 | 顶部状态摘要（模型是否就绪与缺失项、GitHub 可用认证方式、配置文件路径）；核心字段优先展示（模型 4 项：Provider / 模型 / Base URL / API Key；GitHub：Allowlist / 本地 PAT / PAT 文件；本地服务：端口 / SQLite 路径），其余字段收进“高级参数”折叠区；LLM 面板提供**当前生效模型、档位（免费/付费/本地）、适配器与连接状态**以及 DeepSeek/通义/智谱 GLM-4.7-Flash（免费）/Kimi/OpenAI/Ollama 快速模板；模型配置保存后即时生效，提供 LLM 分类测试连接（含证书错误提示） |
| 高级与实验室 | 环境自检 | 只读检查监听端口/回环、代理环境变量、TLS/CA 证书与模型配置/连接状态；可运行 TLS 探测（默认 `api.github.com:443`，只握手不发送业务请求），不返回密钥 |
| 高级与实验室 | 能力中心（P3） | 内置能力清单、覆盖规则、启用开关（`.repoguard/skills.json`）与被拒绝清单；不执行清单脚本、不修改规则实现 |
| 高级与实验室 | 评测任务（P2） | 固定白名单 eval 任务：数据集默认 `eval/cases_v1.jsonl`、split `dev/val/test`（`test` 需显式警告确认）、rules/agent、offline stub/live 预检、最大发现数/最大成本、进度/取消、stub/live 与 failed/skipped case、JSON/Markdown 下载 |
| 高级与实验室 | 索引任务（P2） | 固定白名单 index 任务：仓库根目录、缓存目录默认 `.repoguard/index`、`force`、`changed-only`、进度/取消、统计与 JSON/Markdown 下载；不展示源码全文或敏感配置 |
| 高级与实验室 | GitHub 与 Worker（P2） | 认证状态卡片与缺失项（缺项显示为友好名称）、Worker 启动/停止/重启与状态、脱敏运行日志、队列分页与状态筛选、Webhook 地址复制与配置说明（不自动开公网/隧道） |
| 高级与实验室 | MCP 配置（P2） | 两栏布局：顶部统一“仓库根目录 + 生成配置 / 只读自检”工具栏；左侧生成当前 Python `-m repoguard mcp --repo-root <路径>` 的 stdio 客户端 JSON 配置与复制；右侧只读工具紧凑卡片；只读自检只展示摘要 |
| 高级与实验室 | 部署与 Docker（P3，只读） | 仅在 Docker 可用时展示 Compose 状态与脱敏日志；不自动启动容器、不暴露端口、不创建公网隧道；不可用时指向 `docs/deployment.md` |
| 报告详情 | 报告详情 | 从审查记录进入：元信息、摘要、按严重级别筛选 finding、证据/证据引用/建议/置信度/来源；导出 JSON 与 Markdown（Markdown 复用现有渲染器） |

安全与边界：

- 浏览器不持有 `REPOGUARD_API_KEY`：首次打开 `GET /` 时由服务端下发 `HttpOnly` + `SameSite=Strict` 的本地会话 Cookie；`/ui/api/*` 同时校验回环 `Host`、同源 `Origin`（存在时）、自定义请求头 `X-RepoGuard-UI: 1` 与会话 Cookie。原有 `/review`、`/feedback` 等 API 的 `X-API-Key` 校验保持不变，UI Cookie 不能绕过。
- 本地 git 审查仅执行只读 `git diff` 生成差异，不编译、不运行、不修改仓库文件。
- P3 新增“能力中心”“质量看板”“部署与 Docker（只读）”页面与实验模式“全行 LLM 深审（默认关闭）”；不交付桌面壳/安装包（仅评估），界面不会展示不可用的假按钮。架构决策见 [`adr/0004-local-ui-architecture.md`](adr/0004-local-ui-architecture.md)、[`adr/0005-p1-scan-and-ide-bridge.md`](adr/0005-p1-scan-and-ide-bridge.md)、[`adr/0006-p2-intellij-private-services.md`](adr/0006-p2-intellij-private-services.md) 与 [`adr/0007-p3-enhancements-experiments.md`](adr/0007-p3-enhancements-experiments.md)。

### 2.6 统一扫描与逐行可视化（P1）

入口：启动本地工作台后点击左侧 **「代码扫描」**，再切换到顶部页签 **「逐行扫描（IDE / 本地 / GitHub）」**。完整说明、接口表与手工验收清单见 [`p1-scan-and-ide.md`](p1-scan-and-ide.md)，以下为日常使用摘要。

**三种来源**

1. **IDE 当前文件/选区**：推荐**免插件方式**（无需安装扩展/插件）：运行 `setup-ide.bat`（或 `python -m repoguard ide setup --project <Java项目目录>`）一键写入 VS Code `.vscode/tasks.json` 与 IntelliJ `.idea/tools/External Tools.xml`（同时设置 `task.saveBeforeRun=always`）；在 RepoGuard 目录用 `start.bat` 启动工作台，或在 Java 项目根目录执行 `python -m repoguard ui`（后者会生成 `.repoguard/run/ui.json`，同时支持“在 IDE 中定位”；注意不要把本地 `.env`/`.repoguard` 提交到版本库）。然后：VS Code 打开项目后按 `Ctrl+Shift+B` 扫描当前文件，或命令面板 `Tasks: Run Task` 选择“RepoGuard: 扫描选区”；IntelliJ 打开项目后使用 `Tools → External Tools → RepoGuard: 扫描当前文件/选区`（也可在编辑器右键 `External Tools` 中选择）。任务脚本读取已保存的磁盘文件（IntelliJ 请先 `Ctrl+S` 或开启自动保存），以 `ide_vscode` / `ide_intellij` 来源创建扫描，并自动在浏览器打开 `/?view=workbench&scan=<ID>` 结果页；未安装插件时“在 IDE 中定位”尝试调用 `code --goto` / `idea64 --line`，失败自动降级为复制 `文件路径:行号`。完整说明见 [`ide-zero-plugin.md`](ide-zero-plugin.md)。可选插件方式仍保留：启动后仓库根目录生成 `.repoguard/run/ide-bridge.json`（一次性 token，`0600`，退出按 PID 清理），按 [`../ide/vscode/README.md`](../ide/vscode/README.md) 启用扩展后点击状态栏连接，可读取未保存缓冲区并支持 `jump_to` 自动跳转；修改内容后旧扫描会标记“已过期”，不会后台自动重扫；IntelliJ 可选插件见 2.7。
2. **本地文件/文件夹**：输入文件或文件夹路径（单文件可选起止行）。仅扫描 `.java` 与 MyBatis Mapper `.xml`，跳过原因完整展示（`unsupported`/`sensitive`（不读取内容）/`generated`/`too_large`/`too_many_files`/`too_many_lines`/`binary`/`outside_root`/`not_found`/`invalid_path`/`read_error`/`unreadable`/`parse_error`）。默认上限：200 文件、单文件 512,000 字节、累计 50,000 行、候选 500 条、代码查看器每块 400 行。
3. **GitHub 公开仓库**：输入 `owner/repo` 或 `https://github.com/owner/repo`，可选分支/标签/commit SHA 与仓库内目录。可先点“检查仓库与文件树”只读预览（只读元数据/树，不下载源码）；扫描时固定到解析出的 commit SHA，tarball 下载到临时目录并做归档安全检查后转为内存快照并立即删除临时目录。`public` 认证仅访问公开仓库，私有仓库需切换 GitHub App 或本地 PAT（见 2.7）；仅使用公开访问访问私有仓库会返回 `GITHUB_PRIVATE_REPO_UNSUPPORTED`。常见错误包括 `GITHUB_REPO_NOT_FOUND`(404)、`GITHUB_FORBIDDEN`、`GITHUB_RATE_LIMITED`(429)、`GITHUB_TIMEOUT`(504)、`GITHUB_REPO_TOO_LARGE`(413)、`GITHUB_ARCHIVE_UNSAFE`(422)。上限：归档 30 MiB / 1,000 文件 / 解压总 100 MiB。

**扫描模式与标签**

- `rules_fast`（默认）：12 条确定性规则 + 确定性校验/报告，`backend_kind=rules`、`llm_called=false`，模型标签 `deterministic-rules-engine`，时间线明确“仅规则扫描/未调用 LLM”。
- `agent_review` + `offline`：离线 stub（`backend_kind=offline_stub`），验证链路结构，不发起外部请求，不代表真实模型效果；无候选时不调用后端。
- `agent_review` + `live`：需要配置 `REPOGUARD_LLM_*`，未配置返回 `503 LLM_NOT_CONFIGURED`；仅复核规则候选，不做整文件无候选深度审查。
- `max_findings` 默认 20（允许 1–100）；可选 `max_cost_cny`/`max_llm_calls` 在 Reviewer 批次边界检查，超出后降级并说明原因；`timeout_s` 默认 120 秒、最大 600 秒。

**快照生命周期与隐私**

- 源码只读快照只保存在当前服务进程内存，不写入 SQLite/日志/事件；成功/降级结果在 `expires_at`（默认 900 秒）前可通过只读代码查看器分块查看，失败/取消/超时/过期/重启后返回 `source_available=false`、`source_cleaned=true`，代码查看器返回 `410 SOURCE_EXPIRED`，历史仍保留报告与元数据。
- 持久化只新增 `scan_runs` 元数据表（SQLite `schema user_version=6`）；响应/SSE 不含完整源码、密钥或 IDE token；代码查看器是受本地 UI 会话保护的唯一预期源码展示通道。
- 反馈 `POST /ui/api/scans/{id}/feedback` 与 `GET /ui/api/feedback/stats` 仅记录统计，响应 `auto_rule_changes=false`，不会自动禁用/降权/修改规则；`finding_id`/`finding_index`/`fingerprint` 三选一。
- 取消在文件/批次边界生效；刷新页面或服务重启后可回查历史扫描，但源码查看不可用，需要重新扫描。详细接口（`/ui/api/scans*`、`/ui/api/github/repo/inspect`、`/ui/api/ide/*`、`WS /ui/ide/ws`）见 [`p1-scan-and-ide.md`](p1-scan-and-ide.md)。

### 2.7 IntelliJ、私有仓库与可选服务管理（P2）

P2 在本地工作台补齐以下六项能力，完整接口、错误码、安全说明与手工验收清单见 [`p2-intellij-private-services.md`](p2-intellij-private-services.md)。

1. **IntelliJ 集成（推荐免插件，无需安装插件）**：优先使用 `setup-ide.bat` / `python -m repoguard ide setup --project <Java项目>` 生成 `.idea/tools/External Tools.xml`，在 IntelliJ 的 `Tools → External Tools → RepoGuard: 扫描当前文件/选区` 触发扫描并自动打开结果页（详见 [`ide-zero-plugin.md`](ide-zero-plugin.md)）。**可选插件方式（安装失败时不影响使用）**：`ide/intellij/`（Java 17 / IntelliJ 2023.3 / MIT），按 [`../ide/intellij/README.md`](../ide/intellij/README.md) 用 Gradle `buildPlugin` 生成 `repoguard-local-bridge-intellij-0.1.0.zip`，在 IntelliJ 中通过磁盘安装或复制到插件目录后重启。插件从本地运行描述文件 `.repoguard/run/ide-bridge.json` 或设置读取回环 host/port/token，只允许连回环；平时只发送当前文件元数据（相对路径、是否未保存、选区/光标），仅用户显式点击“扫描当前文件/扫描选区”时发送 `Document.getText()`（含未保存内容）。`protocol_version=1` 不匹配时拒绝；finding `jump_to` 通过 `OpenFileDescriptor(project, virtualFile, line-1, column-1).navigate(true)` 跳转，失败会回 `jump_ack` 失败并提示复制 `文件路径:行号`。未连接插件时，工作台明确提示**仅扫描磁盘文件，无法读取未保存内容**；完整 IntelliJ 宿主构建/安装/跳转需在目标环境手工验证。
2. **GitHub 私有仓库**：工作台「逐行扫描」与「GitHub 与 Worker」页可选择 `public` / `GitHub App` / `本地 PAT`。App 模式需配置 `REPOGUARD_GITHUB_APP_ID`、`REPOGUARD_GITHUB_PRIVATE_KEY_PATH`、`REPOGUARD_GITHUB_INSTALLATION_ID` 与精确 `REPOGUARD_GITHUB_ALLOWED_REPOS`（fail-closed，空 allowlist 拒绝所有私有仓库）；PAT 模式从 `REPOGUARD_GITHUB_PAT` 或权限受保护的 `REPOGUARD_GITHUB_PAT_FILE` 读取（建议 fine-grained `contents: read`，不要把 token 写进 `.env` 提交）。支持元数据/分支/commit/文件树/归档读取，扫描记录 `commit_sha` 与 `auth_mode`/`auth_label`；token/私钥/PAT 不进入 SQLite、报告、日志、事件、响应或前端存储。`GITHUB_REPO_NOT_FOUND` 会给出私有仓库权限/安装/allowlist 的排查提示。

   **GitHub 网络请求失败排查**：若错误为 `GITHUB_FETCH_FAILED · GitHub 网络请求失败` 或 `GITHUB_TLS_ERROR`，通常不是仓库或认证问题，而是本机 HTTPS 被加速工具/安全软件/代理拦截（例如 SteamTools / Watt Toolkit 会替换证书），而 Python 默认只信任 certifi 公共根证书。处理方式：关闭对应 HTTPS 加速/代理后重试；或把可信根证书与 `certifi` 合并为 PEM bundle，并在「设置与模型 → 本地服务 → 高级参数 → 自定义 CA 证书」填写路径（或设置 `REPOGUARD_CA_BUNDLE` / `SSL_CERT_FILE`）。`GITHUB_PROXY_ERROR` 请检查 `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`。另外请确认仓库 owner/repo 拼写正确（例如 `anthropics/...` 而非 `anthopics/...`），并注意 RepoGuard 只扫描 `.java` 与 MyBatis Mapper `.xml`，纯其他语言仓库会显示 0 个可检查文件。
3. **Worker 服务管理**：仅允许管理 `worker` 白名单服务，使用当前 Python `-m repoguard worker`、固定参数、`shell=False`；状态为 `stopped/starting/running/stopping/error`，运行状态写 `.repoguard/run/worker.json`，日志写 `.repoguard/logs/worker.log`。启动前检查 App ID/私钥/allowlist/数据库，重复启动返回当前状态，停止/重启跨平台处理受管进程树，日志与错误脱敏；工作台还提供分页队列（`/ui/api/jobs` 兼容 `/ui/api/queue/jobs`、`/ui/api/services/worker/jobs`）和 Webhook 地址复制/配置说明（不自动开公网/隧道）。
4. **eval/index 任务页面**：仅白名单 eval/index 子进程任务，任务目录 `.repoguard/tasks/<id>/`。eval 默认 `eval/cases_v1.jsonl`，可选 `dev/val/test`，其中 `test` 必须显式勾选警告确认（开发调参期不要使用 `test`）；支持 rules/agent、offline stub/live 预检、最大发现数与最大成本、进度/取消、stub/live 及 failed/skipped case、JSON/Markdown 下载。index 支持仓库根、incremental/force/changed-only、默认缓存 `.repoguard/index`、统计与下载；不展示源码全文或敏感配置。
5. **MCP 配置助手**：从现有 5 个只读 MCP 工具定义生成当前 Python 的 `python -m repoguard mcp --repo-root <路径>` stdio 客户端 JSON 配置片段，校验仓库根存在且为目录，可复制配置与查看客户端说明；只读自检通过受控 stdio 子进程执行 `initialize`/`list_tools` 与一次安全 `search_code` 调用，只展示摘要，不展示工具返回源码，不提供公网 MCP。
6. **设置与 LLM 测试**：设置页显示每个配置的来源（进程环境变量 > `.env` > 默认值），密钥只显示掩码，留空保存表示保持已有密钥；保存只更新白名单字段并原子写入 `.env`（保留注释与其他条目），不把密钥写入 SQLite/日志/前端存储，部分配置需重启服务生效。`/ui/api/config/llm/test` 用短超时最小请求测试模型配置并按类别返回结果，不回显密钥、堆栈或上游响应体；live 可用需 provider、model 及对应凭据/`REPOGUARD_LLM_BASE_URL` 齐全。

### 2.8 P3 增强与实验

P3 在默认关闭实验能力的前提下提供以下能力，完整说明、接口、硬限制与手工验收见 [`p3-enhancements.md`](p3-enhancements.md)：

1. **能力中心（内置 skills）**：`src/repoguard/skills/builtin/*.json` 随包发布，由 `schemas/skill.schema.json` 校验；5 个规则组无重复覆盖 12 条规则，另有 3 个能力描述（只引用既有规则/只读工具/Prompt，不含脚本/命令）。非法/未知/重复清单被拒绝并显示原因；启用状态保存在 `.repoguard/skills.json`；工作台“能力中心”可切换开关，扫描页可按技能选择规则组（禁用技能不可用，与显式 `rules` 不一致返回 `SKILL_RULES_CONFLICT`）。
2. **全行 LLM 深审（实验，默认关闭）**：需设置 `REPOGUARD_ENABLE_DEEP_SCAN=true` 并重启工作台，扫描模式选择“实验：全行 LLM 深审”并显式勾选确认（API 需 `mode=deep_scan` + `confirm_deep_scan=true`）；按行块发送受限上下文（`<untrusted_data>` 隔离），严格 Schema + Verifier 校验；硬限制目标行 200 / 最大批次 8 / 单次 20s / 默认成本 0.5 CNY（硬上限 5 CNY），超限/超时/Schema 失败/预算耗尽降级停止、取消在块边界生效；仅归入现有 12 条规则分类，真实 live 质量/成本/延迟待实测（见 [`p3-experimental-report.md`](p3-experimental-report.md)）。
3. **部署与 Docker（只读）**：仅在 Docker CLI/daemon 可用且存在 `docker-compose.yml` 时展示 Compose 状态与脱敏日志；不可用时提示并指向 `docs/deployment.md`；固定只读命令，不自动启动容器、不自动暴露端口或创建隧道。
4. **质量看板**：汇总历史扫描元数据、反馈统计（`auto_rule_changes=false`）与 eval 结果（规则/离线 stub 与 live 分组），展示样本量、时间范围与离线 stub 限制，不自动修改规则。
5. **桌面壳评估**：仅评估 Tauri/Electron/pywebview 的体积、Python 运行时、签名、更新、许可证与安全边界（ADR 0007），P3 不交付桌面壳/安装包。

## 3. 配置项说明

完整模板见 [`../.env.example`](../.env.example)。常用环境变量：

| 变量 | 默认/说明 |
| --- | --- |
| `REPOGUARD_API_HOST` | API 监听地址，默认 `127.0.0.1`；非 localhost 绑定必须设置 `REPOGUARD_API_KEY` |
| `REPOGUARD_API_KEY` | 客户端通过 `X-API-Key` 发送的 API Key；缺失时 `/review` 在未配置状态下按本机规则处理，反馈 API 强制要求配置 |
| `REPOGUARD_DB_PATH` | SQLite 数据库路径，默认 `.repoguard/repoguard.db`（WAL 模式） |
| `REPOGUARD_MAX_DIFF_BYTES` / `REPOGUARD_MAX_FILES` | API 单次请求 diff 字节上限（默认 1,000,000）与文件数上限（默认 300） |
| `REPOGUARD_REVIEW_TIMEOUT_S` | 单次审查超时秒数，默认 60 |
| `REPOGUARD_MAX_STORED_REVIEWS` | API 最多保存的审查记录数，默认 1000 |
| `REPOGUARD_LLM_PROVIDER` / `REPOGUARD_LLM_MODEL` / `REPOGUARD_LLM_API_KEY` / `REPOGUARD_LLM_BASE_URL` | 真实 LLM 后端配置：provider 支持 `openai-compatible` 与 `helloagents`（默认 `helloagents`）；留空或未配置时使用离线 stub |
| `REPOGUARD_LLM_TEMPERATURE` / `REPOGUARD_LLM_TIMEOUT` / `REPOGUARD_LLM_INPUT_CNY_PER_1K` / `REPOGUARD_LLM_OUTPUT_CNY_PER_1K` | 温度、超时与估算单价（CNY/1K tokens） |
| `REPOGUARD_LLM_THINKING` / `REPOGUARD_LLM_MAX_RETRIES` / `REPOGUARD_LLM_RETRY_BACKOFF_S` / `REPOGUARD_LLM_MAX_BACKOFF_S` / `REPOGUARD_LLM_CONCURRENCY` / `REPOGUARD_LLM_MAX_TOKENS_CAP` | 可选模型适配覆盖：思考开关（`auto` 默认按模型档位）、重试/退避/并发与截断扩容上限；留空按档位默认，详见 [`model-adaptation.md`](model-adaptation.md) |
| `REPOGUARD_CA_BUNDLE` | 自定义 CA 证书 PEM 路径（优先于 `SSL_CERT_FILE`），用于 HTTPS 被本机加速工具/代理拦截时的 GitHub 与 LLM 连接 |
| `REPOGUARD_SCAN_RETRIEVAL_CONTEXT` | 扫描时是否向 Reviewer 注入索引检索上下文，默认开启；`0/false/off/no/disabled` 关闭（进程环境变量，启动前设置，不通过 `.env`） |
| `REPOGUARD_GITHUB_APP_ID` / `REPOGUARD_GITHUB_PRIVATE_KEY_PATH` | GitHub App ID 与 PEM 私钥路径（私钥放仓库外） |
| `REPOGUARD_GITHUB_INSTALLATION_ID` | GitHub App 在目标账号/组织上的 Installation ID；私有仓库 App 模式必填 |
| `REPOGUARD_GITHUB_WEBHOOK_SECRET` | Webhook HMAC-SHA256 密钥；未配置时 `POST /webhooks/github` 返回 503 |
| `REPOGUARD_GITHUB_ALLOWED_REPOS` | 逗号分隔精确 `owner/repo` allowlist，大小写不敏感；空值拒绝所有仓库（私有仓库访问 fail-closed） |
| `REPOGUARD_GITHUB_PAT` / `REPOGUARD_GITHUB_PAT_FILE` | 可选本地 GitHub PAT（fine-grained，建议仅 `contents: read`）；优先使用受保护文件而非在 `.env` 中明文保存 |
| `REPOGUARD_GITHUB_WEBHOOK_MAX_BYTES` | Webhook 原始请求体上限，默认 5 MiB |
| `REPOGUARD_GITHUB_API_BASE_URL` / `REPOGUARD_GITHUB_HTTP_TIMEOUT_S` | GitHub API 基址与超时（默认 `https://api.github.com`、10s） |
| `REPOGUARD_GITHUB_SKIP_DRAFT` | 是否跳过草稿 PR，默认 `true` |
| `REPOGUARD_GITHUB_PIPELINE_CONFIG_HASH` | Webhook 幂等键中的流水线配置命名空间，默认 `mvp-v1` |
| `REPOGUARD_GITHUB_WORKER_POLL_INTERVAL_S` / `REPOGUARD_GITHUB_JOB_LEASE_S` / `REPOGUARD_GITHUB_JOB_MAX_ATTEMPTS` / `REPOGUARD_GITHUB_JOB_RETRY_BASE_S` | Worker 轮询间隔、租约超时、最大尝试次数与重试退避基数 |
| `REPOGUARD_UI_PORT` | 本地图形工作台默认端口（仅回环，默认 8000；端口占用时启动器会尝试后续端口） |
| `REPOGUARD_LIVE_BUDGET_DEFAULT_CNY` | 工作台预填的 live eval 最大成本预算（CNY，留空按 1.0） |
| `REPOGUARD_ENABLE_DEEP_SCAN` | P3 实验“全行 LLM 深审”独立开关，默认 `false`；开启后需重启工作台，仍需扫描请求显式确认与预算/超时限制 |

## 4. 索引与 MCP 工具（可选）

### 4.1 建立/更新仓库索引

```bash
repoguard index --repo . --json
# 强制重建
repoguard index --repo . --force --json
# 仅输出本次新增/重建/移除文件（仍更新完整缓存）
repoguard index --repo . --changed-only
```

默认缓存目录为 `<repo>/.repoguard/index`，可用 `--cache-dir` 覆盖。索引包含 Java AST、MyBatis XML、脱敏配置键与一跳关系；不编译 Java，不保存配置凭据。

### 4.2 启动只读 MCP 工具服务

```bash
repoguard mcp --repo-root . --audit-log .repoguard/audit.jsonl
```

通过 stdio 暴露 5 个只读工具（`git_diff`、`read_file`、`query_ast`、`run_rule`、`search_code`），受路径 jail、白名单与响应上限约束；审计日志只记录元数据，不记录源码或凭据。

## 5. 评测使用

基准集 v1.0 位于 `eval/cases_v1.jsonl`：120 条（70 正 / 50 负，82 标签），切分为 `dev 72 / val 24 / test 24`，test 来自留出仓库并在评估前冻结。**开发调参请只使用 `dev`/`val`，`test` 仅用于冻结后的最终报告。**

### 5.1 纯规则基线（不调用 LLM）

```bash
repoguard eval --dataset eval/cases_v1.jsonl --split val --mode rules \
  --output .repoguard/reports/rules-v1-val.json \
  --markdown-output .repoguard/reports/rules-v1-val.md
```

- 省略 `--predictions` 时使用内置规则引擎；`--predictions FILE` 可回放预测 JSONL（仅 rules 模式，每行 `{case_id, findings}`）。
- 省略 `--output` 时 JSON 报告打印到 stdout；`--format md|json|md,json` 可显式指定文件/目录输出（与 `--markdown-output` 互斥）。

### 5.2 Agent 全链路

```bash
# 离线 stub：验证链路、Schema 与评测聚合，不代表真实 LLM 效果
repoguard eval --dataset eval/cases_v1.jsonl --split val \
  --mode agent --agent-backend offline \
  --output .repoguard/reports/agent-offline-v1-val.json \
  --markdown-output .repoguard/reports/agent-offline-v1-val.md

# 真实 LLM（需先导出 REPOGUARD_LLM_* 环境变量）
repoguard eval --dataset eval/cases_v1.jsonl --split val \
  --mode agent --agent-backend live \
  --max-cost-cny 2.0 \
  --output .repoguard/reports/agent-live-v1-val.json \
  --markdown-output .repoguard/reports/agent-live-v1-val.md
```

- `--max-findings N` 控制 agent 报告保留的 findings 数（默认 10）。
- `--max-cost-cny X` 仅支持 `--mode agent`：要求有限非负数；runner 在 **case 之间**检查累计 LLM 成本，达到上限后不再调用后续 case 的 agent，并把跳过的 case 标记为失败；报告 `cost.note` 记录上限、累计成本与跳过数量。预算在 case 边界检查，单个 case 执行中可能小幅超出上限。
- 当前离线结果见 [`eval-report-v2.md`](eval-report-v2.md)：`with_synthetic` 受控集上 rules 与 offline agent 为满分；`real_only` 因没有真实正例正指标为 **N/A**，不能把合成满分当作真实 PR 效果；真实 LLM 的召回/F1/误报/P95/成本仍需配置 Key 后 live 实测。
- 历史 v0 报告保留在 [`eval-report-v1.md`](eval-report-v1.md)。

## 6. HTTP 服务（FastAPI）

### 6.1 启动

```bash
# 本机默认（/review 无需 Key，但反馈 API 仍要求配置 REPOGUARD_API_KEY）
repoguard serve --host 127.0.0.1 --port 8000

# 对外或容器内绑定：必须设置 REPOGUARD_API_KEY
export REPOGUARD_API_KEY="replace-with-a-long-random-token"
repoguard serve --host 0.0.0.0 --port 8000
```

### 6.2 接口

| 方法与路径 | 鉴权 | 说明 |
| --- | --- | --- |
| `GET /health` | 公开 | 返回 `status`、`version`、模型/provider 摘要（含 `live_configured` 与缺失项 `missing` 列表）、数据库后端与 GitHub 配置布尔摘要；不返回任何密钥 |
| `POST /review` | 配置 Key 或非 localhost 时需 `X-API-Key` | 接收 diff 文本与元数据，返回报告与响应头 `X-Review-Id` |
| `GET /review/{id}` | 同 `/review` | 从 SQLite 回查已持久化报告 |
| `POST /feedback` | 强制 `X-API-Key` 且服务端必须配置 `REPOGUARD_API_KEY` | 记录 `accepted`/`false_positive`/`ignored`（只统计不改规则） |
| `GET /feedback/stats` | 同上 | 输出按规则的反馈统计 JSON（`auto_rule_changes=false`） |
| `POST /webhooks/github` | Webhook 签名鉴权（不要求 `X-API-Key`） | 验签/过滤/幂等入队，不在请求内调用 LLM |
| `/`、`/ui/api/*`、`WS /ui/ide/ws` | 仅 `repoguard ui` 启用；回环 Host + `Origin` + `X-RepoGuard-UI: 1` + 会话 Cookie（WebSocket 为回环校验 + 首条 hello token） | 本地工作台页面、状态/历史/日志、P1 统一扫描/事件流/代码查看器/反馈/GitHub inspect/IDE Bridge，P2 设置（`/ui/api/settings`、`/ui/api/config/llm/test`）、服务与队列（`/ui/api/services*`、`/ui/api/jobs*`）、任务（`/ui/api/tasks*`、`/ui/api/eval/*`、`/ui/api/index/*`）、MCP（`/ui/api/mcp*`），以及 P3 能力（`/ui/api/skills*`）、只读 Docker（`/ui/api/docker/*`）与质量看板（`/ui/api/dashboard`）；默认 `repoguard serve` 不注册这些路由（P1 见 [`p1-scan-and-ide.md`](p1-scan-and-ide.md)，P2 见 [`p2-intellij-private-services.md`](p2-intellij-private-services.md)，P3 见 [`p3-enhancements.md`](p3-enhancements.md)） |

> 本地工作台说明：`repoguard serve` 保持原 API 行为（`create_app(..., enable_ui=False)`）；只有 `repoguard ui` 会启用界面与 `/ui/api/*`。浏览器会话 Cookie 仅用于本地 UI 内部调用，不会绕过 `/review` 的 `X-API-Key` 校验。

`POST /review` 请求体字段（`extra="forbid"`，拒绝额外字段与服务器路径）：

```json
{
  "repo": "octo-org/shop",
  "base_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "head_sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "diff": "diff --git a/... b/...\n...",
  "rules": ["TX-001"],
  "max_findings": 10,
  "use_llm": false
}
```

- `rules` 可省略；提供时不能为空且必须是已知规则 ID。
- `use_llm` 表示是否尝试使用已配置的 LLM 后端（未配置时按服务端配置行为处理；`/health.model.live_configured` 可查看状态）。
- 错误统一返回 `{"error":{"code","message","details?"}}`；常见状态码：401 未授权、413 diff/请求体超限、422 请求/diff 非法、503 未配置依赖/存储不可用、504 审查超时、500 内部错误。

调用示例（先用 Python 生成包含 diff 的请求文件，避免 shell 转义问题）：

```bash
python - <<'PY'
import json
from pathlib import Path
diff = Path("eval/diffs/d-pos-01.diff").read_text(encoding="utf-8")
Path(".repoguard/request.json").write_text(json.dumps({
    "repo": "demo/shop",
    "base_sha": "a" * 40,
    "head_sha": "b" * 40,
    "diff": diff,
}), encoding="utf-8")
PY

curl -s http://127.0.0.1:8000/health
curl -i -X POST http://127.0.0.1:8000/review \
  -H 'Content-Type: application/json' \
  -H "X-API-Key: $REPOGUARD_API_KEY" \
  --data-binary @.repoguard/request.json
```

## 7. GitHub App、Webhook、Worker 与反馈

详细创建步骤、权限清单、curl 验签示例见 [`github-app.md`](github-app.md)。

### 7.1 最小权限

GitHub App 只申请：`metadata: read`、`contents: read`、`pull_requests: write`、`issues: read`；订阅 **Pull request** 与 **Issue comment** 事件。不申请 `issues: write` 或 `contents: write`，不自动修改仓库代码。

### 7.2 启用 Webhook 与 Worker

1. 在 `.env`/进程环境中配置 `REPOGUARD_GITHUB_APP_ID`、`REPOGUARD_GITHUB_PRIVATE_KEY_PATH`、`REPOGUARD_GITHUB_WEBHOOK_SECRET`、`REPOGUARD_GITHUB_ALLOWED_REPOS`（私有仓库还需 `REPOGUARD_GITHUB_INSTALLATION_ID`）。
2. 启动 API 服务提供 `POST /webhooks/github`，再启动独立 Worker（也可在本地工作台「GitHub 与 Worker」页启动/停止/重启并查看日志与队列，见 2.7）：

```bash
# 常驻轮询
repoguard worker
# 只处理一个任务后退出（队列为空时输出 processed=false）
repoguard worker --once --worker-id local-worker-1
```

Webhook 处理顺序：限制请求体大小 → 校验 `X-Hub-Signature-256`（验签先于 JSON 解析）→ 过滤事件/动作/草稿 → 校验 allowlist → 同事务写入 `webhook_deliveries` 与 `jobs`。状态码：新任务 202、重复 200、不支持事件/动作/草稿/非 allowlist 204、签名非法 401、请求体超限 413、JSON/payload/头非法 400、未配置 secret 503。

Worker 行为：原子领取任务（`BEGIN IMMEDIATE`）、租约超时回收、有限重试退避；先核对 PR 当前 HEAD 与任务 `head_sha`，不一致标记 `superseded`；拉取 diff 后在隔离 workspace 内审查并持久化报告；随后发布评论。

### 7.3 评论发布

- 摘要评论使用隐藏 marker 做存在则更新、不存在则创建，内容包含状态/降级原因、严重级别统计、Top 3 摘要；不上传完整 diff 或源码。
- 行内评论只选 `CRITICAL`/`HIGH` 且置信度 ≥ 0.80 的 finding，最多 3 条，且位置必须命中最新 diff 的新增行（`side=RIGHT`、`line=<新行号>`）；GitHub 返回 422 时不再重试该位置，合并进摘要评论。
- 发布前后复核 PR HEAD；同一 HEAD/fingerprint 重跑不会重复创建评论。

### 7.4 反馈指令与统计

只接受 PR 上 `created` 的 `issue_comment`，评论者 `author_association` 仅允许 `OWNER`/`MEMBER`/`COLLABORATOR`，目标 finding 必须属于该 repo/PR 最新一次 run：

```text
/rg accept <finding_id|fingerprint> [note]
/rg false-positive <finding_id|fingerprint> [note]
/rg ignore <finding_id|fingerprint> [note]
```

同一评论重放幂等（`200 duplicate`）；日志与响应不包含评论正文、note 或签名。也可用鉴权 API `POST /feedback` 提交（请求体字段：`action`、`finding_id`、`repo`、`pr_number`、`actor`、可选 `comment`），或查看统计：

```bash
curl -s http://127.0.0.1:8000/feedback/stats -H "X-API-Key: $REPOGUARD_API_KEY"
repoguard feedback stats --db .repoguard/repoguard.db --format md
repoguard feedback stats --db .repoguard/repoguard.db --format json \
  --output .repoguard/reports/feedback.json
```

反馈只用于统计（`auto_rule_changes=false`），**不会自动禁用、降权或修改任何规则**。

## 8. Docker Compose 与部署

完整部署步骤（本地 Compose、cloudflared/ngrok tunnel、小 VPS + Caddy TLS、SQLite 备份、Worker 私钥权限）见 [`deployment.md`](deployment.md)。

```bash
cp .env.example .env    # 填写 REPOGUARD_API_KEY 等，不要提交 .env
docker compose config
docker compose up -d --build
curl http://127.0.0.1:8000/health

# 启用可选的 GitHub App Worker（需准备 .secrets/github-app.pem，容器内路径 /run/secrets/github-app.pem）
docker compose --profile github up -d --build

# 停止（保留 repoguard-data 命名卷）
docker compose down
```

- 默认 `app` 只绑定宿主机 `127.0.0.1:8000`，使用只读根文件系统、`tmpfs /tmp`、`cap_drop: ALL` 与 `no-new-privileges`，SQLite 持久化在命名卷 `repoguard-data` 的 `/app/.repoguard`。
- 也可直接 `docker build -t repoguard:0.2.0 .` 与 `docker run --env-file .env -v repoguard-data:/app/.repoguard ...`。
- 当前开发环境无 Docker daemon，Compose/Dockerfile 仅做静态与 YAML 校验；首次部署请在宿主机实际验证。

## 9. CI 与 live eval

- `.github/workflows/ci.yml`：在 `pull_request`、`push main`、`workflow_dispatch` 上运行 `lint`（`python -m ruff check src tests`、`compileall`）、`test`（离线测试与覆盖率，`--cov-fail-under=70`）与 `rules-eval`（在 `eval/cases_v1.jsonl` 的 `dev` 与 `val` 上运行确定性 `--mode rules`，上传报告 artifact）；不引用任何 Secrets。
- `.github/workflows/live-eval.yml`：仅 `workflow_dispatch` 与每周 `schedule` 触发，并限制 `github.repository == 'Nuanyt/repoguard-java-agent'`，**不会在 PR 或 fork PR 上运行**。使用 GitHub Secrets `REPOGUARD_LLM_API_KEY` 与 Variables `REPOGUARD_LLM_MODEL` 等，手动输入 `split` 与 `max_cost_cny`（默认 2.0 CNY），执行 `--mode agent --agent-backend live --max-cost-cny ...`，上传 `live-eval-reports` artifact。
- 可在仓库 Settings → Environments 创建 `live-eval` 并开启 Required reviewers，为手动 live eval 增加人工审批。

## 10. 测试与验证

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m pytest -q \
  --cov=repoguard --cov-report=term-missing:skip-covered

.venv/Scripts/python.exe -m ruff check src tests
.venv/Scripts/python.exe -m compileall -q src tests
```

当前基线（P0/P1/P2/P3 + 后续改进路线完成后）：**774 passed, 2 skipped**（776 collected），Python 语句覆盖率 **86%**（22004 stmts / 3013 miss）；所有单测/集成测试离线运行（LLM 使用离线 stub/脚本化桩，GitHub API 使用 `httpx.MockTransport`，Worker/eval/index/MCP 使用受控 mock 子进程与模拟 Bridge，P3 深审使用离线 stub/mock、Docker 使用注入 runner）；前端关键路径已由 Playwright + 系统 Edge E2E 覆盖（`tests/e2e/test_playwright_ui.py`）。P1/P2/P3 手工验收清单与真实环境未验证项（真实 VS Code/IntelliJ 宿主插件、真实 GitHub 私有网络、真实 Worker 进程树、真实 LLM live、真实 Docker daemon、桌面壳）见 [`p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`p2-intellij-private-services.md`](p2-intellij-private-services.md) 与 [`p3-enhancements.md`](p3-enhancements.md)。V1 端到端离线联调可单独运行：

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest -q tests/unit/test_v1_e2e.py
```

详细模块覆盖率与安全用例矩阵见 [`test-coverage.md`](test-coverage.md)。

## 11. 常见问题与排错

| 现象 | 处理方式 |
| --- | --- |
| 中文输出乱码 | 设置 `PYTHONUTF8=1`（Git Bash）或 `$env:PYTHONUTF8="1"`（PowerShell） |
| `repoguard` 命令找不到 | 在项目虚拟环境中使用 `python -m repoguard ...`，并确认当前目录为仓库根目录 |
| `--agent-backend live` 报配置错误 | 检查 `REPOGUARD_LLM_PROVIDER`/`MODEL`/`API_KEY` 等是否已导出到**当前进程环境**；CLI 模式不会自动读取 `.env`，仅 `repoguard ui` 启动器会加载/生成 `.env` |
| `/review` 返回 401 | 服务端配置了 `REPOGUARD_API_KEY` 或绑定非 localhost 时，请求需带 `X-API-Key`（`repoguard ui` 首次生成的 `.env` 会自动配置随机 Key） |
| `/feedback`、`/feedback/stats` 返回 401 | 服务端未配置 `REPOGUARD_API_KEY` 或请求 Key 不匹配；反馈 API 即使本机也强制要求配置 |
| `/review` 返回 413 / 422 | diff 超出 `REPOGUARD_MAX_DIFF_BYTES`/`REPOGUARD_MAX_FILES`，或请求体含多余字段/非法 diff/未知规则；查看错误 `code`，响应不会回显输入或服务器路径 |
| `repoguard ui` 启动失败或端口变化 | 仅允许回环地址（`127.0.0.1`/`localhost`/`::1`）；端口被占用会自动尝试后续端口，实际地址以终端输出、`.repoguard/run/ui.json` 或 `.repoguard/logs/ui.log` 为准 |
| 本地工作台页面提示重新建立会话（401） | 重新访问首页 `http://127.0.0.1:<port>/` 刷新会话 Cookie；不要用其他站点页面或旧标签页调用 `/ui/api/*` |
| 找不到文件夹扫描/IDE/GitHub/私有仓库/服务/任务/MCP/设置入口 | 入口已按 4 个主导航合并：`代码扫描`（页签：diff / git 范围、逐行扫描，含本地文件/文件夹、VS Code 与 IntelliJ 免插件/Bridge、公开/GitHub App/PAT 私有仓库）、`历史与质量`（页签：审查记录、质量看板）、`高级与实验室`（页签：设置与模型、环境自检、能力中心、评测任务、索引任务、GitHub 与 Worker、MCP 配置、部署与 Docker）；P3 计划项（桌面安装包、自动修复）不提供入口 |
| IntelliJ 插件无法构建或连接 | 改用免插件方式：`setup-ide.bat` 或 `python -m repoguard ide setup --project <Java项目>` 写入 `.idea/tools/External Tools.xml`，在 `Tools → External Tools → RepoGuard` 触发（先保存文件，工作台在项目根目录启动）；详见 [`ide-zero-plugin.md`](ide-zero-plugin.md)。如仍需可选插件，需要 JDK 17 与 IntelliJ 2023.3 平台构建 zip 后从磁盘安装；未连接时工作台明确提示仅扫描磁盘文件；`jump_to` 失败时复制 `文件路径:行号` |
| GitHub 私有仓库返回 `GITHUB_REPO_NOT_FOUND`/认证错误 | 确认仓库在 `REPOGUARD_GITHUB_ALLOWED_REPOS` 精确 allowlist 内；App 模式检查 App ID、PEM 路径、Installation ID 与安装范围；PAT 模式检查 `REPOGUARD_GITHUB_PAT`/`PAT_FILE` 权限与 `contents: read`；错误信息已脱敏，不要粘贴 token |
| Worker 启动失败/重复启动/停止不掉 | 查看「GitHub 与 Worker」脱敏日志与 `.repoguard/logs/worker.log`；启动前会检查 App ID/私钥/allowlist/数据库；重复启动会返回当前状态；停止/重启会处理受管进程树，超时显示脱敏错误；也可用 `repoguard worker --once` 单独验证队列 |
| eval 任务提示 test split 需确认或 live 预检失败 | `test` 来自留出仓库并在评估前冻结，开发调参期不得使用，需显式勾选警告确认；live 需先配置 `REPOGUARD_LLM_*` 且预算为有限非负数；可先用 offline stub 验证任务链路 |
| MCP 自检失败或配置无法复制 | 确认仓库根目录存在且为目录；配置固定使用当前 Python `-m repoguard mcp --repo-root <路径>` 与 stdio；自检只做只读 initialize/list_tools/search_code 摘要，失败时查看分类错误，不提供公网 MCP |
| 设置保存后未生效或测试连接失败 | 进程环境变量优先级高于 `.env`；模型（LLM）配置保存后即时生效，监听地址/端口/深审开关等仍需重启本地工作台；`.env` 中 `KEY=` 空值行已修复为按行正确写入；密钥留空表示保持已有值，不要依赖页面回显；LLM 测试按分类返回超时/认证/网络/HTTPS 证书错误且不回显密钥；若提示证书失败，请关闭 HTTPS 加速/代理或在高级参数配置自定义 CA 证书（`REPOGUARD_CA_BUNDLE`） |
| GitHub 扫描提示网络请求失败 / 证书校验失败 | 多为本机 HTTPS 加速工具（SteamTools/Watt Toolkit）、安全软件或代理拦截证书，Python 默认 certifi 不信任其自签根证书；关闭加速/代理后重试，或把可信根证书与 certifi 合并为 PEM bundle 并配置 `REPOGUARD_CA_BUNDLE`（设置 → 高级参数 → 自定义 CA 证书）后重启；同时核对 owner/repo 拼写（`anthropics` 而非 `anthopics`） |
| IDE 扩展未连接或描述文件缺失 | 改用免插件方式：`setup-ide.bat` 或 `python -m repoguard ide setup --project <Java项目>` 写入 `.vscode/tasks.json`，在项目根目录启动工作台后用 `Ctrl+Shift+B` 或 `Tasks: Run Task → RepoGuard: 扫描当前文件/选区` 触发；详见 [`ide-zero-plugin.md`](ide-zero-plugin.md)。可选插件方式需确认 `.repoguard/run/ide-bridge.json` 存在并在 VS Code 中执行 `RepoGuard: 连接状态 / 重新连接本地工作台` |
| 逐行扫描提示结果已过期或源码不可用 | 编辑器内容变化后旧结果仅提示过期、不自动重扫，需手动重新扫描；源码快照仅存于当前进程内存（默认 TTL 900 秒），失败/取消/超时/过期/服务重启后代码查看器返回 `410 SOURCE_EXPIRED`，需重新扫描 |
| GitHub 公开仓库扫描失败 | 检查仓库是否公开、输入是否为 `owner/repo` 或 `https://github.com/owner/repo`；按错误码区分 404/限流 429/超时 504/过大 413/归档不安全 422；私有仓库请在 P2 认证模式中选择 GitHub App 或本地 PAT 并配置 allowlist |
| `/webhooks/github` 返回 503/401/413/204 | 分别检查 `REPOGUARD_GITHUB_WEBHOOK_SECRET`、签名是否用**原始请求体**计算、请求体大小、事件/动作/草稿/allowlist 过滤 |
| Webhook 202 但一直没评论 | 确认已启动 `repoguard worker`（或 Compose `--profile github`），且 `REPOGUARD_GITHUB_ALLOWED_REPOS`、App 权限与安装正确；Worker 会先核对 PR HEAD，HEAD 已推进则标记 `superseded` |
| 反馈指令被忽略 | 仅 `issue_comment` 的 `created`、PR issue、`OWNER/MEMBER/COLLABORATOR`、目标 finding 属于该 repo/PR **最新 run** 且指令格式正确才写入 |
| 评测预算达到后出现失败 case | `--max-cost-cny` 在 case 间检查，达到上限会跳过剩余 case 并记失败；查看 `cost.note` 中的上限、累计成本与跳过数量 |
| Docker Compose 未实际验证 | 本开发环境无 Docker daemon；请在有 Docker Engine 的机器执行 `docker compose config` / `up -d --build` 与 `/health` 验证 |

## 12. 安全边界与已知局限

- 不执行候选仓库代码、不编译 Java、不自动修复；只读工具只能访问由 diff head 重建的临时隔离 workspace，并受路径 jail、敏感文件拒绝与响应上限约束；P1/P2 本地扫描只读受支持 Java/MyBatis XML，GitHub 公开/私有仓库归档安全解压为内存快照并清理临时目录，agent_review 的临时工作区退出即删。P2 仅允许白名单 `worker` 服务与 eval/index 任务使用固定参数和 `shell=False` 启动受控子进程，不执行仓库内脚本。
- 不保存完整 diff、源码快照、未保存编辑器全文、行文本、IDE 会话 token、GitHub token/私钥/PAT、评论正文或 Webhook 请求正文到 SQLite/日志/事件/响应/前端存储；配置值、日志、SSE 事件与错误做密钥/凭据脱敏；SQLite `schema user_version=6` 新增的 `scan_runs` 只存元数据/摘要；源码查看仅通过受本地会话保护的只读分块接口按需展示内存快照。
- P2 认证信息只在服务端按需读取：GitHub 私有仓库访问 fail-closed（空 allowlist 拒绝）；IntelliJ 插件只连回环并从本地描述文件/设置读取 token；设置页仅显示掩码，留空保持已有密钥；`.env` 写入采用白名单原子写入并保留注释；MCP 仅本地 stdio 只读工具，不暴露公网。
- P3 增强与实验：内置 skills 只包装既有规则/只读工具/Prompt，不执行清单脚本；全行 LLM 深审默认关闭、需显式确认，受目标行/批次数/单次超时/成本上限约束，超限降级停止，真实 live 指标待实测；Docker 页仅固定只读命令，不自动启动容器/暴露公网/创建隧道；质量看板只读聚合，`auto_rule_changes=false`；桌面壳仅评估未交付。
- P3 不包含：桌面安装包/壳交付、第三方可执行 skill/插件、自动修复或执行仓库代码；真实全行深审 live 质量/成本/延迟、真实 Docker daemon 运行与桌面壳安装体验未在本开发环境验证，需按 [`p3-enhancements.md`](p3-enhancements.md) 与 [`p3-experimental-report.md`](p3-experimental-report.md) 验收。
- 不提交 `.env`、`*.db`、`.repoguard/`、`.secrets/`、`*.pem`、真实 API Key 或 GitHub 私钥；若怀疑泄漏，立即轮换相关密钥。
- 评测基准 v1 的正例仍为受控合成 diff，`real_only` 正向指标为 N/A；offline stub 指标不代表真实 LLM 效果；真实 LLM 已在 val 24 条上留档小样本对比（GLM-4.7-Flash 免费通道，适配后 Schema 合法率 92.9%/降级率 20.8%，见 [`live-eval-v1.md`](live-eval-v1.md)），但真实 PR 盲标、付费模型对比与大规模泛化仍未验证。
- 真实 GitHub App 安装与在线 PR 评论、真实 IntelliJ 插件宿主交互、5 分钟演示视频与 Docker daemon 实际构建需按 [`release-v0.2.0.md`](release-v0.2.0.md) 与 [`deployment.md`](deployment.md) 在个人环境完成。
- 安全与可观测性边界：`.git`/`.hg`/`.svn`/`.repoguard` 元数据目录已纳入敏感路径拒绝读取；结构化运行日志写入 `.repoguard/logs/ui.jsonl`（仅元数据、按键/值脱敏、尚未自动轮转）；本地回环鉴权不是多用户认证；依赖扫描使用 `scripts/dependency_audit.py`（当前 91 包 0 已知漏洞）。详见 [`security-threat-model.md`](security-threat-model.md)、[`observability.md`](observability.md) 与 [`dependency-audit.md`](dependency-audit.md)。

## 相关文档

- [`README.md`](../README.md)：项目简介、快速开始、评测摘要与已知局限
- [`architecture.md`](architecture.md)：组件职责、数据流与安全控制
- [`rules.md`](rules.md)：12 条规则口径与示例
- [`eval-rubric.md`](eval-rubric.md) / [`eval-report-v2.md`](eval-report-v2.md) / [`dataset.md`](dataset.md)：评测口径、v1 报告与数据集
- [`github-app.md`](github-app.md)：GitHub App、Webhook、Worker、发布器与反馈细节
- [`deployment.md`](deployment.md)：Compose、tunnel、VPS、备份与 CI/live eval 配置
- [`release-v0.2.0.md`](release-v0.2.0.md)：v0.2.0 发布说明与 Gate G5 核对
- [`p1-scan-and-ide.md`](p1-scan-and-ide.md)：P1 统一扫描、逐行可视化、IDE Bridge、公开 GitHub 仓库、接口与手工验收清单
- [`p2-intellij-private-services.md`](p2-intellij-private-services.md)：P2 IntelliJ、GitHub 私有仓库、Worker 服务管理、eval/index 任务、MCP 配置助手、设置与 LLM 测试、接口与手工验收清单
- [`adr/0004-local-ui-architecture.md`](adr/0004-local-ui-architecture.md)：P0 本地工作台架构、会话安全与 P1/P2 边界
- [`adr/0005-p1-scan-and-ide-bridge.md`](adr/0005-p1-scan-and-ide-bridge.md)：P1 统一扫描与 IDE Bridge 架构决策
- [`adr/0006-p2-intellij-private-services.md`](adr/0006-p2-intellij-private-services.md)：P2 IntelliJ、私有仓库与可选服务管理架构决策
- [`p3-enhancements.md`](p3-enhancements.md)：P3 内置 skills、全行 LLM 深审实验、只读 Docker 页、质量看板、接口与手工验收
- [`live-eval-v1.md`](live-eval-v1.md) / [`model-adaptation.md`](model-adaptation.md)：真实模型 Live 小样本对比与付费/免费/本地模型适配策略
- [`retrieval-ablation.md`](retrieval-ablation.md) / [`agent-flow.md`](agent-flow.md)：索引检索注入对照与 Agent 四阶段执行摘要/反思轨迹/反馈回归导出
- [`scale-benchmark.md`](scale-benchmark.md)：`sky-take-out` 与 `spring-petclinic` 端到端规模与性能基准
- [`test-modernization.md`](test-modernization.md)：前端 ES 模块拆分、Playwright E2E 与行为/静态测试占比
- [`install-and-diagnostics.md`](install-and-diagnostics.md)：`uv tool` 安装脚本、Docker 冒烟脚本与环境自检页
- [`security-threat-model.md`](security-threat-model.md) / [`observability.md`](observability.md) / [`dependency-audit.md`](dependency-audit.md)：威胁模型与红队回归、结构化日志与质量看板指标、依赖漏洞扫描报告
- [`p3-experimental-report.md`](p3-experimental-report.md)：P3 全行深审离线 stub/mock 验证记录与待实测项
- [`adr/0007-p3-enhancements-experiments.md`](adr/0007-p3-enhancements-experiments.md)：P3 增强与实验架构决策及桌面壳评估
- [`ide-zero-plugin.md`](ide-zero-plugin.md)：IDE 免插件一键配置（VS Code 任务 / IntelliJ 外部工具）与使用说明
- [`../ide/vscode/README.md`](../ide/vscode/README.md)：VS Code 本地桥接扩展（可选）安装/开发说明
- [`../ide/intellij/README.md`](../ide/intellij/README.md)：IntelliJ 本地桥接插件构建/安装/连接与安全说明
- [`demo-script.md`](demo-script.md)：5 分钟演示脚本
- [`test-coverage.md`](test-coverage.md)：测试结果、模块覆盖率与安全用例矩阵
