# Third-Party Notices

RepoGuard 项目自身代码采用 MIT License（见 `LICENSE`，Copyright (c) 2026 Nuanyt）。

本文件记录第三方依赖与评测数据来源的署名和许可证信息。以下许可证信息来自 2026-12-18 对 `.venv/` 中已安装包元数据及候选仓库 `LICENSE` 的核对；具体权利与义务以各项目许可证原文为准。

## 1. 运行时依赖

| 组件 | 版本 | 许可证 | 用途与说明 |
|---|---|---|---|
| [HelloAgents](https://github.com/jjyaoao/HelloAgents) | `1.0.1` | `CC-BY-NC-SA-4.0`（Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International） | 作为 Agent 框架依赖使用，仅通过隔离的适配层（`src/repoguard/agents/hello_adapter.py`，T3-1 实现）访问；**不复制其源码进 RepoGuard**。许可证为非商业性/相同方式共享条款，本项目定位为个人非商业求职作品；如未来改变发布/商用方式，须复核许可证或改用备用 OpenAI-compatible 后端 |
| `openai` | `1.109.1` | Apache-2.0 | OpenAI-compatible SDK |
| `pydantic` | `2.13.5` | MIT | 数据模型与校验 |
| `httpx` | `0.28.1` | BSD-3-Clause | HTTP 客户端 |
| `PyJWT` | `2.15.1` | MIT | GitHub App RS256 JWT 签名（T5-1） |
| `cryptography` | `51.0.1` | Apache-2.0 OR BSD-3-Clause | RS256 私钥加载/校验与 JWT 签名依赖（T5-1） |
| `jsonschema` | `4.26.0` | MIT | JSON Schema 校验 |
| `tree-sitter` | `0.27.0` | MIT（包元数据 License 字段为空，Classifier 为 MIT License） | Java AST 解析运行时 |
| `tree-sitter-java` | `0.23.5` | MIT | Java grammar |
| `PyYAML` | `6.0.5` | MIT | YAML 读取 |
| `python-dotenv` | `1.2.4` | BSD-3-Clause | 加载本地 `.env`（不入库） |
| `tiktoken` | `0.14.0` | MIT | token 估算 |
| `fastapi` | `0.168.3` | MIT | HTTP API（Phase 2+） |
| `uvicorn` | `0.58.0` | BSD-3-Clause | ASGI server（Phase 2+） |
| `typer` | `0.29.4` | MIT | CLI（Phase 1+） |
| `pydantic-settings` | `2.16.4` | MIT | 配置加载 |
| `rank-bm25` | `0.2.2` | Apache-2.0（包元数据写作 Apache2.0） | BM25 检索（Phase 2+） |
| `mcp` | `2.3.0` | MIT | MCP server / stdio 桥接（T2-3 与 HelloAgents MCP spike 使用） |

`hello-agents` 的依赖、间接依赖（如 `referencing`、`requests`、`regex`、`tqdm` 等）仍受各自许可证约束，以安装包元数据与许可证原文为准。发布或分发前应重新运行许可证核对；本文件不构成法律意见。

## 2. 开发/测试依赖

| 组件 | 版本 | 许可证 |
|---|---|---|
| `pytest` | `9.2.0` | MIT |
| `pytest-asyncio` | `1.5.0` | Apache-2.0 |
| `pytest-cov` | `7.1.0` | MIT |
| `respx` | `0.23.1` | BSD-3-Clause |
| `rfc3339-validator` | `0.1.4` | MIT |

## 3. 评测数据候选仓库（v0 合成样本的来源归属）

RepoGuard 不会把完整第三方仓库提交进仓库；评测数据只保留固定 commit 归属说明、diff/patch、必要的最小上下文片段与标注，并保留以下来源归属。T1-3 基准集 v0 的 50 条 diff 均为按规则构造的受控合成补丁（未复制完整仓库），来源归属仅用于记录设计参考的仓库与固定 commit：

| 仓库 | 固定 commit | 许可证 | 数据集角色 |
|---|---|---|---|
| [macrozheng/mall](https://github.com/macrozheng/mall) | `dcaa93b3150352e5044708d7211b5bed0af4509f` | Apache-2.0 | Dev 公开仓库 #1 |
| [baomidou/mybatis-plus-samples](https://github.com/baomidou/mybatis-plus-samples) | `2f143ddfcf92d0a71d1241d1bb32d7c4185a6f2e` | Apache-2.0 | Dev 公开仓库 #2 |
| [yangzongzhuan/RuoYi-Vue](https://github.com/yangzongzhuan/RuoYi-Vue) | `e7e155063cfd8d6993625835b5bd3910260cc981` | MIT（Copyright 2018 RuoYi） | Holdout Test #1（冻结） |
| [Heeexy/SpringBoot-Shiro-Vue](https://github.com/Heeexy/SpringBoot-Shiro-Vue) | `170e06aec4f118e2cb9ba0ae995f7b341806ddf1` | MIT（Copyright 2018 Heeexy） | Holdout Test #2（冻结） |
| [itwanger/paicoding](https://github.com/itwanger/paicoding) | `8ac66fa76bcfff769d37764128aed658a81f4675` | Apache-2.0 | Dev 扩展 #3 |
| [linhaojun857/aurora](https://github.com/linhaojun857/aurora) | `07e9524caacf6ceb021f3408e73f900f230d05f2` | Apache-2.0 | Dev 扩展 #4 |

- 自有 `local-life-service` 脱敏快照为作者本人作品（MIT，Copyright (c) 2026 Nuanyt），已完成核验，范围与 hash 见 `docs/dataset.md` §4.1；完整目录不提交，只抽取必要的 diff/片段。
- 上述第三方仓库的许可证与版权声明以各自仓库 `LICENSE` 原文为准；引入样本片段时同时保留来源仓库、commit、文件路径和许可证说明，不将第三方代码声明为 RepoGuard 自有 MIT 代码。
- 因许可证或凭据风险排除的候选（如 GPL-3.0、无 LICENSE、含非占位凭据/云密钥的仓库）不进入数据集，详见 `docs/dataset.md` §6。

## 4. 参考项目说明

开发过程中参考过的外部开源项目只借鉴架构与评测设计思想，不复制其源码或长段文档进入 RepoGuard；参考项目的许可证核对记录保留在本地开发计划资料中，不随仓库发布。

## 5. 更新规则

新增 Python 依赖、升级锁定版本、引入新的评测数据仓库或复制任何第三方片段时，必须同步更新本文件与 `pyproject.toml`，并在 PR/提交说明中注明来源与许可证。
