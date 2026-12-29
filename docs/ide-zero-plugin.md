# IDE 免插件配置与使用（VS Code / IntelliJ IDEA）

本方案不需要安装 VS Code 扩展或 IntelliJ IDEA 插件，直接使用两个 IDE 自带的“任务（Tasks）”和“外部工具（External Tools）”，通过项目内的 `ide/repoguard_task.py` 调用本机 RepoGuard 本地工作台完成扫描。原来的扩展/插件仍保留为可选方式，但不是必需步骤。

## 0. 工作台内免插件扫描（最简方式，无需任何 IDE 配置）

不想配置 VS Code 任务或 IntelliJ 外部工具时，可以直接在本地工作台完成当前文件/选区扫描：

1. 打开「代码扫描 → 逐行扫描（IDE / 本地 / GitHub）」，顶部选择「IDE 当前文件/选区」。
2. 在“免插件扫描当前文件 / 选区”区域点击“选择文件”（或直接输入路径），选择已保存的 `.java` 或 MyBatis Mapper `.xml` 文件。
3. 如需只扫描选区，填写起始行与结束行（都留空则扫描整个文件）。
4. 点击“免插件扫描文件 / 选区”，工作台会以本地只读文件扫描（来源 `local_folder`，`scope=selection` 或 `file`）创建任务并展示逐行结果。

该方式不依赖任何 IDE 扩展/插件，也不限定 IDE 类型；限制是只读取磁盘已保存内容（请先在 IDE 中保存文件）。下方“插件：扫描当前文件 / 选区”按钮仅在 IDE 扩展/插件已连接时可用（可读取未保存缓冲区），未连接时自动禁用；IDE 任务/外部工具方式继续保留，适合在 IDE 内直接触发并自动带出选区行号。

## 1. 一键配置（推荐）

先在 RepoGuard 仓库根目录双击 `start.bat` 完成一次环境初始化（生成 `.venv` 并安装依赖；如果已经启动过工作台可跳过）。然后任选一种方式写入配置：

- **Windows 一键脚本**：双击 `setup-ide.bat`，按提示输入或拖入你的 Java 项目根目录即可。
- **命令行**（在 Java 项目根目录执行，或在任意目录指定 `--project`）：

```bash
# 在 RepoGuard 虚拟环境中执行；同时配置 VS Code 与 IntelliJ
.venv\Scripts\python.exe -m repoguard ide setup --project D:\projects\my-service

# 只配置其中一个
.venv\Scripts\python.exe -m repoguard ide setup --project D:\projects\my-service --ide vscode
.venv\Scripts\python.exe -m repoguard ide setup --project D:\projects\my-service --ide intellij
```

一键配置会在目标 Java 项目中写入（重复执行会更新 RepoGuard 自己的条目，不会覆盖你的其他任务/工具）：

| 文件 | 写入内容 |
| --- | --- |
| `.vscode/tasks.json` | 任务 `RepoGuard: 扫描当前文件`（设为默认构建任务，快捷键 `Ctrl+Shift+B`）与 `RepoGuard: 扫描选区` |
| `.vscode/settings.json` | 设置 `task.saveBeforeRun: "always"`，运行任务前自动保存所有编辑器，确保扫描到最新内容 |
| `.idea/tools/External Tools.xml` | 外部工具 `RepoGuard: 扫描当前文件`、`RepoGuard: 扫描选区`（位于 `Tools → External Tools` 菜单，编辑器右键 `External Tools` 也可用） |
| `.repoguard/ide-setup.json` | 标记该项目已启用免插件模式（供工作台的“在 IDE 中定位”读取） |

## 2. 启动本地工作台

任选一种方式（工作台保持运行即可）：

```powershell
# 方式 A（推荐，最简单）：在 RepoGuard 仓库根目录启动（start.bat 等价于此命令）
D:\repoguard-java-agent\repoguard-java-agent\.venv\Scripts\python.exe -m repoguard ui

# 方式 B：在 Java 项目根目录启动（让工作台把 .repoguard/run/ui.json 与 .env 写到当前项目，便于“在 IDE 中定位”）
cd D:\projects\my-service
D:\repoguard-java-agent\repoguard-java-agent\.venv\Scripts\python.exe -m repoguard ui
```

任务脚本会自动按顺序查找工作台：`REPOGUARD_UI_URL` → Java 项目 `.repoguard/run/ui.json` / `ide-bridge.json` → RepoGuard 目录 `.repoguard/run/ui.json` / `ide-bridge.json` → 默认 `127.0.0.1:8000–8002`。方式 A 扫描与结果自动打开均正常；若希望免插件模式下点击“在 IDE 中定位”也直接打开 IDE，建议使用方式 B（注意 Java 项目根目录会生成本地运行目录 `.repoguard/` 与 `.env`，不要提交到版本库）。页面打开后不要关闭该终端窗口。

## 3. 在 VS Code 中使用

1. 用 VS Code 打开已执行过一键配置的 Java 项目文件夹（任务只对工作区文件夹生效）。
2. 打开 Java 或 MyBatis `.xml` 文件：
   - **扫描当前文件**：直接按 `Ctrl+Shift+B`（默认构建任务），或 `Ctrl+Shift+P` → `Tasks: Run Task` → `RepoGuard: 扫描当前文件`。
   - **扫描选区**：先在编辑器中选中代码，再 `Ctrl+Shift+P` → `Tasks: Run Task` → `RepoGuard: 扫描选区`。VS Code 会把选中文本与光标行号传给脚本，自动换算选区行范围；未选中时退回扫描整个文件。
3. 任务运行时会在保存文件后调用本地工作台，浏览器自动打开 `http://127.0.0.1:<端口>/?view=workbench&scan=<扫描ID>` 展示逐行结果。
4. 问题详情里的“在 IDE 中定位”优先走已连接的扩展；免插件模式下会尝试调用 `code --goto` 打开对应文件行号（未配置 VS Code 命令行时自动降级为复制 `文件路径:行号`）。

> 免插件任务读取的是磁盘文件，不是编辑器未保存的缓冲区；`task.saveBeforeRun` 已避免 VS Code 忘记保存。扫描结果来源显示为 `ide_vscode`，仍支持规则筛选、代码查看器、反馈与导出。

## 4. 在 IntelliJ IDEA 中使用

1. 用 IntelliJ IDEA 打开已执行过一键配置的同一个项目根目录（`External Tools.xml` 位于项目 `.idea/tools/` 下，打开项目后生效）。
2. 打开 Java 或 MyBatis `.xml` 文件并**保存文件**（`Ctrl+S`；IDEA 默认开启自动保存，若已关闭请手动保存）：
   - 菜单 `Tools → External Tools → RepoGuard: 扫描当前文件` 或 `RepoGuard: 扫描选区`；
   - 也可在编辑器或项目视图右键 → `External Tools` 中选择（工具已配置 `showInEditor` / `showInProject`）；
   - 需要快捷键时：`Settings → Keymap` 搜索 `External Tools`，为两个 RepoGuard 工具绑定按键。
3. IntelliJ 内置宏会把当前文件路径以及选区起止行号 `$SelectionStartLine$` / `$SelectionEndLine$` 传入脚本；脚本读取保存后的文件并调用本地工作台，浏览器自动打开结果页。
4. “在 IDE 中定位”在免插件模式下会尝试调用 `idea64 --line <行号> <文件>`（需 IDEA 启动器在 PATH 或设置环境变量 `REPOGUARD_IDEA_BIN` 指向 `idea64.exe`），不可用时自动降级为复制 `文件路径:行号`。

> 免插件外部工具读取磁盘文件，不读取未保存缓冲区；请先 `Ctrl+S` 或确认 IDEA 自动保存已开启。扫描结果来源显示为 `ide_intellij`，其余功能与统一扫描一致。

## 5. 安全边界与注意事项

- 脚本只访问本机回环工作台（`127.0.0.1` / `localhost` / `::1`），沿用工作台的回环 Host、会话 Cookie、Origin 与 `X-RepoGuard-UI` 校验，不向外网发送源码。
- 不执行仓库代码/构建、不自动修复、不包含遥测；只读取当前文件文本交给工作台内存快照。
- 一键配置只修改目标项目中的 `.vscode/tasks.json`、`.vscode/settings.json`、`.idea/tools/External Tools.xml` 与 `.repoguard/ide-setup.json`，并保留其他已有内容；如果现有 JSON/XML 无法解析会报错且不覆盖。
- 原扩展/插件方式仍可用：若已连接，工作台仍优先走 WebSocket Bridge（支持未保存缓冲区）；免插件与插件方式可同时存在，互不冲突。
- 可选环境变量：`REPOGUARD_VSCODE_BIN`、`REPOGUARD_IDEA_BIN` 指定 IDE 命令行可执行文件；`REPOGUARD_UI_URL` 指定工作台地址。

## 6. 排错

| 现象 | 处理 |
| --- | --- |
| 提示“未检测到运行中的 RepoGuard 本地工作台” | 先在项目根目录执行 `python -m repoguard ui`（或 `start.bat`），确认终端中的工作台仍在运行，再重试 IDE 任务 |
| VS Code 按 `Ctrl+Shift+B` 没有运行 RepoGuard | 打开的是工作区文件夹而不是单个文件；在命令面板执行 `Tasks: Run Task` 查看是否存在两个 RepoGuard 任务；重新运行 `setup-ide.bat` |
| IntelliJ 菜单里没有 RepoGuard 外部工具 | 确认用 IDEA 打开了配置过的项目根目录，`.idea/tools/External Tools.xml` 存在；**配置是在项目已打开时写入的，需要 `File → Close Project` 后重新打开项目**（或重启 IDEA），Tools 菜单才会加载 External Tools；仍不显示时在 `Settings → Tools → External Tools` 手动点 `+` 添加（Program 填 `.venv\Scripts\python.exe`，Arguments 填 `"<仓库>\ide\repoguard_task.py" scan --ide intellij --project "$ProjectFileDir$" --file "$FilePath$"`，Working directory 填 `$ProjectFileDir$`），或重新执行一键配置 |
| 扫描内容不是最新 | 先按 `Ctrl+S` 保存；VS Code 已自动保存，IDEA 请确认自动保存开关 |
| “在 IDE 中定位”只复制了路径 | 未安装插件时属于预期降级；将 IDE 命令行加入 PATH 或设置 `REPOGUARD_VSCODE_BIN` / `REPOGUARD_IDEA_BIN` 后重试 |
