# P3：增强与实验（内置 skills、全行深审实验、只读 Docker 页与质量看板）

本文说明 P3「增强与实验」阶段的页面、接口、配置、安全边界与手工验收项。P0–P2 见 [`user-guide.md`](user-guide.md)、[`p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`p2-intellij-private-services.md`](p2-intellij-private-services.md)。

> 边界：仍只做只读静态分析，不编译/运行/执行候选仓库代码，不自动修复，不自动修改规则。P3 不交付桌面壳/安装包（仅评估，见 ADR 0007），不支持第三方可执行 skill/插件；全行 LLM 深审为默认关闭的实验模式。

## 1. 能力中心（内部 skills）

- 首页导航新增“能力中心”，展示内置清单：名称、分类（规则组/能力描述）、说明、覆盖规则、只读工具与 Prompt 引用、启用开关；被拒绝的无效清单显示文件名与原因。
- 内置清单位于 `src/repoguard/skills/builtin/`（随包发布），由 `schemas/skill.schema.json` 校验：
  - 规则组：`spring-tx`（TX-001/TX-002）、`mybatis-sql`（MB-001/MB-002）、`cache-consistency`（CA-001/CA-002/CA-003）、`lock-mq`（LK-001/MQ-001）、`concurrency-config`（CC-001/CC-002/SE-001）；5 组恰好无重复覆盖 12 条规则，全部启用时与规则全选等价。
  - 能力描述：`ast-context`、`evidence-verifier`、`github-repo-source`（只引用既有只读工具/Prompt，不新增扫描行为）。
- 清单只允许声明引用，不允许脚本、命令、URL 等字段；未知规则/未知工具/不存在的 Prompt/重复 ID/schema 不合法/非法 JSON 均被拒绝并记录原因，不影响其他有效清单。
- 启用状态保存在本地 `.repoguard/skills.json`（已 gitignore，不含密钥）。
- 扫描页“按内置技能选择规则组”可一键勾选对应规则；扫描请求可携带 `skill`（若同时携带 `rules` 必须与该技能规则组一致），禁用技能不能用于扫描。
- 接口：`GET /ui/api/skills`（清单、拒绝列表、summary）、`PUT /ui/api/skills/{skill_id}`（请求体仅 `{"enabled": true|false}`）。
- 错误码：`SKILL_NOT_FOUND`（404/422）、`SKILL_DISABLED`（409）、`SKILL_RULES_CONFLICT`（422）、`SKILL_HAS_NO_RULES`（422）、`SKILL_STATE_WRITE_FAILED`（500）。

## 2. 全行 LLM 深审（实验）

- **默认关闭**：`REPOGUARD_ENABLE_DEEP_SCAN=false` 为默认；开启后重启工作台，扫描页模式选项才可使用。`/ui/api/status` 的 `features.deep_scan` 与 `experimental.deep_scan` 展示开关、上限与“待实测”说明。
- **显式确认**：API `POST /ui/api/scans` 使用 `mode=deep_scan` 时必须提供 `confirm_deep_scan=true`，否则返回 `422 DEEP_SCAN_CONFIRM_REQUIRED`；未开启开关返回 `403 DEEP_SCAN_DISABLED`。
- **分块与上下文**：仅对受支持文件的 `target_lines` 按 `block_lines`（默认 25）切块，每块只发送该范围内行与必要元数据；提示位于 `prompts/deep_scan_v1.md`，代码放在 `<untrusted_data>` 且转义 `<`/`>`/`&`，不一次性发送整文件。
- **严格输出与复核**：沿用 `reviewer-output.schema.json` 严格 JSON Schema，输出经 `EvidenceVerifier` 重新校验路径、行号、字面引文与规则分类；不新增规则 ID，仅归入现有 12 条规则分类；`source=llm`。
- **硬限制（默认值/硬上限）**：
  - 目标行上限 200（硬上限 500）；
  - 最大批次 8（硬上限 12，且可被 `max_llm_calls` 进一步收紧）；
  - 单次调用超时 20s（可配置上限 120s），总超时沿用扫描 `timeout_s`；
  - 默认成本上限 0.5 CNY（硬上限 5 CNY，可被 `max_cost_cny` 进一步收紧）。
- **降级与取消**：达到行数/批次上限、成本耗尽、模型超时、Schema 失败或调用错误时，停止后续行块并将未检查目标行标记 `skipped`（原因可见），报告 `status=degraded`/`degrade_reason` 说明原因，不自动继续消耗费用；取消在行块边界生效并清理快照。
- **测试口径**：离线 stub 验证链路标签与成本 0 流程；mock 响应验证有效 finding 接受、伪造引文丢弃、预算耗尽停止、Schema 失败降级、取消传播；未完成真实 live 评测，质量/成本/延迟对比见 [`p3-experimental-report.md`](p3-experimental-report.md)（待实测项不伪造）。

## 3. 部署与 Docker（只读）

- 页面“部署与 Docker”调用 `GET /ui/api/docker/status` 与 `GET /ui/api/docker/logs?tail=1..500`。
- 仅在检测到 Docker CLI 且 daemon 可用时展示 Compose 状态/服务卡片与日志；Docker CLI/daemon 不可用或未发现 `docker-compose.yml` 时显示明确原因与 `docs/deployment.md` 路径。
- 只执行固定只读命令（`docker info --format ...`、`docker compose ps --all --format json`、`docker compose logs --no-color --tail N`），`shell=False`；不接受用户自定义命令或服务名；不自动启动/停止容器、不自动暴露公网端口、不创建隧道。
- 日志逐行脱敏、限制大小/尾部行数；检测命令失败不暴露原始 stderr/堆栈。

## 4. 质量看板

- 页面“质量看板”调用 `GET /ui/api/dashboard`：
  - `scans`：SQLite `scan_runs` 的样本量、状态/来源/模式分布、确认 finding 与候选数、时间范围（不读取源码/diff）；
  - `feedback`：反馈总数、accepted/false_positive/ignored 计数与有记录的规则统计，`auto_rule_changes=false`；
  - `evaluations.offline` / `evaluations.live`：分开列出 eval 任务（mode/split/backend/样本量/失败/跳过/成本/指标摘要），标注 `is_stub`/`is_live` 与 test 冻结集；
  - `limitations`：明确合成基准、离线 stub 非真实模型、反馈不自动改规则、live 待实测等口径。
- 看板只读，不修改规则、阈值或任务状态。

## 5. 配置与接口

| 配置 | 说明 |
| --- | --- |
| `REPOGUARD_ENABLE_DEEP_SCAN` | 是否允许实验模式 `deep_scan`，默认 `false`；修改后需重启工作台 |

新增接口（仅 `repoguard ui`，沿用回环 Host + 会话 Cookie + `X-RepoGuard-UI` 校验）：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /ui/api/skills` | 能力清单、启用状态、摘要与被拒绝清单 |
| `PUT /ui/api/skills/{skill_id}` | 启用/禁用内置能力（`{"enabled": bool}`） |
| `GET /ui/api/docker/status` | 只读 Docker/Compose 状态与安全说明 |
| `GET /ui/api/docker/logs?tail=` | 只读 Compose 脱敏日志尾部（1–500） |
| `GET /ui/api/dashboard` | 质量看板聚合数据（扫描/反馈/离线与 live eval 分组） |

扫描请求新增字段：`skill`（可选内置技能 ID）、`confirm_deep_scan`（`mode=deep_scan` 时必填 `true`）；扫描模式新增 `deep_scan`（实验、默认关闭）。

## 6. 手工验收与未实测项

1. 能力中心：确认 8 个内置清单展示完整、5 个规则组覆盖全部 12 条规则；在临时目录放置非法清单验证拒绝原因；禁用 `spring-tx` 后扫描页无法选择/扫描返回 `SKILL_DISABLED`；重新启用后恢复。
2. 深审实验：默认配置下扫描页深审选项不可选且 API 返回 `DEEP_SCAN_DISABLED`；设置 `REPOGUARD_ENABLE_DEEP_SCAN=true` 重启后可见实验标签，未确认返回 `DEEP_SCAN_CONFIRM_REQUIRED`，确认后可用离线 stub 完成并在时间线显示 `deep_scan_block`/`deep_scan`；预算、超时、取消与降级原因可见。
3. Docker：无 Docker 机器显示不可用与 `docs/deployment.md`；有 Docker 且 daemon 运行时显示 Compose 状态/服务与脱敏日志；确认页面无启动/暴露/隧道按钮。
4. 质量看板：运行规则/离线 stub 与（有 Key 时）live eval 后，看板将两类结果分开显示；确认样本量、时间范围与限制文案可见；确认未自动修改规则。
5. 未实测项（不伪造）：真实 LLM live 深审质量/成本/延迟、真实 Docker daemon/Compose 运行、桌面壳与安装包（P3 仅评估未交付）。
