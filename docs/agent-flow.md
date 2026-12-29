# Agent 执行流程与反馈沉淀（v1）

- 目标：在实现与界面中清晰体现 Agent 的四类作用——**任务拆解、模型适配决策、执行推进、结果校验**；每条降级/重试/证据补全路径可追溯。
- 相关实现：`agents/planner.py`、`agents/model_policy.py`、`agents/reviewer.py`、`agents/verifier.py`、`agents/reporter.py`、`scan/scanner.py`、`retrieval/scan_context.py`、`ui/static/app.js`。

## 1. 四个阶段

| 阶段 | 负责组件 | 做什么 | 可见证据（扫描时间线 / UI） |
|---|---|---|---|
| 任务拆解 | Planner | 按候选规则/文件/风险分组，确定优先级、批次上下文预算与验证问题；失败时降级为确定性启发式计划 | `planner` 步骤（`groups`、`source`、`omitted_count`、`degraded`、LLM tokens） |
| 模型适配决策 | `ModelAdaptationPolicy` | 按付费/免费/本地模型决定是否关闭 thinking、JSON 模式、token 参数、重试/退避、并发与截断扩容 | `model_policy` 步骤 + 顶部“Agent 执行摘要”卡片 + 设置页当前生效模型 |
| 执行推进 | Reviewer + 只读工具 + Index/BM25 | 在每批内执行有界工具循环（最多 2 轮 / 4 次工具调用）；结合 `related_context` 检索块补全跨文件证据；失败/校验不通过时携带反馈进入下一轮重试（证据补全/反思） | `retrieval_context`、`reviewer_batch`（attempt>1 标记“证据补全/反思重试”）、`tool_call`（工具名/轮次/是否允许/成功） |
| 结果校验 | EvidenceVerifier + Reporter | 服务端校验 Schema、文件路径、行号、引文子串、候选范围与置信度；伪造/越界证据丢弃并披露；Reporter 去重排序输出严格报告 | `verifier`（accepted/dropped/reason_counts）、`reporter`（去重/截断/最终发现数） |

扫描完成后生成 `agent_summary` 时间线步骤：包含四阶段状态与说明、证据计数（候选/分组/批次/LLM 调用/工具调用/反思重试/检索块/确认/丢弃/Schema 失败）与降级路径；工作台在“Agent 时间线”上方渲染为四张阶段卡片。

## 2. 证据补全与多轮反思

- **检索补全**：Reviwer 每批先按候选检索索引（结构化关系 + BM25），打包 `related_context`（默认 1200 tokens / 6 块）随候选送入模型；可通过 `REPOGUARD_SCAN_RETRIEVAL_CONTEXT=0` 关闭。
- **工具补全**：Reviewer 输出 `tool_calls` 后由安全网关执行白名单只读工具（`read_file`/`query_ast`/`search_code`/`run_rule`），工具结果继续包裹在 `<untrusted_data>` 中返回模型。
- **反思重试**：Reviewer 输出未通过 Schema 或 Verifier 校验时，`ReviewPipeline` 将丢弃原因/错误摘要作为 feedback 进入下一轮（默认最多 1 次重试）；界面在 `reviewer_batch` 摘要中把第 2 轮标记为“证据补全/反思重试”。
- **失败降级路径**：Planner 失败 → 启发式计划；Reviewer 批次失败/超预算/超调用上限 → 规则兜底（`used_fallback`）；LLM 限流/超时/截断 → 模型适配策略重试或扩容，仍失败则降级并在 `degrade_path`、`verifier`、`reporter` 与报告摘要中如实披露。

## 3. 反馈沉淀到回归集（不自动改规则）

- 新接口：`GET /ui/api/feedback/regression`（JSON 元数据）与 `?download=1`（JSONL 附件）；质量看板新增“导出反馈回归候选”按钮。
- 新 CLI：`repoguard feedback export-regression --db <sqlite> --actions false_positive,accepted --format jsonl|json --output <path>`。
- 导出内容仅包含已映射 finding 的反馈与元数据（规则、严重级别、文件路径、行号、fingerprint、证据片段、repo/PR、suggested_case_kind），**不包含源码全文/diff/密钥**。
- 建议映射：`false_positive` → `hard_negative_candidate`（规则负样本候选）；`accepted` → `positive_candidate`；`ignored` → `excluded`。
- 安全边界：所有导出均标记 `auto_rule_changes=false`、`requires_manual_curation=true`；不会自动禁用/降权规则、不会自动写入评测集，需人工筛选并补齐 diff/标签后再合入 `eval/`。
