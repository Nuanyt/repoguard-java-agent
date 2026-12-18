# RepoGuard 评测口径（Eval Rubric）

> 版本：v0.1（Phase 0 T0-2 产出；确认后冻结）
> 更新日期：2026-12-18
> 适用范围：RepoGuard MVP（50 条 case）与 V1（120 条 case）的 `rules`、`agent` 两种模式评测
> 上游依据：[development-plan.md](development-plan.md) 第 5 节、第 7 节；规则口径见 [rules.md](rules.md)

本文件是 RepoGuard 评测的唯一口径来源。报告中出现的 Precision、Recall、F1、严重问题召回、误报占比、Schema 合法率、P50/P95、成本、候选上下文召回、人工采纳率，必须按本文件定义计算；任何指标都不应再依赖口头解释。**本文件中的目标值是验收目标，不是已取得的结果；只有写入 `eval/reports/` 或 `docs/eval-report-v*.md` 的实测数字才能对外引用。**

**冻结与变更规则**：修改本文件中的匹配算法、指标公式、split 或 test 冻结规则，必须提升版本号、说明原因，并重算所有受影响的基线结果。禁止因为某次结果不好看而临时改口径。

---

## 1. 评测原则

1. **先有尺子，再优化 Agent**：规则基线、检索、Prompt、阈值都使用同一数据集、同一匹配器、同一指标定义。
2. **真值独立**：标签只由规则文档 `docs/rules.md` 定义的问题 + 人工核对产生；不能用被测 Agent 的输出生成或修正标签，也不以 LLM 自评代替真值。
3. **全量留档**：成功、降级、超时、解析失败、预算截断的运行都记录；不能只统计成功样本，也不能只挑最好的一次运行。
4. **test 只用于最终验证**：调 Prompt、阈值、规则、上下文打包只看 dev/val；test 冻结后不参与调参。
5. **主口径与附表分离**：合成样本（`synthetic`）不撑起主结果；额外 fixture 不计入基准指标；主结果用 `real-only` 口径，附全量口径供对照。
6. **小样本如实披露**：MVP 只有 50 条 case（test 10 条），指标波动大，必须同时报告原始 `TP/FP/FN` 与逐规则明细，不夸大细微差异。

---

## 2. 术语与坐标约定

| 术语 | 定义 |
|---|---|
| **case** | 一个可独立评审的 diff 单元：一个 commit、一个 PR 切片或一个受控补丁；包含 `base_sha`、`head_sha`、diff 与标签。不要把它和“PR 数”混写。 |
| **label** | 附着在 case 上的一条真值标签：`rule_id + severity + file_path + line_start/line_end + evidence`。 |
| **finding** | 被测系统最终报告中输出的一个条目；`rules` 模式下是规则候选直接转换成的报告条目，`agent` 模式下是通过 Verifier 的最终 finding。 |
| **candidate** | 规则预筛阶段产生的候选，不是最终 finding；在 `rules` 模式下所有候选进入最终报告参与评分，在 `agent` 模式下由 Reviewer 决定是否保留。 |
| **run** | 使用固定配置在某个 split 上完整跑一遍流水线；每次 run 有唯一 `run_id`。 |
| **scored case** | 被某个 split 正式评测的 case；fixture 与单测样例不属于 scored case。 |
| **split** | `dev` / `val` / `test` 之一；划分规则见第 4 节。 |
| **source** | case 或标签的来源分类，见第 3.1 节与第 5 节。 |
| **hard negative** | 看起来像缺陷、实际上安全（或需要特定上下文才能证明安全）的负样本，期望产出 0 条 finding。 |
| **fixture** | 规则单测、检索测试使用的合成/最小样例；独立计分，不进入 50/120 条基准。 |
| **degraded run** | 流水线发生受控降级（如 Planner 回退、规则降级报告、预算截断）但产出了报告；报告中 `degraded=true`。 |
| **failed run** | 未能产出最终报告（崩溃、未处理异常、超时且无报告）。 |

**行号与路径约定**：

- 所有 `line_start` / `line_end` 都是 **head 侧新文件的 1-based 闭区间**；
- “新增/修改行”指 unified diff 中 `+` 开头的新增行（重命名但无内容变化时不算新增/修改行）；上下文行、删除行不算；
- `file_path` 为仓库相对路径，统一使用 `/` 分隔，去掉前导 `./`，禁止绝对路径、`..`、盘符与反斜杠；
- 重命名文件以 **新路径** 为准；删除文件没有 head 侧新增行，不能作为 finding 主位置，也不能打标签。
- 标签的 `line_start` 必须是 diff 的新增/修改行；`line_end` 不得小于 `line_start`，且区间应尽量最小化，覆盖缺陷核心行而不是整个方法/文件。

---

## 3. 数据集设计与数量

| 集合 | MVP 50 条 | V1 120 条 | 说明 |
|---|---|---|---|
| 正样本 `kind=positive` | 30（每条至少 1 条标签） | 70 | 每个正样本 1–2 条标签；MVP 标签总数目标 35–45；不得出现 0 标签的正样本 |
| 负样本 `kind=negative` | 20 | 50 | 期望 0 条 finding；`labels=[]`；其中必须包含 hard negative |
| `dev / val / test` | 30 / 10 / 10（6:2:2） | 72 / 24 / 24 | 按 PR/commit 分组切分；test 来自留出仓库，见第 4 节 |
| 额外 fixture | 独立计分 | 独立计分 | 规则单测与检索 fixture，不混入基准指标 |

- MVP 50 条 case 计划来自约 20–25 个真实 PR/提交（优先 2–4 个仓库，实际以标注完成时统计为准）；V1 120 条来自 5 个仓库、约 60 个 PR。
- 若某个 split 的固定数量因切分约束无法恰好满足，必须在数据清单与评测报告中写明实际数量与原因，不能静默修改比例。
- 每个 split 都应尽量同时包含正样本和负样本；若某个 split 仅包含一种 kind，需要在该次评测报告中披露。逐规则明细中，没有标签的规则记为 `N/A`，不按 0 分计入 macro。

### 3.1 case 来源分类

| `kind` | `source` 枚举 | 构造方式 | 在指标中的位置 |
|---|---|---|---|
| positive | `bugfix-revert` | 真实 bug-fix 提交反向应用补丁，生成“重新引入缺陷”的 diff | **主口径（real-only）** |
| positive | `real-pr` | 真实 PR 中已确认、经人工按规则核对的缺陷 | **主口径（real-only）** |
| positive | `synthetic` | 为覆盖难例手工构造的最小真实风格 diff | 单独统计，不撑主结果 |
| negative | `real-negative` | 真实无缺陷提交（文档、注释、格式化、重命名、测试补充、重构等） | **主口径（real-only）** |
| negative | `hard-negative` | 针对 12 条规则的安全写法，来自真实代码裁剪或手工最小样例 | **主口径（real-only）**；另单独报告触发率 |
| negative | `synthetic-negative` | 手工构造的负样本 | 单独统计，不撑主结果 |
| fixture | — | 最小/合成 fixture，用于规则测试、检索召回测试 | 不计入 50/120 条基准，独立报告 |

**主口径与全量口径**（每次评测报告都必须同时给出两张表）：

- **`real-only`（主口径，用于验收、简历、对外展示）**：只统计正样本 `source ∈ {bugfix-revert, real-pr}` 与负样本 `source ∈ {real-negative, hard-negative}` 的 case。它必须与全量数据在同一批 run 中同时计算，不能单独重跑。
- **`with-synthetic`（附表）**：包含 `synthetic` / `synthetic-negative` 的全部 scored case 结果，仅用于观察覆盖和回归。
- 如果数据集中有 case 的 `source` 无法归类到上表枚举，数据加载直接报错（不能算进任何口径）。

### 3.2 数据文件格式（JSONL，每个 case 一行）

沿用 [development-plan.md](development-plan.md) 第 7.1 节的字段，并补充本 rubric 需要的校验字段：

```json
{
  "id": "mvp-001",
  "repo_url": "https://github.com/owner/repo",
  "pr": 123,
  "base_sha": "abc1234",
  "head_sha": "def5678",
  "diff_path": "diffs/mvp-001.diff",
  "diff_hash": "sha256:...",
  "split": "dev",
  "kind": "positive",
  "source": "bugfix-revert",
  "tags": [],
  "annotation_version": "mvp-rubric-v0.1",
  "annotator": "annotator-name",
  "reviewer": "reviewer-name",
  "labels": [
    {
      "rule_id": "TX-001",
      "severity": "HIGH",
      "file_path": "src/main/java/com/example/order/OrderServiceImpl.java",
      "line_start": 120,
      "line_end": 126,
      "evidence": "createOrder() 自调用 saveOrderItem()，REQUIRES_NEW 不生效；最小修复：拆分到独立 Bean 或注入 self 代理",
      "source": "bugfix-revert"
    }
  ],
  "notes": ""
}
```

- 负样本 `kind="negative"`，`labels=[]`；hard negative 在 `tags` 中包含 `"hard-negative"`，并在 `notes` 写明安全依据（例如“Redisson RLock，owner 安全 + watchdog 续期”）。
- `repo_url + base_sha + head_sha + diff_path + diff_hash` 必须可复现；不存放整仓快照。私有/脱敏仓库（如本地 `local-life-service` 脱敏版）只保存允许公开的补丁与复现说明，不包含密钥或真实用户数据。
- 每个标签都必须有 `evidence`，内容为“为什么是问题 + 最小修复方向”；只写“看起来不好”的样本不能进入正样本。
- `severity` 必须等于 `docs/rules.md` 中该 `rule_id` 的默认级别；数据加载校验不一致时直接报错。
- 每个 split 生成一个不可变清单（按 `id` 排序的 JSON 行，使用 canonical JSON：键按字典序排序、UTF-8 编码、无多余空白）并计算 `split_manifest_hash = sha256(...)`；每次运行与报告记录该 hash。

---

## 4. Split 规则与 test 冻结

### 4.1 切分规则

1. **切分单元是 PR / commit / 补丁，不是单个文件**：同一个 PR（或同一 commit）的所有切片必须进入同一个 split；同一原始 bug-fix 派生出的 `bugfix-revert` case 和它的孪生 case 不得跨 split。
2. **数量目标**：MVP `dev/val/test = 30/10/10`；V1 `72/24/24`。切分前先按仓库/PR 分组，再分配 split；不允许通过拆散同一 PR 来凑数量。
3. **test 留出仓库**：test 的 case 必须来自没有参与 dev/val、没有参与 Prompt/规则/阈值调参的留出仓库。MVP 至少保留 1 个留出 test 仓库，仓库清单、许可证、构建方式与模块裁剪范围记录在 T0-4 产出的 `docs/dataset.md`（若仓库数量或公开许可证限制导致无法完全留出，必须在 README 与评测报告中明确标注偏差，不能宣称“留出仓库验证”）。
4. **禁止泄漏**：
   - 同一 PR 或同一原始提交不得同时出现在 test 与 dev/val；
   - 近似重复的 diff（同一文件/同一修复的变体）不得跨 split；
   - test 的 diff、标签、错误分析结论不得进入 Prompt 示例、规则阈值或规则修正说明；
   - 输入给被评系统的上下文不得包含原始修复提交信息、PR 标题/描述中会泄露答案的文字、测试期望值和标注 `notes`（这些只存在于评测元数据中）。
5. **来源分布**：`synthetic` case 按数量分散到各 split，但在 `real-only` 主口径中不参与；负样本中的 `hard-negative` 尽量均匀分布于 dev/val/test，确保 false positive 评估有意义。
6. **清单不可变**：切分完成后保存每个 split 的 `split_manifest_hash`；`dev/val` 后续修订需记录 `annotation_version` 与变更说明，不能直接覆盖旧 hash。

### 4.2 test 冻结规则

- **冻结时机**：test 的 case 列表、标签、`severity`、`annotation_version`、`split_manifest_hash` 在第一次发布候选评估前冻结；冻结记录写入 `eval/runs/` 或评测报告附录。
- **冻结内容**：冻结后不允许根据 test 结果修改 Prompt、阈值、规则、匹配算法或 test 标签；不允许把 test 错题复制进 Prompt 或 dev/val。
- **运行预算**：开发迭代只在 dev/val 上运行；MVP 最多允许对 **2 个候选版本** 在 test 上做发布评估；同一候选版本按第 9.2 节重复协议运行（预算允许时 3 次，至少 1 次并注明）。每次 test 运行都必须编号留档，包括被放弃的运行；只报告最好一次视为违规。
- **唯一允许改 test 的情况**：发现致命标注错误（例如 diff 损坏、标签行号对不上新增行、误把安全写法标成正例、标签与规则文档矛盾）。修正时必须：
  1. 提升 `annotation_version` / 数据集版本并记录原因；
  2. 所有旧的 test 结果作废并在报告中保留说明；
  3. 重跑 `rules` 基线与 `agent`，不能只重跑 agent；
  4. 不把这次修正用于其他 test case 的“顺手调优”。
- **污染披露**：若实际运行超出上述预算或曾在 test 上做过调参，报告必须明确标注“test 已被污染/仅作探索性结果”，不得作为验收结论或简历指标来源。

---

## 5. Case 构造与来源规则

### 5.1 `bugfix-revert` 正样本

真实 bug-fix 提交的 diff 展示的是**修复后**的代码，直接拿来评审只会得到“没有发现问题”的合理结论，不能作为正样本。正确构造步骤如下：

1. 选取一个真实的 bug-fix 提交 `C`（其父提交为 `P`），且该缺陷属于 `docs/rules.md` 的 12 条规则之一；
2. 以修复后的树（`C`）作为 `base`，把修复补丁反向应用到 `head`，使 diff 展示“从修复后代码回到带缺陷代码”；
3. 验证 `head` 侧能通过 `tree-sitter-java` 解析（不要求可编译运行，但语法必须可解析）；若反向应用冲突或无意义，放弃该样本；
4. 标签来自被反向应用的新增行与修复说明，由人工按规则口径核对；`line_start` 必须落在反向 diff 的新增行上；
5. 记录原始仓库、修复提交/PR、修复说明链接到 `notes`（不进入被评系统输入）；不要自动把“被修复的所有行”都当标签，只标注符合规则定义的具体缺陷位置；
6. 若同一修复涉及多个独立缺陷，可产生 1–2 条标签，但每条都要能单独说明“为什么是问题 + 最小修复方向”。

### 5.2 `real-pr` 正样本

- 真实 PR 中确实存在并在 review 讨论、后续提交或人工复核中被确认的问题；
- 必须人工按 `docs/rules.md` 的候选信号 + 不报条件核对，不能直接照抄评论里的“看起来有问题”；
- 问题必须由本次 PR 的新增/修改行引入或实质改变；原本就存在、只是被上下文带出的问题不计标签；
- 不把包含真实密钥、隐私数据或用户信息的 PR 收入数据集；必要时裁剪并脱敏，但 diff 必须保持真实语义。

### 5.3 `synthetic` 样本

- 用于覆盖缺少真实样本的规则或边界场景，必须是符合引擎语法与业务风格的最小 diff；
- 人工编写并标注，禁止用被测 Agent/同一生成流程的输出直接充当标签（避免循环论证）；
- 在 `real-only` 主口径中不参与，只进入 `with-synthetic` 附表；不得用 synthetic 样本把主结果抬到达标线。

### 5.4 负样本与 hard negative

- **`real-negative`**：真实无缺陷提交，来源包括文档、注释、格式化、重命名、测试补充、纯重构、配置迁移等；`labels=[]`，`notes` 记录来源类型。
- **`hard-negative`**：针对 12 条规则构造或从真实代码裁剪的“看起来像但实际安全”样本，例如：
  - Redisson `RLock.lock()/unlock()`（不要误报缺少显式过期时间/owner 校验）；
  - 受检异常被捕获且业务明确不回滚的 `@Transactional`；
  - 循环内访问本地 Map/缓存，或循环前已批量查询；
  - 有界队列 + 有界线程数 + 明确拒绝策略 + ThreadFactory 的线程池；
  - Long ID 已使用 `ToStringSerializer` 或全局 Long→String 配置；
  - `${}` 仅拼接常量/枚举白名单的 MyBatis SQL；
  - 原子条件 `UPDATE ... WHERE stock >= ?` 或带事务的 `SELECT ... FOR UPDATE`（索引命中）；
  - 事务提交后事件删除缓存的写路径；
  - 使用唯一去重表/幂等键的 MQ 消费者；
  - 缓存 null 哨兵值且短 TTL 的防穿透查询。
- 每个 hard negative 必须在 `notes` 中写明“安全依据”；如果安全依赖未在 diff 中出现的上下文（例如全局 Jackson 配置、DDL 唯一索引），需在可检索的仓库上下文中提供该证据，以同时检验检索能力。
- 负样本如果触发了任何 finding，该 finding 一律计为 FP（不因为它是“看起来像”的附近代码而豁免）。

### 5.5 额外 fixture

- 规则单测 fixture 与检索 fixture（目标为 `fixtures/java-fixture-repo/` 中覆盖 12 条规则、含 10 个已知缺陷场景的最小仓库）独立计分；
- 检索 fixture 的 10 个缺陷各预定义“关键证据坐标/引用”（在运行前写入 fixture 元数据，不得事后根据检索结果反推）；
- 任何 fixture 结果不得混入 50/120 条基准的 Precision/Recall/F1。

---

## 6. 标注流程

### 6.1 标注资格判定

一条标签只有同时满足以下条件才有效：

1. **由本次 diff 引入或实质修改**：缺陷行落在 `+` 的新增/修改行上；仅上下文行、删除行、历史遗留问题不计分；
2. **符合规则定义**：命中 `docs/rules.md` 中某条规则的候选信号，且不满足该规则的不报条件（Reviewer 视角的验证结论要有可引用证据）；
3. **可定位**：`file_path` 是规范化的 head 侧相对路径，`line_start/line_end` 合法、`line_start` 是新增/修改行，区间最小化；
4. **证据可说明**：`evidence` 写清“为什么是问题”和“最小修复方向”，不能只写“可能有风险”“代码不好”；
5. **严重级别合规**：`severity` 等于 `docs/rules.md` 默认级别；如认为默认级别不合适，应先修改规则文档并升级版本，不能在标签里私自改级；
6. **不重复**：同一 case 内同一规则、同一位置的重复标签只保留一条；同一缺陷若满足两条规则且证据独立，可分别打标（正样本 1–2 条标签），不得为了凑标签数量重复标注同一机制。

### 6.2 标注步骤

1. **初标**：由标注人阅读 diff 与上下文，对照 `docs/rules.md` 逐行检查，填写 JSONL 字段；允许用 AI 辅助初筛，但每条标签必须由人核对证据与行号，AI 不能作为唯一标注人。
2. **复核**：20% 的 case 由第二人独立标注（覆盖不同来源、不同规则和一定比例的负样本），比较差异；
3. **仲裁**：分歧按 `docs/rules.md` 与本源文件仲裁；如果发现规则边界本身含糊，先修正规则文档并记录版本，再回填标签，不能带歧义进入 test；
4. **记录**：每个 case 记录 `annotation_version`、`annotator`、`reviewer`；有分歧的 case 在 `notes` 中写明仲裁理由；
5. **冻结前检查**：正样本每条 1–2 个标签、负样本 0 个标签、标签行号均在新增/修改行、`severity` 与默认级别一致、无重复 ID、diff 可解析。

### 6.3 标签示例

正例（`bugfix-revert`）标签：

```json
{
  "rule_id": "TX-001",
  "severity": "HIGH",
  "file_path": "src/main/java/com/example/order/OrderServiceImpl.java",
  "line_start": 120,
  "line_end": 126,
  "evidence": "createOrder() 内 this.saveOrderItem() 自调用，REQUIRES_NEW 不生效；最小修复：拆分到独立 Bean 或注入 self 代理",
  "source": "bugfix-revert"
}
```

负样本：`labels` 必须为空数组，不允许用“空标签对象”占位。

---

## 7. 预测归一化与匹配算法

### 7.1 参与评测的预测集合

- 对 `agent` 模式：评测**最终报告** `findings`（即经 Evidence Verifier 校验、置信度阈值过滤后的结果）。`degraded=true` 的报告仍按最终报告评分；失败 run 没有最终报告时，按“预测为空集合”处理。
- 对 `rules` 模式：规则候选直接转成符合 Finding 结构的报告条目（`source="rule"`，`confidence=1.0`，`severity` 为规则默认级别，不设 LLM 阈值），全部进入评测。
- 报告中任何 finding 若不满足路径/行号约束（如主位置不含新增行、行号越界、路径非法、删除文件），仍然留在评测集合中并**计为 FP**，同时计入 `invalid_predictions`，不得静默丢弃。
- 被 Verifier 在生成报告前丢弃的预测不在最终报告中，不计 FP；但评测报告必须单独披露 `dropped_by_verifier` 数量与原因分布，防止“先大量输出再全部丢弃”式美化指标。
- Schema 校验失败、无法解析为 finding 的输出不进入报告；其影响通过 Schema 合法率与漏报（FN）体现。

### 7.2 去重（匹配前）

1. **指纹去重**：相同 `rule_id + file_path + 归一化行区间 + 证据摘要`（或流水线提供的 `fingerprint`）只保留一条；为防模型自报指纹不一致，评测器同时按以下结构规则去重。
2. **结构去重**：同一 `(file_path, rule_id)` 下，行区间有交集（闭区间，精确相交，不含 ±2 容差）的多条 finding 只保留置信度最高的一条。不同 `rule_id` 不互相去重。
3. 置信度相同时的确定性 tie-break：`severity` 高者优先（CRITICAL > HIGH > MEDIUM > LOW），再取 `line_start` 小者，再取 `line_end` 小者，最后取 `fingerprint` 字典序小者，保证可复现。
4. 去重后保留的 finding 数记为 `FP` 候选总数；被去重掉的不计 FP。

### 7.3 匹配条件（finding ↔ label）

设 finding 为 `f`，标签为 `l`，case 的 diff 新增/修改行集合为 `added_lines(case, path)`：

- `f.file_path == l.file_path`（规范化后，大小写敏感）；
- `f.rule_id == l.rule_id`；
- `f.severity == l.severity == rules.md 默认级别`（标签加载时已校验默认级别；finding 的级别不一致时该 finding 永远不能匹配任何标签，计 FP，对应标签计 FN）；
- **行号匹配容差 ±2**：把 finding 的行区间向两侧各扩展 2 行，即 `[f.line_start - 2, f.line_end + 2]`，与 label 的 `[l.line_start, l.line_end]` 有交集，即：

  `f.line_start - 2 <= l.line_end` 且 `f.line_end + 2 >= l.line_start`

- **主位置必须含新增行**：finding 的**原始未扩展区间** `[f.line_start, f.line_end]` 必须与 `added_lines(case, f.file_path)` 至少有一个交点（这也是 Finding Schema 对主位置的约束；报告中的违规 finding 计 FP）。

说明：

- ±2 容差只放宽边界，不改变规则匹配和文件匹配；跨 3 行及以上不算匹配；
- 容差是给 finding 的边界留余量，标签本身的区间仍按最小核心缺陷行标注；标签的 `line_start` 必须是新增/修改行；
- 不要求 finding 与 label 的起点完全一致，只要扩展后的区间与 label 区间相交即可；finding 覆盖 label 内部多行同理成立。

### 7.4 一对一贪心匹配

对每个 case 独立执行（case 之间不互相匹配）：

1. 把去重后的**全部**最终报告 finding（包含位置非法或 severity 不合规、无法匹配但仍按第 7.1 节计 FP 的 finding）按以下顺序排序：
   - `confidence` 降序；
   - `severity` 降序（CRITICAL > HIGH > MEDIUM > LOW）；
   - `file_path` 字典序升序；
   - `line_start` 升序；
   - `rule_id` 字典序升序；
   - `fingerprint` 字典序升序。
2. 依次处理每条 finding：在所有**未被匹配**且满足第 7.3 节条件的标签中，若有多个候选标签，按以下顺序选择一个：
   - 扩展区间与标签区间的重叠行数最多者；
   - 若并列，`|f.line_start - l.line_start|` 最小者；
   - 若仍并列，`l.line_start` 最小者；
   - 若仍并列，标签 `id`（或标签在 case 内的稳定序号）字典序最小者。
3. 匹配成功则该 label 贡献 1 条 TP，且该 finding 与 label 均标记为已使用；不匹配的 finding 最终计为 FP；未匹配的 label 计为 FN。
4. 一条 label 最多贡献 1 条 TP；一条 finding 最多匹配 1 条 label。

### 7.5 边界情形表

| 情形 | 处理 |
|---|---|
| 两条相同规则的 finding 行区间重叠 | 结构去重，保留置信度最高/ tie-break 最优者；其余不计 FP |
| 一条 finding 横跨两个同规则标签 | 贪心只匹配一个（优先重叠更多者），另一个标签计 FN |
| 两条 finding 都落在同一标签范围内 | 排序靠前的 finding 匹配为 TP，其余计 FP |
| 规则正确、行号偏 2 行（扩展后重叠）且主位置含新增行 | 匹配为 TP |
| 规则正确、行号偏 3 行 | 不匹配：finding 计 FP，标签计 FN |
| 规则错、位置对 | 不匹配：finding 计 FP，标签计 FN |
| severity 与规则默认级别不一致 | 不匹配：finding 计 FP，标签计 FN（不能只改级别混过） |
| finding 只落在上下文行/删除行 | 不匹配；finding 留在报告中计 FP，计入 `invalid_predictions` |
| 文件重命名 | 使用新路径匹配；使用旧路径的 finding 不匹配并计 FP |
| 删除的文件上的标签 | 数据非法（删除文件无 head 新增行），数据集加载报错 |
| 负样本出现 finding | 无标签可匹配 → 该 finding 计 FP；同时计入负样本触发率 |
| 正样本无任何 finding | 全部标签计 FN；Precision 在无预测时按 `N/A` 处理 |
| 一次 run 失败/无报告 | 该 run 的每个 case 预测为空：正样本标签全计 FN，负样本计 0 FP；失败本身计入失败率，不重跑覆盖 |

---

## 8. 指标定义与目标

### 8.1 计数与统一公式

对某个 split 的一次 run，先按 case 匹配后汇总（micro）：

- `TP = Σ_case TP_case`
- `FP = Σ_case FP_case`
- `FN = Σ_case FN_case`
- `TP + FN = 该 split 全部标签数`（正样本标签；负样本无标签不算 FN）

**零分母处理**：任何指标分母为 0 时输出 `N/A`，不得写成 0 或 100%。`N/A` 不参与 macro 平均，不满足也不违反数值目标，但必须在报告中显示。

### 8.2 指标表

| 指标 | 公式/口径 | 说明与边界 |
|---|---|---|
| TP / FP / FN | 按第 7 节匹配后统计 | 报告必须同时给出原始计数；汇总优先使用 micro |
| Precision | `TP / (TP + FP)` | 上报结果中真问题占比；`TP + FP = 0` 时为 `N/A` |
| Recall | `TP / (TP + FN)` | 所有标签中被找到的比例；没有标签时为 `N/A` |
| F1（主指标，micro） | `2TP / (2TP + FP + FN)`（等价于 `2PR / (P + R)`） | 在全部 case 汇总后的 TP/FP/FN 上计算；分母为 0 时 `N/A` |
| Macro F1（参考） | 对有标签的规则 `r` 分别计算 `F1_r = 2TP_r / (2TP_r + FP_r + FN_r)`，再对 `r` 等权平均 | 只包含该 split 中至少有一条标签的规则；无标签规则跳过并在逐规则明细标 `N/A`；仅作参考，不替代 micro 主指标 |
| 严重问题召回 | 匹配的 `severity ∈ {HIGH, CRITICAL}` 标签数 / 全部 `severity ∈ {HIGH, CRITICAL}` 标签数 | 分子只计成功匹配且 finding 同级的标签；default severity 以 `docs/rules.md` 为准；没有严重标签时 `N/A` |
| 误报占比（“误报率”） | `FP / (TP + FP)`，数值上等于 `1 - Precision` | 只在 `TP + FP > 0` 时有定义；不使用无法定义 TN 的统计 FPR 口径 |
| 负样本触发率 | 出现 ≥1 条最终 finding 的负样本 case 数 / 负样本 case 总数 | 单独报告；`hard-negative` 另算子集触发率；无负样本时为 `N/A` |
| Schema 合法率（最终） | 经最多 1 次重试后通过 Schema 的任务数 ÷ 全部实际发起的结构化输出任务数 | 见 8.3 节；`rules` 模式不涉及 LLM 结构化输出，记 `N/A`；同时报告首次通过率与失败原因分布 |
| P50 / P95 延迟 | 每次运行从开始处理到生成报告的墙钟耗时；按 nearest-rank 计算 | 只统计产出报告（含 `degraded`）的运行；无报告失败单列并报告数量；V1 另记“入队→发布完成”，不与此口径混用 |
| 单 case 成本 | 一次 run 的全部 LLM 调用费用 ÷ 该次 run 的 scored case 数 | 见 8.4 节；报告单次均值、最大与总成本；多次运行分别算再汇总 |
| 单 PR 成本 | 一个 PR 一次完整运行的全部 LLM 调用费用（同 PR 多个 case 不重复计费） | 评估数据集若按 case 评分，则用 `avg_cost_per_case` 给出等价参考并注明；V1 实跑 PR 用本口径 |
| 候选上下文召回（检索层） | 10 个 fixture 缺陷中，打包上下文包含预定义关键证据的缺陷数 / 10 | 独立衡量检索质量；不影响端到端 F1 |
| 人工采纳率 | 人工盲评标记为“会采纳/值得修改”的 finding 数 / 被评 finding 总数 | 样本量 ≥30 条 finding 才作为辅证；记录评审方式与是否独立盲评 |

### 8.3 Schema 合法率的精确定义

- **结构化输出任务**：流水线中任何期望 LLM 返回符合 JSON Schema 的响应的调用单元（至少包括 Planner 输出、Reviewer 的 `ReviewerOutput`；未来新增的结构化阶段同理）。每个任务首次输出失败时，最多重试 1 次。
- **合法**：响应能被解析为 JSON，并通过对应 `jsonschema` 校验（含 Schema 中的枚举、必填字段、`additionalProperties: false` 等约束），不涉及业务语义判断。
- **首次通过率** `first_pass_rate = 首次即合法的任务数 / 实际发起的结构化输出任务总数`。
- **最终合法率** `final_legal_rate = 首次或重试后合法的任务数 / 实际发起的结构化输出任务总数`；验收使用最终合法率。
- 若某任务在首次和重试均因网络/超时/空响应失败，它仍计入分母且算不合法，并单独记入 `llm_transport_failures` 原因分布；不得把它从分母中剔除。
- 报告同时给出：总任务数、首次合法数、重试合法数、最终仍不合法数、原因分布（解析失败/Schema 失败/传输失败）。可另附 attempt-level 合法率（合法尝试数 / 总尝试数）作为诊断，但不替代任务级口径。
- 评测 `rules` 基线时没有 LLM 结构化输出，Schema 合法率记 `N/A`，不得按 100% 填。

### 8.4 延迟与成本的测量规则

**延迟**：

- 计时从一次 run 开始处理 diff 起，到最终报告对象生成完成止（`completed` 或 `degraded` 都计入）；
- 不包含人工等待、评测脚本加载数据集等外部时间；V1 单独记录“Webhook 入队 → 评论发布完成”的端到端延迟，作为另一列，不与本地流水线延迟混算；
- P50/P95 使用 **nearest-rank**：将耗时升序排列为 `x[1..N]`，`P = x[ceil(p/100 × N)]`（P50/P95 分别取 `ceil(0.5N)`、`ceil(0.95N)`）；
- 未产出最终报告的失败 run：在报告中列出数量与耗时（如有），不计入常规 P50/P95；若失败率 >5%，必须在报告中显著提示延迟分布可能存在幸存者偏差。

**成本**：

- 费用按本次 run 所有 LLM 调用（Planner、Reviewer、重试等，包含失败但已计费的调用）的 token 用量 × 价格表计算：
  `cost = Σ_calls (input_tokens × input_price + output_tokens × output_price [+ cache_tokens × cache_price])`
- 价格表必须写入配置并随报告记录：`price_table_version`、模型名、币种（统一人民币 CNY）、输入/输出/缓存单价（每百万 token）、汇率与抓取日期（如适用）；如模型供应商以美元计价，必须记录换算汇率；
- 报告注明缓存 token 的计费口径；如与实际账单有差异，报告同时给出估算值与账单校准值；
- `avg_cost_per_case = Σ_run total_cost_run / Σ_run scored_case_count_run`；同时报告 `max_cost_per_case`；V1 实跑 PR 报告 `avg_cost_per_pr` 与 `max_cost_per_pr`；
- 预算截断的运行按实际花费计入，不按预算上限计；总实验成本另行汇总。

### 8.5 人工采纳率

- 从已完成 run 的输出中抽取至少 30 条 finding（若不足 30 条则评审全部并注明样本量；优先来自 dev/val，若使用 test 只能在自动指标冻结后作为盲评，不回流调参）；
- 采用固定表单盲评（至少隐藏 finding 的来源模型/规则标签，若无法做到独立盲评则如实写明“自评”），每条标记“会采纳/值得修改”或“不会采纳”；
- `adoption_rate = 会采纳或值得修改的 finding 数 / 被评 finding 总数`；仅作为辅证，不能替代精确匹配的 P/R/F1。

### 8.6 候选上下文召回（检索层）

- 使用 `fixtures/java-fixture-repo/` 中预定义的 10 个缺陷场景；每个缺陷的“关键证据”必须在运行前写入 fixture 元数据（例如必须包含的文件、行区间、调用/注解/配置引用）；
- 若上下文包（Context Pack）包含该缺陷的预定义关键证据（文件存在且对应行/引用被带入），记该缺陷召回成功；
- `candidate_context_recall = 召回成功数 / 10`；MVP 验收门槛为 ≥8/10；该指标属于检索层，不替代端到端 P/R/F1，也不得用端到端 Agent 的结果反向修改 fixture 关键证据。

### 8.7 目标线与结果使用

以下均为验收目标，不是当前成绩；是否达标以评测报告中的 `real-only` 主口径实测为准，未达标时如实写实测值与差距。

| 指标 | MVP 目标 | V1 目标 | 口径备注 |
|---|---|---|---|
| 严重问题召回 | ≥80% | ≥85% | `HIGH/CRITICAL` 标签的分母口径 |
| F1（micro，主指标） | ≥0.65 | ≥0.70 | 全量标签汇总；macro 参考另报 |
| 误报占比 `FP/(TP+FP)` | ≤20% | ≤15% | 同时报告负样本触发率 |
| P95 延迟 | ≤60s | ≤30s | MVP 本地流水线；V1 另列队列入队→发布延迟 |
| 单 PR / 单 case 成本 | ≤¥0.5 | ≤¥0.2（单 PR） | 按 8.4 节估算并注明价格表版本 |
| Schema 最终合法率 | ≥98% | ≥99% | 仅 agent 模式；首次通过率另报 |
| 人工采纳率（≥30 条） | ≥50% | ≥60% | 盲评/辅证；写明样本来源 |
| 候选上下文召回（fixture） | ≥8/10 | —（V1 另定） | 检索层独立 fixture，不计入基准 |

---

## 9. 对照、消融与重复运行

### 9.1 必须报告的对照行

每次正式评测报告至少包含以下对照结果（同一 split、同一数据集版本、同一匹配器）：

| 行 | 含义 | 必须计算的指标 |
|---|---|---|
| `rules` | 纯规则基线：规则候选直接作为最终 finding，不做 LLM 验证；`confidence=1.0`，默认 severity | Precision、Recall、F1、严重问题召回、误报占比、负样本触发率、延迟（本地确定性耗时）、LLM 成本（0），原始 TP/FP/FN |
| `rules+retrieval` | 若能在无 LLM 下评估候选上下文质量，仅报告检索指标 | 候选上下文召回等检索指标；端到端 P/R/F1 不可算时标 `N/A` |
| `agent` | 完整流水线（Planner + Reviewer + Verifier + Reporter） | 上表全部指标 + Schema 合法率、dropped_by_verifier、成本 |

`rules` 基线的目标是回答“LLM 与证据验证到底带来多少增量、花多少钱”，不能省略。消融对比需要分别报告 `real-only` 与 `with-synthetic`（如有 synthetic）。

### 9.2 固定配置与重复运行

- 每次 run 必须固定并记录：代码版本（commit hash 或工作区 diff hash）、模型名/版本（pinned，不使用自动漂移的 `latest`）、`temperature=0`、Prompt hash、规则版本、数据集版本与 `split_manifest_hash`、工具/索引版本、价格表版本。
- **dev/val**：可日常迭代运行，每次记录完整配置和结果。
- **test**：只在候选版本冻结后运行；按 4.2 的预算与冻结规则执行。预算允许时，同一候选配置在 test 上重复 3 次，报告每次的原始 `TP/FP/FN`、各项指标、均值与极差；预算不足时至少 1 次并明确注明“单次结果、波动未知”。验收判定以重复运行均值为准，同时展示每次结果与极差；不得挑最好的一次上报。
- **所有失败运行都要进入报告附录**：包括超时、解析失败、预算截断、API 不可用、降级运行；失败运行不能从 F1/召回统计中删除。若需要重跑，新 run 单独编号，原 run 仍保留并列入附录。
- 每次 run 产物至少包含：`run_id`、配置快照、原始预测 JSON、逐 case 匹配明细（TP/FP/FN）、汇总指标、失败/降级原因；存入 `eval/runs/`（具体文件结构由 T1-2 定稿，报告必须可追溯到原始明细）。

### 9.3 防过拟合规则

- 所有 Prompt、阈值、规则、检索、打包策略的调整只使用 dev/val，并记录改了什么、为什么、对应指标变化；
- test 结果只用于最后验证和写“已知局限”，不能据 test 的错题逐条打补丁；
- 禁止把 test 样例、标签或相似代码复制进 Prompt/示例；
- 同一 PR 的切片不跨 split，近似重复 diff 不跨 split；
- `synthetic` 不参与主口径；`fixture` 独立计分；不将测试集中的 hard negative 安全模式从 test 偷运到 Prompt（通用规则说明可以写，具体样例不行）；
- 若发现规则文档本身有歧义导致标注/预测争议，先更新 `docs/rules.md` 并记录版本，再重新标注受影响 case 和重跑对照，不允许只在 test 上“口头解释”。

---

## 10. 手算对照示例（供 T1-2 匹配器测试）

以下示例均为合成小样例，只用于验证匹配算法和指标公式，不计入正式基准。假设所有 finding 的主区间都包含 diff 新增行（除特别说明外）。

**Case c1（positive，文件 `src/main/java/com/example/OrderServiceImpl.java`）**

- 标签 L1：`TX-001`, `HIGH`, `[120, 126]`
- 标签 L2：`MB-001`, `HIGH`, `[140, 140]`
- 预测（原始最终报告）：
  - F1：`TX-001`, `HIGH`, `[124, 128]`, confidence `0.90`
  - F2：`TX-001`, `HIGH`, `[125, 127]`, confidence `0.80`
  - F3：`MB-002`, `CRITICAL`, `[140, 141]`, confidence `0.70`

**Case c2（positive，文件 `src/main/java/com/example/CartService.java`）**

- 标签 L3：`CA-003`, `HIGH`, `[55, 60]`
- 预测：
  - F4：`CA-003`, `HIGH`, `[61, 62]`, confidence `0.72`

**Case c3（negative，无标签）**

- 预测：
  - F5：`LK-001`, `HIGH`, `[30, 32]`, confidence `0.88`

**匹配过程**

1. 去重：c1 中 F1 与 F2 同文件、同 `rule_id=TX-001`，区间 `[124,128]` 与 `[125,127]` 相交 → 只保留置信度更高的 F1（0.90）。c1 剩余预测：F1、F3；c2：F4；c3：F5。
2. 匹配 c1：
   - F1 扩展区间 `[122, 130]` 与 L1 `[120, 126]` 相交（122–126），规则/级别/文件一致，主位置含新增行 → 匹配 L1，TP；
   - F3 规则为 `MB-002`，L2 为 `MB-001`，规则不同 → 不匹配，F3 计 FP，L2 计 FN；
3. 匹配 c2：
   - F4 扩展区间 `[59, 64]` 与 L3 `[55, 60]` 相交（59–60，±2 边界容差生效）；主区间含新增行 → 匹配 L3，TP；
4. 匹配 c3：无标签 → F5 计 FP；c3 计为负样本被触发。

**汇总与指标**

| 计数/指标 | 结果 |
|---|---|
| 去重后预测数 | 4（F1、F3、F4、F5） |
| TP / FP / FN | `2 / 2 / 1` |
| Precision | `2 / (2 + 2) = 0.50` |
| Recall | `2 / (2 + 1) = 0.6667` |
| F1（micro） | `2×2 / (2×2 + 2 + 1) = 4/7 ≈ 0.5714` |
| 严重问题召回 | 标签 L1、L2、L3 均为 HIGH；命中 L1、L3 → `2/3 ≈ 0.6667` |
| 误报占比 | `2 / 4 = 0.50`（等于 `1 - Precision`） |
| 负样本触发率 | `1/1 = 100%`（小样例仅演示口径，不代表真实比例） |
| Macro F1（参考） | 有标签规则：`TX-001 F1=1`，`MB-001 F1=0`（无预测且漏 1），`CA-003 F1=1` → `(1+0+1)/3 ≈ 0.6667` |

**补充说明**

- 若把 F3 的 `severity` 改为 `MEDIUM` 但 `rule_id` 改为 `MB-001`、位置改为 `[140,140]`，由于标签 L2 的默认级别是 `HIGH`，该 finding 仍不能匹配：F3 计 FP、L2 计 FN，不会因为位置命中而得分。
- 若 F4 的区间改为 `[63, 64]`，扩展后 `[61, 66]` 与 L3 `[55, 60]` 不相交，则 F4 计 FP、L3 计 FN（偏 3 行不算）。
- 该样例中 Schema 合法率不适用（未包含 LLM 调用），记 `N/A`。

---

## 11. 评测报告必须包含的内容

每次产生可对外引用的结果时，按 `docs/eval-report-v*.md`（或 `eval/reports/` 中的同名 Markdown/JSON）输出，固定包含：

1. **元信息**：代码版本/commit、运行日期、评测模式（`rules` / `agent` / 消融行）、模型名与版本、`temperature`、Prompt hash、规则版本、`annotation_version`、数据集版本、`split_manifest_hash`、价格表版本；
2. **数据说明**：split 的实际数量（case 数、正/负样本数、标签数、各 `source` 分布、留出 test 仓库说明、是否存在合成样本）；
3. **主表**：`real-only` 与 `with-synthetic` 两张表；每行给出原始 `TP/FP/FN` 与指标；对照行至少包含 `rules`、`rules+retrieval`（如可算）、`agent`；列明目标值、实测值、是否达标；
4. **逐规则明细**：12 条规则各自的标签数、TP/FP/FN、Precision/Recall/F1（无标签标 `N/A`）、是否触发负样本；
5. **失败与校验诊断**：失败 run 数量/原因、降级 run 数量与原因、`dropped_by_verifier` 数量与原因分布、`invalid_predictions`、Schema 首次与最终合法率及失败原因 Top；
6. **延迟与成本**：P50/P95 原始样本与数值、失败耗时说明、`avg_cost_per_case` / `max_cost_per_case`（V1 另含 PR 口径）、总成本、token 用量与价格表版本；
7. **失败案例分析**：错误类型 Top 5（漏报、误报、编造行号、证据校验失败、超时/预算截断等）及典型 case；标注是真实缺陷、标注问题还是规则边界问题；
8. **人工采纳率（如已做）**：样本数、抽样方法、评审方式（独立盲评/自评）、采纳率；
9. **已知局限与污染声明**：MVP test 仅 10 条 case 的波动性、未达标指标、synthetic 占比、test 运行预算是否超限、任何偏离本 rubric 的地方；
10. **附录**：全部 run 的 `run_id`、每次重复运行的原始计数与结果、可复现命令与环境说明。

**禁止事项**：只报告平均值不报告原始计数；只报告达标指标不报告失败；把目标值写成实测值；把 `rules` 基线或 fixture 结果与 `agent` 结果混在同一行比较而不注明；在 README 或简历中引用未出现在上述报告中的数字。

---

## 12. 变更记录

| 版本 | 日期 | 变更内容 |
|---|---|---|
| v0.1 | 2026-12-18 | 初稿（Phase 0 T0-2）：定义 case/label/source、MVP/V1 数量与 split、test 冻结、标注流程、去重与 ±2 容差匹配、指标与分母口径、失败运行处理、对照与重复运行、手算示例与报告模板；配套 `docs/rules.md` v0.1。 |
