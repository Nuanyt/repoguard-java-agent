# 测试与覆盖率报告（T4-5 / T5-1 ～ T5-8 / P0 / P1）

- 统计日期：2026-12-27
- 环境：Windows 10/11，Python 3.13.0，项目虚拟环境 `.venv`
- 执行命令：

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe \
  -m pytest -q --cov=repoguard --cov-report=term-missing:skip-covered
```

## 总体结果

```text
635 passed, 2 skipped in 50.08s
TOTAL  Stmts 16517  Miss 2064  Cover 88%
```

- 所有单元/集成测试均为离线执行：LLM 使用本地 `OfflineStubBackend` 或脚本化桩，GitHub API/JWT 使用本地 mock RSA 密钥与 `httpx.MockTransport`，不调用真实网络与真实模型；SQLite 队列/发布状态/扫描元数据使用临时文件库或内存库。
- P1 新增 `tests/unit/test_scan_models.py`、`test_scan_events.py`、`test_scan_rules.py`、`test_scan_local.py`、`test_scan_github_repo.py`、`test_ui_scan_api.py`、`test_ui_github_scan_api.py`、`test_ide_bridge.py`、`test_ui_p1_static.py`；覆盖统一快照/事件脱敏、规则快扫与逐行状态、本地跳过原因与上限、GitHub SHA 固定/归档安全/错误映射、扫描 API/SSE/取消/超时/过期/恢复/反馈、IDE Bridge 握手/token/未保存/选区/过期/跳转与前端静态约束。
- 测试过程无失败且已清理测试侧 SQLite 连接，无 `ResourceWarning`；真实 VS Code 宿主、真实 GitHub 网络/限流、live LLM 与真实浏览器 DOM 交互不在离线测试覆盖范围，需按 [`p1-scan-and-ide.md`](p1-scan-and-ide.md) 手工验收。
- 全部核心业务模块覆盖率均不低于 70%；仅 `src/repoguard/__main__.py`（3 行入口转发）未纳入统计覆盖。
- `pytest-cov` 的 `skip-covered` 省略了 23 个 100% 覆盖文件。
- 本统计不包含本地 `uvicorn` + `curl` 冒烟脚本；该冒烟另验证了 Webhook 合法（202）、重放（200 duplicate）、篡改/缺签名头（401）、超大（413）、不支持事件（204）及日志不含 secret/签名/请求体正文；另做过 `repoguard ui` 启动/鉴权与 P1 API/IDE Bridge 隔离冒烟。

## 核心模块覆盖率

| 模块 | Stmts | Miss | Cover |
| --- | ---: | ---: | ---: |
| `agents/llm.py` | 476 | 59 | 88% |
| `agents/offline.py` | 134 | 28 | 79% |
| `agents/orchestrator.py` | 219 | 31 | 86% |
| `agents/planner.py` | 235 | 21 | 91% |
| `agents/prompts.py` | 58 | 6 | 90% |
| `agents/reporter.py` | 239 | 20 | 92% |
| `agents/reviewer.py` | 428 | 30 | 93% |
| `agents/verifier.py` | 640 | 99 | 85% |
| `api/app.py` | 236 | 15 | 94% |
| `api/config.py` | 210 | 11 | 95% |
| `api/schemas.py` | 65 | 4 | 94% |
| `api/store.py` | 91 | 4 | 96% |
| `cli.py` | 463 | 102 | 78% |
| `eval/dataset.py` | 275 | 19 | 93% |
| `eval/matcher.py` | 247 | 9 | 96% |
| `eval/report.py` | 330 | 32 | 90% |
| `eval/runner.py` | 236 | 28 | 88% |
| `feedback.py` | 90 | 9 | 90% |
| `index/config.py` | 129 | 20 | 84% |
| `index/java_ast.py` | 527 | 32 | 94% |
| `index/models.py` | 150 | 7 | 95% |
| `index/relations.py` | 668 | 97 | 85% |
| `index/repository.py` | 251 | 33 | 87% |
| `index/xml.py` | 87 | 4 | 95% |
| `ingest/diff_parser.py` | 501 | 70 | 86% |
| `ingest/git.py` | 39 | 6 | 85% |
| `ingest/guards.py` | 69 | 2 | 97% |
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
| `integrations/github_repo.py` | 488 | 69 | 86% |
| `scan/events.py` | 118 | 2 | 98% |
| `scan/manager.py` | 787 | 121 | 85% |
| `scan/scanner.py` | 430 | 54 | 87% |
| `scan/sources/common.py` | 74 | 11 | 85% |
| `scan/sources/local.py` | 209 | 52 | 75% |
| `ui/ide_bridge.py` | 523 | 109 | 79% |
| `ui/launcher.py` | 218 | 62 | 72% |
| `ui/router.py` | 144 | 13 | 91% |
| `ui/scan_routes.py` | 254 | 65 | 74% |
| `ui/schemas.py` | 414 | 64 | 85% |
| `tools/audit.py` | 74 | 7 | 91% |
| `tools/mcp_server.py` | 51 | 0 | 100% |
| `tools/repo_tools.py` | 678 | 94 | 86% |
| `webhook/github.py` | 231 | 28 | 88% |
| `webhook/github_api.py` | 299 | 20 | 93% |
| `webhook/jobs.py` | 372 | 55 | 85% |
| `webhook/processor.py` | 134 | 8 | 94% |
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

## 说明

- 本报告中的覆盖率数字来自上述一次完整 `pytest --cov` 运行；仅为 Python 语句覆盖率，不包含 Java 侧 `fixtures/` 或评测语料。
- 本地无 Docker daemon，Docker 相关测试仅做静态校验（见 `tests/unit/test_docker_t4.py`），未在本机执行真实容器构建/运行。
