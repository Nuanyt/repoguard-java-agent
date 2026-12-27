const UI_HEADER = { "X-RepoGuard-UI": "1" };
const VIEW_TITLES = {
  dashboard: ["启动中心", "查看服务、模型、存储、IDE Bridge 与扫描能力状态"],
  scan: ["代码扫描", "审查本次提供的 diff 或本地 git 提交范围"],
  workbench: ["逐行扫描", "IDE 当前文件/选区、本地文件/文件夹与 GitHub 公开仓库逐行扫描"],
  history: ["历史记录", "查看已保存的审查报告摘要"],
  report: ["报告详情", "完整发现、证据与导出"],
};
const TERMINAL_STATUSES = new Set(["completed", "cancelled", "degraded", "failed"]);
const LINE_STATE_LABELS = {
  pending: "待检查",
  scanning: "检查中",
  clean: "已检查",
  candidate: "候选",
  confirmed: "确认",
  rejected: "已排除",
  skipped: "跳过",
  error: "错误",
};
const SOURCE_LABELS = {
  ide_vscode: "VS Code 当前文档",
  ide_intellij: "IntelliJ 当前文档",
  local_folder: "本地文件/文件夹",
  github_repo: "GitHub 公开仓库",
  diff_file: "diff 文件/文本",
  git_range: "本地 git 范围",
};
const SEVERITY_ORDER = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];
const SEVERITY_FILTERS = [
  ["ALL", "全部"],
  ["CRITICAL", "CRITICAL"],
  ["HIGH", "HIGH"],
  ["MEDIUM", "MEDIUM"],
  ["LOW", "LOW"],
];

const state = {
  status: null,
  activeView: "dashboard",
  previousView: "history",
  scanMode: "diff",
  historyOffset: 0,
  historyLimit: 10,
  historyTotal: 0,
  currentReport: null,
  reportSeverityFilter: "ALL",
  toastTimer: null,
  ideStatus: null,
  idePollBusy: false,
  ideObservedScanId: null,
  idePollTimer: null,
  wbSource: "ide",
  wbScan: null,
  wbScanId: null,
  wbSelectedFile: "",
  wbLastRequest: null,
  wbRulesDefault: 20,
  wbEventAbort: null,
  wbEventSeq: 0,
  wbSseTerminal: false,
  wbRefreshTimer: null,
  wbRefreshInFlight: false,
  wbRefreshPending: false,
  wbIdeRequesting: false,
  wbFeedback: {},
  wbExpandedFindings: new Set(),
  wbCode: {
    scanId: "",
    filePath: "",
    lines: [],
    lineMap: new Map(),
    totalLines: 0,
    targetCount: 0,
    loadedEnd: 0,
    hasMore: false,
    supported: true,
    skipReason: "",
    skipReasonLabel: "",
    contentHash: "",
    isDirty: false,
    language: "",
    loading: false,
    requestToken: 0,
    lastLoadedAt: 0,
  },
};

function $(id) {
  return document.getElementById(id);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function show(node, visible) {
  if (!node) return;
  node.classList.toggle("is-hidden", !visible);
}

function setError(node, message) {
  if (!node) return;
  if (message) {
    node.textContent = message;
    show(node, true);
  } else {
    node.textContent = "";
    show(node, false);
  }
}

function toast(message) {
  const node = $("toast");
  if (!node) return;
  node.textContent = message;
  show(node, true);
  if (state.toastTimer) window.clearTimeout(state.toastTimer);
  state.toastTimer = window.setTimeout(() => show(node, false), 3200);
}

function formatTime(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false });
}

function shortText(value, maxLength = 18) {
  const text = String(value ?? "").trim();
  if (!text) return "-";
  if (text.length <= maxLength) return text;
  return `${text.slice(0, maxLength)}…`;
}

function formatValue(value, suffix = "") {
  if (value === null || value === undefined || value === "") return "-";
  return `${value}${suffix}`;
}

function makeBadge(text, className) {
  return el("span", `badge ${className || "badge-grey"}`, text);
}

function severityBadge(severity) {
  const raw = String(severity || "UNKNOWN").toUpperCase();
  const cls = `badge-${raw.toLowerCase()}`;
  return makeBadge(raw, ["CRITICAL", "HIGH", "MEDIUM", "LOW"].includes(raw) ? cls : "badge-grey");
}

function statusBadge(status) {
  const raw = String(status || "unknown").toLowerCase();
  if (raw === "completed") return makeBadge("completed", "badge-ok");
  if (raw === "degraded") return makeBadge("degraded", "badge-warn");
  if (raw === "failed") return makeBadge("failed", "badge-danger");
  return makeBadge(raw, "badge-grey");
}

async function readErrorResponse(response) {
  let message = `请求失败（HTTP ${response.status}）`;
  let code = "";
  let details = undefined;
  try {
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      const data = await response.json();
      if (data && data.error) {
        if (data.error.code) code = String(data.error.code);
        if (data.error.message) message = String(data.error.message);
        if (data.error.details && typeof data.error.details === "object" && !Array.isArray(data.error.details)) {
          details = data.error.details;
        }
        if (Array.isArray(data.error.details) && data.error.details.length) {
          const details = data.error.details
            .map((item) => `${item.loc || "field"}: ${item.message || "invalid"}`)
            .join("；");
          if (details) message = `${message}（${details}）`;
        }
      }
    }
  } catch (_error) {
    // 非 JSON 错误响应保持通用消息。
  }
  const error = new Error(message);
  error.status = response.status;
  error.code = code;
  if (details && typeof details === "object") error.details = details;
  return error;
}

async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  for (const [key, value] of Object.entries(UI_HEADER)) headers.set(key, value);
  if (options.body && !(options.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (_error) {
    throw new Error("无法连接本地服务，请确认 RepoGuard 工作台仍在运行");
  }
  if (!response.ok) {
    const error = await readErrorResponse(response);
    if (response.status === 401) {
      error.message = `${error.message}（请刷新页面重新建立本地会话）`;
    }
    throw error;
  }
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) return response.json();
  return response.text();
}

async function apiDownload(path, fallbackName) {
  let response;
  try {
    response = await fetch(path, {
      headers: UI_HEADER,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (_error) {
    throw new Error("无法连接本地服务，请确认 RepoGuard 工作台仍在运行");
  }
  if (!response.ok) {
    const error = await readErrorResponse(response);
    if (response.status === 401) {
      error.message = `${error.message}（请刷新页面重新建立本地会话）`;
    }
    throw error;
  }
  const blob = await response.blob();
  const disposition = response.headers.get("content-disposition") || "";
  const match = /filename="?([^";]+)"?/i.exec(disposition);
  const filename = match ? match[1] : fallbackName;
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function createCard({ title, badgeText, badgeClass, value, details }) {
  const card = el("div", "card");
  const head = el("div", "card-head");
  head.append(el("div", "card-title", title));
  if (badgeText) head.append(makeBadge(badgeText, badgeClass || "badge-grey"));
  card.append(head);
  card.append(el("div", "card-value", value));
  const detailText = (details || []).filter((line) => line !== null && line !== undefined && line !== "").join("\n");
  card.append(el("div", "card-detail", detailText));
  return card;
}

function setView(view) {
  if (!VIEW_TITLES[view]) return;
  if (view === "report" && state.activeView !== "report") {
    state.previousView = state.activeView;
  }
  state.activeView = view;
  for (const name of Object.keys(VIEW_TITLES)) {
    show($(`view-${name}`), name === view);
  }
  for (const button of document.querySelectorAll(".nav-item")) {
    const target = button.dataset.view;
    const active = target === view || (view === "report" && target === state.previousView && target !== "dashboard");
    button.classList.toggle("is-active", active);
  }
  const [title, subtitle] = VIEW_TITLES[view];
  $("top-title").textContent = title;
  $("top-subtitle").textContent = subtitle;
  window.scrollTo({ top: 0, behavior: "auto" });
  if (view === "dashboard") {
    loadLogs();
    loadFeedbackStats();
  } else if (view === "history") {
    loadHistory();
  } else if (view === "workbench") {
    refreshIdeStatus({ silent: true });
    loadFeedbackStats();
  }
}

async function fetchStatus() {
  try {
    const data = await apiFetch("/ui/api/status");
    state.status = data;
    renderHeader(data);
    renderStatusCards(data);
    renderRules(data.rules || []);
    updateLlmHint();
    updateWbLiveWarning();
    if (data.ide) renderIdeStatus(data.ide);
  } catch (error) {
    renderStatusError(error);
  }
}

function renderStatusError(error) {
  $("model-chip").textContent = "状态不可用";
  $("model-chip").className = "chip chip-danger";
  $("database-chip").textContent = "状态不可用";
  $("database-chip").className = "chip chip-danger";
  const cards = $("status-cards");
  cards.replaceChildren();
  const card = el("div", "card");
  card.append(el("div", "card-title", "无法读取服务状态"));
  card.append(el("div", "card-detail", error.message || "未知错误"));
  cards.append(card);
}

function renderHeader(status) {
  $("sidebar-version").textContent = `版本 ${status.version || "-"}`;
  const model = status.model || {};
  const modeLabel = model.live_configured ? "真实 LLM" : "离线 stub";
  const modelChip = $("model-chip");
  modelChip.textContent = `模型：${modeLabel}`;
  modelChip.className = `chip ${model.live_configured ? "chip-ok" : "chip-muted"}`;
  modelChip.title = `${model.provider || "offline-stub"} / ${model.name || "deterministic-offline-stub"}`;

  const database = status.database || {};
  const databaseChip = $("database-chip");
  const dbLabel = database.backend === "sqlite" ? "SQLite" : database.backend || "存储";
  databaseChip.textContent = `存储：${dbLabel}`;
  databaseChip.className = `chip ${database.available ? "chip-ok" : "chip-danger"}`;
}

function renderStatusCards(status) {
  const cards = $("status-cards");
  cards.replaceChildren();
  const model = status.model || {};
  const database = status.database || {};
  const github = status.github || {};
  const worker = status.worker || {};
  const queue = worker.queue || {};
  const service = status.service || {};
  const ide = status.ide || {};
  const scans = status.scans || {};
  const features = status.features || {};

  cards.append(
    createCard({
      title: "本地服务",
      badgeText: "运行中",
      badgeClass: "badge-ok",
      value: `v${status.version || "-"}`,
      details: [
        `监听：${service.host || "-"}:${service.port ?? "-"}`,
        `仅回环访问：${service.loopback_only ? "是" : "否"}`,
        "浏览器不持有 API Key，接口使用本地会话 Cookie 与请求标记校验。",
      ],
    }),
  );

  const ideContext = ide.active_context || {};
  cards.append(
    createCard({
      title: "IDE Bridge",
      badgeText: ide.connected ? "已连接" : "未连接",
      badgeClass: ide.connected ? "badge-ok" : "badge-grey",
      value: ide.connected ? `${ide.client_type || "IDE"}${ide.project_root ? ` · ${ide.project_root_name || shortText(ide.project_root, 24)}` : ""}` : "等待 VS Code 扩展",
      details: [
        ide.connected ? `活动文件：${ideContext.file_path || "-"}` : "请在工作台“逐行扫描”页按 ide/vscode/README.md 启用扩展。",
        ide.connected && ideContext.is_dirty ? "当前活动文档含未保存修改（显式扫描时由扩展发送缓冲区）。" : null,
        ide.last_scan_id ? `最近扫描：${shortText(ide.last_scan_id, 24)}${ide.stale ? "（结果已过期，需重新扫描）" : ""}` : "尚未通过 IDE 创建扫描。",
        "仅回环 WebSocket；状态只含元数据，不包含源码或 token。",
      ],
    }),
  );

  cards.append(
    createCard({
      title: "审查存储",
      badgeText: database.available ? "可用" : "不可用",
      badgeClass: database.available ? "badge-ok" : "badge-danger",
      value: database.backend === "sqlite" ? "SQLite" : database.backend === "memory" ? "内存存储" : database.backend || "-",
      details: [
        `已保存报告：${formatValue(database.reviews, " 条")}`,
        database.backend === "sqlite" ? "报告、反馈与扫描元数据持久化到本地数据库，重启后仍可查看。" : "内存模式重启后历史记录会丢失，反馈记录不可用。",
      ],
    }),
  );

  cards.append(
    createCard({
      title: "大模型与扫描模式",
      badgeText: model.live_configured ? "真实 LLM 已配置" : "离线 stub",
      badgeClass: model.live_configured ? "badge-ok" : "badge-grey",
      value: model.name || "deterministic-offline-stub",
      details: [
        `provider：${model.provider || "offline-stub"}`,
        `统一扫描可用：${scans.available ? "是" : "否"} · 默认模式：${scans.default_mode || "rules_fast"}`,
        scans.live_configured ? "检测到真实 LLM 配置；“规则快扫”仍不调用 LLM，只有“规则 + Agent 复核 + 真实 LLM”才会调用。" : "未启用真实 LLM；agent_review 可使用离线 stub（非真实模型，不发起外部请求）。",
      ],
    }),
  );

  const githubMissing = Array.isArray(github.missing) ? github.missing : [];
  cards.append(
    createCard({
      title: "GitHub 集成",
      badgeText: github.configured ? "已配置" : "未配置",
      badgeClass: github.configured ? "badge-ok" : "badge-grey",
      value: `白名单 ${github.allowlist_size ?? 0} 个仓库`,
      details: [
        `App 凭据：${github.app_configured ? "已配置" : "未配置"}`,
        `Webhook：${github.webhook_configured ? "已配置" : "未配置"}`,
        githubMissing.length ? `待配置：${githubMissing.join("、")}` : "GitHub 配置项齐全。",
        features.github_repo_scan ? "P1 支持公开 GitHub 仓库只读扫描（无需 App 凭据，固定 commit SHA）。" : "公开仓库扫描未启用。",
      ],
    }),
  );

  let queueDetail = "队列：不可用（当前非 SQLite 存储）";
  if (queue.available) {
    const counts = queue.counts || {};
    const parts = Object.entries(counts).map(([key, value]) => `${key}=${value}`);
    queueDetail = `队列任务：${queue.total ?? 0} 个${parts.length ? `（${parts.join("，")}）` : ""}`;
  }
  cards.append(
    createCard({
      title: "后台 Worker",
      badgeText: worker.configured ? "配置完整" : "未配置",
      badgeClass: worker.configured ? "badge-warn" : "badge-grey",
      value: worker.managed_by_ui ? "界面托管" : "独立 CLI 运行",
      details: [
        queueDetail,
        "P0/P1 不支持界面启停 Worker；请使用 repoguard worker 命令。",
      ],
    }),
  );

  cards.append(
    createCard({
      title: "当前可用能力",
      badgeText: "P1",
      badgeClass: "badge-ok",
      value: "统一扫描 + 逐行可视化",
      details: [
        `支持：diff / git 范围审查（${features.diff_review ? "可用" : "不可用"}）、历史记录与报告导出。`,
        `新增：本地文件/文件夹扫描（${features.folder_scan ? "可用" : "不可用"}）、IDE Bridge 当前文件/选区扫描（${features.ide_bridge ? "可用" : "不可用"}）、公开 GitHub 仓库扫描（${features.github_repo_scan ? "可用" : "不可用"}）。`,
        "不开放：界面启停 Worker、配置编辑、私有仓库完整流程（P2+）；不会执行仓库代码或自动修复。",
      ],
    }),
  );
}

function renderRuleCheckboxes(container, rules, inputName) {
  if (!container) return;
  container.replaceChildren();
  if (!Array.isArray(rules) || rules.length === 0) {
    container.append(el("span", "muted", "暂无可用规则。"));
    return;
  }
  for (const rule of rules) {
    const label = el("label", "rule-item");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = inputName;
    checkbox.value = rule.id;
    checkbox.checked = true;
    label.append(checkbox);
    label.append(el("span", "rule-id", rule.id));
    label.append(el("span", "rule-meta", `${rule.category || "-"} · ${rule.severity || "-"}`));
    container.append(label);
  }
}

function renderRules(rules) {
  renderRuleCheckboxes($("rules-list"), rules, "rules");
  renderRuleCheckboxes($("wb-rules-list"), rules, "wb-rules");
  state.wbRulesDefault = Array.isArray(rules) ? rules.length : 0;
}

function updateLlmHint() {
  const hint = $("llm-hint");
  if (!hint) return;
  const live = Boolean(state.status && state.status.model && state.status.model.live_configured);
  if (live) {
    hint.textContent = "检测到模型配置；勾选后会尝试调用真实 LLM 后端（仍需环境中的 API Key 等配置完整）。";
  } else {
    hint.textContent = "当前未检测到真实模型配置，建议保持关闭使用本地离线确定性 stub。";
  }
}

function getSelectedRules() {
  return Array.from(document.querySelectorAll('#rules-list input[name="rules"]:checked')).map(
    (input) => input.value,
  );
}

function hideScanError() {
  setError($("scan-error"), "");
}

function showScanError(message) {
  setError($("scan-error"), message);
}

function setScanMode(mode) {
  state.scanMode = mode === "git" ? "git" : "diff";
  for (const button of document.querySelectorAll("[data-scan-mode]")) {
    const active = button.dataset.scanMode === state.scanMode;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  }
  show($("diff-fields"), state.scanMode === "diff");
  show($("git-fields"), state.scanMode === "git");
  hideScanError();
}

async function onDiffFileChange(event) {
  const file = event.target.files && event.target.files[0];
  const meta = $("diff-file-meta");
  if (!file) {
    meta.textContent = "可选；选择后会读取文本并填入下方输入框。";
    return;
  }
  try {
    const text = await file.text();
    $("diff-text").value = text;
    meta.textContent = `已读取：${file.name}（${file.size} 字节）`;
    hideScanError();
  } catch (_error) {
    meta.textContent = "读取文件失败，请改为直接粘贴 diff 文本。";
    showScanError("无法读取所选文件，请检查文件权限或改为粘贴 diff 文本。");
  }
}

function readMaxFindings(mode) {
  const input = $(mode === "git" ? "max-findings-git" : "max-findings-diff");
  const value = Number.parseInt(input.value, 10);
  if (!Number.isInteger(value) || value < 1 || value > 100) {
    throw new Error("最大发现数必须是 1-100 的整数。");
  }
  return value;
}

async function onSubmitScan(event) {
  event.preventDefault();
  hideScanError();
  const submit = $("scan-submit");
  const submitText = $("scan-submit-text");
  const progress = $("scan-progress");

  try {
    const rules = getSelectedRules();
    if (rules.length === 0) throw new Error("请至少选择一条审查规则。");
    const maxFindings = readMaxFindings(state.scanMode);
    const useLlm = $("use-llm").checked;
    let endpoint;
    let payload;

    if (state.scanMode === "diff") {
      const repo = $("diff-repo").value.trim();
      const baseSha = $("diff-base-sha").value.trim();
      const headSha = $("diff-head-sha").value.trim();
      const diff = $("diff-text").value;
      if (!repo) throw new Error("请填写仓库标识。");
      if (!baseSha || !headSha) throw new Error("请填写 base_sha 与 head_sha。");
      if (!diff.trim()) throw new Error("请上传 .diff 文件或粘贴 unified diff 文本。");
      endpoint = "/ui/api/reviews/diff";
      payload = {
        repo,
        base_sha: baseSha,
        head_sha: headSha,
        diff,
        rules,
        max_findings: maxFindings,
        use_llm: useLlm,
      };
    } else {
      const repoPath = $("git-repo-path").value.trim();
      const base = $("git-base").value.trim();
      const head = $("git-head").value.trim();
      const repoLabel = $("git-repo-label").value.trim();
      if (!repoPath) throw new Error("请填写本地 git 仓库路径。");
      if (!base || !head) throw new Error("请填写 base 与 head 引用。");
      endpoint = "/ui/api/reviews/git";
      payload = {
        repo_path: repoPath,
        base,
        head,
        rules,
        max_findings: maxFindings,
        use_llm: useLlm,
      };
      if (repoLabel) payload.repo = repoLabel;
    }

    submit.disabled = true;
    submitText.textContent = "正在审查...";
    progress.textContent = "正在解析 diff 并运行审查 Agent，请稍候...";
    const report = await apiFetch(endpoint, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.currentReport = report;
    state.previousView = "scan";
    renderReport(report);
    setView("report");
    toast("审查完成，报告已保存到历史记录");
    fetchStatus();
  } catch (error) {
    showScanError(error.message || "审查失败");
    toast(error.message || "审查失败");
  } finally {
    submit.disabled = false;
    submitText.textContent = "开始审查";
    progress.textContent = "";
  }
}

async function loadLogs() {
  const output = $("logs-output");
  try {
    const data = await apiFetch("/ui/api/logs?lines=100");
    const lines = Array.isArray(data.lines) ? data.lines : [];
    output.textContent = lines.length ? lines.join("\n") : "暂无本地工作台日志。";
  } catch (error) {
    output.textContent = `日志加载失败：${error.message || "未知错误"}`;
  }
}

async function loadHistory() {
  const errorNode = $("history-error");
  setError(errorNode, "");
  const params = new URLSearchParams({
    limit: String(state.historyLimit),
    offset: String(state.historyOffset),
  });
  const repo = $("history-repo-filter").value.trim();
  const status = $("history-status-filter").value;
  if (repo) params.set("repo", repo);
  if (status) params.set("status", status);

  try {
    const data = await apiFetch(`/ui/api/reviews?${params.toString()}`);
    state.historyTotal = Number(data.total) || 0;
    if (state.historyOffset >= state.historyTotal && state.historyTotal > 0) {
      state.historyOffset = Math.max(0, Math.floor((state.historyTotal - 1) / state.historyLimit) * state.historyLimit);
      return loadHistory();
    }
    renderHistory(Array.isArray(data.items) ? data.items : []);
    updateHistoryPagination(data.items ? data.items.length : 0);
  } catch (error) {
    setError(errorNode, `加载历史记录失败：${error.message || "未知错误"}`);
    $("history-list").replaceChildren();
    $("history-summary").textContent = "";
    $("history-page-info").textContent = "";
  }
}

function renderHistory(items) {
  const list = $("history-list");
  list.replaceChildren();
  if (!items.length) {
    list.append(el("div", "empty-state", "暂无历史审查记录。请先完成一次代码扫描，或调整过滤条件。"));
    return;
  }
  for (const item of items) {
    const button = el("button", "history-item");
    button.type = "button";

    const left = el("div");
    left.append(el("div", "history-repo", item.repo || "(未命名仓库)"));
    const metaParts = [`run_id: ${item.run_id || "-"}`];
    if (item.pr_number) metaParts.push(`PR #${item.pr_number}`);
    metaParts.push(`diff: ${shortText(item.base_sha, 12)} → ${shortText(item.head_sha, 12)}`);
    const model = item.model || {};
    if (model.provider || model.name) metaParts.push(`模型: ${model.provider || "-"} / ${model.name || "-"}`);
    left.append(el("div", "history-meta", metaParts.join(" · ")));

    const middle = el("div", "history-stats");
    middle.append(statusBadge(item.status));
    if (item.degraded) middle.append(makeBadge("降级", "badge-warn"));
    const counts = (item.summary && item.summary.counts_by_severity) || {};
    let totalFindings = 0;
    for (const severity of SEVERITY_ORDER) {
      const count = Number(counts[severity] || 0);
      totalFindings += count;
      if (count > 0) middle.append(makeBadge(`${severity} ${count}`, `badge-${severity.toLowerCase()}`));
    }
    if (totalFindings === 0) middle.append(makeBadge("无发现统计", "badge-grey"));

    const right = el("div", "history-time", formatTime(item.created_at));

    button.append(left, middle, right);
    button.addEventListener("click", () => openReport(item.run_id, "history"));
    list.append(button);
  }
}

function updateHistoryPagination(itemCount) {
  const total = state.historyTotal;
  const offset = state.historyOffset;
  const limit = state.historyLimit;
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.min(pages, Math.floor(offset / limit) + 1);
  if (total === 0) {
    $("history-summary").textContent = "共 0 条记录";
    $("history-page-info").textContent = "第 1 / 1 页";
  } else {
    const end = Math.min(total, offset + itemCount);
    $("history-summary").textContent = `共 ${total} 条记录，显示第 ${offset + 1}-${end} 条`;
    $("history-page-info").textContent = `第 ${page} / ${pages} 页`;
  }
  $("history-prev").disabled = offset <= 0;
  $("history-next").disabled = offset + limit >= total;
}

async function openReport(runId, fromView) {
  if (!runId) return;
  state.currentReport = null;
  state.reportSeverityFilter = "ALL";
  show($("report-error"), false);
  $("report-summary").replaceChildren();
  $("report-finding-filters").replaceChildren();
  $("report-findings").replaceChildren();
  $("report-meta").replaceChildren();
  $("report-title").textContent = "审查报告";
  $("report-subtitle").textContent = `正在加载 ${runId}...`;
  if (fromView) state.previousView = fromView;
  setView("report");
  try {
    const report = await apiFetch(`/ui/api/reviews/${encodeURIComponent(runId)}`);
    renderReport(report);
  } catch (error) {
    $("report-subtitle").textContent = "";
    setError($("report-error"), `加载报告失败：${error.message || "未知错误"}`);
  }
}

function renderReport(report) {
  state.currentReport = report;
  setError($("report-error"), "");
  $("report-title").textContent = report.repo ? `审查报告 · ${report.repo}` : "审查报告";
  $("report-subtitle").textContent = `run_id ${report.run_id || "-"} · ${formatTime(report.created_at)}`;

  const meta = $("report-meta");
  meta.replaceChildren();
  const model = report.model || {};
  const metrics = report.metrics || {};

  meta.append(
    createCard({
      title: "基础信息",
      badgeText: report.schema_version ? `schema ${report.schema_version}` : "报告",
      badgeClass: "badge-grey",
      value: report.repo || "(未命名仓库)",
      details: [
        `run_id：${report.run_id || "-"}`,
        `base_sha：${report.base_sha || "-"}`,
        `head_sha：${report.head_sha || "-"}`,
        `created_at：${formatTime(report.created_at)}`,
      ],
    }),
  );

  meta.append(
    createCard({
      title: "审查状态",
      badgeText: String(report.status || "unknown"),
      badgeClass: report.status === "completed" ? "badge-ok" : report.status === "failed" ? "badge-danger" : "badge-warn",
      value: report.degraded ? "降级结果" : "正常完成",
      details: [
        `degraded：${report.degraded ? "是" : "否"}`,
        report.degrade_reason ? `原因：${report.degrade_reason}` : "无降级原因",
        `prompt_hash：${shortText(report.prompt_hash, 24)}`,
      ],
    }),
  );

  meta.append(
    createCard({
      title: "审查模型",
      badgeText: "model",
      badgeClass: "badge-grey",
      value: model.name || "-",
      details: [
        `provider：${model.provider || "-"}`,
        "P0 默认离线 stub；真实 LLM 需在环境变量中配置。",
      ],
    }),
  );

  meta.append(
    createCard({
      title: "执行指标",
      badgeText: "metrics",
      badgeClass: "badge-grey",
      value: formatValue(metrics.latency_ms, " ms"),
      details: [
        `llm_calls：${formatValue(metrics.llm_calls)}`,
        `token_in / token_out：${formatValue(metrics.token_in)} / ${formatValue(metrics.token_out)}`,
        `cost_cny：${formatValue(metrics.cost_cny)}`,
        `candidates：${formatValue(metrics.candidates)} · 校验丢弃：${formatValue(metrics.dropped_by_verifier)} · schema 失败：${formatValue(metrics.schema_failures)}`,
      ],
    }),
  );

  renderReportSummary(report);
  state.reportSeverityFilter = "ALL";
  renderFindingFilters(report);
  renderFindings(report);
}

function renderFindingFilters(report) {
  const container = $("report-finding-filters");
  container.replaceChildren();
  const findings = Array.isArray(report.findings) ? report.findings : [];
  const actualCounts = {};
  for (const finding of findings) {
    const key = String(finding.severity || "UNKNOWN").toUpperCase();
    actualCounts[key] = (actualCounts[key] || 0) + 1;
  }
  for (const [key, label] of SEVERITY_FILTERS) {
    const count = key === "ALL" ? findings.length : actualCounts[key] || 0;
    const button = el("button", `filter-chip${state.reportSeverityFilter === key ? " is-active" : ""}`, `${label} ${count}`);
    button.type = "button";
    button.dataset.severity = key;
    button.setAttribute("aria-pressed", state.reportSeverityFilter === key ? "true" : "false");
    button.addEventListener("click", () => {
      state.reportSeverityFilter = key;
      renderFindingFilters(state.currentReport);
      renderFindings(state.currentReport);
    });
    container.append(button);
  }
}

function renderReportSummary(report) {
  const container = $("report-summary");
  container.replaceChildren();
  const summary = report.summary || {};
  if (report.degraded) {
    container.append(
      el("div", "alert alert-warn", `降级/截断提示：${report.degrade_reason || "报告为降级结果"}`),
    );
  }
  container.append(el("div", "summary-headline", summary.headline || "无摘要"));
  const counts = summary.counts_by_severity || {};
  const countsRow = el("div", "summary-counts");
  for (const severity of SEVERITY_ORDER) {
    const count = Number(counts[severity] || 0);
    countsRow.append(makeBadge(`${severity} ${count}`, `badge-${severity.toLowerCase()}`));
  }
  container.append(countsRow);

  const topFindings = Array.isArray(summary.top_findings) ? summary.top_findings : [];
  if (topFindings.length) {
    const list = el("ol", "top-findings");
    for (const text of topFindings) list.append(el("li", "", String(text)));
    container.append(list);
  } else {
    container.append(el("div", "muted", "没有重点发现。"));
  }
}

function renderFindings(report) {
  const container = $("report-findings");
  container.replaceChildren();
  const allFindings = Array.isArray(report.findings) ? report.findings : [];
  const activeFilter = state.reportSeverityFilter || "ALL";
  const findings = activeFilter === "ALL"
    ? allFindings
    : allFindings.filter((finding) => String(finding.severity || "").toUpperCase() === activeFilter);
  if (!findings.length) {
    const message = allFindings.length
      ? `当前筛选（${activeFilter}）下没有发现。`
      : "本次审查未发现符合规则的问题。";
    container.append(el("div", "empty-state", message));
    return;
  }
  findings.forEach((finding, index) => {
    const card = el("article", "finding-card");
    const head = el("div", "finding-head");
    head.append(el("span", "muted", `#${index + 1}`));
    head.append(severityBadge(finding.severity));
    head.append(el("span", "rule-id", finding.rule_id || "-"));
    if (finding.category) head.append(makeBadge(finding.category, "badge-grey"));
    if (finding.status) head.append(makeBadge(finding.status, "badge-grey"));
    if (finding.source) head.append(makeBadge(finding.source, "badge-grey"));
    card.append(head);

    card.append(el("div", "finding-title", finding.title || "未命名发现"));
    const start = finding.line_start ?? "-";
    const end = finding.line_end ?? start;
    const location = end && end !== start ? `${start}-${end}` : `${start}`;
    card.append(el("div", "finding-location", `${finding.file_path || "-"}:${location}`));

    const grid = el("dl", "finding-grid");

    grid.append(el("dt", "", "规则"));
    grid.append(el("dd", "", `${finding.rule_id || "-"} · ${finding.category || "-"}`));

    grid.append(el("dt", "", "置信度"));
    grid.append(el("dd", "", formatValue(finding.confidence)));

    grid.append(el("dt", "", "证据"));
    const evidenceCell = el("dd");
    evidenceCell.append(el("pre", "evidence-code", finding.evidence || "-"));
    grid.append(evidenceCell);

    grid.append(el("dt", "", "证据引用"));
    const refsCell = el("dd");
    const refs = Array.isArray(finding.evidence_refs) ? finding.evidence_refs : [];
    if (refs.length) {
      const list = el("ul", "ref-list");
      for (const ref of refs) {
        const refStart = ref.line_start ?? "-";
        const refEnd = ref.line_end ?? refStart;
        const span = refEnd && refEnd !== refStart ? `${refStart}-${refEnd}` : `${refStart}`;
        const item = el("li");
        item.append(el("span", "finding-location", `${ref.file_path || "-"}:${span}`));
        item.append(document.createTextNode(` ${ref.quote || ""}`));
        list.append(item);
      }
      refsCell.append(list);
    } else {
      refsCell.textContent = "-";
    }
    grid.append(refsCell);

    grid.append(el("dt", "", "修复建议"));
    grid.append(el("dd", "", finding.suggestion || "-"));

    card.append(grid);
    container.append(card);
  });
}

function showReportError(message) {
  setError($("report-error"), message);
}

async function exportReport(format) {
  const report = state.currentReport;
  if (!report || !report.run_id) {
    showReportError("当前没有可导出的报告。");
    return;
  }
  const button = format === "md" ? $("export-md-btn") : $("export-json-btn");
  button.disabled = true;
  try {
    const ext = format === "md" ? "md" : "json";
    await apiDownload(
      `/ui/api/reviews/${encodeURIComponent(report.run_id)}/export?format=${ext}`,
      `repoguard-${report.run_id}.${ext}`,
    );
    toast("报告已导出");
  } catch (error) {
    showReportError(`导出失败：${error.message || "未知错误"}`);
  } finally {
    button.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// P1：统一扫描与逐行可视化工作台
// ---------------------------------------------------------------------------
function sleep(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

function formatDuration(ms) {
  const value = Number(ms || 0);
  if (!Number.isFinite(value) || value < 0) return "0 ms";
  if (value < 1000) return `${Math.round(value)} ms`;
  if (value < 60000) return `${(value / 1000).toFixed(1)} s`;
  const minutes = Math.floor(value / 60000);
  const seconds = Math.floor((value % 60000) / 1000);
  return `${minutes} 分 ${seconds} 秒`;
}

function formatMoney(value) {
  const num = Number(value || 0);
  if (!Number.isFinite(num)) return "0";
  if (num !== 0 && Math.abs(num) < 0.01) return num.toFixed(4);
  return num.toFixed(2);
}

function shortHash(value) {
  const text = String(value || "").trim();
  if (!text) return "-";
  return text.length > 12 ? `${text.slice(0, 12)}…` : text;
}

function scanStatusLabel(status) {
  const key = String(status || "").toLowerCase();
  const labels = {
    queued: "排队中",
    preparing: "准备快照",
    indexing: "索引中",
    scanning: "扫描中",
    verifying: "校验中",
    completed: "已完成",
    cancelled: "已取消",
    degraded: "已完成（降级/截断）",
    failed: "失败",
  };
  return labels[key] || key || "未知";
}

function scanStatusBadgeClass(status) {
  const key = String(status || "").toLowerCase();
  if (key === "completed") return "badge-ok";
  if (key === "degraded" || key === "cancelled") return "badge-warn";
  if (key === "failed") return "badge-danger";
  if (key === "scanning" || key === "verifying" || key === "indexing" || key === "preparing" || key === "queued") return "badge-info";
  return "badge-grey";
}

function sourceLabel(source) {
  return SOURCE_LABELS[String(source || "")] || String(source || "-");
}

function targetScopeLabel(scope) {
  const labels = {
    whole_file: "整个文件",
    selection: "选区",
    changed_lines: "变更行",
    folder: "文件夹",
    repository: "仓库",
  };
  return labels[String(scope || "")] || String(scope || "-");
}

function backendKindLabel(scan) {
  if (!scan) return "未知";
  const mode = String(scan.mode || "");
  const kind = String(scan.backend_kind || "");
  if (mode === "rules_fast" || kind === "rules") {
    return "规则快扫（确定性规则，未调用 LLM）";
  }
  if (kind === "offline_stub") {
    return "离线 stub（非真实模型，不发起外部请求）";
  }
  if (kind === "live") {
    return scan.llm_called ? "真实 LLM（本次已调用）" : "真实 LLM 后端（本次未实际调用）";
  }
  return mode === "agent_review" ? "规则 + Agent 复核" : "规则快扫";
}

function timelineModeLabel(scan) {
  if (!scan) return "仅规则扫描/未调用 LLM";
  const mode = String(scan.mode || "");
  const kind = String(scan.backend_kind || "");
  if (mode === "rules_fast" || kind === "rules") return "仅规则快扫 · 未调用 LLM";
  if (kind === "offline_stub") return "离线 stub（非真实模型，不发起外部请求）";
  if (kind === "live") return scan.llm_called ? "真实 LLM 复核（已调用）" : "真实 LLM 后端（本次未实际调用）";
  return "规则 + Agent 复核";
}

function isSupportedFile(file) {
  return Boolean(file && file.supported && !file.skip_reason);
}

function showWbError(message) {
  setError($("wb-error"), message || "");
}

function hideWbError() {
  setError($("wb-error"), "");
}

function setWbProgress(message) {
  const node = $("wb-scan-progress");
  if (node) node.textContent = message || "";
}

function setWbSubmitDisabled(disabled) {
  const button = $("wb-scan-submit");
  if (button) button.disabled = Boolean(disabled);
}

function setWbSource(source) {
  const target = ["ide", "local", "github"].includes(source) ? source : "ide";
  state.wbSource = target;
  for (const button of document.querySelectorAll("[data-wb-source]")) {
    const active = button.dataset.wbSource === target;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  }
  show($("wb-source-ide"), target === "ide");
  show($("wb-source-local"), target === "local");
  show($("wb-source-github"), target === "github");
  const submitText = $("wb-scan-submit-text");
  if (submitText) {
    submitText.textContent = target === "ide" ? "通过扩展扫描当前文件" : "开始逐行扫描";
  }
  hideWbError();
}

function updateWbLiveWarning() {
  const node = $("wb-live-warning");
  if (!node) return;
  const mode = $("wb-mode") ? $("wb-mode").value : "rules_fast";
  const backend = $("wb-agent-backend") ? $("wb-agent-backend").value : "offline";
  const live = Boolean(state.status && state.status.scans && state.status.scans.live_configured);
  let text = "";
  if (mode === "agent_review") {
    if (backend === "live") {
      text = live
        ? "将调用真实 LLM 复核；会在 Reviewer 批次边界检查预算（最大成本/调用次数），超出后降级并说明原因。"
        : "当前未检测到完整真实 LLM 配置；直接开始会返回 LLM_NOT_CONFIGURED 错误。请配置环境变量，或改用离线 stub。";
    } else {
      text = "离线 stub（非真实模型）：不会调用真实模型或发起外部请求，仅用于离线流程演示/复核。";
    }
  }
  if (text) {
    node.textContent = text;
    show(node, true);
  } else {
    node.textContent = "";
    show(node, false);
  }
}

function setWbRulesAll(checked) {
  for (const input of document.querySelectorAll('#wb-rules-list input[name="wb-rules"]')) {
    input.checked = Boolean(checked);
  }
}

function buildWbOptions() {
  const rules = Array.from(document.querySelectorAll('#wb-rules-list input[name="wb-rules"]:checked')).map(
    (input) => input.value,
  );
  if (rules.length === 0) {
    throw new Error("请至少勾选一条规则（可点击“全选”）。");
  }
  const mode = $("wb-mode") ? $("wb-mode").value : "rules_fast";
  const agentBackend = $("wb-agent-backend") ? $("wb-agent-backend").value : "offline";
  const maxFindingsRaw = $("wb-max-findings") ? $("wb-max-findings").value.trim() : "20";
  const maxFindings = Number(maxFindingsRaw);
  if (!Number.isInteger(maxFindings) || maxFindings < 1 || maxFindings > 100) {
    throw new Error("最大发现数必须为 1-100 的整数。");
  }
  const options = {
    rules,
    mode,
    max_findings: maxFindings,
    agent_backend: agentBackend,
  };
  const costInput = $("wb-max-cost-cny") ? $("wb-max-cost-cny").value.trim() : "";
  if (costInput !== "") {
    const cost = Number(costInput);
    if (!Number.isFinite(cost) || cost < 0) {
      throw new Error("live 预算上限必须为不小于 0 的数字。");
    }
    options.max_cost_cny = cost;
  }
  const callsInput = $("wb-max-llm-calls") ? $("wb-max-llm-calls").value.trim() : "";
  if (callsInput !== "") {
    const calls = Number(callsInput);
    if (!Number.isInteger(calls) || calls < 0) {
      throw new Error("最大 LLM 调用次数必须为不小于 0 的整数。");
    }
    options.max_llm_calls = calls;
  }
  return options;
}

async function copyText(text) {
  const value = String(text || "");
  if (!value) return false;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch (_error) {
    // 继续使用 textarea 回退。
  }
  try {
    const area = document.createElement("textarea");
    area.value = value;
    area.setAttribute("readonly", "true");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch (_error) {
    return false;
  }
}

function pendingIdeStatus() {
  return {
    connected: false,
    connection_state: "disconnected",
    client_type: null,
    source: null,
    project_root: null,
    active_context: null,
    last_scan_id: null,
    last_scan: null,
    stale: false,
    stale_reason: null,
  };
}

function renderIdeStatus(ide) {
  const data = ide || pendingIdeStatus();
  state.ideStatus = data;
  const connected = Boolean(data.connected);
  const ideChip = $("ide-chip");
  if (ideChip) {
    ideChip.textContent = connected ? `IDE：已连接（${data.client_type || "IDE"}）` : "IDE：未连接";
    ideChip.className = `chip ${connected ? "chip-ok" : "chip-muted"}`;
    ideChip.title = connected ? `项目根：${data.project_root || "-"}` : "IDE 扩展未连接；仍可使用本地/GitHub 扫描";
  }
  const badge = $("wb-ide-badge");
  const summary = $("wb-ide-summary");
  const contextNode = $("wb-ide-context");
  if (!badge || !summary || !contextNode) return;
  badge.textContent = connected ? "已连接" : "未连接";
  badge.className = `badge ${connected ? "badge-ok" : "badge-grey"}`;
  summary.textContent = connected
    ? `${data.client_type || "IDE"} · 项目根：${data.project_root || "-"}`
    : "IDE 扩展未连接（本地文件/文件夹与 GitHub 公开仓库扫描仍可用）";
  contextNode.replaceChildren();
  if (!connected) {
    contextNode.append(
      el(
        "div",
        "muted",
        "尚未连接。请先启动本地工作台，再在 VS Code 中启用 RepoGuard 本地桥接扩展（见 ide/vscode/README.md）。扩展仅在你显式点击扫描时发送当前缓冲区。",
      ),
    );
    if (data.last_scan_id) {
      const row = el("div", "wb-ide-lastscan");
      row.append(el("span", "muted", `最近扫描：${data.last_scan_id}`));
      const viewBtn = el("button", "btn btn-ghost btn-small", "查看最近扫描");
      viewBtn.type = "button";
      viewBtn.addEventListener("click", () => loadWorkbenchScan(String(data.last_scan_id)));
      row.append(viewBtn);
      contextNode.append(row);
    }
    return;
  }
  const active = data.active_context;
  if (active && active.file_path) {
    const row = el("div", "wb-ide-file");
    row.append(el("span", "wb-ide-filepath", active.file_path));
    row.append(makeBadge(active.is_dirty ? "未保存缓冲区" : "已保存", active.is_dirty ? "badge-warn" : "badge-ok"));
    if (active.language) row.append(makeBadge(active.language, "badge-grey"));
    contextNode.append(row);
    const meta = el("div", "wb-ide-meta muted");
    const parts = [
      `文档版本：${active.document_version ?? "-"}`,
      `内容 hash：${active.content_hash_short || shortHash(active.content_hash)}`,
      active.selection ? `选区：第 ${active.selection.line_start}-${active.selection.line_end} 行` : "选区：未选择",
      active.updated_at ? `更新时间：${formatTime(active.updated_at)}` : null,
    ].filter(Boolean);
    meta.textContent = parts.join(" · ");
    contextNode.append(meta);
    if (data.stale) {
      const stale = el("div", "wb-ide-stale");
      stale.append(makeBadge("当前内容已变化", "badge-warn"));
      stale.append(el("span", "", ` 上次扫描结果已过期（${staleReasonLabel(data.stale_reason)}），不会自动后台重扫。`));
      contextNode.append(stale);
    }
  } else {
    contextNode.append(
      el("div", "muted", "已连接，但尚未收到活动文件元数据。请在 VS Code 中打开并聚焦受支持的 .java 或 MyBatis .xml 文件。"),
    );
  }
  if (data.last_scan_id) {
    const row = el("div", "wb-ide-lastscan");
    row.append(el("span", "muted", `最近扫描：${data.last_scan_id}${data.stale ? "（已过期）" : ""}`));
    const viewBtn = el("button", "btn btn-ghost btn-small", "查看最近扫描");
    viewBtn.type = "button";
    viewBtn.addEventListener("click", () => loadWorkbenchScan(String(data.last_scan_id)));
    row.append(viewBtn);
    contextNode.append(row);
  }
}

function staleReasonLabel(reason) {
  if (reason === "content_hash_changed") return "编辑器内容 hash 已变化";
  if (reason === "document_version_changed") return "文档版本已变化";
  return reason ? String(reason) : "活动编辑器上下文已变化";
}

async function refreshIdeStatus({ silent = false, autoOpen = true } = {}) {
  if (state.idePollBusy) return state.ideStatus;
  state.idePollBusy = true;
  try {
    const ide = await apiFetch("/ui/api/ide/status");
    const previousObserved = state.ideObservedScanId;
    const firstObservation = previousObserved === null;
    renderIdeStatus(ide);
    const lastId = ide && ide.last_scan_id ? String(ide.last_scan_id) : null;
    if (firstObservation) {
      state.ideObservedScanId = lastId;
    } else if (lastId && lastId !== previousObserved) {
      state.ideObservedScanId = lastId;
      if (autoOpen && state.wbScanId !== lastId) {
        await loadWorkbenchScan(lastId);
      }
    }
    return ide;
  } catch (error) {
    if (!silent) showWbError(`读取 IDE 状态失败：${error.message || "未知错误"}`);
    return null;
  } finally {
    state.idePollBusy = false;
  }
}

function startIdePolling() {
  if (state.idePollTimer) return;
  state.idePollTimer = window.setInterval(() => {
    if (document.hidden) return;
    if (state.activeView !== "workbench") return;
    refreshIdeStatus({ silent: true });
  }, 2500);
}

async function requestIdeScan(target, explicitOptions = null) {
  hideWbError();
  if (state.wbIdeRequesting) {
    showWbError("已有 IDE 扫描请求正在等待扩展响应，请稍候。");
    return;
  }
  let options;
  try {
    options = explicitOptions || buildWbOptions();
  } catch (error) {
    showWbError(error.message);
    return;
  }
  state.wbIdeRequesting = true;
  setWbProgress("正在向 IDE 扩展发送扫描请求...");
  try {
    const ideBefore = await refreshIdeStatus({ silent: true, autoOpen: false });
    if (!ideBefore || !ideBefore.connected) {
      showWbError("IDE 扩展未连接。请按 ide/vscode/README.md 启用扩展并打开项目，或改用本地/GitHub 扫描。");
      setWbProgress("");
      return;
    }
    const beforeId = ideBefore.last_scan_id ? String(ideBefore.last_scan_id) : null;
    state.ideObservedScanId = beforeId;
    const result = await apiFetch(
      `/ui/api/ide/scan?target=${encodeURIComponent(target)}`,
      { method: "POST", body: JSON.stringify(options) },
    );
    state.wbLastRequest = {
      kind: "ide",
      target,
      options,
      source: ideBefore.source || "ide_vscode",
    };
    setWbProgress(
      `已向扩展发送请求（${result.request_id || "-"}），等待提交${target === "selection" ? "选区" : "当前文件"}缓冲区...`,
    );
    for (let attempt = 0; attempt < 60; attempt += 1) {
      await sleep(150);
      const ide = await refreshIdeStatus({ silent: true });
      if (!ide) continue;
      if (!ide.connected) {
        showWbError("IDE 连接已断开，未收到扫描结果。");
        setWbProgress("");
        return;
      }
      const lastId = ide.last_scan_id ? String(ide.last_scan_id) : null;
      if (lastId && lastId !== beforeId) {
        if (state.wbScanId !== lastId) await loadWorkbenchScan(lastId);
        toast("IDE 扫描已创建");
        return;
      }
    }
    showWbError("等待扩展提交扫描超时：请确认 VS Code 已打开受支持的 Java/XML 文件且位于活动编辑器，然后重试。");
    setWbProgress("");
  } catch (error) {
    showWbError(`IDE 扫描请求失败：${error.message || "未知错误"}`);
    setWbProgress("");
  } finally {
    state.wbIdeRequesting = false;
  }
}

function renderGithubInspectResult(data) {
  const container = $("wb-github-inspect-result");
  if (!container) return;
  container.replaceChildren();
  if (!data || typeof data !== "object") {
    show(container, false);
    return;
  }
  show(container, true);
  const tree = data.tree || {};
  const head = el("div", "wb-inspect-head");
  head.append(el("strong", "", data.repo || "-"));
  head.append(makeBadge(`公开仓库`, "badge-ok"));
  head.append(makeBadge(`commit ${shortHash(data.commit_sha)}`, "badge-grey"));
  head.append(makeBadge(`默认分支 ${data.default_branch || "-"}`, "badge-grey"));
  container.append(head);
  const meta = el("div", "wb-inspect-meta muted");
  meta.textContent = [
    `解析 ref：${data.ref || "-"}`,
    `可见 commit SHA：${data.commit_sha || "-"}`,
    `仓库体积（GitHub 元数据）：${data.size_kb ?? 0} KB`,
    `目录：${data.directory || "（仓库根）"}`,
    `文件：总计 ${tree.total_files ?? 0}，可检查 ${tree.supported_count ?? 0}，跳过 ${tree.skipped_count ?? 0}`,
    tree.truncated ? "GitHub 文件树被截断（仓库过大）" : null,
  ]
    .filter(Boolean)
    .join(" · ");
  container.append(meta);
  const supported = Array.isArray(tree.supported_files) ? tree.supported_files : [];
  const skipped = Array.isArray(tree.skipped_files) ? tree.skipped_files : [];
  if (supported.length) {
    const block = el("details", "wb-inspect-details");
    const summary = el("summary", "", `可检查文件预览（前 ${Math.min(supported.length, 30)} 条，共 ${supported.length} 条）`);
    block.append(summary);
    const list = el("ul", "wb-inspect-list");
    for (const item of supported.slice(0, 30)) {
      const li = el("li", "", `${item.file_path} · ${item.language || "-"} · ${item.size_bytes ?? 0} 字节`);
      list.append(li);
    }
    block.append(list);
    container.append(block);
  }
  if (skipped.length) {
    const block = el("details", "wb-inspect-details");
    const summary = el("summary", "", `跳过文件预览（前 ${Math.min(skipped.length, 30)} 条，共 ${skipped.length} 条，不读取内容）`);
    block.append(summary);
    const list = el("ul", "wb-inspect-list");
    for (const item of skipped.slice(0, 30)) {
      const label = item.skip_reason_label || item.skip_reason || "skipped";
      list.append(el("li", "", `${item.file_path} · ${label}`));
    }
    block.append(list);
    container.append(block);
  }
  if (!supported.length && !skipped.length) {
    container.append(el("div", "muted", "所选目录下没有发现 Java/XML 文件或跳过条目。"));
  }
}

async function inspectGithubRepo() {
  hideWbError();
  const repo = $("wb-github-repo") ? $("wb-github-repo").value.trim() : "";
  if (!repo) {
    showWbError("请填写公开 GitHub 仓库（owner/repo 或仓库地址）。");
    return;
  }
  const payload = { repo };
  const ref = $("wb-github-ref") ? $("wb-github-ref").value.trim() : "";
  const directory = $("wb-github-path") ? $("wb-github-path").value.trim() : "";
  if (ref) payload.ref = ref;
  if (directory) payload.directory = directory;
  const button = $("wb-github-inspect-btn");
  const original = button ? button.textContent : "检查仓库与文件树";
  if (button) {
    button.disabled = true;
    button.textContent = "检查中...";
  }
  setWbProgress("正在读取公开仓库元数据与文件树...");
  try {
    const data = await apiFetch("/ui/api/github/repo/inspect", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderGithubInspectResult(data);
    setWbProgress("仓库文件树检查完成");
  } catch (error) {
    renderGithubInspectResult(null);
    showWbError(`仓库检查失败：${error.message || "未知错误"}`);
    setWbProgress("");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = original;
    }
  }
}

async function submitUnifiedScan(event) {
  if (event) event.preventDefault();
  hideWbError();
  if (state.wbSource === "ide") {
    await requestIdeScan("current_file");
    return;
  }
  if (state.wbCreating) return;
  let options;
  try {
    options = buildWbOptions();
  } catch (error) {
    showWbError(error.message);
    return;
  }
  let payload;
  let requestMeta;
  if (state.wbSource === "local") {
    const path = $("wb-local-path") ? $("wb-local-path").value.trim() : "";
    if (!path) {
      showWbError("请填写本地文件或文件夹路径。");
      return;
    }
    const repoLabel = $("wb-repo-label") ? $("wb-repo-label").value.trim() : "";
    const startRaw = $("wb-local-line-start") ? $("wb-local-line-start").value.trim() : "";
    const endRaw = $("wb-local-line-end") ? $("wb-local-line-end").value.trim() : "";
    if ((startRaw === "") !== (endRaw === "")) {
      showWbError("选区起始行与结束行必须同时填写，或都留空扫描整个文件/文件夹。");
      return;
    }
    payload = { source: "local_folder", path, ...options };
    if (repoLabel) payload.repo_label = repoLabel;
    if (startRaw !== "" && endRaw !== "") {
      const start = Number(startRaw);
      const end = Number(endRaw);
      if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start) {
        showWbError("选区行号必须为正整数，且结束行不小于起始行。");
        return;
      }
      payload.line_start = start;
      payload.line_end = end;
    }
    requestMeta = { kind: "local", payload, source: "local_folder" };
  } else {
    const repo = $("wb-github-repo") ? $("wb-github-repo").value.trim() : "";
    if (!repo) {
      showWbError("请填写公开 GitHub 仓库（owner/repo 或仓库地址）。");
      return;
    }
    const ref = $("wb-github-ref") ? $("wb-github-ref").value.trim() : "";
    const directory = $("wb-github-path") ? $("wb-github-path").value.trim() : "";
    payload = { source: "github_repo", repo, ...options };
    if (ref) payload.ref = ref;
    if (directory) payload.directory = directory;
    requestMeta = { kind: "github", payload, source: "github_repo" };
  }
  await submitCreateScan(payload, requestMeta);
}

async function submitCreateScan(payload, requestMeta) {
  if (state.wbCreating) return;
  state.wbCreating = true;
  setWbSubmitDisabled(true);
  hideWbError();
  setWbProgress("正在创建扫描任务并准备只读快照...");
  try {
    const created = await apiFetch("/ui/api/scans", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.wbLastRequest = requestMeta;
    await beginWorkbenchScan(created.scan_id, created);
    toast("扫描任务已创建");
  } catch (error) {
    showWbError(`创建扫描失败：${error.message || "未知错误"}`);
    setWbProgress("");
  } finally {
    state.wbCreating = false;
    setWbSubmitDisabled(false);
  }
}

function getWbFiles(payload) {
  const source = payload && Array.isArray(payload.files)
    ? payload.files
    : payload && payload.progress && Array.isArray(payload.progress.files)
      ? payload.progress.files
      : [];
  return source.filter((item) => item && typeof item.file_path === "string" && item.file_path);
}

function getFindings(payload = state.wbScan) {
  const report = payload && payload.report;
  if (!report || !Array.isArray(report.findings)) return [];
  return report.findings.filter((item) => item && typeof item === "object");
}

function stopWorkbenchStreams() {
  if (state.wbRefreshTimer) {
    window.clearTimeout(state.wbRefreshTimer);
    state.wbRefreshTimer = null;
  }
  state.wbRefreshPending = false;
  if (state.wbEventAbort) {
    try {
      state.wbEventAbort.abort();
    } catch (_error) {
      // 忽略取消异常。
    }
    state.wbEventAbort = null;
  }
}

function resetCodeViewer() {
  const c = state.wbCode;
  c.requestToken = (c.requestToken || 0) + 1;
  c.scanId = "";
  c.filePath = "";
  c.lines = [];
  c.lineMap = new Map();
  c.totalLines = 0;
  c.targetCount = 0;
  c.loadedEnd = 0;
  c.hasMore = false;
  c.supported = true;
  c.skipReason = "";
  c.skipReasonLabel = "";
  c.contentHash = "";
  c.isDirty = false;
  c.language = "";
  c.loading = false;
  c.lastLoadedAt = 0;
  c.lastRequestAt = 0;
  c.finalRefreshed = false;
  c.lastChunkEnd = 0;
}

function resetCodeForFile(filePath, file) {
  resetCodeViewer();
  const c = state.wbCode;
  c.scanId = state.wbScanId || "";
  c.filePath = filePath || "";
  if (file) {
    c.language = file.language || "";
    c.contentHash = file.content_hash || "";
    c.isDirty = Boolean(file.is_dirty);
    c.totalLines = Number(file.total_lines || 0);
    c.targetCount = Number(file.target_lines || 0);
    c.supported = isSupportedFile(file);
    c.skipReason = file.skip_reason || "";
    c.skipReasonLabel = file.skip_reason_label || "";
  }
}

async function beginWorkbenchScan(scanId, initialPayload) {
  stopWorkbenchStreams();
  state.wbScanId = String(scanId);
  state.wbScan = null;
  state.wbSelectedFile = "";
  state.wbFeedback = {};
  state.wbExpandedFindings = new Set();
  state.wbEventSeq = 0;
  state.wbSseTerminal = false;
  resetCodeViewer();
  show($("wb-result"), true);
  const staleNode = $("wb-stale-banner");
  if (staleNode) show(staleNode, false);
  const banner = $("wb-status-banner");
  if (banner) show(banner, false);
  if (initialPayload) {
    applyWorkbenchScan(initialPayload);
    const status = String(initialPayload.status || "");
    if (!TERMINAL_STATUSES.has(status)) {
      subscribeScanEvents(state.wbScanId);
    }
  }
}

async function loadWorkbenchScan(scanId) {
  stopWorkbenchStreams();
  try {
    const payload = await apiFetch(`/ui/api/scans/${encodeURIComponent(scanId)}`);
    await beginWorkbenchScan(payload.scan_id, payload);
    return payload;
  } catch (error) {
    showWbError(`加载扫描失败：${error.message || "未知错误"}`);
    return null;
  }
}

async function refreshCurrentScan(force = false) {
  const scanId = state.wbScanId;
  if (!scanId) return;
  if (state.wbRefreshInFlight && !force) {
    state.wbRefreshPending = true;
    return;
  }
  state.wbRefreshInFlight = true;
  try {
    const payload = await apiFetch(`/ui/api/scans/${encodeURIComponent(scanId)}`);
    if (state.wbScanId !== scanId) return;
    applyWorkbenchScan(payload);
  } catch (error) {
    if (state.wbScanId === scanId) {
      showWbError(`刷新扫描状态失败：${error.message || "未知错误"}`);
    }
  } finally {
    state.wbRefreshInFlight = false;
    if (state.wbRefreshPending) {
      state.wbRefreshPending = false;
      scheduleWbRefresh(60);
    }
  }
}

async function refreshAfterTerminal(attempt = 0) {
  await refreshCurrentScan(true);
  const status = state.wbScan ? String(state.wbScan.status || "") : "";
  if (
    state.wbSseTerminal &&
    state.wbScanId &&
    !TERMINAL_STATUSES.has(status) &&
    attempt < 8
  ) {
    await sleep(120 * (attempt + 1));
    if (state.wbSseTerminal && state.wbScanId) {
      await refreshAfterTerminal(attempt + 1);
    }
  }
}

function scheduleWbRefresh(delay = 160) {
  if (!state.wbScanId) return;
  if (state.wbRefreshTimer) return;
  state.wbRefreshTimer = window.setTimeout(() => {
    state.wbRefreshTimer = null;
    if (state.wbRefreshInFlight) {
      state.wbRefreshPending = true;
      return;
    }
    refreshCurrentScan();
  }, delay);
}

function parseSseBlock(block) {
  let id = null;
  let eventName = "message";
  const dataLines = [];
  for (const rawLine of block.split("\n")) {
    if (!rawLine || rawLine.startsWith(":")) continue;
    const colon = rawLine.indexOf(":");
    const field = colon === -1 ? rawLine : rawLine.slice(0, colon);
    let value = colon === -1 ? "" : rawLine.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "id") id = value;
    else if (field === "event") eventName = value;
    else if (field === "data") dataLines.push(value);
  }
  if (!dataLines.length) return null;
  let data = {};
  try {
    data = JSON.parse(dataLines.join("\n"));
  } catch (_error) {
    data = { raw: dataLines.join("\n") };
  }
  if (!data || typeof data !== "object") data = { value: data };
  return { id, event: eventName, data };
}

async function subscribeScanEvents(scanId) {
  if (state.wbEventAbort) {
    try {
      state.wbEventAbort.abort();
    } catch (_error) {
      // 忽略。
    }
  }
  const controller = new AbortController();
  state.wbEventAbort = controller;
  state.wbSseTerminal = false;
  let attempt = 0;
  while (!controller.signal.aborted && state.wbScanId === scanId) {
    try {
      const headers = new Headers(UI_HEADER);
      if (state.wbEventSeq > 0) headers.set("Last-Event-ID", String(state.wbEventSeq));
      const response = await fetch(
        `/ui/api/scans/${encodeURIComponent(scanId)}/events`,
        {
          method: "GET",
          headers,
          credentials: "same-origin",
          cache: "no-store",
          signal: controller.signal,
        },
      );
      if (!response.ok) {
        const error = await readErrorResponse(response);
        if (state.wbScanId === scanId && error.status < 500) {
          showWbError(`读取扫描事件失败：${error.message}`);
          await refreshCurrentScan(true);
        }
        if (error.status < 500) break;
        throw error;
      }
      if (!response.body) break;
      const reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let terminatedLocally = false;
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true }).replace(/\r\n/g, "\n");
        let separator;
        while ((separator = buffer.indexOf("\n\n")) !== -1) {
          const block = buffer.slice(0, separator);
          buffer = buffer.slice(separator + 2);
          const parsed = parseSseBlock(block);
          if (!parsed) continue;
          if (parsed.id !== null && parsed.id !== "") {
            const seq = Number(parsed.id);
            if (Number.isInteger(seq)) state.wbEventSeq = Math.max(state.wbEventSeq, seq);
          }
          if (state.wbScanId !== scanId) {
            terminatedLocally = true;
            break;
          }
          handleScanEvent(scanId, parsed);
          if (state.wbSseTerminal) break;
        }
        if (state.wbSseTerminal || terminatedLocally) break;
      }
      if (state.wbSseTerminal || terminatedLocally) {
        try {
          await reader.cancel();
        } catch (_error) {
          // 忽略。
        }
        break;
      }
      if (controller.signal.aborted || state.wbScanId !== scanId) return;
      const scan = state.wbScan;
      if (scan && TERMINAL_STATUSES.has(String(scan.status || ""))) break;
      attempt += 1;
      if (attempt > 6) {
        if (state.wbScanId === scanId) await refreshCurrentScan(true);
        break;
      }
      await sleep(250 * attempt);
    } catch (error) {
      if (
        controller.signal.aborted ||
        state.wbScanId !== scanId ||
        (error && error.name === "AbortError")
      ) {
        return;
      }
      attempt += 1;
      if (attempt > 6) {
        if (state.wbScanId === scanId) {
          showWbError("扫描事件流中断，已刷新最新状态；若仍未完成请重试或查看扫描状态。");
          await refreshCurrentScan(true);
        }
        break;
      }
      await sleep(300 * attempt);
    }
  }
  if (state.wbEventAbort === controller) {
    state.wbEventAbort = null;
    state.wbSseDone = true;
  }
}

function summarizeScanEvent(eventName, data) {
  const payload = data && typeof data === "object" ? data : {};
  if (eventName === "scan_started") {
    const files = payload.file_count ?? 0;
    const supported = payload.supported_file_count ?? 0;
    const skipped = payload.skipped_file_count ?? 0;
    const source = sourceLabel(payload.source);
    return `开始扫描：${source} · 仓库 ${payload.repo || "-"} · 文件 ${files}（可检查 ${supported} / 跳过 ${skipped}）`;
  }
  if (eventName === "file_started") {
    return `正在检查 ${payload.file_path || "-"}（共 ${payload.total_lines ?? 0} 行，目标 ${payload.target_lines ?? 0} 行）`;
  }
  if (eventName === "file_progress" || eventName === "file_completed") {
    const suffix = payload.supported === false ? `已跳过：${payload.skip_reason_label || payload.skip_reason || "-"}` : `已检查 ${payload.checked_lines ?? 0}/${payload.target_lines ?? 0} 行，确认 ${payload.confirmed_count ?? 0}，排除 ${payload.rejected_count ?? 0}`;
    return `文件 ${payload.file_path || "-"}：${suffix}`;
  }
  if (eventName === "candidate_found") {
    return `候选命中：${payload.rule_id || "-"} ${payload.file_path || "-"}:${payload.line_start ?? "-"}${payload.line_end && payload.line_end !== payload.line_start ? `-${payload.line_end}` : ""}`;
  }
  if (eventName === "finding_verified") {
    return `校验通过：${payload.rule_id || "-"} ${payload.file_path || "-"}:${payload.line_start ?? "-"}${payload.line_end && payload.line_end !== payload.line_start ? `-${payload.line_end}` : ""}`;
  }
  if (eventName === "finding_rejected") {
    const reasons = Array.isArray(payload.reason_codes) ? payload.reason_codes.join(",") : "";
    return `校验排除：${payload.rule_id || "-"} ${payload.file_path || "-"}:${payload.line_start ?? "-"}${reasons ? `（${reasons}）` : ""}`;
  }
  if (eventName === "agent_step") {
    const step = String(payload.step || "agent");
    const message = payload.message ? `：${payload.message}` : "";
    return `Agent 步骤 ${step}${payload.status ? `（${payload.status}）` : ""}${message}`;
  }
  if (eventName === "scan_completed") {
    const status = String(payload.status || "completed");
    if (status === "failed") return "扫描失败";
    return status === "degraded" ? "扫描完成（降级/截断）" : "扫描完成";
  }
  if (eventName === "scan_cancelled") return payload.message ? `扫描已取消：${payload.message}` : "扫描已取消";
  if (eventName === "error") return `事件流提示：${payload.code || ""} ${payload.message || ""}`.trim();
  return "";
}

function handleScanEvent(scanId, parsed) {
  if (state.wbScanId !== scanId) return;
  const eventName = parsed.event;
  const data = parsed.data || {};
  const detail = summarizeScanEvent(eventName, data);
  if (detail) setWbProgress(detail);
  if (eventName === "scan_completed") {
    state.wbSseTerminal = true;
    const status = String(data.status || "completed");
    if (status === "completed") toast("扫描完成");
    else if (status === "degraded") toast("扫描完成（降级/截断，请查看原因）");
    else if (status === "cancelled") toast("扫描已取消");
    refreshAfterTerminal();
    return;
  }
  if (eventName === "scan_cancelled") {
    state.wbSseTerminal = true;
    toast("扫描已取消");
    refreshAfterTerminal();
    return;
  }
  if (eventName === "error") {
    const code = String(data.code || "");
    if (code === "EVENT_BUFFER_TRUNCATED") {
      toast("事件缓冲被截断，已改为刷新完整扫描状态");
      scheduleWbRefresh(60);
      return;
    }
    if (code === "SCAN_NOT_ACTIVE") {
      state.wbSseTerminal = true;
      showWbError("扫描事件缓冲不可用（服务可能已重启），已刷新持久化状态。");
      refreshCurrentScan(true);
      return;
    }
    state.wbSseTerminal = true;
    refreshAfterTerminal();
    return;
  }
  scheduleWbRefresh(eventName === "scan_started" ? 60 : 150);
}

function applyWorkbenchScan(payload) {
  if (!payload || !payload.scan_id) return;
  if (state.wbScanId && String(payload.scan_id) !== state.wbScanId) return;
  state.wbScan = payload;
  const status = String(payload.status || "");
  const terminal = TERMINAL_STATUSES.has(status);
  show($("wb-result"), true);
  renderWbBanners(payload, terminal);
  renderWbMeta(payload);
  renderWbFiles(payload);
  renderWbFindings(payload);
  renderWbTimeline(payload);
  renderWbStatusBar(payload);
  updateCancelButton(payload);
  const stats = payload.stats || {};
  if (terminal) {
    setWbProgress(`扫描${scanStatusLabel(status)} · 已检查 ${stats.checked_lines ?? 0}/${stats.target_lines ?? 0} 行 · 确认 ${stats.confirmed ?? 0} 个发现`);
  } else if (!$("wb-scan-progress").textContent) {
    setWbProgress(`扫描进行中（${scanStatusLabel(status)}）...`);
  }
  const files = getWbFiles(payload);
  let selected = files.find((item) => item.file_path === state.wbSelectedFile) || null;
  if (!selected && files.length) {
    const preferred = payload.primary_file
      ? files.find((item) => item.file_path === payload.primary_file)
      : null;
    selected = preferred || files.find(isSupportedFile) || files[0];
    state.wbSelectedFile = selected.file_path;
    resetCodeForFile(selected.file_path, selected);
    renderWbFiles(payload);
  }
  if (!selected) {
    state.wbSelectedFile = "";
    resetCodeViewer();
    renderEmptyViewer(payload);
    return;
  }
  if (!payload.source_available) {
    resetCodeForFile(selected.file_path, selected);
    state.wbCode.supported = isSupportedFile(selected);
    renderUnavailableViewer(payload, selected);
    return;
  }
  if (!isSupportedFile(selected)) {
    resetCodeForFile(selected.file_path, selected);
    state.wbCode.supported = false;
    renderSkippedViewer(selected, payload);
    return;
  }
  const c = state.wbCode;
  if (c.filePath !== selected.file_path) {
    resetCodeForFile(selected.file_path, selected);
    loadCodeChunk(selected.file_path, 1, { replace: true });
  } else if (c.lines.length === 0) {
    if (!c.loading && Date.now() - (c.lastRequestAt || 0) > 300) {
      loadCodeChunk(selected.file_path, 1, { replace: true });
    }
  } else if (terminal) {
    if (!c.finalRefreshed) {
      c.finalRefreshed = true;
      refreshLoadedCode();
    }
  } else if (Date.now() - (c.lastRequestAt || 0) > 320) {
    loadCodeChunk(selected.file_path, 1, { replace: false, silent: true });
  }
}

async function selectWbFile(filePath) {
  const scan = state.wbScan;
  if (!scan) return;
  const files = getWbFiles(scan);
  const file = files.find((item) => item.file_path === filePath);
  if (!file) return;
  state.wbSelectedFile = filePath;
  renderWbFiles(scan);
  if (!scan.source_available) {
    resetCodeForFile(filePath, file);
    state.wbCode.supported = isSupportedFile(file);
    renderUnavailableViewer(scan, file);
    return;
  }
  if (!isSupportedFile(file)) {
    resetCodeForFile(filePath, file);
    state.wbCode.supported = false;
    renderSkippedViewer(file, scan);
    return;
  }
  resetCodeForFile(filePath, file);
  renderViewerForFileChrome(file, scan);
  renderCodePlaceholder("正在加载只读代码块...");
  await loadCodeChunk(filePath, 1, { replace: true });
}

function renderCodePlaceholder(message) {
  const viewer = $("wb-code-viewer");
  if (!viewer) return;
  viewer.replaceChildren(el("div", "code-placeholder", message));
}

function renderEmptyViewer(payload) {
  $("wb-viewer-title").textContent = "只读代码查看器";
  $("wb-viewer-meta").textContent = "当前扫描没有可展示的文件。";
  $("wb-stats-inline").replaceChildren();
  $("wb-viewer-range").textContent = "";
  show($("wb-load-more"), false);
  const stats = (payload && payload.stats) || {};
  let message = "未发现可扫描文件。";
  if ((stats.total_files ?? 0) > 0) {
    message = `共发现 ${stats.total_files} 个文件，但全部被跳过（未读取内容/未分析）。请在左侧查看跳过原因。`;
  }
  renderCodePlaceholder(message);
}

function renderUnavailableViewer(payload, file) {
  const c = state.wbCode;
  $("wb-viewer-title").textContent = file ? `只读代码查看器 · ${file.file_path}` : "只读代码查看器";
  const metaParts = [];
  if (file) {
    metaParts.push(file.language || "-");
    if (file.is_dirty) metaParts.push("未保存缓冲区内容");
    metaParts.push(`共 ${file.total_lines ?? 0} 行`);
  }
  metaParts.push("源码快照不可用");
  $("wb-viewer-meta").textContent = metaParts.join(" · ");
  $("wb-stats-inline").replaceChildren();
  $("wb-viewer-range").textContent = "源码快照不可用";
  show($("wb-load-more"), false);
  const status = String((payload && payload.status) || "");
  const terminal = TERMINAL_STATUSES.has(status);
  let message;
  if (!terminal) {
    message = "正在准备只读源码快照（例如 GitHub 公开仓库下载/解压或本地索引中），完成后会自动加载逐行代码。";
  } else if (status === "failed" || status === "cancelled") {
    message = "扫描未完成或失败，临时源码快照已清理。请调整后重新扫描。";
  } else {
    message = "源码快照已清理或过期（例如服务重启或 TTL 到期），当前仅保留报告与统计元数据；请重新扫描以查看逐行代码。";
  }
  c.supported = Boolean(file && isSupportedFile(file));
  renderCodePlaceholder(message);
}

function renderSkippedViewer(file, payload) {
  $("wb-viewer-title").textContent = `已跳过文件 · ${file.file_path}`;
  const reason = file.skip_reason_label || file.skip_reason || "已跳过";
  const metaParts = [`已跳过：${reason}`];
  if (file.language && file.language !== "unsupported") metaParts.push(file.language);
  if (file.is_dirty) metaParts.push("未保存缓冲区内容");
  $("wb-viewer-meta").textContent = metaParts.join(" · ");
  $("wb-stats-inline").replaceChildren();
  $("wb-stats-inline").append(makeBadge("已跳过", "badge-grey"));
  $("wb-viewer-range").textContent = "未读取内容（已跳过）";
  show($("wb-load-more"), false);
  const detail = file.skip_reason === "parse_error" && file.error ? file.error : reason;
  renderCodePlaceholder(`该文件已跳过，未读取或未分析内容：${detail}。跳过原因已计入统计。`);
}

function updateViewerRangeAndLoadMore(file) {
  const c = state.wbCode;
  const range = $("wb-viewer-range");
  const loadMore = $("wb-load-more");
  const scan = state.wbScan;
  if (!range || !loadMore) return;
  if (!file || !isSupportedFile(file)) {
    range.textContent = file ? "已跳过，未读取内容" : "";
    show(loadMore, false);
    return;
  }
  if (!scan || !scan.source_available) {
    range.textContent = "源码快照不可用";
    show(loadMore, false);
    return;
  }
  if (!c.lines.length) {
    range.textContent = c.loading ? "正在加载..." : "尚未加载代码";
  } else {
    const first = c.lines[0].line;
    const last = c.loadedEnd || c.lines[c.lines.length - 1].line;
    const total = c.totalLines || file.total_lines || 0;
    range.textContent = `已加载第 ${first}-${last} 行，共 ${total} 行`;
  }
  const total = c.totalLines || file.total_lines || 0;
  const canMore = Boolean(scan.source_available && c.loadedEnd < total);
  show(loadMore, canMore);
  loadMore.disabled = Boolean(c.loading);
  loadMore.textContent = c.loading ? "加载中..." : "加载更多行";
}

function renderViewerForFileChrome(file, scan) {
  if (!file) return;
  $("wb-viewer-title").textContent = `只读代码查看器 · ${file.file_path}`;
  const metaParts = [];
  if (isSupportedFile(file)) {
    metaParts.push(file.language || "-");
    metaParts.push(`共 ${file.total_lines ?? 0} 行（目标 ${file.target_lines ?? 0} 行）`);
    metaParts.push(`已检查 ${file.checked_lines ?? 0}/${file.target_lines ?? 0} 行`);
    if (file.skipped_lines) metaParts.push(`跳过 ${file.skipped_lines} 行`);
    if (file.is_dirty) metaParts.push("未保存缓冲区内容");
    if (file.content_hash) metaParts.push(`hash ${shortHash(file.content_hash)}`);
    metaParts.push(`状态：${file.status || "-"}`);
    if (file.error) metaParts.push(`错误：${file.error}`);
  } else {
    metaParts.push(`已跳过：${file.skip_reason_label || file.skip_reason || "已跳过"}`);
  }
  $("wb-viewer-meta").textContent = metaParts.join(" · ");
  const inline = $("wb-stats-inline");
  inline.replaceChildren();
  if (file.is_dirty) inline.append(makeBadge("未保存缓冲区", "badge-warn"));
  if (isSupportedFile(file)) {
    if ((file.confirmed_count ?? 0) > 0) inline.append(makeBadge(`确认 ${file.confirmed_count}`, "badge-high"));
    if ((file.candidate_count ?? 0) > 0) inline.append(makeBadge(`候选 ${file.candidate_count}`, "badge-medium"));
    if ((file.rejected_count ?? 0) > 0) inline.append(makeBadge(`排除 ${file.rejected_count}`, "badge-grey"));
    if ((file.rejected_count ?? 0) === 0 && (file.candidate_count ?? 0) === 0 && (file.checked_lines ?? 0) > 0) {
      inline.append(makeBadge("当前规则未命中", "badge-grey"));
    }
  } else {
    inline.append(makeBadge("已跳过", "badge-grey"));
  }
  updateViewerRangeAndLoadMore(file);
}

async function loadCodeChunk(filePath, startLine, { replace = false, silent = false } = {}) {
  const scan = state.wbScan;
  const scanId = state.wbScanId;
  if (!scan || !scanId) return null;
  const c = state.wbCode;
  const token = (c.requestToken || 0) + 1;
  c.requestToken = token;
  c.lastRequestAt = Date.now();
  if (!silent) c.loading = true;
  if (!silent) updateViewerRangeAndLoadMore(getWbFiles(scan).find((item) => item.file_path === filePath));
  try {
    const query = `?file_path=${encodeURIComponent(filePath)}&start_line=${encodeURIComponent(String(startLine))}`;
    const data = await apiFetch(
      `/ui/api/scans/${encodeURIComponent(scanId)}/code${query}`,
    );
    if (
      token !== c.requestToken ||
      state.wbScanId !== scanId ||
      state.wbSelectedFile !== filePath
    ) {
      return null;
    }
    if (!data || data.supported === false) {
      c.loading = false;
      c.supported = false;
      c.skipReason = (data && data.skip_reason) || "";
      c.skipReasonLabel = (data && data.skip_reason_label) || "";
      const file = getWbFiles(scan).find((item) => item.file_path === filePath) || {
        file_path: filePath,
        supported: false,
        skip_reason: c.skipReason,
        skip_reason_label: c.skipReasonLabel,
      };
      renderSkippedViewer(file, scan);
      return data;
    }
    c.supported = true;
    c.scanId = scanId;
    c.filePath = filePath;
    c.totalLines = Number(data.total_lines || 0);
    c.targetCount = Number(data.target_line_count || 0);
    c.contentHash = data.content_hash || c.contentHash;
    c.isDirty = Boolean(data.is_dirty);
    c.language = data.language || c.language;
    if (replace) {
      c.lineMap = new Map();
      c.lines = [];
      c.loadedEnd = 0;
    }
    const rows = Array.isArray(data.lines) ? data.lines : [];
    for (const row of rows) {
      if (!row || typeof row !== "object") continue;
      const lineNo = Number(row.line);
      if (!Number.isInteger(lineNo) || lineNo < 1) continue;
      c.lineMap.set(lineNo, row);
    }
    const endLine = Number(data.end_line || 0);
    c.lastChunkEnd = endLine;
    if (replace) c.loadedEnd = endLine;
    else c.loadedEnd = Math.max(c.loadedEnd || 0, endLine);
    c.lines = Array.from(c.lineMap.values()).sort((a, b) => Number(a.line) - Number(b.line));
    c.hasMore = c.loadedEnd < c.totalLines;
    c.lastLoadedAt = Date.now();
    c.loading = false;
    const file = getWbFiles(scan).find((item) => item.file_path === filePath) || {
      file_path: filePath,
      supported: true,
      total_lines: c.totalLines,
      target_lines: c.targetCount,
      checked_lines: 0,
      is_dirty: c.isDirty,
      content_hash: c.contentHash,
      language: c.language,
    };
    renderCodeViewer();
    renderViewerForFileChrome(file, scan);
    if (
      state.wbScan &&
      TERMINAL_STATUSES.has(String(state.wbScan.status || "")) &&
      !c.finalRefreshed
    ) {
      c.finalRefreshed = true;
      refreshLoadedCode();
    }
    return data;
  } catch (error) {
    if (token !== c.requestToken) return null;
    c.loading = false;
    c.lastLoadedAt = Date.now();
    if (error && (error.code === "SOURCE_EXPIRED" || error.status === 410)) {
      if (state.wbScan) {
        state.wbScan.source_available = false;
        state.wbScan.source_cleaned = true;
        renderWbMeta(state.wbScan);
        renderWbStatusBar(state.wbScan);
        const file = getWbFiles(state.wbScan).find((item) => item.file_path === filePath);
        renderUnavailableViewer(state.wbScan, file);
      }
      return null;
    }
    if (!silent) {
      if (!replace) c.loading = false;
      renderCodePlaceholder(`加载逐行代码失败：${error.message || "未知错误"}。可重新扫描后重试。`);
      updateViewerRangeAndLoadMore(getWbFiles(scan).find((item) => item.file_path === filePath));
    }
    return null;
  } finally {
    if (token === c.requestToken) {
      c.loading = false;
      const file = state.wbScan
        ? getWbFiles(state.wbScan).find((item) => item.file_path === state.wbSelectedFile)
        : null;
      updateViewerRangeAndLoadMore(file);
    }
  }
}

async function loadNextChunk() {
  const scan = state.wbScan;
  const c = state.wbCode;
  if (!scan || !scan.source_available || c.loading || !c.supported) return false;
  if (!c.filePath || c.loadedEnd >= c.totalLines) return false;
  const data = await loadCodeChunk(c.filePath, c.loadedEnd + 1, { replace: false });
  return Boolean(data && data.supported);
}

async function refreshLoadedCode() {
  const scan = state.wbScan;
  const scanId = state.wbScanId;
  const filePath = state.wbSelectedFile;
  if (!scan || !scan.source_available || !filePath) return;
  const targetEnd = Math.max(state.wbCode.loadedEnd || 0, 1);
  let start = 1;
  let guard = 0;
  while (start <= targetEnd && guard < 12) {
    guard += 1;
    const data = await loadCodeChunk(filePath, start, { replace: false, silent: true });
    if (!data || data.supported === false) break;
    const end = Number(data.end_line || 0);
    if (!end || end < start) break;
    start = end + 1;
    if (state.wbScanId !== scanId || state.wbSelectedFile !== filePath) break;
  }
}

function renderCodeViewer() {
  const scan = state.wbScan;
  const c = state.wbCode;
  const viewer = $("wb-code-viewer");
  if (!viewer) return;
  if (!scan || !state.wbSelectedFile) {
    renderCodePlaceholder("请选择左侧文件查看只读代码。");
    return;
  }
  const file = getWbFiles(scan).find((item) => item.file_path === state.wbSelectedFile);
  if (!file || !isSupportedFile(file) || !c.supported) {
    return;
  }
  if (!c.lines.length) {
    renderCodePlaceholder(c.loading ? "正在加载只读代码块..." : "该文件没有可展示的代码行。");
    return;
  }
  const findings = getFindings(scan);
  const lineFindings = new Map();
  findings.forEach((finding, index) => {
    if (finding.file_path !== file.file_path) return;
    const start = Math.max(1, Number(finding.line_start) || 1);
    const endRaw = Number(finding.line_end) || start;
    const end = Math.max(start, Math.min(endRaw, c.totalLines || endRaw));
    for (let line = start; line <= end; line += 1) {
      if (!lineFindings.has(line)) lineFindings.set(line, index);
    }
  });
  const fragment = document.createDocumentFragment();
  for (const row of c.lines) {
    const lineNo = Number(row.line);
    const stateName = LINE_STATE_LABELS[row.state] ? row.state : "pending";
    const lineEl = el("div", `code-line ls-${stateName}`);
    lineEl.dataset.line = String(lineNo);
    if (lineFindings.has(lineNo)) lineEl.classList.add("has-finding");
    const reason = row.reason ? String(row.reason) : "";
    lineEl.title = `${LINE_STATE_LABELS[stateName] || stateName}${reason ? ` · ${reason}` : ""}${row.target === false ? " · 非目标行" : ""}`;
    lineEl.append(el("span", "code-ln", String(lineNo)));
    lineEl.append(el("span", "code-state-tag", LINE_STATE_LABELS[stateName] || stateName));
    if (lineFindings.has(lineNo)) {
      const marker = el("span", "code-marker", `● ${lineFindings.get(lineNo) + 1}`);
      marker.title = "点击查看该行发现";
      lineEl.append(marker);
    } else {
      lineEl.append(el("span", "code-marker", ""));
    }
    const codeText = row.text === "" || row.text === null || row.text === undefined ? " " : String(row.text);
    lineEl.append(el("span", "code-text", codeText));
    fragment.append(lineEl);
  }
  const scrollTop = viewer.scrollTop;
  viewer.replaceChildren(fragment);
  viewer.scrollTop = scrollTop;
}

function onCodeViewerClick(event) {
  const target = event.target && event.target.closest ? event.target.closest(".code-line") : null;
  if (!target || !target.dataset.line) return;
  const line = Number(target.dataset.line);
  const findings = getFindings();
  const index = findings.findIndex((finding) => {
    if (!finding || finding.file_path !== state.wbSelectedFile) return false;
    const start = Number(finding.line_start) || 0;
    const end = Number(finding.line_end) || start;
    return line >= start && line <= end;
  });
  if (index < 0) return;
  const card = $("wb-findings-list").querySelector(`[data-finding-index="${index}"]`);
  if (!card) return;
  state.wbExpandedFindings.add(index);
  const details = card.querySelector("details");
  if (details && !details.open) details.open = true;
  else focusFindingLocation(index);
  card.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function renderWbBanners(payload, terminal) {
  const staleNode = $("wb-stale-banner");
  const staleText = $("wb-stale-text");
  if (staleNode && staleText) {
    if (payload.stale) {
      staleText.textContent = `当前内容已变化：${staleReasonLabel(payload.stale_reason)}。下方是旧快照结果，不会自动后台重扫；请点击右侧按钮重新扫描。`;
      show(staleNode, true);
    } else {
      staleText.textContent = "";
      show(staleNode, false);
    }
  }
  const banner = $("wb-status-banner");
  if (!banner) return;
  const status = String(payload.status || "");
  const stats = payload.stats || {};
  const findings = getFindings(payload);
  const warnings = Array.isArray(payload.warnings) ? payload.warnings.filter(Boolean) : [];
  let kind = "";
  let text = "";
  if (status === "failed") {
    const error = payload.error && typeof payload.error === "object" ? payload.error : {};
    kind = "alert-error";
    text = payload.interrupted
      ? "服务重启导致扫描任务中断，已标记失败，临时源码快照已清理；请重新扫描。"
      : `扫描失败：${error.code || "SCAN_FAILED"}${error.message ? ` - ${error.message}` : ""}`;
  } else if (status === "cancelled") {
    kind = "alert-warn";
    text = "扫描已取消：已在安全边界停止并清理临时源码快照，未生成完整报告。";
  } else if (payload.degraded || status === "degraded") {
    kind = "alert-warn";
    text = `扫描降级/结果可能不完整：${payload.degrade_reason || "未知原因"}`;
    if (warnings.length) text += `；提示：${warnings.join("；")}`;
  } else if (!terminal && payload.cancel_requested) {
    kind = "alert-warn";
    text = "已请求取消，正在安全边界停止并清理临时源码快照...";
  } else if (
    terminal &&
    status === "completed" &&
    ((stats.total_files ?? 0) === 0 || (stats.supported_files ?? 0) === 0)
  ) {
    kind = "alert-warn";
    if ((stats.total_files ?? 0) === 0) {
      text = "未发现可扫描文件：所选路径/目录为空或不包含受支持的 .java / MyBatis Mapper .xml。";
    } else {
      text = `共发现 ${stats.total_files} 个文件，但全部被跳过（未读取内容/未分析）；请在左侧“跳过文件”查看原因。`;
    }
    if (warnings.length) text += `；提示：${warnings.join("；")}`;
  } else if (terminal && warnings.length) {
    kind = "alert-warn";
    text = `扫描完成但有提示：${warnings.join("；")}`;
  } else if (
    terminal &&
    (status === "completed" || status === "degraded") &&
    findings.length === 0 &&
    (stats.supported_files ?? 0) > 0
  ) {
    kind = "alert-info";
    text = `已检查 ${stats.checked_lines ?? 0} 行（目标 ${stats.target_lines ?? 0} 行），跳过 ${stats.skipped_files ?? 0} 个文件，未命中当前规则；未命中不代表代码绝对安全。`;
  }
  if (text) {
    banner.className = `alert ${kind}`;
    banner.textContent = text;
    show(banner, true);
  } else {
    banner.className = "alert";
    banner.textContent = "";
    show(banner, false);
  }
}

function renderWbMeta(payload) {
  const container = $("wb-scan-meta");
  if (!container) return;
  container.replaceChildren();
  const stats = payload.stats || {};
  const budget = payload.budget || {};
  const model = payload.model || {};
  const progress = payload.progress || {};
  const elapsed = Number(progress.elapsed_ms ?? payload.elapsed_ms ?? 0);
  const modelSummary = `${model.provider || "-"} / ${model.name || "-"}`;
  const llmSummary = payload.mode === "rules_fast"
    ? "未调用（规则快扫）"
    : payload.backend_kind === "offline_stub"
      ? "仅离线 stub 流程模拟（非真实模型）"
      : payload.llm_called
        ? "已调用真实 LLM"
        : "未实际调用 LLM";
  const budgetValue = `成本 ${formatMoney(budget.cost_cny)} CNY${budget.max_cost_cny !== null && budget.max_cost_cny !== undefined ? ` / 上限 ${formatMoney(budget.max_cost_cny)}` : "（未设成本上限）"} · LLM 调用 ${budget.llm_calls ?? 0}${budget.max_llm_calls !== null && budget.max_llm_calls !== undefined ? ` / 上限 ${budget.max_llm_calls}` : "（未设调用上限）"}`;
  container.append(
    createCard({
      title: "扫描来源",
      badgeText: scanStatusLabel(payload.status),
      badgeClass: scanStatusBadgeClass(payload.status),
      value: sourceLabel(payload.source),
      details: [
        `范围：${targetScopeLabel(payload.target_scope)} · 主文件：${payload.primary_file || "-"}`,
        `项目/仓库：${payload.repo || "-"}`,
        `扫描 ID：${payload.scan_id}`,
        `创建：${formatTime(payload.created_at)}${payload.finished_at ? ` · 完成：${formatTime(payload.finished_at)}` : ""}`,
      ],
    }),
  );
  container.append(
    createCard({
      title: "模式 / 模型",
      badgeText: payload.mode === "rules_fast" ? "规则快扫" : "Agent 复核",
      badgeClass: payload.mode === "rules_fast" ? "badge-grey" : "badge-info",
      value: backendKindLabel(payload),
      details: [
        `模型：${modelSummary}`,
        `LLM：${llmSummary}`,
        `Prompt hash：${payload.prompt_hash || "-"}`,
        `模型配置：${payload.agent_backend === "live" ? "live（真实后端）" : "offline（离线 stub）"}`,
      ],
    }),
  );
  container.append(
    createCard({
      title: "进度与统计",
      badgeText: `${stats.supported_files ?? 0}/${stats.total_files ?? 0} 个可检查文件`,
      badgeClass: "badge-grey",
      value: `已检查 ${stats.checked_lines ?? 0} / 目标 ${stats.target_lines ?? 0} 行`,
      details: [
        `文件：总计 ${stats.total_files ?? 0} · 可检查 ${stats.supported_files ?? 0} · 跳过 ${stats.skipped_files ?? 0}`,
        `跳过行：${stats.skipped_lines ?? 0} · 候选：${stats.candidates ?? 0} · 确认：${stats.confirmed ?? 0} · 排除：${stats.rejected ?? 0}`,
        `耗时：${formatDuration(elapsed)} · 报告 ID：${payload.report_id || "（尚未生成）"}`,
      ],
    }),
  );
  const hashText = payload.content_hash ? `hash ${shortHash(payload.content_hash)}` : "内容 hash 待准备";
  container.append(
    createCard({
      title: "只读快照",
      badgeText: payload.is_dirty ? "含未保存修改" : "已保存/工作区",
      badgeClass: payload.is_dirty ? "badge-warn" : "badge-grey",
      value: payload.source_available ? "源码快照可用（只读内存/临时工作区）" : payload.source_cleaned ? "源码快照已清理" : "源码快照准备中",
      details: [
        `revision：${payload.revision || "-"}`,
        `${hashText} · manifest ${payload.manifest_hash ? shortHash(payload.manifest_hash) : "-"}`,
        `过期时间：${formatTime(payload.expires_at)}`,
        "源码仅用于本次只读逐行展示，不持久化到数据库；完成后/取消/过期会清理。",
      ],
    }),
  );
  container.append(
    createCard({
      title: "预算",
      badgeText: budget.exceeded ? "已超预算/降级" : "预算检查",
      badgeClass: budget.exceeded ? "badge-danger" : "badge-grey",
      value: budgetValue,
      details: [
        `成本上限：${budget.max_cost_cny !== null && budget.max_cost_cny !== undefined ? `${formatMoney(budget.max_cost_cny)} CNY` : "未设置"}`,
        `调用上限：${budget.max_llm_calls !== null && budget.max_llm_calls !== undefined ? budget.max_llm_calls : "未设置"}`,
        payload.mode === "rules_fast" ? "规则快扫不调用 LLM，不产生模型成本。" : "预算在 Reviewer 批次边界检查，超出后停止后续 LLM 调用并降级。",
      ],
    }),
  );
  container.append(
    createCard({
      title: "模型输出与截断审计",
      badgeText: payload.degraded ? "降级/截断" : "正常",
      badgeClass: payload.degraded ? "badge-warn" : "badge-ok",
      value: payload.report ? `报告发现 ${getFindings(payload).length} 个` : "报告尚未生成",
      details: [
        `去重丢弃：${payload.reporter_audit?.dedup_dropped_count ?? "-"} · 超上限省略：${payload.reporter_audit?.omitted_by_max_findings ?? "-"}`,
        `最大发现数：${payload.max_findings ?? "-"} · 警告：${Array.isArray(payload.warnings) && payload.warnings.length ? payload.warnings.join("；") : "无"}`,
        `允许规则：${Array.isArray(payload.allowed_rules) && payload.allowed_rules.length ? payload.allowed_rules.join(",") : "全部默认规则"}`,
      ],
    }),
  );
}

function renderWbFiles(payload) {
  const list = $("wb-file-list");
  const statsNode = $("wb-file-stats");
  if (!list || !statsNode) return;
  const files = getWbFiles(payload);
  const stats = payload.stats || {};
  statsNode.textContent = `可检查 ${stats.supported_files ?? 0} / 总计 ${stats.total_files ?? files.length} · 跳过 ${stats.skipped_files ?? 0} · 已检查 ${stats.checked_lines ?? 0}/${stats.target_lines ?? 0} 行 · 候选 ${stats.candidates ?? 0} · 确认 ${stats.confirmed ?? 0} · 排除 ${stats.rejected ?? 0}`;
  list.replaceChildren();
  if (!files.length) {
    list.append(el("div", "wb-empty-list", "未发现文件。请检查所选路径/目录是否包含 Java 或 MyBatis Mapper XML。"));
    return;
  }
  const supportedFiles = files.filter(isSupportedFile);
  const skippedFiles = files.filter((item) => !isSupportedFile(item));
  const appendGroup = (title, items) => {
    if (!items.length) return;
    const group = el("div", "wb-file-group");
    group.append(el("div", "wb-file-group-title", title));
    for (const file of items) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `wb-file-item${file.file_path === state.wbSelectedFile ? " is-selected" : ""}${isSupportedFile(file) ? "" : " is-skipped"}`;
      button.title = file.file_path;
      const pathRow = el("div", "wb-file-path", file.file_path);
      button.append(pathRow);
      const metaRow = el("div", "wb-file-meta");
      if (isSupportedFile(file)) {
        if (file.is_dirty) metaRow.append(makeBadge("未保存", "badge-warn"));
        metaRow.append(
          el(
            "span",
            "wb-file-meta-text",
            `${file.language || "-"} · ${file.total_lines ?? 0} 行 · 已检查 ${file.checked_lines ?? 0}/${file.target_lines ?? 0}`,
          ),
        );
        if ((file.confirmed_count ?? 0) > 0) metaRow.append(makeBadge(`确认 ${file.confirmed_count}`, "badge-high"));
        if ((file.candidate_count ?? 0) > 0) metaRow.append(makeBadge(`候选 ${file.candidate_count}`, "badge-medium"));
        if ((file.rejected_count ?? 0) > 0) metaRow.append(makeBadge(`排除 ${file.rejected_count}`, "badge-grey"));
      } else {
        metaRow.append(makeBadge("已跳过", "badge-grey"));
        metaRow.append(
          el("span", "wb-file-meta-text", file.skip_reason_label || file.skip_reason || "已跳过，未读取内容"),
        );
      }
      button.append(metaRow);
      button.addEventListener("click", () => {
        selectWbFile(file.file_path);
      });
      group.append(button);
    }
    list.append(group);
  };
  appendGroup(`可检查文件（${supportedFiles.length}）`, supportedFiles);
  appendGroup(`跳过文件（${skippedFiles.length}）`, skippedFiles);
}

function findingSourceLabel(source) {
  const labels = {
    rule: "确定性规则",
    "rule+llm": "规则 + LLM",
    llm: "LLM",
    fallback: "降级/回退",
  };
  return labels[String(source || "")] || String(source || "-");
}

function findingConfidenceText(confidence) {
  const value = Number(confidence);
  if (!Number.isFinite(value)) return "-";
  return `${Math.round(value * 100)}%`;
}

function findingLocation(finding) {
  const start = Number(finding.line_start) || 0;
  const end = Number(finding.line_end) || start;
  return `${finding.file_path || "-"}:${start}${end !== start ? `-${end}` : ""}`;
}

async function submitFindingFeedback(index, action, payload) {
  const scanId = payload.scan_id || state.wbScanId;
  const response = await apiFetch(
    `/ui/api/scans/${encodeURIComponent(scanId)}/feedback`,
    {
      method: "POST",
      body: JSON.stringify({ action, finding_index: index }),
    },
  );
  if (response && response.auto_rule_changes === false) {
    // 服务端明确只记录统计，不修改规则。
  }
  loadFeedbackStats();
  return response;
}

function buildFindingCard(finding, index, payload) {
  const scan = payload || state.wbScan || {};
  const model = scan.model || {};
  const card = el("article", "wb-finding-card");
  card.dataset.findingIndex = String(index);
  const head = el("div", "wb-finding-head");
  head.append(el("span", "wb-finding-index", `#${index + 1}`));
  head.append(severityBadge(finding.severity));
  head.append(makeBadge(finding.rule_id || "-", "badge-grey"));
  head.append(makeBadge(findingSourceLabel(finding.source), finding.source === "rule" ? "badge-grey" : "badge-info"));
  head.append(makeBadge(`置信度 ${findingConfidenceText(finding.confidence)}`, "badge-grey"));
  head.append(el("span", "wb-finding-location", findingLocation(finding)));
  card.append(head);

  const details = document.createElement("details");
  details.className = "finding-details";
  details.open = state.wbExpandedFindings.has(index);
  details.addEventListener("toggle", () => {
    if (details.open) {
      state.wbExpandedFindings.add(index);
      focusFindingLocation(index);
    } else {
      state.wbExpandedFindings.delete(index);
    }
  });
  const summary = document.createElement("summary");
  summary.className = "wb-finding-summary";
  summary.append(el("span", "wb-finding-title", finding.title || "（无标题）"));
  summary.append(el("span", "wb-finding-hint", details.open ? "收起详情" : "展开证据与操作"));
  details.append(summary);

  const body = el("div", "wb-finding-body");
  const addBlock = (label, text, className = "") => {
    const block = el("div", "wb-finding-block");
    block.append(el("div", "wb-finding-label", label));
    block.append(el("div", `wb-finding-text ${className}`.trim(), text || "-"));
    body.append(block);
  };
  addBlock("证据说明", finding.evidence || "-", "wb-finding-evidence");

  const refs = Array.isArray(finding.evidence_refs) ? finding.evidence_refs : [];
  const refsBlock = el("div", "wb-finding-block");
  refsBlock.append(el("div", "wb-finding-label", "证据引用（真实源码片段）"));
  if (!refs.length) {
    refsBlock.append(el("div", "muted", "无证据引用"));
  } else {
    for (const ref of refs) {
      const refItem = el("div", "wb-evidence-ref");
      const start = Number(ref.line_start) || 0;
      const end = Number(ref.line_end) || start;
      refItem.append(
        el("div", "wb-evidence-ref-loc", `${ref.file_path || "-"}:${start}${end !== start ? `-${end}` : ""}`),
      );
      refItem.append(el("pre", "wb-evidence-quote", ref.quote || ""));
      refsBlock.append(refItem);
    }
  }
  body.append(refsBlock);
  addBlock("修复建议", finding.suggestion || "-", "wb-finding-suggestion");

  const meta = el("div", "wb-finding-meta");
  meta.textContent = [
    `规则：${finding.rule_id || "-"}（${finding.category || "-"} / ${finding.severity || "-"}）`,
    `来源：${finding.source || "-"}`,
    `模型：${model.provider || scan.report?.model?.provider || "-"} / ${model.name || scan.report?.model?.name || "-"}`,
    `Prompt hash：${scan.prompt_hash || scan.report?.prompt_hash || "-"}`,
    `状态：${finding.status || "open"}`,
    "只读展示，不会自动修复代码或自动修改规则。",
  ].join("\n");
  body.append(meta);

  const actions = el("div", "wb-finding-actions");
  const jumpBtn = el("button", "btn btn-small btn-primary", "在 IDE 中定位");
  jumpBtn.type = "button";
  jumpBtn.addEventListener("click", () => jumpToIde(finding));
  actions.append(jumpBtn);
  const copyBtn = el("button", "btn btn-small", "复制路径:行号");
  copyBtn.type = "button";
  copyBtn.addEventListener("click", async () => {
    const text = findingLocation(finding);
    const ok = await copyText(text);
    toast(ok ? `已复制：${text}` : `复制失败，请手动复制：${text}`);
  });
  actions.append(copyBtn);
  body.append(actions);

  const feedbackBlock = el("div", "wb-finding-feedback");
  feedbackBlock.append(el("div", "wb-finding-label", "反馈（仅记录统计，不自动修改规则）"));
  const feedbackState = el("div", "wb-feedback-state");
  const actionLabels = [
    ["accepted", "接受"],
    ["false_positive", "误报"],
    ["ignored", "忽略"],
  ];
  const reportReady = Boolean(scan.report_id && !["failed", "cancelled"].includes(String(scan.status || "")));
  const buttons = [];
  actionLabels.forEach(([action, label]) => {
    const button = el("button", "btn btn-small wb-feedback-btn", label);
    button.type = "button";
    button.dataset.feedbackAction = action;
    button.disabled = !reportReady;
    button.addEventListener("click", async () => {
      if (!reportReady) return;
      buttons.forEach((item) => {
        item.disabled = true;
      });
      try {
        const result = await submitFindingFeedback(index, action, scan);
        state.wbFeedback[index] = action;
        buttons.forEach((item) => {
          item.classList.toggle("is-active", item.dataset.feedbackAction === action);
        });
        const duplicate = result && result.status === "duplicate";
        feedbackState.textContent = `已记录：${label}${duplicate ? "（已存在相同反馈）" : ""}；auto_rule_changes=false，仅统计不修改规则。`;
        toast(duplicate ? "该反馈已存在，不会重复记录或修改规则" : `已记录反馈：${label}`);
      } catch (error) {
        feedbackState.textContent = `提交反馈失败：${error.message || "未知错误"}`;
      } finally {
        buttons.forEach((item) => {
          item.disabled = !reportReady;
        });
      }
    });
    buttons.push(button);
    feedbackBlock.append(button);
  });
  if (!reportReady) {
    feedbackState.textContent = "报告尚未生成或扫描未完成，暂不能提交反馈。";
  } else if (state.wbFeedback[index]) {
    const found = actionLabels.find(([action]) => action === state.wbFeedback[index]);
    feedbackState.textContent = `已记录：${found ? found[1] : state.wbFeedback[index]}；auto_rule_changes=false，仅统计不修改规则。`;
    for (const button of buttons) {
      button.classList.toggle("is-active", button.dataset.feedbackAction === state.wbFeedback[index]);
    }
  } else {
    feedbackState.textContent = "尚未提交反馈（仅记录统计，不会自动修改规则）。";
  }
  feedbackBlock.append(feedbackState);
  body.append(feedbackBlock);

  const raw = document.createElement("details");
  raw.className = "wb-raw-json";
  raw.append(el("summary", "", "查看原始 JSON"));
  let rawText = "{}";
  try {
    rawText = JSON.stringify(finding, null, 2);
  } catch (_error) {
    rawText = String(finding);
  }
  raw.append(el("pre", "wb-raw-pre", rawText));
  body.append(raw);

  details.append(body);
  card.append(details);
  return card;
}

function renderWbFindings(payload) {
  const list = $("wb-findings-list");
  const sideSub = $("wb-side-sub");
  if (!list || !sideSub) return;
  list.replaceChildren();
  const findings = getFindings(payload);
  const stats = payload.stats || {};
  const status = String(payload.status || "");
  const terminal = TERMINAL_STATUSES.has(status);
  let emptyText = "";
  if (!terminal) {
    emptyText = `扫描进行中（${scanStatusLabel(status)}），尚未生成最终报告；确认候选会在逐行视图中实时更新。`;
    sideSub.textContent = `扫描进行中 · 当前候选 ${stats.candidates ?? 0} · 确认 ${stats.confirmed ?? 0}`;
  } else if (!findings.length) {
    if (status === "failed") {
      emptyText = "扫描失败，未生成发现。请查看上方错误原因并调整后重试。";
    } else if (status === "cancelled") {
      emptyText = "扫描已取消，未生成完整报告。";
    } else if ((stats.total_files ?? 0) === 0) {
      emptyText = "未发现可扫描文件：请检查所选路径/目录是否包含受支持的 .java 或 MyBatis Mapper .xml。";
    } else if ((stats.supported_files ?? 0) === 0) {
      emptyText = `已发现 ${stats.total_files ?? 0} 个文件，但全部被跳过（未读取/未分析）；请查看左侧“跳过文件”的跳过原因。`;
    } else {
      emptyText = `已检查 ${stats.checked_lines ?? 0} 行（目标 ${stats.target_lines ?? 0} 行），跳过 ${stats.skipped_files ?? 0} 个文件，未命中当前规则；未命中不代表代码绝对安全。`;
    }
    sideSub.textContent = `0 个发现 · 已检查 ${stats.checked_lines ?? 0} 行`;
  } else {
    sideSub.textContent = `${findings.length} 个发现 · 已检查 ${stats.checked_lines ?? 0}/${stats.target_lines ?? 0} 行`;
  }
  if (!findings.length) {
    list.append(el("div", "wb-empty-findings", emptyText));
    return;
  }
  findings.forEach((finding, index) => {
    list.append(buildFindingCard(finding, index, payload));
  });
}

function stepLabel(step) {
  const labels = {
    rules: "规则引擎",
    planner: "Planner",
    reviewer_batch: "Reviewer 批次",
    tool_call: "工具调用",
    verifier: "Verifier 校验",
    reporter: "Reporter 汇总",
  };
  return labels[String(step || "")] || String(step || "步骤");
}

function stepBadgeClass(status) {
  const key = String(status || "").toLowerCase();
  if (key === "completed" || key === "accepted" || key === "ok" || key === "success") return "badge-ok";
  if (key === "degraded" || key === "partial" || key === "skipped" || key === "cancelled") return "badge-warn";
  if (key === "failed" || key === "error" || key === "dropped") return "badge-danger";
  if (key === "running" || key === "started") return "badge-info";
  return "badge-grey";
}

function timelineEntrySummary(entry) {
  const parts = [];
  const add = (label, value) => {
    if (value === null || value === undefined || value === "" || value === false) return;
    parts.push(`${label}：${value}`);
  };
  if (typeof entry.message === "string" && entry.message) add("说明", entry.message);
  const step = String(entry.step || "");
  if (step === "rules") {
    add("候选", entry.candidate_count);
    add("耗时(ms)", entry.latency_ms);
    add("超出候选上限省略", entry.max_candidates_omitted);
    add("降级", entry.degrade_reason || entry.degraded_reason);
    add("错误", entry.error_code);
  } else if (step === "planner") {
    add("候选", entry.candidate_count);
    if (Array.isArray(entry.groups)) add("分组数", entry.groups.length);
    add("降级", entry.degrade_reason);
    add("错误", entry.error_code);
    add("LLM 调用", entry.llm_calls);
  } else if (step === "reviewer_batch") {
    add("批次", entry.batch_id);
    add("文件", entry.file_path);
    add("尝试", entry.attempt);
    add("候选", entry.candidate_count);
    add("产出", entry.findings_count);
    if (Array.isArray(entry.tool_names) && entry.tool_names.length) add("工具", entry.tool_names.join(","));
    add("LLM 调用", entry.llm_calls);
    if (entry.token_in !== undefined || entry.token_out !== undefined) {
      add("tokens(in/out)", `${entry.token_in ?? 0}/${entry.token_out ?? 0}`);
    }
    add("成本(CNY)", entry.cost_cny !== undefined ? formatMoney(entry.cost_cny) : null);
    add("截断", entry.truncated === true ? "是" : null);
    add("降级/限制", entry.degrade_reason || entry.limit_reason);
    add("错误", entry.error_code || entry.error);
  } else if (step === "tool_call") {
    add("工具", entry.tool);
    add("轮次", entry.round);
    add("允许", entry.allowed);
    add("已执行", entry.executed);
    add("成功", entry.ok);
    add("错误", entry.error_code || entry.error);
  } else if (step === "verifier") {
    add("接受", entry.accepted_count);
    add("丢弃", entry.dropped_count);
    if (Array.isArray(entry.reason_codes)) add("原因代码", entry.reason_codes.join(",") || "无");
    if (entry.reason_counts && typeof entry.reason_counts === "object") {
      const text = Object.entries(entry.reason_counts)
        .map(([key, value]) => `${key}=${value}`)
        .join(",");
      add("原因统计", text);
    }
  } else if (step === "reporter") {
    add("输入发现", entry.input_finding_count);
    add("去重丢弃", entry.dedup_dropped_count);
    add("超上限省略", entry.omitted_by_max_findings);
    add("截断", entry.truncated === true ? "是" : null);
    add("最终发现", entry.final_finding_count);
  } else {
    add("状态", entry.status);
    add("错误", entry.error_code);
    if (Array.isArray(entry.reason_codes)) add("原因代码", entry.reason_codes.join(","));
  }
  return parts.join(" · ");
}

function renderWbTimeline(payload) {
  const label = $("wb-timeline-label");
  const container = $("wb-timeline");
  if (!container) return;
  if (label) label.textContent = timelineModeLabel(payload);
  container.replaceChildren();
  const timeline = Array.isArray(payload.timeline) ? payload.timeline : [];
  if (!timeline.length) {
    container.append(
      el("div", "wb-empty-timeline", payload.mode === "rules_fast" ? "仅规则快扫/未调用 LLM，等待规则与汇总步骤..." : "等待 Agent 步骤记录..."),
    );
    return;
  }
  for (const entry of timeline) {
    if (!entry || typeof entry !== "object") continue;
    const item = el("div", "wb-timeline-item");
    const head = el("div", "wb-timeline-head");
    head.append(makeBadge(stepLabel(entry.step), stepBadgeClass(entry.status)));
    head.append(el("span", "wb-timeline-step", String(entry.step || "")));
    item.append(head);
    const summary = timelineEntrySummary(entry);
    if (summary) item.append(el("div", "wb-timeline-body", summary));
    container.append(item);
  }
}

function renderWbStatusBar(payload) {
  const bar = $("wb-status-bar");
  if (!bar) return;
  const stats = payload.stats || {};
  const budget = payload.budget || {};
  const model = payload.model || {};
  const progress = payload.progress || {};
  const parts = [
    `状态：${scanStatusLabel(payload.status)}`,
    `阶段：${progress.phase || payload.status || "-"}`,
    `当前文件：${progress.current_file || "-"}`,
    `已检查 ${stats.checked_lines ?? 0}/${stats.target_lines ?? 0} 行`,
    `跳过 ${stats.skipped_files ?? 0} 个文件`,
    `确认 ${stats.confirmed ?? 0}`,
    `后端：${backendKindLabel(payload)}`,
    `模型：${model.provider || "-"}/${model.name || "-"}`,
    `LLM：${payload.mode === "rules_fast" ? "未调用（规则快扫）" : payload.llm_called ? (payload.backend_kind === "offline_stub" ? "离线 stub 流程模拟（非真实模型）" : "已调用") : "未调用"}`,
    `预算：成本 ${formatMoney(budget.cost_cny)}${budget.max_cost_cny !== null && budget.max_cost_cny !== undefined ? `/${formatMoney(budget.max_cost_cny)}` : ""} CNY · 调用 ${budget.llm_calls ?? 0}${budget.max_llm_calls !== null && budget.max_llm_calls !== undefined ? `/${budget.max_llm_calls}` : ""}`,
    `耗时：${formatDuration(progress.elapsed_ms ?? payload.elapsed_ms)}`,
  ];
  if (budget.exceeded) parts.push("预算已超出上限（已降级/停止后续调用）");
  if (payload.source_cleaned) parts.push("源码快照已清理");
  bar.textContent = parts.join(" · ");
  const chip = $("task-chip");
  if (chip) {
    chip.textContent = `扫描：${scanStatusLabel(payload.status)}`;
    const status = String(payload.status || "");
    const cls = status === "completed"
      ? "chip-ok"
      : status === "failed"
        ? "chip-danger"
        : status === "degraded" || status === "cancelled"
          ? "chip-warn"
          : "chip-muted";
    chip.className = `chip ${cls}`;
  }
}

function updateCancelButton(payload) {
  const button = $("wb-scan-cancel");
  if (!button) return;
  const status = String((payload && payload.status) || "");
  const active = payload && !TERMINAL_STATUSES.has(status);
  show(button, Boolean(active));
  if (!active) return;
  button.disabled = Boolean(payload.cancel_requested);
  button.textContent = payload.cancel_requested ? "正在取消..." : "取消扫描";
}

async function cancelCurrentScan() {
  const scan = state.wbScan;
  if (!scan || !state.wbScanId) return;
  hideWbError();
  try {
    const result = await apiFetch(
      `/ui/api/scans/${encodeURIComponent(state.wbScanId)}/cancel`,
      { method: "POST" },
    );
    if (result && result.scan_id) {
      applyWorkbenchScan(result);
      if (TERMINAL_STATUSES.has(String(result.status || ""))) {
        toast("扫描已取消");
      } else {
        setWbProgress("已请求取消，正在安全边界停止并清理临时源码快照...");
        toast("已请求取消扫描");
        scheduleWbRefresh(80);
      }
    }
  } catch (error) {
    showWbError(`取消扫描失败：${error.message || "未知错误"}`);
  }
}

async function rescanCurrent() {
  const scan = state.wbScan;
  if (!scan) return;
  hideWbError();
  if (String(scan.source || "").startsWith("ide_")) {
    const ide = await refreshIdeStatus({ silent: true, autoOpen: false });
    if (!ide || !ide.connected) {
      showWbError("IDE 扩展未连接，无法基于当前缓冲区重新扫描；请先重新连接扩展或改用本地/GitHub 扫描。");
      return;
    }
    const target = scan.target_scope === "selection" || scan.scope === "selection" ? "selection" : "current_file";
    let options = null;
    if (state.wbLastRequest && state.wbLastRequest.kind === "ide" && state.wbLastRequest.options) {
      options = state.wbLastRequest.options;
    } else {
      try {
        options = buildWbOptions();
      } catch (error) {
        showWbError(error.message);
        return;
      }
    }
    await requestIdeScan(target, options);
    return;
  }
  if (
    state.wbLastRequest &&
    (state.wbLastRequest.kind === "local" || state.wbLastRequest.kind === "github") &&
    state.wbLastRequest.payload &&
    state.wbLastRequest.payload.source === scan.source
  ) {
    await submitCreateScan(state.wbLastRequest.payload, state.wbLastRequest);
    return;
  }
  showWbError("该扫描缺少原始请求参数（可能是外部创建或恢复的记录）；请在对应来源表单重新提交扫描。");
}

async function jumpToIde(finding) {
  const fallback = findingLocation(finding);
  try {
    const result = await apiFetch("/ui/api/ide/jump", {
      method: "POST",
      body: JSON.stringify({
        file_path: finding.file_path,
        line_start: Number(finding.line_start) || 1,
        line_end: Number(finding.line_end) || Number(finding.line_start) || 1,
        scan_id: state.wbScanId || undefined,
      }),
    });
    toast((result && result.message) || "已在 IDE 中定位");
  } catch (error) {
    const copyValue = (error.details && error.details.copy_text) || fallback;
    const copied = await copyText(copyValue);
    toast(
      copied
        ? `IDE 定位不可用，已复制 ${copyValue}（${error.message || "未知错误"}）`
        : `IDE 定位不可用，请手动复制 ${copyValue}（${error.message || "未知错误"}）`,
    );
  }
}

async function focusFindingLocation(index) {
  const findings = getFindings();
  const finding = findings[index];
  if (!finding) return;
  if (finding.file_path && finding.file_path !== state.wbSelectedFile) {
    await selectWbFile(finding.file_path);
  }
  await focusCodeLine(Number(finding.line_start) || 1);
}

async function focusCodeLine(line) {
  if (!Number.isInteger(line) || line < 1) return;
  if (!state.wbScan || !state.wbScan.source_available) return;
  const c = state.wbCode;
  let guard = 0;
  while (
    state.wbCode.filePath === state.wbSelectedFile &&
    c.supported &&
    c.loadedEnd < line &&
    c.hasMore &&
    guard < 6
  ) {
    guard += 1;
    const ok = await loadNextChunk();
    if (!ok) break;
  }
  const viewer = $("wb-code-viewer");
  if (!viewer) return;
  const target = viewer.querySelector(`.code-line[data-line="${line}"]`);
  if (!target) return;
  for (const node of viewer.querySelectorAll(".code-line.is-focused")) {
    node.classList.remove("is-focused");
  }
  target.classList.add("is-focused");
  target.scrollIntoView({ block: "center", behavior: "smooth" });
}

async function exportWbReport(format) {
  const scan = state.wbScan;
  if (!scan || !scan.report_id) {
    showWbError("当前扫描尚未生成可导出的报告。");
    return;
  }
  const ext = format === "md" ? "md" : "json";
  try {
    await apiDownload(
      `/ui/api/reviews/${encodeURIComponent(scan.report_id)}/export?format=${ext}`,
      `repoguard-${scan.report_id}.${ext}`,
    );
    toast("报告已导出");
  } catch (error) {
    showWbError(`导出失败：${error.message || "未知错误"}`);
  }
}

async function loadFeedbackStats() {
  const node = $("wb-feedback-summary");
  if (!node) return;
  try {
    const data = await apiFetch("/ui/api/feedback/stats");
    const rules = Array.isArray(data.rules) ? data.rules : [];
    let accepted = 0;
    let falsePositive = 0;
    let ignored = 0;
    for (const item of rules) {
      accepted += Number(item.accepted || 0);
      falsePositive += Number(item.false_positive || 0);
      ignored += Number(item.ignored || 0);
    }
    node.textContent = `反馈统计：共 ${data.total_feedback ?? 0} 条（接受 ${accepted}，误报 ${falsePositive}，忽略 ${ignored}），未映射 ${data.unmapped_feedback ?? 0}；仅统计展示，不会自动修改规则（auto_rule_changes=${data.auto_rule_changes === false ? "false" : "未知"}）。`;
  } catch (error) {
    if (error && error.status === 503) {
      node.textContent = "反馈统计：需要 SQLite 持久化存储（当前为内存模式，暂不可记录反馈）。";
    } else {
      node.textContent = `反馈统计暂不可用：${error.message || "未知错误"}`;
    }
  }
}

function bindWorkbenchEvents() {
  for (const button of document.querySelectorAll("[data-wb-source]")) {
    button.addEventListener("click", () => setWbSource(button.dataset.wbSource));
  }
  const form = $("unified-scan-form");
  if (form) form.addEventListener("submit", submitUnifiedScan);
  if ($("wb-rules-select-all")) {
    $("wb-rules-select-all").addEventListener("click", () => setWbRulesAll(true));
  }
  if ($("wb-rules-select-none")) {
    $("wb-rules-select-none").addEventListener("click", () => setWbRulesAll(false));
  }
  if ($("wb-mode")) $("wb-mode").addEventListener("change", updateWbLiveWarning);
  if ($("wb-agent-backend")) $("wb-agent-backend").addEventListener("change", updateWbLiveWarning);
  if ($("wb-ide-refresh")) {
    $("wb-ide-refresh").addEventListener("click", async () => {
      const ide = await refreshIdeStatus();
      if (ide && ide.connected) toast("IDE 已连接");
      else if (ide) toast("IDE 未连接");
    });
  }
  if ($("wb-ide-scan-current")) {
    $("wb-ide-scan-current").addEventListener("click", () => requestIdeScan("current_file"));
  }
  if ($("wb-ide-scan-selection")) {
    $("wb-ide-scan-selection").addEventListener("click", () => requestIdeScan("selection"));
  }
  if ($("wb-github-inspect-btn")) {
    $("wb-github-inspect-btn").addEventListener("click", inspectGithubRepo);
  }
  if ($("wb-scan-cancel")) $("wb-scan-cancel").addEventListener("click", cancelCurrentScan);
  if ($("wb-rescan-btn")) $("wb-rescan-btn").addEventListener("click", rescanCurrent);
  if ($("wb-load-more")) {
    $("wb-load-more").addEventListener("click", async () => {
      await loadNextChunk();
    });
  }
  if ($("wb-export-json")) $("wb-export-json").addEventListener("click", () => exportWbReport("json"));
  if ($("wb-export-md")) $("wb-export-md").addEventListener("click", () => exportWbReport("md"));
  if ($("wb-code-viewer")) $("wb-code-viewer").addEventListener("click", onCodeViewerClick);
  window.addEventListener("beforeunload", () => {
    stopWorkbenchStreams();
    if (state.idePollTimer) window.clearInterval(state.idePollTimer);
  });
}

function bindEvents() {
  for (const button of document.querySelectorAll(".nav-item")) {
    button.addEventListener("click", () => setView(button.dataset.view));
  }
  for (const button of document.querySelectorAll("[data-goto]")) {
    button.addEventListener("click", () => setView(button.dataset.goto));
  }
  $("refresh-status-btn").addEventListener("click", async () => {
    await fetchStatus();
    toast("状态已刷新");
  });
  $("refresh-logs-btn").addEventListener("click", loadLogs);

  for (const button of document.querySelectorAll("[data-scan-mode]")) {
    button.addEventListener("click", () => setScanMode(button.dataset.scanMode));
  }
  $("diff-file").addEventListener("change", onDiffFileChange);
  $("rules-select-all").addEventListener("click", () => {
    for (const input of document.querySelectorAll('#rules-list input[name="rules"]')) input.checked = true;
  });
  $("rules-select-none").addEventListener("click", () => {
    for (const input of document.querySelectorAll('#rules-list input[name="rules"]')) input.checked = false;
  });
  $("scan-form").addEventListener("submit", onSubmitScan);

  $("history-refresh-btn").addEventListener("click", () => {
    state.historyOffset = 0;
    loadHistory();
  });
  $("history-repo-filter").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      state.historyOffset = 0;
      loadHistory();
    }
  });
  $("history-status-filter").addEventListener("change", () => {
    state.historyOffset = 0;
    loadHistory();
  });
  $("history-prev").addEventListener("click", () => {
    state.historyOffset = Math.max(0, state.historyOffset - state.historyLimit);
    loadHistory();
  });
  $("history-next").addEventListener("click", () => {
    if (state.historyOffset + state.historyLimit < state.historyTotal) {
      state.historyOffset += state.historyLimit;
      loadHistory();
    }
  });

  $("report-back-btn").addEventListener("click", () => {
    const target = ["dashboard", "scan", "history"].includes(state.previousView) ? state.previousView : "history";
    setView(target);
  });
  $("export-json-btn").addEventListener("click", () => exportReport("json"));
  $("export-md-btn").addEventListener("click", () => exportReport("md"));
}

function init() {
  bindEvents();
  bindWorkbenchEvents();
  setScanMode("diff");
  setWbSource("ide");
  fetchStatus();
  loadLogs();
  refreshIdeStatus({ silent: true, autoOpen: false });
  startIdePolling();
  loadFeedbackStats();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
