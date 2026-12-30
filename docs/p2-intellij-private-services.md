# P2：IntelliJ 插件、GitHub 私有仓库与可选服务管理

本文档说明 P2「IntelliJ、私有仓库与可选服务管理」的使用方式、接口、安全边界、手工验收清单与当前未验证项。P0 本地工作台与 P1 统一扫描见 [`user-guide.md`](user-guide.md)、[`p1-scan-and-ide.md`](p1-scan-and-ide.md) 与 [`adr/0004-local-ui-architecture.md`](adr/0004-local-ui-architecture.md)、[`adr/0005-p1-scan-and-ide-bridge.md`](adr/0005-p1-scan-and-ide-bridge.md)。

> 重要边界：RepoGuard 只做只读静态分析，**不编译、不运行、不执行候选仓库代码，不自动修复，也不自动修改规则**。P2 不包含桌面安装包、内部 skills 注册机制、全行 LLM 深审（均为 P3 计划项）；不会在界面提供未经授权的远程 MCP 暴露或任意命令执行入口。

## 1. 快速入口

```bash
# 启动本地工作台（仅回环，首次生成/加载 .env）
start.bat        # Windows
./start.sh       # macOS / Linux / Git Bash
python -m repoguard ui --host 127.0.0.1 --port 8000
```

左侧导航新增/完善以下页面：

| 页面 | 能力 |
| --- | --- |
| GitHub 与 Worker | 公开 / GitHub App / PAT 认证状态卡片与缺失项、Worker 启停/重启与服务状态、脱敏运行日志、队列分页与状态筛选、Webhook 地址与配置说明 |
| 评测任务 | 固定白名单 `eval` 任务；`dev`/`val`/`test`（`test` 需显式警告确认）、rules/agent、offline/live 预检、进度/成本/取消、JSON/Markdown 下载、stub/live 与失败/跳过 case 展示 |
| 索引任务 | 固定白名单 `index` 任务；仓库根目录、缓存目录（默认 `.repoguard/index`）、`force`、`changed-only`、进度/取消、统计与 JSON/Markdown 下载；不展示源码全文或敏感配置 |
| MCP 配置 | 基于同一份 5 个只读 MCP 工具定义生成 stdio 客户端 JSON 配置、复制与说明、只读自检（initialize / list_tools / 一次安全只读调用摘要） |
| 设置与模型 | 展示配置来源（进程环境变量 > `.env` > 默认值）、密钥掩码、`REPOGUARD_*` 兼容字段、原子保存到 `.env`（留空保持已有密钥）、LLM 连通性测试与重启提示 |
| 逐行扫描（工作台内） | GitHub 来源新增公开 / App / PAT 认证选择、配置状态与缺失项提示；连接状态明确区分 VS Code / IntelliJ 与磁盘降级 |

工作台详情文档：[`docs/user-guide.md`](user-guide.md)。

## 2. IntelliJ IDEA 插件

插件工程位于 [`ide/intellij/`](../ide/intellij/README.md)（MIT，独立 IntelliJ Platform Gradle 工程，Java 17，目标 IntelliJ 2023.3 / sinceBuild 231 / untilBuild 253.*）。仓库只提供源码、`plugin.xml`、Gradle 配置与静态检查，不提交构建产物 jar/zip。

### 2.1 安装与连接

1. 本机安装 JDK 17 与 IntelliJ IDEA（或 Gradle 8+）；用 IntelliJ IDEA 打开 `ide/intellij`，等待 Gradle 同步完成。
2. 运行 Gradle 任务 `buildPlugin`，生成 `ide/intellij/build/distributions/repoguard-local-bridge-intellij-0.1.0.zip`。
3. 在 IntelliJ IDEA 打开 `Settings -> Plugins -> 齿轮 -> Install Plugin from Disk...` 选择该 zip 并重启；或按 [`ide/intellij/README.md`](../ide/intellij/README.md) 将构建产物解压到用户插件目录。
4. 在目标项目根目录先启动 `start.bat` / `start.sh` / `repoguard ui`，确认生成 `.repoguard/run/ide-bridge.json`（仅回环地址、端口、`protocol_version=1` 与一次性 token）。
5. 用 IntelliJ IDEA 打开同一项目根目录，打开工具窗口 `RepoGuard` 点击“连接”（或 `Tools -> RepoGuard: 连接本地工作台`）。
6. 打开 Java 或 MyBatis XML 文件，修改但**不保存**，通过右键菜单/工具窗口/命令执行“扫描当前文件”或“扫描选区”。

### 2.2 行为与安全边界

- **仅回环**：插件只连接 `127.0.0.1` / `localhost` / `::1`；描述文件或手动设置中的非回环 host/port 被拒绝。token 只从 `.repoguard/run/ide-bridge.json` 或本机插件设置读取，不写入日志、状态文本、异常消息或界面。
- **显式触发**：连接后自动发送的 `active_context` 仅含相对路径、文档版本、内容 hash、是否未保存、光标/选区行号等元数据，**不包含源码正文**；只有用户显式点击扫描（或工作台用户操作触发的 `request_scan`）才读取编辑器 `Document.getText()` 发送当前缓冲区内容（包含未保存修改）。
- **相对路径与选区**：使用 `VirtualFile` 与项目根计算 POSIX 相对路径；使用 `SelectionModel` 计算 1 基起止行，`scan_current_file` 不携带选区字段，`scan_selection` 携带 `line_start`/`line_end`。
- **协议版本**：握手与后续消息均校验 `protocol_version=1`；不兼容时返回明确错误并关闭连接，不静默失败。`client_type=intellij` 映射为扫描来源 `ide_intellij`。
- **定位与失败回执**：收到 `jump_to` 后通过 `OpenFileDescriptor(project, virtualFile, line - 1, column - 1).navigate(true)` 打开并定位；文件不存在、路径越界、行号越界或打开失败时返回失败 `jump_ack`，工作台返回 `422 IDE_JUMP_FAILED` 并给出可复制 `文件路径:行号` 降级文本。
- **磁盘降级**：插件未安装/未连接时，本地工作台仍可扫描本地文件/文件夹与其他来源；界面明确提示“未连接 IntelliJ 插件，仅扫描磁盘文件，无法读取未保存内容”，不会把磁盘结果冒充 IDE 内存内容。
- **不自动后台扫描**：编辑器内容变化只更新元数据并将旧扫描标记为过期（`content_hash_changed` / `document_version_changed`），需用户手动重新扫描。

### 2.3 IntelliJ 排障

| 现象 | 处理方式 |
| --- | --- |
| 无法连接 / 未找到描述文件 | 确认工作台已启动且项目根目录存在 `.repoguard/run/ide-bridge.json`；在插件设置中填写正确描述文件路径或回环地址/端口/token；工作台重启后 token 会重新生成，需要重新连接 |
| 协议版本不兼容 | 插件与工作台仅支持 `protocol_version=1`，确认使用同一版本源码构建插件 |
| 显示已连接但无活动文件 | 在 IntelliJ 中打开并聚焦受支持的 `.java` 或 MyBatis `.xml` 文件；仅元数据更新不会触发扫描 |
| 无法读取未保存内容 | 确认插件已连接且通过插件/工作台显式触发扫描；未连接时只有磁盘扫描，界面会明确标注 |
| 跳转失败 | 确认文件仍位于项目根内且行号未越界；工作台会显示失败原因并提供 `文件路径:行号` 复制降级 |
| 无法构建插件 | 需要 JDK 17 与可访问 IntelliJ Platform 依赖的 Gradle 环境；本仓库不包含 jar/zip 或 Gradle 缓存 |

## 3. GitHub 私有仓库

仓库扫描入口位于“逐行扫描 → GitHub”，支持三种认证方式（`auth_mode`）：`public`（公开访问）、`app`（GitHub App）、`pat`（本地 PAT）。后端构造 `GitHubRepoAuthProvider`，复用现有 `GitHubAppAuth` JWT / installation token 缓存与 allowlist 校验；不修改既有 PR Webhook 客户端行为。

### 3.1 配置与流程

1. **公开仓库**：无需凭据，直接按解析出的 commit SHA 只读拉取归档。
2. **GitHub App**（推荐用于私有仓库）：
   - 配置 `REPOGUARD_GITHUB_APP_ID`、`REPOGUARD_GITHUB_PRIVATE_KEY_PATH`、`REPOGUARD_GITHUB_INSTALLATION_ID`、`REPOGUARD_GITHUB_ALLOWED_REPOS`；
   - App 需安装到目标仓库并具备仓库 `contents: read`（及 `metadata: read`）权限；
   - 未配置 installation ID、App 未安装到目标仓库/installation 错误、allowlist 为空或仓库不在 allowlist 中均返回可读错误。
3. **本地 PAT**（可选）：
   - 配置 `REPOGUARD_GITHUB_PAT` 或 `REPOGUARD_GITHUB_PAT_FILE`（建议后者，文件置于仓库外或 `.secrets/` 等已 gitignore 路径，POSIX 下 `chmod 600`；权限过宽时给出提示，不读取/回显内容）；
   - 使用最小权限 fine-grained PAT（目标仓库 `contents: read`）；不要使用宽权限 classic PAT。
4. 在“逐行扫描 → GitHub”填入 `owner/repo`、可选 ref/目录与认证方式，先点击“检查仓库与文件树”预览元数据、分支/commit 与树（不下载源码），再开始扫描。
5. 扫描结果与历史记录写入 `revision`（解析后的 commit SHA）以及 `auth_mode` / `auth_label`（公开/App/PAT 标签），不保存 token。

### 3.2 错误与安全边界

- allowlist 精确匹配 `owner/repo`（大小写不敏感），私有仓库认证时 **fail-closed**：空 allowlist 必须拒绝访问。
- 凭据错误/撤销/过期映射为可操作提示：`GITHUB_AUTH_CONFIG_MISSING`、`GITHUB_APP_NOT_INSTALLED`、`GITHUB_REPO_NOT_ALLOWED`、`GITHUB_PAT_MISSING`、`GITHUB_PAT_UNREADABLE`、`GITHUB_PAT_INVALID`、`GITHUB_PERMISSION_DENIED`、`GITHUB_AUTH_FAILED`、`GITHUB_AUTH_REQUIRED`、`GITHUB_FORBIDDEN`、`GITHUB_REPO_NOT_FOUND`（404）、`GITHUB_RATE_LIMITED`（429）、`GITHUB_TIMEOUT`（504）等；错误文本不包含 token、私钥、响应体或服务器路径。
- token / PAT / 私钥 / Webhook secret 绝不写入 SQLite、报告、日志、事件、API 响应或浏览器本地存储；工作台仅显示是否已配置与掩码状态。
- 归档下载仍使用系统临时目录，安全解压为内存只读快照后立即删除；取消/失败/超时清理临时目录，不保留完整仓库副本。
- 仍仅支持 `.java` 与 MyBatis `.xml` 静态分析，不执行仓库代码。

## 4. Worker 服务管理

“GitHub 与 Worker”页面和 `/ui/api/services/*` 只允许管理白名单服务 `worker`，不接受任意命令或任意环境变量。

### 4.1 状态与文件

- 状态机：`stopped / starting / running / stopping / error`；状态接口同时返回缺失配置项、退出码、最近脱敏错误摘要、最近日志摘要与 PID，不含 token。
- 固定启动命令：使用当前 Python 解释器执行 `-m repoguard worker`，`shell=False`，继承与 UI 相同的数据库/环境路径（仍读取受支持配置）；不拼接用户输入。
- 运行状态写入 `.repoguard/run/worker.json`（原子私有写入），日志写入 `.repoguard/logs/worker.log`；均 gitignore。
- 启动前预检 GitHub App ID、私钥路径可读性、allowlist、数据库可用等配置；缺失时拒绝启动并返回缺失项，避免启动后立即崩溃。
- 重复启动返回当前状态（不创建多个受管 Worker）；停止等待退避超时后跨平台终止受管进程树（Windows 使用进程树清理），不误杀其他进程；重启失败不会遗留旧进程。
- 日志接口返回脱敏后的尾部内容（`tail` 1–500），不返回 Webhook 请求正文、签名或 token。

### 4.2 队列与 Webhook 说明

- `GET /ui/api/jobs?limit=&offset=&status=` 分页查询 `jobs` 表；只返回任务 ID、repo/PR、状态、尝试次数、时间、HEAD/base SHA 与脱敏错误摘要；支持 `queued/running/succeeded/failed/superseded` 过滤与计数。
- 页面提供 Webhook 配置说明与地址复制（不自动开放公网、不自动创建隧道）。请求路径固定 `/webhooks/github`，Webhook Secret 保存在本地 `.env`，界面不回显；推送事件先验签，重复/忽略事件不重复执行。
- Worker 为可选服务：不启动时扫描、评测、索引、MCP 配置与自检仍可使用。

## 5. eval 与 index 任务页面

任务管理器复用现有核心 CLI/逻辑，仅允许固定白名单参数，`shell=False` 子进程执行；任务 ID 形如 `eval-<12位hex>` / `index-<12位hex>`，任务目录限定在 `.repoguard/tasks/<id>/`，日志与结果文件不越界。

### 5.1 评测任务

- 默认数据集：`eval/cases_v1.jsonl`（相对路径基于项目根目录）；split：`dev`/`val`/`test`。
- **test split 保护**：`test` 为冻结测试集，开发调参期不得使用；界面显示警告，必须显式勾选确认（请求需带确认字段）后才允许启动；结果不反馈用于调参。
- 模式：`rules` / `agent`；后端：`offline`（确定性 stub，非真实模型）/ `live`（真实 LLM，需完整配置）。`live` 启动前预检完整 LLM 配置，缺失项直接拒绝并提示，不发起真实付费调用。
- 参数：`max_findings`（1–100）、`max_cost_cny`（仅 agent，≥0）；`rules` 模式不接受 agent 专用参数。
- 任务运行中显示状态与进度（可解析时展示累计成本/用例数）；支持取消（先温和终止，超时后终止进程树）；失败/取消/重启中断有明确错误码（`EVAL_FAILED`、`TASK_CANCELLED`、`TASK_INTERRUPTED`、`TASK_RESULT_INVALID`）。
- 成功后提供 JSON/Markdown 下载与结果摘要；界面明确区分 `stub`/`live` 标签，并展示 failed/skipped case 摘要；日志/结果不包含完整源码或密钥。

### 5.2 索引任务

- 选择已授权本地仓库根目录（必须存在/可读）；缓存目录默认为 `<repo>/.repoguard/index`，可指定但必须位于所选仓库根目录内；拒绝路径越界。
- 支持 `force`（强制全量重建）与 `changed_only`（仅输出/处理变更文件，结果统计可能不完整，UI 已提示）；任务参数不含 `--changed-only` 以便结果 JSON 仍给出完整统计。
- 完成后展示文件数、Java/XML/配置统计、重用/重建/移除/失败数与耗时，支持取消与 JSON/Markdown 下载；不展示源码全文，配置项脱敏。

## 6. MCP 配置助手

- **单一事实来源**：工具名称、描述与只读标记直接来自 `src/repoguard/tools/mcp_server.py` 中的 `MCP_TOOL_DEFINITIONS`（5 个工具：`git_diff`、`read_file`、`query_ast`、`run_rule`、`search_code`），前端不硬编码独立副本。
- **仓库根校验**：必须存在、为目录且可读；拒绝控制字符、过长值、非字符串与路径逃逸；错误信息不回显敏感路径。
- **配置片段**：使用当前 Python 解释器，固定命令 `[<current-python>, "-m", "repoguard", "mcp", "--repo-root", <resolved-repo-root>]`，传输方式 `stdio`；页面提供可复制 JSON 配置、配置说明与安全说明。
- **只读自检**：通过受控 stdio 子进程执行 MCP `initialize`、`list_tools` 与一次安全只读工具调用（`search_code`），仅返回摘要（服务名、协议版本、工具数量/匹配、调用是否成功、结果字符数、耗时）；超时默认 20 秒（接口允许 1–60 秒）并终止子进程；不回显工具返回内容、stderr 或仓库路径外信息。
- **仅 stdio**：不监听网络端口、不暴露公网、不提供自动修改文件或执行命令的 MCP 工具。

## 7. 设置页与 LLM 连接测试

- 配置读取优先级：**进程环境变量 > `.env` > 代码默认值**；页面返回每个字段的来源（`process`/`env`/`default`）、是否已配置与掩码状态，不返回密钥明文。
- 字段名与现有 `REPOGUARD_*` 兼容：LLM（provider/model/base URL/API Key/超时/温度/输入输出 CNY 价格）、GitHub（App ID/私钥路径/installation ID/Webhook Secret/allowlist/PAT/PAT 文件路径/API 地址等）、本地服务（监听地址/UI 端口/API Key/数据库路径/大小与超时限制/live 默认预算/Worker 轮询与任务参数）。
- 保存到 `.env`：
  - 白名单字段校验，拒绝未知字段、换行/NUL、非法数值；
  - 原子替换并尽量收紧文件权限（POSIX 600），**保留未修改条目与注释**；
  - 留空密钥字段表示保持已有值；密钥只写入本地 `.env`，不写入 SQLite/日志/响应/前端存储；
  - 保存后返回重启提示（`REPOGUARD_UI_PORT`、监听地址等需要重启 UI 生效）。
- `live_llm_configured` 不再只看 model 名：至少要求 provider + model，并对 `openai-compatible` 等 provider 要求 API Key（必要时 Base URL）完整；缺失项列表在 `/health` 与 `/ui/api/status` 中返回，兼容原有字段。
- `POST /ui/api/config/llm/test`：可使用表单当前值或已保存配置发起一次最小请求并设短超时；成功返回模型名、耗时与基础统计；失败返回分类错误（`LLM_CONFIG_MISSING`、`LLM_CONFIG_INVALID`、`LLM_AUTH_FAILED`、`LLM_RATE_LIMITED`、`LLM_TIMEOUT`、`LLM_NETWORK_ERROR`、`LLM_UNEXPECTED_RESPONSE`、`LLM_REQUEST_FAILED` 等），不返回堆栈或密钥。测试不发起真实付费调用（测试使用本地 mock HTTP）。

## 8. P2 本地工作台 API（仅 `repoguard ui` 启用）

所有 `/ui/api/*` 继续要求回环 `Host`、同源 `Origin`（存在时）、`X-RepoGuard-UI: 1` 与会话 Cookie；响应默认 `Cache-Control: no-store`。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /ui/api/status` | 汇总状态新增 Worker 服务状态、队列计数、任务摘要、设置就绪状态、MCP 可用标记与 P2 feature 标志（不返回密钥） |
| `GET /ui/api/services` | 白名单服务列表（仅 `worker`） |
| `GET /ui/api/services/worker/status` | Worker 状态、缺失配置、退出码/错误摘要与 PID |
| `POST /ui/api/services/worker/start\|stop\|restart` | 启动/停止/重启受管 Worker；重复启动返回当前状态；配置缺失 `409` 或明确错误 |
| `GET /ui/api/services/worker/logs?tail=` | 脱敏后的 `.repoguard/logs/worker.log` 尾部 |
| `GET /ui/api/jobs?limit=&offset=&status=`（别名 `/ui/api/queue/jobs`、`/ui/api/services/worker/jobs`） | 队列分页与计数 |
| `POST /ui/api/tasks/eval`（别名 `/ui/api/eval/tasks`、`/ui/api/eval/run`） | 创建评测任务（`202`），含 test split 确认与 live 预检 |
| `POST /ui/api/tasks/index`（别名 `/ui/api/index/tasks`、`/ui/api/index/run`） | 创建索引任务（`202`） |
| `GET /ui/api/tasks?kind=eval\|index` | 列出任务 |
| `GET /ui/api/tasks/{id}`、`POST /ui/api/tasks/{id}/cancel` | 查询/取消任务 |
| `GET /ui/api/tasks/{id}/logs?tail=` | 脱敏任务日志尾部 |
| `GET /ui/api/tasks/{id}/result?format=json\|md`、`GET /ui/api/tasks/{id}/download?format=json\|md` | 下载结果（仅成功任务） |
| `GET /ui/api/mcp`、`GET /ui/api/mcp/config?repo_root=`、`POST /ui/api/mcp/config`、`GET /ui/api/mcp/tools` | MCP 配置助手与工具清单 |
| `POST /ui/api/mcp/self-check`（别名 `/ui/api/mcp/check`） | 只读 stdio 自检，仅返回摘要 |
| `GET /ui/api/settings`、`PUT /ui/api/settings` | 读取脱敏配置/原子保存到 `.env` |
| `POST /ui/api/config/llm/test` | LLM 连接测试（分类结果与耗时，不回显密钥） |
| `POST /ui/api/github/repo/inspect` | 仓库元数据/分支/commit/文件树预览（支持公开/App/PAT 认证选择，不下载源码） |
| `POST /ui/api/scans` | 统一扫描：`github_repo` 支持 `auth_mode=public\|app\|pat`；`ide_intellij` 接收 IntelliJ 插件显式扫描；记录 commit SHA 与认证标签 |

## 9. 手工验收清单（P2）

1. **IntelliJ**：按 [`ide/intellij/README.md`](../ide/intellij/README.md) 构建并从磁盘安装 zip；启动工作台后连接插件；打开 Java 文件修改但不保存，分别执行“扫描当前文件/扫描选区”，确认工作台显示已连接（IntelliJ）、相对路径、未保存标记、选区内准确行号与规则结果；点击 finding 跳转确认定位成功；断开插件后确认提示“仅扫描磁盘文件，无法读取未保存内容”并可复制 `文件路径:行号`；验证非回环地址/错误 token/旧协议版本被拒绝。
2. **GitHub 私有仓库**：在 `.env` 配置 App（含 installation ID）或本地 PAT 与 allowlist；在“逐行扫描 → GitHub”切换认证方式，检查未配置/未安装/不在 allowlist 等错误提示；对私有测试仓库预览分支/commit/文件树并扫描，确认结果记录 commit SHA 与认证标签；确认响应/日志/页面/SQLite/报告中均无 token/私钥/PAT；撤销/过期凭据后显示可操作提示。
3. **Worker**：在配置齐全时从“GitHub 与 Worker”启动 Worker，确认状态变为 running、重复点击启动不会产生第二个进程；在未配置 App/allowlist 时启动被拒绝并显示缺失项；停止/重启后状态与进程一致；查看脱敏日志；向队列注入/触发 Webhook 后确认队列页面可按状态筛选分页看到 `queued → running → succeeded/failed/superseded` 与错误摘要。
4. **eval/index**：在评测页面用 `dev`/`val` 运行 rules 或 offline agent 任务，确认完成后可下载 JSON/Markdown；选择 `test` 未勾选确认时被拒绝，勾选后可启动（仅用于最终评估）；未配置完整 LLM 时 `live` 预检被拒绝；取消运行中任务并确认进程被终止；索引页面以默认 `.repoguard/index` 运行并在 `force`/`changed-only` 与取消/越界缓存目录场景下验证统计与错误提示，确认页面/响应不展示源码全文。
5. **MCP**：在 MCP 配置页选择仓库根目录生成配置，确认命令为当前 Python `-m repoguard mcp --repo-root <路径>` 且列出的 5 个工具与后端定义一致；点击“只读自检”确认成功摘要（不展示工具内容）；用不存在的目录/文件/非法参数与模拟失败验证错误提示且不泄露路径或内容。
6. **设置与 LLM**：设置页应显示配置来源与掩码；留空密钥保存后确认原有密钥未被清空且注释/未修改条目保留；`openai-compatible` 缺 Key 时确认 `live_llm_configured=false` 且缺失项可见；用本地 mock/错误 Key/错误 Base URL/超时验证“测试 LLM 连接”显示可操作分类错误且页面、响应、日志、SQLite 不出现密钥。
7. **回归与安全**：旧 CLI/API/Docker Compose 行为不变，`test` split 不用于开发调参；未带 `X-RepoGuard-UI`/错误会话/跨源 Origin/非回环 Host 均被 `/ui/*` 拒绝；`.repoguard/`、`.env`、`.secrets/`、`*.pem` 不进入提交；全量测试、ruff、compileall 与前端/脚本语法检查通过。

## 10. P2 测试与当前未在真实环境验证的项目

P2 新增测试：

- `tests/unit/test_intellij_bridge.py`：模拟 IntelliJ 握手/token/协议版本、中文路径、未保存当前文件与选区扫描、跳转成功/失败回执与磁盘降级、插件源码/描述符/Gradle/README 静态安全与构建检查；
- `tests/unit/test_github_private.py`：App/PAT mock、allowlist fail-closed、installation/权限错误、分支/commit/树/归档、响应/日志/SQLite/异常脱敏、取消与临时目录清理；
- `tests/unit/test_worker_service.py`：状态机、重复启动保护、配置门槛、跨平台进程树停止/重启、脱敏日志、队列分页接口与路由安全；
- `tests/unit/test_tasks_eval_index.py`：任务参数白名单/默认值、test split 确认、live 预检、取消与进程树终止、结果解析/下载/日志脱敏、索引越界与空输出校验、重启恢复、真实 index CLI 任务隐藏源码；
- `tests/unit/test_mcp_page.py`：配置与工具单一定义一致、固定 stdio 命令、仓库校验不泄露路径、自检成功/失败/超时摘要、路由安全与真实 stdio 自检；
- `tests/unit/test_settings_llm.py`：配置来源/掩码、留空保持密钥、原子保存保留注释、LLM 就绪判断修正、测试连接分类错误与超时、密钥不泄漏及旧测试兼容；
- `tests/unit/test_ui_p2_static.py`：P2 页面/导航/控件 ID、P2 本地端点、显式安全/降级/stub/test 警告文案与无内联事件/动态 eval 约束。

当前未在真实环境验证的项目（需目标机器按第 9 节手工验收）：

- 真实 IntelliJ IDEA 宿主中的插件构建、工具窗口/右键动作交互与跳转定位（本环境仅做 Java 源码/描述符/Gradle 静态检查与 Python 模拟客户端协议测试；本机 JDK 8 与隔离构建环境不满足 Java 17 / IntelliJ Platform 依赖下载）；
- 真实 GitHub 私有仓库在线访问、App installation 权限与 PAT 权限（测试使用 `httpx.MockTransport` 与本地 mock）；
- 真实 Worker 进程在 Windows/macOS/Linux 上的启停与进程树清理（单测使用 mock 子进程；真实子进程受宿主环境限制）；
- 真实浏览器关键路径交互已由 Playwright + 系统 Edge E2E 覆盖（`tests/e2e/test_playwright_ui.py`，含设置、质量看板、环境自检、路径弹窗与扫描流程）；真实 IntelliJ/VS Code 扩展宿主交互仍需手工验收；
- 真实 LLM live 调用（测试连接使用本地 mock；不声称真实模型效果或成本指标）；
- P2 不包含 P3 的桌面壳/安装包、内部 skills、全行 LLM 深审、自动修复或仓库代码执行。
