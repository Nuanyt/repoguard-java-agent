# ADR 0007：P3 增强与实验（内置 skills、全行深审实验、只读部署页与质量看板）

- 状态：已接受（P3 非桌面壳部分已实现；桌面壳仅评估未交付，2026-12-27）
- 关联文档：[`p3-enhancements.md`](../p3-enhancements.md)、[`p3-experimental-report.md`](../p3-experimental-report.md)、[`improvement-implementation-steps.md`](../improvement-implementation-steps.md)、[`architecture.md`](../architecture.md)、[`adr/0006-p2-intellij-private-services.md`](0006-p2-intellij-private-services.md)

## 1. 背景

P0–P2 已完成本地 Web 工作台、统一扫描、IntelliJ/VS Code、GitHub 公开/私有仓库、Worker、eval/index、MCP 与设置页。P3 按改进文档要求补齐全行 LLM 深审实验、内部 skill 适配层、可选 Docker 管理页、质量看板，并对桌面壳做立项评估。P3 每项能力必须独立开关、失败不影响主流程，且不超出既有安全边界（不执行仓库代码、不自动修复、不自动修改规则）。

## 2. 决策

### 2.1 内部 skill 适配层（内置能力描述与配置层）

- “skills”定义为**随包发布的内置能力清单与配置层**，不是执行任意第三方代码的插件系统；不复制 HelloAgents 或受限许可证源码，保留现有第三方声明。
- 清单位于 `src/repoguard/skills/builtin/*.json`，由 `schemas/skill.schema.json` 约束：只允许 `schema_version/id/name/description/category/rules/tools/prompts/enabled_by_default/experimental` 字段，不允许脚本/命令/URL；`rules` 只能引用 `RULE_CATALOG` 中已注册规则，`tools` 只能引用 `MCP_TOOL_NAMES` 中的只读工具，`prompts` 只能引用 `prompts/` 下已有文件。
- 初始 5 个规则组覆盖 12 条规则且互不重复（`spring-tx`、`mybatis-sql`、`cache-consistency`、`lock-mq`、`concurrency-config`），另有 3 个能力描述（`ast-context`、`evidence-verifier`、`github-repo-source`）；全部启用时与现有规则全选等价。
- `SkillRegistry` 只发现受信任内置目录；非法 JSON、schema 不合法、未知引用、重复 ID 均被拒绝并在能力中心显示原因，不影响其他有效清单；启用状态写入 `.repoguard/skills.json`（无非敏感内容）。
- API：`GET /ui/api/skills`、`PUT /ui/api/skills/{skill_id}`（仅 `{"enabled": bool}`）；扫描请求新增可选 `skill` 字段，若同时提供 `rules` 必须与技能规则组一致，否则 `SKILL_RULES_CONFLICT`；禁用技能返回 `SKILL_DISABLED`。不自动修改代码中的规则实现。

### 2.2 全行 LLM 深审（实验模式）

- 通过独立环境变量 `REPOGUARD_ENABLE_DEEP_SCAN`（默认 `false`）控制；设置页可配置，变更需重启工作台。API 新增实验模式 `mode=deep_scan`，必须带 `confirm_deep_scan=true` 才允许创建；默认模式仍为 `rules_fast`。界面显示实验标签、费用/时间警告与确认勾选。
- 只按行块发送必要行窗口（`prompts/deep_scan_v1.md`），代码放入 `<untrusted_data>` 且 `<`/`>`/`&` 做 JSON Unicode 转义；沿用严格 `reviewer-output.schema.json` 与 `EvidenceVerifier` 重新校验路径/行号/引文/规则分类，不新增 Finding Schema 规则 ID（仅归入现有 12 条规则分类）。
- 硬限制：`block_lines=25`、目标行上限 200、最大批次 8（可被请求 `max_llm_calls` 收紧）、单次调用超时 20s（总超时由扫描 `timeout_s` 统一约束）、默认成本上限 0.5 CNY（硬上限 5 CNY，可被请求 `max_cost_cny` 收紧）；超限或模型超时/Schema 失败/预算耗尽时停止后续块、将未检查行标记 `skipped` 并以 `degraded` 说明原因，不自动继续消耗费用；取消在块边界生效。
- 不修改现有 rules/agent 链路与报告 Schema；未完成真实 live 评测前文档保持“待实测”。

### 2.3 可选 Docker 管理页（只读）

- `ui/docker_page.py` 始终只执行固定只读命令（`docker info`、`docker compose ps`、`docker compose logs`），`shell=False`，不接受用户自定义命令/服务名。
- 检测 Docker CLI/daemon 与 Compose 文件；Docker 不可用或 daemon 未启动时明确提示并指向 `docs/deployment.md`；不自动启动容器、不自动暴露公网端口、不创建隧道。日志逐行脱敏并限制尾部行数。
- 路由 `GET /ui/api/docker/status`、`GET /ui/api/docker/logs?tail=1..500`，仅本地工作台会话安全下可访问。

### 2.4 质量看板

- `ui/dashboard.py` 提供 `GET /ui/api/dashboard`：聚合 SQLite `scan_runs` 元数据摘要（不读取源码/diff）、反馈统计（`auto_rule_changes=false`）与 eval 任务结果（规则/离线 stub 与 live 分组展示）。
- 返回样本量、时间范围与限制说明；未实测 live 指标不伪造；看板只读，不自动修改规则或阈值。

### 2.5 桌面壳评估（仅评估，P3 不交付安装包）

依据实施步骤 4.4，桌面壳在本地 Web 工作台稳定后再立项；本阶段只形成评估结论，不交付可安装壳/安装包，因此不涉及干净机器安装/升级/证书验收。

| 方案 | 安装包体积（估算） | Python 运行时 | Windows 签名 | 自动更新 | 许可证/安全边界 |
| --- | --- | --- | --- | --- | --- |
| Tauri 2（Rust + 系统 WebView） | 约 10–25 MB（不含 Python sidecar） | 需打包 Python sidecar/PyInstaller，另增约 30–60 MB | MSI/NSIS 需 Authenticode 证书 | 内置 updater，需签名与 HTTPS 清单 | MIT/Apache 兼容；壳只封装启动/托盘/窗口，仍绑定 127.0.0.1 FastAPI 与同一会话安全模型 |
| Electron | 约 80–150 MB（自带 Chromium/Node） | 需打包 Python 运行时或 sidecar，约 30–60 MB | electron-builder 支持 Authenticode/NSIS | electron-updater，需签名与发布渠道 | MIT；Chromium 增大攻击面与更新频率，需严格禁用远程内容与 Node 集成 |
| pywebview | 约 30–50 MB（含打包 Python，复用系统 WebView） | PyInstaller 打包 Python 与依赖 | PyInstaller + Authenticode | 无内置更新，需自建升级器 | BSD；依赖系统 WebView2，跨平台行为差异较大 |

- 结论：P3 暂不交付桌面壳/安装包，继续以 `repoguard ui` + `start.bat`/`start.sh` 作为唯一启动形态；若未来立项，只允许封装启动、托盘、窗口和更新，不复制业务逻辑，不默认监听公网，并需完成干净机器安装、启动、卸载、升级和证书/许可证检查后再发布。

## 3. 后果

- 正面：P3 在默认关闭实验能力的前提下提供可展示、可配置、可拒绝无效清单的内置能力层；全行深审有独立开关、确认、预算/超时/取消/降级与离线 mock 测试；Docker 页只读且失败不影响主流程；质量看板统一口径并明确离线 stub/live 分离；不引入桌面安装包维护负担。
- 代价与限制：全行深审仅归入既有 12 条规则分类、真实 live 质量/成本/延迟未留档；skills 只是内置描述层，不支持第三方插件/脚本；Docker 页只读不提供启停；桌面壳与安装包尚未交付。
