# RepoGuard Roadmap

当前版本：**v0.2.0（V1）**，发布说明与 Gate G5 核对见 [`docs/release-v0.2.0.md`](release-v0.2.0.md)。

## 已完成（v0.1 / v0.2）

- **MVP（v0.1）**：diff 解析与只读 workspace、tree-sitter Java AST 索引与轻量关系、BM25 检索与上下文打包、MCP 只读工具服务、12 条确定性规则、离线评测底座与 v0/v1 基准、LLM 适配层（OpenAI-compatible + HelloAgents 隔离适配）、Planner/Reviewer/Verifier/Reporter 与降级、CLI/FastAPI/SQLite、Dockerfile 与安全用例。
- **V1（v0.2.0）**：GitHub App 最小权限与 token 缓存、Webhook 验签/去重/过滤/allowlist、SQLite 持久化任务队列与 Worker、PR 摘要与行内评论发布器（HEAD 保护 / 幂等 / 422 降级 / 重试）、评论指令与鉴权 API 反馈入口（只统计不改规则）、120 条 v1 基准集与规则/离线 Agent 评测报告、Docker Compose、PR CI 与带预算上限的手动/定时 live eval workflow、部署与发布文档。
- **P0 本地可视化基础**：`repoguard ui` / `start.bat` / `start.sh` 一键启动（首次自动生成本地 `.env`、回环端口回退、`/health` 就绪后再开浏览器）、本地启动中心（服务/模型/存储/GitHub/Worker 状态与脱敏日志）、diff 与本地 git 范围审查界面、历史摘要筛选/分页、报告详情（按严重级别筛选 finding）与 JSON/Markdown 导出；FastAPI 默认不启用 UI，本地会话 Cookie + `Host`/`Origin`/自定义头校验；详见 [`adr/0004-local-ui-architecture.md`](adr/0004-local-ui-architecture.md)。

### 计划中（按改进文档分阶段）

- **P1 统一扫描与逐行可视化**：统一扫描任务/事件流、本地文件夹扫描、VS Code 扩展桥接、公开 GitHub 仓库扫描、行级代码查看器；P0 已保留 diff/git 入口与报告结构。
- **P2 任务/服务控制与配置界面**：任务进度/取消、Worker 启停与队列日志、设置页与模型连接测试（独立开关、失败隔离）。
- **P3 增强能力**：MCP 界面、IntelliJ 插件与其他独立开关能力。

## 待真实环境验证（不伪造完成）

- 真实 GitHub App 注册、测试仓库安装与在线 PR 触发/评论发布。
- 真实 LLM live eval（配置 `REPOGUARD_LLM_API_KEY` 后手动触发 `Live Eval`），记录召回/F1/误报/P95/成本。
- 有 Docker daemon 的宿主机上执行 `docker compose up -d --build` 冒烟。
- 按 `docs/demo-script.md` 录制 5 分钟演示视频并补充真实截图/指标。
- 在 GitHub 上手动同步 Phase 5 Issues 状态。

## 后续方向（V2 候选）

- 补充真实 PR/commit 正例与人工盲评，降低对合成数据的依赖。
- 用 live 评测校准规则阈值与 Verifier 严格度，记录误报归因。
- 启用并评估向量检索与更大仓库索引性能。
- 扩展更多 Java/Spring/MyBatis 规则与配置文件感知分析。
- 多仓库/多租户部署与观测（指标、告警、队列监控），以及反馈驱动的规则评审流程。
