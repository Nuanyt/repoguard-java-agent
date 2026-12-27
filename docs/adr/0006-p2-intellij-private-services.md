# ADR 0006：P2 IntelliJ、私有仓库与可选服务管理

- 状态：已接受（P2 实现完成，2026-12-27）
- 关联任务：P2 IntelliJ、私有仓库与可选服务管理
- 关联文档：[`p2-intellij-private-services.md`](../p2-intellij-private-services.md)、[`improvement-plan-oneclick-visual-agent.md`](../improvement-plan-oneclick-visual-agent.md)、[`improvement-implementation-steps.md`](../improvement-implementation-steps.md)、[`architecture.md`](../architecture.md)、[`adr/0005-p1-scan-and-ide-bridge.md`](0005-p1-scan-and-ide-bridge.md)

## 1. 背景

P1 已提供统一扫描、逐行可视化与 VS Code IDE Bridge，但尚缺 IntelliJ 插件、GitHub 私有仓库授权、Worker 启停/队列管理、eval/index 任务页面、MCP 配置助手与设置/LLM 测试页面。P2 在不改变既有 CLI/API/Docker 行为、不执行仓库代码、不泄露凭据的前提下补齐本地工作台闭环。

## 2. 决策

### 2.1 IntelliJ 插件与协议

- 新增独立工程 [`ide/intellij/`](../../ide/intellij/README.md)（Java 17、IntelliJ 2023.3、MIT），复用 P1 回环 WebSocket Bridge 与 `protocol_version=1`；`client_type=intellij` 映射来源 `ide_intellij`。
- 仅用户显式触发时发送 `Document.getText()`（含未保存内容）；`active_context` 只发元数据；`scan_current_file` 不带选区字段，`scan_selection` 带 1 基行范围；连接只允许回环与描述文件 token。
- `jump_to` 使用 `OpenFileDescriptor(project, virtualFile, line-1, column-1).navigate(true)`，失败返回 `jump_ack` 失败，工作台提供复制 `路径:行号` 降级；未连接/未安装时明确“仅扫描磁盘文件，无法读取未保存内容”。仓库不提交 jar/zip 构建产物。

### 2.2 GitHub 私有仓库认证

- 新增 `GitHubRepoAuthProvider`（`integrations/github_auth.py`）支持 `public` / `app` / `pat`：App 复用 `GitHubAppAuth` 与 installation token 缓存，要求 `REPOGUARD_GITHUB_INSTALLATION_ID` 与精确 allowlist；PAT 仅从环境变量或受保护本地文件读取，仅建议 fine-grained `contents: read`。
- 私有访问 allowlist fail-closed；仓库客户端扩展分支/commit/文件树/归档方法并复用重试/超时/脱敏约定；扫描记录 commit SHA 与 `auth_mode`/`auth_label`；token/私钥/PAT 不进入 SQLite、报告、日志、事件、响应或前端存储；错误映射为可操作码且不含底层敏感响应。

### 2.3 白名单 Worker 服务管理

- `ui/services.py` 只允许管理 `worker`：固定当前 Python `-m repoguard worker` 与受支持配置，`shell=False`，不接受任意命令/环境变量。
- 状态机 `stopped/starting/running/stopping/error`，运行状态写 `.repoguard/run/worker.json`，日志写 `.repoguard/logs/worker.log`；启动前检查 App ID/私钥可读/allowlist/数据库；重复启动返回当前状态；停止/重启跨平台处理受管进程树并限制等待超时；日志与队列错误摘要脱敏。

### 2.4 白名单 eval/index 任务

- `ui/tasks.py` 以固定 CLI 参数、`shell=False` 启动受控子进程，任务目录限定 `.repoguard/tasks/<id>/`；eval 默认 `eval/cases_v1.jsonl`，`test` split 需显式确认（开发调参期不得使用），live 启动前预检配置与预算；index 默认缓存 `.repoguard/index`，缓存目录必须在仓库根内。
- 任务状态/进度/成本/日志/结果 JSON/Markdown 下载受限于任务目录；取消支持温和终止与超时后进程树终止；索引结果为空或非法视为 `TASK_RESULT_INVALID`；页面与结果不展示源码全文或敏感配置。

### 2.5 MCP 配置助手与设置/LLM 测试

- `ui/mcp_page.py` 从 `tools/mcp_server.py` 的 `MCP_TOOL_DEFINITIONS` 读取唯一事实来源；仓库根校验不泄露路径；生成当前 Python 的固定 stdio JSON 配置；只读自检通过受控 stdio 子进程执行 `initialize`/`list_tools`/一次 `search_code` 调用并仅返回摘要；不提供公网 MCP。
- `ui/settings.py` 读取优先级为进程环境变量 > `.env` > 默认值，白名单字段、密钥掩码、留空保持已有密钥、原子写入 `.env` 并保留注释/未修改条目；`live_llm_configured` 校验 provider + model + 所需凭据/Base URL；`/ui/api/config/llm/test` 使用短超时最小请求并返回分类错误，不回显密钥、堆栈或上游响应体。

## 3. 后果

- 正面：本地工作台覆盖 IDE（VS Code + IntelliJ）、公开/私有 GitHub、可选 Worker、eval/index、MCP 与设置；所有敏感值默认脱敏且可离线测试；P0/P1 会话安全与既有 API 兼容。
- 代价与限制：真实 IntelliJ 宿主构建/安装/跳转、真实 GitHub 私有仓库在线权限、真实 Worker 进程树、真实浏览器 DOM 与真实 LLM live 调用需在目标环境按 [`p2-intellij-private-services.md`](../p2-intellij-private-services.md) 手工验收；P2 不含桌面壳/安装包、内部 skills、全行 LLM 深审、自动修复或仓库代码执行（P3）。
