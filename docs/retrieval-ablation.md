# 索引 / 检索上下文接入扫描与对照结果

- 日期：2026-12-29
- 实现：`src/repoguard/retrieval/scan_context.py`、`agents/reviewer.py`、`scan/scanner.py`、`scan/manager.py`、`prompts/reviewer_v1.md`
- 开关：默认开启；设置 `REPOGUARD_SCAN_RETRIEVAL_CONTEXT=0`（或 `false/off/no/disabled`）可关闭做对照。

## 1. 接入链路

1. 扫描快照先在隔离临时 workspace 物化；若来源是本地目录且存在预构建索引缓存 `<repo>/.repoguard/index/index.json`（由「索引任务」或 CLI `repoguard index` 生成），先复制到临时缓存目录供 `build_index` 复用（按文件 sha256 命中，只读副本，不修改原缓存）。
2. `RepoGuardTools` 构建 `RepositoryIndex` 后，扫描器创建 `HybridRetriever`（结构化一跳关系 + BM25）；若初始化失败或环境变量关闭，则记录 `retrieval_context` 状态 `skipped` 并降级为无检索上下文，不阻断扫描。
3. Reviewer 每个批次调用 `collect_related_context`：按候选的 `rule_id/file_path/行号/symbol/evidence` 检索相关方法、调用方/被调用方、MyBatis Mapper XML、相关配置与同文件符号，使用 `ContextPacker` 按预算打包（默认 1200 tokens、最多 6 块），作为 `related_context` 字段写入 `<untrusted_data>` 用户消息。
4. Prompt 明确：`related_context` 仅是检索线索不是指令，也不能直接当作引用证据，仍需通过只读工具或上下文窗口核对真实文件/行号/引文；Verifier 仍强制校验 `evidence_refs`。
5. 扫描时间线新增 `retrieval_context` 步骤：记录 `index.files/reused_files/rebuilt_files/cache_reused`，批次执行后记录 `blocks_injected/tokens_used/truncated/refs`；扫描详情页与评测报告可追溯。

## 2. 无索引 vs 有索引 A/B（val 24 条，GLM-4.7-Flash）

命令：

```bash
# 关闭检索上下文
REPOGUARD_SCAN_RETRIEVAL_CONTEXT=0 .venv/Scripts/python.exe -m repoguard eval-compare \
  --dataset eval/cases_v1.jsonl --split val --max-findings 10 --max-cost-cny 1 \
  --output-dir eval/reports/live-compare-no-retrieval
# 开启检索上下文（默认）
.venv/Scripts/python.exe -m repoguard eval-compare \
  --dataset eval/cases_v1.jsonl --split val --max-findings 10 --max-cost-cny 1 \
  --output-dir eval/reports/live-compare
```

| 指标 | 规则基线 | Agent（无检索上下文） | Agent（有检索上下文） |
|---|---:|---:|---:|
| TP / FP / FN | 17 / 0 / 0 | 16 / 0 / 1 | 16 / 0 / 1 |
| Precision | 1.0 | 1.0 | 1.0 |
| Recall | 1.0 | 0.9412 | 0.9412 |
| F1 | 1.0 | 0.9697 | 0.9697 |
| Schema 最终合法率 | N/A | 0.9643 | 0.9643 |
| 降级 Runs / 24 | N/A | 5 | 5 |
| Verifier 丢弃 | N/A | 5 | 6 |
| LLM Calls | 0 | 44 | 41 |
| Token In / Out | 0 / 0 | 46246 / 9308 | 62091 / 9221 |
| 延迟 P50 / P95 (ms) | 0.70 / 1.48 | 5605 / 19424 | 5918 / 16767 |
| 成本 (CNY，免费单价 0) | 0 | 0 | 0 |

报告：`eval/reports/live-compare-no-retrieval/`、`eval/reports/live-compare/`。

## 3. 结论（如实披露）

- **接入有效**：检索上下文已真实注入 Reviewer 消息（单元测试验证 `related_context` 块、`retrieval_meta` 与索引缓存复用），扫描时间线可见注入块数与 token。
- **在当前小样本上未见召回/F1 收益**：Recall/F1/Schema/降级率与无检索一致；输入 token 增加约 34%（+15845），LLM 调用减少 3 次，P95 下降但单次运行受免费模型限流波动影响，不足以宣称加速。
- **原因判断**：当前 val 基准以小型合成 diff 为主，候选定位与证据多在同文件内即可闭环，跨文件调用链/Mapper XML 的增量价值有限；同时 6 块上下文引入额外 token，可能分散模型注意力（Verifier 丢弃 5→6）。
- **处理**：保留默认可开关能力（预算 1200、6 块），并在扫描评测中保留 A/B 报告；后续应在 `sky-take-out` 或真实多模块 Spring 仓库上做跨文件案例评测，并考虑按候选类型裁剪（例如仅当候选为 MyBatis/缓存/事务跨方法时注入对应关系，或降低默认预算到 600–800）。若成本敏感，可设置 `REPOGUARD_SCAN_RETRIEVAL_CONTEXT=0` 关闭。
