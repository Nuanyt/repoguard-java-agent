# RepoGuard Local Bridge（IntelliJ IDEA 插件）

> 推荐先使用**免插件方式**（无需安装/构建扩展或插件）：运行 `setup-ide.bat` 或 `python -m repoguard ide setup --project <Java项目目录>`，然后使用 IDE 内置任务/外部工具扫描，详见 [`docs/ide-zero-plugin.md`](../../docs/ide-zero-plugin.md)。本扩展/插件为可选方式，安装失败不影响免插件流程。

这是 RepoGuard P2 的轻量级 IntelliJ IDEA 插件：仅通过本机回环 WebSocket 连接 RepoGuard 本地工作台，支持连接/扫描当前文件/扫描选区/状态查看与工作台 `jump_to` 定位。

## 功能

- **连接**：工具窗口或 `Tools -> RepoGuard: 连接本地工作台`；读取项目 `.repoguard/run/ide-bridge.json` 中的回环地址、端口与一次性会话令牌（也可在 `Settings -> Tools -> RepoGuard` 配置描述文件路径或手动回环地址/端口/令牌）。
- **扫描当前文件**：编辑器右键菜单 / 工具窗口按钮，发送当前编辑器 `Document.getText()`（包含**未保存修改**）与相对路径。
- **扫描选区**：使用编辑器 `SelectionModel` 计算 1 基行号范围，只发送当前缓冲区和行号范围。
- **状态**：显示连接状态；未连接时明确提示“仅扫描磁盘文件，无法读取未保存内容”。
- **jump_to**：收到工作台定位请求时使用 `OpenFileDescriptor(project, virtualFile, line - 1, column - 1).navigate(true)` 打开文件并定位；文件不存在、路径越界、行号越界或打开失败时返回失败 `jump_ack`。

## 安全边界

- 只允许连接回环地址（`127.0.0.1` / `localhost` / `::1`），拒绝非回环 host/port/描述文件；协议版本固定为 `protocol_version = 1`，服务端或描述文件版本不一致时显示“协议版本不兼容”并拒绝。
- 令牌只从描述文件或本机插件设置读取，不写入日志、状态文本、异常消息或工具窗口；`statusSummary()` 不包含令牌。
- 只有用户手动执行“扫描当前文件/扫描选区”（或工作台用户操作发起的 `request_scan`）时才发送编辑器文本；连接后自动发送的 `active_context` 只包含相对路径、内容 hash、文档版本、是否未保存、光标/选区行号，**不包含源码正文**。
- 不包含遥测，不自动后台扫描，不执行仓库代码/构建。

## 构建与安装（手动磁盘安装 / zip）

本仓库不包含 IntelliJ Platform Gradle 缓存或二进制 jar；需要本机安装 JDK 17 与 IntelliJ IDEA（或已安装 Gradle 8+）：

1. 使用 IntelliJ IDEA 打开 `ide/intellij` 目录，等待 Gradle 同步完成（会自动下载 IntelliJ Platform Gradle Plugin 与 2023.3 IC 依赖）。
2. 运行 Gradle 任务 `buildPlugin`（或在终端执行 `gradle buildPlugin`）。
3. 产物位于 `ide/intellij/build/distributions/repoguard-local-bridge-intellij-0.1.0.zip`。
4. 在 IntelliJ IDEA 中打开 `Settings -> Plugins -> 右上角齿轮 -> Install Plugin from Disk...`，选择上述 zip；重启 IDE。
5. 也可将构建出的插件解压到用户插件目录（Windows：`%APPDATA%\JetBrains\IdeaIC<版本>\plugins\repoguard-local-bridge-intellij\`；macOS：`~/Library/Application Support/JetBrains/IdeaIC<版本>/plugins/`；Linux：`~/.local/share/JetBrains/IdeaIC<版本>/plugins/`）。目录需包含插件 jar 与 `META-INF/plugin.xml`（由 Gradle 产物解压得到）。

> 未安装 Gradle/IntelliJ 构建环境时，本仓库提供完整源码与 `META-INF/plugin.xml`、`build.gradle.kts` 供静态检查；不会提交构建产物 jar/zip。

## 连接步骤

1. 在目标 Java/Spring Boot 项目根目录运行 `start.bat` 或 `start.sh`（或 `repoguard ui`），等待 `.repoguard/run/ide-bridge.json` 生成。
2. 用 IntelliJ IDEA 打开同一个项目根目录。
3. 打开工具窗口 `RepoGuard`，点击“连接”（或 `Tools -> RepoGuard: 连接本地工作台`）。
4. 打开 Java 或 MyBatis XML 文件，修改但**不保存**，点击“扫描当前文件/扫描选区”；在工作台“代码扫描”查看未保存标记与逐行结果。
5. 工作台点击问题行跳转时，插件自动打开文件并定位，失败会在工作台显示降级提示（复制路径:行号）。

## 排障

- **未找到运行描述文件**：确认本地工作台已启动、项目根目录存在 `.repoguard/run/ide-bridge.json`；在设置中填写正确的 `bridgeFile` 或手动回环地址/端口/令牌。
- **协议版本不兼容**：插件与工作台仅支持 `protocol_version = 1`，请更新到同一版本。
- **无法连接**：确认 host 为回环地址、端口正确，工作台未退出；令牌随每次 `start` 生成，重启工作台后需重新连接。
- **无法读取未保存内容**：确认插件已连接；未连接/未安装插件时工作台只能扫描磁盘文件，界面会提示“未连接 IntelliJ 插件，仅扫描磁盘文件，无法读取未保存内容”。
- **跳转失败**：确认目标文件仍在项目根目录且行号未超出范围；工作台会显示失败原因并允许复制 `文件:行号`。

## 许可证

MIT，见 [LICENSE](./LICENSE)。
