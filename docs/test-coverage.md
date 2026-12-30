# 测试与覆盖率报告（T4-5 / T5-1 ～ T5-8 / P0 / P1 / P2 / P3）

- 统计日期：2026-12-30
- 环境：Windows 10/11，Python 3.13.0，项目虚拟环境 `.venv`
- 执行命令：

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe \
  -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
```

## 总体结果

```text
774 passed, 2 skipped (776 collected) in 139.01s (0:02:19)
TOTAL  Stmts 22004  Miss 3013  Cover 86%
```

- 统计命令补充：Windows 下如临时目录清理被环境策略拦截，可加 `--basetemp .repoguard/pytest-tmp` 将测试临时目录放在工作区内（`.repoguard/` 已忽略）。

- 所有单元/集成测试均为离线执行：LLM 使用本地 `OfflineStubBackend` 或脚本化桩，GitHub API/JWT 使用本地 mock RSA 密钥与 `httpx.MockTransport`，不调用真实网络与真实模型；SQLite 队列/发布状态/扫描元数据使用临时文件库或内存库；P2 的 IntelliJ 协议使用 mock、Worker/eval/index/MCP 使用受控 mock/子进程桩，LLM 连接测试使用 mock HTTP。
- P1 新增 `tests/unit/test_scan_models.py`、`test_scan_events.py`、`test_scan_rules.py`、`test_scan_local.py`、`test_scan_github_repo.py`、`test_ui_scan_api.py`、`test_ui_github_scan_api.py`、`test_ide_bridge.py`、`test_ui_p1_static.py`；覆盖统一快照/事件脱敏、规则快扫与逐行状态、本地跳过原因与上限、GitHub SHA 固定/归档安全/错误映射、扫描 API/SSE/取消/超时/过期/恢复/反馈、IDE Bridge 握手/token/未保存/选区/过期/跳转与前端静态约束。
- P2 新增 `tests/unit/test_intellij_bridge.py`、`test_github_private.py`、`test_worker_service.py`、`test_tasks_eval_index.py`、`test_mcp_page.py`、`test_settings_llm.py`、`test_ui_p2_static.py`；覆盖 IntelliJ 协议（中文路径/未保存内容/选区/`jump_to`/失败 ack/回环与 `protocol_version`）、GitHub 私有 `public/app/pat` 认证/allowlist/脱敏/错误映射/清理、Worker 白名单启停/日志/队列/进程树 mock、eval/index 任务参数/进度/取消/结果下载/`test` split 警告、MCP 配置一致性/只读自检/路径不泄漏、设置来源/掩码/留空保持/原子 `.env` 写入/LLM 分类错误、P2 前端静态约束与安全文案。
- IDE 免插件集成新增 `tests/unit/test_ide_local.py`；覆盖一键配置（VS Code `tasks.json`/`settings.json`、IntelliJ `External Tools.xml`、JSONC 合并、保留旧任务/工具、幂等与非法文件不覆盖）、选区文本推导、真实本地 HTTP 工作台下的 `ide_vscode`/`ide_intellij` 全文件与选区扫描、运行文件发现、路径/参数校验、未连接插件时 `code`/`idea64` 跳转兜底与 409 降级、CLI `setup` 入口及前端深链/入口静态约束。
- 工作台路径选择补充 `tests/unit/test_path_picker.py`；覆盖“代码扫描 → 本地 git 范围”的只读文件夹浏览接口（子目录排序/隐藏目录过滤/`.git` 标记/父目录/截断/主目录默认值）、`UI_HEADER_REQUIRED`/`UI_SESSION_REQUIRED`/`no-store` 与非法路径错误，以及前端“选择路径”入口与弹窗控件静态约束。
- 界面结构与排版优化补充 `tests/unit/test_ui_p2_static.py` 的 `test_grouped_navigation_and_simplified_layout_static`：约束 4 个主导航 `data-nav`、左侧 2 个导航分区、页内二级页签 `data-view`、高级与实验室 8 个页签的 3 个视觉分组、`VIEW_GROUPS`/`groupLastView`、设置核心字段/高级折叠/仅提交变更、MCP 两栏与工具卡片，以及 `.nav-section`/`.subnav.subnav-grouped`/`.settings-advanced`/`.mcp-layout` 样式存在。
- P3 新增 `tests/unit/test_skills.py`、`test_deep_scan.py`、`test_p3_pages.py`；覆盖内置 skills 清单引用校验/无效拒绝原因/启用持久化/API/扫描规则组映射与全选等价、全行深审默认关闭/确认/提示注入隔离/有效与伪造证据/行块与成本限制/取消/Schema 失败降级/离线 stub 与 mock 响应、Docker 只读检测与日志脱敏/不可用提示、质量看板扫描/反馈/离线与 live 评测分组、P3 前端静态约束与实验文案。真实 live 深审与真实 Docker/桌面壳未实测。
- 六项排查与优化新增 `tests/unit/test_llm_live_integration.py`（6 项）：覆盖真实 LLM 后端动态构建（`.env` 优先级与保存后即时生效）、`.env` 空值行保存不错位、GitHub/LLM 自定义 CA（`REPOGUARD_CA_BUNDLE`）与 TLS 错误分类、设置页 active model/模板静态约束、前端错误引导；另在 `test_ui_p2_static.py` 补充免插件文件/选区、真实模型展示与模板断言。
- 后续改进路线（P0/P1/P2）新增测试：
  - `test_eval_live_compare.py`：`repoguard eval-compare` 参数校验、规则基线与 Agent live 对比汇总、Schema 合法率/降级率/P50/P95/token/成本与 Markdown 渲染；
  - `test_model_policy.py`：付费/免费/本地模型档位判定、免费思考模型关闭 thinking、429 指数退避、截断扩容重试、reasoning token 计入预算、设置连接测试适配、扫描/状态暴露 `adapter` 决策摘要；
  - `test_scan_retrieval_context.py`：Reviewer 注入 AST/BM25 相关上下文并包在 `<untrusted_data>`、预算裁剪、扫描复用预建索引缓存、`REPOGUARD_SCAN_RETRIEVAL_CONTEXT=0` 可关闭且时间线可见；
  - `test_agent_flow_feedback_regression.py`：Agent 四阶段摘要（任务拆解/模型适配决策/执行推进/结果校验）、Planner 重试/降级与 Reviewer 反思轨迹、反馈回归候选导出接口与下载；
  - `test_diagnostics.py`：环境自检端口/代理/TLS/模型状态、TLS 探测成功/失败/超时、不返回密钥、路由鉴权与默认 API 不注册；
  - `test_observability_p23.py`：结构化 JSONL 日志按键/值脱敏、保留字段不可覆盖、嵌套截断、损坏行跳过、`ScanManager` 落日志不含源码、质量看板成本/降级率/平均耗时/P95 与 live 评测汇总；
  - `test_red_team_p23.py`：工具白名单/路径越界/`.git` 敏感目录/调用预算、本地工作台 Host/Origin/Cookie 边界、深审未确认/未开启与非法模式拒绝、扫描目录敏感文件过滤；
  - `test_dependency_audit.py`：`pip-audit` JSON 解析、漏洞摘要与 Markdown 渲染、退出码；
  - `tests/e2e/test_playwright_ui.py`（Playwright + 系统 Edge）：导航与页签、路径弹窗竞态与文件选择、本地 Agent 扫描四阶段摘要/时间线、设置页模型模板与保存、质量看板/反馈回归下载、环境自检；
  - `tests/e2e/modules.test.mjs`（Node 内置测试）：`ui-shared.js`/`agent-flow.js` ES 模块纯函数测试。
- 测试过程除已知并发/轮询用例在 Windows 高负载下偶发时序抖动（单独或复跑通过，不涉及产品逻辑）外无失败；真实 VS Code/IntelliJ 宿主插件交互、真实 GitHub 私有仓库在线权限、真实 Worker 进程树、真实 Docker daemon 与真实付费模型线上调用不在离线测试覆盖范围，需按 [`p1-scan-and-ide.md`](p1-scan-and-ide.md)、[`p2-intellij-private-services.md`](p2-intellij-private-services.md)、[`p3-enhancements.md`](p3-enhancements.md) 与 [`install-and-diagnostics.md`](install-and-diagnostics.md) 手工验收；GLM-4.7-Flash 免费模型小样本 Live 结果见 [`live-eval-v1.md`](live-eval-v1.md)。
- 全部核心业务模块覆盖率均不低于 70%；仅 `src/repoguard/__main__.py`（3 行入口转发）未纳入统计覆盖。
- `pytest-cov` 的 `skip-covered` 省略了 24 个 100% 覆盖文件。
- 本统计不包含本地 `uvicorn` + `curl` 冒烟脚本；该冒烟另验证了 Webhook 合法（202）、重放（200 duplicate）、篡改/缺签名头（401）、超大（413）、不支持事件（204）及日志不含 secret/签名/请求体正文；另做过 `repoguard ui` 启动/鉴权与 P1 API/IDE Bridge 隔离冒烟；P2 管理页面与 IntelliJ 宿主交互见手工验收清单。

## 核心模块覆盖率

| 模块 | Stmts | Miss | Cover |
| --- | ---: | ---: | ---: |
| `agents/hello_adapter.py` | 61 | 9 | 85% |
| `agents/llm.py` | 573 | 76 | 87% |
| `agents/offline.py` | 134 | 28 | 79% |
| `agents/orchestrator.py` | 226 | 33 | 85% |
| `agents/planner.py` | 235 | 21 | 91% |
| `agents/prompts.py` | 58 | 6 | 90% |
| `agents/reporter.py` | 239 | 20 | 92% |
| `agents/reviewer.py` | 451 | 31 | 93% |
| `agents/verifier.py` | 640 | 99 | 85% |
| `api/app.py` | 298 | 24 | 92% |
| `api/config.py` | 322 | 24 | 93% |
| `api/schemas.py` | 65 | 4 | 94% |
| `api/store.py` | 91 | 4 | 96% |
| `cli.py` | 605 | 158 | 74% |
| `eval/dataset.py` | 275 | 19 | 93% |
| `eval/matcher.py` | 247 | 9 | 96% |
| `eval/report.py` | 330 | 32 | 90% |
| `eval/runner.py` | 236 | 28 | 88% |
| `feedback.py` | 90 | 9 | 90% |
| `index/config.py` | 129 | 20 | 84% |
| `index/java_ast.py` | 527 | 32 | 94% |
| `index/models.py` | 150 | 7 | 95% |
| `index/relations.py` | 668 | 97 | 85% |
| `index/repository.py` | 254 | 34 | 87% |
| `index/xml.py` | 87 | 4 | 95% |
| `ingest/diff_parser.py` | 501 | 70 | 86% |
| `ingest/git.py` | 39 | 6 | 85% |
| `ingest/guards.py` | 73 | 2 | 97% |
| `retrieval/benchmark.py` | 139 | 25 | 82% |
| `retrieval/bm25.py` | 200 | 20 | 90% |
| `retrieval/context_packer.py` | 158 | 18 | 89% |
| `retrieval/retriever.py` | 134 | 12 | 91% |
| `rules/base.py` | 234 | 23 | 90% |
| `rules/cache.py` | 152 | 11 | 93% |
| `rules/concurrency.py` | 109 | 9 | 92% |
| `rules/engine.py` | 39 | 2 | 95% |
| `rules/lock_mq.py` | 123 | 6 | 95% |
| `rules/mybatis.py` | 138 | 10 | 93% |
| `rules/serialization.py` | 98 | 16 | 84% |
| `rules/transaction.py` | 154 | 20 | 87% |
| `storage/db.py` | 80 | 10 | 88% |
| `storage/repository.py` | 487 | 127 | 74% |
| `integrations/github_auth.py` | 163 | 12 | 93% |
| `integrations/github_repo.py` | 570 | 77 | 86% |
| `scan/deep_scan.py` | 101 | 13 | 87% |
| `scan/events.py` | 118 | 2 | 98% |
| `scan/manager.py` | 867 | 130 | 85% |
| `scan/scanner.py` | 647 | 85 | 87% |
| `scan/sources/common.py` | 74 | 11 | 85% |
| `scan/sources/local.py` | 209 | 52 | 75% |
| `skills/loader.py` | 156 | 18 | 88% |
| `ui/dashboard.py` | 155 | 25 | 84% |
| `ui/docker_page.py` | 162 | 35 | 78% |
| `ui/env.py` | 86 | 14 | 84% |
| `ui/ide_bridge.py` | 523 | 105 | 80% |
| `ui/ide_local.py` | 664 | 126 | 81% |
| `ui/launcher.py` | 219 | 62 | 72% |
| `ui/logging.py` | 122 | 15 | 88% |
| `ui/mcp_page.py` | 212 | 19 | 91% |
| `ui/path_picker.py` | 98 | 22 | 78% |
| `ui/router.py` | 257 | 32 | 88% |
| `ui/scan_routes.py` | 350 | 89 | 75% |
| `ui/schemas.py` | 462 | 63 | 86% |
| `ui/security.py` | 108 | 12 | 89% |
| `ui/services.py` | 555 | 160 | 71% |
| `ui/settings.py` | 534 | 61 | 89% |
| `ui/settings_routes.py` | 38 | 7 | 82% |
| `ui/skills_routes.py` | 31 | 1 | 97% |
| `ui/tasks.py` | 892 | 218 | 76% |
| `tools/audit.py` | 74 | 7 | 91% |
| `tools/mcp_server.py` | 51 | 0 | 100% |
| `tls.py` | 20 | 2 | 90% |
| `tools/repo_tools.py` | 678 | 94 | 86% |
| `webhook/github.py` | 231 | 28 | 88% |
| `webhook/github_api.py` | 299 | 20 | 93% |
| `webhook/jobs.py` | 404 | 59 | 85% |
| `webhook/processor.py` | 169 | 14 | 92% |
| `webhook/publication.py` | 157 | 5 | 97% |
| `webhook/publisher.py` | 286 | 19 | 93% |
| `webhook/receipts.py` | 95 | 23 | 76% |
| `webhook/security.py` | 209 | 20 | 90% |
| `webhook/worker.py` | 126 | 12 | 90% |

## 安全用例覆盖矩阵

新增安全与边界测试位于 `tests/unit/test_security_t5.py`、`tests/unit/test_mcp_server_t5.py`、`tests/unit/test_github_app_t5.py`、`tests/unit/test_webhook_t5.py` 与 `tests/unit/test_feedback_t5.py`，并保留既有分散安全测试。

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
| GitHub App 权限与 token 安全（T5-1） | `test_app_jwt_is_short_lived_rs256_and_installation_token_is_cached`、`test_installation_token_errors_do_not_leak_response_body_jwt_or_private_key`、`test_permission_manifest_is_minimal_and_documented_in_readme` | RS256 JWT 有效期 ≤10 分钟、installation token 缓存与到期刷新；权限仅 `contents: read`/`pull_requests: write`/`metadata: read`，不申请 `issues: write`；错误/日志/repr 不泄漏响应体、JWT、token 或私钥 |
| GitHub App 配置与 allowlist（T5-1） | `test_api_settings_load_github_app_and_webhook_env_without_leaking_secrets`、`test_repository_allowlist_is_exact_case_insensitive_and_fail_closed`、`test_github_app_config_validation` | 环境变量解析与非法配置拒绝；allowlist 精确、大小写不敏感、空 allowlist fail closed；secret 不在 `repr`/`/health` 中出现 |
| Webhook 验签与大小上限（T5-2） | `test_webhook_signature_failures_are_401_before_json_parsing`、`test_webhook_body_size_limit_returns_413_before_reading`、`test_read_limited_body_enforces_stream_limit_without_content_length`、`test_signature_helpers_are_constant_time_shape_and_handle_edge_cases` | 缺头/篡改/错误密钥/错误前缀/非法签名均 401；坏 JSON + 坏签名先返回 401（验签先于解析）；`Content-Length` 与流式累计均强制大小上限并返回 413 |
| Webhook 重放/幂等（T5-2） | `test_webhook_replay_returns_200_duplicate_without_duplicate_record`、`test_webhook_receipts_persist_in_sqlite_across_restart_and_store_no_body` | 同 delivery、换 delivery 重放同一签名 payload 均返回 200 duplicate 且不重复记录；SQLite 重启后仍幂等；表结构不保存 webhook 正文且 DB 中无正文标记 |
| Webhook 过滤/allowlist/日志（T5-2） | `test_webhook_ignores_unsupported_event_action_and_draft_and_logs`、`test_webhook_repository_allowlist_is_fail_closed_and_case_insensitive`、`test_webhook_requires_secret_configuration_and_does_not_use_api_key_auth` | 非 `pull_request`/不支持 action/草稿/非 allowlist 返回 204 并记录元数据日志；空 allowlist 拒绝所有；未配置 secret 返回 503；日志与响应不含 secret、签名或请求体正文 |
| 持久化任务队列与并发领取（T5-3） | `test_webhook_enqueues_single_job_atomically_across_duplicates_and_restart`、`test_sqlite_queue_concurrent_claim_never_double_claims`、`test_queue_reclaims_expired_lease_recovers_after_restart_and_stops_at_max_attempts`、`test_in_memory_queue_retry_backoff_completion_and_validation`、`test_sqlite_queue_terminal_updates_validation_and_clear` | Webhook 重复/换 delivery 重放与重启后仅一个任务；`BEGIN IMMEDIATE` 下 4 线程领取 10 个任务不重复；租约过期回收并受最大尝试次数限制；状态迁移/清理/校验；SQLite 表不保存 diff 或源码 |
| GitHub API 与 Worker（T5-3） | `test_github_api_client_fetches_pr_meta_diff_and_paginated_files`、`test_github_api_backoff_honors_retry_after_for_429_403_and_5xx`、`test_github_api_retry_exhaustion_permanent_errors_and_network_errors`、`test_github_api_diff_limits_invalid_responses_and_config_validation`、`test_worker_runs_full_review_pipeline_and_persists_report`、`test_worker_marks_superseded_when_pr_head_advanced_before_review`、`test_worker_retries_transient_github_errors_with_bounded_attempts`、`test_cli_worker_once_processes_empty_queue_and_validates_config` | PR 元数据/diff/分页 files 拉取；429/403 rate-limit/5xx 按 `Retry-After`/`X-RateLimit-Reset`/指数退避且错误摘要不含 token/响应体；HEAD 推进不审查；瞬态错误有限重试、永久错误直接失败；Worker CLI 与环境变量校验 |
| 评论发布与过期保护（T5-4） | `test_publisher_posts_summary_and_selected_inline_comments_then_rerun_is_idempotent`、`test_publisher_upserts_existing_markers_and_records_state_without_duplicates`、`test_publisher_head_moved_posts_no_comments_and_worker_marks_superseded`、`test_publisher_inline_confidence_boundary_and_added_line_range_selection` | 摘要 marker 创建/更新 upsert；最多 3 条行内评论且仅 `CRITICAL/HIGH`、置信度 ≥0.80、命中新增行、`side=RIGHT`；同一 head/fingerprint 重跑不重复评论；HEAD 推进（含写入前复核）不发任何评论并标记 `superseded`；不泄漏证据/源码 |
| 发布降级与重试（T5-4） | `test_publisher_inline_422_falls_back_into_summary_and_is_not_retried`、`test_publisher_retries_429_and_403_rate_limit_and_5xx_with_backoff`、`test_publisher_403_forbidden_is_permanent_and_worker_fails_without_infinite_retry`、`test_publisher_transient_failure_retries_job_bounded_then_fails`、`test_publisher_permanent_diff_error_validation_and_worker_mark_failed`、`test_sqlite_publication_state_roundtrip_upsert_validation_and_clear`、`test_worker_with_sqlite_publisher_posts_once_and_persists_state` | 行内 422 不重试该位置且合并进摘要；429/403 rate-limit/5xx 退避成功或耗尽后记录 `failed` 并在任务上限内重试；永久 403/非法 diff 不无限重试；`publication_comments` 持久化/upsert/清理/校验且不保存正文；Worker 与 SQLite 发布状态端到端 |
| 评论指令解析与映射（T5-5） | `test_parse_feedback_command_supports_actions_targets_and_notes`、`test_parse_feedback_command_ignores_plain_comments_and_rejects_unknown`、`test_repository_feedback_ownership_duplicate_and_rule_stats` | `/rg accept/false-positive/ignore` 数字 ID 与 8–64 位 fingerprint 映射；普通评论忽略、未知指令/缺失/非法目标拒绝；仅最新 run 且 repo/PR 匹配的 finding 可写；`feedback_receipts` 重放幂等；按规则统计含 12 条规则与 unknown，`auto_rule_changes=false` 且不自动改规则 |
| 反馈验签/权限/归属（T5-5） | `test_signed_issue_comment_feedback_requires_association_and_maps_finding`、`test_issue_comment_rejects_forged_unknown_external_and_wrong_scope`、`test_issue_comment_with_memory_store_is_ignored_without_write` | 仅 `issue_comment` PR `created` + allowlist + `OWNER/MEMBER/COLLABORATOR` 可写；伪造签名验签先返回 401；外部用户/未知指令/非 PR/旧 run/错误 PR/缺 delivery 均不写入；同一评论重放 200 duplicate 且只记一次；日志/响应不含评论正文、note、secret |
| 鉴权反馈 API 与 CLI 统计（T5-5） | `test_feedback_api_requires_configured_api_key_and_validates_ownership`、`test_feedback_api_unavailable_for_in_memory_store`、`test_cli_feedback_stats_outputs_json_and_markdown` | 未配置 `REPOGUARD_API_KEY` 即使 localhost 也 401；错误/缺失 key 401；跨 repo/PR/旧 run/不存在 finding 404；多余字段/非法 action 422；内存 store 503；`GET /feedback/stats` 与 `repoguard feedback stats --format json|md --output` 输出规则统计且不修改规则 |
| 评测集 v1 扩容与冻结（T5-6） | `tests/unit/test_eval_benchmark_v1.py`（4 项） | 120 条（70 正 / 50 负）、72/24/24 切分、5 仓库、60 合成 PR 分组、12 条规则全覆盖；`freeze_v1.json` 哈希/计数/test_case_ids/双标 20% 与加载结果一致；dev 规则基线复跑 46/0/0 且 `real_only` 正样本触发为 0；V1 目标阈值与 Markdown 渲染一致 |

| 部署与 CI 静态校验（T5-7） | `tests/unit/test_deploy_t5.py`（Compose/Workflow/文档 3 项 + 预算上限 9 项） | Compose 回环端口、只读根文件系统、`cap_drop: ALL`、命名卷、`github` profile Worker 与只读私钥挂载；CI 在 PR 上运行 ruff/compileall/离线测试覆盖率与 rules eval dev+val 且不引用 Secrets；live eval 仅 `workflow_dispatch`/`schedule`、repo guard、`environment: live-eval`、`--max-cost-cny`、不内联 key；部署文档覆盖 Compose/tunnel/VPS/备份；预算上限在 case 间跳过并如实标记失败、异常成本值归零 |
| V1 端到端与发布收尾（T5-8） | `tests/unit/test_v1_e2e.py`、`tests/unit/test_release_t5.py` | 签名 Webhook 入队与重放去重 → SQLite 队列 → Worker 审查并发布摘要/行内评论 → 再次轮询不重复评论 → 评论指令反馈与重放幂等 → 鉴权 `/feedback/stats` 计数且声明不自动改规则；版本 `0.2.0` 在包/Compose/部署文档/README 一致，Gate G5 核对表如实区分离线通过项与待真实验证项 |
| IntelliJ 协议与静态约束（P2） | `tests/unit/test_intellij_bridge.py`（5 项） | 回环握手/token/`protocol_version=1`/`client_type=intellij` 来源标签；中文路径、未保存 `Document.getText()`、当前文件与选区扫描；`jump_to` 成功/失败 `jump_ack` 与磁盘降级文案；插件 `plugin.xml`/Action/描述文件/Gradle 静态结构与安全不变量；不提交 jar/zip 产物 |
| GitHub 私有仓库认证（P2） | `tests/unit/test_github_private.py`（12 项） | `public/app/pat` 模式与标签归一化；私有 allowlist fail-closed；PAT 缺失/文件校验不泄漏；App token 缓存与错误映射；私有 inspect 元数据/分支/树不返回源码；扫描记录 commit SHA 与 auth_label；错误与状态/日志/API/SQLite 不含 token/私钥/PAT；临时目录清理 |
| Worker 服务管理与队列（P2） | `tests/unit/test_worker_service.py`（10 项） | 固定命令/当前 Python/环境与状态机；重启与异常退出 `error`；启动前配置检查；spawn 失败脱敏；优雅停止超时后进程树终止 mock；运行/日志读取脱敏；路由鉴权与仅白名单 `worker`；缺失配置 409 不启动；队列分页/筛选/别名/错误脱敏；接口不接受任意命令 |
| eval/index 任务页（P2） | `tests/unit/test_tasks_eval_index.py`（10 项） | eval 默认数据集/split/`test` 警告确认/live 预检；成功摘要/日志/下载与失败路径；live 结果标记；取消超时终止进程树 mock；index 默认缓存/缓存目录限制/固定参数；index 成功统计/JSON+MD/失败路径；任务 ID 校验/重启恢复/列表；路由鉴权/别名/下载/不泄漏密钥；真实 index CLI 任务完成且不暴露源码 |
| MCP 配置助手（P2） | `tests/unit/test_mcp_page.py`（5 项） | 配置与 `tools/mcp_server.py` 单一工具定义一致且使用当前 Python 固定 stdio 命令；仓库根校验不泄漏路径；自检成功/不匹配/失败/超时且不返回工具内容；路由鉴权/配置/工具列表/错误；真实 stdio 自检只返回摘要 |
| 设置与 LLM 测试（P2） | `tests/unit/test_settings_llm.py`（7 项） | 配置来源优先级、密钥掩码与就绪缺失项；保存保留注释/未改条目且留空保持密钥；校验错误不泄漏密钥；路由鉴权/掩码/不落盘；LLM 测试成功与错误分类；缺失/不支持/覆盖时保持已存密钥；`live_llm_configured` 要求 provider+model+凭据/Base URL |
| P2 前端静态约束（P2） | `tests/unit/test_ui_p2_static.py`（3 项） | P2 视图/导航/关键控件 ID 存在且无内联事件/eval；仅本地端点与 `X-RepoGuard-UI`、无 `EventSource`/外链；页面明确磁盘降级、GitHub 脱敏/allowlist、Worker 可选/白名单、eval `test` 警告、MCP 仅本地 stdio、设置掩码/留空保持/非 SQLite 等安全文案 |
| 内置能力与技能选择（P3） | `tests/unit/test_skills.py`（5 项） | 8 个内置清单覆盖 12 条规则且无重复、工具/Prompt 引用存在；非法/JAR 外字段/未知规则或工具/缺失 Prompt/重复 ID 被拒绝并给出原因；启用状态持久化与禁用/冲突/无规则错误；API 鉴权与开关校验；扫描按技能限定规则且与全选等价 |
| 全行 LLM 深审实验（P3） | `tests/unit/test_deep_scan.py`（7 项） | 默认关闭与 `confirm_deep_scan` 确认；离线 stub 链路与 experimental 标签；提示注入转义与行块限制；合法 finding 接受/伪造引文丢弃；目标行与最大批次降级及 skipped 状态；成本上限停止与取消传播；Schema 失败降级不循环重试 |
| Docker 只读页、质量看板与 P3 静态约束（P3） | `tests/unit/test_p3_pages.py`（7 项） | Docker 不可用/daemon 未运行/停止/部分运行/运行中状态与脱敏日志、固定只读命令、无自动启动/暴露/隧道；路由鉴权；看板扫描/反馈统计聚合与离线/live eval 分开、auto_rule_changes=false 与限制文案；P3 页面/导航/控件与安全文案静态约束 |
| IDE 免插件配置与跳转（工作台补充） | `tests/unit/test_ide_local.py`（9 项） | 一键写入 VS Code/IntelliJ 配置并合并 JSONC/XML、幂等与非法文件不覆盖；选区推导（向前/反向/CRLF/占位符）；真实 uvicorn 工作台下两种 IDE 全文件与选区扫描并打开深链、空选区回退整文件；工作台缺失与越界错误；`REPOGUARD_VSCODE_BIN`/`REPOGUARD_IDEA_BIN` 跳转命令与 409 复制降级；CLI setup 入口与前端深链静态约束 |
| 本地路径选择弹窗（工作台补充） | `tests/unit/test_path_picker.py`（6 项） | 只读目录列表排序、隐藏目录/文件过滤、`.git` 目录与文件识别、父目录/主目录默认值、500 条截断；`include_files=1` 时目录优先并返回 `is_dir` 与文件条目供本地文件/文件夹等字段选择；相对/不存在/非目录/控制字符/超长路径错误；会话与请求头鉴权、`no-store`、默认 API 不注册路由；Git/本地/索引/MCP 表单“选择路径”按钮与弹窗控件存在且无内联事件 |
| 真实 LLM 接入与 GitHub TLS（六项优化） | `tests/unit/test_llm_live_integration.py`（6 项） | `.env` 空值行保存不错位且密钥留空保持；设置保存后 live 后端即时构建、`/ui/api/status` 与 `/health` 返回具体模型名与连接状态；设置页 active model 与模板静态约束；`REPOGUARD_CA_BUNDLE` 自定义 CA 生效与 TLS 错误分类 |

## 说明

- 本报告中的覆盖率数字来自上述一次完整 `pytest --cov` 运行；仅为 Python 语句覆盖率，不包含 Java 侧 `fixtures/`、IntelliJ 插件源码或评测语料。
- 本地无 Docker daemon，Docker 相关测试仅做静态校验（见 `tests/unit/test_docker_t4.py`），未在本机执行真实容器构建/运行；本地浏览器关键路径已由 `tests/e2e/test_playwright_ui.py`（Playwright + 系统 Edge）覆盖；真实 IntelliJ/VS Code 宿主插件、真实 GitHub 私有网络、真实 Worker 进程树、真实付费模型线上调用与真实 LLM live 深审需按 P1/P2/P3 文档手工验收。
