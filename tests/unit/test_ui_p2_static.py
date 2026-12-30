"""P2 前端静态约束：页面/控件、P2 API 端点、安全文案与本地资产边界。"""

from __future__ import annotations

import re
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[2] / "src" / "repoguard" / "ui" / "static"

P2_NAV_VIEWS = ("github", "eval", "index", "mcp", "settings")

P2_SECTION_IDS = (
    "view-github",
    "view-eval",
    "view-index",
    "view-mcp",
    "view-settings",
)

P2_HTML_IDS = (
    # 工作台 GitHub 认证
    "wb-github-auth-mode",
    "wb-github-auth-status",
    "wb-github-auth-guidance",
    "wb-github-inspect-result",
    # GitHub 与 Worker 页面
    "gh-refresh-btn",
    "gh-auth-cards",
    "worker-refresh-btn",
    "worker-start-btn",
    "worker-stop-btn",
    "worker-restart-btn",
    "worker-error",
    "worker-missing",
    "worker-summary",
    "worker-logs-tail",
    "worker-logs-refresh-btn",
    "worker-logs-output",
    "queue-status-filter",
    "queue-refresh-btn",
    "queue-counts",
    "queue-jobs-list",
    "queue-summary",
    "queue-prev-btn",
    "queue-page-info",
    "queue-next-btn",
    "webhook-copy-btn",
    "webhook-url-info",
    # 评测任务页面
    "eval-form",
    "eval-dataset",
    "eval-split",
    "eval-mode",
    "eval-backend",
    "eval-max-findings",
    "eval-max-cost-cny",
    "eval-test-warning",
    "eval-test-confirm",
    "eval-live-hint",
    "eval-error",
    "eval-submit",
    "eval-refresh-btn",
    "eval-progress",
    "eval-tasks-list",
    # 索引任务页面
    "index-form",
    "index-repo-root",
    "index-cache-dir",
    "index-force",
    "index-changed-only",
    "index-error",
    "index-submit",
    "index-refresh-btn",
    "index-progress",
    "index-tasks-list",
    # MCP 配置页面
    "mcp-repo-root",
    "mcp-load-btn",
    "mcp-copy-btn",
    "mcp-selfcheck-btn",
    "mcp-error",
    "mcp-selfcheck-result",
    "mcp-config-json",
    "mcp-instructions",
    "mcp-tool-summary",
    "mcp-tools-list",
    # 设置与模型页面
    "settings-refresh-btn",
    "settings-save-btn",
    "settings-llm-test-btn",
    "settings-restart",
    "settings-error",
    "settings-success",
    "settings-llm-test-result",
    "settings-notice",
    "settings-llm-readiness",
    "settings-llm-fields",
    "settings-github-readiness",
    "settings-github-fields",
    "settings-service-fields",
)

P2_JS_ENDPOINTS = (
    "/ui/api/github/repo/inspect",
    "/ui/api/config/llm/test",
    "/ui/api/mcp/config",
    "/ui/api/mcp/self-check",
    "/ui/api/services/worker/status",
    "/ui/api/services/worker/",
    "/ui/api/services/worker/logs?tail=",
    "/ui/api/settings",
    "/ui/api/tasks/eval",
    "/ui/api/tasks/index",
    "/ui/api/tasks?kind=",
    "/ui/api/jobs?",
    "/ui/api/tasks/",
    "/download?format=",
    "/cancel",
    "/logs?tail=",
)


def _static_texts() -> tuple[str, str, str]:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    return html, js, css


def test_p2_navigation_sections_and_controls_present_without_inline_handlers():
    html, js, _ = _static_texts()
    ids = re.findall(r'id="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    id_set = set(ids)
    for view in P2_NAV_VIEWS:
        assert f'data-view="{view}"' in html
        assert f'id="view-{view}"' in html
    for required in P2_SECTION_IDS + P2_HTML_IDS:
        assert required in id_set, required
    referenced = set(re.findall(r'\$\("([^"]+)"\)', js))
    assert referenced <= id_set
    for control_id in P2_HTML_IDS:
        # 每个 P2 控件都应由脚本显式绑定/读取，避免只展示不工作的假控件。
        assert f'"{control_id}"' in js, control_id
    # P2 新增控件不应引入内联事件处理器或 eval 动态执行。
    for name in ("index.html", "app.js"):
        text = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert re.search(r"\son[a-z]+\s*=", text, flags=re.I) is None
        assert "eval(" not in text


def test_p2_frontend_uses_only_local_endpoints_and_session_header():
    html, js, css = _static_texts()
    for text in (html, js, css):
        assert "http://" not in text
        assert "https://" not in text
    for endpoint in P2_JS_ENDPOINTS:
        assert endpoint in js, endpoint
    assert "X-RepoGuard-UI" in js
    assert "EventSource" not in js


def test_p2_pages_copy_explicit_security_scope_and_fallback_wording():
    html, js, _ = _static_texts()
    # 工作台：IDE 未连接/未保存内容的磁盘降级说明。
    assert "未保存" in html
    assert "磁盘文件" in js
    assert "无法读取未保存内容" in js
    assert "复制文件路径:行号" in js
    # GitHub 私有仓库：公开 / App / PAT、allowlist、凭据脱敏。
    for phrase in ("公开 / GitHub App / PAT", "allowlist", "脱敏"):
        assert phrase in html
    assert "GITHUB_REPO_NOT_FOUND" in js
    # Worker：可选服务、仅白名单 worker、日志脱敏与 Webhook 说明。
    for phrase in (
        "可选服务",
        "只允许管理白名单内的 worker 服务",
        "不执行仓库代码",
        "worker.log",
        "Webhook Secret",
        "/webhooks/github",
    ):
        assert phrase in html
    # 评测：stub/live 区分、test split 冻结警告与显式确认。
    for phrase in ("stub，非真实模型", "live（真实 LLM，需完整配置）", "test split 警告", "冻结测试集", "开发调参期不得使用"):
        assert phrase in html
    assert "必须显式勾选警告确认" in js
    # 索引：默认缓存目录、仅缓存、不返回源码/敏感配置。
    for phrase in (".repoguard/index", "只读索引缓存", "不返回完整源码或敏感配置", "changed-only"):
        assert phrase in html
    # MCP：单一工具定义、当前 Python、stdio、只读与仅本地标准输入输出。
    for phrase in ("5 个只读工具", "stdio", "当前 Python", "仅本地标准输入输出"):
        assert phrase in html or phrase in js
    mcp_page_text = (
        Path(__file__).resolve().parents[2] / "src" / "repoguard" / "ui" / "mcp_page.py"
    ).read_text(encoding="utf-8")
    assert "不暴露公网" in mcp_page_text
    # 设置：来源优先级、密钥掩码与留空保持、不写入 SQLite/日志。
    for phrase in ("进程环境变量", ".env", "默认值", "仅显示是否已配置", "留空表示保持已有值", "不会把配置写入 SQLite 或日志"):
        assert phrase in html


def test_grouped_navigation_and_simplified_layout_static():
    """导航收束为 4 个主入口：扫描→结果→历史/质量为主线，其余收进高级与实验室。"""
    html, js, css = _static_texts()
    for nav in ("dashboard", "scan", "history", "advanced"):
        assert f'data-nav="{nav}"' in html, nav
    for old_nav in ("tasks", "integrations", "config"):
        assert f'data-nav="{old_nav}"' not in html, old_nav
    for view in ("scan", "workbench", "history", "quality", "eval", "index", "github", "mcp", "docker", "skills", "settings", "diagnostics"):
        assert f'data-view="{view}"' in html, view
    assert html.count('class="subnav-item') >= 12
    assert "VIEW_GROUPS" in js and "groupLastView" in js
    assert 'advanced: { nav: "advanced", views: ["settings", "diagnostics", "skills", "eval", "index", "github", "mcp", "docker"] }' in js
    assert "SETTINGS_CORE_FIELDS" in js and "settings-advanced" in js and "changedOnly" in js
    assert "mcp-layout" in html and "mcp-tool-card" in js
    assert ".subnav {" in css and ".settings-advanced {" in css and ".mcp-layout {" in css
    # 左侧主导航拆为 2 个功能分区；高级与实验室 8 个页签按功能边界拆为 3 个视觉分组（不改变 data-view/data-nav 逻辑）。
    assert html.count('class="nav-section"') == 2
    for label in ("审查主线", "扩展与实验"):
        assert label in html
    assert html.count('class="subnav subnav-grouped"') == 8
    assert html.count('class="subnav-group"') == 24
    for label in ("模型与自检", "能力与评测", "集成与部署"):
        assert label in html
    assert ".nav-section {" in css and ".subnav.subnav-grouped {" in css and ".subnav-group + .subnav-group {" in css


def test_ide_zero_plugin_llm_controls_and_quality_eval_layout_static():
    """IDE 免插件磁盘扫描、真实 LLM 状态/模板与质量看板评测条目布局约束。"""
    html, js, css = _static_texts()
    for required in (
        "wb-ide-path",
        "wb-ide-pick-btn",
        "wb-ide-line-start",
        "wb-ide-line-end",
        "wb-ide-disk-scan-btn",
        "settings-active-model",
        "settings-active-model-status",
        "settings-active-model-meta",
        "settings-llm-templates",
    ):
        assert f'id="{required}"' in html, required
        assert f'"{required}"' in js, required
    assert "submitIdeDiskScan" in js and "wb-ide-disk-box" in html
    assert "LLM_TEMPLATES" in js and "applyLlmTemplate" in js
    assert "GITHUB_TLS_ERROR" in js and "GITHUB_PROXY_ERROR" in js


def test_agent_flow_and_feedback_regression_ui_static():
    """Agent 四阶段摘要、检索/模型适配时间线标签与反馈回归导出入口存在。"""
    html, js, css = _static_texts()
    assert 'id="wb-agent-flow"' in html
    assert 'id="quality-export-feedback-btn"' in html
    for token in ("renderAgentFlow", "agent_summary", "model_policy", "retrieval_context", "flowStatusLabel"):
        assert token in js, token
    assert "/ui/api/feedback/regression?download=1" in js
    for token in ("/ui/api/feedback/regression", "feedback_regression_candidates"):
        assert token in Path(
            Path(__file__).resolve().parents[2] / "src" / "repoguard"
        ).joinpath("ui", "scan_routes.py").read_text(encoding="utf-8") or token in Path(
            Path(__file__).resolve().parents[2] / "src" / "repoguard"
        ).joinpath("storage", "repository.py").read_text(encoding="utf-8")
    assert ".wb-agent-flow {" in css and ".wb-agent-flow-grid {" in css


def test_diagnostics_page_and_api_static():
    html, js, css = _static_texts()
    for required in ("view-diagnostics", "diagnostics-summary", "diagnostics-grid", "diag-probe-btn", "diag-refresh-btn"):
        assert required in html, required
    assert "loadDiagnostics" in js and "/ui/api/diagnostics" in js and "renderDiagnostics" in js
    assert ".diagnostics-grid {" in css
    routes = (
        Path(__file__).resolve().parents[2] / "src" / "repoguard" / "ui" / "scan_routes.py"
    ).read_text(encoding="utf-8")
    assert "/ui/api/diagnostics" in routes and "collect_diagnostics" in routes
    assert "quality-eval-item" in js and ".quality-eval-item" in css
    assert "REPOGUARD_CA_BUNDLE" in js
