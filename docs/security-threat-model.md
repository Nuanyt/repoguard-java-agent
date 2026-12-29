# RepoGuard 威胁模型、红队回归与依赖扫描（P2-3）

> 范围：本地工作台、扫描执行链路、Reviewer/LLM 工具调用、GitHub 集成与日志/报告输出。
> 结论：当前项目是**本地只读代码审查工具（非生产多租户服务）**；已实现控制可覆盖主要 abuse case，但不应把本地回环鉴权当作多用户认证，也不应宣称“绝对安全”。

## 1. 资产与安全目标

| 资产 | 安全目标 | 当前落点 |
|---|---|---|
| 被审查仓库源码、diff、未保存缓冲区 | 只读、不执行、不修改、不持久化完整源码或 diff | 扫描临时快照/内存快照；SQLite 只存元数据摘要；规则/Agent 只读 |
| 本地凭据（LLM API Key、GitHub App 私钥、PAT、Webhook Secret、本地 `.env`） | 不进入响应、日志、SQLite、报告、前端存储 | 设置页脱敏保存 `.env`；日志/错误脱敏；索引配置值 `[REDACTED]` |
| 本机文件系统 | 工具只能读取仓库根内的允许路径 | 路径 jail、拒绝 `..`/绝对路径/盘符/反斜杠/符号链接；敏感路径与 `.git`/`.hg`/`.svn`/`.repoguard` 元数据目录拒绝读取 |
| 本地工作台控制面（`/`、`/ui/*`） | 仅本机回环可用，阻止跨站请求与 DNS rebinding | 回环 `Host` 校验 + `Origin` 同源校验 + `X-RepoGuard-UI` 标记 + 会话 Cookie；静态资源 `no-store` |
| LLM 提示词与输出 | 提示注入不能越过只读边界；模型不能编造证据进入报告 | `<untrusted_data>` 边界与转义；只读工具白名单 + 调用预算；Verifier 校验路径/行号/引文/规则；Schema 校验与降级可见 |
| GitHub Webhook 与 Worker 队列 | 请求可信、幂等、仓库白名单 fail-closed | `X-Hub-Signature-256` 常量时间验签；重复 delivery 去重；allowlist 空集拒绝私有仓库；Webhook 不执行仓库代码 |
| 运行状态与成本数据 | 可观测但不泄漏密钥/源码 | 结构化 JSONL 仅元数据；质量看板展示成本/降级率/耗时口径 |

## 2. 信任边界

```mermaid
flowchart LR
    B[本机浏览器] -->|回环 Host/Origin/Cookie/UI 标记| UI[本地工作台 FastAPI]
    UI -->|只读元数据摘要| DB[(SQLite)]
    UI -->|JSONL 脱敏元数据| LOG[.repoguard/logs/ui.jsonl]
    UI --> S[ScanManager]
    S -->|临时只读快照| R[规则引擎 12 条]
    S -->|只读工具白名单 / 预算| A[Planner / Reviewer / Verifier / Reporter]
    A -->|外部 HTTPS 请求，仅提示词+受限上下文| LLM[付费/免费/本地 LLM]
    S -->|allowlist / 固定 SHA / 归档上限| GH[GitHub API / 归档]
    GH -->|Webhook 验签 + 去重| W[Worker / PR 评论]
    S --> O[报告/SSE 事件/历史摘要]
```

关键边界：

1. **浏览器 ↔ 本地工作台**：只监听 `127.0.0.1`；非回环 Host 直接拒绝；`/ui/api/*` 必须同时满足同源 Origin（若提供）、自定义请求头与会话 Cookie；不提供公网认证或多用户隔离。
2. **工作台 ↔ 仓库文件**：工具参数只能来自白名单、经规范化与路径 jail 校验；扫描源码/未保存缓冲区不写 SQLite。
3. **工作台 ↔ LLM 提供方**：发送的是受限上下文与提示词，不含 API Key；`ca_bundle` 可配置自定义 CA，意味着信任该 CA 签发的本地拦截证书。
4. **GitHub ↔ 工作台**：Webhook 入口按固定顺序做 body 大小限制 → HMAC 验签 → JSON/字段校验；私有仓库访问必须显式认证并命中 allowlist。
5. **运行日志/报告 ↔ 查看者**：日志和看板不返回源码、diff 或密钥；看板仅聚合扫描/eval 元数据。

## 3. 威胁与缓解（按滥用场景）

| # | 威胁场景 | 影响 | 已有控制 | 红队/回归测试证据 |
|---|---|---|---|---|
| T1 | 模型诱导工具读取仓库外文件（`../`、盘符、UNC、符号链接） | 读取本机敏感文件 | `canonical_repo_path` 严格拒绝 `..`/绝对路径/盘符/反斜杠；路径 jail 逐段检查 symlink；网关只允许 `read_file/query_ast/search_code/run_rule` | `tests/unit/test_security_t5.py::test_read_file_tool_jail_blocks_traversal_absolute_symlink_and_sensitive_paths`；`tests/unit/test_red_team_p23.py::test_red_team_readonly_tool_gateway_blocks_unlisted_tools_escapes_and_budget_abuse` |
| T2 | 工具/模型请求执行 shell、写文件、删除、读取 `.env`/密钥/`.git` 元数据 | 命令执行或凭据泄漏 | 工具白名单拒绝未授权工具；`SENSITIVE_FILENAMES`/`SENSITIVE_SUFFIXES`/`.env.*` 与 `.git`/`.hg`/`.svn`/`.repoguard` 路径拒绝；配置值索引脱敏 | 同上；`test_secrets_are_redacted_in_index_config_tools_tests_and_llm_errors`；`test_model_requested_path_traversal_tool_call_is_denied_inside_reviewer` |
| T3 | 源码/注释中注入指令（含伪造 `</untrusted_data>` 标签、要求忽略规则或输出空结果） | 模型被劫持、误报/漏报或输出越界 | 候选与代码统一经 `serialize_untrusted_payload` 转义并包在 `<untrusted_data>`；系统提示声明数据非指令；只读工具仍受网关约束；Verifier 校验证据 | `test_prompt_injection_like_code_stays_inside_untrusted_delimiters` |
| T4 | 模型编造文件/行号/证据或输出坏 JSON | 报告虚假发现或流程崩溃 | 服务端引文/行号/规则/作用域校验；丢弃原因可见；Schema 校验失败重试后降级为确定性规则结果 | `test_planner_schema_bad_output_degrades_to_heuristic_plan_with_valid_report`；`test_reviewer_schema_bad_output_retries_then_falls_back_with_visible_degradation` |
| T5 | 本地工作台被恶意网页跨站调用 / DNS rebinding / 伪造本地请求 | 读取本地状态、触发扫描或设置修改 | Host 只允许回环；API 校验 Origin 同源、请求头与会话 Cookie；Cookie `HttpOnly` + `SameSite=Strict`；响应 `no-store` | `test_ui_host_origin_header_and_cookie_security`；`test_red_team_ui_guard_blocks_dns_rebinding_cross_origin_and_missing_session` |
| T6 | 密钥出现在日志、错误消息、响应或报告中 | 凭据泄漏 | 日志单行化与正则脱敏；结构化日志按键名/值双重脱敏；错误消息清洗；设置接口只回显掩码；报告/摘要不包含原文 | `test_log_sanitizer_and_tail_limits`；`test_ui_logs_endpoint_sanitizes_and_validates`；`test_structured_log_redacts_secret_fields_and_never_overrides_reserved_keys` |
| T7 | 通过 API 启动未授权实验模式、超大 diff、非法路径或注入字段 | 资源滥用、越权读取 | 实验深审默认关闭且需显式确认；未知模式/字段/超大 payload 返回 4xx 且不回显内容；本地路径校验存在/可读/非 symlink；扫描响应与 SSE 不含源码/密钥 | `test_illegal_api_requests_are_rejected_without_echoing_payload_or_server_paths`；`test_red_team_scan_api_rejects_unconfirmed_experimental_mode_and_filters_sensitive_files` |
| T8 | 伪造/重放 GitHub Webhook 触发 Worker 或私库访问 | 未授权审查、队列污染 | HMAC-SHA256 常量时间验签；body 大小限制先于 JSON 解析；delivery 去重；allowlist fail-closed；不支持事件/草稿忽略 | `tests/unit/test_webhook*.py`（验签失败 401、重放 200、body 限制 413、allowlist 关闭等） |
| T9 | 大仓库/大归档/工具返回过大导致资源耗尽 | 内存/磁盘/费用失控 | 归档大小/条目/解压总量限制；扫描文件数/单文件大小上限；网关响应字节上限与调用预算；LLM 成本/调用上限与超时；Token 计数计入 reasoning | `test_red_team_readonly_tool_gateway_blocks_unlisted_tools_escapes_and_budget_abuse`；`tests/unit/test_scan_github_repo.py`；`tests/unit/test_model_policy.py` |

## 4. 红队回归清单（P2-3 新增）

- `tests/unit/test_red_team_p23.py`
  - 工具网关拒绝 `shell/execute_command/write_file/delete_file/git_diff` 等非白名单工具；
  - 拒绝 `../`、`..\\`、绝对路径、UNC、`.env`、`.git/config` 等路径且不泄漏敏感标记；
  - 网关响应过大/调用预算用尽后拒绝调用；
  - 工作台拒绝非回环 Host、跨站 Origin、缺少 UI 标记/会话 Cookie，且不返回 API Key；
  - 深审未确认（422）与未开启（403）均被拒绝；非法模式（`auto_fix`）被拒绝；扫描目录内的 `.env`/配置文件不会进入结果或响应。
- 既有安全用例继续作为回归基线：`tests/unit/test_security_t5.py`、`tests/unit/test_ui_p0.py`、`tests/unit/test_webhook*.py`。

本次红队测试发现并修复了一个真实缺口：`read_file` 此前可读取仓库内 `.git/config`（可能包含远端 URL 内嵌凭据）。现已在 `src/repoguard/ingest/guards.py` 将 `.git`、`.hg`、`.svn`、`.repoguard` 等元数据目录纳入敏感路径集合，统一拒绝读取。

## 5. 依赖扫描（pip-audit）

- 脚本：`scripts/dependency_audit.py`（dev 依赖已固定 `pip-audit==2.10.1`）。
- 命令：

```bash
.venv/Scripts/python.exe scripts/dependency_audit.py \
  --json-output .repoguard/dep-audit.json \
  --markdown-output docs/dependency-audit.md
```

- 本次结果（2026-12-29 UTC）：扫描当前 `.venv` 中 **91 个依赖包，0 条已知漏洞**；完整记录见 [`dependency-audit.md`](dependency-audit.md)。
- 边界：只覆盖当前虚拟环境已安装包，不代表未安装的传递依赖新版本或源代码级漏洞；漏洞库需要联网更新，修复仍需人工评估兼容性并重跑测试。

## 6. 残余风险与后续建议

1. **本地回环不是多用户认证**：如果本机存在恶意进程或用户主动把端口暴露到公网，控制面仍可能被本机其他用户访问；不要将工作台绑定 `0.0.0.0` 或通过隧道暴露（启动参数已拒绝非回环 Host）。
2. **LLM 数据出境**：使用外部 API 时，提示词与受限代码上下文会发送给模型提供方；敏感仓库应改用本地 Ollama 或经审批的私有模型，并保持 `rules_fast` 零外部调用。
3. **自定义 CA bundle**：为解决本机 HTTPS 拦截，本机 `.env` 配置了合并 CA bundle；该文件若混入不可信根证书会扩大中间人风险，应仅包含明确信任的本地加速工具根证书并限制文件权限。
4. **模型行为风险**：免费模型仍有限流、Schema 失败与降级；所有降级都会在扫描状态/报告中明示，不能把降级结果当作真实 LLM 效果。
5. **日志与依赖**：结构化日志目前追加写入 `ui.jsonl`，尚未实现自动轮转；高频率部署需增加轮转/保留策略。pip-audit 只做已知漏洞扫描，建议在发布前固定执行并归档报告。
6. **非目标**：本工具不执行仓库代码、不自动修复、不自动修改规则；如需扩展写操作必须重新做权限模型与审计设计。
