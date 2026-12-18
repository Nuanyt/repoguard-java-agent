# RepoGuard BM25 检索对照记录（val）

- 数据集：`val`，dataset hash `sha256:a35ebe9100a847a0788d6b293d9c46276fcd99ee729e7177ed88c34c30f4ad11`
- 生成时间：2026-12-18T10:22:53Z
- 代码版本：`08bccd0+dirty`
- 检索器：BM25Plus (rank-bm25) + metadata path filter；chunk 切分 35 行 / overlap 8
- 查询来源：rule_id + tags + rule category + label evidence (candidate evidence proxy)
- 语料：head-side files reconstructed from each case diff into an isolated mini repo

## 结果汇总

- case：10（正样本 6 / 负样本 4），正样本标签 8
- top-k：k = 5

| 变体 | Recall@1 | Recall@3 | Recall@k | MRR |
|---|---:|---:|---:|---:|
| bm25_global | 0.8750 | 1.0000 | 1.0000 | 0.9375 |
| bm25_metadata_path | 0.8750 | 1.0000 | 1.0000 | 0.9375 |

## 向量检索决策

- 状态：`enabled=False`，`implemented=False`
- 决策：`disabled_pending_val_evaluation`
- 原因：vector retrieval is intentionally disabled in MVP: BM25 baseline must show a validation gain before adding an embedding backend

## 边界说明

- v0 val 为合成受控 diff；语料仅由 diff head 重构，没有完整真实仓库上下文。
- BM25 查询使用 label evidence 作为候选证据代理；Phase 3 将使用规则候选真实 evidence 复测。
- 向量检索未启用：尚未接入 embedding 后端，也没有证据表明相对 BM25 有检索或最终 F1 增益。

## 逐 case 明细

### v-pos-01（positive，chunks=4）

- `CC-001` `src/main/java/com/repoguard/shop/report/ReportExportService.java:10-10`：global rank=1，metadata-path rank=1

### v-pos-02（positive，chunks=3）

- `CC-001` `src/main/java/com/repoguard/shop/config/ImportExecutorConfig.java:15-20`：global rank=1，metadata-path rank=1

### v-pos-03（positive，chunks=5）

- `CC-002` `src/main/java/com/repoguard/shop/stock/StockDeductService.java:20-22`：global rank=1，metadata-path rank=1
- `CC-002` `src/main/java/com/repoguard/shop/stock/StockDeductService.java:28-30`：global rank=2，metadata-path rank=2

### v-pos-04（positive，chunks=4）

- `MQ-001` `src/main/java/com/repoguard/shop/mq/CouponConsumer.java:17-17`：global rank=1，metadata-path rank=1

### v-pos-05（positive，chunks=12）

- `SE-001` `src/main/java/com/repoguard/shop/order/vo/OrderVO.java:5-5`：global rank=1，metadata-path rank=1
- `SE-001` `src/main/java/com/repoguard/shop/order/vo/OrderVO.java:6-6`：global rank=1，metadata-path rank=1

### v-pos-06（positive，chunks=4）

- `CA-001` `src/main/java/com/repoguard/shop/product/ProductQueryService.java:37-39`：global rank=1，metadata-path rank=1

### v-neg-01（negative，chunks=8）

- 负样本无标签；仅参与语料构建。

### v-neg-02（negative，chunks=4）

- 负样本无标签；仅参与语料构建。

### v-neg-03（negative，chunks=3）

- 负样本无标签；仅参与语料构建。

### v-neg-04（negative，chunks=7）

- 负样本无标签；仅参与语料构建。
