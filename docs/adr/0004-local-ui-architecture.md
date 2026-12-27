# ADR 0004：本地可视化工作台架构（P0）

- 状态：已接受（P0 实现完成，2026-12-27）
- 关联任务：P0 一键启动与图形化基础
- 关联文档：[`improvement-plan-oneclick-visual-agent.md`](../improvement-plan-oneclick-visual-agent.md)、[`improvement-implementation-steps.md`](../improvement-implementation-steps.md)、[`user-guide.md`](../user-guide.md)

## 1. 背景

v0.2.0（V1）已具备 `repoguard review` CLI、`repoguard serve` API、SQLite 历史存储与报告导出能力，但使用前仍需手工准备环境变量、记忆命令行参数，也缺少浏览器可查看的运行状态、历史列表和 finding 证据页面。P0 的目标是补上“一键启动 + 图形化基础”，同时保持现有审查引擎、报告 Schema、API 鉴权与测试基线兼容，不提前引入 IDE 插件、整库扫描或前端构建链。

## 2. 决策

### 2.1 FastAPI 托管零构建静态工作台

- 本地工作台由 FastAPI 在 `create_app(..., enable_ui=True)` 时注册，默认 `enable_ui=False`，因此 `repoguard serve` 与既有 API 行为/测试保持不变。
- 前端采用 **原生 HTML/CSS/ES Module**（`src/repoguard/ui/static/`），不引入 Node 构建链、前端框架或远程 CDN；所有脚本与样式由本机静态资源提供。
- 审查逻辑、规则判断、报告生成全部留在后端；前端只提交 diff / git 范围请求、调用后端内部管线并渲染报告，不复制规则或 prompting 逻辑。UI 路由复用 `_parse_review_diff`、`_run_with_timeout`、存储 `put/get` 与 `render_report_markdown`，避免与 `POST /review`、CLI 产生双份实现。
- P0 只开放 diff 文件/文本与本地 git 提交范围审查、历史摘要/详情、JSON/Markdown 导出；文件夹整文件扫描、IDE 桥接、GitHub 仓库在线扫描、Worker 启停与设置修改在界面中明确标注为未开放（P1/P2/P3），不显示不可用的假按钮。

### 2.2 仅本机回环与本地会话安全

- `repoguard ui` 仅允许绑定回环地址（严格校验 `127.0.0.0/8`、`localhost`、`::1`）；传入 `0.0.0.0` 等非回环地址直接拒绝启动，避免把本地文件读取入口暴露到网络。
- 浏览器不持有 `REPOGUARD_API_KEY`。每次启动生成独立随机 UI 会话令牌（`secrets.token_urlsafe(32)`）存于应用状态，首次访问 `GET /` 时以 `HttpOnly`、`SameSite=Strict`、`Path=/` Cookie 下发给浏览器。
- 所有 `/ui/api/*` 请求同时校验：
  1. `Host` 必须是回环主机（拒绝 `127.0.0.1.evil.example` 等伪回环）；
  2. 若存在 `Origin`，必须与当前 `Host` 同源；
  3. 必须携带自定义请求头 `X-RepoGuard-UI: 1`；
  4. 必须携带有效会话 Cookie（常量时间比较）。
- 既有 `/review`、`/feedback`、`/webhooks/github` 的鉴权逻辑不变：UI Cookie 不能绕过 `/review` 的 `X-API-Key` 校验；`/health` 仍按原语义公开。
- UI 启动器自动生成的 `.env` 只含随机 API Key 占位替换，不覆盖已有 `.env`；`/ui/api/status`、运行描述文件 `.repoguard/run/ui.json`、日志 `.repoguard/logs/ui.log` 与错误响应均不输出密钥、私钥路径值或完整环境变量。

### 2.3 本地启动与配置边界

- `start.bat`（Windows）、`start.sh`（macOS/Linux）与 `repoguard ui` 是 P0 入口：检查 Python 3.12/3.13、按需创建 `.venv` 并可编辑安装、设置 UTF-8、启动 uvicorn；默认端口 8000，被占用时在后续 10 个端口内自动回退，并以 `--port` 可覆盖。
- 仅在 `repoguard ui` 启动器内读取/首次生成 `.env`，优先级为 **进程环境变量 > `.env` > 代码默认值**；`load_api_settings()` 的既有测试语义保持显式环境变量控制，避免开发者本机 `.env` 污染测试。
- 启动摘要写入 `.repoguard/run/ui.json`（PID、地址、端口、版本、会话 Cookie 元信息，不存 token 值），退出时仅清理当前 PID 对应的文件；日志追加到 `.repoguard/logs/ui.log` 并逐行脱敏。
- 自动打开浏览器前轮询 `/health` 返回 200，浏览器打开失败不影响服务；端口就绪、运行描述文件与日志均在进程内收尾清理。

### 2.4 数据与隐私边界

- 历史列表只返回报告摘要（run_id、repo、base/head、状态、降级原因、模型、严重级别统计、耗时/token/成本），不读取或不返回完整 `report_json`/diff/源码快照。
- SQLite 继续沿用既有 schema（P0 不升级版本），不保存完整 diff、源码快照或 UI 会话 token。
- 前端渲染一律使用 DOM 文本节点（`textContent` / `createElement`），不把报告、finding、日志或模型输出拼进 `innerHTML`；静态页面不加载任何第三方脚本或外部字体。
- 文件选择只读取用户主动选择的 `.diff`/`.patch` 文本并填入输入框，不自动上传未选择文件；本地 git 审查以只读 `git diff` 生成差异，不执行仓库代码或构建命令。

### 2.5 IDE 与远端仓库扫描的后续路径

- **不做屏幕 OCR**：读取 IDE 中打开的代码在后续阶段通过 VS Code / IntelliJ 插件桥接（本地 HTTP + 会话握手）实现，不在 P0 通过截图或模拟键盘抓取内容。
- **本地 Python 模式是 IDE 扫描默认模式**：IDE 插件连接本机 `repoguard ui` / Bridge，避免把本地仓库上传到远端；Docker/Compose 模式继续作为部署与远程 API 方案，不承担本地 IDE 桥接默认职责。
- **GitHub 仓库在线扫描**在 P1/P2 以公开仓库只读获取 + 明确速率/大小限制实现，私有仓库授权流程后再评估；不复用 GitHub App 写权限做无授权克隆。
- **Worker 启停、设置编辑、MCP 页面**留在 P2/P3，并要求独立开关、失败隔离与明确审计。

## 3. 后果

- 正面：不增加 Node/前端依赖与构建产物；现有 API 与 CLI 行为不变；浏览器不接触 API Key；审查结果仍来自同一套确定性/LLM 管线与 Schema；测试可在无浏览器、无 uvicorn 进程的情况下覆盖启动器、安全守卫与接口。
- 代价与限制：静态页面无前端框架与打包，复杂交互（表格虚拟滚动、代码高亮）需在 P1 评估是否仍原生实现或引入构建链；P0 仅提供摘要与 finding 文本视图，不做逐行源码高亮与跳转；真实浏览器桌面（双击 `start.bat`、默认浏览器打开）仍建议在目标机器手工验收一次。
