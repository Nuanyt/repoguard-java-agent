# 规模与性能基准报告

- 生成时间：`2026-12-29T03:34:48Z`
- 环境：`Windows-11-10.0.26300-SP0` · Python `3.13.0` · CPU `16` 核
- 扫描限制：max_files `200` · max_file_bytes `512000` · max_total_lines `50000` · max_candidates `500`
- 说明：规则快扫（rules_fast）不调用 LLM，成本恒为 0；Agent 复核使用离线 stub 验证索引缓存优化前后耗时，不包含真实网络/模型耗时。

## 1. 规则快扫规模与耗时（3 次中位数）

| 仓库 | git HEAD | 发现/支持/跳过 | 跳过原因 | 总行数 | 候选/确认 | 发现数 | 耗时 P50 (ms) | Python 峰值 (MB) | 状态 |
|---|---|---:|---|---:|---:|---:|---:|---:|---|
| `sky-take-out` | `a2ba223de4` | 167/155/12 | generated×1、unsupported×11 | 8853 | 50/50 | 50 | 779.26 | 11.56 | completed |
| `spring-petclinic` | `3be767b4d6` | 134/50/84 | generated×1、unsupported×83 | 4324 | 3/3 | 3 | 468.79 | 6.14 | completed |

> 跳过原因口径：`unsupported` 表示当前仅检查 `.java` 与 MyBatis Mapper `.xml`（配置/脚本等跳过）；`generated` 表示构建/IDE 生成目录（如 `.idea`/`.vscode`/`target`）。

## 2. 索引缓存优化前后（Agent 复核离线 stub，同仓库同参数）

| 仓库 | 阶段 | 扫描耗时 (ms) | 索引耗时 (ms) | 重建/复用文件 | 缓存复用 | Python 峰值 (MB) | 降级状态 |
|---|---|---:|---:|---:|---|---:|---|
| `sky-take-out` | 优化前：无预建缓存（冷重建） | 5199.4 | 564.34 | 155/0 | 否 | 17.14 | degraded |
| `sky-take-out` | 优化后：复用索引任务缓存 | 5097.2 | 384.03 | 25/130 | 是 | 17.13 | degraded |
| `spring-petclinic` | 优化前：无预建缓存（冷重建） | 2492.51 | 214.85 | 50/0 | 否 | 9.59 | completed |
| `spring-petclinic` | 优化后：复用索引任务缓存 | 2309.85 | 122.03 | 0/50 | 是 | 9.36 | completed |

### 索引缓存优化汇总

- `sky-take-out`：索引构建 564.34 ms → 384.03 ms（节省 180.31 ms，32.0% 加速）；Agent 扫描整体 5199.4 ms → 5097.2 ms（节省 102.2 ms）。
- `spring-petclinic`：索引构建 214.85 ms → 122.03 ms（节省 92.82 ms，43.2% 加速）；Agent 扫描整体 2492.51 ms → 2309.85 ms（节省 182.66 ms）。

## 3. 文件上限与成本说明

- 文件上限：`ScanLimits.max_files=200`；超出上限后文件会以 `max_files` 原因跳过（本次基准两仓库均在 200 以内，未触发文件上限；此前的开源算法仓库 `TheAlgorithms/Java` 1711 个文件中仅前 200 个可检查，属于上限保护）。
- 成本：规则快扫与离线 stub Agent 不调用外部 LLM，`llm_calls=0` / `cost=0.00 CNY`；真实 LLM 成本取决于模型单价与候选批次（见 `docs/live-eval-v1.md`）。
- 内存：`Python 峰值`为 `tracemalloc` 记录的 Python 分配峰值（不包含 C 扩展/解释器固定开销），仅用于同机前后对比。
- 优化点：`index/repository.py` 的缓存键改为 LF 规范化文本哈希，解决 Windows CRLF 文件与 Linux/快照文本哈希不一致导致的 0 命中；`scan/scanner.py` 复制预建 `.repoguard/index/index.json` 到隔离临时缓存并在 `index.elapsed_ms` 时间线中披露。
- 复现：`python scripts/bench_scale.py --repo <sky-take-out> --repo .repoguard/bench/spring-petclinic`（开源仓库 `spring-projects/spring-petclinic` 可用 `git clone --depth 1` 获取）。
