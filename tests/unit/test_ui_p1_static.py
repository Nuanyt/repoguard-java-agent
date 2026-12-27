"""P1 本地工作台前端静态约束：元素引用、API 端点与离线安全边界。"""

from __future__ import annotations

import re
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[2] / "src" / "repoguard" / "ui" / "static"


def test_p1_workbench_dom_references_and_required_controls():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    ids = re.findall(r'id="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    id_set = set(ids)
    for required in (
        "wb-source-ide",
        "wb-ide-badge",
        "wb-ide-scan-current",
        "wb-ide-scan-selection",
        "wb-source-github",
        "wb-github-inspect-btn",
        "wb-scan-submit",
        "wb-scan-cancel",
        "wb-scan-progress",
        "wb-code-viewer",
        "wb-findings-list",
        "wb-timeline",
        "wb-feedback-summary",
    ):
        assert required in id_set
    referenced = set(re.findall(r'\$\("([^"]+)"\)', js))
    assert referenced <= id_set
    assert re.search(r'\son[a-z]+\s*=', html, flags=re.I) is None
    assert "eval(" not in js


def test_p1_frontend_uses_local_api_and_session_header_without_remote_assets():
    for name in ("index.html", "app.js", "styles.css"):
        text = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert "http://" not in text
        assert "https://" not in text
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    for endpoint in (
        "/ui/api/ide/status",
        "/ui/api/ide/scan?target=",
        "/ui/api/ide/jump",
        "/ui/api/github/repo/inspect",
        "/ui/api/scans",
        "/ui/api/feedback/stats",
    ):
        assert endpoint in js
    assert "/events" in js
    assert "/code" in js
    assert "/feedback" in js
    assert "X-RepoGuard-UI" in js
    assert "EventSource" not in js
