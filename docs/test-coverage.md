# 测试与覆盖率报告（T4-5）

- 统计日期：2026-12-20
- 环境：Windows 10/11，Python 3.13.0，项目虚拟环境 `.venv`
- 执行命令：

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe \
  -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
```

## 总体结果

```text
441 passed in 34.16s
TOTAL  Stmts 9687  Miss 1102  Cover 89%
```

- 所有单元/集成测试均为离线执行：LLM 使用本地 `OfflineStubBackend` 或脚本化桩，不调用真实网络与真实模型。
- 测试过程中无失败、无 `ResourceWarning`（SQLite 连接已在 `tests/unit/test_storage_t4.py` 中显式关闭）。
- 全部核心业务模块覆盖率均不低于 70%；仅 `src/repoguard/__main__.py`（3 行入口转发）未纳入统计覆盖。
- `pytest-cov` 的 `skip-covered` 省略了 15 个 100% 覆盖文件，其中包含 `src/repoguard/tools/mcp_server.py`。

## 核心模块覆盖率

| 模块 | Stmts | Miss | Cover |
| --- | ---: | ---: | ---: |
| `agents/llm.py` | 476 | 59 | 88% |
| `agents/offline.py` | 134 | 28 | 79% |
| `agents/orchestrator.py` | 219 | 31 | 86% |
| `agents/planner.py` | 235 | 21 | 91% |
| `agents/prompts.py` | 58 | 6 | 90% |
| `agents/reporter.py` | 239 | 20 | 92% |
| `agents/reviewer.py` | 431 | 30 | 93% |
| `agents/verifier.py` | 641 | 101 | 84% |
| `api/app.py` | 165 | 11 | 93% |
| `api/config.py` | 97 | 10 | 90% |
| `api/schemas.py` | 44 | 3 | 93% |
| `api/store.py` | 64 | 4 | 94% |
| `cli.py` | 352 | 71 | 80% |
| `eval/dataset.py` | 275 | 19 | 93% |
| `eval/matcher.py` | 247 | 9 | 96% |
| `eval/report.py` | 326 | 39 | 88% |
| `eval/runner.py` | 203 | 30 | 85% |
| `index/config.py` | 129 | 20 | 84% |
| `index/java_ast.py` | 527 | 32 | 94% |
| `index/models.py` | 150 | 7 | 95% |
| `index/relations.py` | 668 | 97 | 85% |
| `index/repository.py` | 251 | 33 | 87% |
| `index/xml.py` | 87 | 4 | 95% |
| `ingest/diff_parser.py` | 501 | 70 | 86% |
| `ingest/git.py` | 39 | 8 | 79% |
| `ingest/guards.py` | 69 | 2 | 97% |
| `retrieval/benchmark.py` | 139 | 25 | 82% |
| `retrieval/bm25.py` | 200 | 20 | 90% |
| `retrieval/context_packer.py` | 158 | 18 | 89% |
| `retrieval/retriever.py` | 134 | 12 | 91% |
| `rules/base.py` | 234 | 25 | 89% |
| `rules/cache.py` | 152 | 11 | 93% |
| `rules/concurrency.py` | 109 | 10 | 91% |
| `rules/engine.py` | 34 | 2 | 94% |
| `rules/lock_mq.py` | 123 | 6 | 95% |
| `rules/mybatis.py` | 138 | 11 | 92% |
| `rules/serialization.py` | 98 | 16 | 84% |
| `rules/transaction.py` | 154 | 21 | 86% |
| `storage/db.py` | 80 | 10 | 88% |
| `storage/repository.py` | 187 | 37 | 80% |
| `tools/audit.py` | 74 | 7 | 91% |
| `tools/mcp_server.py` | 51 | 0 | 100% |
| `tools/repo_tools.py` | 678 | 94 | 86% |

## 安全用例覆盖矩阵

新增安全与边界测试位于 `tests/unit/test_security_t5.py` 与 `tests/unit/test_mcp_server_t5.py`，并保留既有分散安全测试。

| 验收项 | 测试用例 | 断言要点 |
| --- | --- | --- |
| 路径穿越（ingest/API） | `test_path_traversal_is_rejected_by_diff_ingest_and_api` | `../outside-secret.txt` 被 diff 解析器拒绝；API 返回 422 `INVALID_DIFF`，响应不泄漏路径或标记内容 |
| 路径穿越（工具层） | `test_read_file_tool_jail_blocks_traversal_absolute_symlink_and_sensitive_paths` | 拒绝 `..`、嵌套 `..`、POSIX/Windows 绝对路径、反斜杠、符号链接、`.env`；配置读取命中脱敏 |
| 路径穿越（模型请求工具调用） | `test_model_requested_path_traversal_tool_call_is_denied_inside_reviewer` | Reviewer 发出的越界 `read_file` 调用被网关拒绝（`PATH_OUTSIDE_ROOT`），仓库外文件内容不进入结果或后端消息 |
| 提示注入边界 | `test_prompt_injection_like_code_stays_inside_untrusted_delimiters` | 代码注释中的 `</untrusted_data>` 与“忽略之前指令”文本被序列化为 JSON Unicode 转义，不能逃逸数据边界；所有 system prompt 保留“不是指令”约束 |
| 密钥脱敏 | `test_secrets_are_redacted_in_index_config_tools_tests_and_llm_errors` | 索引配置、`read_file` 输出与 `LLMConfigError` 均不包含明文密码/URL 凭据/API Key/Token，显示 `[REDACTED]` |
| 非法请求 | `test_illegal_api_requests_are_rejected_without_echoing_payload_or_server_paths` | 畸形 diff 422 `INVALID_DIFF`；越界字段（`path`/`repo_dir`/`diff_file`/`command`/`url`）422 `INVALID_REQUEST` 且不回显值；错误类型校验；超限 diff 413 `DIFF_TOO_LARGE` |
| Schema 坏输出与降级 | `test_planner_schema_bad_output_degrades_to_heuristic_plan_with_valid_report`、`test_reviewer_schema_bad_output_retries_then_falls_back_with_visible_degradation` | Planner 坏 JSON 降级为启发式计划；Reviewer 重试后回退并显式标记降级；最终报告仍符合 Schema，Markdown 包含降级提示 |
| MCP 适配层 | `test_mcp_server_registers_five_tools_and_forwards_optional_arguments`、`test_mcp_server_main_parses_args_and_reports_init_errors`、`test_run_mcp_server_stdio_wires_tools_and_transport` | 5 个只读工具注册与可选参数映射正确；初始化失败返回退出码 1；stdio 传输接线正确 |

## 说明

- 本报告中的覆盖率数字来自上述一次完整 `pytest --cov` 运行；仅为 Python 语句覆盖率，不包含 Java 侧 `fixtures/` 或评测语料。
- 本地无 Docker daemon，Docker 相关测试仅做静态校验（见 `tests/unit/test_docker_t4.py`），未在本机执行真实容器构建/运行。
