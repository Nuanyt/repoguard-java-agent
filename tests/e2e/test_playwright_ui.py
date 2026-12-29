"""Playwright 端到端 UI 测试（使用本机 Edge channel=headless，不访问外网）。

运行：.venv/Scripts/python.exe -m pytest -q tests/e2e/test_playwright_ui.py
"""

from __future__ import annotations

import shutil
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from repoguard.api import ApiSettings, create_app

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_SERVICE = ROOT / "fixtures" / "java-fixture-repo" / "src" / "main" / "java" / "com" / "repoguard" / "fixture" / "OrderService.java"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def ui_server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ui-e2e")
    project = tmp / "project"
    java_file = project / "src/main/java/com/repoguard/fixture/OrderService.java"
    java_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_SERVICE, java_file)
    settings = ApiSettings(host="127.0.0.1", api_key="e2e-test-key", db_path=str(tmp / "e2e.db"))
    app = create_app(settings, enable_ui=True, project_root=project, environ={})
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        pytest.fail("E2E UI server failed to start")
    yield {"base_url": base_url, "project": project, "java_file": java_file}
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="msedge", headless=True)
        except Exception as exc:  # noqa: BLE001 - 无 Edge 环境跳过
            pytest.skip(f"无法启动系统 Edge（Playwright channel=msedge）：{exc}")
        yield browser
        browser.close()


@pytest.fixture()
def page(browser, ui_server):
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def _collect_console(msg):
        if msg.type != "error":
            return
        # 忽略 favicon / 静态资源 404 的浏览器通用控制台提示（不反映页面脚本异常）
        if "favicon" in msg.text or "Failed to load resource" in msg.text:
            return
        errors.append(msg.text)

    page.on("console", _collect_console)
    page._e2e_errors = errors  # type: ignore[attr-defined]
    yield page
    page.close()
    assert errors == [], f"页面运行出现 JS 错误: {errors}"


def _goto(page, ui_server, query: str = ""):
    page.goto(ui_server["base_url"] + "/" + query, wait_until="domcontentloaded")
    page.wait_for_selector(".nav-item", timeout=15000)


def test_dashboard_navigation_groups_and_tabs(page, ui_server):
    _goto(page, ui_server, "?view=dashboard")
    page.wait_for_selector("#status-cards .card", timeout=15000)
    assert page.locator(".nav-item").count() == 4
    labels = page.locator(".nav-item .nav-label").all_inner_texts()
    assert labels == ["启动中心", "代码扫描", "历史与质量", "高级与实验室"]
    assert page.locator("#model-chip").inner_text().startswith("模型：")

    page.locator('.nav-item[data-nav="scan"]').click()
    page.wait_for_function("() => document.getElementById('top-title').textContent.includes('代码扫描')")
    assert page.locator('#view-scan [data-view="workbench"]').is_visible()
    page.locator('#view-scan [data-view="workbench"]').click()
    page.wait_for_function("() => document.getElementById('top-title').textContent.includes('逐行扫描')")

    page.locator('.nav-item[data-nav="advanced"]').click()
    page.wait_for_function("() => document.getElementById('top-title').textContent.includes('设置与模型')")
    advanced_tabs = page.locator('#view-settings .subnav-item').all_inner_texts()
    assert advanced_tabs == ["设置与模型", "环境自检", "能力中心", "评测任务", "索引任务", "GitHub 与 Worker", "MCP 配置", "部署与 Docker"]
    page.locator('#view-settings .subnav-item[data-view="eval"]').click()
    page.wait_for_function("() => document.getElementById('top-title').textContent.includes('评测任务')")
    page.locator('.nav-item[data-nav="history"]').click()
    page.wait_for_function("() => document.getElementById('top-title').textContent.includes('历史记录')")
    assert page.locator('#view-history .subnav-item[data-view="quality"]').is_visible()


def test_path_picker_browses_and_selects_local_file(page, ui_server):
    _goto(page, ui_server, "?view=workbench")
    page.wait_for_selector("#wb-ide-pick-btn", timeout=10000)
    page.locator("#wb-ide-pick-btn").click()
    page.wait_for_selector("#path-picker:not(.is-hidden)", timeout=5000)
    page.locator("#path-picker-path-input").fill(str(ui_server["project"]))
    page.locator("#path-picker-go-btn").click()
    page.wait_for_selector("#path-picker-list .path-picker-item", timeout=8000)
    assert "src" in page.locator("#path-picker-list").inner_text()
    page.locator("#path-picker-path-input").fill(str(ui_server["java_file"].parent))
    page.locator("#path-picker-go-btn").click()
    file_item = page.locator("#path-picker-list .path-picker-item.is-file", has_text="OrderService.java")
    file_item.wait_for(timeout=8000)
    file_item.click()
    page.wait_for_function("() => document.getElementById('wb-ide-path').value.endsWith('OrderService.java')", timeout=5000)
    assert page.locator("#path-picker").evaluate("node => node.classList.contains('is-hidden')") is True


def test_local_agent_scan_renders_agent_flow_and_timeline(page, ui_server):
    _goto(page, ui_server, "?view=workbench")
    page.wait_for_selector('.nav-item[data-nav="scan"]', timeout=10000)
    page.locator('[data-wb-source="local"]').click()
    page.wait_for_selector("#wb-source-local:not(.is-hidden)", timeout=5000)
    page.locator("#wb-local-path").fill(str(ui_server["java_file"]))
    page.locator("#wb-mode").select_option("agent_review")
    page.locator("#wb-agent-backend").select_option("offline")
    page.locator("#wb-max-findings").fill("10")
    page.locator("#wb-scan-submit").click()
    page.wait_for_function(
        "() => /已完成|降级|失败/.test(document.getElementById('wb-status-bar')?.textContent || '')",
        timeout=30000,
    )
    page.wait_for_selector("#wb-agent-flow:not(.is-hidden)", timeout=15000)
    assert page.locator("#wb-agent-flow .wb-agent-phase").count() == 4
    flow_text = page.locator("#wb-agent-flow").inner_text()
    for label in ("任务拆解", "模型适配决策", "执行推进", "结果校验"):
        assert label in flow_text, label
    timeline_text = page.locator("#wb-timeline").inner_text()
    assert "Planner" in timeline_text or "Reviewer" in timeline_text
    assert page.locator("#wb-agent-flow").is_visible()
    assert "离线 stub" in page.locator("#wb-status-bar").inner_text()


def test_settings_templates_and_active_model_card(page, ui_server):
    _goto(page, ui_server, "?view=settings")
    page.wait_for_function("() => !document.getElementById('settings-active-model').textContent.includes('读取中')", timeout=10000)
    assert "离线 stub" in page.locator("#settings-active-model").inner_text()
    zhipu = page.locator('[data-llm-template="zhipu"]')
    assert "免费" in zhipu.inner_text()
    zhipu.click()
    assert page.locator('.settings-input[data-env-key="REPOGUARD_LLM_MODEL"]').input_value() == "glm-4.7-flash"
    assert page.locator('.settings-input[data-env-key="REPOGUARD_LLM_PROVIDER"]').input_value() == "openai-compatible"
    assert "open.bigmodel.cn/api/paas/v4" in page.locator('.settings-input[data-env-key="REPOGUARD_LLM_BASE_URL"]').input_value()
    assert page.locator('[data-llm-template="deepseek"]').inner_text().find("付费") >= 0


def test_diagnostics_page_runs_local_checks_and_tls_probe(page, ui_server):
    _goto(page, ui_server, "?view=diagnostics")
    page.wait_for_function(
        "() => !document.getElementById('diagnostics-summary-text').textContent.includes('正在读取')",
        timeout=15000,
    )
    page.wait_for_selector("#diagnostics-grid .diag-card", timeout=10000)
    titles = page.locator("#diagnostics-grid .diag-card .card-title").all_inner_texts()
    assert "本地端口与监听" in titles
    assert "代理环境变量" in titles
    assert "TLS 与 CA 证书" in titles
    assert "模型配置与连通性" in titles
    assert page.locator("#diagnostics-overall").inner_text() in ("正常", "建议关注", "异常")
    page.locator("#diag-probe-btn").click()
    page.wait_for_function(
        "() => { const t = document.getElementById('diagnostics-summary-text').textContent; return !t.includes('正在运行') && t.includes('TLS 探测：'); }",
        timeout=20000,
    )
    summary = page.locator("#diagnostics-summary-text").inner_text()
    assert "TLS 探测：通过" in summary or "TLS 探测：失败" in summary
    assert page.locator("#diagnostics-grid .diag-card").count() >= 4


def test_quality_dashboard_and_feedback_regression_download(page, ui_server):
    _goto(page, ui_server, "?view=quality")
    page.wait_for_selector("#quality-export-feedback-btn", timeout=10000)
    page.wait_for_function("() => document.querySelectorAll('#quality-scan-summary .quality-meta-card').length > 0 || document.getElementById('quality-scan-summary').textContent.length > 10", timeout=10000)
    button = page.locator("#quality-export-feedback-btn")
    assert button.is_visible()
    with page.expect_download(timeout=15000) as download_info:
        button.click()
    download = download_info.value
    assert download.suggested_filename == "feedback-regression-candidates.jsonl"
    path = download.path()
    assert path is not None
    assert Path(path).exists()
