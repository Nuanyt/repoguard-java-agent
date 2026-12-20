# RepoGuard 审查报告

## 元信息

| 字段 | 值 |
|---|---|
| run_id | rg-20261220-report-test |
| 仓库 | example/local-life-service |
| base_sha | `abc1234` |
| head_sha | `def5678` |
| 状态 | completed（正常完成） |
| 降级 | 否 |
| 模型 | openai-compatible / pinned-model-name（temperature=0） |
| Prompt hash | `sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` |
| 生成时间 | 2026-12-20T08:00:00Z |
| schema_version | `0.1` |

## 摘要

**发现 2 个问题，其中 1 个高优先级问题（1 个 HIGH、1 个 MEDIUM）**

| CRITICAL | HIGH | MEDIUM | LOW | 合计 |
|---:|---:|---:|---:|---:|
| 0 | 1 | 1 | 0 | 2 |

### Top 3 优先处理

1. TX-001 HIGH src/main/java/com/example/order/OrderServiceImpl.java:20-23 事务方法自调用导致 @Transactional 失效
2. CA-002 MEDIUM src/main/java/com/example/cache/CacheService.java:42-44 缓存更新缺少过期时间

## 运行指标

| 指标 | 值 |
|---|---:|
| latency_ms | 18420 |
| candidates | 7 |
| dropped_by_verifier | 1 |
| llm_calls | 4 |
| token_in | 9320 |
| token_out | 740 |
| cost_cny | 0.086 |
| schema_failures | 0 |

## 审查发现

### 1. [HIGH] 事务方法自调用导致 @Transactional 失效

- 规则: `TX-001`（transaction）
- 位置: `src/main/java/com/example/order/OrderServiceImpl.java:20-23`
- 级别: HIGH
- 置信度: 0.9
- 来源: rule+llm
- 状态: open
- 证据: TX-001 证据说明 at src/main/java/com/example/order/OrderServiceImpl.java:20-23
- 证据引用:
  - `src/main/java/com/example/order/OrderServiceImpl.java:20-20`: `this.createOrder(request);`
- 建议: 拆分到独立 Spring Bean 并通过代理调用，补充回归测试。

### 2. [MEDIUM] 缓存更新缺少过期时间

- 规则: `CA-002`（cache）
- 位置: `src/main/java/com/example/cache/CacheService.java:42-44`
- 级别: MEDIUM
- 置信度: 0.72
- 来源: llm
- 状态: open
- 证据: 缓存写入后未设置 TTL，可能长期驻留。
- 证据引用:
  - `src/main/java/com/example/cache/CacheService.java:42-42`: `this.createOrder(request);`
- 建议: 拆分到独立 Spring Bean 并通过代理调用，补充回归测试。

---

本报告由 RepoGuard Reporter 基于确定性模板生成；finding 均经 Evidence Verifier 校验。
