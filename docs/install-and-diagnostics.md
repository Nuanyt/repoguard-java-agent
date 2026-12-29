# 安装、部署与体验优化（uv tool / 一键安装 / 环境自检 / Docker smoke）

## 1. 安装方式

### 方式 A：uv tool 安装（推荐给本机已安装 uv 的用户）

```powershell
# 在 RepoGuard 仓库根目录执行；采用 --editable，确保 prompts/ 与 schemas/ 源码目录可用
uv tool install --force --editable .
# 确保 %USERPROFILE%\.local\bin（Windows）或 ~/.local/bin（Linux/macOS）在 PATH 中
repoguard --help
repoguard ui
```

> 说明：`prompts/` 与 `schemas/` 位于仓库顶层而非 Python 包内，因此使用 `--editable` 安装（源码目录作为安装源）；已在隔离目录 `UV_TOOL_DIR/UV_TOOL_BIN_DIR` 实测安装并运行 `repoguard --help` 成功。直接 `uv tool install .` 非 editable 模式当前不包含顶层 prompt/schema 文件，不推荐。

### 方式 B：一键安装脚本

```powershell
# Windows PowerShell（检测到 uv 时走 uv tool install --editable，否则创建 .venv + pip install -e .）
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# 带开发/测试依赖（pytest、playwright、ruff 等）
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithDev
```

```bash
# Linux / macOS / Git Bash
bash scripts/install.sh            # 或 bash scripts/install.sh --with-dev
```

已有 `start.bat` / `start.sh` 继续提供“创建 `.venv` + 安装依赖 + 启动本地工作台”的一键体验；模型与 GitHub 配置可在工作台「高级与实验室 → 设置与模型」完成。

## 2. 环境自检页（高级与实验室 → 环境自检）

新增页面 `view-diagnostics` 与接口 `GET /ui/api/diagnostics`（`?probe=1` 触发只读 TLS 握手探测）：

| 检查项 | 内容 | 脱敏/只读边界 |
|---|---|---|
| 本地端口与监听 | 服务绑定 host/port、仅回环判断、端口是否可连接、配置端口与实际运行端口 | 只做本机 TCP 连接探测 |
| 代理环境变量 | `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`NO_PROXY` 是否配置、代理 host/port；**不返回用户名/密码** | 仅解析 host/port，显示 `has_credentials` 布尔值 |
| TLS 与 CA 证书 | 当前 CA 来源（`REPOGUARD_CA_BUNDLE` / `SSL_CERT_FILE` / certifi）、证书文件存在/可读性；点击“运行自检（含 TLS 探测）”对 `api.github.com:443` 做一次 TLS 握手验证证书链（不发送 HTTP 请求） | 不回显密钥；失败时映射为 `GITHUB_TLS_ERROR`/`GITHUB_TIMEOUT`/`NETWORK_ERROR` 并给出可操作提示 |
| 模型配置与连通性 | 当前 Provider/模型/档位（免费/付费/本地）/适配器/关闭思考/重试/并发、连接状态与上次测试时间/延迟、缺失项 | 不主动调用 LLM（避免消耗额度）；真实连通性仍由“设置与模型 → 测试 LLM 连接”执行 |

顶部摘要显示总体结论（正常/建议关注/异常）、Python 版本、项目根、`.env` 是否存在、监听端口与 TLS 探测结果；每项检查以卡片展示详情与建议。

## 3. Docker Compose 冒烟脚本

新增 `scripts/docker_smoke.py`：

```bash
.venv/Scripts/python.exe scripts/docker_smoke.py --timeout 180
```

脚本流程：检测 `docker`/`docker compose`/daemon → 临时准备 `.env`（不存在时创建并在结束后删除，已有则备份恢复）→ 使用随机高位端口 `127.0.0.1:<port>` → `docker compose up -d --build --remove-orphans` → 轮询 `GET /health` 直到 200 → 验证未授权 `GET /review/does-not-exist` 返回 401/403 → 清理容器与临时 `.env`。

**本机实测说明（如实披露）**：当前环境未安装 Docker（`docker: command not found`），因此本次无法在本机真实拉起容器；脚本已验证无 Docker 时会以退出码 2 明确 `SKIP` 并提示原因，`docker-compose.yml` 已通过 YAML 解析校验（services: app/worker、worker profile=github、端口仅绑定 `127.0.0.1`、`read_only: true`、`cap_drop: ALL`、`no-new-privileges`）。在具备 Docker Engine 的机器上执行上述脚本即可完成真实构建/健康检查/鉴权冒烟；CI 或本地可将其作为发布前手动步骤。

## 4. 验证结果

- `tests/unit/test_diagnostics.py`（4 项）：端口可达、代理凭据脱敏、CA 可读/缺失告警、TLS 不可达错误分类、UI 接口鉴权与 `no-store`。
- `tests/e2e/test_playwright_ui.py`：新增 `test_diagnostics_page_runs_local_checks_and_tls_probe`，真实浏览器加载环境自检页、4 张检查卡片与 TLS 探测按钮，确认无 JS 错误。
- `uv tool install --force --editable .` 在隔离 `UV_TOOL_DIR`/`UV_TOOL_BIN_DIR` 实测成功并可运行 `repoguard --help`。
- Docker 真实容器冒烟本机跳过（无 Docker）；脚本与 Compose 静态校验通过。
