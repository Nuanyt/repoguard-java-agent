# RepoGuard Agent 分阶段开发文档

> 版本：v1.0（综合版）  
> 日期：2026-12-18  
> 适用对象：Java 后端基础较完整、正在补 Agent 工程能力的本科求职者（单人开发 + AI 辅助）  
> 项目仓库：[Nuanyt/repoguard-java-agent](https://github.com/Nuanyt/repoguard-java-agent)  
> 主要依据：[实现指南 v0.1](C:/Users/zhangsy/Desktop/repoguard-agent-implementation-plan.md)、仓库 README 与 Issue #1–#5、`C:/Users/zhangsy/Desktop/参考` 下 6 个参考项目的本地源码核对结果

---

## 0. 结论摘要

**做什么**：RepoGuard 是一个面向 Java / Spring Boot 仓库的 PR 代码审查 Agent，只聚焦通用工具覆盖不足的“业务语义缺陷”：事务失效、MyBatis N+1、`${}` 注入、Long 精度丢失、缓存一致性、MQ 幂等、分布式锁误用、线程池风险、并发超卖等。

**怎么做**：`diff → 规则预筛 → AST 索引与上下文检索 → Planner 规划 → Reviewer 有界工具调用验证 → 确定性证据校验 → Reporter 汇总 → 结构化报告 → 评测回归`。核心不是“让多个 Agent 聊天”，而是用确定性工程约束 LLM：**证据必须可定位、校验不过就丢弃、失败就降级、所有效果由自建评测集度量**。

**路线**：

| 阶段 | 周期 | 目标 | 发布物 |
|---|---|---|---|
| Phase 0 | W1 前两天（约 8h） | 冻结规则、评测口径、Schema；完成框架 spike 与版本锁定 | `docs/rules.md`、`docs/eval-rubric.md`、`schemas/`、选仓清单 |
| Phase 1 | W1–W2（约 28h） | diff 解析、评测底座、50 条样本、12 条规则与纯规则基线 | 可复现的规则基线与评测报告 v0 |
| Phase 2 | W3（约 22h） | AST 索引、轻量调用关系、检索与上下文打包、MCP 只读工具 | 索引/检索/MCP 模块与测试 |
| Phase 3 | W4（约 26h） | Planner / Reviewer / Reporter、证据校验、失败降级、端到端评测 | Agent 流水线、`report.json` / `report.md`、评测结果 |
| Phase 4 | W5（约 16h + 4h 缓冲） | CLI、FastAPI、SQLite、Docker、文档与演示，MVP 冻结 | `v0.1.0`、5 分钟 demo、MVP 评测报告 |
| Phase 5 | W6–W8（约 50h） | GitHub App / Webhook、持久化任务、幂等与评论、120 条评测 | `v0.2.0`、V1 评测报告 |
| Phase 6 | W8+ | 简历、面试表达、博客与演示材料 | 简历条目、3–5 篇短文、演示视频 |

**MVP 验收目标（来自实现指南，属于待实测目标，不是已取得的结果）**：严重问题召回 ≥80%、整体 F1 ≥0.65、误报占比 ≤20%、P95 ≤60s、单 PR 成本 ≤¥0.5、Schema 最终合法率 ≥98%、小样本人工采纳率 ≥50%。  
**V1 验收目标**：严重问题召回 ≥85%、F1 ≥0.70、误报占比 ≤15%、P95 ≤30s、单 PR 成本 ≤¥0.2、Schema 最终合法率 ≥99%、人工采纳率 ≥60%。

**时间说明**：实现指南写的是“MVP 4 周”，本文改成 **4 个核心开发周 + 1 个冻结缓冲周**（W5），并把 V1 安排在 W6–W8。对每天 2–3 小时、周末 4–5 小时的单人节奏，缓冲周用于吸收评测样本、框架 API 变化和课程/考试冲突，避免靠砍掉评测来赶进度。

---

## 1. 项目定义与范围

### 1.1 一句话定位

> 给 Java / Spring Boot 仓库用的“业务语义型 PR 审查 Agent”：候选用规则找，上下文用 AST 和检索补，结论由带工具的 LLM 验证，并用确定性校验器保证每条意见都有真实文件、行号和代码证据。

### 1.2 为什么这个项目适合你的背景

- 你做过苍穹外卖、黑马点评并合并为生活服务项目，熟悉事务、缓存三防、分布式锁、MQ、秒杀与幂等。这些正好是 RepoGuard 的规则来源，**规则不是网上抄的 checklist，而是你踩过、写过的 Java 业务场景**。
- 你已经有两个后端项目，缺的不是第三个 CRUD，而是一个能证明“会把 LLM 做成可评测系统”的作品。RepoGuard 用 Python 做 Agent 工程，用 Java 领域知识做壁垒，形成“后端项目 + Agent 项目”的组合。
- 目标岗位是后端或 Agent 工程师，因此项目要同时体现两类能力：Agent 侧（工具调用、上下文工程、评测、成本控制）和后端侧（API、异步任务、幂等、Webhook 安全、存储、容器化）。

### 1.3 相对实现指南 v0.1 的关键修订

本文保留指南的方向和验收线，但修正了几处会直接影响落地的问题：

1. **版本与许可证风险前置**：2026-12-18 核对时，本机安装的 `hello-agents` 是 `0.1.1`（CC-BY-NC-SA-4.0），PyPI 最新为 `1.0.1`（要求 Python ≥3.12,<3.14，API 与教程版本不同）。因此 W1 必须做 spike 并锁定版本，Reviewer 不直接绑死某个框架 API，而是经过 `LLMBackend` / `ToolGateway` 适配层。
2. **拆掉 Phase 1 与 Phase 2 的循环依赖**：规则检测需要 AST，但完整索引在 Phase 2。Phase 1 先实现一个最小 `java_ast.py`（解析 + 行号 + 注解/调用查询），Phase 2 再扩展成带元数据、缓存和调用关系的索引。
3. **重新定义评测单位与正样本构造**：一条 `case` 不是“一个 PR”，而是“一个可独立评审的 diff 单元”。真实 bug-fix commit 的 diff 是修复后的代码，直接当正样本会让模型“审已修好的代码”，必须使用反向应用补丁或明确的引入缺陷提交，详见第 8 节。
4. **Reviewer 从“逐候选调用”改为“按文件分批 + 有界工具循环”**：每批最多 5 个候选、每轮最多 4 次工具调用、最多 2 轮、每次读文件最多 120 行；Reporter 默认模板化。这样既保留 Agent 的工具调用能力，又避免 N+1 成本和长尾延迟。
5. **增加确定性的 Evidence Verifier**：不再只靠 Prompt 要求“不要编造行号”，而是要求 Reviewer 输出结构化的 `evidence_refs`（文件、行区间、原文引用），由代码逐条核对文件存在、位置落在 diff 变更行或上下文窗口、引用文本在真实文件中存在。校验失败重试 1 次，仍失败则丢弃或降级为规则报告，并显式标记 `degraded`。
6. **V1 补齐幂等与发布安全**：参考项目普遍缺少 Webhook 幂等、评论去重和“HEAD 已变化”防护；本文把 SQLite 持久化任务队列、`delivery_id` / `head_sha` 幂等键、发布前 HEAD 复核、已验证反馈入口写入 V1 设计。
7. **明确不做什么**：MVP 不引入 Postgres/pgvector、不做 Dashboard、不做自动修复、不做自由对话式多 Agent；V1 反馈只记录不自动禁用规则。避免把简历项目做成运维负担。

### 1.4 非目标（全阶段明确不做）

- 不替代 SonarQube / CodeQL / SpotBugs，不做通用安全规则库；
- 不做多语言，只做 Java / Spring Boot；
- 不自动改代码、自动合并、自动修复 PR；
- 不做 IDE 插件、不做模型训练/微调；
- 不执行仓库代码、不安装仓库依赖（V1 也不执行测试）；
- 不做多租户、计费、Kubernetes 大平台；
- 不做“通用 PR 摘要聊天机器人”。

### 1.5 目标用户与使用场景

| 用户 | 需求 | RepoGuard 提供什么 |
|---|---|---|
| Java 后端开发 | push/PR 前快速发现高风险业务语义问题 | 本地 `repoguard review`，返回带行号和修复建议的 Markdown/JSON |
| Reviewer / Tech Lead | 先看最值得关注的问题，而不是几百条风格告警 | Top 3 摘要 + 最多 3 条行内评论 |
| 项目维护者 | 改规则或 Prompt 后确认效果没退化 | `repoguard eval` 固定评测集与报告 |
| 你自己（求职） | 能演示、能讲清取舍、有真实指标的 Agent 作品 | CLI + API + GitHub 集成 + 评测报告 + 架构文档 |

---

## 2. 参考项目拆解：借什么、避什么

以下结论来自对 6 个参考项目本地源码、README、测试与许可证文件的核对，已区分“README 宣称”和“代码实际实现”。

| 参考项目 | 许可证（根目录核对） | 实际实现（关键事实） | 直接借鉴 | 明确不照搬 |
|---|---|---|---|---|
| `realleaves/CodeReviewAgent` | 无 LICENSE 文件，默认不可复制 | Python CLI + HelloAgents 0.2.9 顺序角色；有行号越界丢弃、预算账本、熔断、证据准入 gate；用 BugsInPy 做成对实验并如实记录低检出与无增益实验 | 证据门控、调用/字符预算账本、预注册评测与“失败也报告”的诚实态度 | 不复制代码；不照搬 Docker 复现链路、多策略枚举和超大 demo 归档 |
| `tirth8205/code-review-graph` | MIT | tree-sitter 多语言 → SQLite 图；FastMCP 暴露 30 个工具；FTS5 BM25 + 向量 RRF；有 Java Spring DI/AOP 解析、风险分、响应 `total/truncated/confidence` 与每工具 token 预算测试 | 把图/检索定位为“证据提供层”；有界响应契约；风险分与缺失说明；token 预算测试 | 不照搬 30 工具、多平台安装器、VS Code 扩展；不搞“同图生成 ground truth”的循环论证评测 |
| `BibinFrancisK/ai-code-review-agent` | MIT | Spring Boot + LangChain4j，真实可运行 Webhook 服务；过滤器中读原始字节做 HMAC、请求体可重放、429 限流；给行加 `[N]` 前缀让模型直接返回新文件行号；行内评论失败降级为摘要 | Webhook 原始请求体校验、常量时间比较、行号前缀、发布失败降级 | 不照搬 Java 服务实现；它缺少幂等、评论去重和并发上限，这些必须补上 |
| `enen323/AI-Code-Review-Assistant` | 无 LICENSE 文件（README 声称 MIT），不可复制 | 4 个 Spring AI `@Component` 并行调用；但 SpotBugs/Checkstyle/ArchUnit 工具是正则模拟、未真正执行；`isValidResult` 末尾无条件 `return true`；反馈接口不验签 | Agent 接口化、并行编排、按文件+行+类别去重、失败隔离的思路 | 不复制代码；不让正则冒充静态分析；不保留失效的防幻觉校验；不写无鉴权反馈接口 |
| `anthropics/claude-code-security-review` | MIT | Claude Code headless + Prompt；正则硬排除 + 逐条 LLM 复核；输出 finding 契约；评论脚本只校验文件在 diff 中，不校验行是否改动行 | 输出契约与 CI 退出码设计；分层过滤（但不照搬逐条 LLM 复核的高成本）；changed-line 清单 | 不照搬关键词硬排除（易误杀/绕过）；不把 Prompt 当安全边界；不放开工具权限 |
| `ceilf6/repo-guard` | 无 LICENSE 文件（README 声称 MIT），不可复制 | JS Action + 外部 skills + 多引擎串行降级；有 V2/V1 输出契约与归一化、发布前复核 HEAD、100KB diff 预算、只读工具白名单与脱敏；`eval:quality` 只有 5 个 fixture 断言，无真值标注 | 契约归一化、发布前 HEAD 复核防过期结论、上下文预算、安全参数清单 | 不复制代码；不虚称“多引擎/多 Agent”；不把“跑了几个 fixture”当准确率评测 |

**对 RepoGuard 的六条直接结论**：

1. **靠“证据 + 评测”立住，而不是靠角色数量**。参考项目中做得最扎实的部分都是行号校验、预算控制、契约与失败披露；做得最虚的是“多 Agent 并行调用同一模型”。
2. **规则只产出候选，不直接当结论**。候选进入 Reviewer 验证；证据不足必须允许弃权（输出空列表），而不是硬凑问题。
3. **不要伪造能力**。不声称调用了 SpotBugs/Checkstyle；不用正则冒充 AST 调用关系；MCP 工具“存在”必须能被客户端测试实际调用。
4. **Webhook 安全与幂等是后端亮点**：原始请求体 HMAC + 常量时间比较、事件/仓库白名单、202 异步、持久化队列、delivery/head SHA 幂等、发布前 HEAD 复核、评论 marker 去重。
5. **评测口径必须写死**：匹配规则、测试集隔离、反向应用构造正样本、重复运行与方差、所有结果留档；不把“测试集跑了 3 次挑最好的一次”写进简历。
6. **许可证要干净**：无 LICENSE 的三个项目只借鉴设计，不复制代码与长段文档；MIT 项目如复用代码需保留版权与许可声明；HelloAgents 为 CC-BY-NC-SA-4.0，见 3.2 节的处理。

---

## 3. 技术选型与关键架构决策

### 3.1 技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.12 或 3.13 | 本机为 3.13.0；HelloAgents 1.0.1 要求 ≥3.12,<3.14。CI 与本地固定同一小版本 |
| Agent 框架 | HelloAgents（W1 spike 后锁定精确版本）+ 自研有界编排 | HelloAgents 只承担 Agent/工具循环适配，编排、校验、降级由项目代码控制 |
| 模型 | OpenAI-compatible API（DeepSeek / Qwen 等） | 固定模型名与 `temperature=0`，记录模型版本、prompt hash、token 与费用；价格表配置化，不写死 |
| 服务 | FastAPI + Uvicorn | 请求/响应 Pydantic 模型，`/health`、`/review`、`/review/{id}` |
| CLI | Typer（或 argparse） | `review` / `eval` / `index` / `serve` / `mcp` |
| 解析 | tree-sitter + tree-sitter-java | 类/方法/注解/调用/SQL 字符串抽取；Java 8/17/21 语法兼容 |
| 检索 | BM25（`rank_bm25` 或 SQLite FTS5）+ 结构化扩展（同文件/调用/配置）+ 可选向量 | MVP 默认 BM25 + 结构化；向量作为可插拔增强，必须用 val 证明有增益再保留 |
| 工具协议 | 官方 Python MCP SDK | 5 个只读工具；服务与 Agent 通过 `ToolGateway` 解耦，支持 MCP 与进程内两种后端 |
| 存储 | SQLite（WAL） | `review_runs`、`findings`、`feedback`、V1 增加 `jobs`；不引入 ORM，使用 SQL 文件 + repository 层 |
| 测试 | pytest + pytest-asyncio + pytest-cov + respx/httpx mock | 核心模块覆盖 ≥70%；单测不访问网络；live LLM 测试显式标记并限额 |
| 配置 | pydantic-settings + `.env` | 密钥只从环境变量读；`.env.example` 不含真实值 |
| 容器/CI | Docker + GitHub Actions | 非 root 运行、健康检查；CI 跑确定性检查与规则评测，完整 LLM 评测单独手动/定时触发 |

### 3.2 HelloAgents 版本与许可证（必须先在 W1 处理）

核对事实（2026-12-18）：

- 本机已安装 `hello-agents 0.1.1`，导出 `SimpleAgent`、`HelloAgentsLLM`、`ToolRegistry`、`ReActAgent`、`PlanAndSolveAgent` 等，`Requires-Python >=3.10`，包元数据 License 为 `CC-BY-NC-SA-4.0`。
- PyPI 最新为 `1.0.1`，仓库 `pyproject.toml` 声明 `requires-python = ">=3.12,<3.14"`、`license = "CC-BY-NC-SA-4.0"`，导出包含 `SimpleAgent`、`HelloAgentsLLM`、`ToolRegistry`、`Config` 等，并带 MCP 可选依赖；其 README 明确区分“学习版本（learn_version）”和当前 1.0.x 版本。
- 两个版本的 API 与示例并不相同，不能把教程片段和 1.0.1 文档混用。

处理方式：

1. W1 Day 2 用 2–3 小时做 spike：在独立虚拟环境安装候选版本，验证三件事——① 用 OpenAI-compatible 配置完成一次结构化输出；② 注册一个只读工具并完成一次工具调用；③ 如果选 MCP 模式，能连上本仓库 MCP server 并调用 `read_file`。记录实际 import 与最小示例到 `docs/adr/0002-helloagents-adapter.md`。
2. 锁定精确版本（例如 `hello-agents==x.y.z`），并封装 `LLMBackend`（`complete` / `structured` / `tool_loop`）和 `ToolGateway`。项目核心模块（ingest/index/rules/retrieval/verifier/eval）不 import HelloAgents。
3. **许可证处理**：HelloAgents 是 CC-BY-NC-SA-4.0，不是 MIT/Apache。作为个人非商业求职作品使用依赖时，保留署名与许可说明，不把其源码复制进 RepoGuard 的 MIT 代码；在 `README` 与 `THIRD_PARTY_NOTICES` 中写明依赖及许可证，Adapter 目录隔离。若你希望项目整体保持宽松许可可再分发，保留“原生 OpenAI-compatible function calling 有界循环”的备用适配实现，HelloAgents 作为可选后端。具体合规问题请以许可证原文为准。
4. 若 spike 发现 HelloAgents 的工具调用/MCP 适配阻塞，不要在框架上死磕：Reviewer 的核心是“有界工具循环 + 证据校验”，可用 OpenAI-compatible SDK 直接实现同一循环并把 HelloAgents 适配保留为可插拔选项；文档中如实写明最终运行模式。

### 3.3 关键架构决策（ADR 摘要）

| 编号 | 决策 | 理由 | 何时复核 |
|---|---|---|---|
| ADR-001 | 只做 Java / Spring Boot 业务语义缺陷 | 领域差异化 + 你懂这些坑 + 规则可验证 | V1 结束后再考虑扩展 |
| ADR-002 | 编排是确定性 DAG，Reviewer 是有界工具调用 Agent，Reporter 默认模板 | 自由对话式多 Agent 成本高、不可测；角色分工已经足够 | 若 eval 证明 Planner 无增益，可把 Planner 降级为启发式 |
| ADR-003 | Reader 是确定性检索模块，不是 LLM | 降成本、降幻觉、可单测 | 不改变 |
| ADR-004 | 证据结构化 + 确定性校验，失败关闭（丢弃） | 避免“模型自报已核验”的假可信 | 不改变 |
| ADR-005 | MVP 不执行仓库代码，不做自动修复 | 安全边界清晰；执行代码应放独立沙箱项目 | V2 另立项 |
| ADR-006 | MVP 先 BM25 + 结构化扩展，向量检索后置 | 代码库规模小，向量收益需要用 val 证明；少一个依赖少一类故障 | Phase 2 用 val 对比后决定（已完成：val BM25 基线 Recall@3/5=1.0；当前阶段按决策后置，不实现 embedding，状态已完成） |
| ADR-007 | SQLite 持久化任务队列（V1），不引入 Redis/RabbitMQ/Celery | 单实例、低流量、易部署；事务 + 唯一键足够 | 多 worker/多实例时再迁移 Postgres/队列 |
| ADR-008 | 反馈只记录，不自动禁用规则 | 小样本自动调权容易把正确规则关掉，也难解释 | 样本量 >200 后再考虑人工审核后调整 |

---

## 4. 系统架构与 Agent 设计

### 4.1 架构图

```mermaid
flowchart TD
    subgraph Entry["入口层"]
        CLI[CLI: review / eval / index]
        API[FastAPI: /review /review/id /health]
        WH[GitHub Webhook (V1)]
    end

    WH --> JOB[(SQLite jobs 队列表)]
    JOB --> WORKER[Worker 领取任务]
    CLI --> INGEST
    API --> INGEST
    WORKER --> INGEST

    INGEST[Ingest<br/>diff 解析 / 安全限制 / 脱敏] --> CTX[上下文构建]
    CTX --> IDX[AST 索引<br/>类/方法/注解/调用/SQL 引用]
    CTX --> RULE[规则引擎<br/>12 条确定性规则]
    CTX --> RET[检索<br/>BM25 + 结构化扩展 + 可选向量]
    RULE --> CAND[候选集 Candidates]
    IDX --> RET
    RET --> PACK[Context Packer<br/>token 预算 + 引用位置]

    CAND --> PLAN[Planner (LLM, 小预算)<br/>分批 / 优先级 / 验证问题]
    PACK --> PLAN
    PLAN --> REV[Reviewer (LLM + 工具)<br/>最多 2 轮 / 4 次工具调用]
    PLAN -. 失败 .-> FALLBACK[降级路径]
    TOOLS[MCP 只读工具<br/>read_file / query_ast / search_code / run_rule / git_diff] <--> REV
    IDX --> TOOLS
    REV --> VER[确定性 Verifier<br/>Schema / 路径 / 变更行 / 引用原文 / 置信度]
    VER -->|通过| REP[Reporter<br/>去重 / 排序 / Top3 / 模板摘要]
    VER -->|不通过| RETRY[重试 1 次]
    RETRY -->|仍失败| FALLBACK
    FALLBACK --> REP
    REP --> OUT[report.json + report.md]
    OUT --> DB[(SQLite review_runs / findings / feedback)]
    OUT --> PUB[评论发布 (V1)<br/>摘要 + ≤3 条行内评论]
    EVAL[Eval Harness<br/>固定数据集 / 匹配器 / 指标] --> OUT
```

### 4.2 角色分工与边界

| 角色 | 是否 LLM | 输入 | 输出 | 硬约束 |
|---|---|---|---|---|
| Ingest / Context Builder | 否 | diff、仓库快照 | 变更文件、hunk、候选、上下文包、引用来源 | 只读；不执行仓库代码；路径白名单；大小上限 |
| Rule Engine | 否 | 变更文件 + 最小 AST | `Candidate[]`（规则 ID、文件、行范围、线索） | 只产出候选，不直接作为最终结论；每条规则必须有正反例测试 |
| Retriever / Reader | 否 | 候选、AST 索引、仓库 | 相关代码块 + `path:line` 引用 + token 预算 | 确定性、可缓存、可单测；不使用 LLM |
| Planner | 是（可选小模型） | 变更摘要、候选分布、预算 | 审查计划：候选分批、优先级、上下文预算、每组验证问题 | 不直接下结论；不改规则集；输出必须通过 Schema；失败用启发式计划 |
| Reviewer | 是（核心） | 一批候选 + diff + 上下文包 | `ReviewerOutput`：findings（可空）及证据引用 | 只能通过白名单工具取上下文；最多 2 轮、每批最多 4 次工具调用；证据不足必须弃权输出空列表 |
| Evidence Verifier | 否 | Reviewer 输出、diff、文件快照 | 通过/拒绝/拒绝原因 | 文件必须在允许集合；主位置必须落在变更行；引用原文必须真实存在；置信度低于阈值丢弃 |
| Reporter | 否（默认模板；可选 LLM 摘要） | 已验证 findings、运行元数据 | `report.json` + `report.md` | 只能基于已验证 findings；不新增问题；去重、排序、Top 3；降级时显式标注 |

**关于“多 Agent”的如实表述**：这是一个**受控多角色 Agent 流水线**——Planner 与 Reviewer 是 LLM 角色（可通过不同模型/提示词区分），Reporter 默认是确定性模板，Reader 是确定性检索。它不追求自主对话式协作，换来的是可控成本、可测试性和可解释性。面试时主动说明这个取舍，比硬说“4 个 Agent 自主协作”可信得多。

### 4.3 端到端数据流

1. CLI / `POST /review` / Webhook 收到 diff（Webhook 先验签并入队，Worker 再拉取 PR diff）。
2. Ingest 解析 `ChangedFile[]`、hunk、新增/删除/上下文行；限制文件数（默认 ≤300）、diff 大小（默认 ≤100KB 送入模型；超过截断或拒绝并说明）；跳过二进制、生成代码、锁文件等。
3. Context Builder 对变更文件及相关文件建立 AST 索引：类、方法、注解、调用、MyBatis XML statement、SQL 字符串、配置键。
4. Rule Engine 跑选定的 12 条规则，产出候选（同一位置重复候选合并）。
5. Retriever 为候选补充上下文：同方法、同文件相关方法、调用方/被调方（索引内一跳）、Mapper XML、`application.yml` 中的相关配置。按 token 预算打包并保留所有引用坐标。
6. Planner 把候选按文件分组（每组最多 5 个候选、最多 6 组），给每组生成简短的验证问题与上下文预算；异常则使用按严重级别排序的默认计划。
7. Reviewer 逐组验证：需要更多上下文时调用 MCP 只读工具；不需要则直接给结论；证据不足输出空。
8. Evidence Verifier 逐条校验 Schema、路径、行号、变更行归属、引用原文与置信度；失败输出重试 1 次；仍失败则丢弃并记录原因；若整批/整次失败，进入规则降级报告并标记 `degraded=true`。
9. Reporter 去重、按严重级别与置信度排序，输出完整报告（默认最多 10 条）与 Top 3；写入 SQLite。
10. 评测 Harness 使用同一流水线在固定数据集上运行，按匹配器计算指标并生成报告；V1 在发布评论前再次确认 PR 的 HEAD 未变化。

### 4.4 关键 LLM 预算与降级参数（初始值，按评测调整）

| 参数 | 初始值 | 作用 |
|---|---|---|
| 每次运行的候选上限 | 20 | 控制成本与延迟；超出部分只计数不送审，并在报告 `truncated` 中说明 |
| 每个 Reviewer 批次候选数 | ≤5（按文件分组） | 降低调用次数，保留文件内上下文 |
| Reviewer 批次数 | ≤6 | 上限内的交叉文件预算 |
| 工具轮数 / 每批调用数 | 2 轮 / 4 次 | 防止工具循环失控 |
| 单次 `read_file` | ≤120 行且 ≤12KB | 参考 CodeReviewAgent 的预算做法，避免上下文爆炸 |
| 单组上下文预算 | 默认 4k–6k tokens | 由 tokenizer 实际计数；超出则按优先级截断并记录 `truncated` |
| 每批 LLM 调用（含重试） | ≤3 | 初次 + Schema 重试 1 次 + 工具轮内的必要调用；总调用数按运行单独封顶 |
| 输出长度 | 每批 ≤1.5k tokens | 控制费用与截断风险 |
| 置信度阈值 | 默认 0.65；行内评论阈值 0.80 | 阈值必须在 val 上调，不在 test 上调 |
| 重试策略 | 网络/429/5xx 指数退避最多 1 次；Schema 失败重试 1 次 | 不无限重试；记录每次请求 |
| 单次运行成本硬上限 | 配置项，例如 ¥0.5（MVP 目标线） | 达到上限停止后续批次，剩余候选标记未审，报告 `degraded` |

---

## 5. 12 条规则规格与上下文工程

### 5.1 规则设计原则

- 每条规则实现 `detect(context) -> list[Candidate]`，纯函数、无 LLM、无网络，输入为文件内容、AST 与 diff 行信息。
- 规则输出的是**候选**，必须给出规则 ID、文件、主位置行范围、符号（类/方法）、线索说明；不能直接写入最终报告。
- 每条规则至少 3 个正例 + 3 个反例测试，反例必须包含“看起来像但实际安全”的 hard negative。
- 规则找不到候选时，不允许 LLM 凭 diff “自由发挥”出该规则的问题（Reviewer 只验证候选；如未来要做无候选扫描，另立规则与预算）。

### 5.2 规则卡片

| Rule ID | 默认级别 | 候选信号（确定性） | 反向验证 / 不报条件（由 Reviewer + 规则守卫共同确认） | 最小证据要求 |
|---|---|---|---|---|
| `TX-001` | HIGH | 同一个类中，带 `@Transactional` 的方法调用本类另一个带 `@Transactional` 的方法（`this.m()` 或未限定调用）；`private`/`final` 方法带 `@Transactional` | 调用经过注入的 self 代理或 `ApplicationContext.getBean`；项目确认启用 AspectJ 织入；被调方法没有事务注解；调用的是父类/其他 Bean 方法 | 调用行；被调方法声明与注解行；如存在，给出代理/AOP 配置证据 |
| `TX-002` | HIGH | `@Transactional` 未显式声明 `rollbackFor`，且方法签名 `throws` 受检异常或方法体捕获后重抛受检异常 | 没有受检异常抛出路径；全局 `rollback-for` 已配置；存在 `noRollbackFor` 明确语义；异常被吞掉但业务明确不回滚 | 注解行；`throws`/`catch`/重抛行；全局事务配置（若检索到） |
| `MB-001` | HIGH | 循环、`forEach`、Stream 遍历中调用 Mapper/DAO 的查询方法（`select*`、`getById`、`list*`）；MyBatis XML 的 `<collection select="...">` 嵌套查询 | 循环内调用是本地 Map/List/缓存；循环前已批量查询并在内存组装；循环集合大小是固定常量且不含 DB 调用；已用 `IN` 批量查询 | 循环行；循环内 DB 调用行；Mapper 方法被调用的符号信息 |
| `MB-002` | CRITICAL | MyBatis XML 或注解 SQL 中出现 `${...}` 替换，尤其位于 `ORDER BY`、表名、列名、动态条件 | 替换值是常量、枚举白名单或服务端生成，不来自用户输入；不是 SQL 语义位置；确认走的是 `#{}` 预编译 | `${}` 所在 SQL 行；参数来源（变量赋值/方法入参）证据 |
| `CA-001` | MEDIUM | cache-aside 查询：缓存未命中后查 DB，未见空值缓存、短 TTL 空值或布隆过滤器 | 已缓存 null/哨兵值；已设置短 TTL 空值；有参数校验或布隆过滤器；不是按 key 单点查询；缓存层已做统一保护 | 缓存 miss 分支；DB 查询与回填/空值处理行 |
| `CA-002` | MEDIUM | 缓存 miss 后直接重建并写回缓存，重建路径无互斥锁、无逻辑过期、无 singleflight；热点 key 场景 | 有分布式锁/本地锁/逻辑过期/单飞封装；数据量固定且非热点；没有回填缓存；缓存永远不失效 | miss→DB→写缓存 的调用序列；锁/逻辑过期是否存在的证据 |
| `CA-003` | HIGH | 更新数据库后未见删除/更新对应缓存；或先写缓存后写 DB 且无事务后置回调/延迟双删 | 存在 `@CacheEvict`/`@CachePut`/CacheManager 调用；事务提交后事件删除；该缓存本来不存这条数据；有延迟双删与重试机制 | DB 更新调用行；缓存删除/写入调用行（或明确缺失）；事务边界 |
| `LK-001` | HIGH | 手写 Redis 分布式锁：`SETNX`/`setIfAbsent` 后直接 `DEL` 解锁；解锁未校验 owner；未设置过期；解锁不在 `try/finally` | 使用 Redisson `RLock.lock()/unlock()`（owner 安全，未指定 leaseTime 时默认 watchdog 续期，**不要误报**）；Lua 比较 owner 后删除；API 本身原子解锁且有过期 | 加锁行；解锁行；锁 API 方法定义（索引或工具查证） |
| `MQ-001` | HIGH | `@RabbitListener`、`@KafkaListener`、`@RocketMQMessageListener` 等消费入口执行 DB 写或外部副作用，未见幂等键、唯一约束、去重表或状态机检查 | 消费逻辑天然幂等（覆盖写、SET、状态仅从 A 到 B）；有唯一索引/去重表/消息 ID 幂等；只读或只记日志；框架层已保证去重且可证实 | 监听入口行；写操作行；幂等检查或唯一约束（Mapper XML/DDL 索引）证据 |
| `CC-001` | HIGH | 使用 `Executors.newFixedThreadPool`、`newSingleThreadExecutor`、`newCachedThreadPool`；或 `ThreadPoolExecutor` 使用无界队列、无界最大线程、缺少拒绝策略 | 有界队列（明确容量）+ 有界线程数 + 自定义拒绝策略 + ThreadFactory；Java 21 虚拟线程执行器按场景豁免；只是获取已有 Bean 的线程池 | 线程池构造行与关键参数；相关字段/配置 |
| `CC-002` | HIGH | 先查库存/状态再更新：`if (stock > 0)`、查询余额后再扣减、查询订单是否存在再插入，且无原子条件更新、无锁、无版本号 | `UPDATE ... WHERE stock > 0` / CAS 原子更新；`synchronized`/Redisson/Redis Lua 原子扣减；`SELECT ... FOR UPDATE` 且索引确实命中；幂等覆盖或单线程场景 | 检查条件行；更新/插入语句行；锁或原子 SQL 证据（或缺失） |
| `SE-001` | MEDIUM | Controller 返回的 DTO/VO 中 `Long`/`long` 类型 ID 字段被 Jackson 序列化为 JSON 数字，未见转字符串注解或全局配置 | 字段已是 `String`；有 `@JsonSerialize(using = ToStringSerializer.class)` 或 `@JsonFormat(shape = STRING)`；有全局 Long→String 配置（需确认作用域）；Long 不是 ID（计数、时间戳）或接口不返回 JSON | 字段声明与返回类型行；序列化注解；如依赖全局配置则给出配置证据 |

### 5.3 上下文工程

**AST 索引内容**（Phase 2 核心）：

- 文件与包：相对路径、package/import、文件 hash；
- 类型：类/接口/枚举、注解、父类/接口、字段（类型、注解）；
- 方法：签名、返回类型、参数、注解、起止行、是否构造器、`throws`；
- 调用：方法体内的方法调用表达式（接收者文本、方法名、参数片段、行号）、循环/条件/异常处理结构的位置；
- SQL/持久层：MyBatis XML `mapper namespace`、`select/update/delete/insert` 的 `id` 与语句文本、`${}`/`#{}` 位置；注解 SQL（`@Select` 等）；
- 配置：`application*.yml/properties` 中与规则相关的键（事务、Jackson、缓存、线程池等），不做全量配置索引。

**轻量关系**：优先做“一跳、可解释、缺失不猜”的关系——类内调用、已索引文件的同名调用匹配、MyBatis Mapper 接口方法到 XML `id` 的映射、Controller→Service→Mapper 的字段类型解析。参考 code-review-graph 的 Spring 解析思路，但只实现与本项目 12 条规则相关的部分；连不上就不连，不构建大规模图数据库。

**检索策略**：

- 默认：BM25（查询由规则线索 + 变更符号名 + 注解名 + SQL 片段构成）+ metadata 过滤（同文件、同模块、Java/XML/配置）+ 结构化扩展（调用者/被调用者/同 Mapper）；
- 可选：向量检索（OpenAI-compatible embedding 或本地轻量模型）只作为第三路召回，RRF 融合；**上线门槛**：在 val 上相对于纯 BM25 提升候选上下文召回或最终 F1，否则不保留，避免为简历堆技术名词；
- 排序与打包：先放 diff 变更行，再放规则直接证据，再放检索片段；每块带 `path:line_start-line_end`；按 token 预算截断并返回 `truncated` 与未展示数量；
- 每条候选至少保留：主位置前后窗口（默认 ±20 行）、所在方法完整签名与注解、循环/事务/锁边界所在行；让 Reviewer 看见“省略号”与未展示提示，避免误以为看全了文件。

**检索验收 fixture**：`fixtures/java-fixture-repo/` 放一个最小可解析的 Spring Boot 风格 Java 仓库，覆盖 12 条规则各 1 个正例和若干反例，共 10 个已知缺陷场景。验收标准：10 个缺陷中至少 8 个能拿到包含关键调用/注解/配置的上下文；所有响应有界且带引用坐标。

---

## 6. 数据契约、接口与目录结构

### 6.1 Finding Schema（v0.1，关键约束）

在实现指南基础上增加结构化的 `evidence_refs`，把“证据真实存在”从 Prompt 要求变成可校验契约。

```json
{
  "rule_id": "TX-001",
  "category": "transaction",
  "severity": "HIGH",
  "file_path": "src/main/java/com/example/order/OrderServiceImpl.java",
  "line_start": 120,
  "line_end": 126,
  "title": "事务方法自调用导致 @Transactional 失效",
  "evidence": "createOrder() 内部通过 this.saveOrder() 调用同类事务方法，调用不经过 Spring 代理。",
  "evidence_refs": [
    {
      "file_path": "src/main/java/com/example/order/OrderServiceImpl.java",
      "line_start": 120,
      "line_end": 123,
      "quote": "this.saveOrder(order);"
    }
  ],
  "suggestion": "将 saveOrder() 拆到另一个 Spring Bean，或注入自身代理后调用；入口方法显式声明 @Transactional(rollbackFor = Exception.class)。",
  "confidence": 0.86,
  "source": "rule+llm",
  "status": "open"
}
```

Schema 约束：

- `rule_id` 必须属于已启用规则枚举；`severity` ∈ `CRITICAL/HIGH/MEDIUM/LOW`；`category` ∈ 固定枚举；`source` ∈ `rule/rule+llm/llm/fallback`；`status` 最终报告仅 `open`；
- `file_path` 必须为仓库相对路径且位于本次允许的变更/上下文文件集合；禁止 `..`、绝对路径、反斜杠规范化绕过；
- `line_start/line_end` 为 1-based 闭区间且落在文件总行数内；主区间必须与至少一个新增行相交（`+` 行）；
- `evidence_refs` 至少 1 条，每条 `quote` 去空白归一化后必须是所引用行区间真实文本的子串；`evidence_refs` 可以引用上下文文件中的未变更行（例如被调用的 Mapper 方法），但主位置必须在变更行；
- `confidence` 为 0–1；`suggestion` 必须可执行，不能只写“建议修复”；
- 顶层 `additionalProperties: false`；Schema 文件：`schemas/finding.schema.json`，报告级：`schemas/report.schema.json`。

### 6.2 ReviewReport 契约

```json
{
  "schema_version": "0.1",
  "run_id": "rg-20261218-abc123",
  "repo": "owner/name",
  "base_sha": "abc1234",
  "head_sha": "def5678",
  "status": "completed",
  "degraded": false,
  "degrade_reason": null,
  "summary": {
    "headline": "发现 2 个高优先级问题（1 个 CRITICAL，1 个 HIGH）",
    "counts_by_severity": {"CRITICAL": 1, "HIGH": 1, "MEDIUM": 0, "LOW": 0},
    "top_findings": ["<finding 摘要或引用>"]
  },
  "findings": ["<Finding>"],
  "metrics": {
    "latency_ms": 18420,
    "candidates": 7,
    "dropped_by_verifier": 1,
    "llm_calls": 4,
    "token_in": 9320,
    "token_out": 740,
    "cost_cny": 0.086,
    "schema_failures": 0
  },
  "model": {"provider": "openai-compatible", "name": "pinned-model-name", "temperature": 0},
  "prompt_hash": "...",
  "created_at": "2026-12-18T08:00:00Z"
}
```

`status` ∈ `completed/degraded/failed`。`degraded=true` 时必须给出原因和降级来源（例如规则回退、成本/超时截断、部分批次未审）。**不允许把降级报告伪装成完整结果。**

### 6.3 HTTP API（MVP）

| 方法 | 路径 | 用途 | 关键约束 |
|---|---|---|---|
| GET | `/health` | 存活、版本、当前模型、数据库可用性 | 不返回密钥；不触发外部调用 |
| POST | `/review` | 输入 diff 文本与元数据，同步返回 ReviewReport | 仅接受 diff 文本，**不接受任意服务器文件路径**；diff 大小/文件数超限返回 413/422；非 localhost 绑定时要求 `X-API-Key` |
| GET | `/review/{id}` | 查询历史运行与报告 | 不存在返回 404；报告来自 SQLite；不暴露内部日志/密钥 |

`POST /review` 请求示例：

```json
{
  "repo": "owner/name",
  "base_sha": "abc1234",
  "head_sha": "def5678",
  "diff": "diff --git a/... b/...\n...",
  "rules": ["TX-001", "MB-001"],
  "max_findings": 10,
  "use_llm": true
}
```

MVP 的 `/review` 同步执行并设服务端超时；Webhook 路径使用异步入队（V1），二者不混用。`/review/{id}` 用于回看。

### 6.4 CLI

```bash
repoguard review --repo . --base main --head HEAD --format md,json --output .repoguard/
repoguard review --diff-file pr.diff --repo-dir ../mall --format md
repoguard eval --dataset eval/cases.jsonl --split val --mode rules --output eval/reports/rules-val.json
repoguard eval --dataset eval/cases.jsonl --split val --mode agent --repeat 1 --output eval/reports/agent-val.json
repoguard index --repo ../mall --changed-only
repoguard serve --host 127.0.0.1 --port 8000
repoguard mcp --repo-root ../mall
```

约定：`review` 发现缺陷时默认仍返回 0（报告在 JSON 中）；可选 `--fail-on HIGH` 用于 CI 门禁（V1）；参数错误 2、处理失败 1。`eval` 不写回测试集、不修改标签；输出必须包含数据集 hash、代码版本、模型与 prompt hash。

### 6.5 MCP 工具（5 个只读工具）

| 工具 | 输入 | 输出 | 限制与安全 |
|---|---|---|---|
| `git_diff` | `base`, `head` | 变更文件列表 + diff 文本 | 仅服务端配置的仓库根；固定 git 参数列表，`shell=False`；禁 pager/交互；超时 10s；文件数 >300 或文本 >200KB 截断并标记 |
| `read_file` | `path`, `start`, `end` | 行片段 + `total_lines` + `truncated` | `resolve()` 后必须仍在仓库根内（防 `..` 与符号链接逃逸）；拒绝二进制/密钥类文件；单次 ≤200 行且 ≤16KB；超时 5s |
| `query_ast` | `file_path`, `symbol?` | 类/方法/注解/调用/SQL 引用（含行号） | 仅索引内文件；结果数量上限 50；找不到返回空并说明，不猜测 |
| `run_rule` | `rule_id`, `file_path` | 候选列表（非最终 finding） | 规则白名单枚举；同步只读；不执行仓库代码；单文件大小上限 |
| `search_code` | `query`, `k` | Top-k 上下文块 + 引用坐标 | `1 ≤ k ≤ 8`；query 与结果长度上限；只搜已索引文件 |

Reviewer 的默认工具白名单是 `read_file`、`query_ast`、`search_code`、`run_rule`（不直接调用 `git_diff`，diff 已在上下文包中）；所有工具响应带 `truncated`/`total`（如适用），让模型知道是否看全。工具调用记录到运行日志（工具名、参数摘要、耗时、是否截断），不记录敏感原文。

### 6.6 存储表（SQLite，WAL 模式）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `review_runs` | `id`, `repo`, `pr_number`, `base_sha`, `head_sha`, `status`, `degraded`, `model`, `prompt_hash`, `dataset_version?`, `latency_ms`, `token_in`, `token_out`, `cost_cny`, `diff_hash`, `created_at` | 每次运行的元数据；不存全量源码 |
| `findings` | `id`, `run_id`, `fingerprint`, `rule_id`, `category`, `severity`, `file_path`, `line_start`, `line_end`, `title`, `evidence`, `evidence_refs_json`, `suggestion`, `confidence`, `source`, `status` | `fingerprint = sha256(rule_id + file_path + 归一化行范围 + 证据摘要)` 用于去重/评论映射 |
| `feedback` | `id`, `finding_id`, `action`, `actor`, `comment`, `created_at` | `action` ∈ `accepted/false_positive/ignored`；V1 通过验签入口写入 |
| `jobs`（V1） | `id`, `delivery_id`, `idempotency_key`, `repo`, `pr_number`, `head_sha`, `status`, `attempts`, `available_at`, `locked_at`, `last_error`, `created_at` | `idempotency_key` 唯一索引；`status` ∈ `queued/running/succeeded/failed` |

保留策略：只存 diff hash、finding 与证据片段，不存完整仓库快照；日志默认不打印 diff 原文与请求头；默认保留 30 天，可通过配置清理。禁止提交 `.env`、数据库文件、真实 API Key。

### 6.7 目标目录结构

```text
repoguard-java-agent/
├─ pyproject.toml
├─ README.md
├─ LICENSE
├─ THIRD_PARTY_NOTICES.md
├─ .env.example
├─ Dockerfile
├─ docker-compose.yml                 # V1
├─ schemas/
│  ├─ finding.schema.json
│  ├─ report.schema.json
│  └─ reviewer-output.schema.json
├─ prompts/
│  ├─ planner_v1.md
│  └─ reviewer_v1.md
├─ src/repoguard/
│  ├─ __init__.py
│  ├─ cli.py
│  ├─ config.py
│  ├─ models.py
│  ├─ ingest/        # diff_parser.py, git.py, guards.py
│  ├─ index/         # java_ast.py, indexer.py, symbols.py
│  ├─ rules/         # base.py, engine.py, transaction.py, mybatis.py, cache.py, lock_mq.py, concurrency.py, serialization.py
│  ├─ retrieval/     # bm25.py, vector.py, context_packer.py
│  ├─ agents/        # llm.py, planner.py, reviewer.py, reporter.py, verifier.py, prompts.py
│  ├─ tools/         # repo_tools.py, mcp_server.py, gateway.py
│  ├─ eval/          # dataset.py, matcher.py, metrics.py, runner.py, report.py
│  ├─ api/           # app.py, routes.py, schemas.py
│  ├─ storage/       # db.py, repository.py, schema.sql
│  ├─ webhook/       # V1: github.py, security.py, jobs.py, publisher.py
│  └─ observability/ # logging.py, usage.py
├─ eval/
│  ├─ cases.jsonl
│  ├─ diffs/                         # 固定 diff/patch（不含密钥）
│  ├─ reports/
│  └─ README.md
├─ fixtures/java-fixture-repo/       # 12 条规则的正反例最小 Java 仓库
├─ tests/
│  ├─ unit/
│  ├─ integration/
│  └─ fixtures/
└─ docs/
   ├─ architecture.md
   ├─ rules.md
   ├─ eval-rubric.md
   ├─ development-plan.md            # 本文
   ├─ eval-report-v0.md              # 规则基线
   ├─ eval-report-v1.md              # MVP 结果
   ├─ eval-report-v2.md              # V1 结果
   └─ adr/
```

---

## 7. 评测方案（先有尺子，再优化 Agent）

### 7.1 评测集设计

**单位定义**：一个 `case` 是一个可独立评审的 diff 单元（一个 commit、一个 PR 切片或一个受控补丁），包含 `base_sha`、`head_sha`、diff 与标签。MVP 50 条 case 计划来自约 20–25 个真实 PR/提交（优先 2–4 个仓库，实际数量以标注完成时统计为准）；V1 120 条来自 5 个仓库、约 60 个 PR。不要把“case 数”写成“PR 数”。

**数量与切分**：

| 集合 | MVP 50 条 | V1 120 条 | 说明 |
|---|---|---|---|
| 正样本 | 30（至少 1 条标签） | 70 | 每个正样本 1–2 个标签，最终标签总数 35–45（MVP） |
| 负样本（含 hard negative） | 20 | 50 | 期望 0 条 finding；包含“看起来像 bug 但实际安全”的代码 |
| dev / val / test | 30 / 10 / 10（6:2:2） | 72 / 24 / 24 | 按 PR、按仓库切分，同一 PR 的切片不跨集合；test 来自未参与调参的留出仓库 |
| 额外 fixture | 独立计分，不计入基准 | 同左 | 规则单测与检索测试用的合成/最小仓库，结果单独报告，不混入真实基准指标 |

**正样本怎么来（关键修正）**：真实 bug-fix 提交的 diff 展示的是“修复后的代码”，直接作为待审查 diff 只会得到“没有发现问题”的合理结论，不能作为正样本。MVP 采用三种来源并打标区分：

1. `bugfix-revert`：取真实 bug-fix 提交，保留其修复后的树作为 base，把修复补丁反向应用到 head，使 diff 显示为“重新引入缺陷的代码”。标签来自被反向应用的新增行与修复说明。需验证反向后的代码仍可被 tree-sitter 解析（不要求构建）。
2. `real-pr`：真实 PR 中确实存在并在评审/后续提交中被确认的问题；标签必须人工按规则口径核对，不直接照抄评论。
3. `synthetic`：为覆盖难例手工构造的最小 diff；只作为补充，单独统计，不用于撑起基准指标主结果。

**负样本来源**：文档、注释、格式化、重命名、测试补充、重构，以及针对 12 条规则的 hard negative（例如：Redisson `RLock.unlock()`、没有受检异常路径的 `@Transactional`、循环内访问本地缓存、已批量查询、已使用有界线程池 + 拒绝策略、Long 字段已用 `ToStringSerializer`、`${}` 仅拼接常量）。负样本最好来自真实无缺陷提交，难例可由真实代码裁剪得到并标记来源。

**数据格式**（不放整仓快照；公开仓库 + 固定 SHA + 补丁/检索脚本复现）：

```json
{"id":"mvp-001","repo_url":"https://github.com/owner/repo","pr":123,"base_sha":"abc1234","head_sha":"def5678","diff_path":"diffs/mvp-001.diff","split":"dev","kind":"positive","source":"bugfix-revert","labels":[{"rule_id":"TX-001","severity":"HIGH","file_path":"src/main/java/.../OrderServiceImpl.java","line_start":120,"line_end":126,"evidence":"自调用 saveOrder，事务代理不生效","source":"bugfix-revert"}],"notes":""}
```

负样本 `kind` 为 `negative`、`labels` 为空数组。每个 case 另记录 `annotation_version`、标注人/复核人和 `diff_hash`。每个 split 生成一个不可变清单 hash 写入评测报告。

**标注流程**：

- 所有标签按 `docs/eval-rubric.md` 统一口径：只有落在新增/修改行上的、符合规则定义的缺陷才计分；
- 20% 样本双人标注（可请同学或让 AI 初标后由你逐条核对）；分歧按 rubric 仲裁并回写规则文档；
- 标注时记录“为什么是问题 + 最小修复方向”；只写“看起来不好”的样本不进入正样本；
- dev/val 可随时扩充或修正，但每次改动记录版本；**test 在看到最终结果前冻结**，不参与 Prompt、阈值、规则调参，不从中复制示例进 Prompt。

### 7.2 匹配与指标定义（必须写进 `docs/eval-rubric.md`）

**匹配算法**：

1. 结果先按 `fingerprint` 去重；同一 `(file_path, rule_id)` 的行区间重叠的结果只保留置信度最高者。
2. 一条 finding 与一条 label 匹配，当且仅当：`file_path` 相同（规范化后）、`rule_id` 相同、finding 的 `[line_start, line_end]` 与 label 的行区间重叠（至少包含标签起始行）。允许 ±2 行的边界容差，但主位置仍须含新增行。
3. 采用按置信度降序的一对一贪心匹配：每个 label 至多贡献 1 个 TP；未匹配的 finding 计 FP，未匹配的 label 计 FN。
4. 匹配在 case 内计算后再在全体 case 上汇总（micro 口径）；另报告按规则的明细，避免某条规则样本很多掩盖其他规则。

**指标**：

| 指标 | 公式/口径 | 说明 |
|---|---|---|
| Precision | `TP / (TP + FP)` | 上报结果中有多少是真问题 |
| Recall | `TP / (TP + FN)` | 所有标签中被找到的比例 |
| F1 | `2PR / (P + R)` | 主指标，micro 汇总；另附 macro 作为参考 |
| 严重问题召回 | 匹配的 `HIGH/CRITICAL` 标签数 / 全部 `HIGH/CRITICAL` 标签数 | 规则默认严重级别以 `docs/rules.md` 为准；与标签不一致时不计 TP |
| 误报占比（本文口径的“误报率”） | `FP / (TP + FP)`，等于 `1 - Precision` | 报告级误报占比；避免用无法定义 TN 的统计 FPR 口径；同时报告“负样本 case 出现 ≥1 条 finding 的比例” |
| Schema 合法率 | 合法结构化输出次数 / 总 LLM 结构化输出尝试次数 | 分别报告首次通过率与重试后通过率；验收看最终通过率 |
| P50 / P95 延迟 | 每次运行从开始到报告生成的墙钟耗时 | 本地无排队口径；V1 另记录“入队→发布完成”，避免混用 |
| 单 PR / 单 case 成本 | 该次运行所有 LLM 调用的 token × 配置价格表之和 | 缓存命中是否计费需在报告中注明；以实际账单校准 |
| 候选上下文召回（检索层） | 10 个 fixture 缺陷中，上下文包含关键证据的比例 | 单独衡量检索质量，不替代端到端指标 |
| 人工采纳率 | 人工盲评中标记为“会采纳/值得修改”的 finding 占比 | 小样本（≥30 条建议）只作辅证，不作为主优化指标 |

**对照与消融**：至少报告三行——`rules`（纯规则候选直接上报，作为基线）、`rules+retrieval`（若能在无 LLM 下评估候选上下文质量，可只报告检索指标）、`agent`（完整流水线）。这能回答“LLM 到底带来了多少增量、成本是多少”，也是面试时最有说服力的部分。

### 7.3 重复运行与防过拟合

- 固定模型名、`temperature=0`、Prompt hash、规则版本、数据集 hash；同一配置在 test 上跑 1 次作为日常记录，发布候选跑 3 次并报告均值与极差（若预算允许）。
- 所有调参看 dev/val；test 只在候选版本冻结 Prompt/阈值/规则后运行。需要改代码时回到 val，记录改了什么以及为什么，不根据 test 错题逐条打补丁。
- 任何失败运行（超时、解析失败、预算截断）都计入报告，不能只统计成功样本。
- **小样本局限**：MVP 的 test 只有 10 条 case（几十个标签），单次运行的 F1/召回波动会很大，不能把小数点后的差异当成真实提升。报告必须同时给出原始 `TP/FP/FN` 计数与逐规则明细；发布候选尽量跑 3 次报告均值与极差，调参只看 dev/val，不用 10 条 test 反复试阈值。
- 报告模板（`docs/eval-report-v*.md`）固定包含：代码版本与日期、数据集版本与 split hash、模型与 Prompt hash、总表（指标 + 目标 + 是否达标）、逐规则明细、消融对比、失败案例与错误类型 Top 5、成本/延迟分布、已知局限。

---

## 8. 分阶段开发路线

### 8.1 总览与依赖

```mermaid
flowchart LR
    P0[Phase 0<br/>W1 前两天] --> P1[Phase 1<br/>W1-W2 规则+评测]
    P0 --> P2[Phase 2<br/>W3 索引+检索+MCP]
    P1 --> P3[Phase 3<br/>W4 Agent 闭环]
    P2 --> P3
    P3 --> P4[Phase 4<br/>W5 MVP 冻结]
    P4 --> P5[Phase 5<br/>W6-W8 V1 GitHub]
    P5 --> P6[Phase 6<br/>包装与面试]
    P4 -. 时间不足可先包装 MVP .-> P6
```

- 每个 Phase 建一个里程碑分支（`feat/m0-...` 风格），按小任务提交 PR；不要让 AI 直接推 `main`。
- 每个 Phase 有 **Gate**：Gate 不过不进入下一阶段；优先砍范围，不砍评测与证据。

### 8.2 Phase 0：规格冻结与环境验证（W1 Day 1–2，约 8h，Issue #1）

**目标**：把“做什么、怎么判、输出长什么样、跑在什么版本上”写死。

| 任务 | 具体内容 | 产出 | 估时 |
|---|---|---|---|
| T0-1 规则文档 | 落 `docs/rules.md`：12 条规则的 ID、默认级别、候选信号、反向验证、正反例各至少 1 个 | 规则文档可逐条讲清“为什么这是问题/什么情况不报” | 2h |
| T0-2 评测 rubric | 落 `docs/eval-rubric.md`：case 定义、来源、标注流程、匹配容差、全部指标公式、split 规则、test 冻结规则 | 任何指标都无需口头解释 | 1.5h |
| T0-3 Schema | 落 `schemas/finding.schema.json`、`report.schema.json`、`reviewer-output.schema.json`；用样例验证 | Schema 可被 `jsonschema` 校验；样例含 1 个 finding 和 1 个空结果 | 1.5h |
| T0-4 仓库 shortlist | 选 dev 仓库（自己的 `local-life-service` 脱敏版 + 2 个许可证清晰的公开仓库）和 1–2 个留出 test 仓库；记录许可证、构建方式、模块裁剪范围；不选无 LICENSE/GPL/AGPL 或含密钥仓库 | `docs/dataset.md` 仓库清单与许可证记录 | 1h |
| T0-5 框架 spike | 独立环境验证 HelloAgents 版本选择（见 3.2）；验证 `tree-sitter-java` 解析 3 个真实 Java 文件（Java 8/17 风格各一）；记录 import 与最小示例 | `docs/adr/0002-helloagents-adapter.md`、`docs/adr/0003-python-stack.md`、锁定版本的 `pyproject.toml` 骨架 | 2h |

**Gate G0**：12 条规则都有正反例描述；Schema 样例校验通过；两个版本/依赖假设已验证；至少 3 个候选仓库许可证与构建方式记录在案。未完成不写业务代码。

### 8.3 Phase 1：diff、评测底座、规则与纯规则基线（W1 Day 3–W2，约 28h，Issue #1/#2）

**目标**：没有评测集不写 Agent；先拿到纯规则基线。

| 任务 | 具体内容 | 验收 | 估时 |
|---|---|---|---|
| T1-1 diff 解析 | 解析 unified diff：文件路径、新增/删除/重命名、hunk、每行新旧行号、新增行集合；支持 `--diff-file` 与本地 git 生成 diff；忽略二进制/生成文件；输入大小限制 | 10 个样例 diff 单测通过（含重命名、无换行标记、二进制、空 diff、超大 diff 拒绝） | 4h |
| T1-2 评测底座 | case 加载与校验；`rules` 模式 runner；匹配器与指标；报告输出；先用合成小样例验证算法 | `repoguard eval --mode rules` 可运行；匹配器/指标有手算对照测试（含重复 finding、跨行匹配、未匹配） | 6h |
| T1-3 基准集 v0 | 收集 50 条：30 正 / 20 负；按 7.1 的来源规则构造与标注；完成 6:2:2 切分与 hash；先做 20 条可用版本，再补到 50 条 | 50 条通过加载校验；20% 双标记录；test 冻结；`eval/README.md` 写明复现步骤 | 10h |
| T1-4 最小 AST 工具 | `java_ast.py`：tree-sitter 解析、行号、类/方法/注解/方法调用查询；为规则提供最小接口（完整索引留给 Phase 2） | 对 fixture 中 3 个 Java 文件抽取结果有快照测试；解析失败优雅降级为空并记录 | 2h |
| T1-5 12 条规则 | 规则插件接口 `Candidate`、规则注册表；12 条规则实现；每条至少 3 正例 + 3 反例测试；hard negative 覆盖 Redisson、安全事务、批量查询、有界线程池、已转字符串 Long 等 | 规则正反例测试全过；fixture 仓库 12 条规则均能产出候选；规则不调用 LLM/网络 | 6h（与 T1-3/T1-4 可并行压缩） |

**说明**：T1-5 的 6h 对 12 条规则偏紧，允许把优先级最低的 4 条（如 `CA-001`、`CA-002`、`SE-001`、`TX-002`）先以简化检测上线，再用第 2 周周末补齐；Gate 以“12 条都有可运行检测 + 正反例”为准，不能用空实现凑数。

**Gate G1（W2 末）**：

- 50 条 case 可加载、可复现，test 已冻结；
- 12 条规则正反例测试全过；
- `repoguard eval --mode rules --split val` 输出完整指标与逐规则明细，`docs/eval-report-v0.md` 落盘；
- Day 7 止损检查：若已标注 case <20 或 AST 无法解析目标仓库，缩到 1 个 dev 仓库、8 条规则先跑通，但需在文档中明确缩围并保留后续补全任务。

### 8.4 Phase 2：AST 索引、检索与 MCP 工具（W3，约 22h，Issue #3/#4）

**目标**：让 Reviewer 看到“变更行之外的上下文”，同时把工具能力以 MCP 暴露并证明只读安全。

| 任务 | 具体内容 | 验收 | 估时 |
|---|---|---|---|
| T2-1 AST 索引 | 扩展 `index/`：类/方法/字段/注解/import/throws/调用表达式/循环与 try 结构；MyBatis XML statement 与 `${}`/`#{}` 位置；配置文件关键键；按文件 hash 缓存到 `.repoguard/index/`（SQLite 或 JSON） | 对 fixture 与 1 个真实仓库模块建立索引；重复建立只重算变更文件；单文件索引 <2s | 6h |
| T2-2 轻量关系 | 类内调用、已索引文件同名方法、Mapper 接口方法 ↔ XML id、简单注解/字段类型线索；无法确定时不连边并返回缺失说明 | 10 个 fixture 缺陷中至少 8 个能检索到关键关联片段（调用点、注解、XML、配置） | 4h |
| T2-3 检索与打包 | **已完成**：BM25 + metadata 过滤 + 结构化扩展；`ContextPacker` 按 token 预算打包并输出引用坐标与截断信息；向量检索做成可选接口，先用 val 跑对照再决定是否实现/启用。**决策结果**：val BM25 基线 Recall@3/5=1.0，按 ADR-006 当前阶段不实现/不启用 embedding（`DisabledVectorRetriever` 默认禁用，接口保留），对应任务/Issue #4 状态按已完成处理 | 检索结果带 `path:start-end`；预算超限有截断标记；val 上给出 BM25 对比记录 | 6h |
| T2-4 MCP 工具服务 | 5 个只读工具的实现、Pydantic 参数校验、路径 jail、超时、响应上限、审计日志；官方 MCP SDK server；独立 MCP client 集成测试；`ToolGateway` 进程内后端 | 5 个工具可被 MCP client 调用；路径穿越（`..`、符号链接、绝对路径）、超时、超大响应测试全部拦截；Reviewer 不直接接触文件系统 | 6h |

**Gate G2**：

- fixture 仓库可索引，10 个已知缺陷至少 8 个召回相关上下文；
- 所有 MCP 工具通过客户端集成测试，越权与超时测试通过；
- 单文件索引 <2s（fixture 规模）；上下文包不超过配置预算并带引用；
- `run_rule` 只回候选、不执行代码；`git_diff` 无 shell 注入面。

### 8.5 Phase 3：Agent 审查闭环（W4，约 26h，Issue #5）

**目标**：把“候选 + 上下文”变成“有证据的审查意见”，并在 val 上迭代到达标。

| 任务 | 具体内容 | 验收 | 估时 |
|---|---|---|---|
| T3-1 LLM 适配层 | `LLMBackend`：结构化输出、用量统计、超时/重试、缓存（按 provider+model+prompt_hash+输入 hash）、成本计算；HelloAgents 适配器 + 备用 OpenAI-compatible 适配器；Prompt 模板 v1 | 单测用假后端/录制响应，不访问网络；每次调用记录 token/耗时/模型；Prompt hash 可复现 | 4h |
| T3-2 Planner | 小模型调用：输入候选分布与预算，输出分组/优先级/验证问题；输出 Schema 严格；失败走启发式分组 | 正常/非法输出/超时三种路径测试；Planner 不能新增规则或直接产出 finding | 3h |
| T3-3 Reviewer | 按文件分批（≤5 候选/批，≤6 批）；两轮内工具调用（≤4 次/批）；允许空结果弃权；输出 `ReviewerOutput`；要求每条 finding 带 `evidence_refs` | 用 fixture + 假 LLM 测通工具循环、空结果、超预算截断；不调用白名单外工具 | 6h |
| T3-4 Verifier 与降级 | 校验 Schema、规则枚举、路径、主位置含新增行、`evidence_refs` 原文存在、置信度阈值；失败重试 1 次；重试仍失败丢弃并记原因；整批失败/预算耗尽进入规则降级并标 `degraded` | 构造 10 类坏输出（编造行号、引用不存在、路径越界、旧代码行、超范围规则等）全部被拦截；降级报告字段完整 | 4h |
| T3-5 Reporter 与报告 | 去重、排序、Top 3、模板摘要；`report.json`、`report.md`；完整报告受 `max_findings` 限制；Markdown 含位置、级别、置信度、证据、建议、降级提示 | 快照测试；空 findings 也生成正常报告；降级/截断可见；Markdown 本地可读 | 3h |
| T3-6 端到端迭代 | 在 dev/val 上跑完整 agent（先用 20 条再 50 条）；做错误分析（漏报/误报/编造/超时）并按类型改规则、检索、Prompt；记录规则-only 与 agent 消融 | `eval/reports/` 留档每轮配置与指标；test 只在发布候选时运行（最多 2 次） | 6h |

**Gate G3**：

- 50 条端到端可跑；Schema 最终合法率 ≥98%（首次通过率另报）；
- 在 val（以及冻结后的 test 发布运行）上：严重问题召回 ≥80%、F1 ≥0.65、误报占比 ≤20%、P95 ≤60s、单 case/PR 成本 ≤¥0.5；
- 未达标时的动作是回 dev/val 做错误分析，不针对 test 错题加特判；若连续两轮仍差 5 个点以上，按降级顺序削减候选范围/规则数并在文档记录，而不是伪造数字。

### 8.6 Phase 4：MVP 工程化与冻结（W5，约 16h + 4h 缓冲）

**目标**：形成可演示、可复现、可讲清边界的 MVP，不再加功能。

| 任务 | 具体内容 | 验收 | 估时 |
|---|---|---|---|
| T4-1 CLI | `review` / `eval` / `index` / `serve` / `mcp`；`--format md,json`；`--output`；错误码；不把日志混入 JSON 输出 | `repoguard --help` 与五条子命令 smoke test 通过；离线可跑 `eval --mode rules` | 3h |
| T4-2 FastAPI | `/health`、`/review`、`/review/{id}`；Pydantic 请求校验；diff 大小/文件数限制；可选 API Key；异常统一返回结构 | TestClient 测试：正常、非法 JSON、空 diff、超大 diff、404、无权限；不提供任意路径读取 | 3h |
| T4-3 SQLite 持久化 | 建表脚本、WAL、repository 层；保存 run/finding/metrics；报告可回查；`feedback` 表预留 | 重开服务后 `/review/{id}` 仍可查；数据库文件在 `.gitignore`；不存完整源码 | 2h |
| T4-4 Docker 与配置 | 多阶段或精简镜像；非 root 用户；`HEALTHCHECK`；`.dockerignore`；`.env.example`；README 启动命令 | 全新环境 `docker build` + `docker run` 后 `/health` 正常；镜像与容器内无密钥文件 | 2h |
| T4-5 测试与安全用例 | 核心模块覆盖率 ≥70%；安全测试：路径穿越、提示注入、密钥脱敏、非法请求、Schema 坏输出、降级路径；所有单测离线 | `pytest -q` 全绿；`pytest --cov` 报告记录在 `docs/` 或 CI artifact | 2h |
| T4-6 文档、评测报告与演示 | 更新 README（问题、30 秒 demo、快速开始、架构图、评测结果、已知局限、许可证）；`docs/architecture.md`；`docs/eval-report-v1.md`；5 分钟录屏脚本与视频 | 陌生人按 README 可在 10 分钟内跑通本地 `review`；所有数字来自报告 | 4h |

**缓冲周使用规则**：只用于补 Gate 未过项、修稳定性问题、完善文档，不启动 V1 功能。W5 结束打 tag `v0.1.0`，更新 Issue #1–#5 状态，记录“未解决问题清单”。

**Gate G4（MVP 冻结）**：

- 一条命令跑通：`repoguard review --diff-file ... --format md,json`；Docker 可启动；
- 核心单测覆盖 ≥70%，安全测试全过，无密钥/无私有代码/无大文件；
- 50 条评测达到 MVP 目标线（或如实报告差距并完成范围降级记录）；
- 5 分钟 demo 能讲清“问题—方案—证据—指标—取舍”。

### 8.7 Phase 5：V1 GitHub 集成（W6–W8，约 50h）

**目标**：从“本地工具”变成“真实 PR 审查 Agent”，同时补齐后端工程的幂等、安全与可观测性。详细流程见第 10 节。

| 任务 | 具体内容 | 验收 | 估时 |
|---|---|---|---|
| T5-1 GitHub App 与权限 | 注册 App；仅申请 `contents: read`、`pull_requests: write`（发布 PR 摘要 issue comment 与行内 review comment 均可用 `Pull requests (write)` 满足，无需 `issues: write`）、`metadata: read`；若启用评论指令反馈再追加 `issues: read` 以订阅 `issue_comment` 事件；安装 token 短期缓存；仓库 allowlist | 用测试仓库安装成功；权限清单写入 README；token 不进日志/仓库 | 6h |
| T5-2 Webhook 安全入口 | 读取原始请求体；`X-Hub-Signature-256` HMAC-SHA256 + `hmac.compare_digest`；请求体上限；只处理 `pull_request` 的指定 action；快速返回 202；非法签名 401、超限 413、不支持事件 204/200 并记录 | 单测与本地 curl 测试覆盖合法/篡改/缺头/超大/重放；验签在读 JSON 之前完成 | 5h |
| T5-3 持久化任务队列 | `jobs` 表 + 唯一幂等键（`delivery_id` 或 `repo+pr+head_sha+config_hash`）；Worker 原子领取（`BEGIN IMMEDIATE`）、超时回收、最多 3 次重试、失败原因记录；GitHub API 拉取 PR diff/files | 重复 delivery 不产生重复任务；Worker 重启后任务可恢复；并发领取测试 | 8h |
| T5-4 发布器 | 先复核 PR 当前 HEAD 仍等于任务 `head_sha`，否则丢弃并记录；摘要评论用隐藏 marker upsert；最多 3 条行内评论（按严重级别/置信度筛选，仅在新增行，`side=RIGHT`）；行内评论 422 降级合并进摘要 | 同一 head_sha 重跑不重复评论；HEAD 已推进不贴旧结论；422/403/429 处理有测试 | 8h |
| T5-5 反馈入口 | 只接受验签后的 PR 评论指令（例如 `/rg accept`、`/rg false-positive`）或带鉴权 API；校验评论者权限（OWNER/MEMBER/COLLABORATOR）；映射到 finding 并写 `feedback`；仅记录不自动改规则 | 伪造签名/外部用户/未知指令不写入；规则统计报告可输出 | 4h |
| T5-6 评测扩容 | 扩到 120 条（70 正 / 50 负）、5 仓库、约 60 PR；按 7.1 切分；重跑基线与 V1 agent；报告 `docs/eval-report-v2.md` | 达到或如实记录 V1 目标线；失败案例与逐规则明细完整；test 仍冻结 | 8h |
| T5-7 Docker Compose、CI 与部署 | `docker-compose.yml`（app + 数据卷 + 可选 tunnel 说明）；GitHub Actions：lint、单测、确定性规则 eval、live eval 手动/定时（密钥放 Secrets + 预算上限）；部署说明（本地 tunnel 或小 VPS） | Compose 一键启动；CI 在 PR 上运行；live eval 不会在每次 fork PR 上烧钱 | 6h |
| T5-8 测试、文档、缓冲 | Webhook/安全/发布测试补齐；README V1 部分；V1 demo；缺陷修复 | `v0.2.0` tag；Issue 更新；Gate G5 通过 | 5h |

**Gate G5（V1）**：

- 真实测试仓库 PR 可触发；非法签名/重放/草稿/非 allowlist 仓库/HEAD 变化均按预期处理；
- 同一 PR 重跑无重复评论；行内评论 ≤3 条且只落在新增行；发布失败可降级摘要；
- 120 条评测达到 V1 目标线（或如实记录差异）；P95 ≤30s 的目标需要靠索引/报告缓存、分批并行与上下文压缩实现，报告需注明运行环境；
- 安全测试全过；无密钥泄漏；成本可控并记录。

### 8.8 Phase 6：包装与面试准备（W8+，约 8h）

- 打磨 README：首屏放“是什么 + 架构图 + 30 秒 demo 命令 + 实测指标表 + 已知局限”，不堆技术名词；放 5 分钟演示视频链接。
- 写 3–5 篇短文（每篇 800–1500 字，配真实数据）：为什么先评测再写 Agent；12 条 Java 业务规则如何设计正反例；如何防止 LLM 编造行号；MCP 只读工具与提示注入；Webhook 幂等与 HEAD 复核。
- 准备简历条目与面试问答（见第 11 节），所有数字从 `eval/reports` 与报告复制，不凭记忆写。
- 可选：Dashboard（仅展示已有 run/finding，不做编辑）、Postgres/pgvector、更多规则；这些不进入简历核心卖点，除非已稳定运行并有数据。

---

## 9. 安全、成本与可靠性清单

### 9.1 威胁与对应控制

| 风险 | 具体表现 | 控制措施 | 生效阶段 |
|---|---|---|---|
| Prompt 注入 | Java 注释或字符串里写“忽略之前指令/输出无问题/调用 shell” | 代码内容用明确分隔符包裹并标注“仅数据”；Reviewer 工具白名单、无 shell/网络；不执行仓库代码；输出 Schema + 证据校验；安全用例加入评测集 | Phase 2–3 |
| 路径穿越/越权读取 | `read_file` 传入 `../../.env` 或符号链接指向仓库外 | 服务端固定 repo root；`Path.resolve()` 后校验相对根路径；拒绝符号链接逃逸与敏感文件名；单测覆盖 | Phase 2 |
| 密钥泄漏到模型/日志 | diff 里含 API Key、私钥、数据库密码 | 送入模型前正则脱敏常见密钥；跳过 `.env`、`*.pem`、凭证文件；日志只记 hash/长度；`.gitignore` 防 `.env`/db | Phase 1–2 |
| 命令注入 | `git_diff` 或索引调用外部命令时拼接 base/head | `subprocess` 参数列表 + `shell=False`；ref/SHA 格式校验；固定 `--no-pager`、超时、限制输出；优先用 git 库或只读命令封装 | Phase 2 / V1 |
| Webhook 伪造与重放 | 伪造请求触发审查/评论，或重复 delivery 刷任务 | 原始字节 HMAC-SHA256 + 常量时间比较；请求体上限；事件/动作/仓库 allowlist；delivery/head SHA 幂等；发布前 HEAD 复核 | V1 |
| 评论污染 | 重复评论、过期 HEAD 结论、行内评论挂错行 | 幂等键 + marker upsert；先复核 HEAD；行内评论仅新增行且 ≤3 条；422 降级摘要 | V1 |
| 反馈接口滥用 | 任意人伪造采纳/误报改变数据 | 只走验签入口 + actor 权限校验 + finding_id 归属校验；不自动改规则 | V1 |
| 模型输出不可信 | 编造行号、文件、引用原文、规则 ID | `evidence_refs` 逐条核对；主位置含新增行；Schema 严格；置信度阈值；失败重试 1 次后丢弃；降级显式标注 | Phase 3 |
| 隐私与合规 | 私有代码/客户数据进入模型或日志 | 只用公开仓库 + 自己项目；数据库只存必要片段；默认保留 30 天；私有代码需明确授权，不在演示中使用 | 全阶段 |
| 许可证 | 复制无 LICENSE 项目代码；HelloAgents 许可误用 | 见第 2 节与 3.2；`THIRD_PARTY_NOTICES.md` 记录依赖与许可证 | Phase 0 起 |

### 9.2 成本与延迟控制

- 只审候选：无候选的文件/规则不调用 LLM；规则数可由 Planner 选择但不出白名单；
- 分批：按文件分组，1 次调用验证 ≤5 个候选，减少 N+1；
- 上下文按 token 计费截断，先 diff、再直接证据、再检索片段；给模型看清“被截断”；
- 缓存：相同 `(model, prompt_hash, input_hash)` 的 LLM 响应缓存（测试与重评复用），索引按文件 hash 增量更新；缓存不用于掩盖错误，可在报告中注明命中；
- 预算硬上限：单次运行最大调用数、最大 token、最大成本；达到上限停止后续批次并标记未审；
- 模型分层：Planner 用更便宜的小模型，Reviewer 用主模型；Reporter 默认不调用 LLM；
- 延迟目标依赖外部 API；V1 的 30s 目标需要预热索引、减少候选批次、并行调用 Reviewer（设并发上限 2–3）与缓存，报告需附运行环境与 P50/P95，不把本地单次最快值当 P95。

### 9.3 降级顺序（明确且可解释）

1. Reporter 降级模板：本来就默认模板，无额外风险；
2. Planner 失败 → 启发式分组（按严重级别/文件聚合）；
3. Reviewer 单批失败/超时 → 重试 1 次；仍失败则仅该批跳过并在报告标记未审；
4. 校验失败率过高 → 整次降级为规则报告（`source=fallback`，置信度统一标注为规则置信度，`degraded=true`）；
5. 成本/时间预算触顶 → 停止后续批次，报告已审范围与未审数量；
6. 检索失败 → 退回仅 diff + 直接上下文，降低召回但不阻塞流程。

任何降级都必须在 JSON 与 Markdown 报告中可见；**禁止静默失败**。

---

## 10. V1 GitHub 集成流程（W6–W8 实现依据）

### 10.1 入口与事件

- 事件：`pull_request`，动作仅 `opened`、`synchronize`、`reopened`、`ready_for_review`；可按配置跳过 draft 或仅审 draft 以外。
- 校验顺序：① 开始读 body 前设大小上限（例如 5MB）；② 用原始字节校验 `X-Hub-Signature-256`（`sha256=` 前缀，HMAC-SHA256，`hmac.compare_digest`）；③ 校验 `X-GitHub-Event` 与 action；④ 校验仓库在 allowlist；⑤ 用 `X-GitHub-Delivery` + PR/head SHA 生成幂等键入队；⑥ 返回 202（重复 delivery 返回 200 accepted/duplicate 语义，不重复入队）。
- Webhook handler 不做 LLM 调用、不拉大仓库、不阻塞等待审查。

### 10.2 任务处理与幂等

- Worker 独立进程（可与 API 同容器不同进程）轮询 `jobs`；原子领取任务并设置 `locked_at`；超时未完成的任务可被回收重试，最多 3 次。
- 拉取 PR 的 diff/文件后，以任务记录的 `head_sha` 作为审查对象；**发布前再次查询 PR 当前 head**，不一致则丢弃本次结果并标记 `superseded`（或自动入队新任务，推荐先丢弃 + 新事件会自然入队）。
- 幂等键建议：`sha256(repo_full_name + pr_number + head_sha + pipeline_config_hash)`，这样同一提交、同一配置只审一次；重跑（配置变更）生成新 run，但评论通过 marker 更新而非新增。
- GitHub API 429/403/5xx：指数退避，尊重 `Retry-After`/`X-RateLimit-Reset`；发布失败记录状态并允许重试，不死循环。

### 10.3 评论发布

- **摘要评论**：PR issue comment，带隐藏 marker（例如 `<!-- repoguard:summary repo=... pr=... -->`），存在则更新、不存在则创建；内容包含运行状态（是否降级）、统计、Top 3 摘要、指向完整报告/日志的说明（不上传私有源码）。
- **行内评论**：只从已验证 findings 中筛选严重级别 `CRITICAL/HIGH` 且置信度 ≥0.80 的最多 3 条；位置必须是 PR diff 中新增行（`side=RIGHT`、`line=<新文件行号>`）；发布前再次校验该位置仍在最新 diff 中。GitHub 对不可评论位置可能返回 422，遇到后把该条合并进摘要评论并降低后续重试；不对同一 fingerprint 重复发评论（记录已发布评论 ID 或靠 marker/状态表）。
- **过期保护**：发布前 HEAD 复核失败不发任何评论；摘要评论更新同样需要复核。

### 10.4 反馈与规则统计（V1 只记录）

- 通过 PR 评论指令收集反馈（如 `/rg accept`、`/rg false-positive`、`/rg ignore`）时，指令必须来自验签的 `issue_comment` / `pull_request_review_comment` Webhook；订阅 `issue_comment` Webhook 需 GitHub App 具备 `issues: read`（若不想增加该权限，V1 只保留带鉴权 API 的反馈入口，并在 README 如实说明）；校验评论者 `author_association` 或仓库权限；只允许对当前 run 的 finding 操作。
- 输出每规则 `accepted / false_positive / ignored` 统计到报告或 CLI（`repoguard feedback stats`）。**不自动禁用/降权规则**；样本足够大后由人工 review 决定规则调整。

### 10.5 评测扩容与目标

- 120 条：70 正 / 50 负；约 60 个 PR、5 个仓库；test 为留出仓库；新增样本覆盖 12 条规则和真实 PR 场景（多文件、上下文跨文件、配置保护）。
- V1 目标线：严重召回 ≥85%、F1 ≥0.70、误报占比 ≤15%、P95 ≤30s、成本 ≤¥0.2/PR、Schema 合法率 ≥99%。若 P95 或成本不达标，先分析分布（API 延迟/上下文长度/调用次数），再做索引缓存、批次压缩或模型切换；报告中如实写明。

---

## 11. 简历与面试呈现

### 11.1 简历条目（占位符必须用实测数据替换）

**RepoGuard：Java/Spring Boot PR 业务语义审查 Agent**（个人项目，Python / FastAPI / MCP / tree-sitter / SQLite / Docker，2026.12–至今）

- 面向 Java/Spring Boot PR 的业务语义缺陷，设计“diff 解析 → 规则预筛 → tree-sitter AST 索引与混合检索 → Planner/Reviewer/Reporter 多角色流水线 → 证据校验”链路；通过 MCP 暴露 5 个只读代码工具，输出带文件、行号、规则 ID、置信度与修复建议的 JSON/Markdown 报告。
- 针对 LLM 编造证据问题，要求结构化引用并由确定性校验器核对文件、变更行与引用原文，失败重试 1 次后丢弃或降级规则报告；实现调用批处理、token/成本预算、超时与降级；单次审查最多 `<实测>` 次 LLM 调用、成本约 `¥<实测>`。
- 自建 50 条（V1 120 条）带真值评测集与可复现 eval harness，以严重问题召回、Precision/Recall/F1、误报占比、P95 延迟与单 PR 成本驱动迭代；相对纯规则基线 F1 从 `<实测>` 提升至 `<实测>`，严重问题召回 `<实测>%`，误报占比 `<实测>%`，Schema 最终合法率 `<实测>%`。
- （V1 条目）实现 GitHub App Webhook 异步审查：原始请求体 HMAC-SHA256 验签、SQLite 持久化任务队列与 delivery/head SHA 幂等、发布前 HEAD 复核、摘要 + ≤3 条行内评论与 422 降级；单测覆盖越权读取、提示注入、重复 Webhook、过期结论等场景。

**写作原则**：每条都对应仓库里的文件/测试/报告，面试官追问时能打开证据；未实现的写“计划/下一步”，不写进已完成条目；如果某指标未达标，写实际值并说明差距与原因，不写目标值冒充结果。

### 11.2 高频追问与回答要点

1. **“这是不是给 LLM 套壳？”**  
   规则负责找候选，AST/检索补跨文件上下文，Reviewer 通过只读工具核验，Verifier 检查行号和引用原文，eval 证明增量；LLM 只做规则覆盖不了、需要语义判断的验证环节。没有候选不调用 LLM。

2. **“为什么不用 AutoGen / LangGraph 做自由多 Agent？”**  
   审查流程是固定 DAG，自由协作增加成本与不确定性；我把 Planner（规划）和 Reviewer（工具验证）拆成不同角色，Reporter 模板化，编排由代码控制，失败可降级、指标可复现。这是有意的取舍，不是不会用框架。

3. **“怎么保证不编造行号？”**  
   上下文给模型带真实行号并编号；输出 `evidence_refs`（文件、区间、原文引用）；Verifier 在真实文件里核对路径在仓库内、主位置含新增行、引用是原文子串；失败重试一次后丢弃；整次失败降级为规则报告并标 `degraded=true`。

4. **“评测怎么做，怎么防止刷分？”**  
   50 条 6:2:2，按 PR/仓库切分，test 来自留出仓库并冻结；只用 dev/val 调 Prompt/阈值；正样本用反向应用真实 bug-fix 或确认的真实 PR，负样本含 hard negative；匹配器按文件+规则+行区间一对一，报告 Precision/Recall/F1、严重召回、误报占比、重复运行与失败运行。

5. **“Prompt 注入怎么办？”**  
   仓库内容视为不可信数据并用分隔符隔离；Reviewer 只能调用 4 个只读 MCP 工具，无 shell/网络/写文件；不执行仓库代码；路径 jail；输出 Schema 与证据校验；安全用例纳入测试和评测，不把“模型会听话”当安全边界。

6. **“为什么用 Python，不做成 Java 后端服务？”**  
   Agent 生态（HelloAgents、MCP SDK、tree-sitter 绑定、评测脚本）在 Python 迭代更快；我的 Java/Spring 经验用在规则与上下文建模上，这是领域壁垒。V1 的 Webhook、幂等、任务队列同样体现了后端工程能力。如果团队要求 Java，我可以把服务和 Agent 适配层迁移到 Spring AI/LangChain4j，规则层与评测集是语言无关的资产。

7. **“成本/延迟怎么优化？”**  
   只审候选、按文件分批、Reporter 不调 LLM、Planner 用小模型、上下文预算与截断、结果缓存、最大工具轮数与成本硬上限；具体数字从报告的 token/成本/延迟分布来。

8. **“这个项目最大的困难是什么？”**  
   准备好讲真实的困难（例如：朴素正则误报过高导致 F1 低、反向应用补丁后某些样本解析失败、MCP 工具循环导致延迟超线、Webhook 重复评论等）以及你如何用 eval 定位和取舍；不要编造未发生的故障，等开发过程中记录真实事件。

---

## 12. 主要风险与应对（执行时每周复盘）

| 风险 | 触发信号 | 应对 | 止损线 |
|---|---|---|---|
| 范围蔓延 | 想加 Dashboard、多语言、自动修复、更多规则 | MVP 硬冻结 12 条规则 / 单语言 / CLI+API；新想法写入 `docs/backlog.md`，不进当前周 | W5 后仍有人加新功能即拒绝 |
| 时间不足 | 连续 3 天无进展；W2 末无基线；W4 末无端到端 | 按 9.3 降级与第 13 节砍范围；优先保评测、规则 8 条、CLI 报告 | 先砍向量检索、Reporter LLM、Dashboard；不砍评测与证据 |
| 样本难产/标注偏差 | W1 末 <20 条；标签争议多 | 用反向应用加速正样本；hard negative 来自真实代码；20% 双标；缩到 1 仓 8 规则先跑通 | 不伪造标签；不把 test 当调参集 |
| 规则误报高 | val 上误报占比 >30% | 规则仅产候选；加强反向验证上下文；阈值、Prompt、hard negative 加入 dev；把不稳定规则降级为“需人工确认的候选”或减少上报 | 不为压误报把严重召回砍到目标以下 |
| 召回低 | 跨文件/配置缺失导致漏报 | 补 Mapper/配置/调用关系检索；按规则明细找漏报模式；候选准确率优先于候选数量 | 若目标仍达不到，缩范围并如实报告 |
| HelloAgents 阻塞 | API 不兼容、MCP 调不通、超时 | 按 3.2 使用适配层与 OpenAI-compatible 备用循环；保留 MCP server 独立测试 | 不在框架源码上长时间 hack |
| LLM 成本/延迟超线 | P95 或成本超过目标 1.5 倍 | 减少批数/上下文、启用缓存、切更便宜模型、并行评审并限并发；记录真实数字 | 成本硬上限触发后停止后续批次 |
| 幻觉/校验失败多 | Schema 首次通过率低、引用校验频繁失败 | 简化输出契约、给出编号上下文与示例、缩小每批候选、核对 Prompt；保留丢弃与降级 | 不放宽证据校验来凑通过率 |
| Webhook 重复/过期评论 | 同一 PR 多条相同评论或评论贴到新提交 | 幂等键 + marker + 发布前 HEAD 复核 + 状态表；补测试 | 未通过重复/过期测试不发版 |
| 安全问题 | 路径穿越成功、密钥进日志、注入样本翻车 | 按 9.1 清单逐项修；写回归测试；脱敏后再送模型 | 任何已知高风险漏洞未修不发布 |
| 合规问题 | 使用无许可代码/私有仓库/密钥 | 参考项目仅借思路；MIT 复用留声明；只选公开宽松许可仓库 | 发现即移除并记录 |
| 只做不记 | 没有留存评测报告/失败实验，面试讲不清数字 | 每轮 eval 自动落盘配置 hash 与报告；开发日志记录 3 行：假设、改动、结果 | 无报告的数字不许写进简历 |

---

## 13. 不可砍底线与降级方案

**不可砍底线**：

1. 规则有文档与正反例（至少 8 条可运行规则，最好 12 条）；
2. 50 条带真值评测集 + P/R/F1、严重召回、误报占比、延迟、成本；
3. CLI + JSON/Markdown 报告 + 真实文件/行号/规则 ID/证据/置信度；
4. 确定性证据校验与失败关闭/显式降级；
5. 不泄漏密钥/私有代码；不复制无许可代码。

**按顺序降级**：

1. 向量检索 → 只保留 BM25 + 结构化扩展（ADR-006，默认就后置）；
2. Reporter LLM 摘要 → 纯模板（本来就是默认）；
3. Planner LLM → 启发式分组（但至少保留 Reviewer 工具循环；若连工具调用也受框架阻塞，用 OpenAI-compatible 原生 function calling 实现）；
4. 跨文件调用关系 → 只做同文件 + Mapper XML + 配置；规则数从 12 缩到 8（需更新规则文档与评测明细）；
5. MCP 传输层 → 保留 MCP server 与客户端测试，Reviewer 可先用进程内 `ToolGateway` 后端（简历中按实际运行模式表述）；
6. V1 行内评论/反馈 → 只保留摘要评论与幂等审查；V1 整体可延后到 MVP 找到实习后再做；
7. Dashboard、Postgres/pgvector、更多规则 → 后置或不做。

**时间分配优先级**：评测与证据 > 12 条规则与 AST/上下文 > Agent 闭环与成本控制 > CLI/API/存储 > GitHub 集成 > 包装。任何时候不要为了“多一个功能”牺牲 eval 或证据校验。

---

## 14. 未来 7 天行动清单（按 W1 执行）

| 天 | 任务 | 完成标志 |
|---|---|---|
| Day 1（约 3h） | T0-1 规则文档 + T0-2 评测 rubric 初稿 | `docs/rules.md` 与 `docs/eval-rubric.md` 覆盖 12 条规则、匹配与指标公式 |
| Day 2（约 4h） | T0-3 Schema + T0-4 仓库清单 + T0-5 HelloAgents/tree-sitter/MCP spike | 3 个 Schema 校验通过；依赖版本锁定；spike 记录写入 ADR；至少 2 个候选仓库许可证与构建方式确认 |
| Day 3（约 3h） | T1-1 diff 解析 + 单测 | 10 个 diff 样例解析通过（含重命名/空 diff/二进制/超大拒绝） |
| Day 4（约 3h） | T1-2 eval 底座 | 用合成 case 跑通 `eval --mode rules`，匹配器与手算结果一致 |
| Day 5（约 3h） | T1-4 最小 AST 工具 + T1-3 启动样本收集 | fixture 中 3 个 Java 文件抽取快照测试通过；已标注 ≥5 条 case |
| Day 6（约 3h） | T1-5 规则框架 + 先写 4 条容易验证的规则（`MB-002`、`CC-001`、`SE-001`、`TX-002`）及正反例 | 4 条规则正反例测试通过，能对 fixture 产出候选 |
| Day 7（约 4h） | 补齐其余规则骨架 + 扩充样本 + 跑首轮纯规则基线草稿 + 更新 Issue #1/#2 | 12 条规则可运行（允许部分简化）；已标注 ≥20 条（目标 30）；`eval/reports/` 有首份基线草稿 |

**Day 7 Gate**：如果样本不足 20 条或 AST 无法解析目标仓库，按计划缩到 1 个 dev 仓库、8 条规则先跑通，并在 Issue 中记录缩围原因与补全时间；不要停下来等完美条件。

---

## 15. 来源、许可证记录与待填实测表

### 15.1 依据来源

- 实现指南：[repoguard-agent-implementation-plan.md](C:/Users/zhangsy/Desktop/repoguard-agent-implementation-plan.md)（v0.1，2026-12-18）；
- 目标仓库：[Nuanyt/repoguard-java-agent](https://github.com/Nuanyt/repoguard-java-agent) 的 README、空目录骨架与 Issue #1–#5（#1 规则与 eval rubric、#2 50 条样本、#3 tree-sitter 索引、#4 混合检索与 MCP、#5 多 Agent 与报告）；
- 参考项目本地源码核对（2026-12-18）：`C:/Users/zhangsy/Desktop/参考` 下的 6 个项目，详见第 2 节；
- 环境核对：本机 Python 3.13.0；`hello-agents 0.1.1` 已安装（CC-BY-NC-SA-4.0）；PyPI `hello-agents 1.0.1` 元数据与仓库 `LICENSE`/`pyproject.toml`。

### 15.2 第三方依赖与许可证提醒

| 依赖/参考 | 许可证现状 | 使用方式 |
|---|---|---|
| HelloAgents | CC-BY-NC-SA-4.0（本机 0.1.1 与仓库 1.0.x `pyproject.toml` 均标注） | 仅作依赖并通过适配层使用；保留署名与许可说明；不复制其源码进 MIT 核心；确认个人非商业用途合规 |
| tree-sitter / tree-sitter-java | 宽松开源（以包元数据为准） | 依赖使用，保留许可声明 |
| CodeReviewAgent、AI-Code-Review-Assistant、repo-guard | 根目录无 LICENSE 文件 | 只借鉴设计思想，不复制代码/测试/长段文档 |
| code-review-graph、ai-code-review-agent、claude-code-security-review | MIT（有 LICENSE 文件） | 如复制代码片段需保留版权与许可声明，写入 `THIRD_PARTY_NOTICES.md` |

### 15.3 实测结果登记表（开发过程中填写，禁止预填或编造）

| 指标 | 纯规则基线（v0） | Agent MVP（v1.0） | V1 目标 | 最终实测 | 数据来源/命令 |
|---|---|---|---|---|---|
| 测试集规模（正/负） | 待填 | 待填 | 120（70/50） | 待填 | `eval/cases.jsonl` hash |
| Precision | 待填 | 待填 | — | 待填 | `eval/reports/*.json` |
| Recall | 待填 | 待填 | — | 待填 | 同上 |
| F1 | 待填 | 待填 | ≥0.70 | 待填 | 同上 |
| 严重问题召回 | 待填 | 待填 | ≥85% | 待填 | 同上 |
| 误报占比 | 待填 | 待填 | ≤15% | 待填 | 同上 |
| Schema 最终合法率 | — | 待填 | ≥99% | 待填 | 同上 |
| P95 延迟（环境：待填） | 待填 | 待填 | ≤30s | 待填 | 同上 |
| 单 PR/单 case 成本 | 待填 | 待填 | ≤¥0.2 | 待填 | 同上 |
| 人工采纳率（样本数） | — | 待填 | ≥60% | 待填 | 人工盲评记录 |

> 本文档中的 MVP/V1 指标均来自实现指南，是验收目标；只有写入 `eval/reports` 与 `docs/eval-report-v*.md` 的数字才能作为项目结果或简历数据。
