# P1：统一扫描、逐行可视化与 IDE/GitHub 桥接

本文档说明 P1「统一扫描与逐行可视化」的使用方式、接口、安全边界、验收清单与当前未验证项。P0 本地工作台基础见 [`user-guide.md`](user-guide.md) 与 [`adr/0004-local-ui-architecture.md`](adr/0004-local-ui-architecture.md)。

> 重要边界：RepoGuard 只做只读静态分析，**不编译、不运行、不执行候选仓库代码，不自动修复，也不自动修改规则**。P1 不包含 IntelliJ 插件、GitHub 私有仓库完整授权流程、Worker 启停、设置编辑、MCP 配置页面和整文件实验性 LLM 深度审查。

## 1. 快速入口

```bash
# 启动本地工作台（仅回环，首次生成/加载 .env）
start.bat        # Windows
./start.sh       # macOS / Linux / Git Bash
python -m repoguard ui --host 127.0.0.1 --port 8000
```

浏览器打开后进入 **「逐行扫描」** 页面，选择三种来源之一：`IDE 当前文件/选区`、`本地文件/文件夹`、`GitHub 公开仓库`。扫描完成后页面展示：

- 扫描元信息与状态（`queued/preparing/indexing/scanning/verifying/completed/degraded/failed/cancelled`）；
- 文件列表、逐文件跳过原因、逐行状态（`pending/scanning/clean/candidate/confirmed/rejected/skipped/error`）；
- 只读代码查看器（按文件分块加载，不落盘源码）；
- finding 详情、证据引用、Agent 时间线与反馈按钮；
- 刷新页面或服务重启后的历史扫描重建（源码快照不可用，但报告与元数据保留）。

## 2. 三种扫描来源

### 2.1 IDE 当前文件 / 选区（推荐免插件任务；可选扩展/插件 Bridge）

#### 推荐：免插件一键配置（无需安装扩展/插件）

1. 在 RepoGuard 仓库根目录运行过 `start.bat` 完成环境初始化后，双击 `setup-ide.bat`（或执行 `.venv\Scripts\python.exe -m repoguard ide setup --project <Java项目目录>`）；脚本写入目标项目的 `.vscode/tasks.json`、`.vscode/settings.json`（`task.saveBeforeRun=always`）、`.idea/tools/External Tools.xml` 与 `.repoguard/ide-setup.json`，保留既有任务/设置/外部工具。
2. 在 Java 项目根目录启动工作台：`python -m repoguard ui`（会写 `.repoguard/run/ui.json`，任务脚本据此发现工作台；也兼容 RepoGuard 目录的运行文件与默认 8000–8002 端口）。
3. 在 VS Code 打开项目：按 `Ctrl+Shift+B` 扫描当前文件，或 `Ctrl+Shift+P → Tasks: Run Task → RepoGuard: 扫描选区`；在 IntelliJ 打开项目：`Tools → External Tools → RepoGuard: 扫描当前文件 / 扫描选区`（或编辑器右键 `External Tools`）。
4. 任务调用 `ide/repoguard_task.py`，读取已保存的磁盘文件（VS Code 运行任务前自动保存；IntelliJ 请 `Ctrl+S` 或开启自动保存），经回环工作台 `POST /ui/api/scans` 创建 `ide_vscode` / `ide_intellij` 来源扫描，并用浏览器自动打开 `/?view=workbench&scan=<扫描ID>`；工作台前端新增深链解析。
5. 免插件模式下“在 IDE 中定位”会按项目配置与扫描来源尝试调用 `code --goto` / `idea64 --line`（可用 `REPOGUARD_VSCODE_BIN` / `REPOGUARD_IDEA_BIN` 指定可执行文件），失败回退到复制 `文件路径:行号`。完整说明见 [`ide-zero-plugin.md`](ide-zero-plugin.md)。

> 免插件方式读取已保存的磁盘文件，不读取编辑器未保存缓冲区；原扩展/插件仍作为可选能力保留，支持未保存内容与 `protocol_version=1` Bridge。

本地工作台启动时会在仓库根目录写入运行描述文件 `.repoguard/run/ide-bridge.json`（已 gitignore）：包含 `protocol_version=1`、`bridge_id=repoguard-local`、回环 `host`/`port`、`ws_url`、一次性会话 `token`、`pid`、`created_at`。文件尝试设置为仅当前用户可读写（`0600`），退出时只在 PID 匹配时清理；token 不写入日志、`ui.json`、页面或 `/ui/api/status`。

**可选：** VS Code 扩展位于 [`ide/vscode/`](../ide/vscode/README.md)，纯 JavaScript、零第三方运行时依赖、MIT（安装失败时使用上面的免插件方式即可）：

1. 用 VS Code 打开 `ide/vscode`，按 `F5`（Extension Development Host），或复制目录到本机 VS Code 扩展目录；
2. 在新窗口打开已启动 RepoGuard 的项目文件夹，确认 `.repoguard/run/ide-bridge.json` 存在；
3. 点击状态栏 `RepoGuard: 未连接`（或命令 `RepoGuard: 连接状态 / 重新连接本地工作台`）；
4. 打开 Java 或 MyBatis XML 文件，右键执行 `RepoGuard: 扫描当前文件` 或 `RepoGuard: 扫描选区`；
5. 在工作台查看 `未保存` 标记、选区范围与逐行结果；点击 finding 可请求 `jump_to` 跳回编辑器对应行，扩展未连接或失败时返回可复制的 `文件路径:行号` 降级文本。

数据与隐私边界：

- 扩展只连接回环地址（`127.0.0.1`/`localhost`/`::1`），从工作区描述文件读取 token 完成 `hello` 握手；
- 未显式扫描时只发送 `active_context` **元数据**（项目内相对路径、`document.version`、内容 hash、是否未保存、选区/光标行），不发送源码正文；
- 仅在用户显式触发（扩展菜单或工作台向扩展发起 `request_scan` 并在扩展确认后）才发送当前编辑器缓冲区 `document.getText()`，**包含未保存修改**；
- 不自动后台重扫：编辑器内容变化后，扩展发送新的 hash/版本元数据，工作台把上次扫描标记为已过期，原因包括 `content_hash_changed` 或 `document_version_changed`，由用户手动重新扫描；
- 同一时间仅保留活动连接；旧连接不能接管新连接的跳转确认。

### 2.2 本地文件 / 文件夹

在「逐行扫描 → 本地文件/文件夹」输入本机文件或文件夹路径（可填报告仓库标识，可选单文件起止行）：

- 仅分析 `.java` 与 MyBatis Mapper `.xml`；Java 解析失败会标记为 `parse_error` 跳过，不会泄漏源码；
- 目录扫描按稳定顺序收集文件并应用安全上限；
- 跳过原因如实写入扫描结果的 `files[].skip_reason` / `skip_reason_label`：

| skip_reason | 说明 |
| --- | --- |
| `unsupported` | 非 Java / MyBatis XML 文件 |
| `sensitive` | 疑似密钥/凭据文件，直接跳过且**不读取内容** |
| `generated` | 生成/构建产物目录或文件 |
| `too_large` | 超过单文件大小上限 |
| `too_many_files` | 超过文件数量上限 |
| `too_many_lines` | 超过累计行数上限 |
| `binary` | 二进制或非 UTF-8 文本 |
| `outside_root` | 符号链接或路径越出所选根目录 |
| `not_found` / `invalid_path` / `read_error` / `unreadable` | 不存在、非法路径、读取失败或无法解码 |
| `parse_error` | Java 语法解析失败，当前规则无法检查 |

默认扫描上限（`ScanLimits`）：

| 限制 | 默认值 |
| --- | ---: |
| 单次文件数 `max_files` | 200 |
| 单文件字节数 `max_file_bytes` | 512,000 |
| 累计目标行数 `max_total_lines` | 50,000 |
| 候选项上限 `max_candidates` | 500（超出时结果标记降级并给出警告） |
| 代码查看器分块上限 `max_chunk_lines` | 400 行 |
| 源码快照内存 TTL `source_cache_ttl_s` | 900 秒 |
| GitHub 归档大小 `max_archive_bytes` | 30 MiB |
| GitHub 归档文件数 `max_archive_files` | 1,000 |
| GitHub 归档解压总字节 `max_archive_total_bytes` | 100 MiB |

### 2.3 GitHub 公开仓库

输入 `owner/repo` 或 `https://github.com/owner/repo`，可选分支/标签/commit SHA 与仓库内目录。仅支持**公开仓库**，P1 不包含私有仓库授权流程、GitHub App token 写入 UI 或仓库克隆到磁盘。

- `POST /ui/api/github/repo/inspect`：只读取仓库元数据、解析 commit SHA 与文件树并分类（支持/跳过/敏感/不支持），**不下载仓库源码归档**；响应 `Cache-Control: no-store`。
- 扫描流程：先解析目标 commit SHA（未指定 ref 时使用默认分支），文件树与 tarball 均固定到该 SHA；tarball 先下载到系统临时目录，安全解压为内存只读快照后**立即删除临时目录**，不保留完整仓库副本。
- 归档安全校验：拒绝绝对路径、`..` 路径穿越、非法分隔符/控制字符、符号链接/硬链接/设备等非普通文件、超过归档大小/文件数/解压总字节上限、损坏或格式不受支持的归档；重定向只允许安全 HTTPS 目标并有次数上限。
- 私有仓库返回明确错误（`GITHUB_PRIVATE_REPO_UNSUPPORTED`），不尝试绕过权限。
- 常见错误映射：不存在 `GITHUB_REPO_NOT_FOUND`（404）、无权限 `GITHUB_FORBIDDEN`、需要认证 `GITHUB_AUTH_REQUIRED`、限流 `GITHUB_RATE_LIMITED`（429）、超时 `GITHUB_TIMEOUT`（504）、过大 `GITHUB_REPO_TOO_LARGE`（413）、不安全归档 `GITHUB_ARCHIVE_UNSAFE`（422）；错误信息不回显仓库源码、凭据或服务器路径。

## 3. 扫描模式、模型标签与预算

| 模式 | `backend_kind` | 是否调用 LLM | 说明 |
| --- | --- | --- | --- |
| `rules_fast`（默认） | `rules` | 否（`llm_called=false`） | 12 条确定性规则 + 确定性校验/报告；模型标签为 `rules / deterministic-rules-engine`；时间线与报告明确“仅规则扫描/未调用 LLM” |
| `agent_review` + `agent_backend=offline` | `offline_stub` | 否（除非使用离线 stub 链路） | 离线 stub 验证 Planner/Reviewer/工具/Verifier/Reporter 结构，不发起外部请求，不代表真实模型效果；无候选时不调用后端 |
| `agent_review` + `agent_backend=live` | `live` | 仅在候选存在且配置可用时 | 需要 `REPOGUARD_LLM_*` 配置；未配置返回 `503 LLM_NOT_CONFIGURED`；只复核规则候选，不做整文件无候选 LLM 深度审查 |

- `max_findings` 默认 20，API 允许 `1–100`；被截断时报告标记降级并保留审计信息。
- 可选预算 `max_cost_cny`（≥0）与 `max_llm_calls`（≥0），在 Reviewer 批次边界检查累计用量，超出后降级并在时间线/报告中说明原因。
- `timeout_s` 默认 120 秒，API 最大 600 秒；超时进入 `failed`，错误码 `SCAN_TIMEOUT`。

## 4. 快照生命周期与数据最小化

- 源码只读快照保存在当前服务进程内存；成功/降级扫描在 `expires_at`（默认 900 秒）前可通过只读代码查看器按块读取，代码块单次最多 400 行且响应 `no-store`。
- 失败、取消、超时、过期或服务重启后清理/丢失源码快照，接口返回 `source_available=false`、`source_cleaned=true`（代码查看器返回 `410 SOURCE_EXPIRED`）；持久化历史只保留元数据、摘要与报告证据。
- SQLite 只新增 `scan_runs` 元数据表（`schema user_version=6`），不保存源码正文、行文本、完整 diff、凭据或 IDE 会话 token；日志、SSE 事件与扫描响应都经过字段/长度/嵌套脱敏，事件中的 `code` 仅允许安全错误码格式。
- `agent_review` 执行时仅在系统临时目录物化隔离工作区，退出时自动清理；GitHub 归档临时目录在快照构建后立即删除；均不进入 Git 工作区或数据库。
- 扫描取消在当前文件/批次边界生效；`queued` 任务取消后立即结束并清理。事件流通过有界 `EventBuffer` 回放（支持 `Last-Event-ID` 或 `last_event_id` 查询参数），重启后的终态扫描返回合成终态事件。

## 5. 本地工作台 API（仅 `repoguard ui` 启用）

所有 `/ui/api/*` 仍要求回环 `Host`、同源 `Origin`（存在时）、`X-RepoGuard-UI: 1` 与会话 Cookie；响应默认 `Cache-Control: no-store`（SSE 为 `no-cache, no-store`）。

| 方法与路径 | 说明 |
| --- | --- |
| `POST /ui/api/scans` | 创建统一扫描（`local_folder/local_file/local/ide_vscode/ide_intellij/github_repo`），成功 `201` + `Location`；请求体上限 4 MiB |
| `GET /ui/api/scans/{id}` | 查询扫描状态、元数据、报告、时间线、事件摘要与源码可用性 |
| `GET /ui/api/scans/{id}/events` | SSE 事件流（`scan_started`、`file_*`、`candidate_found`、`agent_step`、`finding_*`、`scan_completed`、`scan_cancelled`、`error`）；支持 `Last-Event-ID`/`last_event_id` |
| `POST /ui/api/scans/{id}/cancel` | 取消扫描（活动任务 `202`，终态 `200`） |
| `GET /ui/api/scans/{id}/code?file_path=...&start_line=...&end_line=...` | 只读分块源码与逐行状态；跳过文件返回空行；过期/重启返回 `410 SOURCE_EXPIRED` |
| `POST /ui/api/scans/{id}/feedback` | 记录 `accepted/false_positive/ignored`；`finding_id`、`finding_index`、`fingerprint` 三选一；响应 `auto_rule_changes=false` |
| `GET /ui/api/feedback/stats` | 读取按规则反馈统计（内存存储时 `503 FEEDBACK_STORE_UNAVAILABLE`） |
| `POST /ui/api/github/repo/inspect` | 公开 GitHub 仓库元信息与文件树预览（不下载源码） |
| `GET /ui/api/ide/status` | IDE Bridge 连接状态、活动上下文、最近扫描与过期状态 |
| `POST /ui/api/ide/scan?target=current_file\|selection` | 请求已连接 IDE 触发显式扫描，可带扫描选项，返回 `202` |
| `POST /ui/api/ide/jump` | 请求 IDE 打开文件并定位行号；未连接/失败返回 `409 copy_path_line` 降级信息；超时 `504` |
| `WS /ui/ide/ws` | IDE 扩展 WebSocket 协议（回环客户端 + 首条 `hello` token 认证） |

IDE Bridge 协议摘要（`protocol_version=1`）：

- 扩展 → 服务端：`hello`、`active_context`（仅元数据）、`scan_current_file`/`scan_selection`（显式携带 `text`）、`jump_ack`、`ping`；
- 服务端 → 扩展：`hello_ack`、`jump_to`、`request_scan`、`pong`、`error`；
- 扫描受理响应 `scan_accepted` 不回显源码；消息大小、项目根路径、相对路径越界、token、`client_type` 与协议版本均做校验，非法握手/消息以 `error` + 关闭码 `1008` 处理。

## 6. 手工验收清单（P1）

1. 启动本地工作台，确认「逐行扫描」可选三种来源，状态接口显示 `folder_scan/ide_bridge/github_repo_scan=true`。
2. 本地文件夹：对含 Java、MyBatis XML、`.env`、`pom.xml` 的测试目录扫描，确认 `.env` 显示 `sensitive` 且响应/事件不包含其内容，报告与逐行状态正确，代码查看器分块加载。
3. 免插件 IDE：执行 `python -m repoguard ide setup --project <Java项目>`（或 `setup-ide.bat`），确认生成 `.vscode/tasks.json`、`.vscode/settings.json`、`.idea/tools/External Tools.xml` 与 `.repoguard/ide-setup.json`；在项目根目录启动工作台后，分别用 VS Code 任务与 IntelliJ 外部工具触发扫描，确认自动打开 `/?view=workbench&scan=...`、来源为 `ide_vscode`/`ide_intellij`、选区行号正确，未安装插件时点击“在 IDE 中定位”可调用 IDE 命令行或回退复制。可选插件验证：按 `ide/vscode/README.md` 启动扩展，修改 Java 文件但不保存执行扫描，确认 `is_dirty=true`、未保存内容参与扫描、旧扫描提示已过期且不会自动重扫。
4. 跳转与降级：点击 finding 跳转，确认 VS Code 打开并定位；断开扩展后再次跳转，确认返回可复制 `文件路径:行号`。
5. GitHub 公开仓库：先用检查按钮查看元数据和文件树（不下载源码），再扫描；确认 `revision` 为 commit SHA、敏感/不支持文件跳过、报告和事件不含完整源码与密钥；网络断开/不存在仓库/异常输入显示明确错误。
6. 任务控制与恢复：取消长任务、设置很短的超时、验证降级预算/候选上限提示；刷新页面和服务重启后回查历史扫描，确认报告与元数据仍在、源码不可用。
7. 反馈：提交 `accepted/false_positive/ignored`，查看统计更新且响应/统计均为 `auto_rule_changes=false`；验证三种 finding 标识只能选一个。
8. 安全回归：未带 `X-RepoGuard-UI`、缺少/错误 Cookie、跨源 `Origin`、非回环 `Host` 均被拒绝；日志与 `ui.json` 不含 token 或密钥；`.repoguard/` 运行文件被 gitignore。

## 7. 当前未在真实环境验证的项目

- 真实 VS Code / IntelliJ 宿主中的任务/外部工具菜单交互、IDE 命令行跳转未在本开发环境实际启动验证；免插件脚本与前端深链由单测、模拟 Popen/which 与静态检查覆盖，可选扩展/插件宿主交互仅通过协议/桥接单测验证。
- 真实 GitHub 私有仓库在线权限与限流未做持续回归；公开仓库 inspect/扫描已在本地通过自定义 CA 验证，测试使用 `httpx.MockTransport` 覆盖仓库、归档、错误与安全边界。
- 真实 LLM live 模式需要配置 `REPOGUARD_LLM_*` 后另行验证；离线模式仅验证链路与 Schema。
- 前端关键路径已由 Playwright + 系统 Edge E2E 覆盖（`tests/e2e/test_playwright_ui.py`，含导航、路径弹窗、逐行扫描、设置与质量看板）；真实 VS Code/IntelliJ 扩展宿主插件交互仍需按第 6 节在目标机器手工验证。
- 服务重启/过期后源码查看器返回 `410 SOURCE_EXPIRED` 属预期降级；如需再次查看源码需重新扫描。
