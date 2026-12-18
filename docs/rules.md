# RepoGuard 规则规格（Rule Spec）

> 版本：v0.1（Phase 0 T0-1 产出；确认后冻结）
> 更新日期：2026-12-18
> 适用范围：RepoGuard MVP 的 12 条 Java / Spring / MyBatis 业务语义规则
> 上游依据：[development-plan.md](development-plan.md) 第 5 节、第 6.1 节、第 7 节
> 配套文档：[eval-rubric.md](eval-rubric.md)

本文档回答两个问题：每条规则**为什么是问题**，以及**什么情况下不报**。规则实现（T1-5）、标注（T1-3）和评测（T1-2）都以本文档为口径来源。

**冻结与变更规则**：规则 ID、默认严重级别、候选信号、反向验证条件、最小证据要求一经冻结，修改必须同时完成三件事：提升本文档版本号并记录变更；更新对应规则的正反例测试；检查并同步 `docs/eval-rubric.md` 与已有标签。禁止在评测后偷偷修改规则定义来“解释”已有结果。

---

## 1. 定位与通用契约

### 1.1 规则在流水线中的位置

RepoGuard 的核心流水线为：

`diff → 规则预筛 → Planner → Reviewer（有界工具调用）→ Evidence Verifier → Reporter`

规则只负责**按确定性信号产生候选（Candidate）**，不负责最终定性，更不直接生成报告条目。候选必须经过 Reviewer 验证和 Evidence Verifier 校验后，才能成为 finding。

- 规则实现是纯函数：`detect(context) -> list[Candidate]`；不调用 LLM、不访问网络。
- 每条规则至少要有 **3 个正例 + 3 个反例测试**，其中反例必须包含“看起来像但实际安全”的 hard negative；本文档中的正反例是最低要求。
- 如果规则没有产生候选，Reviewer 不允许凭空补充该规则的问题（Reviewer 只验证候选）。
- 规则候选不设置最终 `confidence`；`confidence` 在 Reviewer 阶段按证据给出，并由阈值与 Verifier 约束。

### 1.2 Candidate 与 Finding 的区别

| 对象 | 由谁产生 | 含义 | 是否进入最终报告 |
|---|---|---|---|
| Candidate | 规则引擎 | “这段变更具备风险信号，值得验证” | 否 |
| Finding | Reviewer + Evidence Verifier | “有充分证据证明这里存在该规则定义的问题” | 是 |

Candidate 的概念字段（T1-5 实现 `Candidate` 数据类时语义保持，具体 Schema 以 T1-5 为准）：

- `rule_id`：12 条规则之一；
- `severity`：规则默认级别（见第 2 节）；
- `file_path`：仓库相对路径（POSIX 风格，无盘符、无 `..`）；
- `line_start`、`line_end`：head 侧文件 1-based 闭区间，主区间必须与至少一个新增/修改行相交；
- `symbol`：所在类/方法/字段（若可解析）；
- `message`：候选线索，说明触发了哪条确定性信号；
- `evidence_hints`：规则已定位到的关键行（如调用行、注解行、SQL 行），供 Reviewer 取上下文。

### 1.3 Finding 的证据底线

最终 finding 必须满足（详见 [development-plan.md](development-plan.md) 第 6.1 节）：

- 主位置 `file_path + [line_start, line_end]` 必须位于本次变更允许的文件集合中，且与至少一个新增/修改行相交；
- 至少 1 条 `evidence_refs`，每条包含文件、行区间、原文引用 `quote`；`quote` 去空白归一化后必须是对应行区间真实文本的子串；
- 证据可以引用上下文文件中的未变更行（例如被调用的 Mapper 方法、AOP 配置），但主位置必须在变更行上；
- `severity` 使用本条规则的默认级别，不允许 Reviewer 自行改级（标签与报告均按默认级别计分）；
- 证据不足时允许输出空结果（弃权），禁止用“可能”“建议关注”代替可定位证据。

### 1.4 评审原则

1. **候选信号是必要条件，不是充分条件**：Reviewer 必须结合上下文确认“问题机制成立”且“不满足任何不报条件”。
2. **缺失证据不等于安全**：上下文被截断时，Reviewer 可以使用只读工具补充证据；如果仍然无法确认关键事实，应弃权不报，不能假设“没有配置保护”。
3. **规则重叠不自动合并**：同一段代码可能同时触发多条规则候选（例如 CA-001 与 CA-002），Reviewer 按各自规则分别判断；只有都存在充分证据时才分别上报。
4. **只评审本次变更引入或实质修改的缺陷**：历史遗留问题即使被上下文检索到，也不在本条规则的上报范围内。

---

## 2. 严重级别定义

默认严重级别固定如下，不随单次 PR 调整；`docs/eval-rubric.md` 的标签和匹配使用同一份默认级别。

| 级别 | 含义 | 本项目的典型表现 |
|---|---|---|
| `CRITICAL` | 可直接导致数据泄露、越权、全库 SQL 注入或大面积资损 | MyBatis `${}` 用户输入拼接 |
| `HIGH` | 在真实并发/异常/重试/线上流量下较易造成数据错误、丢失、资损、服务不可用或安全边界破坏 | 事务失效、N+1、缓存不一致、锁误删、消费不幂等、线程池无界、超卖、Long 精度 |
| `MEDIUM` | 性能退化、边界场景一致性问题，通常需要一定流量或特定数据条件才暴露 | 缓存穿透、缓存击穿、Long ID 前端精度 |
| `LOW` | 不影响正确性与可靠性的可维护性问题 | MVP 不使用；RepoGuard 不做代码风格审查 |

12 条规则汇总：

| Rule ID | 规则名 | 默认级别 | 类别 | 一句话判定 |
|---|---|---|---|---|
| `TX-001` | 事务方法自调用 / 非代理调用 | `HIGH` | `transaction` | `@Transactional` 调用不经过代理（含同类自调用、private/final 方法） |
| `TX-002` | `@Transactional` 受检异常不回滚 | `HIGH` | `transaction` | 未配置 `rollbackFor` 且方法可能抛出受检异常 |
| `MB-001` | MyBatis 循环查询 N+1 | `HIGH` | `persistence` | 循环/遍历内逐条调用 Mapper 查询，或 XML 嵌套 select |
| `MB-002` | MyBatis `${}` SQL 注入 | `CRITICAL` | `persistence` | `${}` 替换值可被用户输入控制，未做白名单/常量约束 |
| `CA-001` | 缓存穿透 | `MEDIUM` | `cache` | 单 key miss 后无空值缓存/短 TTL/布隆过滤器等保护 |
| `CA-002` | 缓存击穿 / 热 key 重建风暴 | `MEDIUM` | `cache` | miss 后无互斥锁/逻辑过期/单飞，热点 key 并发回源 |
| `CA-003` | 缓存与数据库不一致 | `HIGH` | `cache` | 更新 DB 后未失效缓存，或先写缓存后写 DB 且无提交后处理 |
| `LK-001` | 手写 Redis 分布锁缺陷 | `HIGH` | `lock` | 无 owner 校验直接 DEL、无 TTL、解锁不在 finally 等 |
| `MQ-001` | MQ 消费不幂等 | `HIGH` | `messaging` | 消费入口有 DB 写/外部副作用但无幂等键、唯一约束、去重或状态机检查 |
| `CC-001` | 线程池无界/缺少保护 | `HIGH` | `concurrency` | 使用 `Executors` 工厂方法或无界队列/无界线程/缺少拒绝策略 |
| `CC-002` | check-then-act 并发竞态 | `HIGH` | `concurrency` | 先查库存/状态/存在性再更新或插入，且无原子更新/锁/版本号 |
| `SE-001` | Long ID 序列化为 JSON 数字 | `MEDIUM` | `serialization` | Controller 返回的 Long/long ID 未转字符串，前端可能丢精度 |

---

## 3. 规则卡片

以下每条规则给出：默认级别、适用场景、为什么是问题、候选信号（确定性）、反向验证 / 不报条件、最小证据要求、正例和反例。代码示例省略无关 import，仅展示规则相关片段；示例中的行号不固定，以实际 diff 的 head 侧行号为准。

### 3.1 TX-001 事务方法自调用 / 非代理调用

- **默认级别**：`HIGH`
- **类别**：`transaction`
- **适用文件**：Java 源文件（Spring Bean）。

**为什么是问题**

Spring 声明式事务默认基于代理（JDK 动态代理或 CGLIB）。同一个类里通过 `this.method()` 或未限定方法名调用另一个带 `@Transactional` 的方法时，调用不经过代理，被调方法上的事务传播行为（如 `REQUIRES_NEW`）、回滚规则、只读/隔离级别等都不会生效。典型后果是：本应独立开启的新事务没有开启；主流程回滚时，被调方法已写入的数据却没有回滚，或反之。`private` / `final` 方法上的 `@Transactional` 也无法被基于代理的 Spring 事务拦截器增强（`final` 方法无法被 CGLIB 重写；`private` 方法不参与代理调用）。

**候选信号（确定性）**

1. 同一个类中，一个带 `@Transactional`（方法级或类级）的方法，通过 `this.xxx()` 或未限定方法名调用本类另一个带 `@Transactional` 的方法；
2. `private` 或 `final` 方法声明了 `@Transactional`；
3. 被调方法声明和调用位置都能在 AST 中解析到。

**反向验证 / 不报条件**

- 调用经过注入的 self 代理（如 `@Lazy @Autowired private XxxService self`）或 `ApplicationContext.getBean(XxxService.class)` 取得代理后调用；
- 使用 `AopContext.currentProxy()` 且项目已确认开启 `exposeProxy`；
- 项目确认启用 AspectJ 织入（如 `@EnableTransactionManagement(mode = AdviceMode.ASPECTJ)`）并完成织入配置，自调用会被织入增强；
- 被调方法没有 `@Transactional` 注解；
- 调用的是父类方法或另一个 Bean 的方法；
- 评审补充：外层方法已开启事务，被调方法仅为默认 `REQUIRED` 且没有独立的传播、回滚、只读、隔离级别或超时语义差异时，被忽略的注解没有造成实际事务行为变化，应弃权不报。正例必须体现“实际事务语义不同”（如 `REQUIRES_NEW`、外层无事务、或内层 `rollbackFor` 与外层不同）。

**最小证据要求**

- 自调用行（调用表达式）；
- 被调方法的声明行与 `@Transactional` 注解行；
- 若声称是安全例外：self 代理声明/注入行、`ApplicationContext.getBean` 行、AspectJ 配置行或 `exposeProxy` 配置行；
- 说明实际事务语义差异（例如被调方法为 `REQUIRES_NEW`，或外层方法没有事务注解）。

**正例（应产生候选，并应上报）**

```java
@Service
public class OrderServiceImpl {

    private final OrderMapper orderMapper;

    public OrderServiceImpl(OrderMapper orderMapper) {
        this.orderMapper = orderMapper;
    }

    @Transactional(rollbackFor = Exception.class)
    public void createOrder(Order order) {
        orderMapper.insert(order);
        this.saveOrderItem(order); // 候选：同类调用不经过代理
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public void saveOrderItem(Order order) { // 候选：注解在自调用下被忽略
        // 写入订单明细；本应使用独立事务
    }
}
```

问题：`saveOrderItem` 的 `REQUIRES_NEW` 被忽略，外层回滚时明细可能没有按预期回滚/提交。

**反例（hard negative，不应上报）**

```java
@Service
public class OrderServiceImpl {

    @Lazy
    @Autowired
    private OrderServiceImpl self; // 注入的是 Spring 代理

    private final OrderMapper orderMapper;

    public OrderServiceImpl(OrderMapper orderMapper) {
        this.orderMapper = orderMapper;
    }

    @Transactional(rollbackFor = Exception.class)
    public void createOrder(Order order) {
        orderMapper.insert(order);
        self.saveOrderItem(order); // 经过代理，事务生效
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public void saveOrderItem(Order order) {
        // 写入订单明细
    }
}
```

反例说明：`self` 是 Spring 代理对象，调用经过事务拦截器，不是自调用。注意 `@Lazy` 用于避免循环依赖；如果代码是通过 `new OrderServiceImpl(...)` 手工创建对象，则又不经过代理，仍应上报。仅凭出现了 `self.` 不能放过，必须看注入方式与调用目标。

---

### 3.2 TX-002 `@Transactional` 受检异常不回滚

- **默认级别**：`HIGH`
- **类别**：`transaction`
- **适用文件**：Java 源文件（Spring Bean）。

**为什么是问题**

Spring `@Transactional` 的默认回滚规则是：仅在抛出 `RuntimeException` 或 `Error` 时回滚，受检异常（checked exception）默认**提交**事务。如果方法使用 `@Transactional` 且没有显式声明 `rollbackFor`（或等价的 `rollbackForClassName`），同时存在受检异常从方法逃逸的路径，异常发生时前面已执行的数据库写入会被提交，造成部分成功/脏数据。

**候选信号（确定性）**

1. 方法（或类级别继承到的）`@Transactional` 未显式声明 `rollbackFor` / `rollbackForClassName`；
2. 方法签名 `throws` 受检异常，或方法体内捕获受检异常后重新抛出（包括通过辅助方法抛出）；
3. 对于 Spring 内部代理调用，需结合 TX-001 的结论判断注解是否真的生效。

**反向验证 / 不报条件**

- 方法没有受检异常逃逸路径：只抛出 `RuntimeException` / `Error`，或受检异常被捕获后不再抛出；
- 方法捕获受检异常后包装为 `RuntimeException` 再抛出（默认规则会回滚）；
- 全局事务配置（如 XML `<tx:advice>` 的 `rollback-for` 或自定义事务拦截器）已对对应方法配置了回滚受检异常，并有配置证据；
- 存在 `noRollbackFor` 明确包含该异常类型，或异常被捕获且业务明确不回滚（例如“日志失败不影响主流程”）；
- `@Transactional(rollbackFor = Exception.class)` 或 `rollbackForClassName` 已覆盖实际可能抛出的受检异常；
- 仅在签名写了 `throws` 但方法体不存在任何可逃逸的受检异常抛出路径（例如接口实现被迫声明 `throws IOException` 但实现中已处理）——Reviewer 应弃权。

**最小证据要求**

- `@Transactional` 注解行；
- 方法签名的 `throws` 行，或 `catch` / 重抛行；
- 若声称全局配置保护：配置项的行号与作用范围；
- 说明实际逃逸的异常类型及其受检性质（例如 `IOException`、自定义 `BizException extends Exception`）。

**正例（应产生候选，并应上报）**

```java
@Service
public class OrderImportService {

    private final OrderMapper orderMapper;
    private final ReportExporter reportExporter;

    public OrderImportService(OrderMapper orderMapper, ReportExporter reportExporter) {
        this.orderMapper = orderMapper;
        this.reportExporter = reportExporter;
    }

    @Transactional // 未声明 rollbackFor
    public void importOrder(Order order) throws IOException {
        orderMapper.insert(order);       // 已写入数据库
        reportExporter.export(order);    // 可能抛出受检异常 IOException
    }
}
```

问题：`reportExporter.export` 抛出 `IOException` 时，默认规则不回滚，`orderMapper.insert` 的结果会被提交。

**反例（hard negative，不应上报）**

```java
@Service
public class OrderImportService {

    private final OrderMapper orderMapper;
    private final ReportExporter reportExporter;

    public OrderImportService(OrderMapper orderMapper, ReportExporter reportExporter) {
        this.orderMapper = orderMapper;
        this.reportExporter = reportExporter;
    }

    @Transactional
    public void importOrder(Order order) throws IOException {
        try {
            reportExporter.export(order);
        } catch (IOException e) {
            log.warn("export report failed, continue import", e); // 业务明确：导出失败不影响导入
        }
        orderMapper.insert(order);
    }
}
```

反例说明：签名保留了 `throws IOException`（可能因为接口约定），但方法体内没有受检异常逃逸路径，且业务明确吞掉导出异常并继续提交；候选可能因签名触发，但 Reviewer 不应上报。评审时还需确认 `reportExporter` 没有以其他方式把受检异常抛出到方法外。

补充安全写法（不作为候选）：`@Transactional(rollbackFor = Exception.class)`；或默认 `@Transactional` 方法只抛出 `IllegalStateException` 等运行时异常。

---

### 3.3 MB-001 MyBatis 循环查询 N+1

- **默认级别**：`HIGH`
- **类别**：`persistence`
- **适用文件**：Java 源文件（Service / DAO 调用方）与 MyBatis XML Mapper。

**为什么是问题**

在循环、`forEach`、Stream 遍历中逐条调用 Mapper/DAO 查询方法，会把一次批量访问放大成 N+1 次数据库访问（1 次列表查询 + 每条记录 1 次子查询）。数据量稍大就会造成接口延迟骤增、数据库 QPS 放大、连接池被占满，是 Spring + MyBatis 项目中最常见也最容易被业务测试忽略的性能缺陷。MyBatis XML 的 `<collection select="...">` 嵌套查询同样会按父记录逐条执行子查询。

**候选信号（确定性）**

1. 循环结构（`for`、增强 `for`、`while`、`forEach`、Stream 的 `map`/`flatMap`/`filter` 等遍历回调）内部调用了 Mapper/DAO 查询方法：命名通常为 `select*`、`getById`、`list*`、`selectList`、`selectBy...`，或调用方是 `Mapper` / `Dao` / 继承 `BaseMapper` 的接口；
2. MyBatis XML 中出现 `<collection select="...">` 嵌套查询；`<association select="...">` 在 MVP 中可由 Reviewer 按同一机制判断，但规则候选信号以 `<collection select>` 为准；
3. 循环体中的调用需要能在 AST 中与 Mapper 方法/字段关联；无法确认时可以产生候选，由 Reviewer 查证符号。

**反向验证 / 不报条件**

- 循环内调用的是本地 `Map` / `List` / 缓存 / 纯内存计算，不是数据库查询；
- 循环之前已经批量查询，并在内存中按 key 组装（例如 `IN` 查询 + `groupingBy`）；
- 已用 `IN (...)` 批量查询或 Mapper 的批量方法替代循环内单条查询；
- 循环集合是固定常量且循环体不包含任何数据库调用（纯内存遍历）；
- 调用目标不是 MyBatis/DAO，而是普通业务方法（需确认没有隐藏的 DB 访问；若有，则仍应上报）。

**最小证据要求**

- 循环语句所在行（或 `forEach`/Stream 遍历行）；
- 循环内 DB 查询调用行；
- Mapper 方法/调用者符号信息（接口名、方法名；XML 嵌套查询则给出 `<collection select>` 与对应 statement）；
- 若声称安全：批量查询调用行与内存组装代码，或缓存/本地集合证据。

**正例（应产生候选，并应上报）**

```java
@Service
public class OrderQueryService {

    private final OrderMapper orderMapper;
    private final OrderItemMapper orderItemMapper;

    public List<Order> listOrders(Long userId) {
        List<Order> orders = orderMapper.selectByUserId(userId);
        for (Order order : orders) {
            // 候选：每个订单一次子查询，共 N+1 次数据库查询
            List<OrderItem> items = orderItemMapper.selectByOrderId(order.getId());
            order.setItems(items);
        }
        return orders;
    }
}
```

```xml
<!-- 候选：嵌套 select 会按父记录逐条执行子查询 -->
<resultMap id="orderWithItems" type="com.example.order.Order">
    <id property="id" column="id"/>
    <collection property="items" column="id" select="selectItemsByOrderId"/>
</resultMap>
```

**反例（hard negative，不应上报）**

```java
@Service
public class OrderQueryService {

    private final OrderMapper orderMapper;
    private final OrderItemMapper orderItemMapper;

    public List<Order> listOrders(Long userId) {
        List<Order> orders = orderMapper.selectByUserId(userId);
        if (orders.isEmpty()) {
            return orders;
        }
        List<Long> orderIds = orders.stream()
                .map(Order::getId)
                .toList();
        // 循环前批量查询并在内存中组装
        Map<Long, List<OrderItem>> itemMap = orderItemMapper.selectByOrderIds(orderIds)
                .stream()
                .collect(Collectors.groupingBy(OrderItem::getOrderId));
        orders.forEach(order ->
                order.setItems(itemMap.getOrDefault(order.getId(), List.of())));
        return orders;
    }
}
```

反例说明：循环只访问内存中的 `itemMap`/`List`，数据库访问发生在循环外的批量查询，不是 N+1。

---

### 3.4 MB-002 MyBatis `${}` SQL 注入

- **默认级别**：`CRITICAL`
- **类别**：`persistence`
- **适用文件**：MyBatis XML Mapper、Java 注解 SQL（`@Select`、`@Update`、`@Delete`、`@Insert` 等）。

**为什么是问题**

MyBatis 中 `#{}` 会使用 JDBC 预编译参数绑定，而 `${}` 是字符串直接替换，不经过预编译。若 `${}` 的值来自用户输入（查询参数、排序字段、表名、动态条件、`LIKE` 片段等），攻击者可以拼接任意 SQL，导致数据泄露、篡改甚至删库。尤其 `ORDER BY`、表名、列名等位置无法直接使用 `#{}`，容易被写成 `${}` 并直接透传请求参数，是最高风险场景。

**候选信号（确定性）**

1. MyBatis XML 的 SQL 文本中出现 `${...}`；
2. Java 注解 SQL 中出现 `${...}`；
3. 常见高风险位置包括 `ORDER BY ${...}`、`FROM ${...}`、`WHERE ... = '${...}'`、`LIKE '%${...}%'`、`<if>` 动态条件中的 `${...}`；
4. 规则只需识别 `${}` 出现位置并给出上下文，不必在规则阶段判断值来源。

**反向验证 / 不报条件**

- 替换值来自代码中的常量、枚举白名单映射，且经过显式校验（未知值被拒绝），不直接来自用户输入；
- 替换值完全由服务端生成（如服务端生成的固定表名/列名），需要代码或配置证据；
- 该 `${}` 不在 SQL 语义位置（需给出明确证据；例如仅出现在注释或非 SQL 文本中）；
- 确认实际执行的是 `#{}` 预编译绑定，不是 `${}` 拼接；
- **注意**：仅把变量改名为 `safeXxx`、仅做 `replace("'", "")` 这类字符过滤、或把请求参数简单转为 String 后传入 `${}`，都不算安全证据。白名单必须是完整映射（例如只允许 `createdAt -> created_at` 等固定集合），未知输入必须报错或回退默认值。

**最小证据要求**

- `${}` 所在 SQL 行（XML 或注解位置）；
- 参数来源证据：Controller/Service 入参如何流入该参数、是否有白名单映射 / 常量 / 枚举校验；
- 若声称安全：白名单定义与拒绝未知值的分支，或常量/服务端生成证据。

**正例（应产生候选，并应上报）**

```xml
<select id="searchOrders" resultType="com.example.order.Order">
    SELECT id, user_id, amount
    FROM orders
    WHERE status = #{status}
    ORDER BY ${sortColumn} ${sortDirection}
</select>
```

```java
public List<Order> search(String sortColumn, String sortDirection) {
    // 调用方直接把请求参数传入排序位置
    return orderMapper.searchOrders(sortColumn, sortDirection);
}
```

问题：`sortColumn` / `sortDirection` 若来自 HTTP 请求参数，可被拼接为任意 SQL 片段注入；`ORDER BY` 是典型高危位置。

**反例（hard negative，不应上报）**

```java
private static final Map<String, String> SORT_COLUMNS = Map.of(
        "createdAt", "created_at",
        "amount", "amount"
);

public List<Order> search(OrderQuery query) {
    String column = SORT_COLUMNS.get(query.getSortField());
    if (column == null) {
        throw new IllegalArgumentException("unsupported sort field");
    }
    String direction = "ASC".equalsIgnoreCase(query.getSortOrder()) ? "ASC" : "DESC";
    return orderMapper.searchOrders(column, direction);
}
```

```xml
<select id="searchOrders" resultType="com.example.order.Order">
    SELECT id, user_id, amount
    FROM orders
    WHERE status = #{status}
    ORDER BY ${sortColumn} ${sortDirection}
</select>
```

反例说明：XML 中仍出现 `${}`，但 `${sortColumn}` 只能取 `SORT_COLUMNS` 中的固定白名单值，未知值会抛出异常；`${sortDirection}` 只能是 `ASC` 或 `DESC` 常量。用户输入无法直接进入 SQL 文本，因此不应上报。Reviewer 需确认白名单不是被绕过（例如别处调用直接传用户参数进入同一 statement）。

---

### 3.5 CA-001 缓存穿透

- **默认级别**：`MEDIUM`
- **类别**：`cache`
- **适用文件**：Java 源文件（cache-aside 查询方法）。

**为什么是问题**

缓存穿透指查询**不存在的数据**：缓存中没有该 key，每次请求都会穿透到数据库；如果也没有空值缓存、短 TTL 空值或布隆过滤器等保护，恶意或异常流量可以用大量不存在的 ID 持续打到数据库，造成数据库压力过大。注意它针对的是“不存在/空结果”的 key，与 CA-002（热点 key 失效/击穿）不同。

**候选信号（确定性）**

1. 典型的 cache-aside 查询路径：先从缓存读 key → 未命中 → 查数据库 → 将结果写回缓存；
2. 代码只对非空结果回填缓存（未缓存 null/哨兵值），未见短 TTL 空值缓存、布隆过滤器或统一参数校验/缓存层保护；
3. 查询是按单个 key（例如 ID）点查，不是分页列表或固定常量字典查询。

**反向验证 / 不报条件**

- 已缓存 `null` 或哨兵值，并设置合理短 TTL（例如 1–5 分钟），读取时能正确识别空值；
- 有 BloomFilter / 布隆过滤器或统一的缓存保护组件拦截不存在的 key；
- 有充分的参数校验/合法性过滤，能在访问缓存与数据库前拦截非法/不存在的 ID（需有证据说明覆盖范围）；
- 不是按 key 单点查询（例如固定配置字典、列表查询），不适用本规则；
- 缓存层已经做了统一空值保护（需能定位到统一封装代码或配置）。

**最小证据要求**

- 缓存 miss 分支行；
- 数据库查询行；
- 写回缓存/空值处理行（或明确缺失空值处理的上下文）；
- 若声称安全：空值缓存/短 TTL、布隆过滤器、参数校验或缓存统一保护代码行。

**正例（应产生候选，并应上报）**

```java
public Product getProduct(Long id) {
    String key = "product:" + id;
    Product cached = (Product) redisTemplate.opsForValue().get(key);
    if (cached != null) {
        return cached;
    }
    Product product = productMapper.selectById(id);
    if (product != null) {
        redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
    }
    // 候选：不存在（null）的结果没有缓存，任意不存在的 id 每次都打到 DB
    return product;
}
```

**反例（hard negative，不应上报）**

```java
private static final Object NULL_SENTINEL = new Object(); // 需有支持该哨兵的序列化方案

public Product getProduct(Long id) {
    String key = "product:" + id;
    Object cached = redisTemplate.opsForValue().get(key);
    if (cached == NULL_SENTINEL) {
        return null;
    }
    if (cached != null) {
        return (Product) cached;
    }
    Product product = productMapper.selectById(id);
    if (product == null) {
        // 短 TTL 缓存空值，防止不存在的 id 反复穿透
        redisTemplate.opsForValue().set(key, NULL_SENTINEL, 2, TimeUnit.MINUTES);
        return null;
    }
    redisTemplate.opsForValue().set(key, product, 30, TimeUnit.MINUTES);
    return product;
}
```

反例说明：对空结果设置了短 TTL 空值缓存，不满足“未缓存空值且无保护”的条件。Reviewer 需要确认哨兵值能够被正确序列化/反序列化并在读取路径被识别，不能只看代码里出现了 `NULL_SENTINEL`。

---

### 3.6 CA-002 缓存击穿 / 热 key 重建风暴

- **默认级别**：`MEDIUM`
- **类别**：`cache`
- **适用文件**：Java 源文件（cache-aside 查询方法）。

**为什么是问题**

缓存击穿指某个**热点 key** 过期的瞬间，大量并发请求同时发现缓存 miss，并同时回源数据库重建缓存，造成数据库瞬时压力骤增、接口超时甚至雪崩。它与 CA-001 的区别是：这里 key 对应的是真实存在的数据，但重建路径没有互斥锁、逻辑过期或 singleflight 等并发控制。

**候选信号（确定性）**

1. 缓存 miss 后直接查询数据库并写回缓存；
2. 重建路径上未见分布式锁、本地锁、逻辑过期（逻辑过期时间 + 异步重建）或 singleflight 封装；
3. 结合上下文或配置可以判断该 key 可能是热点/高频访问对象（规则阶段可仅凭无互斥重建发出候选，由 Reviewer 确认热点语义）。

**反向验证 / 不报条件**

- 重建路径有互斥控制（如 Redisson/本地锁 + double-check、singleflight 封装、逻辑过期 + 异步重建）；
- 数据量固定且不是热点 key（例如极少变化的常量配置、非高频访问的数据）；
- 没有写回缓存（不走缓存重建路径）；
- 缓存永远不失效（对本规则而言不会发生过期重建；但如果存在一致性问题由 CA-003 等其他规则处理）；
- 若使用锁，需确认锁在重建期间确实生效且释放正确；是否使用 Redisson `RLock` 与 LK-001 的误报边界一致。

**最小证据要求**

- `miss → 查 DB → 写缓存` 的调用序列行；
- 锁/逻辑过期/singleflight 是否存在及位置的证据；
- 若声称安全：锁获取与二次检查代码、逻辑过期字段与异步重建代码，或“非热点”的上下文证据。

**正例（应产生候选，并应上报）**

```java
public Product getHotProduct(Long id) {
    String key = "hot:product:" + id;
    Product cached = (Product) redisTemplate.opsForValue().get(key);
    if (cached != null) {
        return cached;
    }
    // 候选：热点 key 过期瞬间，大量并发请求同时回源并重建缓存
    Product product = productMapper.selectById(id);
    redisTemplate.opsForValue().set(key, product, 10, TimeUnit.MINUTES);
    return product;
}
```

**反例（hard negative，不应上报）**

```java
public Product getHotProduct(Long id) {
    String key = "hot:product:" + id;
    Product cached = (Product) redisTemplate.opsForValue().get(key);
    if (cached != null) {
        return cached;
    }
    String lockKey = "lock:hot:product:" + id;
    RLock lock = redissonClient.getLock(lockKey);
    lock.lock();
    try {
        cached = (Product) redisTemplate.opsForValue().get(key); // double-check
        if (cached != null) {
            return cached;
        }
        Product product = productMapper.selectById(id);
        redisTemplate.opsForValue().set(key, product, 10, TimeUnit.MINUTES);
        return product;
    } finally {
        lock.unlock();
    }
}
```

反例说明：重建路径使用了分布式锁并做了二次检查，同一时刻只有一个请求回源，其他请求等待后从缓存读取，不属于无互斥重建。逻辑过期 + 异步重建、singleflight 同理视为安全；本地 `synchronized` 是否安全需结合部署实例数由 Reviewer 判断（多实例部署时本地锁不能阻止跨实例并发回源）。

---

### 3.7 CA-003 缓存与数据库不一致

- **默认级别**：`HIGH`
- **类别**：`cache`
- **适用文件**：Java 源文件（更新业务方法）与相关缓存配置。

**为什么是问题**

更新数据库后如果没有删除或更新对应缓存，读请求会在缓存 TTL 内继续返回旧数据；如果先写缓存后写数据库，数据库写失败时会在缓存中留下“数据库里不存在的新值”，同样产生脏读。两种路径都会造成缓存与数据库不一致，在订单、库存、价格、余额等业务中会引发错误决策或用户投诉。

**候选信号（确定性）**

1. 方法更新了数据库（`update*`、`save*`、`delete*` 等写操作），但同一方法/可确认的事务回调内未见删除或更新对应缓存的调用（`delete`、`@CacheEvict`、`@CachePut`、`CacheManager` 等）；
2. 方法先写缓存（`set`/`put`）再写数据库，且未见事务提交后回调、延迟双删或删除重试机制；
3. 结合上下文能够关联到该数据存在缓存（例如同一服务有 `@Cacheable` 的读取方法或明确的 key 规则）。

**反向验证 / 不报条件**

- 存在对应的 `@CacheEvict` / `@CachePut` / `CacheManager` 删除/更新调用，且缓存名称与 key 对应正确；
- 通过事务提交后事件删除缓存（例如 `TransactionSynchronization#afterCommit`、`@TransactionalEventListener(phase = AFTER_COMMIT)`）；
- 被更新的数据本来就不在该缓存中（例如该缓存只存其他实体、或缓存维度不同）；
- 有明确证据的延迟双删 + 失败重试机制，且覆盖并发读写窗口；
- 只读方法或缓存与数据库之间不存在可观察的对应关系。

**最小证据要求**

- 数据库更新调用行；
- 缓存删除/写入调用行，或能够说明缺失的更新方法/上下文证据；
- 事务边界与缓存操作顺序（是否在事务提交前/后）；
- 若声称安全：对应缓存失效代码/注解与事务后置回调、延迟双删重试逻辑。

**正例（应产生候选，并应上报）**

```java
@Service
public class ProductService {

    private final ProductMapper productMapper;

    public ProductService(ProductMapper productMapper) {
        this.productMapper = productMapper;
    }

    @Cacheable(cacheNames = "product", key = "#id")
    public Product getProduct(Long id) {
        return productMapper.selectById(id);
    }

    @Transactional(rollbackFor = Exception.class)
    public void updatePrice(Long productId, BigDecimal price) {
        productMapper.updatePrice(productId, price);
        // 候选：数据库已更新，但缓存 product::{productId} 没有被删除或更新
    }
}
```

另一种正例变形：先 `redisTemplate.opsForValue().set("product:" + id, newValue)` 再调用 `productMapper.updateById(...)`，且没有事务提交后删除/延迟双删；数据库写失败时缓存会留下新值，同样应由本规则上报。

**反例（hard negative，不应上报）**

```java
@Transactional(rollbackFor = Exception.class)
public void updatePrice(Long productId, BigDecimal price) {
    productMapper.updatePrice(productId, price);
    TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
        @Override
        public void afterCommit() {
            cacheService.deleteProduct(productId); // 事务提交后再删除缓存
        }
    });
}
```

反例说明：更新数据库后，在事务提交完成后删除对应缓存，符合安全模式；Reviewer 需确认 `cacheService.deleteProduct` 的 key 与读取缓存使用的 key 一致（同为 `product:{id}`），且确实注册在事务同步器上。若只写了 `@CacheEvict` 但缓存名或 key 不匹配，仍应上报。

---

### 3.8 LK-001 手写 Redis 分布式锁缺陷

- **默认级别**：`HIGH`
- **类别**：`lock`
- **适用文件**：Java 源文件（Redis 分布式锁实现或明显手写锁逻辑）。

**为什么是问题**

手写 Redis 锁常见三类问题：

1. **解锁不校验 owner**：线程 A 的锁因业务超时自动过期，线程 B 获得同一把锁；A 执行完直接 `DEL`，删掉了 B 的锁，导致互斥失效、并发修改数据；
2. **没有设置过期时间**：持有锁的进程崩溃后锁永远不会释放，后续请求永久阻塞（死锁）；
3. **解锁不在 `try/finally`**：业务抛异常时锁未释放，只能等到过期或永久占用。

**候选信号（确定性）**

1. 使用 `SETNX` / `setIfAbsent` 加锁后，使用普通 `DEL` / `delete` 解锁，未在解锁前比较锁的 owner/token；
2. 加锁时未设置过期时间；
3. 解锁调用不在 `try/finally`（或等价的 guaranteed finally 结构）中；
4. 锁的 owner 为固定常量（如 `"1"`），即使有比较也无法区分持有者。

**反向验证 / 不报条件**

- 使用 Redisson `RLock.lock()/unlock()`：`unlock()` 内部校验持有者，未指定 `leaseTime` 时默认 watchdog 自动续期——**不要仅因没有显式过期时间或没有手写 owner 校验而上报**；
- 手写锁使用 Lua 脚本“比较 owner 后原子删除”（`GET` 比较 + `DEL` 在同一脚本中），加锁时设置了 TTL 和唯一 token，并在 `finally` 中执行解锁；
- 使用的锁 API 本身保证原子释放且带过期时间（需能定位到方法实现或文档/索引证据）；
- 若为其他组件的内置锁（如数据库行锁）不适用本规则。

**最小证据要求**

- 加锁调用行及关键参数（key、value/owner、TTL）；
- 解锁调用行；
- 若声称安全：Redisson 类型与 `lock/unlock` 配对证据，或 Lua 脚本 + 唯一 token + TTL 的完整证据；
- 若为工具类封装：锁方法定义/实现的证据（检索或工具查证），不能只看调用方。

**正例（应产生候选，并应上报）**

```java
public void executeWithLock(String key) {
    Boolean locked = redisTemplate.opsForValue()
            .setIfAbsent(key, "1", 10, TimeUnit.SECONDS); // 固定 value，无法区分持有者
    if (!Boolean.TRUE.equals(locked)) {
        throw new IllegalStateException("lock busy");
    }
    try {
        business();
    } finally {
        redisTemplate.delete(key); // 候选：未校验 owner，可能删掉别人的锁
    }
}
```

其他同规则候选形态：`setIfAbsent(key, owner)` 不带 TTL；解锁写在方法末尾而不是 `finally` 中。

**反例（hard negative，不应上报）**

```java
public void executeWithLock(Long orderId) {
    RLock lock = redissonClient.getLock("lock:order:" + orderId);
    lock.lock(); // 未指定 leaseTime：默认 watchdog 自动续期
    try {
        business(orderId);
    } finally {
        if (lock.isHeldByCurrentThread()) {
            lock.unlock(); // Redisson 内部校验并原子释放当前线程持有的锁
        }
    }
}
```

反例说明：Redisson `RLock` 自带持有者校验与 watchdog，符合安全条件，不应仅因为代码里没有显式 `expire` 或 Lua 脚本就上报。若使用的是对 `RLock` 的不当封装（例如绕过 `unlock()` 直接 `redisTemplate.delete(lockKey)`），则仍应按手写解锁上报。

手写安全解锁示例（用于确认规则边界）：

```java
private static final DefaultRedisScript<Long> UNLOCK_SCRIPT = new DefaultRedisScript<>(
        "if redis.call('get', KEYS[1]) == ARGV[1] then " +
        "return redis.call('del', KEYS[1]) else return 0 end",
        Long.class);

// 加锁：token = UUID.randomUUID().toString()
// setIfAbsent(key, token, 30, TimeUnit.SECONDS)
// finally: redisTemplate.execute(UNLOCK_SCRIPT, List.of(key), token)
```

前提是 token 唯一、TTL 合理、Lua 比较与删除原子执行。

---

### 3.9 MQ-001 消息消费不幂等

- **默认级别**：`HIGH`
- **类别**：`messaging`
- **适用文件**：Java 源文件（MQ 消费者）及可关联的 Mapper XML / DDL。

**为什么是问题**

RabbitMQ、Kafka、RocketMQ 等消息中间件在真实部署中通常提供至少一次（at-least-once）投递语义：消费者处理成功但 ack 丢失、网络抖动、消费者重启、重试队列重投等都会造成同一条消息被再次消费。如果消费入口执行数据库写入或外部副作用（发券、加积分、扣余额、发通知）而没有幂等保护，重复消费会重复扣款/发券/加积分，造成资损或数据错误。

**候选信号（确定性）**

1. 方法上有 `@RabbitListener`、`@KafkaListener`、`@RocketMQMessageListener` 等消费入口注解；
2. 方法体（或直接调用的业务方法）包含数据库写操作（`insert*`、`update*`、`delete*`、扣减/增加等）或外部副作用（调用发券/支付/通知服务）；
3. 方法及可关联上下文中未见幂等键、去重表、唯一约束、状态机校验或天然的幂等操作。

**反向验证 / 不报条件**

- 消费逻辑天然幂等：覆盖写（`set`/upsert）、状态单向推进（仅允许 `A → B` 且重复执行结果相同）、重复执行结果完全一致；
- 有幂等键/去重表/唯一索引/消息 ID 去重，且能定位到去重写入或唯一约束证据（例如 `(consumer, message_id)` 唯一索引、业务唯一键 `order_id`）；
- 只读或只记录日志，不产生需要幂等的副作用；
- 框架层已保证去重且可证实（例如明确的框架/中间件去重配置和文档证据）；
- 若代码中有幂等检查但存在 check-then-act 竞态（例如先查去重表再插入但无唯一约束），仍应按实际风险上报或至少由 Reviewer 结合 CC-002 复核。

**最小证据要求**

- 监听入口行（注解与方法声明）；
- 写操作/外部副作用调用行；
- 若声称安全：幂等检查、去重表写入、唯一索引/DDL、状态机检查或天然幂等操作的证据；若无法看到 DDL，Reviewer 用工具查证或说明缺失。

**正例（应产生候选，并应上报）**

```java
@Component
public class OrderPaidConsumer {

    private final PointMapper pointMapper;
    private final CouponMapper couponMapper;

    @RabbitListener(queues = "order.paid") // 消费入口
    public void onMessage(OrderPaidMessage message) {
        // 候选：重复投递时会重复加积分、重复发券
        pointMapper.addPoints(message.getUserId(), message.getPoints());
        couponMapper.insert(new CouponRecord(message.getCouponId(), message.getUserId()));
    }
}
```

**反例（hard negative，不应上报）**

```java
@Component
public class OrderPaidConsumer {

    private final MessageDedupMapper messageDedupMapper;
    private final PointMapper pointMapper;

    @RabbitListener(queues = "order.paid")
    public void onMessage(OrderPaidMessage message) {
        // message_dedup 表上有唯一索引 (consumer, message_id)
        int inserted = messageDedupMapper.insertIfAbsent("order.paid", message.getMessageId());
        if (inserted == 0) {
            return; // 已处理过，幂等返回
        }
        pointMapper.addPoints(message.getUserId(), message.getPoints());
    }
}
```

反例说明：消费前通过唯一幂等记录判重，重复消息不会再次执行副作用。Reviewer 需要确认去重表的唯一键确实存在（Mapper XML、DDL 或代码注释中的建表证据不算唯一依据，最好能通过检索或工具确认），并且去重记录与业务写入在一致性上可接受（例如同一事务或先落去重再执行）。如果只是“先 `select` 再 `insert`”而无唯一约束，不能直接视为安全。

---

### 3.10 CC-001 线程池无界 / 缺少保护

- **默认级别**：`HIGH`
- **类别**：`concurrency`
- **适用文件**：Java 源文件（线程池创建/配置）。

**为什么是问题**

`Executors.newFixedThreadPool` 和 `Executors.newSingleThreadExecutor` 使用无界队列，任务堆积时可能耗尽堆内存；`Executors.newCachedThreadPool` 最大线程数近似无限，突发流量下可能创建大量线程导致上下文切换和 OOM。直接使用 `ThreadPoolExecutor` 时，若使用无界队列、允许无限最大线程，或没有合理的拒绝策略，同样会在高峰期把问题从“慢”放大成“服务不可用”。

**候选信号（确定性）**

1. 调用 `Executors.newFixedThreadPool(...)`、`Executors.newSingleThreadExecutor(...)`、`Executors.newCachedThreadPool(...)`；
2. 构造 `ThreadPoolExecutor` 时使用无界队列（如无容量参数的 `LinkedBlockingQueue`、`PriorityBlockingQueue` 等）、`maximumPoolSize` 为 `Integer.MAX_VALUE` 或等价的无界值；
3. 构造 `ThreadPoolExecutor` 时缺少拒绝策略的明确配置（按规则卡片口径产生候选，由 Reviewer 结合默认策略与业务影响确认；若使用 5 参数构造器，Java 默认 `AbortPolicy` 存在，但不能凭空认定业务已接受拒绝行为，需看上下文）。

**反向验证 / 不报条件**

- 线程池配置为：有界队列（明确容量）+ 有界线程数 + 自定义/明确的拒绝策略 + 命名或可识别的 `ThreadFactory`；
- Java 21 虚拟线程执行器（如 `Executors.newVirtualThreadPerTaskExecutor()`）按场景豁免（需确认项目运行在支持的 JDK 上；若下游资源需要并发限流，另行评估其他规则）；
- 代码只是获取已有 Bean 的线程池（例如 `@Autowired ThreadPoolTaskExecutor`），并不是创建新线程池；
- 线程池来自经过审计的统一基础设施配置且关键参数有界（需给出配置证据）。

**最小证据要求**

- 线程池构造行与关键参数（core/max/queue/handler/ThreadFactory）；
- 或者 `Executors` 工厂方法调用行；
- 如字段注入或配置类提供：配置类/字段声明证据。

**正例（应产生候选，并应上报）**

```java
// 候选 1：固定线程数 + 无界队列
private final ExecutorService executor = Executors.newFixedThreadPool(8);

// 候选 2：无界队列 + 无界最大线程
private final ExecutorService importExecutor = new ThreadPoolExecutor(
        2, Integer.MAX_VALUE, 60, TimeUnit.SECONDS, new LinkedBlockingQueue<>());
```

**反例（hard negative，不应上报）**

```java
private final ExecutorService importExecutor = new ThreadPoolExecutor(
        4, 8, 60, TimeUnit.SECONDS,
        new ArrayBlockingQueue<>(200), // 有界队列
        new ThreadFactory() {
            private final AtomicInteger index = new AtomicInteger();

            @Override
            public Thread newThread(Runnable r) {
                return new Thread(r, "order-import-" + index.incrementAndGet());
            }
        },
        new ThreadPoolExecutor.CallerRunsPolicy()); // 明确的拒绝策略
```

反例说明：有界队列 + 有界线程数 + 明确拒绝策略 + 命名线程工厂，不触发本规则。如果只是注入了某个 `ThreadPoolTaskExecutor` Bean，且 Bean 配置有界，也属于安全情形。

---

### 3.11 CC-002 check-then-act 并发竞态

- **默认级别**：`HIGH`
- **类别**：`concurrency`
- **适用文件**：Java 源文件（业务状态检查与更新方法）及关联 SQL/XML。

**为什么是问题**

“先查询检查条件，再在下一步更新/插入”的两个操作如果不是原子的，并发请求可能同时通过检查：例如两个线程都读到库存为 1，都执行扣减，最终库存变成 -1（超卖）；两个请求都查到余额足够，都执行扣减，造成负余额；两个请求都查到订单不存在，都插入重复订单。缺少原子条件更新、锁或版本号时，这类竞态在高并发下必然发生，只是频率问题。

**候选信号（确定性）**

1. 方法中先查询库存/余额/状态/订单是否存在（如 `select*`、`getById`、`count*`、`exists*`）；
2. 在 Java 代码中基于查询结果做条件判断（如 `if (stock > 0)`、`if (balance.compareTo(amount) >= 0)`、`if (order == null)`）；
3. 随后执行更新/扣减/插入，且未见原子条件更新、分布式锁/本地锁/CAS/版本号、`SELECT ... FOR UPDATE` 或唯一约束等保护；
4. 查询、判断、写入位于同一业务方法中，面向可能并发的请求。

**反向验证 / 不报条件**

- 使用原子条件更新：`UPDATE ... WHERE stock > 0`、`UPDATE ... SET balance = balance - ? WHERE balance >= ?` 并检查影响行数；
- 使用 CAS / 乐观锁（版本号字段、`compareAndSet`）且更新时校验版本；
- 使用 `synchronized`、Redisson/Redis 分布式锁、Redis Lua 原子扣减等互斥机制，且锁范围覆盖检查 + 更新；
- 使用 `SELECT ... FOR UPDATE` 且确认事务生效、查询条件命中索引（避免锁表/锁范围过大）；
- 幂等覆盖或单线程场景（例如启动时单线程初始化、不可并发的调度任务，且有上下文证据）；
- 数据库唯一约束保护“检查存在再插入”的重复插入（需 DDL/迁移证据，且唯一键与业务键一致）。

**最小证据要求**

- 检查条件所在行；
- 后续更新/插入语句行；
- 若声称安全：原子 SQL 的条件与影响行数判断、锁代码与范围、CAS/版本号字段、`FOR UPDATE` 与事务/索引证据，或唯一约束证据；
- 说明检查与写入之间缺少原子性的具体路径。

**正例（应产生候选，并应上报）**

```java
@Transactional(rollbackFor = Exception.class)
public void deductStock(Long skuId) {
    Stock stock = stockMapper.selectBySkuId(skuId);
    if (stock.getCount() > 0) { // 候选：并发请求可能同时通过该检查
        stockMapper.updateCount(skuId, stock.getCount() - 1);
    }
}
```

问题：两个并发请求都读到 `count = 1`，都通过检查并写入 `0`，实际卖出 2 件但库存只扣了 1 次（或按计算值覆盖）。

**反例（hard negative，不应上报）**

```xml
<update id="decreaseIfEnough">
    UPDATE stock
    SET count = count - #{quantity}
    WHERE sku_id = #{skuId}
      AND count &gt;= #{quantity}
</update>
```

```java
int updated = stockMapper.decreaseIfEnough(skuId, 1);
if (updated == 0) {
    throw new BizException("库存不足");
}
```

反例说明：把条件判断与扣减合并为一条原子条件更新，通过影响行数判断是否成功，不会出现先读后写竞态。注意检查是否在事务中、影响行数是否被正确判断；仅写 `UPDATE ... WHERE count >= ?` 但不看返回值仍可能漏掉“库存不足但方法继续执行”的业务分支（那是另一类逻辑问题，不触发本规则）。

---

### 3.12 SE-001 Long ID 序列化为 JSON 数字

- **默认级别**：`MEDIUM`
- **类别**：`serialization`
- **适用文件**：Java 源文件（Controller 返回的 DTO/VO，以及返回类型/全局 Jackson 配置）。

**为什么是问题**

JavaScript 的 `Number` 只能精确表示到 `2^53 - 1`（`9007199254740991`，16 位数字）。Java 的 `Long` 是 64 位，常见雪花算法 ID（如 MyBatis-Plus 默认 `ASSIGN_ID`）通常为 19 位十进制数，远超 JS 安全整数范围。如果 Controller 返回的 DTO/VO 中 `Long`/`long` 类型的 ID 字段被 Jackson 默认序列化为 JSON 数字，前端解析时末位会失真，导致按 ID 查询/更新时命中错误数据或查不到数据。

**候选信号（确定性）**

1. Controller（`@RestController` / `@Controller` + `@ResponseBody`）返回类型中包含 DTO/VO 类；
2. 该 DTO/VO 中存在 `Long`/`long` 类型的 ID 字段（字段名如 `id`、`*Id`、`orderId`、`userId` 等）；
3. 该字段及其声明类未见转字符串的 Jackson 注解，且未发现生效的全局 `Long → String` 序列化配置。

**反向验证 / 不报条件**

- ID 字段已经是 `String` 类型；
- 字段有 `@JsonSerialize(using = ToStringSerializer.class)`、`@JsonFormat(shape = JsonFormat.Shape.STRING)` 等转字符串注解；
- 全局配置已把 `Long`/`long` 序列化为 `String`（如 `Jackson2ObjectMapperBuilderCustomizer` 的 `serializerByType(Long.class, ToStringSerializer.instance)`），且确认对当前 MVC 的 `ObjectMapper` 生效；
- 该 `Long` 不是 ID（例如计数、时间戳、金额分），或接口不返回 JSON（文件下载、页面渲染、非 HTTP 接口等）。

**最小证据要求**

- DTO/VO 字段声明与返回类型所在行；
- Controller 返回该类型的方法行；
- 若声称安全：转字符串注解、全局 Jackson 配置及其生效范围证据；
- 说明该字段是 ID 且接口返回 JSON。

**正例（应产生候选，并应上报）**

```java
public class OrderVO {
    private Long orderId; // 雪花 ID，超过 2^53 - 1，JSON 数字会丢精度
    private Long userId;
    // getters / setters 省略
}

@RestController
@RequestMapping("/api/orders")
public class OrderController {

    @GetMapping("/{id}")
    public OrderVO getOrder(@PathVariable Long id) {
        return orderService.getOrderVO(id);
    }
}
```

**反例（hard negative，不应上报）**

```java
public class OrderVO {

    @JsonSerialize(using = ToStringSerializer.class)
    private Long orderId;

    @JsonFormat(shape = JsonFormat.Shape.STRING)
    private Long userId;

    private String merchantId; // 已是字符串
    private Long totalCount;   // 计数，不是 ID 字段
}
```

另一种安全情形是全局配置（需确认对返回该 VO 的 `ObjectMapper` 生效）：

```java
@Bean
public Jackson2ObjectMapperBuilderCustomizer longToStringCustomizer() {
    return builder -> builder.serializerByType(Long.class, ToStringSerializer.instance);
}
```

反例说明：ID 字段已明确序列化为字符串，`totalCount` 虽然是 `Long` 但属于计数而不是 ID，不触发本规则。Reviewer 不能只看字段名带 `Id` 就放过，必须确认实际返回路径确实由 Spring MVC 序列化为 JSON。

---

## 4. Hard Negative 速查（供 T1-5 测试设计）

每条规则在 T1-5 至少要有 3 个正例 + 3 个反例测试，反例至少覆盖下表中的对应模式。

| Rule ID | 必须覆盖的 hard negative 模式 |
|---|---|
| `TX-001` | self 代理 / `ApplicationContext.getBean` 调用；AspectJ 织入配置；外层已有事务且内层仅默认 `REQUIRED` 无独立语义；跨 Bean 调用 |
| `TX-002` | 只抛运行时异常；受检异常被捕获后未再抛出；显式 `rollbackFor = Exception.class`；全局 `rollback-for` 配置；`noRollbackFor` 明确语义 |
| `MB-001` | 循环访问本地 Map/List/缓存；循环前批量 `IN` 查询并在内存组装；固定常量纯内存遍历；非 Mapper 的普通方法调用 |
| `MB-002` | 白名单/枚举映射后的 `${}`；常量/服务端生成值；`#{}` 预编译位置；非 SQL 位置的 `${}`（需有证据） |
| `CA-001` | 空值/哨兵值短 TTL 缓存；布隆过滤器；统一参数校验拦截非法 ID；非单 key 查询 |
| `CA-002` | 分布式锁 + double-check；逻辑过期 + 异步重建；singleflight；固定非热点数据；不写回缓存或缓存永不失效 |
| `CA-003` | 事务提交后删除缓存；`@CacheEvict`/`@CachePut` 且 key 正确；延迟双删 + 重试；缓存本来不存该数据 |
| `LK-001` | Redisson `RLock.lock()/unlock()`（含 watchdog，不误报）；Lua 比较 owner 后删除 + TTL + finally；封装锁 API 本身原子安全 |
| `MQ-001` | 唯一幂等表/唯一索引；消息 ID 去重；天然幂等（覆盖写、状态 A→B）；只读/只记日志；框架层去重且有证据 |
| `CC-001` | 有界队列 + 有界线程数 + 明确拒绝策略 + ThreadFactory；注入已有有界 Bean；Java 21 虚拟线程执行器豁免场景 |
| `CC-002` | 原子条件更新 + 影响行数判断；乐观锁/CAS；Redisson/Redis Lua 原子扣减；`SELECT ... FOR UPDATE`（事务 + 索引命中）；唯一约束兜底重复插入 |
| `SE-001` | 已是 `String`；`@JsonSerialize(using = ToStringSerializer.class)`；`@JsonFormat(shape = STRING)`；生效的全局 Long→String 配置；非 ID 的 Long |

---

## 5. 与标注和评测的衔接

- **默认级别固定**：`docs/eval-rubric.md` 中标签的 `severity` 必须使用本文档的默认级别；finding 输出的 `severity` 也必须与默认级别一致，否则不匹配任何标签。
- **标签必须落在新增/修改行**：只有由本次 diff 的新增/修改行引入或实质改变的缺陷才可标注；标签区间应尽量最小化，覆盖缺陷核心行，`line_start` 必须是新增/修改行。
- **同规则多处独立缺陷**：同一 case 内同一规则如果有两个独立位置，分别打两条标签；一个 finding 只能匹配一条标签。
- **规则重合**：同一段代码可能符合多条规则（例如 CA-001 与 CA-002 都基于 miss 回源），只有每条规则各自的条件都成立时才为该规则打标签；不得把同一条泛泛的“缓存写法不好”重复计为多个标签。
- **不是缺陷不标注**：仅写“看起来不好”“可能有风险”“建议优化”的代码不进入正样本；违反规则卡片明确边界但无法给出具体缺陷机制的，也不标注。
- **测试集隔离**：评测标签与规则测试（fixtures）分开计分；具体匹配容差、指标公式、split 与 test 冻结规则见 [eval-rubric.md](eval-rubric.md)。

---

## 6. 已知边界与后续版本

MVP 只覆盖上述 12 条规则与明确列出的候选信号/不报条件，以下内容不在 MVP 自动检测范围（可作为面试中的“已知边界与下一步”，不要写成已实现）：

- 更复杂的 AOP 代理链、自定义事务管理器或 AspectJ 织入的静态判定（MVP 只要求能通过配置证据由 Reviewer 判断）；
- `<association select>` 嵌套查询的完整自动检测（MVP 候选以 `<collection select>` 为准，Reviewer 可辅助判断）；
- 除 RabbitMQ/Kafka/RocketMQ 注解监听外的自定义监听容器、消息重试队列与死信队列语义；
- `SETNX` + `EXPIRE` 两步非原子加锁、锁续期实现细节等更细的锁实现审查；
- 微服务跨服务事务、Seata/TCC、分库分表场景下的事务语义扩展；
- Kotlin、React/前端 JSON 消费端、非 Spring MVC 的序列化配置。

---

## 7. 变更记录

| 版本 | 日期 | 变更内容 |
|---|---|---|
| v0.1 | 2026-12-18 | 初稿：冻结 12 条规则的 ID、默认级别、候选信号、反向验证/不报条件、最小证据要求、正反例与 hard negative 速查；供 T0-2/T1-2/T1-3/T1-5 使用。 |
