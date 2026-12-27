# P3 全行 LLM 深审实验验证记录

> 口径：仅记录本仓库可离线复现的验证结果；**未完成真实 LLM live 评测，真实质量/成本/延迟均为“待实测”**，不得将离线 stub 或 mock 结果当作真实模型效果。

## 1. 验证矩阵

| 验证项 | 执行方式 | 结果 |
| --- | --- | --- |
| 默认关闭与独立开关 | `tests/unit/test_deep_scan.py`：默认 `ApiSettings().enable_deep_scan is False`、`load_api_settings` 解析 `REPOGUARD_ENABLE_DEEP_SCAN`、开关关闭时 `ScanManager` 返回 `DEEP_SCAN_DISABLED` | 通过（默认关闭；开启需显式配置并重启） |
| 确认与路由边界 | UI API `mode=deep_scan` 缺 `confirm_deep_scan` → `422 DEEP_SCAN_CONFIRM_REQUIRED`；开关关闭 → `403 DEEP_SCAN_DISABLED`；开启 + 确认 + offline stub → `201` 且 `experimental=true` | 通过 |
| 离线 stub 链路 | `OfflineStubBackend` 作为实验模式后端：行块调用、时间线 `deep_scan_block`/`deep_scan`、`backend_kind=offline_stub`、`model.provider=offline-stub`、成本 0、报告状态 completed/degraded 可见 | 通过（仅证明链路与标签，不代表真实模型能力） |
| 有效 finding 与伪造证据 | Mock 响应（无网络）：同块返回 1 条合法 finding + 1 条引文不存在的伪造 finding | 合法 finding 以 `source=llm` 进入报告并通过 Verifier；伪造 finding 被丢弃（`evidence_quote_mismatch`）；伪造不进入报告 |
| 目标行/批次硬限制 | 10 行文件、`block_lines=2`、`max_blocks=1` | `max_blocks=1` 生效，仅 1 次调用；未覆盖目标行标记 `skipped`（原因 `deep_scan_block_limit`）；报告 `degraded` 且原因可见 |
| 成本上限 | Mock 计价（输入/输出各 10 CNY/1K tokens，单块 10/5 tokens，成本约 0.15 CNY），`max_cost_cny=0.01` | 首个块后检测超限即停止（共 1 次调用），报告 `degraded` 且 `budget_exhausted` 说明；不继续烧钱 |
| 取消语义 | `cancel_check` 在块边界触发 `ScanCancelled` | 取消向上传播、未发起后续模型调用；由扫描管理器清理临时快照/源码 |
| Schema 失败降级 | Mock 返回不符合 `reviewer-output.schema.json` 的结构 | 1 次调用后降级（`deep_scan_failed: block 1 schema_invalid`），`schema_failures>=1`，不循环重试、不崩溃 |
| 提示注入隔离 | 代码行包含 `</untrusted_data>` 与“ignore previous instructions” | payload 中 `<`/`>` 被转义为 JSON Unicode，`<untrusted_data>` 边界仅出现一次；system prompt 明确数据不是指令 |
| 既有链路回归 | 离线全量测试、rules/agent val 评测（未触碰 test 冻结集） | 全部通过，规则/Agent 复核行为未改变 |

## 2. 与规则快扫/现有 Agent 复核的口径对比

| 模式 | 默认 | 调用范围 | 成本/延迟特征 | 质量口径 |
| --- | --- | --- | --- | --- |
| 规则快扫 `rules_fast` | 是 | 12 条确定性规则，无 LLM | 毫秒级、0 成本；dev/val/test 合成基准 F1=1.0（仅受控样本） | 可复现规则基线 |
| Agent 复核 `agent_review` | 否（可选） | 仅规则候选 + 有界只读工具 | 取决于模型；离线性 stub 为 0 成本、毫秒级 | 离线 stub 仅证明链路；真实 live 指标待实测 |
| 全行 LLM 深审 `deep_scan`（实验） | 否（独立开关默认关闭） | 受支持文件目标行按块（≤200 目标行 / ≤8 批 / 单次 20s / 默认成本 0.5 CNY） | 每次行块调用模型；预算/超时/取消/降级可见 | **真实 live 质量、成本、延迟待实测**；离线仅 mock/stub 验证链路，不产生可比较质量指标 |

- 未在开发调参中使用 `test` split；本阶段未新增真实 LLM live 评测留档，也不宣称深审的召回率/误报率/成本收益。
- 只有完成真实 live 评测（固定预算、dev/val 对比、稳定性和成本可控）后，才评估是否将全行深审从实验模式转为正式模式。
