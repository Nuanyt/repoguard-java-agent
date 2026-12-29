# 可观测性：结构化日志与质量看板指标（P2-3）

本文说明运行期结构化日志、质量看板里的成本/降级率/耗时指标口径与验证方式。安全边界见 [`security-threat-model.md`](security-threat-model.md)。

## 1. 结构化日志（JSONL）

- 路径：`<项目根>/.repoguard/logs/ui.jsonl`（与 `ui.log` 同目录；`.repoguard/` 已在 `.gitignore` 中忽略）。
- 写入函数：`src/repoguard/ui/logging.py::append_structured_log`
- 读取函数：`read_structured_log_tail(limit, project_root=...)`（从尾部读取最近 N 条合法 JSON，跳过损坏行，N 限制 1–500）。
- 日志只记录**运行元数据**，不包含源码正文、diff 原文、API Key、PAT、私钥或 Webhook Secret。

### 1.1 事件与字段

| 事件 | 级别 | 主要字段 |
|---|---|---|
| `scan_completed` | `info`；`degraded` 时为 `warning` | `scan_id`、`source`、`mode`、`status`、`report_id`、`elapsed_ms`、`candidates`、`confirmed`、`skipped_files`、`degraded`、`degrade_reason`、`llm_called`、`llm_calls`、`cost_cny`、`model`、`adapter`、`tier` |
| `scan_cancelled` | `warning` | `scan_id`、`source`、`mode`、`status`、`elapsed_ms` |
| `scan_failed` | `error` | `scan_id`、`source`、`mode`、`status`、`code`、`elapsed_ms` |

每条记录固定包含 `ts`（UTC ISO8601）、`level`、`event`；调用方传入的 `fields` 不能覆盖这三个保留字段。

### 1.2 脱敏与边界

写入前对字段做两层清洗：

1. **字符串值**：复用 `sanitize_ui_log_line`，脱敏 `api_key=...`、`token=...`、`Authorization: Bearer ...`、`sk_/ghp_/github_pat_...`、私钥块，并去除换行防止日志伪造；单值截断到 500 字符。
2. **敏感键名**：`api_key`、`token`、`secret`、`password`、`authorization`、`private_key`、`pat` 及 `*_api_key`/`*_secret`/`*_password`/`*_access_token` 等键的值直接写 `[redacted]`；`token_in`/`token_out` 等指标键不受影响。
3. **结构上限**：嵌套深度超过 3 层写 `[truncated]`；每层 mapping/list 最多 30 项。

日志写入失败（如磁盘只读）会被静默忽略，不影响扫描主流程；`ScanManager.structured_log_root` 未配置时不写 JSONL（单元测试/嵌入式调用默认关闭）。

## 2. 质量看板指标

接口：`GET /ui/api/dashboard`（需本地会话与 `X-RepoGuard-UI: 1`）；页面入口：`历史与质量 → 质量看板`。

### 2.1 扫描运行汇总（`scans` 与 `observability.scan_*`）

数据来源：SQLite `scan_runs` 表最近 500 条记录的摘要 JSON（不读取源码或 diff）。

| 指标 | 字段 | 口径 |
|---|---|---|
| 扫描总成本 | `total_cost_cny` | 每条扫描 `summary.budget.cost_cny` 求和；成本来自报告 `metrics.cost_cny`，免费模型与规则扫描为 0 |
| LLM 调用次数 | `llm_calls` | 每条扫描 `summary.budget.llm_calls` 求和 |
| 调用过 LLM 的扫描数 | `llm_called_scans` | `summary.llm_called == true` 的扫描数 |
| 降级扫描数 | `degraded_scans` | `summary.degraded == true` 或状态为 `degraded` 的扫描数 |
| 降级率 | `degrade_rate` | `degraded_scans / total`，保留 4 位小数；无扫描时为 `null` |
| 平均耗时 | `avg_duration_ms` | `finished_at - created_at`（毫秒）的算术平均，仅统计同时有起止时间的扫描 |
| P95 耗时 | `p95_duration_ms` | 最近秩法（nearest-rank）P95，仅统计同时有起止时间的扫描 |
| 耗时样本数 | `duration_sample_count` | 参与平均/P95 的扫描数；进行中或缺少结束时间的扫描不计入 |

### 2.2 评测任务汇总（`evaluations.offline/live.summary` 与 `observability.live_eval_*`）

数据来源：`eval` 任务结果中的 `evaluation` 摘要（离线 stub/规则与 live 分开）。

| 指标 | 字段 | 口径 |
|---|---|---|
| 任务数 | `task_count` | 该类别任务数量 |
| 总成本 / 任务均成本 | `total_cost_cny` / `avg_cost_per_task_cny` | 各任务 `evaluation.total_cost_cny` 求和/平均 |
| LLM 调用与 tokens | `llm_calls`、`token_in`、`token_out` | 各任务对应字段求和 |
| 降级次数 | `degraded_runs` | 各任务 `evaluation.degraded_runs` 求和 |
| 平均 P50 / P95 延迟 | `avg_latency_p50_ms` / `avg_latency_p95_ms` | 对有数值的任务延迟取算术平均 |
| Schema 最终合法率 | `avg_schema_valid_rate_final` | 对有数值的任务取平均 |

页面在“运行可观测性（成本 / 降级 / 耗时）”卡片中展示上述核心数字；`observability` 字段同时给出平铺值，便于脚本消费。未运行 live 评测时显示 `0` 或 `N/A`，不伪造指标。

### 2.3 口径限制

- 扫描成本依赖报告里记录的模型单价；免费模型/规则扫描为 0，不代表付费模型真实账单。
- 降级率分母包含所有状态（含 failed/cancelled 等）；需要更细口径时请结合 `by_status` 单独看。
- 时间戳来自 SQLite 记录的 ISO 时间，耗时精度为秒级或毫秒级（取决于写入值）；样本量小时 P95 仅供参考。
- 看板只汇总当前本地存储中可见记录，不是跨机器/跨项目全局监控；不做历史趋势存储。

## 3. 验证方式

- 单元测试
  - `tests/unit/test_observability_p23.py`：结构化日志密钥键/值脱敏、保留字段不可覆盖、嵌套截断、损坏行跳过；`ScanManager` 扫描完成后写入 `scan_completed` 且不含源码；看板成本/降级率/平均耗时/P95 与 live 评测汇总口径。
  - `tests/unit/test_dependency_audit.py`：`pip-audit` JSON 解析、漏洞摘要与报告渲染、退出码。
  - `tests/unit/test_red_team_p23.py`：红队边界（工具白名单、路径越界、本地工作台 Host/Origin/Cookie、深审开关、敏感文件过滤）。
- 真实运行
  - 重启本地工作台后打开 `http://127.0.0.1:8000/?view=quality` 查看“运行可观测性”卡片；
  - 查看 `.repoguard/logs/ui.jsonl` 确认每次扫描产生一条脱敏 `scan_completed` 记录。
- 依赖扫描
  - `.venv/Scripts/python.exe scripts/dependency_audit.py --markdown-output docs/dependency-audit.md`，当前结果见 [`dependency-audit.md`](dependency-audit.md)。
