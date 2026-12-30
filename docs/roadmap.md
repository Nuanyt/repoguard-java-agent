# RepoGuard Roadmap

当前版本：**v0.2.0（V1 + P0/P1/P2/P3 本地工作台）**，发布说明与 Gate G5 核对见 [`docs/release-v0.2.0.md`](release-v0.2.0.md)，P1/P2/P3 说明见 [`docs/p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`docs/p2-intellij-private-services.md`](p2-intellij-private-services.md) 与 [`docs/p3-enhancements.md`](p3-enhancements.md)。

## 已完成（v0.1 / v0.2 / P0 / P1 / P2 / P3）

- **MVP（v0.1）**：diff 解析与只读 workspace、tree-sitter Java AST 索引与轻量关系、BM25 检索与上下文打包、MCP 只读工具服务、12 条确定性规则、离线评测底座与 v0/v1 基准、LLM 适配层（OpenAI-compatible + HelloAgents 隔离适配）、Planner/Reviewer/Verifier/Reporter 与降级、CLI/FastAPI/SQLite、Dockerfile 与安全用例。
- **V1（v0.2.0）**：GitHub App 最小权限与 token 缓存、Webhook 验签/去重/过滤/allowlist、SQLite 持久化任务队列与 Worker、PR 摘要与行内评论发布器（HEAD 保护 / 幂等 / 422 降级 / 重试）、评论指令与鉴权 API 反馈入口（只统计不改规则）、120 条 v1 基准集与规则/离线 Agent 评测报告、Docker Compose、PR CI 与带预算上限的手动/定时 live eval workflow、部署与发布文档。
- **P0 本地可视化基础**：`repoguard ui` / `start.bat` / `start.sh` 一键启动（首次自动生成本地 `.env`、回环端口回退、`/health` 就绪后再开浏览器）、本地启动中心（服务/模型/存储/GitHub/Worker 状态与脱敏日志）、diff 与本地 git 范围审查界面、历史摘要筛选/分页、报告详情（按严重级别筛选 finding）与 JSON/Markdown 导出；FastAPI 默认不启用 UI，本地会话 Cookie + `Host`/`Origin`/自定义头校验；详见 [`adr/0004-local-ui-architecture.md`](adr/0004-local-ui-architecture.md)。
- **P1 统一扫描与逐行可视化**：统一扫描任务/事件流/取消/过期与内存源码 TTL、本地文件/文件夹扫描、VS Code 扩展 Bridge（显式触发、未保存内容、跳转降级）、公开 GitHub 仓库 inspect/固定 SHA/安全解压、只读分块代码查看器、逐行状态、Agent 时间线与只反馈统计；详见 [`adr/0005-p1-scan-and-ide-bridge.md`](adr/0005-p1-scan-and-ide-bridge.md)。
- **P2 IntelliJ、私有仓库与可选服务管理**：IntelliJ 插件（回环描述文件/token、显式扫描含未保存内容、选区、`jump_to` 失败降级）、GitHub 私有仓库 `public/app/pat` 认证与 allowlist/凭据脱敏、白名单 Worker 启停/日志/队列/Webhook 配置说明、白名单 eval/index 任务页（`test` split 警告确认与 live 预检）、MCP 配置助手与只读自检、设置页（来源/掩码/留空保持/原子保存 `.env`）与 LLM 分类测试；详见 [`adr/0006-p2-intellij-private-services.md`](adr/0006-p2-intellij-private-services.md)。
- **P3 增强与实验**：内部 skills 适配层（内置清单引用校验、拒绝原因、能力中心与启用开关、扫描按技能选择规则组）、全行 LLM 深审实验（默认关闭、显式确认、行块/预算/超时/取消/降级、Schema+Verifier 校验，真实 live 待实测）、只读 Docker 管理页（固定只读命令、脱敏日志、不可用提示指向部署文档）、质量看板（历史扫描/反馈/离线与 live 评测分组、限制说明、不自动改规则）、桌面壳方案评估（仅评估未交付）；详见 [`adr/0007-p3-enhancements-experiments.md`](adr/0007-p3-enhancements-experiments.md) 与 [`p3-enhancements.md`](p3-enhancements.md)。
- **T2-3 检索与打包（含 embedding 决策）**：BM25 + metadata 过滤 + 一跳结构化扩展 + `ContextPacker` 已完成；按 ADR-006 与 val BM25 对照记录，embedding 混合检索**当前阶段不实现**（接口 `VectorBackend` 保留、`DisabledVectorRetriever` 默认禁用，决策 `disabled_pending_val_evaluation`），任务状态已完成。

### 后续候选（P3 之后，不在本轮交付范围）

- 真实 LLM live 全行深审评测留档与正式化评估（需质量/成本/稳定性证据）。
- 桌面壳/安装包若未来立项：仅封装启动/托盘/窗口/更新，并完成干净机器安装/启动/卸载/升级/证书检查后再发布。
- 扩展现有 12 条规则之外的新语言/规则能力（需单独契约、Schema 与评测）。
- 自动修复或执行仓库代码不在当前安全边界内，需单独评审。

## 待真实环境验证（不伪造完成）

- 真实 GitHub App 注册、测试仓库安装与在线 PR 触发/评论发布；真实 GitHub 私有仓库 App/PAT 在线权限验证。
- 真实 LLM live eval（配置 `REPOGUARD_LLM_API_KEY` 后手动触发 `Live Eval`），记录召回/F1/误报/P95/成本。
- 有 Docker daemon 的宿主机上执行 `docker compose up -d --build` 冒烟。
- 真实 IntelliJ 2023.3 宿主（JDK 17）构建插件 zip、磁盘安装、连接与 `jump_to` 跳转。
- 真实 VS Code 扩展宿主、真实 GitHub 私有仓库在线权限与真实 Worker 进程树启停/重启（本地浏览器关键路径已由 Playwright E2E 覆盖）。
- 按 `docs/demo-script.md` 录制 5 分钟演示视频并补充真实截图/指标。
- 在 GitHub 上手动同步 Phase 5 Issues 状态。

## 后续方向（V2 候选）

- 补充真实 PR/commit 正例与人工盲评，降低对合成数据的依赖。
- 用 live 评测校准规则阈值与 Verifier 严格度，记录误报归因。
- 若未来重启向量检索：需先在 val 上证明相对 BM25 的召回或最终 F1 增益，再评估 embedding 后端与更大仓库索引性能。
- 扩展更多 Java/Spring/MyBatis 规则与配置文件感知分析。
- 多仓库/多租户部署与观测（指标、告警、队列监控），以及反馈驱动的规则评审流程。
