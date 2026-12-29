# 前端模块化与端到端测试现代化

- 日期：2026-12-29
- 目标：拆分前端脚本、补关键路径 Playwright E2E，并区分“行为测试”与“静态文本约束测试”的占比。

## 1. 前端 ES 模块拆分（渐进式）

`index.html` 原本就以 `<script type="module" src="/ui/assets/app.js">` 加载，已新增两个无 DOM 依赖、可独立单测的 ES 模块：

| 模块 | 职责 | 被谁使用 |
|---|---|---|
| `src/repoguard/ui/static/modules/ui-shared.js` | 模型档位文案（免费/付费/本地/离线）、适配摘要（`modelAdapterBrief`）、Agent 阶段状态文案（`flowStatusLabel`） | `app.js` 顶部 import |
| `src/repoguard/ui/static/modules/agent-flow.js` | `summarizeAgentFlow(payload)`：从扫描时间线提取 `agent_summary` 的四阶段、降级路径与证据计数（纯函数） | `app.js` `renderAgentFlow` |

- `src/repoguard/ui/router.py` 的 `_asset_version()` 现在扫描 `static/*.js`、`static/*.css` 与 `static/modules/*.js|*.css` 的最新 mtime，模块改动也会触发浏览器缓存失效。
- Node 内置测试可直接运行：`node --test tests/e2e/modules.test.mjs`（2 条，验证档位/适配摘要/阶段文案与四阶段提取）。
- 遗留说明：`app.js`（约 5480 行）与 `styles.css`（约 4370 行）仍为单体，本次按“新逻辑出模块 + 纯函数可测试”渐进拆分；后续可按视图（scan/settings/quality）继续拆分，不在本次大改业务逻辑以降低回归风险。

## 2. Playwright E2E（5 条关键路径）

文件：`tests/e2e/test_playwright_ui.py`；使用 `pytest` fixture 启动独立 uvicorn 测试实例（临时 SQLite + 临时项目目录，`environ={}` 确保不读取真实 `.env`、不访问外网），通过 Playwright 启动系统 Edge（`channel="msedge"`，无需下载 Chromium 二进制）。

| # | 用例 | 覆盖路径 | 断言要点 |
|---|---|---|---|
| 1 | `test_dashboard_navigation_groups_and_tabs` | 启动中心 → 代码扫描 → 逐行扫描 → 高级与实验室 → 设置/评测 → 历史与质量 | 4 个主导航文案、高级页签 7 项顺序、页面切换、JS 无错误 |
| 2 | `test_path_picker_browses_and_selects_local_file` | 工作台 → 选择文件弹窗 → 前往目录 → 点击文件 → 填入 | 弹窗打开/关闭、目录与文件条目、`#wb-ide-path` 回填 |
| 3 | `test_local_agent_scan_renders_agent_flow_and_timeline` | 本地上传 OrderService.java → Agent 复核（离线 stub）→ 结果 | 扫描完成、`#wb-agent-flow` 四阶段卡片（任务拆解/模型适配决策/执行推进/结果校验）、时间线、状态栏 |
| 4 | `test_settings_templates_and_active_model_card` | 设置页 → 智谱免费模板 | 当前生效模型离线 stub、模板标注免费/付费、Provider/Model/Base URL 自动填充 `glm-4.7-flash` |
| 5 | `test_quality_dashboard_and_feedback_regression_download` | 质量看板 → 导出反馈回归候选 | 看板加载、点击按钮触发下载 `feedback-regression-candidates.jsonl` |

运行结果（2026-12-29，本机 Edge）：**5 passed in 13.23s**；每个页面对 `pageerror` 与脚本 console error 做断言。

```bash
.venv/Scripts/python.exe -m pytest -q tests/e2e/test_playwright_ui.py
node --test tests/e2e/modules.test.mjs
```

依赖：`pyproject.toml` dev 额外选项新增 `playwright==1.66.1`；未安装 Playwright 或无系统 Edge 时自动 skip（不会阻断 CI/离线单测）。首次本地验证需 `pip install -e ".[dev]"`，无需 `playwright install`（使用系统 Edge channel）。

## 3. 行为测试 vs 静态约束测试占比（按 pytest 收集项启发式统计）

统计方法：运行 `pytest --collect-only` 得到全部用例；对 `tests/e2e/` 单列为 E2E；其余用例所在函数源码若引用 `_static_texts`、`index.html`、`app.js`、`styles.css`、`static` 等静态资源记号，则归为“静态文本/DOM 约束测试”，其余归为“行为/契约测试”（含单元、API、扫描链路、CLI、存储、评测等）。启发式可能把少数混合断言用例归到行为类，仅用于观察构成比例。

| 类别 | 数量 | 占比 | 说明 |
|---|---:|---:|---|
| 行为/契约测试（单元 + API + 扫描/Agent 链路 + 存储/CLI/评测） | 739 | 97.5% | 真实调用函数、FastAPI TestClient、临时仓库/扫描管理器、MockTransport、SQLite 等 |
| 静态文本/DOM 约束测试 | 14 | 1.8% | 主要集中在 `test_ui_p1_static.py`、`test_ui_p2_static.py`、`test_p3_pages.py`、`test_ui_p0.py` 等，防止安全文案/导航/控件 ID 回归 |
| Playwright E2E | 5 | 0.7% | 真实浏览器（Edge）+ 真实本地 uvicorn 工作台覆盖导航、路径弹窗、本地 Agent 扫描、模型模板、质量看板下载 |
| pytest 合计 | 758 | 100% | 另有 Node ES 模块测试 2 条（`node --test`） |

结论：核心功能测试以真实行为/契约为主（>97%），静态测试只占约 2% 且作为快速安全约束；E2E 补齐了真实浏览器交互与布局/事件绑定层，避免仅靠字符串断言导致“菜单点不动”这类漏检。
