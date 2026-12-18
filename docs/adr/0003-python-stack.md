# ADR 0003：Python 工具链、依赖锁定与 tree-sitter 解析方案

- 状态：已接受（T0-5 spike 完成，2026-12-18）
- 关联任务：Phase 0 / T0-5、Phase 1 T1-4（最小 AST 工具）
- 关联文件：`pyproject.toml`（依赖锁定骨架）、`schemas/`、`tests/test_schemas.py`

## 1. 背景

T0-5 需要验证本项目 Python 版本与核心依赖可安装、可协同，并用 `tree-sitter-java` 解析真实 Java 8 / 17 风格文件，记录 import 与最小示例和精确版本，避免进入 Phase 1 后出现“依赖装不上 / API 不匹配 / 解析器不可用”的返工。

## 2. 环境与版本锁定

- 本机：Windows 10.0.26300，Git Bash，Python `3.13.0`，系统全局另有 `hello-agents 0.1.1`；**项目统一使用仓库根目录独立 `.venv/`**（已被 `.gitignore` 忽略），不混用全局环境。
- `requires-python`：`>=3.12,<3.14`（与 `hello-agents 1.0.1` 的 `Requires-Python <3.14,>=3.12` 对齐；本机 3.13.0 实测通过）。
- `.venv/` 中 T0-5 实测安装的版本（写入 `pyproject.toml` 的运行时/开发依赖锁定）：

| 包 | 锁定/实测版本 | 用途 |
|---|---|---|
| `hello-agents` | `1.0.1` | Agent 框架（经 Adapter 隔离，见 ADR 0002） |
| `openai` | `1.109.1` | OpenAI-compatible SDK（HelloAgents 依赖；备用直连循环也会使用） |
| `pydantic` | `2.13.5` | 模型与校验；注意 `hello-agents 1.0.1` 要求 `pydantic<2.14,>=2.13.5`，不能直接使用系统全局的 2.14.x |
| `httpx` | `0.28.1` | HTTP 客户端；`hello-agents` 的 web extra 要求 `httpx<0.29,>=0.28.1`，本项目显式 pin |
| `jsonschema` | `4.26.0` | Draft 2020-12 Schema 校验（T0-3 测试使用） |
| `referencing` | `0.37.0` | `jsonschema` 依赖（间接） |
| `tree-sitter` | `0.27.0` | Java AST 解析运行时 |
| `tree-sitter-java` | `0.23.5` | Java grammar |
| `PyYAML` | `6.0.5` | YAML 配置/规则加载（后续使用） |
| `python-dotenv` | `1.2.4` | 加载本地 `.env`（不入库） |
| `tiktoken` | `0.14.0` | 估算 token/成本（后续 metrics 使用） |
| `fastapi` | `0.168.3` | HTTP API（Phase 2+） |
| `uvicorn` | `0.58.0` | ASGI server（Phase 2+） |
| `typer` | `0.29.4` | CLI（Phase 1+） |
| `pydantic-settings` | `2.16.4` | 配置加载 |
| `rank-bm25` | `0.2.2` | BM25 检索（Phase 2+） |
| `mcp` | `2.3.0` | 官方 MCP SDK（MCP server 与 `hello-agents[mcp]` 桥接） |
| `pytest`（dev） | `9.2.0` | 测试运行器 |
| `pytest-asyncio`（dev） | `1.5.0` | 异步测试 |
| `pytest-cov`（dev） | `7.1.0` | 覆盖率 |
| `respx`（dev） | `0.23.1` | mock HTTP 请求 |
| `rfc3339-validator`（dev） | `0.1.4` | `date-time` format 校验（测试依赖） |

- 间接依赖的实际解析还包括 `regex==2026.12.10`、`requests==2.34.2` 等（不使用它们作为直接 import）；完整列表可由 `.venv/Scripts/python.exe -m pip freeze` 查看。
- 另在 `.venv` 安装并验证了 `fastapi==0.168.3`、`uvicorn==0.58.0`、`typer==0.29.4`、`pydantic-settings==2.16.4`、`rank-bm25==0.2.2`、`mcp==2.3.0`，均与本项目 `pydantic==2.13.5` / `httpx==0.28.1` 兼容；`mcp` 是 `hello-agents[mcp]==1.0.1` 的桥接所需的官方 SDK。注意 MCP SDK 2.x 使用 `from mcp.server.mcpserver import MCPServer`（`FastMCP` 已更名），而 HelloAgents 的 `MCPConnection` 通过 `from mcp import Client, StdioServerParameters` 使用。
- `pytest` 锁定 `9.2.0`；不安装 `hello-agents[test]` extra（其元数据限制 `pytest<9.2`），本项目测试依赖由自己的 dev 组管理。

### 2.1 本机 `httpx` 代理环境问题

本机环境变量 `NO_PROXY` / `no_proxy` 包含 `[::1]`，`httpx 0.28.1`（及 0.29）在初始化客户端/构造代理匹配时会抛出 `httpx.InvalidURL: Invalid port: ':1]'`。spike 的规避方式是在导入 `httpx` / `hello_agents` 前清空代理变量并重设：

```bash
export NO_PROXY="localhost,127.0.0.1"
export no_proxy="localhost,127.0.0.1"
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
```

该问题属于本机环境兼容性，不是项目代码缺陷；项目仍 pin `httpx==0.28.1`，并在运行文档/CI 中避免出现非法 `[::1]` 的 `NO_PROXY`。注意：只在本地 spike/开发脚本中处理，不在生产代码静默修改网络策略。

## 3. tree-sitter-java spike

- 版本：`tree-sitter==0.27.0`、`tree-sitter-java==0.23.5`。
- 解析 3 个真实 Java 文件（分别来自 Java 8 与 Java 17 风格仓库），均使用同一 API：

```python
from pathlib import Path
import tree_sitter_java
from tree_sitter import Language, Parser

JAVA = Language(tree_sitter_java.language())
parser = Parser(JAVA)

source_bytes = Path("SomeService.java").read_bytes()
tree = parser.parse(source_bytes)
root = tree.root_node
assert root.type == "program"
assert not root.has_error

def node_text(node) -> str:
    # tree_sitter.Node 没有 .data 属性，文本需按字节区间从源码切片还原
    return source_bytes[node.start_byte:node.end_byte].decode("utf-8", errors="replace")
```

- 实测结果（`has_error` 均为 `false`，`error_nodes=0`）：

| 文件（来源仓库内相对路径） | 风格 | 字节数 | 行数 | 顶层结构 | 方法数 | 注解集合 | `method_invocation` 数 |
|---|---|---:|---:|---|---:|---|---:|
| `back/src/main/java/com/heeexy/example/service/UserService.java`（SpringBoot-Shiro-Vue） | Java 8 / Spring Boot 2.3 | 5634 | 173 | 1 class | 12 | `@Autowired`, `@Service`, `@SuppressWarnings`, `@Transactional` | 55 |
| `mall-portal/src/main/java/com/macro/mall/portal/service/impl/OmsPortalOrderServiceImpl.java`（mall） | Java 17 / Spring Boot 3.5 | 35284 | 775 | 1 class | 32 | `@Autowired`, `@Override`, `@Service`, `@Value` | 440 |
| `ruoyi-system/src/main/java/com/ruoyi/system/service/impl/SysUserServiceImpl.java`（RuoYi-Vue） | Java 17 / Spring Boot 4.1 | 16552 | 565 | 1 class | 28 | `@Autowired`, `@DataScope`, `@Override`, `@Service`, `@Transactional` | 137 |

- 解析提取到的符号示例（前若干方法名）：
  - `UserService`：`deleteRole`, `removeOldPermission`, `saveNewPermission`, `updateRoleName`, `updateRole`, `addRole`, `listAllPermission`, `listRole`, `updateUser`, `getAllRoles`, `addUser`, `listUser`；
  - `OmsPortalOrderServiceImpl`：`calcCartAmount`, `hasStock`, `lockStock`, `calcTotalAmount`, `getUseCoupon`, `getCouponOrderItemByRelation`, `calcPerCouponAmount`, `handleCouponAmount`, `getUseIntegrationAmount`, `calcPromotionAmount`, `calcCouponAmount`, `calcIntegrationAmount`；
  - `SysUserServiceImpl`：`importUser`, `deleteUserByIds`, `deleteUserById`, `insertUserRole`, `insertUserPost`, `resetUserPwd`, `resetPwd`, `updateLoginInfo`, `updateUserAvatar`, `updateUserProfile`, `updateUserStatus` 等（另有同名重载，方法计数按节点数统计）。
- 调用名样本（用于后续索引/检索字段设计）：`UserService` 中出现 `addUser`、`batchAddUserRole` 等；`OmsPortalOrderServiceImpl` 中出现 `andCouponIdEqualTo`、`andDeleteStatusEqualTo` 等；`SysUserServiceImpl` 中出现 `checkDeptDataScope`、`batchUserPost`、`batchUserRole` 等。
- 结论：
  - `tree-sitter-java 0.23.5` + `tree-sitter 0.27.0` 可正确解析 Java 8 与 Java 17 风格真实业务类，未出现 ERROR/MISSING 节点；
  - API 要点：`Language(tree_sitter_java.language())`、`Parser(JAVA)`、`parser.parse(bytes)`；遍历节点时用 `start_point` / `end_point` / `start_byte` / `end_byte` / `child_by_field_name`，`Node` 没有 `.data`，文本通过源 bytes 切片获取；
  - 后续 T1-4 索引提取目标：package/import、class/interface/enum 名称与位置、方法/构造器及注解（如 `@Transactional`、`@Cacheable`、`@RabbitListener`、`@Async` 等）、`method_invocation` 调用名与所在方法、字段类型（含 `Long` ID）、循环/线程池节点；Mapper XML 另外用标准库 XML 解析，不与 Java AST 混在一起；
  - 解析失败时显式记录 `has_error` 与错误节点位置，不静默当作正常文件；仅解析文件、不编译也不执行候选仓库代码。

## 4. 项目布局与构建配置

- 源码布局：`src/repoguard/`（`pyproject.toml` 中 `setuptools` 的 `packages.find` 限定 `where = ["src"]`，并配置 pytest `pythonpath = ["src"]`）。
- 测试目录：`tests/`（当前 `tests/test_schemas.py` 与 `tests/test_smoke.py`；后续按计划拆 `tests/unit`、`tests/integration`、`tests/fixtures`）。
- pytest 配置（写进 `pyproject.toml`）：`testpaths = ["tests"]`、`pythonpath = ["src"]`、`asyncio_mode = "auto"`、`asyncio_default_fixture_loop_scope = "function"`。
- 依赖锁定：运行时直接依赖与 dev 依赖全部精确 pin（上表已验证版本）；`[build-system]` 使用 `setuptools`（构建后端版本不属于运行时锁定，首次打包/可编辑安装时验证）。
- 目标安装与测试命令（T0-5 未执行安装/打包，仅验证现有 `.venv` 测试）：

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -U pip
.venv/Scripts/python.exe -m pip install -e ".[dev]"
.venv/Scripts/python.exe -m pytest -q
```

- 安全与配置：`.env`、`.venv/` 已由 `.gitignore` 忽略；API Key 只从环境变量/本地 `.env` 注入，不写入仓库或测试日志。

## 5. 验证状态与后续

- 已验证：`.venv/Scripts/python.exe -m pytest -q` 通过 60 个 Schema 测试；HelloAgents 1.0.1 的本地 mock 结构化输出、进程内只读工具循环与本地 stdio MCP `read_file` 桥接通过；3 个真实 Java 文件 tree-sitter 解析无错误；`.venv` 中 21 个直接依赖版本与 `pyproject.toml` 精确 pin 一致；`pip install -e ".[dev]"` 使用 `setuptools.build_meta` 成功构建 editable wheel 并安装 `repoguard==0.1.0`，`import repoguard` 指向 `src/repoguard/__init__.py`。
- 后续：
  - 本仓库正式 MCP server（T2-3）仍需实现并端到端复验；
  - 大文件/超大仓库解析的内存与耗时基准（T1-4 后再记录实测）。
