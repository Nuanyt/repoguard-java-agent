# ADR 0005：P1 统一扫描与逐行可视化架构

- 状态：已接受（P1 实现完成，2026-12-27）
- 关联任务：P1 统一扫描与逐行可视化
- 关联文档：[`p1-scan-and-ide.md`](../p1-scan-and-ide.md)、[`improvement-plan-oneclick-visual-agent.md`](../improvement-plan-oneclick-visual-agent.md)、[`improvement-implementation-steps.md`](../improvement-implementation-steps.md)、[`architecture.md`](../architecture.md)

## 1. 背景

P0 本地工作台只支持 diff/本地 git 范围审查与报告查看。P1 需要把 IDE 未保存文档、本地文件/文件夹与公开 GitHub 仓库统一成同一套扫描快照、异步任务状态机、逐行进度、SSE 事件流、只读代码查看器与反馈入口，同时不能把源码、密钥或 IDE token 写入日志/响应/SQLite，也不能执行候选仓库代码。

## 2. 决策

### 2.1 统一领域模型与内存只读快照

- 新增 `repoguard.scan.models`：`ScanSnapshot`/`SnapshotFile` 只描述元数据、目标行集合与行状态；`to_metadata()`/序列化永不输出源码行文本。
- 新增 `repoguard.scan.scanner.scan_snapshot`：规则快扫（`rules_fast`，`backend_kind=rules`，`llm_called=false`）与可选 `agent_review`（离线 stub 或 live，仅复核候选）共用同一候选/校验/报告管线；逐行状态只标记目标行，非目标行在代码查看器中标记为跳过/非目标。
- 新增 `repoguard.scan.events.EventBuffer`：有界内存事件缓冲，SSE 重放支持 `Last-Event-ID`；事件 sanitizer 删除源码/密钥字段、限制字符串长度/列表长度/嵌套深度，只允许 `error` 事件携带经正则校验的安全错误码。
- 源码只读快照保存在进程内存并设置 TTL（默认 900 秒）；失败/取消/超时/过期/重启清理或丢失快照，持久化历史仅保留元数据、摘要与报告。只读代码查看器通过分块接口（默认每次最多 400 行）按需展示快照行；这是受本地 UI 会话保护的唯一源码文本展示通道。

### 2.2 来源适配与安全边界

- **本地来源**（`scan/sources/local.py`）：显式路径输入、只读遍历、跳过敏感文件且不读内容、符号链接越界拒绝、文件数/大小/行数上限与跳过原因完整披露。
- **GitHub 公开仓库**（`integrations/github_repo.py`）：只接受 `owner/repo` 或 HTTPS GitHub URL；inspect 只读取元数据/文件树不下载源码；扫描固定 commit SHA 后下载 tarball 到系统临时目录，安全解压（拒绝路径穿越/绝对路径/链接/非普通文件，限制归档大小/文件数/总字节）为内存快照后立即删除临时目录；私有仓库、危险重定向与错误响应均 fail closed 并映射稳定错误码。P1 不支持私有仓库授权流程。
- **IDE 桥接**（`ui/ide_bridge.py` + `ide/vscode/`）：WebSocket 仅允许回环客户端与回环 `Host`/`Origin`，握手首条 `hello` 使用常量时间比较的会话 token；`active_context` 只发元数据；仅显式触发扫描时发送编辑器缓冲区（含未保存文本）；`jump_to` 需 `jump_ack`，失败给出复制路径行号降级；不后台重扫，内容 hash/版本变化仅标记旧结果过期。P1 仅提供 VS Code 扩展，不提供 IntelliJ 插件。
- **运行描述文件**：`.repoguard/run/ide-bridge.json` 放在 gitignore 的运行目录，写后尝试 `0600`，按 PID 清理；token 不写日志/UI 状态。

### 2.3 异步任务、持久化与 API

- `ScanManager` 以默认 1 个（允许 1–2 个）后台 worker 串行执行扫描，状态机 `queued → preparing → indexing → scanning → verifying → terminal`，支持取消、超时（默认 120 秒、API 上限 600 秒）、`max_findings=1..100`、候选上限、LLM 调用次数/成本预算降级与任务记录上限淘汰。
- SQLite `storage/schema.sql` 升级 `PRAGMA user_version = 6`，新增 `scan_runs` 表（`scan_id/source/scope/revision/status/mode/created_at/finished_at/report_id/summary_json`）；旧数据库由 `CREATE TABLE IF NOT EXISTS` 自动迁移，不保存源码/行文本/token 列。报告继续通过既有存储与反馈表持久化，恢复服务时未完成任务标记失败。
- 仅 `repoguard ui`（`enable_ui=True`）注册 P1 路由：`/ui/api/scans*`、`/ui/api/github/repo/inspect`、`/ui/api/ide/*`、`WS /ui/ide/ws`；沿用 P0 的会话 Cookie、回环 Host、同源 Origin 与 `X-RepoGuard-UI` 校验，并增加扫描创建请求体 4 MiB 上限。原有 `/review` 等 API 不变。
- 前端继续使用零构建原生 HTML/CSS/JS：只读逐行查看器、文件/跳过统计、finding 详情、Agent 时间线、反馈按钮与过期提示；不加载远程资源、不使用 `innerHTML` 拼接报告内容、不使用 `EventSource`，改用带会话头的 `fetch` 流式读取 SSE。

## 3. 后果

- 正面：三类来源共享统一快照/扫描/报告/状态/事件契约；源码与 token 不落日志/SQLite；安全上限与错误码可测试；现有 CLI/API/P0 兼容。
- 代价与限制：源码快照仅在当前进程内存可用，重启或 TTL 过期后代码查看器不可用，需重新扫描；P1 仅支持 Java/MyBatis XML 规则扫描与候选级 Agent 复核，不支持整文件无候选 LLM 深度审查、IntelliJ 插件、私有仓库授权、Worker 启停、设置编辑或 MCP 配置页面；真实 VS Code 宿主、真实 GitHub 网络与真实浏览器 DOM 交互仍需在目标环境手工验收。
