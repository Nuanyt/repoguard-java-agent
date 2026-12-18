# ADR 0002：HelloAgents 版本选择与适配层隔离

- 状态：已接受（T0-5 spike 完成，2026-12-18）
- 关联任务：Phase 0 / T0-5
- 关联约束：编排为确定性 DAG，Reviewer 为有界只读工具调用 Agent；核心模块（ingest / index / rules / retrieval / verifier / eval）不得依赖 HelloAgents。

## 1. 背景

实现计划要求用 2–3 小时做框架 spike，验证 HelloAgents 能否满足本项目的 Reviewer 调用需求，并记录真实 import、最小示例与版本选择。HelloAgents 有两个差异明显的版本：

| 版本 | Python 要求 | 许可证 | 主要导出 / API 现状 |
|---|---|---|---|
| 系统全局 `hello-agents 0.1.1` | `>=3.10` | CC-BY-NC-SA-4.0 | `SimpleAgent`、`HelloAgentsLLM`、`ToolRegistry` 等；`HelloAgentsLLM` 只有 `invoke` / `stream_invoke` / `think` |
| 独立 `.venv` 安装的 `hello-agents 1.0.1` | `<3.14,>=3.12` | CC-BY-NC-SA-4.0（`License-Expression`） | `SimpleAgent`、`HelloAgentsLLM`、`ToolRegistry`、`Config`、`Tool` 等；`HelloAgentsLLM.invoke(messages, **kwargs)`、`invoke_with_tools`、`LLMResponse`、`ToolResponse`、`MCPConnection`（MCP 需 `hello-agents[mcp]` extra） |

两个版本 API 不同，不能把教程片段和 1.0.x 文档混用；系统全局版本与本项目 `.venv` 也必须隔离。1.0.1 的 `HelloAgentsLLM.invoke` 会把 `response_format` 等 kwargs 透传给 `openai` SDK，结构输出可由调用方自行解析和校验；库本身没有必须依赖的独立 `structured()` API。

## 2. 决策

1. 选用 **`hello-agents==1.0.1`** 并在 `pyproject.toml` 精确锁定；项目要求 Python `>=3.12,<3.14`，与 1.0.1 的 `Requires-Python` 一致。
2. 通过适配层访问 HelloAgents：
   - 目标路径：`src/repoguard/agents/hello_adapter.py`（T3-1 实现，本轮不写业务代码）；
   - 对上层提供 `LLMBackend` 抽象：`complete` / `structured` / `tool_loop`；
   - 对工具提供 `ToolGateway` 抽象：统一只读工具白名单、路径/行号校验、调用次数上限与结果格式化；
   - 核心模块 `ingest`、`index`、`rules`、`retrieval`、`verifier`、`eval` **不得 import `hello_agents`**；只有 `agents/hello_adapter.py` 及显式启用 HelloAgents 后的组合根可以 import。
3. MVP 的 HelloAgents 工具模式默认仍使用**进程内 `ToolRegistry` + `ToolGateway`**，同套只读工具实现可被后续 MCP server 暴露；同时已用本地 stdio MCP spike server 验证 `hello-agents[mcp]==1.0.1` + `mcp==2.3.0` 的 `MCPConnection` 桥接可用（注册、直接调用与 `SimpleAgent.arun` 异步工具循环均通过）。本仓库正式 MCP server 与 `read_file` 待 T2-3 实现后再做端到端验证。
4. 保留降级路线：如后续 HelloAgents 适配或 MCP 阻塞，Reviewer 使用原生 OpenAI-compatible function calling 的有界只读循环作为备用后端，接口仍保持 `LLMBackend` / `ToolGateway`；本轮未触发该降级。
5. **不复制 HelloAgents 源码进 RepoGuard**；通过依赖安装使用。在 `README.md` 与 `THIRD_PARTY_NOTICES.md` 保留名称、版本、许可证与项目链接。许可证为 CC-BY-NC-SA-4.0，本项目定位为个人非商业求职作品；具体合规以许可证原文为准，如未来需要宽松许可再分发，应切换到备用适配后端并将依赖改为可选。

## 3. Spike 环境与结果

- Python：3.13.0，独立虚拟环境 `.venv/`（被 `.gitignore` 忽略）
- 关键包：`hello-agents==1.0.1`、`openai==1.109.1`、`pydantic==2.13.5`、`httpx==0.28.1`、`jsonschema==4.26.0`
- 方法：使用本地 `ThreadingHTTPServer` 模拟 OpenAI-compatible `/v1/chat/completions`，不调用外部模型、不产生费用；临时脚本位于 `C:/Users/zhangsy/AppData/Local/Temp/rg_t05_helloagents_spike.py`（未放入仓库）。
- 环境注意：本机环境变量 `NO_PROXY` 含 `[::1]`，httpx 在构造代理匹配时抛出 `InvalidURL: Invalid port: ':1]'`。spike 在导入前清空代理变量并将 `NO_PROXY` / `no_proxy` 设为 `localhost,127.0.0.1` 后通过；项目锁定 `httpx==0.28.1` 并在文档中提示该本机问题（详见 ADR 0003）。

### 3.1 结构化输出（OpenAI-compatible + `response_format`）

- 调用：`HelloAgentsLLM(model="spike-model", api_key="sk-local-spike", base_url=<local mock>, temperature=0, timeout=10)`，随后 `llm.invoke([...], response_format={"type": "json_object"})`。
- Mock 返回 `{"findings":[]}`。
- 实测结果：
  - 请求体确实转发了 `response_format={"type":"json_object"}` 与 `temperature=0`；
  - `response.usage = {"completion_tokens":7, "prompt_tokens":11, "total_tokens":18}`，`latency_ms=421`；
  - `json.loads(response.content)` 通过 `schemas/reviewer-output.schema.json`（`Draft202012Validator`）校验。
- 结论：结构化输出可通过透传 `response_format` + 应用层 `jsonschema` 校验实现；usage 与延迟可用于报告 metrics。

### 3.2 只读工具调用循环（`ToolRegistry` + `SimpleAgent`）

- 实现 `ReadOnlyFileTool(Tool)`：
  - `name="read_file"`；`get_parameters()` 返回 `ToolParameter(path: string, required)`、`start: integer, default=1`、`end: integer, default=20`；
  - `run()` 检查解析后的路径必须位于仓库根目录及其子目录内，越界返回 `ToolResponse.error(code="PATH_OUTSIDE_ROOT", ...)`；
  - 成功时返回带 1-based 行号的文本片段和 `data={path, line_start, line_end, total_lines, truncated}`；测试中 `total_lines=3, truncated=true`。
- 注册与运行：
  - `registry = ToolRegistry(); registry.register_tool(tool)`；
  - `SimpleAgent(name="spike-reviewer", llm=llm2, system_prompt=..., config=Config(debug=False), tool_registry=registry, enable_tool_calling=True, max_tool_iterations=2)`；
  - Mock 第 1 次响应返回一个 `read_file` tool call（`path="src/main/java/Demo.java", start=1, end=2`），第 2 次收到 `role="tool"` 消息后返回 `{"findings":[]}`。
- 实测结果：
  - `tool_registered=true`，请求体 `tools` 中工具名为 `["read_file"]`；
  - `http_requests=2`，工具实际执行 1 次（`tool_calls_executed=[{"path":"src/main/java/Demo.java","start":1,"end":2}]`）；
  - 发送了 1 条 tool result 消息，内容包含 success 状态、带行号文本、`data` 中的 `total_lines=3`、`truncated=true` 及统计/上下文信息；
  - 最终回答 `{"findings":[]}` 通过 `schemas/reviewer-output.schema.json` 校验；
  - `agent_status="completed"`，`agent_model_calls=2`。
- 结论：HelloAgents 1.0.1 能完成基于 `Tool` 子类的只读工具调用循环，工具 schema 与执行边界可控；`max_tool_iterations` 可约束上限。

### 3.3 MCP 模式验证（本地 stdio spike）

- 在 `.venv` 安装 `hello-agents[mcp]==1.0.1` 后解析到 `mcp==2.3.0`；官方 SDK 2.x 已把 `FastMCP` 改名为 `MCPServer`（`from mcp.server.mcpserver import MCPServer`），README/示例中的 `mcp.server.fastmcp` 导入会报错。
- 用临时脚本（`C:/Users/zhangsy/AppData/Local/Temp/rg_t05_mcp_server.py` 与 `rg_t05_mcp_client_spike.py`，未放入仓库）启动了最小 stdio MCP server：暴露 `read_file(path, start, end)`，仅返回仓库根内 1-based 行片段；客户端使用 `MCPConnection.stdio(sys.executable, [server_script], env=..., cwd=repo_root, timeout=30)` + `async with`。
- 实测结果：
  - `registry.register_tools(conn)` 注册工具名 `["read_file"]`；
  - 直接 `await registry.aexecute_tool("read_file", {"path":"src/main/java/Demo.java","start":1,"end":2})` 返回 `status="success"`，`text` 为带行号的两行源码，`data` 含 `mcp` 原始响应；
  - 通过本地 mock OpenAI-compatible 端点运行 `await agent.arun(...)`：共 2 次 HTTP 请求，请求 `tools` 中工具名为 `["read_file"]`，发送 1 条 tool result 消息，最终回答 `{"findings":[]}`，`agent_status="completed"`、`agent_model_calls=2`；
  - 退出 `async with` 后 registry 自动注销 `read_file`，`registry.list_tools()` 为空。
- 注意：MCP 工具只能通过 `await agent.arun` / `registry.aexecute_tool` 在连接生命周期内异步调用；同步 `agent.run` 不适用于 MCP 工具。此结论仅验证 HelloAgents 客户端桥接与本地 spike server，T2-3 仍需用本仓库实际 MCP server 复验并补充工具白名单/只读限制。

## 4. 实际 import 与最小示例

```python
import json
from jsonschema import Draft202012Validator
from hello_agents import Config, HelloAgentsLLM, SimpleAgent, ToolRegistry
from hello_agents.tools import Tool, ToolParameter, ToolResponse

llm = HelloAgentsLLM(
    model="your-model",
    api_key="...",          # 运行时由环境变量/配置注入，不写入仓库
    base_url="https://.../v1",
    temperature=0,
    timeout=30,
)
resp = llm.invoke(
    [{"role": "user", "content": "Return ReviewerOutput JSON."}],
    response_format={"type": "json_object"},
)
payload = json.loads(resp.content)
Draft202012Validator(reviewer_output_schema).validate(payload)
llm.close()

class ReadOnlyFileTool(Tool):
    def __init__(self, root):
        super().__init__(name="read_file", description="Read a repository-relative line range.")
        self.root = root
        self.calls = []

    def get_parameters(self):
        return [
            ToolParameter(name="path", type="string", description="POSIX relative path", required=True),
            ToolParameter(name="start", type="integer", description="1-based start line", required=False, default=1),
            ToolParameter(name="end", type="integer", description="1-based end line", required=False, default=20),
        ]

    def run(self, parameters):
        # 生产实现必须在 ToolGateway 中集中做路径穿越/只读/行数上限校验
        ...

registry = ToolRegistry()
registry.register_tool(ReadOnlyFileTool(repo_root))
agent = SimpleAgent(
    name="spike-reviewer",
    llm=llm,
    system_prompt="Use read_file only when needed, then answer with ReviewerOutput JSON.",
    config=Config(debug=False),
    tool_registry=registry,
    enable_tool_calling=True,
    max_tool_iterations=2,
)
answer = agent.run("Review the candidate and return ReviewerOutput JSON.")
```

> 说明：示例中的 `read_file` 校验逻辑应集中在 `ToolGateway`，不要在每个工具中各自实现。真实 API Key 只能来自环境变量/本地 `.env`（已被 `.gitignore` 忽略），不得提交。

## 5. 适配层边界（T3-1 实现目标）

- `LLMBackend`：
  - `complete(messages, **kwargs)` → 文本与 usage/latency；
  - `structured(messages, schema, **kwargs)` → 解析 JSON + `jsonschema` 校验，校验失败抛出显式错误供调用方重试 1 次或降级；
  - `tool_loop(messages, tools, max_iterations, **kwargs)` → 有界只读工具循环，记录 `llm_calls`、`token_in`、`token_out`、`tool_calls`。
- `ToolGateway`：
  - 只暴露白名单只读工具（`read_file`、后续 `search_symbol` / `find_callers` 等）；
  - 统一执行仓库相对 POSIX 路径校验、禁止绝对路径/`..`/盘符/反斜杠、行号范围校验与返回上限；
  - 记录工具调用次数并强制 `max_tool_iterations`。
- 替换后端（原生 OpenAI-compatible function calling 有界循环）不得改变 `LLMBackend` / `ToolGateway` 的调用契约。
- 测试要求：核心包不出现 `hello_agents` import；Adapter 使用本地 mock 或 `respx` 测试，不依赖真实外网与密钥；配置缺 Key 时明确失败并走降级标识。

## 6. 复核与验收

- T3-1 验收：
  1. `grep -R "hello_agents" src/repoguard` 只命中 `agents/hello_adapter.py`（及组合根白名单）；
  2. 结构化输出与工具循环单测在 mock 下通过，Schema 校验失败可被识别；
  3. `README.md` / `THIRD_PARTY_NOTICES.md` 已记录 HelloAgents 依赖、版本、许可证与链接；
  4. T2-3 实现本仓库 MCP server 后，用 `MCPConnection` 复验 `read_file` 与只读白名单（本地 stdio spike 已通过，见 §3.3）；若发现阻塞则启用备用后端并记录实际运行模式。
- 许可证复核：本项目不复制 HelloAgents 源码；如未来改变发布/商用方式，先复核 CC-BY-NC-SA-4.0 原文并调整适配方式。
