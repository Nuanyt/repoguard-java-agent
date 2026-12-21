# 数据集仓库清单（T0-4）

> 核验日期：2026-12-18
> 状态：shortlist 已确认；T1-3 已完成基准集 v0（50 条受控合成补丁）并冻结 test split；T5-6 已扩容为基准集 v1.0（120 条：70 正 / 50 负，dev 72 / val 24 / test 24，5 仓库、60 合成 PR 切片组），见 `eval/README.md`、`eval/freeze_v0.json` 与 `eval/freeze_v1.json`。数据集仍为受控合成补丁，未复制第三方源码；没有执行任何候选仓库的构建或业务代码。

## 1. 选择原则

- 只选许可证清晰的公开仓库：Apache-2.0 / MIT；**不选**无 LICENSE、GPL、AGPL 仓库。
- 只选未发现真实密钥或非占位凭据的仓库；扫描到凭据的候选直接排除，且不在文档中记录具体值。
- 技术栈以 Java / Spring Boot / MyBatis 为主，能覆盖 12 条规则中的事务、MyBatis、缓存、锁/MQ、并发、序列化信号。
- 数据集只保留固定 `base_sha` / `head_sha`、diff/patch 和必要代码片段，**不把完整第三方仓库提交进 RepoGuard**。
- 按 PR/仓库切分 split；holdout test 仓库固定 commit，开发调参期不使用 test。
- 自有仓库 `local-life-service` 的脱敏快照已核验并登记在 §4.1；制样前仍只抽取与 case 相关的最小片段并按 §7 脱敏。

## 2. 总览

| 角色 | 仓库 | 分支 | 固定 commit | 许可证 | 状态 |
|---|---|---|---|---|---|
| Dev（自有） | `local-life-service` 脱敏私有快照 | 无（非 git 快照） | 快照 hash 见 §4.1 | 自有作品（MIT） | 核验通过 |
| Dev（公开 #1） | [macrozheng/mall](https://github.com/macrozheng/mall) | `master` | `dcaa93b3150352e5044708d7211b5bed0af4509f` | Apache-2.0 | 核验通过 |
| Dev（公开 #2） | [baomidou/mybatis-plus-samples](https://github.com/baomidou/mybatis-plus-samples) | `master` | `2f143ddfcf92d0a71d1241d1bb32d7c4185a6f2e` | Apache-2.0 | 核验通过 |
| Dev 扩展 #3 | [itwanger/paicoding](https://github.com/itwanger/paicoding) | `main` | `8ac66fa76bcfff769d37764128aed658a81f4675` | Apache-2.0 | 核验通过 |
| Dev 扩展 #4 | [linhaojun857/aurora](https://github.com/linhaojun857/aurora) | `master` | `07e9524caacf6ceb021f3408e73f900f230d05f2` | Apache-2.0 | 核验通过 |
| Holdout Test #1 | [yangzongzhuan/RuoYi-Vue](https://github.com/yangzongzhuan/RuoYi-Vue) | `master` | `e7e155063cfd8d6993625835b5bd3910260cc981` | MIT | 核验通过，冻结 |
| Holdout Test #2 | [Heeexy/SpringBoot-Shiro-Vue](https://github.com/Heeexy/SpringBoot-Shiro-Vue) | `master` | `170e06aec4f118e2cb9ba0ae995f7b341806ddf1` | MIT | 核验通过，冻结 |

## 3. 核验方法

1. 通过 GitHub API 核对仓库元数据、默认分支、`license.spdx_id` 与最近提交时间。
2. 使用 `git clone --depth 1` 在临时目录浅克隆（Windows 下加 `-c http.sslBackend=schannel`），记录 HEAD commit SHA。
3. 本地检查 `LICENSE`、`pom.xml`（Spring Boot / Java / MyBatis 版本、模块）、`README.md` 与 `application*.yml` 等配置模板。
4. 使用模式扫描检查高置信密钥（例如私钥块、常见云厂商 AccessKey / token 前缀），并对疑似凭据字段做人工脱敏复核；扫描通过不等于代码绝对安全，正式制样文本前仍需按 §7 脱敏。
5. 只统计规则相关信号（`@Transactional`、Mapper XML、`${}`、Redis/Redisson、MQ、线程池、`@Cacheable`、Long 字段、循环等），不做构建、不运行业务代码、不执行数据库脚本。

## 4. Dev 仓库

### 4.1 自有仓库：`local-life-service`（脱敏快照，Dev 自有）

- 来源路径：`C:\Users\zhangsy\Desktop\local-life-service-main\local-life-service-main`（用户提供的脱敏目录，非 git 仓库）。
- 许可证/归属：MIT（`LICENSE`：Copyright (c) 2026 Nuanyt），作者自有作品。
- 技术栈：Java 8、Spring Boot `2.7.3`、Maven 多模块；MyBatis-Plus `3.5.3.1`、MyBatis Spring `2.2.0`、Druid `1.2.1`、Redisson `3.17.7`、jjwt `0.9.1`、阿里云 OSS SDK `3.10.2`；MySQL 8.0、Redis 5.0（`rateLimit.lua` / `seckill.lua`）、Docker Compose。
- 模块：`sky-common`、`sky-pojo`、`sky-server`；入口 `sky-server/src/main/java/com/sky/SkyApplication.java`。
- 文件规模：全目录 286 个文件，248 个 Java（其中 `src/main/java` 245 个、`src/test/java` 3 个）、18 个 XML（4 个 pom + 14 个 Mapper XML）、6 个 SQL（`docs/sql/` 建表/索引/演示种子脚本）、3 个 yml、1 个 `.env.example`、1 个 xlsx 模板、2 个 Lua 脚本。
- 规则信号（Java 248 个文件、Mapper XML 14 个）：`@Transactional` 8 个文件 / 15 处；Redis/Redisson 相关 30 个文件，其中 `Redisson` / `RLock` 24 处；`@RabbitListener` / Kafka / RocketMQ 0；`Executors` / `ThreadPoolExecutor` / `CompletableFuture` 1 个文件；`@Cacheable` / `@CacheEvict` / `@CachePut` 0；`@Async` 0；Long id 字段 105 个；循环 60 处；Mapper XML `${}` 0 处、`<select>` 26 处。适合覆盖事务、缓存/锁、并发（Redisson/Lua）、Long 序列化等规则信号。
- 安全核验（2026-12-18）：
  - 高置信密钥模式扫描（私钥块、常见云 AccessKey/Token 前缀等）0 命中；未发现 `.env`、`target/`、`.idea`、日志、jar/class、pem/p12/jks 等敏感或构建产物；
  - 配置值均为环境变量占位符或 `change_me_*` / `your-*` 等模板值（`application.yml`、`application-prod.yml`、`application-dev.yml.example`、`.env.example`），JWT 两个 key 在 `.env.example` 中为空，无真实密码/Token/OSS AK；
  - `docs/sql/` 只含 DDL/索引与少量演示种子 INSERT，不含真实业务数据或个人数据；但仍不纳入评测片段范围。
- 评测快照范围与 hash（只计算后端业务源码 + 配置模板，可复现）：
  - 纳入：`pom.xml`、各模块 `pom.xml`、`sky-*/src/main/java/**`、`sky-*/src/main/resources/**`（排除二进制 xlsx），以及 `.env.example`；共 **269 个文件**（245 Java、18 XML、2 yml、2 `.example`、2 Lua）；排除 `docs/`、`nginx/`、`Dockerfile`、`docker-compose.yml`、`.gitignore`、`README.md`、`LICENSE`、`sky-*/src/test/java/**`、`template/运营数据报表模板.xlsx`。
  - 快照 hash 算法：按相对 POSIX 路径排序，逐文件更新 `path_utf8 + \0 + bytes + \0`；纳入范围 **SHA-256 = `91ccf165d2af80b9d8fbae28164a5805436d4d8e725b63bbe54e318d49c3a0d4`**（269 files）。全目录 286 个文件的同法 hash 为 `55a7a2a0c3308f9e6aa7f8e3a17f96eef1a48f83e41ed2e7e26ddebde56682e2`（仅作留档；完整目录不入库）。
- 使用规则：该仓库作为 Dev/Val 来源；不整仓提交进 RepoGuard，只抽取固定 diff/最小片段并继续脱敏。构建方式参考（仅记录，**未执行**）：JDK 8 下 `mvn -q -DskipTests install`（README 记录，启动类 `SkyApplication`）。

### 4.2 `macrozheng/mall`（Dev 公开 #1）

- URL：https://github.com/macrozheng/mall
- 默认分支：`master`
- 固定 commit：`dcaa93b3150352e5044708d7211b5bed0af4509f`（提交时间 2026-09-15T10:33:19+08:00）
- 许可证：Apache License 2.0（GitHub API `Apache-2.0`，仓库含 `LICENSE`）
- 规模与栈：浅克隆约 717 个文件、524 个 Java 文件、76 个 Mapper XML、8 个 pom；Spring Boot parent `3.5.14`、Java 17；Maven 多模块；MyBatis 3.5.19 / mybatis-spring-boot-starter 3.0.4 / mysql-connector 9.3.0。
- 模块：`mall-common`、`mall-mbg`、`mall-security`、`mall-demo`、`mall-admin`、`mall-search`、`mall-portal`。
- 规则信号（用于选样参考）：`@Transactional` 19 个文件；`RedisTemplate` / Redisson 2 个文件；`@RabbitListener` / RocketMQ / Kafka 1 个文件；`Executors` / `ThreadPoolExecutor` 0；`@Cacheable` / `@CacheEvict` 0；Long id 字段 267 个；Mapper XML 中 `${}` 76 处、`<select>` 76 处；循环 36 处。
- 安全核验：扫描未发现高置信密钥；配置中的本地演示默认值（数据库、Redis、MinIO、JWT、gateway 示例账号等）均为占位/本地演示性质，仍不会把配置文件原值收入评测数据，制样时只保留与 case 相关且脱敏的片段。
- 建议裁剪范围：保留 `mall-common`、`mall-mbg`、`mall-security`、`mall-admin`、`mall-portal`；排除 `mall-search`（Elasticsearch 示例）、`mall-demo`、文档与构建产物。
- 构建方式（仅记录参考，**T0-4 未执行**）：JDK 17 下 `mvn -pl mall-admin,mall-portal -am -DskipTests package`。
- 归属：Apache-2.0，版权与许可声明见仓库 `LICENSE` 和 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。

### 4.3 `baomidou/mybatis-plus-samples`（Dev 公开 #2）

- URL：https://github.com/baomidou/mybatis-plus-samples
- 默认分支：`master`
- 固定 commit：`2f143ddfcf92d0a71d1241d1bb32d7c4185a6f2e`（提交时间 2026-10-26T12:05:00+08:00）
- 许可证：Apache License 2.0（仓库含 `LICENSE`）
- 规模与栈：浅克隆约 382 个文件、205 个 Java 文件、13 个 Mapper XML；MyBatis-Plus `3.5.18`；Maven Wrapper（`mvnw` / `mvnw.cmd`）；共 32 个模块。root pom 提供 profiles：
  - `spring-boot3`（默认 `activeByDefault`）：Spring Boot `3.5.0`、Java 17、`mybatis-plus-spring-boot3-starter`；
  - `spring-boot2`：Spring Boot `2.7.18`、Java 8、`mybatis-plus-boot-starter`；
  - `spring-boot4`：Spring Boot `4.0.1`、Java 17、`mybatis-plus-spring-boot4-starter`。
- 规则信号（用于选样参考）：`@Transactional` 0；Redis 0；MQ 0；线程池 0；`@Cacheable` 0；Long id 字段 44 个文件；Mapper XML 中 `${}` 2 处、`<select>` 10 处；循环 24 处。该项目更适合 MyBatis/MyBatis-Plus 持久层、分页、乐观锁、逻辑删除、多租户与 SQL 注入器等规则信号，而不是缓存/MQ/并发信号。
- 安全核验：扫描约 355 个文件未发现高置信密钥；各 sample 的 YAML 为本地默认/占位配置，不采集配置原值。
- 建议裁剪范围（按规则信号选取，可在标注时调整）：`mybatis-plus-sample-crud`、`mybatis-plus-sample-wrapper`、`mybatis-plus-sample-pagination`、`mybatis-plus-sample-optimistic-locker`、`mybatis-plus-sample-logic-delete`、`mybatis-plus-sample-sql-injector`、`mybatis-plus-sample-tenant`、`mybatis-plus-sample-mysql`、`mybatis-plus-sample-resultmap`。排除 Kotlin、sharding、no-spring、assembly、generator、performance-analysis 等与 12 条规则或 Java/Spring Boot 主路径无关的模块。
- 构建方式（仅记录参考，**T0-4 未执行**）：使用默认 `spring-boot3` profile、JDK 17，在仓库根目录执行 `.\mvnw -pl <上述模块> -am -DskipTests compile`。
- 归属：Apache-2.0，见仓库 `LICENSE` 与 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。

### 4.4 `itwanger/paicoding`（Dev 扩展 #3）

- URL：https://github.com/itwanger/paicoding
- 默认分支：`main`
- 固定 commit：`8ac66fa76bcfff769d37764128aed658a81f4675`（提交时间 2026-12-12T16:10:34+08:00）
- 许可证：Apache License 2.0（仓库含 `LICENSE`）
- 规模与栈：浅克隆约 2104 个文件、977 个 Java、10 个 Mapper XML、6 个 pom、37 个 yml；模块 `paicoding-api`、`paicoding-core`、`paicoding-service`、`paicoding-ui`、`paicoding-web`；Spring Boot `2.7.1`、Java 8、MyBatis-Plus `3.5.2`；README 描述使用 MySQL、Redis、Elasticsearch、MongoDB、RabbitMQ 等。
- 规则信号：`@Transactional` 14 个文件 / 42 处；Redis/Redisson 13 个文件；`Executors` / `ThreadPoolExecutor` / `CompletableFuture` 17 个文件；`@Cacheable` / `@CacheEvict` / `@CachePut` 4 个文件；Long id 字段 200 个；循环 511 处；Mapper XML `${}` 47 处、`<select>` 43 处；`@RabbitListener` / `RabbitTemplate` / Kafka / RocketMQ 静态扫描 0 命中（README 提到 RabbitMQ，但本仓库当前 commit 不作为 MQ 规则覆盖依据）。
- 安全核验：高置信密钥模式 0 命中；未发现 `.env`、pem/key/p12/jks 文件。配置中的疑似凭据字段经复核均为本地占位/演示值（JWT 演示默认值、私钥仅指向 `cert/apiclient_key.pem` 路径且仓库无该 pem 文件、ES 本地演示密码），不采集配置原值。
- 建议裁剪范围：保留 `paicoding-api`、`paicoding-core`、`paicoding-service`、`paicoding-web` 的后端源码与脱敏配置模板；排除 `paicoding-ui`（前端）、图片/静态资源、文档、SQL dump/种子数据与构建产物。
- 构建方式（仅记录参考，**未执行**）：JDK 8 下 `mvn clean install -DskipTests=true -Pprod`（README 记录）。

### 4.5 `linhaojun857/aurora`（Dev 扩展 #4）

- URL：https://github.com/linhaojun857/aurora
- 默认分支：`master`
- 固定 commit：`07e9524caacf6ceb021f3408e73f900f230d05f2`（提交时间 2025-06-10T21:26:50+08:00）
- 许可证：Apache License 2.0（仓库含 `LICENSE`）
- 规模与栈：浅克隆约 557 个文件、299 个 Java、12 个 Mapper XML、1 个后端 pom；后端模块 `aurora-springboot`，顶层含 `aurora-vue` 前端；Spring Boot `2.3.7.RELEASE`、Java 8、MyBatis-Plus `3.4.2`，包含 `spring-boot-starter-amqp`、`spring-boot-starter-data-redis`、`spring-boot-starter-aop`、MySQL 等依赖。
- 规则信号：`@Transactional` 10 个文件 / 26 处；Redis/Redisson 2 个文件；`@RabbitListener` / `RabbitTemplate` / Kafka / RocketMQ 6 个文件 / 9 处；`Executors` / `ThreadPoolExecutor` 5 个文件；`@Cacheable` / `@CacheEvict` 0；Long id 字段 0；循环 26 处；Mapper XML `${}` 0、`<select>` 42 处。是当前候选集中唯一覆盖 **MQ 监听/发送信号** 的仓库，用于补足 MQ-001。
- 安全核验：高置信密钥模式 0 命中；后端无 pem/key/p12/jks/jar/log 敏感文件。3 个疑似凭据字段经复核为 JWT 演示默认值与 OSS 占位描述文本（非真实云凭据），不采集配置原值；README 中的演示账号属于示例信息，不纳入评测数据。
- 建议裁剪范围：只保留 `aurora-springboot/src/main/java` 与 `aurora-springboot/src/main/resources`（配置模板脱敏）以及 `aurora-springboot/pom.xml`；排除 `aurora-vue/` 前端、`aurora-springboot/sql/`、部署脚本、项目文档与二进制资源。
- 构建方式（仅记录参考，**未执行**）：JDK 8 下 `mvn -f aurora-springboot/pom.xml -DskipTests package`。

## 5. Holdout Test 仓库（冻结）

### 5.1 `yangzongzhuan/RuoYi-Vue`（Holdout Test #1）

- URL：https://github.com/yangzongzhuan/RuoYi-Vue（GitHub API 的原组织路径 `y_project/RuoYi-Vue` 返回 404，以该官方路径为准）
- 默认分支：`master`
- 固定 commit：`e7e155063cfd8d6993625835b5bd3910260cc981`（提交时间 2026-12-11T09:05:35+08:00）
- 许可证：MIT（Copyright 2018 RuoYi，仓库含 `LICENSE`）
- 规模与栈：浅克隆约 3.5 MB、266 个 Java 文件、20 个 Mapper XML、7 个 pom；Java 17、Spring Boot `4.1.2`、Druid `1.2.28`、`mybatis-spring-boot-starter`；模块为 `ruoyi-admin`、`ruoyi-framework`、`ruoyi-system`、`ruoyi-quartz`、`ruoyi-generator`、`ruoyi-common`。README 另说明 `springboot3`（Spring Boot 3.x / JDK 17）与 `springboot2`（2.x / JDK 8）分支；本清单固定使用 `master` 的上述 commit。
- 规则信号：`@Transactional` 7；`RedisTemplate` / Redisson 4；`Executors` / `ThreadPoolExecutor` 1；`@Cacheable` / `@CacheEvict` 0；Long id 字段 32；Mapper XML 中 `${}` 3 处、`<select>` 20 处；循环 51 处。
- 安全核验：扫描约 334 个文件未发现高置信密钥；配置中的 JWT 密钥为明显演示占位形状，数据库等为本地配置，评测片段不收录凭据字段原值。
- 建议裁剪范围：保留 `ruoyi-common`、`ruoyi-framework`、`ruoyi-system`、`ruoyi-admin`；排除 `ruoyi-generator`（代码生成模板）、`ruoyi-quartz`（调度示例）、`sql/`、`doc/`、`bin/`。
- 构建方式（仅记录参考，**T0-4 未执行**）：JDK 17 下 `mvn -pl ruoyi-admin -am -DskipTests package`。
- 冻结规则：固定上述 commit，不得升级依赖或改动裁剪范围后仍称为同一 test 集；开发调参期（Prompt、阈值、规则调整）不使用该仓库样本。

### 5.2 `Heeexy/SpringBoot-Shiro-Vue`（Holdout Test #2）

- URL：https://github.com/Heeexy/SpringBoot-Shiro-Vue
- 默认分支：`master`
- 固定 commit：`170e06aec4f118e2cb9ba0ae995f7b341806ddf1`（提交时间 2024-04-01T09:16:05+08:00）
- 许可证：MIT（Copyright 2018 Heeexy，仓库含 `LICENSE`）
- 规模与栈：浅克隆约 849 KB；后端单模块 `back/pom.xml`：Spring Boot `2.3.10.RELEASE`、Java 8、MyBatis starter `2.1.4`、Spring Boot web/aop/cache、MySQL；28 个 Java 文件、3 个 Mapper XML、1 个 pom。仓库顶层含 `back/`、`vue/`、`db.sql`、`README.md`、`explain-frontend.md`。
- 规则信号：`@Transactional` 2；Redis 0；MQ 0；线程池 0；Long id 0；Mapper XML 中 `${}` 0、`<select>` 3；循环 3。规模较小、偏 Java 8 风格，作为风格与版本补充留出仓库。
- 安全核验：扫描约 104 个文件未发现高置信密钥，也未发现非占位凭据字段；仍不采集 `db.sql` 等非源码文件。
- 建议裁剪范围：只保留 `back/src/main/java` 与 `back/src/main/resources`（含 Mapper XML 与配置模板，必要时脱敏）；排除 `vue/`、`db.sql`、`explain-frontend.md`。
- 构建方式（仅记录参考，**T0-4 未执行**）：JDK 8 下 `mvn -f back/pom.xml -DskipTests package`。
- 冻结规则：同 §5.1；固定 commit，开发期不使用 test 样本。

## 6. 排除或未选用的候选

| 候选仓库 | 许可证 | 未选原因 |
|---|---|---|
| `linlinjava/litemall` | MIT（GitHub API） | 配置文件存在字面外部云存储凭据（腾讯云 COS `secretId` / 32 字符 `secretKey` 形状，另有本地默认值）；**因含密钥模式排除，不得写入数据集**；具体值不在此记录 |
| `xkcoding/spring-boot-demo` | MIT | 配置存在多组非占位凭据字段（如 `demo-social` 的 `client-secret`、`demo-email` 的 password 等），排除；具体值不记录 |
| `newbee-ltd/newbee-mall` | GPL-3.0 | 许可证不符合宽松许可要求，排除 |
| `newbee-ltd/newbee-mall-vue3-app` | GPL-3.0 | 同上，且为前端项目，排除 |
| `macrozheng/mall-learning` | GitHub API `license=null` | 未检测到 LICENSE，排除 |
| `macrozheng/mall-swarm` | Apache-2.0 | 与 `mall` 同作者同源，可能造成 dev/test 泄漏，且非必需，不选 |
| `macrozheng/mall-tiny` | Apache-2.0 | 同作者小体量示例，覆盖不足且与 `mall` 同源，不选 |
| `spring-projects/spring-petclinic` | Apache-2.0 | 使用 JPA 而非 MyBatis，规则覆盖弱，不选 |
| `hansonwang99/Spring-Boot-In-Action` | GitHub API `license=null` | 未检测到 LICENSE，排除 |
| `ityouknow/spring-boot-examples` | GitHub API `license=null` | 未检测到 LICENSE，排除 |
| `CodingDocs/springboot-guide` | Apache-2.0 | 示例分散且规则信号弱（`@Transactional` 仅 2 处、Redis/MQ 0 命中），仓库内还包含 18 个已编译 jar；不选 |
| `zhoutaoo/SpringCloud` | Apache-2.0 | 浅克隆仅 14 个受跟踪文件，主体依赖 git submodules，未形成完整源码核验；不选 |
| `elunez/eladmin` | Apache-2.0 | 元数据表明使用 JPA 而非 MyBatis，对持久层规则覆盖弱；未进入克隆核验，不选 |
| `macrozheng/mall-swarm` | Apache-2.0 | 与已选 `mall` 同作者同源，且非必需，避免同源泄漏，不选 |

> 备注：以上排除仅针对 RepoGuard 的评测数据选择；不是对仓库安全性的完整审计。任何候选在进入数据集前都必须重新做一次凭据与许可证复核。

## 7. 数据管理、脱敏与许可

- **两套 split 来源**：dev/val 来自自有脱敏仓库 `local-life-service`、两个核心公开 dev 仓库（`mall`、`mybatis-plus-samples`）与两个扩展仓库（`paicoding`、`aurora`）；test 只来自冻结的 holdout 仓库。同一 PR 的切片不跨 split，test 冻结后不得用于 Prompt 调参、阈值选择或规则修改。
- **不存整仓**：`eval/` 下只保留 `cases.jsonl`、固定 SHA 的 diff/patch、必要的最小上下文片段与标注；完整克隆仅用于临时核验，不提交。
- **脱敏**：配置模板、演示默认值、用户名、邮箱、密钥/token、OSS 凭据、数据库 dump 等一律不进入样本；必要上下文只抽取 case 相关行并对敏感值做占位替换。记录 `diff_hash` 与脱敏说明，不在日志/样本中输出原始凭据。
- **许可证归属**：Apache-2.0 / MIT 片段保留来源仓库、commit、文件路径与许可证说明；在 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) 与 README 记录第三方仓库与许可证；不把第三方代码重新声明为 RepoGuard 自有 MIT 代码。
- **样本格式与切分**：字段、标注流程、匹配与指标以 `docs/eval-rubric.md` 为准；T1-3 构建基准集 v0（50 条），T5-6 扩容为基准集 v1.0（`eval/cases_v1.jsonl`，120 条：70 正 / 50 负，6:2:2 = dev 72 / val 24 / test 24，82 个标签，双标 24 条）。v1 仓库口径收敛为 5 个：dev/val 使用 `local-life-service` 脱敏快照、`mall`、`aurora`（v0 中 `paicoding` / `mybatis-plus-samples` 来源的 dev/val 样本在 v1 中并入这三个仓库的 provenance 归属）；test 使用冻结的 `RuoYi-Vue` 与 `SpringBoot-Shiro-Vue` 留出仓库。`pr` 为 2 条/组的合成切片编号（60 组，不是真实 GitHub PR），用于验证同 PR 切片不跨 split。
- 受控与许可边界限制，v0 与 v1 的 diff 均为按规则构造的合成补丁（正样本 `synthetic`，负样本 `hard-negative`/`synthetic-negative`），未复制第三方源码；上述仓库与固定 commit 仅作为来源归属与设计参考记录在 `notes` 与 `THIRD_PARTY_NOTICES.md`，不声称已抽取真实 PR 切片。v1 仍无真实 PR 正例，`real_only` 正向指标为 N/A。

## 8. 后续动作（不阻塞 Phase 0 Gate G0）

- [x] 登记 `local-life-service` 脱敏快照路径、范围与 hash（§4.1）。
- [x] 补充 2 个覆盖缓存/并发/MyBatis `${}`/MQ 信号的 Dev 扩展仓库：`paicoding`、`aurora`（§4.4–§4.5）。
- [x] T1-3 完成基准集 v0 标注、split 清单 hash 与 test 冻结（`eval/cases.jsonl`、`eval/freeze_v0.json`、`eval/annotations/double_annotation_v0.jsonl`）；v0 为受控合成 diff，后续版本补充真实 PR 切片。
- [x] T5-6 完成基准集 v1.0 扩容（`eval/cases_v1.jsonl`、`eval/freeze_v1.json`、`eval/annotations/double_annotation_v1.jsonl`、`eval/reports/*-v1-*`、`docs/eval-report-v2.md`）：120 条 / 5 仓库 / 60 合成 PR 切片组，test 冻结；v1 正样本仍为受控合成 diff，真实 PR 正例与 live LLM 指标待后续补充。
- [ ] 后续版本补充脱水脱敏的真实 PR 正样本（`bugfix-revert` / `real-pr`）与真实 LLM 评估记录（当前环境无 API Key）。
- [ ] 若后续选定候选的许可证或凭据状态发生变化，先在本文档更新排除/选用结论，再进入数据集。
