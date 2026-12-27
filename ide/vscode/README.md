# RepoGuard Local Bridge（VS Code 扩展）

> 推荐先使用**免插件方式**（无需安装/构建扩展或插件）：运行 `setup-ide.bat` 或 `python -m repoguard ide setup --project <Java项目目录>`，然后使用 IDE 内置任务/外部工具扫描，详见 [`docs/ide-zero-plugin.md`](../../docs/ide-zero-plugin.md)。本扩展/插件为可选方式，安装失败不影响免插件流程。

这是 RepoGuard P1 的轻量级 VS Code 扩展：仅通过本机回环 WebSocket 与 RepoGuard 本地工作台通信，不包含远程遥测、不复制报告界面，也不自动后台扫描。

## 功能

- `RepoGuard: 连接状态 / 重新连接本地工作台`（状态栏 `RepoGuard: 未连接/已连接` 亦可点击）
- `RepoGuard: 扫描当前文件`（编辑器右键菜单 / 命令面板）
- `RepoGuard: 扫描选区`（编辑器右键菜单 / 命令面板）
- 接收工作台的 `jump_to` 请求，自动打开对应 Java/MyBatis XML 文件并定位到 1 基行号范围。

## 安全与数据边界

- 只连接回环地址（`127.0.0.1`/`localhost`/`::1`），从当前工作区 `.repoguard/run/ide-bridge.json` 读取一次性会话 token；token 不写入日志、URL、输出面板或工作区配置。
- 未显式触发扫描时，扩展只发送**元数据** `active_context`（项目内相对路径、`document.version`、是否未保存、内容 hash、选区/光标行），**不发送源码正文**。
- 仅在用户执行“扫描当前文件/扫描选区”（或工作台发起、由扩展确认的 `request_scan`）时，才发送当前编辑器缓冲区 `document.getText()`（包含未保存修改）；文本仅用于本机内存扫描快照，不写入日志/数据库。
- 编辑器内容变化后，扩展发送新的内容 hash/版本文档元数据；工作台据此将旧扫描标记为“已过期”，需要用户手动重新扫描，不自动后台重扫。
- 未启动 RepoGuard 时，请先运行仓库根目录的 `start.bat` 或 `start.sh`（或 `repoguard ui`），再重新连接。

## 开发运行

无需编译（纯 JavaScript，零第三方运行时依赖）：

1. 使用 VS Code 打开本目录 `ide/vscode`；
2. 按 `F5`（Extension Development Host）或把本目录复制/链接到 `~/.vscode/extensions/repoguard-local-bridge-0.1.0`；
3. 在新窗口中打开已启动 RepoGuard 的项目文件夹（例如 `D:\project\my-service`），确认 `.repoguard/run/ide-bridge.json` 存在；
4. 点击底部状态栏 `RepoGuard: 未连接` 或执行命令 `RepoGuard: 连接状态 / 重新连接本地工作台`；
5. 打开 Java 文件，修改但**不保存**，右键执行 `RepoGuard: 扫描当前文件`，回到本地工作台查看 `未保存` 标记与逐行结果。

可选设置：

- `repoguard.bridgeFile`：自定义运行描述文件路径（相对工作区或绝对路径）；留空则自动查找各工作区的 `.repoguard/run/ide-bridge.json`；
- `repoguard.autoConnect`：是否在扩展激活时自动尝试连接（默认开启；只发送元数据，不触发扫描）。

打包（可选，需本机已安装 `@vscode/vsce`）：

```bash
cd ide/vscode
npx @vscode/vsce package
```

## 许可证

MIT，见 [LICENSE](./LICENSE)。
