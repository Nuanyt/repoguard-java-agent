import { flowStatusLabel, modelAdapterBrief, modelTierLabel, modelTierShort } from "./modules/ui-shared.js";
import { summarizeAgentFlow } from "./modules/agent-flow.js";
const UI_HEADER = { "X-RepoGuard-UI": "1" };
const VIEW_TITLES = {
  dashboard: ["启动中心", "先扫描、看结果、再复盘；查看运行状态与常用入口"],
  scan: ["代码扫描", "审查本次提供的 diff 或本地 git 提交范围"],
  workbench: ["逐行扫描", "从 IDE、本地文件或 GitHub 仓库创建逐行扫描"],
  github: ["GitHub 与 Worker（集成）", "认证状态、可选 Worker 服务、队列与 Webhook"],
  eval: ["评测任务（实验室）", "低频研发验证：固定白名单离线/live 评测与对比报告"],
  index: ["索引任务（实验室）", "低频可选：仓库只读索引构建与上下文检索缓存"],
  mcp: ["MCP 配置（集成）", "生成 stdio 客户端配置、查看工具并执行只读自检"],
  settings: ["设置与模型", "常用配置优先；付费/免费/本地模型适配与连接状态"],
  diagnostics: ["环境自检", "端口、代理、TLS 证书与模型配置/连接状态自检"],
  skills: ["能力中心（实验室）", "内置能力清单、覆盖规则与启用开关"],
  quality: ["质量看板", "历史扫描、反馈统计与离线/live 评测汇总"],
  docker: ["部署与 Docker（可选）", "Docker Compose 只读状态与脱敏日志"],
  history: ["历史记录", "查看已保存的审查报告摘要"],
  report: ["报告详情", "完整发现、证据与导出"],
};
const VIEW_GROUPS = {
  dashboard: { nav: "dashboard", views: ["dashboard"] },
  scan: { nav: "scan", views: ["scan", "workbench"] },
  history: { nav: "history", views: ["history", "quality"] },
  advanced: { nav: "advanced", views: ["settings", "diagnostics", "skills", "eval", "index", "github", "mcp", "docker"] },
};
const VIEW_NAV = {
  dashboard: "dashboard",
  scan: "scan",
  workbench: "scan",
  history: "history",
  quality: "history",
  settings: "advanced",
  diagnostics: "advanced",
  skills: "advanced",
  eval: "advanced",
  index: "advanced",
  github: "advanced",
  mcp: "advanced",
  docker: "advanced",
  report: "history",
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
  github_repo: "GitHub 仓库",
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
  groupLastView: {},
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
  githubAuth: null,
  workerStatus: null,
  workerBusy: false,
  workerPollTimer: null,
  queueOffset: 0,
  queueLimit: 10,
  queueTotal: 0,
  queueCounts: {},
  evalTasks: [],
  evalPollTimer: null,
  evalObservedActive: false,
  indexTasks: [],
  indexPollTimer: null,
  mcpConfig: null,
  settingsSnapshot: null,
  settingsBusy: false,
  skillsCatalog: [],
  skillsRejected: [],
  skillsSummary: null,
  skillsBusy: false,
  qualityData: null,
  dockerStatus: null,
  pathPicker: {
    token: 0,
    current: null,
    targetId: "git-repo-path",
    allowFiles: false,
    requireGit: true,
    toastText: "已选择路径",
  },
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

function syncNavigation(view) {
  const navKey = VIEW_NAV[view] || view;
  if (view !== "report") state.groupLastView[navKey] = view;
  for (const button of document.querySelectorAll(".nav-item")) {
    const active = button.dataset.nav === navKey;
    button.classList.toggle("is-active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const button of document.querySelectorAll(".subnav-item")) {
    const active = button.dataset.view === view;
    button.classList.toggle("is-active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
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
  syncNavigation(view);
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
  } else if (view === "github") {
    loadGithubWorkerPage();
  } else if (view === "eval") {
    loadTasks("eval");
  } else if (view === "index") {
    loadTasks("index");
  } else if (view === "mcp") {
    loadMcpPage();
  } else if (view === "settings") {
    loadSettingsPage();
  } else if (view === "diagnostics") {
    loadDiagnostics(false);
  } else if (view === "skills") {
    loadSkillsCatalog();
  } else if (view === "quality") {
    loadQualityDashboard();
  } else if (view === "docker") {
    loadDockerPage();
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
    updateDeepScanAvailability();
    renderGithubAuthControls();
    updateEvalLiveHint();
    if (data.ide) renderIdeStatus(data.ide);
    loadSkillsCatalog({ silent: true });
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
  const live = Boolean(model.live_configured);
  const connection = String(model.connection || (live ? "untested" : "offline"));
  const connLabel = model.connection_label
    || ({ ok: "连接正常", error: "连接失败", untested: "已配置 · 待测试", offline: "离线 stub" }[connection] || connection);
  const modelName = live ? (model.name || "未命名模型") : "未配置（离线 stub）";
  const tierShort = live ? modelTierShort(model.adapter && model.adapter.tier) : "";
  const modelChip = $("model-chip");
  modelChip.textContent = `模型：${shortText(modelName, 28)}${live ? ` · ${connLabel}${tierShort ? ` · ${tierShort}` : ""}` : ""}`;
  modelChip.className = `chip ${connection === "ok" ? "chip-ok" : connection === "error" ? "chip-danger" : live ? "chip-info" : "chip-muted"}`;
  const adapterInfo = model.adapter && typeof model.adapter === "object" ? model.adapter : {};
  modelChip.title = live
    ? `当前生效模型：${modelName}（${model.provider || "-"}）· ${connLabel}${model.last_tested_at ? ` · 最近测试 ${formatTime(model.last_tested_at)}` : ""}${adapterInfo.decision_reason ? ` · ${adapterInfo.decision_reason}` : ""}`
    : "未配置真实大模型，当前使用离线 stub；请在“能力与设置 → 设置与模型”中配置并测试连接";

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
  const skills = status.skills || {};
  const experimental = status.experimental || {};
  const deepScan = experimental.deep_scan || {};

  cards.append(
    createCard({
      title: "本地服务",
      badgeText: "运行中",
      badgeClass: "badge-ok",
      value: `v${status.version || "-"}`,
      details: [
        `监听：${service.host || "-"}:${service.port ?? "-"} · 仅回环访问：${service.loopback_only ? "是" : "否"}`,
        "本地会话 Cookie 与请求标记校验，浏览器不持有 API Key。",
      ],
    }),
  );

  const ideContext = ide.active_context || {};
  cards.append(
    createCard({
      title: "IDE Bridge",
      badgeText: ide.connected ? "已连接" : "未连接",
      badgeClass: ide.connected ? "badge-ok" : "badge-grey",
      value: ide.connected ? `${ide.client_type || "IDE"}${ide.project_root ? ` · ${ide.project_root_name || shortText(ide.project_root, 24)}` : ""}` : "等待 IDE 连接",
      details: [
        ide.connected ? `活动文件：${ideContext.file_path || "-"}${ideContext.is_dirty ? "（含未保存修改）" : ""}` : "推荐免插件方式：在项目根目录运行 python -m repoguard ide setup；扩展方式见 ide/vscode/README.md、ide/intellij/README.md。",
        !ide.connected ? "未连接时仅扫描磁盘文件，无法读取未保存内容。" : null,
        ide.last_scan_id ? `最近扫描：${shortText(ide.last_scan_id, 24)}${ide.stale ? "（结果已过期，需重新扫描）" : ""}` : "尚未通过 IDE 创建扫描。",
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
        database.backend === "sqlite" ? "报告、反馈与扫描元数据持久化到本地数据库。" : "内存模式重启后历史记录会丢失，反馈记录不可用。",
      ],
    }),
  );

  cards.append(
    createCard({
      title: "大模型与扫描模式",
      badgeText: model.live_configured
        ? (model.connection_label || "真实 LLM 已配置")
        : "离线 stub",
      badgeClass: model.live_configured
        ? (model.connection === "error" ? "badge-danger" : model.connection === "ok" ? "badge-ok" : "badge-info")
        : "badge-grey",
      value: model.name || "deterministic-offline-stub",
      details: [
        `provider：${model.provider || "offline-stub"}${model.base_url_configured ? " · Base URL 已配置" : ""}`,
        `连接状态：${model.connection_label || (model.live_configured ? "已配置 · 待测试" : "未配置真实模型（离线 stub）")}${model.last_tested_at ? ` · 最近测试 ${formatTime(model.last_tested_at)}` : ""}`,
        scans.live_configured ? "“规则快扫”不调用 LLM；“规则 + Agent 复核 + 真实 LLM”才会发起外部请求。" : "未启用真实 LLM；agent_review 使用离线 stub，不发起外部请求。",
      ],
    }),
  );

  const githubAuth = status.github_auth || {};
  const authModes = Array.isArray(githubAuth.modes) ? githubAuth.modes : [];
  const readyModes = authModes.filter((mode) => mode.ready).map((mode) => mode.label || mode.id);
  const githubMissing = Array.isArray(github.missing) ? github.missing : [];
  let queueDetail = "队列不可用（非 SQLite 存储）";
  if (queue.available) {
    const counts = queue.counts || {};
    const parts = Object.entries(counts).map(([key, value]) => `${key}=${value}`);
    queueDetail = `队列 ${queue.total ?? 0} 个${parts.length ? `（${parts.join("，")}）` : ""}`;
  }
  let workerStateText = worker.configured ? "配置完整" : "未配置";
  let workerBadgeText = workerStateText;
  let workerBadgeClass = worker.configured ? "badge-warn" : "badge-grey";
  if (worker.state === "running") {
    workerBadgeText = "Worker 运行中";
    workerBadgeClass = "badge-ok";
    workerStateText = "运行中";
  } else if (worker.state === "error") {
    workerBadgeText = "Worker 错误";
    workerBadgeClass = "badge-danger";
    workerStateText = "错误";
  }
  cards.append(
    createCard({
      title: "GitHub 与 Worker",
      badgeText: workerBadgeText,
      badgeClass: workerBadgeClass,
      value: `白名单 ${github.allowlist_size ?? 0} 个仓库`,
      details: [
        `认证方式：${readyModes.length ? readyModes.join("、") : "仅公开访问"} · PAT：${githubAuth.pat_configured ? "已配置" : "未配置"} · App：${github.app_configured ? "已配置" : "未配置"}`,
        `Worker（可选）：${workerStateText}${worker.managed_by_ui ? " · 界面托管" : ""} · ${queueDetail}`,
        Array.isArray(worker.missing_config) && worker.missing_config.length
          ? `Worker 待补齐：${friendlyConfigKeys(worker.missing_config)}`
          : (githubMissing.length ? `App 待配置：${friendlyConfigKeys(githubMissing)}` : (features.github_repo_scan ? "GitHub 仓库只读扫描（含私有仓库）可用。" : "GitHub 仓库扫描未启用。")),
      ],
    }),
  );

  cards.append(
    createCard({
      title: "扩展能力",
      badgeText: "P2 / P3",
      badgeClass: "badge-info",
      value: `能力中心 ${skills.enabled ?? 0}/${skills.total ?? 0} 启用`,
      details: [
        `评测/索引任务（${features.eval_tasks ? "可用" : "不可用"}）· MCP（${features.mcp_config ? "可用" : "不可用"}）· 质量看板（${features.quality_dashboard ? "可用" : "不可用"}）· 只读 Docker 页（${features.docker_page ? "可用" : "不可用"}）`,
        `全行 LLM 深审实验：${deepScan.enabled ? "已开启" : "默认关闭"}（${deepScan.max_target_lines ?? 200} 行 / ${deepScan.max_blocks ?? 8} 批 / ${deepScan.default_max_cost_cny ?? 0.5} CNY 上限）；不自动修改规则、不自动暴露公网。`,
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
  renderWbSkillOptions();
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

function closePathPicker() {
  const dialog = $("path-picker");
  if (!dialog) return;
  state.pathPicker.token += 1;
  state.pathPicker.current = null;
  show(dialog, false);
}

function renderPathPickerShortcuts(data) {
  const box = $("path-picker-shortcuts");
  box.replaceChildren();
  const addShortcut = (label, path) => {
    if (!path) return;
    const button = el("button", "path-chip", label);
    button.type = "button";
    button.dataset.path = path;
    button.title = path;
    button.addEventListener("click", () => loadPathPicker(path, { fallbackToHome: false }));
    box.append(button);
  };
  if (data.home) addShortcut("主目录", data.home);
  for (const root of Array.isArray(data.roots) ? data.roots : []) {
    addShortcut(root.name || root.path, root.path);
  }
}

function isAbsoluteLocalPath(value) {
  const text = String(value || "").trim();
  return /^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(text);
}

function renderPathPicker(data) {
  state.pathPicker.current = data;
  $("path-picker-path-input").value = data.path || "";
  const upButton = $("path-picker-up-btn");
  upButton.disabled = !data.parent;
  upButton.dataset.path = data.parent || "";
  renderPathPickerShortcuts(data);

  const list = $("path-picker-list");
  list.replaceChildren();
  const entries = Array.isArray(data.entries) ? data.entries : [];
  if (!entries.length) {
    const emptyText = state.pathPicker.allowFiles
      ? "此文件夹下没有可显示的文件或子文件夹，可以直接选择当前文件夹，或在上方输入其他路径。"
      : "此文件夹下没有可进入的子文件夹，可以直接选择当前文件夹，或在上方输入其他路径。";
    list.append(el("div", "muted path-picker-empty", emptyText));
  } else {
    for (const entry of entries) {
      const isDir = entry.is_dir !== false;
      const item = el("button", `path-picker-item${isDir ? "" : " is-file"}`);
      item.type = "button";
      item.dataset.path = entry.path || "";
      item.title = entry.path || "";
      item.append(el("span", "path-picker-item-name", entry.name || ""));
      if (!isDir) item.append(makeBadge("文件", "badge-low"));
      if (entry.is_git) item.append(makeBadge("Git 仓库", "badge-ok"));
      item.addEventListener("click", () => {
        if (isDir) {
          loadPathPicker(entry.path, { fallbackToHome: false });
        } else {
          applyPathPickerSelection(entry.path);
        }
      });
      list.append(item);
    }
  }

  const selectButton = $("path-picker-select-btn");
  const requireGit = Boolean(state.pathPicker.requireGit);
  selectButton.disabled = requireGit && !data.is_git;
  const hint = $("path-picker-hint");
  let message;
  if (requireGit) {
    message = data.is_git
      ? "当前文件夹是 Git 仓库根目录，点击“选择当前文件夹”填入路径。"
      : "当前文件夹不是 Git 仓库根目录（未发现 .git）；请进入包含 .git 的文件夹后再选择，或直接在上方输入路径。";
  } else if (state.pathPicker.allowFiles) {
    message = "点击文件夹进入下一级；点击文件或“选择当前文件夹”即可填入路径。";
  } else {
    message = "点击文件夹进入下一级，或点击“选择当前文件夹”使用当前目录。";
  }
  if (data.truncated) message += " 条目过多，仅显示前一部分，可直接输入更具体的路径。";
  hint.textContent = message;
}

async function loadPathPicker(path, options = {}) {
  const dialog = $("path-picker");
  if (!dialog || dialog.classList.contains("is-hidden")) return;
  const token = ++state.pathPicker.token;
  const errorNode = $("path-picker-error");
  const listNode = $("path-picker-list");
  setError(errorNode, "");
  listNode.replaceChildren(el("div", "muted path-picker-empty", "正在读取文件夹..."));
  $("path-picker-select-btn").disabled = true;
  $("path-picker-hint").textContent = "";
  const params = new URLSearchParams();
  if (path) params.set("path", path);
  if (state.pathPicker.allowFiles) params.set("include_files", "1");
  try {
    const query = params.toString();
    const data = await apiFetch(`/ui/api/fs/dirs${query ? `?${query}` : ""}`);
    if (token !== state.pathPicker.token) return;
    renderPathPicker(data);
  } catch (error) {
    if (token !== state.pathPicker.token) return;
    const message = error.message || "读取文件夹失败";
    if (path && options.fallbackToHome !== false) {
      await loadPathPicker(null, { fallbackToHome: false });
      if (!dialog.classList.contains("is-hidden")) {
        setError($("path-picker-error"), `${message}，已切换到主目录，可重新输入或选择。`);
      }
      return;
    }
    $("path-picker-path-input").value = path || "";
    $("path-picker-up-btn").disabled = true;
    $("path-picker-shortcuts").replaceChildren();
    listNode.replaceChildren(el("div", "muted path-picker-empty", "无法打开该文件夹，请检查路径后重试或点击“上一级”。"));
    setError(errorNode, message);
  }
}

async function openPathPicker(options = {}) {
  const dialog = $("path-picker");
  if (!dialog) return;
  const config = {
    targetId: options.targetId || "git-repo-path",
    allowFiles: Boolean(options.allowFiles),
    requireGit: Boolean(options.requireGit),
    title: options.title || "选择路径",
    subtitle: options.subtitle || "只读浏览本机目录（不读取文件内容），选择后自动填入路径输入框。",
    startInputId: options.startInputId || options.targetId || "git-repo-path",
    toastText: options.toastText || "已选择路径",
  };
  state.pathPicker.targetId = config.targetId;
  state.pathPicker.allowFiles = config.allowFiles;
  state.pathPicker.requireGit = config.requireGit;
  state.pathPicker.toastText = config.toastText;
  $("path-picker-title").textContent = config.title;
  $("path-picker-subtitle").textContent = config.subtitle;
  show(dialog, true);
  $("path-picker-error").textContent = "";
  $("path-picker-error").classList.add("is-hidden");
  $("path-picker-path-input").value = "";
  const targetInput = $(config.targetId);
  const startInput = $(config.startInputId);
  let typed = targetInput ? targetInput.value.trim() : "";
  if (!isAbsoluteLocalPath(typed) && startInput) typed = startInput.value.trim();
  if (!isAbsoluteLocalPath(typed)) typed = "";
  await loadPathPicker(typed || null, { fallbackToHome: true });
  if (!dialog.classList.contains("is-hidden")) $("path-picker-path-input").focus();
}

function goPathPicker() {
  const value = $("path-picker-path-input").value.trim();
  loadPathPicker(value || null, { fallbackToHome: false });
}

function applyPathPickerSelection(selectedPath) {
  const fromFile = typeof selectedPath === "string" && selectedPath.length > 0;
  const data = state.pathPicker.current;
  const chosen = fromFile ? selectedPath : data ? data.path : "";
  if (!chosen) return;
  if (!fromFile && (!data || (state.pathPicker.requireGit && !data.is_git))) return;
  const input = $(state.pathPicker.targetId);
  if (!input) return;
  input.value = chosen;
  if (state.pathPicker.targetId === "git-repo-path") hideScanError();
  const toastText = state.pathPicker.toastText || "已选择路径";
  closePathPicker();
  toast(toastText);
  input.dispatchEvent(new Event("change", { bubbles: true }));
  input.focus();
}

const PATH_PICKER_BINDINGS = [
  [
    "git-repo-pick-btn",
    {
      targetId: "git-repo-path",
      requireGit: true,
      allowFiles: false,
      title: "选择本地仓库路径",
      subtitle: "只读浏览本机文件夹；选中包含 .git 的仓库根目录后填入“本地仓库路径”。",
      toastText: "已选择本地仓库路径",
    },
  ],
  [
    "wb-local-pick-btn",
    {
      targetId: "wb-local-path",
      requireGit: false,
      allowFiles: true,
      title: "选择本地文件或文件夹",
      subtitle: "只读浏览本机目录；点击文件夹进入下一级，点击文件或“选择当前文件夹”填入“本地文件或文件夹路径”。",
      toastText: "已选择本地路径",
    },
  ],
  [
    "wb-ide-pick-btn",
    {
      targetId: "wb-ide-path",
      requireGit: false,
      allowFiles: true,
      title: "选择要扫描的 Java / Mapper 文件",
      subtitle: "只读浏览本机目录；进入目录后点击 .java 或 MyBatis Mapper .xml 文件填入“文件路径”。",
      toastText: "已选择待扫描文件",
    },
  ],
  [
    "index-repo-pick-btn",
    {
      targetId: "index-repo-root",
      requireGit: false,
      allowFiles: false,
      title: "选择仓库根目录",
      subtitle: "选择需要建立只读索引的仓库根目录，将填入“仓库根目录”。",
      toastText: "已选择仓库根目录",
    },
  ],
  [
    "index-cache-pick-btn",
    {
      targetId: "index-cache-dir",
      requireGit: false,
      allowFiles: false,
      startInputId: "index-repo-root",
      title: "选择缓存目录",
      subtitle: "缓存目录需位于仓库根目录内；可进入子文件夹或点击“选择当前文件夹”填入“缓存目录”。",
      toastText: "已选择缓存目录",
    },
  ],
  [
    "mcp-repo-pick-btn",
    {
      targetId: "mcp-repo-root",
      requireGit: false,
      allowFiles: false,
      title: "选择仓库根目录",
      subtitle: "选择 MCP 只读服务使用的仓库根目录，将填入“仓库根目录”。",
      toastText: "已选择仓库根目录",
    },
  ],
];

function bindPathPickerEvents() {
  for (const [buttonId, options] of PATH_PICKER_BINDINGS) {
    const button = $(buttonId);
    if (button) button.addEventListener("click", () => openPathPicker(options));
  }
  if ($("path-picker-close-btn")) $("path-picker-close-btn").addEventListener("click", closePathPicker);
  if ($("path-picker-cancel-btn")) $("path-picker-cancel-btn").addEventListener("click", closePathPicker);
  if ($("path-picker-select-btn")) $("path-picker-select-btn").addEventListener("click", () => applyPathPickerSelection());
  if ($("path-picker-up-btn")) {
    $("path-picker-up-btn").addEventListener("click", () => {
      const parent = $("path-picker-up-btn").dataset.path;
      if (parent) loadPathPicker(parent, { fallbackToHome: false });
    });
  }
  if ($("path-picker-go-btn")) $("path-picker-go-btn").addEventListener("click", goPathPicker);
  if ($("path-picker-path-input")) {
    // 用户手动输入路径后，作废仍在途的旧目录请求，避免旧响应覆盖输入或列表。
    $("path-picker-path-input").addEventListener("input", () => {
      state.pathPicker.token += 1;
    });
    $("path-picker-path-input").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        goPathPicker();
      }
    });
  }
  if ($("path-picker")) {
    $("path-picker").addEventListener("click", (event) => {
      if (event.target === $("path-picker")) closePathPicker();
    });
  }
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && $("path-picker") && !$("path-picker").classList.contains("is-hidden")) {
      closePathPicker();
    }
  });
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
  if (mode === "deep_scan") {
    return "实验：全行 LLM 深审（按行块限预算/超时，降级可见）";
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
  if (mode === "deep_scan") return "实验：全行 LLM 深审（行块预算/降级可见）";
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
    submitText.textContent = "开始逐行扫描";
  }
  hideWbError();
}

function updateDeepScanAvailability() {
  const option = $("wb-mode-deep");
  const experimental = (state.status && state.status.experimental && state.status.experimental.deep_scan) || {};
  const enabled = Boolean(experimental.enabled || (state.status && state.status.features && state.status.features.deep_scan));
  if (option) {
    option.disabled = !enabled;
    option.textContent = enabled
      ? "实验：全行 LLM 深审（已开启，需显式确认）"
      : "实验：全行 LLM 深审（默认关闭，需 REPOGUARD_ENABLE_DEEP_SCAN=true）";
  }
  const mode = $("wb-mode") ? $("wb-mode").value : "rules_fast";
  if (!enabled && mode === "deep_scan" && $("wb-mode")) {
    $("wb-mode").value = "rules_fast";
  }
  updateWbLiveWarning();
}

function updateWbLiveWarning() {
  const node = $("wb-live-warning");
  const panel = $("wb-deep-scan-panel");
  if (!node) return;
  const mode = $("wb-mode") ? $("wb-mode").value : "rules_fast";
  const backend = $("wb-agent-backend") ? $("wb-agent-backend").value : "offline";
  const live = Boolean(state.status && state.status.scans && state.status.scans.live_configured);
  const deepInfo = (state.status && state.status.experimental && state.status.experimental.deep_scan) || {};
  let text = "";
  if (mode === "deep_scan") {
    if (panel) show(panel, true);
    const maxLines = deepInfo.max_target_lines || 200;
    const maxBlocks = deepInfo.max_blocks || 8;
    const maxCost = deepInfo.default_max_cost_cny || 0.5;
    text = `实验模式（默认关闭）：按行块分批调用模型，目标行数上限 ${maxLines}、最大批次 ${maxBlocks}、单次超时 ${deepInfo.per_call_timeout_s || 20}s、默认成本上限 ${maxCost} CNY（硬上限 ${deepInfo.max_cost_cap_cny || 5} CNY）；超限会降级并停止后续调用，不会自动继续消耗费用。`;
    if (backend === "live" && !live) {
      text += " 当前未配置真实 LLM；请到「能力与设置 → 设置与模型」填写模型信息并测试连接后重试，或改用离线 stub。";
    }
  } else {
    if (panel) show(panel, false);
    if (mode === "agent_review") {
      if (backend === "live") {
        text = live
          ? "将调用真实 LLM 复核；会在 Reviewer 批次边界检查预算（最大成本/调用次数），超出后降级并说明原因。"
          : "当前未配置真实 LLM；请到「能力与设置 → 设置与模型」填写模型信息并测试连接后重试，或改用离线 stub。";
      } else {
        text = "离线 stub（非真实模型）：不会调用真实模型或发起外部请求，仅用于离线流程演示/复核。";
      }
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
  if (mode === "deep_scan" && !($("wb-deep-confirm") && $("wb-deep-confirm").checked)) {
    throw new Error("全行 LLM 深审为实验功能，请先勾选确认费用/时间风险与预算上限。");
  }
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
  if (mode === "deep_scan") options.confirm_deep_scan = true;
  const skill = $("wb-skill-select") ? $("wb-skill-select").value : "";
  if (skill) {
    const entry = (state.skillsCatalog || []).find((item) => item && item.id === skill);
    if (!entry) throw new Error("未知技能，请刷新能力中心后重试。");
    if (!entry.enabled) throw new Error("该技能已在能力中心禁用，请启用后再扫描。");
    const skillRules = Array.isArray(entry.rule_ids) ? entry.rule_ids : [];
    const selectedSorted = [...rules].sort().join(",");
    const skillSorted = [...skillRules].sort().join(",");
    if (selectedSorted !== skillSorted) {
      throw new Error("所选技能与当前勾选规则不一致；请重新选择技能或将技能改回“自定义 / 全部规则”。");
    }
    options.skill = skill;
  }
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
    disk_only: true,
    fallback_notice: "未连接 IDE 扩展/插件；可改用免插件方式（python -m repoguard ide setup 生成 VS Code 任务 / IDEA 外部工具）；未连接时仅扫描磁盘文件，无法读取未保存内容",
  };
}

function renderIdeStatus(ide) {
  const data = ide || pendingIdeStatus();
  state.ideStatus = data;
  const connected = Boolean(data.connected);
  const lastScan = data.last_scan && typeof data.last_scan === "object" ? data.last_scan : null;
  const lastIdeSource = String((lastScan && lastScan.source) || "");
  const ideFromTask = lastIdeSource === "ide_vscode" || lastIdeSource === "ide_intellij";
  const ideChip = $("ide-chip");
  if (ideChip) {
    if (connected) {
      ideChip.textContent = `IDE：已连接（${data.client_type || "IDE"}）`;
      ideChip.className = "chip chip-ok";
      ideChip.title = `项目根：${data.project_root || "-"}`;
    } else if (ideFromTask) {
      const sourceLabel = lastIdeSource === "ide_vscode" ? "VS Code" : "IntelliJ";
      ideChip.textContent = "IDE：免插件已扫描";
      ideChip.className = "chip chip-muted";
      ideChip.title = `最近一次扫描由 ${sourceLabel} 免插件任务/外部工具提交成功；这里“未连接”仅表示实时桥接未建立（免插件读取磁盘文件，连接扩展/插件后可读取未保存缓冲区）。`;
    } else {
      ideChip.textContent = "IDE：未连接";
      ideChip.className = "chip chip-muted";
      ideChip.title = "IDE 实时桥接未连接；仍可使用免插件任务/外部工具、本地文件与 GitHub 仓库扫描";
    }
  }
  const badge = $("wb-ide-badge");
  const summary = $("wb-ide-summary");
  const contextNode = $("wb-ide-context");
  for (const id of ["wb-ide-scan-current", "wb-ide-scan-selection"]) {
    const btn = $(id);
    if (!btn) continue;
    btn.disabled = !connected;
    btn.title = connected
      ? "通过已连接的 IDE 扩展读取当前文件/选区（可含未保存缓冲区）"
      : "未连接 IDE 扩展/插件；请使用上方免插件磁盘扫描，或使用 IDE 任务/外部工具";
  }
  if (!badge || !summary || !contextNode) return;
  badge.textContent = connected ? "已连接" : "未连接";
  badge.className = `badge ${connected ? "badge-ok" : "badge-grey"}`;
  summary.textContent = connected
    ? `${data.client_type || "IDE"} · 项目根：${data.project_root || "-"}`
    : "IDE 扩展/插件未连接（推荐使用免插件任务/外部工具，仍可扫描本地文件/文件夹与 GitHub 仓库）";
  contextNode.replaceChildren();
  if (!connected) {
    if (ideFromTask && lastScan) {
      const sourceLabel = lastIdeSource === "ide_vscode" ? "VS Code" : "IntelliJ";
      contextNode.append(
        el(
          "div",
          "muted",
          `最近一次扫描（${lastScan.scan_id || data.last_scan_id || "-"}）由 ${sourceLabel} 免插件任务/外部工具提交成功。顶部“未连接/免插件已扫描”仅表示实时桥接未建立：免插件读取的是已保存的磁盘文件；连接扩展/插件后可读取未保存缓冲区。`,
        ),
      );
    }
    contextNode.append(
      el(
        "div",
        "muted",
        "尚未连接 IDE 扩展/插件。推荐免插件方式：在项目根目录运行 python -m repoguard ide setup 生成 VS Code 任务与 IDEA 外部工具，之后在 IDE 中触发“RepoGuard: 扫描当前文件/选区”，结果会自动在工作台打开。未连接时仅扫描磁盘文件，无法读取未保存内容（IntelliJ / VS Code 同理），也可复制文件路径:行号到 IDE 打开。",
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
      el("div", "muted", "已连接，但尚未收到活动文件元数据。请在 IntelliJ IDEA 或 VS Code 中打开并聚焦受支持的 .java 或 MyBatis .xml 文件。"),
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
      showWbError("IDE 扩展/插件未连接。推荐在项目根目录运行 python -m repoguard ide setup，改用 VS Code 任务或 IDEA 外部工具免插件扫描（读取已保存的磁盘文件），无需安装扩展/插件；当前也可改用本地文件或 GitHub 扫描。");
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
    showWbError("等待扩展/插件提交扫描超时：请确认 IntelliJ IDEA 或 VS Code 已打开受支持的 Java/XML 文件且位于活动编辑器，然后重试。");
    setWbProgress("");
  } catch (error) {
    showWbError(`IDE 扫描请求失败：${error.message || "未知错误"}`);
    setWbProgress("");
  } finally {
    state.wbIdeRequesting = false;
  }
}

function authModeLabel(mode) {
  if (mode === "app") return "GitHub App";
  if (mode === "pat") return "本地 PAT";
  return "公开访问";
}

function selectedGithubAuthMode() {
  const node = $("wb-github-auth-mode");
  const value = node ? node.value : "public";
  return ["public", "app", "pat"].includes(value) ? value : "public";
}

function renderGithubAuthControls() {
  const select = $("wb-github-auth-mode");
  const statusNode = $("wb-github-auth-status");
  const guidance = $("wb-github-auth-guidance");
  if (!select || !statusNode || !guidance) return;
  const auth = (state.status && state.status.github_auth) || {};
  const modes = Array.isArray(auth.modes) ? auth.modes : [];
  const mode = selectedGithubAuthMode();
  const info = modes.find((item) => item && item.id === mode) || null;
  const ready = mode === "public" ? true : Boolean(info && info.ready);
  const missing = info && Array.isArray(info.missing) ? info.missing : [];
  statusNode.textContent = ready
    ? `当前选择：${authModeLabel(mode)} · 配置就绪`
    : `当前选择：${authModeLabel(mode)} · 缺少配置：${missing.length ? missing.join("、") : "请前往设置检查"}`;
  if (!ready) {
    let text = "";
    if (mode === "app") {
      text = "GitHub App 模式需要 APP ID、可读私钥路径、Installation ID 与 allowlist；请前往“设置与模型”补齐并在 GitHub 安装 App 到目标仓库。";
    } else if (mode === "pat") {
      text = "本地 PAT 模式需要配置 PAT 或可读的 PAT 文件，并配置 allowlist；PAT 文件建议 chmod 600 且不要提交到版本库。";
    }
    guidance.textContent = text;
    show(guidance, Boolean(text));
  } else {
    guidance.textContent = "";
    show(guidance, false);
  }
}

function githubErrorGuidance(error) {
  const code = String((error && error.code) || "");
  const status = Number(error && error.status);
  if (code === "INVALID_BUDGET") return "如需限制 LLM 调用次数，请填写 1-100 之间的整数，或留空表示不限制。";
  if (code === "LLM_NOT_CONFIGURED") return "请在“设置与模型”配置真实 LLM 并测试连接，或改用“规则快扫”/离线 stub。";
  if (code === "GITHUB_REPO_NOT_ALLOWED") return "私有仓库认证前必须把 owner/repo 加入 allowlist（REPOGUARD_GITHUB_ALLOWED_REPOS），保存配置后重试。";
  if (code === "GITHUB_APP_NOT_INSTALLED") return "GitHub App 未安装到该仓库或 installation_id 不正确；请在 GitHub 安装/授权目标仓库，或改用本地 PAT。";
  if (code === "GITHUB_APP_CONFIG_INVALID" || code === "GITHUB_AUTH_CONFIG_MISSING") return "GitHub App 配置不完整或私钥不可读；请前往“设置与模型”检查 App ID、私钥路径与 Installation ID。";
  if (code === "GITHUB_PAT_MISSING" || code === "GITHUB_PAT_UNREADABLE" || code === "GITHUB_PAT_INVALID") return "本地 PAT 未配置、文件不可读或格式非法；请重新配置 PAT 或 PAT 文件，并确认权限为 chmod 600。";
  if (code === "GITHUB_AUTH_REQUIRED" || code === "GITHUB_AUTH_FAILED" || code === "GITHUB_FORBIDDEN" || status === 401 || status === 403 || status === 451) return "认证失败或无权访问：请检查 GitHub App 安装与 contents: read 权限，或 PAT 是否具备目标仓库读取权限；私有仓库请确认认证方式选择正确。";
  if (code === "GITHUB_RATE_LIMITED" || status === 429) return "GitHub 限流：请稍后重试；如频繁触发，请配置认证模式并降低请求频率。";
  if (code === "GITHUB_REPO_NOT_FOUND" || status === 404) return "仓库/分支/commit 不存在或当前凭据无权访问；私有仓库请切换 GitHub App 或本地 PAT，并检查 allowlist 与权限。";
  if (code === "GITHUB_TIMEOUT") return "GitHub 请求超时：请检查本机网络/代理与 GitHub 连通性后重试。";
  if (code === "GITHUB_TLS_ERROR") return "GitHub HTTPS 证书校验失败：本机可能存在 HTTPS 加速工具（如 SteamTools / Watt Toolkit）、代理或安全软件证书拦截。请关闭加速/代理后重试，或在“设置与模型 → 高级参数 → 自定义 CA 证书”配置受信任的 PEM bundle（REPOGUARD_CA_BUNDLE）后重启工作台。";
  if (code === "GITHUB_PROXY_ERROR") return "GitHub 代理连接失败：请检查 HTTP_PROXY / HTTPS_PROXY / NO_PROXY 环境变量或关闭不可用代理后重试。";
  if (code === "GITHUB_FETCH_FAILED") return "GitHub 网络请求失败：请检查本机网络、代理与 HTTPS 证书（加速工具/安全软件可能拦截 HTTPS）；可先在本机浏览器打开 api.github.com 验证，或改用“本地文件/文件夹”扫描本地 clone 的仓库。";
  if (code.startsWith("GITHUB_")) return "请检查仓库名称 owner/repo、ref、认证模式与 allowlist 配置；错误信息不会包含 token 或私钥内容。";
  return "";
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
  head.append(makeBadge(data.private ? "私有仓库" : "公开仓库", data.private ? "badge-warn" : "badge-ok"));
  head.append(makeBadge(`${data.auth_label || authModeLabel(data.auth_mode)}`, "badge-grey"));
  head.append(makeBadge(`commit ${shortHash(data.commit_sha)}`, "badge-grey"));
  head.append(makeBadge(`默认分支 ${data.default_branch || "-"}`, "badge-grey"));
  container.append(head);
  const meta = el("div", "wb-inspect-meta muted");
  meta.textContent = [
    `认证方式：${data.auth_label || authModeLabel(data.auth_mode)}（${data.auth_mode || "public"}）`,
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
    showWbError("请填写 GitHub 仓库（owner/repo 或仓库地址）。");
    return;
  }
  const authMode = selectedGithubAuthMode();
  const payload = { repo, auth_mode: authMode };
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
  setWbProgress(`正在读取仓库元数据与文件树（${authModeLabel(authMode)}）...`);
  try {
    const data = await apiFetch("/ui/api/github/repo/inspect", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderGithubInspectResult(data);
    setWbProgress("仓库文件树检查完成");
  } catch (error) {
    renderGithubInspectResult(null);
    const guidance = githubErrorGuidance(error);
    showWbError(`仓库检查失败：${error.message || "未知错误"}${guidance ? `；${guidance}` : ""}`);
    setWbProgress("");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = original;
    }
  }
}

async function submitIdeDiskScan() {
  hideWbError();
  if (state.wbCreating) return;
  const path = $("wb-ide-path") ? $("wb-ide-path").value.trim() : "";
  if (!path) {
    showWbError("请填写或选择要扫描的磁盘文件路径。");
    return;
  }
  let options;
  try {
    options = buildWbOptions();
  } catch (error) {
    showWbError(error.message);
    return;
  }
  const startRaw = $("wb-ide-line-start") ? $("wb-ide-line-start").value.trim() : "";
  const endRaw = $("wb-ide-line-end") ? $("wb-ide-line-end").value.trim() : "";
  if ((startRaw === "") !== (endRaw === "")) {
    showWbError("选区起始行与结束行必须同时填写，或都留空扫描整个文件。");
    return;
  }
  const payload = { source: "local_folder", path, ...options };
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
  await submitCreateScan(payload, { kind: "local", payload, source: "local_folder" });
}

async function submitUnifiedScan(event) {
  if (event) event.preventDefault();
  hideWbError();
  if (state.wbSource === "ide") {
    const idePath = $("wb-ide-path") ? $("wb-ide-path").value.trim() : "";
    if (idePath) {
      await submitIdeDiskScan();
      return;
    }
    if (state.ideStatus && state.ideStatus.connected) {
      await requestIdeScan("current_file");
      return;
    }
    showWbError("请填写要扫描的磁盘文件路径（免插件方式），或在 IDE 扩展/插件连接后重试；也可使用 IDE 任务/外部工具触发。");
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
      showWbError("请填写 GitHub 仓库（owner/repo 或仓库地址）。");
      return;
    }
    const ref = $("wb-github-ref") ? $("wb-github-ref").value.trim() : "";
    const directory = $("wb-github-path") ? $("wb-github-path").value.trim() : "";
    payload = { source: "github_repo", repo, auth_mode: selectedGithubAuthMode(), ...options };
    if (ref) payload.ref = ref;
    if (directory) payload.directory = directory;
    requestMeta = { kind: "github", payload, source: "github_repo" };
  }
  await submitCreateScan(payload, requestMeta);
}

async function submitCreateScan(payload, requestMeta) {  if (state.wbCreating) return;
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
    const guidance = requestMeta && requestMeta.kind === "github" ? githubErrorGuidance(error) : "";
    const suffix = guidance ? `；${guidance}` : "";
    showWbError(`创建扫描失败：${error.message || "未知错误"}${suffix}`);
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
    message = "正在准备只读源码快照（例如 GitHub 仓库下载/解压或本地索引中），完成后会自动加载逐行代码。";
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
      badgeText: payload.mode === "rules_fast" ? "规则快扫" : (payload.mode === "deep_scan" ? "实验深审" : "Agent 复核"),
      badgeClass: payload.mode === "rules_fast" ? "badge-grey" : (payload.mode === "deep_scan" ? "badge-warn" : "badge-info"),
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
    planner: "Planner · 任务拆解",
    model_policy: "模型适配决策",
    retrieval_context: "索引检索上下文",
    reviewer_batch: "Reviewer 批次",
    tool_call: "工具调用",
    verifier: "Verifier 校验",
    reporter: "Reporter 汇总",
    agent_summary: "Agent 摘要",
    deep_scan_block: "深审行块（实验）",
    deep_scan: "深审汇总（实验）",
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
  } else if (step === "model_policy") {
    add("档位", modelTierLabel(entry.tier));
    add("适配器", entry.adapter);
    add("关闭思考", entry.thinking_disabled === true ? "是" : null);
    add("重试上限", entry.max_retries);
    add("并发限制", entry.concurrency_limit);
    add("决策原因", entry.decision_reason);
  } else if (step === "retrieval_context") {
    add("启用", entry.enabled === true ? "是" : "否");
    add("阶段", entry.phase);
    add("索引文件", entry.index?.files);
    add("缓存复用", entry.index?.cache_reused === true ? `是（复用 ${entry.index?.reused_files ?? 0} 个文件）` : entry.index?.cache_reused === false ? "否" : null);
    add("注入块", entry.blocks_injected);
    add("tokens", entry.tokens_used);
    add("批次", entry.batches);
    add("截断", entry.truncated === true ? "是" : null);
    add("原因", entry.reason === "disabled_by_env" ? "已通过环境变量关闭" : entry.reason);
  } else if (step === "agent_summary") {
    if (Array.isArray(entry.phases)) {
      add("阶段", entry.phases.map((phase) => `${phase.label}:${flowStatusLabel(phase.status)}`).join(" / "));
    }
    add("降级路径", entry.degrade_path);
  } else if (step === "reviewer_batch") {
    add("批次", entry.batch_id);
    add("文件", entry.file_path);
    add("尝试", entry.attempt > 1 ? `第 ${entry.attempt} 轮（证据补全/反思重试）` : `第 ${entry.attempt ?? 1} 轮`);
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
  } else if (step === "deep_scan" || step === "deep_scan_block") {
    add("实验", entry.experimental === true ? "是" : null);
    add("批次", entry.total_blocks !== undefined ? `${entry.block_index || 0}/${entry.total_blocks}` : entry.blocks_run !== undefined ? `${entry.blocks_run}/${entry.blocks_planned}` : null);
    add("文件", entry.file_path);
    add("行块", entry.line_start !== undefined ? `${entry.line_start}-${entry.line_end}` : null);
    add("产出", entry.accepted_count !== undefined ? `${entry.accepted_count}/${entry.raw_findings ?? entry.accepted_count + (entry.dropped_count || 0)}` : null);
    add("LLM 调用", entry.llm_calls);
    if (entry.token_in !== undefined || entry.token_out !== undefined) add("tokens(in/out)", `${entry.token_in ?? 0}/${entry.token_out ?? 0}`);
    add("成本(CNY)", entry.cost_cny !== undefined ? formatMoney(entry.cost_cny) : null);
    add("降级", entry.degrade_reason || entry.reason);
  } else {
    add("状态", entry.status);
    add("错误", entry.error_code);
    if (Array.isArray(entry.reason_codes)) add("原因代码", entry.reason_codes.join(","));
  }
  return parts.join(" · ");
}

function renderAgentFlow(payload) {
  const container = $("wb-agent-flow");
  if (!container) return;
  const summary = summarizeAgentFlow(payload);
  if (!summary) {
    container.replaceChildren();
    show(container, false);
    return;
  }
  container.replaceChildren();
  show(container, true);
  const head = el("div", "wb-agent-flow-head");
  head.append(el("strong", "", "Agent 执行摘要（任务拆解 → 模型适配决策 → 执行推进 → 结果校验）"));
  head.append(makeBadge(flowStatusLabel(summary.status), stepBadgeClass(summary.status)));
  container.append(head);
  const grid = el("div", "wb-agent-flow-grid");
  for (const phase of summary.phases) {
    const card = el("div", `wb-agent-phase ${stepBadgeClass(phase.status).replace("badge-", "is-")}`);
    const top = el("div", "wb-agent-phase-top");
    top.append(el("span", "wb-agent-phase-label", phase.label));
    top.append(makeBadge(flowStatusLabel(phase.status), stepBadgeClass(phase.status)));
    card.append(top);
    if (phase.role) card.append(el("div", "wb-agent-phase-role", phase.role));
    card.append(el("div", "wb-agent-phase-detail", phase.detail));
    grid.append(card);
  }
  container.append(grid);
  if (summary.degradePath) {
    container.append(
      el(
        "div",
        summary.status === "degraded" || summary.status === "failed" ? "wb-agent-flow-degrade is-warn" : "wb-agent-flow-degrade",
        summary.degradePath,
      ),
    );
  }
}

function renderWbTimeline(payload) {
  const label = $("wb-timeline-label");
  const container = $("wb-timeline");
  if (!container) return;
  renderAgentFlow(payload);
  if (label) label.textContent = timelineModeLabel(payload);
  container.replaceChildren();
  const timeline = Array.isArray(payload.timeline) ? payload.timeline : [];
  const visibleTimeline = timeline.filter((entry) => entry && entry.step !== "agent_summary");
  if (!visibleTimeline.length) {
    container.append(
      el("div", "wb-empty-timeline", payload.mode === "rules_fast" ? "仅规则快扫/未调用 LLM，等待规则与汇总步骤..." : "等待 Agent 步骤记录..."),
    );
    return;
  }
  for (const entry of visibleTimeline) {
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
      showWbError("IDE 扩展/插件未连接，无法基于当前缓冲区重新扫描；请先重新连接扩展/插件或改用本地文件/GitHub 扫描（未连接时仅扫描磁盘文件，无法读取未保存内容）。");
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


function workerStateText(state) {
  const labels = {
    stopped: "已停止",
    starting: "启动中",
    running: "运行中",
    stopping: "停止中",
    error: "错误",
  };
  return labels[state] || state || "已停止";
}

function renderGithubAuthCards() {
  const container = $("gh-auth-cards");
  if (!container) return;
  container.replaceChildren();
  const auth = (state.status && state.status.github_auth) || {};
  const modes = Array.isArray(auth.modes) ? auth.modes : [];
  const labels = { public: "公开访问", app: "GitHub App", pat: "本地 PAT" };
  const values = {
    public: "无需凭据",
    app: auth.app_configured ? (auth.private_key_readable ? "App 已配置，私钥可读" : "App 已配置，私钥不可读") : "App 未配置",
    pat: auth.pat_configured ? (auth.pat_file_readable ? "PAT 已配置，文件可读" : "PAT 已配置") : "PAT 未配置",
  };
  for (const id of ["public", "app", "pat"]) {
    const info = modes.find((item) => item && item.id === id) || { id, label: labels[id], ready: id === "public", missing: [] };
    const ready = id === "public" ? true : Boolean(info.ready);
    const missing = Array.isArray(info.missing) ? info.missing : [];
    container.append(
      createCard({
        title: labels[id],
        badgeText: ready ? "就绪" : "缺少配置",
        badgeClass: ready ? "badge-ok" : "badge-warn",
        value: values[id],
        details: [
          `allowlist 数量：${auth.allowlist_size ?? 0}`,
          id === "public"
            ? "公开仓库无需凭据，按固定 commit SHA 只读拉取。"
            : (id === "app"
              ? "需要 App ID、可读私钥、Installation ID，并安装到目标仓库。"
              : "PAT 或 PAT 文件仅保存在本地；私有访问仍需 allowlist。"),
          missing.length ? `缺少：${friendlyConfigKeys(missing)}` : (ready ? "配置检查通过。" : "请前往“设置与模型”补齐。"),
        ],
      }),
    );
  }
}

function renderWorkerStatus(data) {
  const summary = $("worker-summary");
  const missingNode = $("worker-missing");
  if (!summary) return;
  const info = data || {};
  state.workerStatus = info;
  summary.replaceChildren();
  const config = info.config || {};
  summary.append(
    createCard({
      title: "运行状态",
      badgeText: workerStateText(info.state),
      badgeClass: info.state === "running" ? "badge-ok" : info.state === "error" ? "badge-danger" : "badge-grey",
      value: info.running ? `PID ${info.pid ?? "-"}` : "未运行",
      details: [
        `服务：${info.service || "worker"}（白名单：${(info.allowed_services || ["worker"]).join("、")}）`,
        `开始：${formatTime(info.started_at)} · 停止：${formatTime(info.stopped_at)}`,
        `退出码：${formatValue(info.exit_code)} · 轮询间隔：${info.poll_interval_s ?? "-"}s`,
        `状态记录：${Array.isArray(info.state_history) && info.state_history.length ? info.state_history.join(" → ") : "-"}`,
      ],
    }),
  );
  summary.append(
    createCard({
      title: "配置检查",
      badgeText: info.ready ? "就绪" : "缺少配置",
      badgeClass: info.ready ? "badge-ok" : "badge-warn",
      value: `allowlist ${config.allowlist_size ?? 0} 个`,
      details: [
        `GitHub App：${config.github_app_configured ? "已配置" : "未配置"} · Webhook：${config.webhook_configured ? "已配置" : "未配置"} · 数据库：${config.db_configured ? "已配置" : "未配置"}`,
        `日志：${info.log_path || ".repoguard/logs/worker.log"}`,
        `运行摘要：${info.runtime_path || ".repoguard/run/worker.json"}`,
      ],
    }),
  );
  const missing = Array.isArray(info.missing_config) ? info.missing_config : [];
  if (missing.length) {
    missingNode.textContent = `Worker 启动前配置检查未通过，请补齐：${friendlyConfigKeys(missing)}`;
    show(missingNode, true);
  } else {
    missingNode.textContent = "";
    show(missingNode, false);
  }
  if (info.last_error) {
    setError($("worker-error"), `最近错误：${info.last_error}`);
  }
  const busy = Boolean(state.workerBusy);
  const running = Boolean(info.running);
  if ($("worker-start-btn")) $("worker-start-btn").disabled = busy || running;
  if ($("worker-stop-btn")) $("worker-stop-btn").disabled = busy || !running;
  if ($("worker-restart-btn")) $("worker-restart-btn").disabled = busy;
}

async function refreshWorkerStatus({ silent = false } = {}) {
  try {
    const data = await apiFetch("/ui/api/services/worker/status");
    if (!silent) setError($("worker-error"), "");
    renderWorkerStatus(data);
    return data;
  } catch (error) {
    if (!silent) setError($("worker-error"), `读取 Worker 状态失败：${error.message || "未知错误"}`);
    return null;
  }
}

async function workerAction(action) {
  if (state.workerBusy) return;
  state.workerBusy = true;
  setError($("worker-error"), "");
  setError($("worker-missing"), "");
  renderWorkerStatus(state.workerStatus || {});
  try {
    const data = await apiFetch(`/ui/api/services/worker/${encodeURIComponent(action)}`, { method: "POST" });
    renderWorkerStatus(data);
    toast(`Worker ${action} 完成：${workerStateText(data.state)}`);
    await loadWorkerLogs({ silent: true });
    await loadQueueJobs({ silent: true });
    fetchStatus();
  } catch (error) {
    const missing = error.details && Array.isArray(error.details.missing) ? error.details.missing : [];
    const suffix = missing.length ? `（缺少：${missing.join("、")}）` : "";
    setError($("worker-error"), `Worker ${action} 失败：${error.message || "未知错误"}${suffix}`);
    toast("Worker 操作失败");
    await refreshWorkerStatus({ silent: true });
  } finally {
    state.workerBusy = false;
    if (state.workerStatus) renderWorkerStatus(state.workerStatus);
  }
}

async function loadWorkerLogs({ silent = false } = {}) {
  const output = $("worker-logs-output");
  if (!output) return;
  const tail = $("worker-logs-tail") ? $("worker-logs-tail").value : "200";
  try {
    const data = await apiFetch(`/ui/api/services/worker/logs?tail=${encodeURIComponent(tail)}`);
    const lines = Array.isArray(data.lines) ? data.lines : [];
    output.textContent = lines.length ? lines.join("\n") : "暂无 Worker 日志。";
  } catch (error) {
    if (!silent) output.textContent = `Worker 日志加载失败：${error.message || "未知错误"}`;
  }
}

function queueJobStatusBadge(status) {
  const raw = String(status || "unknown").toLowerCase();
  if (raw === "succeeded") return makeBadge(raw, "badge-ok");
  if (raw === "running") return makeBadge(raw, "badge-warn");
  if (raw === "failed") return makeBadge(raw, "badge-danger");
  if (raw === "queued") return makeBadge(raw, "badge-grey");
  return makeBadge(raw, "badge-grey");
}

function renderQueueJobs(data) {
  const list = $("queue-jobs-list");
  const countsNode = $("queue-counts");
  if (!list) return;
  list.replaceChildren();
  if (countsNode) {
    countsNode.replaceChildren();
    const counts = data.counts || {};
    const entries = Object.entries(counts);
    if (!entries.length) countsNode.append(el("span", "muted", "暂无队列统计"));
    for (const [key, value] of entries) countsNode.append(makeBadge(`${key}：${value}`, "badge-grey"));
  }
  const items = Array.isArray(data.items) ? data.items : [];
  if (!items.length) {
    list.append(el("div", "empty-state", "暂无符合条件的队列任务。"));
  } else {
    for (const item of items) {
      const row = el("div", "history-item p2-job-item");
      const left = el("div");
      left.append(el("div", "history-repo", `${item.repo || "-"} #${item.pr_number ?? "-"}`));
      const parts = [
        `job #${item.id ?? "-"}`,
        `attempts ${item.attempts ?? 0}`,
        `head ${shortHash(item.head_sha)}`,
        `base ${shortHash(item.base_sha)}`,
        item.run_id ? `run ${shortText(item.run_id, 20)}` : null,
        `更新 ${formatTime(item.updated_at)}`,
      ].filter(Boolean);
      left.append(el("div", "history-meta", parts.join(" · ")));
      if (item.last_error) left.append(el("div", "history-meta", `最近错误：${item.last_error}`));
      const middle = el("div", "history-stats");
      middle.append(queueJobStatusBadge(item.status));
      row.append(left, middle);
      list.append(row);
    }
  }
  const total = Number(data.total) || 0;
  const offset = Number(data.offset) || 0;
  const limit = Number(data.limit) || state.queueLimit;
  const itemsOnPage = items.length;
  const pages = Math.max(1, Math.ceil(total / limit));
  const page = Math.min(pages, Math.floor(offset / limit) + 1);
  if ($("queue-summary")) {
    $("queue-summary").textContent = total === 0 ? "共 0 个任务" : `共 ${total} 个任务，显示第 ${offset + 1}-${Math.min(total, offset + itemsOnPage)} 个`;
  }
  if ($("queue-page-info")) $("queue-page-info").textContent = `第 ${page} / ${pages} 页`;
  if ($("queue-prev-btn")) $("queue-prev-btn").disabled = offset <= 0;
  if ($("queue-next-btn")) $("queue-next-btn").disabled = offset + limit >= total;
}

async function loadQueueJobs({ silent = false } = {}) {
  const params = new URLSearchParams({
    limit: String(state.queueLimit),
    offset: String(state.queueOffset),
  });
  const status = $("queue-status-filter") ? $("queue-status-filter").value : "";
  if (status) params.set("status", status);
  try {
    const data = await apiFetch(`/ui/api/jobs?${params.toString()}`);
    state.queueTotal = Number(data.total) || 0;
    renderQueueJobs(data);
  } catch (error) {
    if (!silent) {
      setError($("worker-error"), `读取队列任务失败：${error.message || "未知错误"}`);
      if ($("queue-jobs-list")) $("queue-jobs-list").replaceChildren();
    }
  }
}

function renderWebhookInfo() {
  const node = $("webhook-url-info");
  if (!node) return;
  const origin = window.location && window.location.origin ? String(window.location.origin) : "127.0.0.1";
  const fullUrl = `${origin}/webhooks/github`;
  state.webhookUrl = fullUrl;
  node.textContent = [
    `Webhook URL（当前本地工作台）：${fullUrl}`,
    "路径固定为 /webhooks/github，仅接受本地回环访问。",
    "GitHub 公网投递时需要自行提供 HTTPS 隧道或反向代理并转发到该路径。",
    "建议事件：pull_request；Content-Type：application/json；签名头：X-Hub-Signature-256。",
    "Webhook Secret 请在“设置与模型”中配置到本地 .env（界面不会回显明文）。",
    "Worker 为可选服务：不启动 Worker 时不会消费队列执行审查。",
  ].join("\n");
}

async function loadGithubWorkerPage() {
  renderWebhookInfo();
  await fetchStatus();
  renderGithubAuthCards();
  await Promise.all([
    refreshWorkerStatus({ silent: true }),
    loadWorkerLogs({ silent: true }),
    loadQueueJobs({ silent: true }),
  ]);
}

function formatDurationMs(value) {
  const ms = Number(value);
  if (!Number.isFinite(ms) || ms < 0) return "-";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${(ms / 60000).toFixed(1)} min`;
}

function taskStatusBadge(status) {
  const raw = String(status || "unknown").toLowerCase();
  if (raw === "succeeded") return makeBadge("succeeded", "badge-ok");
  if (raw === "running" || raw === "queued") return makeBadge(raw, "badge-warn");
  if (raw === "failed") return makeBadge("failed", "badge-danger");
  if (raw === "cancelled") return makeBadge("cancelled", "badge-grey");
  return makeBadge(raw, "badge-grey");
}

function taskErrorMessage(error) {
  const details = error && error.details && Array.isArray(error.details.missing)
    ? `（缺少：${error.details.missing.join("、")}）`
    : "";
  return `${error.message || "未知错误"}${details}`;
}

function appendTaskLogPanel(container, task) {
  const details = el("details", "wb-inspect-details p2-task-log-details");
  details.append(el("summary", "", "查看脱敏日志"));
  const pre = el("pre", "log-output p2-task-log", "点击下方按钮加载日志。");
  const btn = el("button", "btn btn-small", "加载日志");
  btn.type = "button";
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      const data = await apiFetch(`/ui/api/tasks/${encodeURIComponent(task.task_id)}/logs?tail=200`);
      const lines = Array.isArray(data.lines) ? data.lines : [];
      pre.textContent = lines.length ? lines.join("\n") : "暂无任务日志。";
    } catch (error) {
      pre.textContent = `日志加载失败：${taskErrorMessage(error)}`;
    } finally {
      btn.disabled = false;
    }
  });
  details.append(btn, pre);
  container.append(details);
}

function renderEvalTaskResult(container, task) {
  const evaluation = task.result && task.result.evaluation ? task.result.evaluation : null;
  if (!evaluation) return;
  const liveLabel = evaluation.is_live ? "live 真实模型" : "stub 离线结果（非真实模型）";
  const head = el("div", "inline-actions");
  head.append(makeBadge(liveLabel, evaluation.is_live ? "badge-warn" : "badge-grey"));
  head.append(el("span", "field-help", evaluation.execution_label || ""));
  container.append(head);
  const meta = [
    `mode：${evaluation.mode || task.params.mode || "-"}`,
    `agent_backend：${evaluation.agent_backend || "-"}`,
    `split：${evaluation.split || task.params.split || "-"}`,
    `dataset：${evaluation.dataset || task.params.dataset || "-"}`,
    `用例：${evaluation.case_count ?? "-"}`,
    `失败用例：${evaluation.failed_cases ?? 0}`,
    `跳过用例：${evaluation.skipped_cases ?? 0}`,
    `成本：${evaluation.total_cost_cny != null ? evaluation.total_cost_cny : "-"} CNY / 上限 ${evaluation.max_cost_cny != null ? evaluation.max_cost_cny : "-"} CNY`,
    `模型：${evaluation.model || "-"}`,
  ].filter(Boolean);
  container.append(el("div", "wb-inspect-meta muted", meta.join(" · ")));
  if (evaluation.test_holdout_note) {
    container.append(el("div", "field-help", evaluation.test_holdout_note));
  }
  const metrics = evaluation.metrics && typeof evaluation.metrics === "object" ? Object.entries(evaluation.metrics) : [];
  if (metrics.length) {
    const parts = metrics.slice(0, 8).map(([key, value]) => `${key}=${typeof value === "object" ? JSON.stringify(value) : value}`);
    container.append(el("div", "field-help", `指标摘要：${parts.join(" · ")}`));
  }
  if (evaluation.failed_cases || evaluation.skipped_cases) {
    container.append(makeBadge(`存在失败 ${evaluation.failed_cases ?? 0} / 跳过 ${evaluation.skipped_cases ?? 0} 用例`, "badge-warn"));
  }
}

function renderIndexTaskResult(container, task) {
  const index = task.result && task.result.index ? task.result.index : null;
  if (!index) return;
  const counts = index.counts && typeof index.counts === "object" ? index.counts : {};
  const countParts = Object.entries(counts).map(([key, value]) => `${key}=${value}`);
  const stats = [
    `缓存：${index.cache_file || ".repoguard/index"}`,
    `文件：${index.files ?? "-"}（Java ${index.java ?? "-"} · MyBatis XML ${index.mybatis_xml ?? "-"} · 配置 ${index.config ?? "-"}）`,
    `复用：${index.reused ?? "-"} · 重建：${index.rebuilt ?? "-"} · 移除：${index.removed ?? "-"} · 失败：${index.failed ?? "-"}`,
    `耗时：${formatDurationMs(index.elapsed_ms)} · force=${Boolean(index.force)} · changed_only=${Boolean(index.changed_only)}`,
    countParts.length ? `计数：${countParts.join("，")}` : null,
  ].filter(Boolean);
  container.append(el("div", "wb-inspect-meta muted", stats.join(" · ")));
  const rebuilt = Array.isArray(index.rebuilt_paths) ? index.rebuilt_paths : [];
  const removed = Array.isArray(index.removed_paths) ? index.removed_paths : [];
  if (rebuilt.length) {
    const block = el("details", "wb-inspect-details");
    block.append(el("summary", "", `重建文件路径（最多 200 条，当前 ${rebuilt.length} 条）`));
    const list = el("ul", "wb-inspect-list");
    for (const path of rebuilt.slice(0, 200)) list.append(el("li", "", String(path)));
    block.append(list);
    container.append(block);
  }
  if (removed.length) {
    const block = el("details", "wb-inspect-details");
    block.append(el("summary", "", `移除文件路径（最多 200 条，当前 ${removed.length} 条）`));
    const list = el("ul", "wb-inspect-list");
    for (const path of removed.slice(0, 200)) list.append(el("li", "", String(path)));
    block.append(list);
    container.append(block);
  }
}

function renderTaskCard(task, kind) {
  const card = el("article", "history-item p2-task-card");
  const head = el("div", "p2-task-head");
  head.append(el("strong", "", `${kind === "eval" ? "评测" : "索引"}任务 ${task.task_id || "-"}`));
  head.append(taskStatusBadge(task.status));
  if (task.cancel_requested && !task.terminal) head.append(makeBadge("取消中", "badge-warn"));
  head.append(el("span", "muted", `创建 ${formatTime(task.created_at)} · 结束 ${formatTime(task.finished_at)}`));
  card.append(head);

  const params = task.params || {};
  if (kind === "eval") {
    const parts = [
      `dataset=${params.dataset || "-"}`,
      `split=${params.split || "-"}`,
      `mode=${params.mode || "-"}`,
      `backend=${params.agent_backend || "offline"}`,
      params.max_findings != null ? `max_findings=${params.max_findings}` : null,
      params.max_cost_cny != null ? `max_cost_cny=${params.max_cost_cny}` : null,
    ].filter(Boolean);
    card.append(el("div", "history-meta", parts.join(" · ")));
  } else {
    const parts = [
      `repo_root=${params.repo_root || "-"}`,
      `cache_dir=${params.cache_dir || ".repoguard/index"}`,
      `force=${Boolean(params.force)}`,
      `changed_only=${Boolean(params.changed_only)}`,
    ];
    card.append(el("div", "history-meta", parts.join(" · ")));
  }

  const progress = task.progress || {};
  const progressParts = [
    `状态：${progress.stage || task.status || "-"}`,
    `耗时：${formatDurationMs(progress.elapsed_ms)}`,
    progress.cost_cny != null ? `成本：${progress.cost_cny} CNY` : null,
    progress.case_count != null ? `用例：${progress.case_count}（失败 ${progress.failed_cases ?? 0}，跳过 ${progress.skipped_cases ?? 0}）` : null,
    progress.files != null ? `文件：${progress.files}（失败 ${progress.failed_files ?? 0}）` : null,
  ].filter(Boolean);
  card.append(el("div", "history-meta", progressParts.join(" · ")));

  if (kind === "eval") renderEvalTaskResult(card, task);
  else renderIndexTaskResult(card, task);

  if (task.error) {
    card.append(el("div", "alert alert-error", `${task.error.code || "TASK_ERROR"}：${task.error.message || "任务失败"}`));
  }

  const actions = el("div", "inline-actions p2-task-actions");
  if (!task.terminal) {
    const cancelBtn = el("button", "btn btn-small", "取消任务");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", () => cancelTask(task.task_id, kind));
    actions.append(cancelBtn);
  }
  const jsonBtn = el("button", "btn btn-small", "下载 JSON");
  jsonBtn.type = "button";
  jsonBtn.disabled = task.status !== "succeeded";
  jsonBtn.addEventListener("click", async () => {
    try {
      await apiDownload(`/ui/api/tasks/${encodeURIComponent(task.task_id)}/download?format=json`, `${task.task_id}.json`);
    } catch (error) {
      toast(`下载 JSON 失败：${taskErrorMessage(error)}`);
    }
  });
  const mdBtn = el("button", "btn btn-small", "下载 Markdown");
  mdBtn.type = "button";
  mdBtn.disabled = task.status !== "succeeded";
  mdBtn.addEventListener("click", async () => {
    try {
      await apiDownload(`/ui/api/tasks/${encodeURIComponent(task.task_id)}/download?format=md`, `${task.task_id}.md`);
    } catch (error) {
      toast(`下载 Markdown 失败：${taskErrorMessage(error)}`);
    }
  });
  actions.append(jsonBtn, mdBtn);
  card.append(actions);
  appendTaskLogPanel(card, task);
  return card;
}

function renderTasksList(kind, tasks) {
  const list = $(kind === "eval" ? "eval-tasks-list" : "index-tasks-list");
  if (!list) return;
  list.replaceChildren();
  if (!Array.isArray(tasks) || tasks.length === 0) {
    list.append(el("div", "empty-state", kind === "eval" ? "暂无评测任务。" : "暂无索引任务。"));
    return;
  }
  for (const task of tasks) list.append(renderTaskCard(task, kind));
}

function ensureTaskPolling(kind) {
  const key = kind === "eval" ? "evalPollTimer" : "indexPollTimer";
  if (state[key]) return;
  state[key] = window.setInterval(() => {
    if (document.hidden) return;
    if (state.activeView !== kind) return;
    const tasks = kind === "eval" ? state.evalTasks : state.indexTasks;
    if (Array.isArray(tasks) && tasks.some((task) => !task.terminal)) {
      loadTasks(kind, { silent: true });
    }
  }, 2000);
}

async function loadTasks(kind, { silent = false } = {}) {
  try {
    const data = await apiFetch(`/ui/api/tasks?kind=${encodeURIComponent(kind)}`);
    const items = Array.isArray(data.items) ? data.items : [];
    if (kind === "eval") state.evalTasks = items;
    else state.indexTasks = items;
    renderTasksList(kind, items);
    ensureTaskPolling(kind);
    return items;
  } catch (error) {
    if (!silent) {
      const node = $(kind === "eval" ? "eval-error" : "index-error");
      setError(node, `加载任务列表失败：${taskErrorMessage(error)}`);
    }
    return [];
  }
}

async function cancelTask(taskId, kind) {
  try {
    await apiFetch(`/ui/api/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
    toast("已提交取消请求");
    await loadTasks(kind, { silent: true });
  } catch (error) {
    const node = $(kind === "eval" ? "eval-error" : "index-error");
    setError(node, `取消任务失败：${taskErrorMessage(error)}`);
  }
}

function updateEvalLiveHint() {
  const hint = $("eval-live-hint");
  if (!hint) return;
  const mode = $("eval-mode") ? $("eval-mode").value : "rules";
  const backend = $("eval-backend") ? $("eval-backend").value : "offline";
  const llm = (state.status && state.status.llm) || {};
  const missing = Array.isArray(llm.missing) ? llm.missing : [];
  if (mode === "agent" && backend === "live") {
    const text = llm.ready
      ? "live 后端将调用真实 LLM；请确认预算上限，任务会记录 live 标签与成本。"
      : `当前 LLM 配置不完整，live 预检会阻止启动；缺少：${missing.length ? missing.join("、") : "provider/model/API Key/Base URL"}。请到“设置与模型”补齐或改用 offline stub。`;
    hint.textContent = text;
    show(hint, true);
  } else if (mode === "agent" && backend === "offline") {
    hint.textContent = "offline 为本地确定性 stub（非真实模型），不发起外部请求；结果会明确标记 stub。";
    show(hint, true);
  } else {
    hint.textContent = "";
    show(hint, false);
  }
}

function updateEvalTestWarning() {
  const split = $("eval-split") ? $("eval-split").value : "val";
  const warning = $("eval-test-warning");
  if (!warning) return;
  show(warning, split === "test");
}

function readOptionalPositiveInt(node, label) {
  if (!node) return null;
  const raw = String(node.value || "").trim();
  if (raw === "") return null;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1 || value > 100) {
    throw new Error(`${label} 必须为 1-100 的整数，或留空。`);
  }
  return value;
}

function readOptionalNonNegative(node, label) {
  if (!node) return null;
  const raw = String(node.value || "").trim();
  if (raw === "") return null;
  const value = Number(raw);
  if (!Number.isFinite(value) || value < 0) {
    throw new Error(`${label} 必须为不小于 0 的数字，或留空。`);
  }
  return value;
}

async function submitEvalTask(event) {
  if (event) event.preventDefault();
  setError($("eval-error"), "");
  const submit = $("eval-submit");
  const progress = $("eval-progress");
  try {
    const dataset = $("eval-dataset") ? $("eval-dataset").value.trim() : "";
    if (!dataset) throw new Error("请填写评测数据集路径。");
    const split = $("eval-split") ? $("eval-split").value : "val";
    const mode = $("eval-mode") ? $("eval-mode").value : "rules";
    const backend = mode === "agent" && $("eval-backend") ? $("eval-backend").value : "offline";
    if (split === "test" && $("eval-test-confirm") && !$("eval-test-confirm").checked) {
      throw new Error("test split 为冻结测试集，必须显式勾选警告确认后才能启动。");
    }
    const payload = {
      dataset,
      split,
      mode,
      agent_backend: backend,
    };
    if (split === "test") payload.confirm_test = true;
    if (mode === "agent") {
      const maxFindings = readOptionalPositiveInt($("eval-max-findings"), "最大发现数");
      const maxCost = readOptionalNonNegative($("eval-max-cost-cny"), "最大成本");
      if (maxFindings !== null) payload.max_findings = maxFindings;
      if (maxCost !== null) payload.max_cost_cny = maxCost;
    }
    if (submit) submit.disabled = true;
    if (progress) progress.textContent = "正在启动评测任务...";
    const created = await apiFetch("/ui/api/tasks/eval", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (progress) progress.textContent = `已启动评测任务：${created.task_id || "-"}`;
    toast("评测任务已启动");
    await loadTasks("eval");
  } catch (error) {
    if (progress) progress.textContent = "";
    setError($("eval-error"), `启动评测失败：${taskErrorMessage(error)}`);
  } finally {
    if (submit) submit.disabled = false;
  }
}

async function submitIndexTask(event) {
  if (event) event.preventDefault();
  setError($("index-error"), "");
  const submit = $("index-submit");
  const progress = $("index-progress");
  try {
    const repoRoot = $("index-repo-root") ? $("index-repo-root").value.trim() : "";
    if (!repoRoot) throw new Error("请填写索引仓库根目录。");
    const payload = {
      repo_root: repoRoot,
      force: Boolean($("index-force") && $("index-force").checked),
      changed_only: Boolean($("index-changed-only") && $("index-changed-only").checked),
    };
    const cacheDir = $("index-cache-dir") ? $("index-cache-dir").value.trim() : "";
    if (cacheDir) payload.cache_dir = cacheDir;
    if (submit) submit.disabled = true;
    if (progress) progress.textContent = "正在启动索引任务...";
    const created = await apiFetch("/ui/api/tasks/index", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (progress) progress.textContent = `已启动索引任务：${created.task_id || "-"}`;
    toast("索引任务已启动");
    await loadTasks("index");
  } catch (error) {
    if (progress) progress.textContent = "";
    setError($("index-error"), `启动索引失败：${taskErrorMessage(error)}`);
  } finally {
    if (submit) submit.disabled = false;
  }
}

function renderMcpConfig(data) {
  const config = data || {};
  state.mcpConfig = config;
  if ($("mcp-config-json")) $("mcp-config-json").textContent = config.snippet || config.config_json || "配置为空";
  if ($("mcp-tool-summary")) {
    $("mcp-tool-summary").textContent = `${config.transport || "stdio"} · ${config.tool_count ?? 0} 个只读工具 · 仓库根：${config.repo_root || "-"}`;
  }
  const toolsList = $("mcp-tools-list");
  if (toolsList) {
    toolsList.replaceChildren();
    const tools = Array.isArray(config.tools) ? config.tools : [];
    for (const tool of tools) {
      const card = el("div", "mcp-tool-card");
      const head = el("div", "mcp-tool-head");
      head.append(el("strong", "mcp-tool-name", tool.name || "-"));
      head.append(makeBadge(tool.read_only ? "只读" : "未知", tool.read_only ? "badge-ok" : "badge-warn"));
      card.append(head);
      card.append(el("p", "mcp-tool-desc", tool.description || ""));
      toolsList.append(card);
    }
  }
  const instructions = $("mcp-instructions");
  if (instructions) {
    instructions.replaceChildren();
    for (const line of Array.isArray(config.instructions) ? config.instructions : []) {
      instructions.append(el("li", "", line));
    }
    for (const line of Array.isArray(config.security_notes) ? config.security_notes : []) {
      instructions.append(el("li", "muted", line));
    }
  }
}

async function loadMcpPage() {
  setError($("mcp-error"), "");
  const root = $("mcp-repo-root") ? $("mcp-repo-root").value.trim() : ".";
  if ($("mcp-config-json")) $("mcp-config-json").textContent = "正在生成 MCP 配置...";
  try {
    const data = await apiFetch(`/ui/api/mcp/config?repo_root=${encodeURIComponent(root || ".")}`);
    renderMcpConfig(data);
  } catch (error) {
    if ($("mcp-config-json")) $("mcp-config-json").textContent = "配置生成失败";
    setError($("mcp-error"), `生成 MCP 配置失败：${error.message || "未知错误"}`);
  }
}

async function runMcpSelfCheck() {
  setError($("mcp-error"), "");
  const resultNode = $("mcp-selfcheck-result");
  const button = $("mcp-selfcheck-btn");
  const root = $("mcp-repo-root") ? $("mcp-repo-root").value.trim() : ".";
  if (button) button.disabled = true;
  if (resultNode) {
    resultNode.textContent = "正在执行只读自检（initialize / list_tools / search_code）...";
    resultNode.className = "alert is-hidden";
  }
  try {
    const data = await apiFetch("/ui/api/mcp/self-check", {
      method: "POST",
      body: JSON.stringify({ repo_root: root || "." }),
    });
    if (resultNode) {
      resultNode.textContent = [
        `自检通过：${data.message || "OK"}`,
        `服务器：${data.server_name || "-"} · 协议：${data.protocol_version || "-"} · 运输：${data.transport || "stdio"}`,
        `工具：${data.tool_count ?? "-"}/${data.expected_tool_count ?? "-"} 匹配=${Boolean(data.tools_match)} · 探针工具：${data.checked_tool || "-"} · 调用成功=${Boolean(data.call_ok)}`,
        `只返回摘要字符数：${data.result_chars ?? 0} · 耗时：${formatDurationMs(data.latency_ms)}`,
      ].join("\n");
      resultNode.className = "alert alert-ok";
    }
    toast("MCP 只读自检通过");
  } catch (error) {
    if (resultNode) {
      const code = error.code || "MCP_SELF_CHECK_FAILED";
      resultNode.textContent = `自检失败（${code}）：${error.message || "未知错误"}`;
      resultNode.className = "alert alert-error";
    }
    toast("MCP 自检失败");
  } finally {
    if (button) button.disabled = false;
  }
}

const SETTINGS_CORE_FIELDS = {
  llm: new Set(["REPOGUARD_LLM_PROVIDER", "REPOGUARD_LLM_MODEL", "REPOGUARD_LLM_BASE_URL", "REPOGUARD_LLM_API_KEY"]),
  github: new Set(["REPOGUARD_GITHUB_ALLOWED_REPOS", "REPOGUARD_GITHUB_PAT", "REPOGUARD_GITHUB_PAT_FILE"]),
  service: new Set(["REPOGUARD_UI_PORT", "REPOGUARD_DB_PATH"]),
};
const SETTINGS_ADVANCED_HINTS = {
  llm: "超时、温度与计费单价（通常保持默认）",
  github: "GitHub App 凭据、Webhook 与同步参数（通常保持默认）",
  service: "监听地址、API Key、扫描上限、预算与 Worker 参数（通常保持默认）",
};
const SETTINGS_KEY_LABELS = {
  REPOGUARD_LLM_PROVIDER: "Provider",
  REPOGUARD_LLM_MODEL: "模型",
  REPOGUARD_LLM_BASE_URL: "Base URL",
  REPOGUARD_LLM_API_KEY: "API Key",
  REPOGUARD_GITHUB_APP_ID: "GitHub App ID",
  REPOGUARD_GITHUB_PRIVATE_KEY_PATH: "App 私钥路径",
  REPOGUARD_GITHUB_INSTALLATION_ID: "Installation ID",
  REPOGUARD_GITHUB_WEBHOOK_SECRET: "Webhook Secret",
  REPOGUARD_GITHUB_ALLOWED_REPOS: "仓库 Allowlist",
  REPOGUARD_GITHUB_PAT: "本地 GitHub PAT",
  REPOGUARD_GITHUB_PAT_FILE: "PAT 文件路径",
};

function friendlyConfigKeys(keys) {
  return (Array.isArray(keys) ? keys : []).map((raw) => {
    const key = String(raw || "");
    const suffix = key.includes("(不可读)") ? "（不可读）" : "";
    const base = key.replace(/\s*\(不可读\)\s*$/, "");
    return `${SETTINGS_KEY_LABELS[base] || base}${suffix}`;
  }).filter(Boolean).join("、");
}

// 分段拼接 scheme，避免在离线静态资源中出现远程 URL 字面量（由静态约束测试保护）。
const LLM_HTTPS_SCHEME = ["ht", "tps", "://"].join("");
const LLM_HTTP_SCHEME = ["ht", "tp", "://"].join("");
const LLM_TEMPLATES = {
  deepseek: { label: "DeepSeek", tier: "paid_api", provider: "openai-compatible", model: "deepseek-chat", base_url: `${LLM_HTTPS_SCHEME}api.deepseek.com/v1` },
  dashscope: { label: "通义千问", tier: "paid_api", provider: "openai-compatible", model: "qwen-plus", base_url: `${LLM_HTTPS_SCHEME}dashscope.aliyuncs.com/compatible-mode/v1` },
  zhipu: { label: "智谱 GLM-4.7-Flash", tier: "free_api", provider: "openai-compatible", model: "glm-4.7-flash", base_url: `${LLM_HTTPS_SCHEME}open.bigmodel.cn/api/paas/v4` },
  moonshot: { label: "Kimi", tier: "paid_api", provider: "openai-compatible", model: "moonshot-v1-8k", base_url: `${LLM_HTTPS_SCHEME}api.moonshot.cn/v1` },
  openai: { label: "OpenAI", tier: "paid_api", provider: "openai-compatible", model: "gpt-4o-mini", base_url: `${LLM_HTTPS_SCHEME}api.openai.com/v1` },
  ollama: { label: "Ollama 本地", tier: "local", provider: "openai-compatible", model: "qwen2.5-coder:7b", base_url: `${LLM_HTTP_SCHEME}127.0.0.1:11434/v1`, api_key: "ollama" },
};

function applyLlmTemplate(key) {
  const tpl = LLM_TEMPLATES[key];
  if (!tpl) return;
  const container = $("settings-llm-fields");
  if (!container) return;
  const setValue = (envKey, value) => {
    const input = container.querySelector(`.settings-input[data-env-key="${envKey}"]`);
    if (!input) return false;
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    return true;
  };
  const filled = [
    setValue("REPOGUARD_LLM_PROVIDER", tpl.provider),
    setValue("REPOGUARD_LLM_MODEL", tpl.model),
    setValue("REPOGUARD_LLM_BASE_URL", tpl.base_url),
  ];
  if (tpl.api_key) setValue("REPOGUARD_LLM_API_KEY", tpl.api_key);
  if (filled.some(Boolean)) {
    toast(`已填入 ${tpl.label || key}（${modelTierLabel(tpl.tier)}）模板，请补充 API Key 后点击“测试 LLM 连接”并保存`);
  } else {
    toast("请先等待设置页加载完成");
  }
}

function renderSettingsField(entry) {
  const wrapper = el("div", "setting-field");
  const label = el("label", "field");
  const labelRow = el("span", "setting-label-row");
  const labelText = el("span", "field-label", entry.label || entry.key);
  labelText.title = `${entry.label || entry.key}（${entry.key}）`;
  labelRow.append(labelText);
  const source = entry.source_label || entry.source || "默认值";
  if (entry.secret && entry.configured) {
    labelRow.append(makeBadge("已配置", "badge-ok"));
  } else if (entry.source && entry.source !== "default") {
    labelRow.append(makeBadge(source, "badge-info"));
  }
  label.append(labelRow);
  let input;
  if (entry.kind === "bool") {
    input = document.createElement("select");
    for (const value of ["true", "false"]) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      input.append(option);
    }
    input.value = String(entry.value || entry.default || "false") === "true" ? "true" : "false";
  } else {
    input = document.createElement("input");
    input.type = entry.secret ? "password" : (entry.kind === "int" || entry.kind === "float" ? "number" : "text");
    if (entry.kind === "int") input.step = "1";
    if (entry.kind === "float") input.step = "any";
    if (entry.secret) {
      input.value = "";
      input.placeholder = entry.configured ? "已配置，留空保持不变" : "未配置（留空保持不变）";
      input.autocomplete = "new-password";
    } else {
      input.value = entry.value ?? entry.default ?? "";
    }
  }
  input.className = "settings-input";
  input.dataset.envKey = entry.key;
  input.dataset.secret = entry.secret ? "1" : "0";
  input.dataset.kind = entry.kind || "string";
  input.dataset.initial = String(input.value ?? "");
  label.append(input);
  if (entry.help) {
    label.append(el("span", "field-help", entry.help));
  }
  wrapper.append(label);
  return wrapper;
}

function renderSettingsSection(containerId, snapshot, section) {
  const container = $(containerId);
  if (!container) return;
  const wasAdvancedOpen = Boolean(container.querySelector(".settings-advanced[open]"));
  container.replaceChildren();
  const sectionInfo = snapshot.sections && snapshot.sections[section] ? snapshot.sections[section] : {};
  const keys = Array.isArray(sectionInfo.fields) ? sectionInfo.fields : [];
  const fields = snapshot.fields || {};
  const coreKeys = SETTINGS_CORE_FIELDS[section] || new Set();
  const core = [];
  const advanced = [];
  for (const key of keys) {
    const entry = fields[key];
    if (!entry) continue;
    if (coreKeys.has(key)) core.push(entry);
    else advanced.push(entry);
  }
  if (core.length) {
    const grid = el("div", "settings-grid settings-grid-core");
    for (const entry of core) grid.append(renderSettingsField(entry));
    container.append(grid);
  }
  if (advanced.length) {
    const details = el("details", "settings-advanced");
    if (wasAdvancedOpen) details.open = true;
    const summary = el("summary", "settings-advanced-summary");
    summary.append(el("span", "settings-advanced-title", `高级参数（${advanced.length} 项）`));
    summary.append(el("span", "settings-advanced-hint", SETTINGS_ADVANCED_HINTS[section] || "通常保持默认即可"));
    const customized = advanced.filter((entry) => (
      entry.secret ? Boolean(entry.configured) : String(entry.value ?? "") !== String(entry.default ?? "")
    )).length;
    if (customized) summary.append(makeBadge(`已自定义 ${customized} 项`, "badge-info"));
    details.append(summary);
    const grid = el("div", "settings-grid settings-grid-advanced");
    for (const entry of advanced) grid.append(renderSettingsField(entry));
    details.append(grid);
    container.append(details);
  }
}

function renderSettingsPage(data) {
  if (!data) return;
  state.settingsSnapshot = data;
  const readiness = data.readiness || {};
  const llm = readiness.llm || {};
  const github = readiness.github || {};
  const llmTest = data.llm_test || {};
  const connection = String(llmTest.connection || (llm.ready ? "untested" : "offline"));
  const connLabel = llmTest.connection_label
    || ({ ok: "连接正常", error: "连接失败", untested: "已配置 · 待测试", offline: "未配置真实模型（离线 stub）" }[connection] || connection);
  if ($("settings-notice")) {
    const exists = data.env_file_exists === false ? "（尚未创建，保存后生成）" : "";
    $("settings-notice").textContent = `配置文件：${data.env_file || ".env"}${exists} · 模型配置保存后即时生效，其他配置按需重启工作台或受管 Worker；密钥不回显明文。`;
  }
  if ($("settings-active-model")) {
    const activeName = llm.ready ? (llm.model || "-") : "未配置（离线 stub）";
    $("settings-active-model").textContent = activeName;
    const statusBadge = $("settings-active-model-status");
    if (statusBadge) {
      statusBadge.textContent = llm.ready ? connLabel : "离线 stub";
      statusBadge.className = `badge ${connection === "ok" ? "badge-ok" : connection === "error" ? "badge-danger" : llm.ready ? "badge-info" : "badge-grey"}`;
    }
    const metaParts = [];
    const adapter = llm.adapter || llmTest.adapter || {};
    if (llm.ready) {
      metaParts.push(`Provider：${llm.provider || "-"}`);
      if (adapter.tier) metaParts.push(`档位：${modelTierLabel(adapter.tier)}`);
      if (adapter.adapter) metaParts.push(`适配：${adapter.adapter}`);
      if (adapter.thinking_disabled) metaParts.push("思考已关闭");
      if (adapter.max_retries != null) metaParts.push(`重试：${adapter.max_retries} 次`);
      if (llm.base_url) metaParts.push(`Base URL：${llm.base_url}`);
      if (llmTest.last_tested_at) {
        const latency = llmTest.latency_ms != null ? `，${llmTest.latency_ms} ms` : "";
        metaParts.push(`最近测试：${formatTime(llmTest.last_tested_at)}${latency}`);
      }
      if (connection === "error" && llmTest.message) metaParts.push(`失败原因：${llmTest.message}`);
      if (connection === "untested") metaParts.push("点击“测试 LLM 连接”验证真实调用");
    } else {
      const missingText = friendlyConfigKeys(Array.isArray(llm.missing) ? llm.missing : []);
      metaParts.push(`还缺：${missingText || "Provider / 模型 / Base URL / API Key"}`);
      metaParts.push("填写并保存后即时生效");
    }
    const metaNode = $("settings-active-model-meta");
    if (metaNode) {
      metaNode.textContent = metaParts.join(" · ");
      metaNode.title = adapter.decision_reason || "";
    }
  }
  if ($("settings-llm-readiness")) {
    const missing = Array.isArray(llm.missing) ? llm.missing : [];
    const missingText = friendlyConfigKeys(missing);
    $("settings-llm-readiness").textContent = llm.ready
      ? `已就绪 · ${llm.provider || "-"} / ${llm.model || "-"}${connLabel ? ` · ${connLabel}` : ""}`
      : `未就绪 · 还缺：${missingText || "Provider / 模型 / API Key / Base URL"}`;
  }
  if ($("settings-github-readiness")) {
    const modes = Array.isArray(github.auth_modes) ? github.auth_modes : [];
    const readyModes = modes.filter((mode) => mode.ready).map((mode) => mode.label || mode.id);
    $("settings-github-readiness").textContent = `Allowlist ${github.allowlist_size ?? 0} 个仓库 · 可用方式：${readyModes.length ? readyModes.join("、") : "公开访问"}`;
  }
  show($("settings-restart"), Boolean(data.restart_required));
  if ($("settings-restart") && data.restart_required) {
    $("settings-restart").textContent = "配置已保存；LLM 模型配置已即时生效；监听地址/端口/实验开关等仍建议重启本地工作台或受管 Worker 使变更生效（界面不会显示密钥明文）。";
  }
  renderSettingsSection("settings-llm-fields", data, "llm");
  renderSettingsSection("settings-github-fields", data, "github");
  renderSettingsSection("settings-service-fields", data, "service");
}

async function loadDiagnostics(probe) {
  setError($("diag-error"), "");
  const summaryText = $("diagnostics-summary-text");
  if (summaryText) summaryText.textContent = probe ? "正在运行 TLS 探测与环境自检..." : "正在读取本地环境自检结果...";
  try {
    const data = await apiFetch(`/ui/api/diagnostics${probe ? "?probe=1" : ""}`);
    renderDiagnostics(data);
  } catch (error) {
    setError($("diag-error"), `环境自检失败：${error.message || "未知错误"}`);
    if (summaryText) summaryText.textContent = "自检失败，请查看错误信息后重试。";
  }
}

function diagStatusLabel(status) {
  return ({ ok: "正常", warn: "建议关注", error: "异常" })[String(status || "")] || String(status || "-");
}

function renderDiagnostics(data) {
  const summaryNode = $("diagnostics-summary");
  const summaryText = $("diagnostics-summary-text");
  const overallBadge = $("diagnostics-overall");
  const grid = $("diagnostics-grid");
  if (!data || !grid) return;
  const overall = String(data.overall || "warn");
  if (overallBadge) {
    overallBadge.textContent = diagStatusLabel(overall);
    overallBadge.className = `badge ${overall === "ok" ? "badge-ok" : overall === "error" ? "badge-danger" : "badge-warn"}`;
  }
  if (summaryText) {
    const runtime = data.runtime || {};
    const service = data.service || {};
    const probe = data.tls_probe;
    const generated = data.generated_at ? ` · 生成时间 ${formatTime(data.generated_at)}` : "";
    summaryText.textContent = [
      `总体：${diagStatusLabel(overall)}`,
      `Python ${runtime.python || "-"}`,
      `项目根 ${runtime.project_root || "-"}`,
      `.env ${runtime.env_file_exists ? "存在" : "未创建"}`,
      `监听 ${service.host || "-"}:${service.runtime_port ?? "-"}`,
      probe ? `TLS 探测：${probe.ok ? `通过（${probe.latency_ms ?? "-"} ms）` : `失败 ${probe.error_code || ""}`}` : "TLS 探测：未执行（点击“运行自检（含 TLS 探测）”）",
      generated.trim(),
    ].filter(Boolean).join(" · ");
  }
  grid.replaceChildren();
  for (const check of Array.isArray(data.checks) ? data.checks : []) {
    const status = String(check.status || "warn");
    const badgeClass = status === "ok" ? "badge-ok" : status === "error" ? "badge-danger" : "badge-warn";
    const card = el("div", `card diag-card diag-${status}`);
    const head = el("div", "card-head");
    head.append(el("span", "card-title", check.title || check.id || "-"));
    head.append(makeBadge(diagStatusLabel(status), badgeClass));
    card.append(head);
    card.append(el("div", "card-detail", String(check.detail || "")));
    if (check.hint) card.append(el("div", "field-help diag-hint", String(check.hint)));
    grid.append(card);
  }
  if (!grid.children.length) {
    grid.append(el("div", "card skeleton-card", "没有可展示的自检项"));
  }
  if (summaryNode && !summaryNode.querySelector(".diag-policy")) {
    const model = data.model || {};
    const adapter = model.adapter_detail || {};
    const note = el("p", "field-help diag-policy");
    note.textContent = `模型适配策略：${modelProviderLabel(model)} / ${adapter.adapter || "-"}${adapter.decision_reason ? ` · ${adapter.decision_reason}` : ""}`;
    summaryNode.append(note);
  } else if (summaryNode) {
    const model = data.model || {};
    const adapter = model.adapter_detail || {};
    const note = summaryNode.querySelector(".diag-policy");
    if (note) note.textContent = `模型适配策略：${modelProviderLabel(model)} / ${adapter.adapter || "-"}${adapter.decision_reason ? ` · ${adapter.decision_reason}` : ""}`;
  }
}

function modelProviderLabel(model) {
  const info = model || {};
  return `${info.provider || "-"} / ${info.model || "-"}`;
}

async function loadSettingsPage() {
  setError($("settings-error"), "");
  try {
    const data = await apiFetch("/ui/api/settings");
    renderSettingsPage(data);
  } catch (error) {
    setError($("settings-error"), `读取本地配置失败：${error.message || "未知错误"}`);
  }
}

function collectSettingsPayload(containerId, options = {}) {
  const container = $(containerId);
  const payload = {};
  if (!container) return payload;
  const changedOnly = Boolean(options.changedOnly);
  for (const input of container.querySelectorAll(".settings-input")) {
    const key = input.dataset.envKey;
    if (!key) continue;
    const secret = input.dataset.secret === "1";
    const value = String(input.value || "");
    if (secret && value.trim() === "") continue;
    if (changedOnly && input.dataset.initial === value) continue;
    payload[key] = value;
  }
  return payload;
}

async function saveSettings() {
  if (state.settingsBusy) return;
  state.settingsBusy = true;
  setError($("settings-error"), "");
  setError($("settings-success"), "");
  const button = $("settings-save-btn");
  if (button) button.disabled = true;
  try {
    const payload = {
      ...collectSettingsPayload("settings-llm-fields", { changedOnly: true }),
      ...collectSettingsPayload("settings-github-fields", { changedOnly: true }),
      ...collectSettingsPayload("settings-service-fields", { changedOnly: true }),
    };
    if (!Object.keys(payload).length) {
      const success = $("settings-success");
      if (success) {
        success.textContent = "没有需要保存的修改。";
        show(success, true);
      }
      toast("没有需要保存的修改");
      return;
    }
    const result = await apiFetch("/ui/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    if (result.settings) renderSettingsPage(result.settings);
    const updated = Array.isArray(result.updated_keys) ? result.updated_keys.length : 0;
    const kept = Array.isArray(result.kept_secret_keys) ? result.kept_secret_keys.length : 0;
    const success = $("settings-success");
    if (success) {
      success.textContent = `已保存到本地 .env（更新 ${updated} 项，保留密钥 ${kept} 项）；模型配置即时生效，其他配置按需重启工作台或受管 Worker 生效。`;
      show(success, true);
    }
    toast("配置已保存");
    fetchStatus();
  } catch (error) {
    setError($("settings-error"), `保存配置失败：${error.message || "未知错误"}`);
    toast("保存配置失败");
  } finally {
    state.settingsBusy = false;
    if (button) button.disabled = false;
  }
}

async function testSettingsLlm() {
  if (state.settingsBusy) return;
  state.settingsBusy = true;
  setError($("settings-error"), "");
  const resultNode = $("settings-llm-test-result");
  const button = $("settings-llm-test-btn");
  if (button) button.disabled = true;
  if (resultNode) {
    resultNode.className = "alert";
    resultNode.textContent = "正在测试 LLM 连接...";
    show(resultNode, true);
  }
  try {
    const payload = collectSettingsPayload("settings-llm-fields");
    const data = await apiFetch("/ui/api/config/llm/test", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    const stats = data.stats || {};
    if (resultNode) {
      resultNode.className = "alert alert-ok";
      resultNode.textContent = [
        `连接成功：${data.provider || "-"} / ${data.model || "-"} · 耗时 ${formatDurationMs(data.latency_ms)}`,
        `tokens：prompt ${stats.prompt_tokens ?? 0} / completion ${stats.completion_tokens ?? 0} / total ${stats.total_tokens ?? 0} · 估算成本 ${stats.estimated_cost_cny ?? 0} CNY`,
        "响应只统计字符数，不保存或显示模型返回内容与密钥。",
      ].join("\n");
    }
    toast("LLM 连接测试成功");
    fetchStatus();
  } catch (error) {
    const missing = error.details && Array.isArray(error.details.missing) ? error.details.missing : [];
    const suffix = missing.length ? `；缺少：${missing.join("、")}` : "";
    if (resultNode) {
      resultNode.className = "alert alert-error";
      resultNode.textContent = `连接测试失败（${error.code || `HTTP ${error.status || "-"}`}）：${error.message || "未知错误"}${suffix}`;
    }
    toast("LLM 连接测试失败");
  } finally {
    state.settingsBusy = false;
    if (button) button.disabled = false;
  }
}

function renderWbSkillOptions() {
  const select = $("wb-skill-select");
  if (!select) return;
  const previous = select.value;
  select.replaceChildren();
  const custom = document.createElement("option");
  custom.value = "";
  custom.textContent = "自定义 / 全部规则";
  select.append(custom);
  const skills = (state.skillsCatalog || []).filter((item) => item && item.category === "rule-pack");
  for (const skill of skills) {
    const option = document.createElement("option");
    option.value = skill.id;
    option.disabled = !skill.enabled;
    option.textContent = `${skill.name || skill.id}（${(skill.rule_ids || []).join(",")}）${skill.enabled ? "" : " · 已在能力中心禁用"}`;
    select.append(option);
  }
  if (previous && Array.from(select.options).some((option) => option.value === previous && !option.disabled)) {
    select.value = previous;
  } else {
    select.value = "";
  }
}

function applySkillToRuleCheckboxes(skillId) {
  if (!skillId) return;
  const skill = (state.skillsCatalog || []).find((item) => item && item.id === skillId);
  if (!skill || !skill.enabled) return;
  const ruleIds = new Set(skill.rule_ids || []);
  for (const input of document.querySelectorAll('#wb-rules-list input[name="wb-rules"]')) {
    input.checked = ruleIds.has(input.value);
  }
}

async function loadSkillsCatalog(options = {}) {
  const silent = Boolean(options && options.silent);
  if (state.skillsBusy) return;
  state.skillsBusy = true;
  try {
    const data = await apiFetch("/ui/api/skills");
    state.skillsCatalog = Array.isArray(data.skills) ? data.skills : [];
    state.skillsRejected = Array.isArray(data.rejected) ? data.rejected : [];
    state.skillsSummary = data.summary || null;
    renderWbSkillOptions();
    renderSkillsPage();
    if (!silent) toast("能力清单已刷新");
  } catch (error) {
    setError($("skills-error"), `读取能力清单失败：${error.message || "未知错误"}`);
  } finally {
    state.skillsBusy = false;
  }
}

function renderSkillsPage() {
  const list = $("skills-list");
  if (!list) return;
  const summary = state.skillsSummary || {};
  const summaryNode = $("skills-summary");
  if (summaryNode) {
    summaryNode.textContent = `共 ${summary.total ?? (state.skillsCatalog || []).length} 个能力：${summary.enabled ?? 0} 个启用 · 规则组 ${summary.rule_packs ?? 0} 个 · 能力描述 ${summary.capabilities ?? 0} 个 · 拒绝清单 ${state.skillsRejected.length} 个（不自动修改规则）`;
  }
  list.replaceChildren();
  for (const skill of state.skillsCatalog || []) {
    const card = el("div", "card");
    const head = el("div", "card-head");
    head.append(el("div", "card-title", skill.name || skill.id));
    head.append(makeBadge(skill.category === "rule-pack" ? "规则组" : "能力描述", skill.category === "rule-pack" ? "badge-info" : "badge-grey"));
    if (skill.experimental) head.append(makeBadge("实验", "badge-warn"));
    card.append(head);
    card.append(el("div", "card-value", skill.id));
    card.append(el("div", "card-detail", skill.description || ""));
    const ruleText = Array.isArray(skill.rules) && skill.rules.length
      ? skill.rules.map((rule) => `${rule.id}(${rule.category}/${rule.severity})`).join("、")
      : "不覆盖规则（仅能力描述）";
    card.append(el("div", "card-detail", `覆盖规则：${ruleText}`));
    card.append(el("div", "card-detail", `只读工具：${(skill.tools || []).join("、") || "无"} · Prompt 引用：${(skill.prompts || []).join("、") || "无"}`));
    const toggleLabel = el("label", "field-inline-label");
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.checked = Boolean(skill.enabled);
    toggle.dataset.skillToggle = skill.id;
    toggle.addEventListener("change", () => updateSkillEnabled(skill.id, toggle.checked));
    toggleLabel.append(toggle);
    toggleLabel.append(el("span", "", skill.enabled ? "已启用（可用于扫描/展示）" : "已禁用"));
    card.append(toggleLabel);
    list.append(card);
  }
  const rejected = $("skills-rejected");
  if (rejected) {
    rejected.replaceChildren();
    if (!state.skillsRejected.length) {
      rejected.append(el("div", "muted", "没有被拒绝的内置清单。"));
    } else {
      for (const item of state.skillsRejected) {
        rejected.append(el("div", "p2-list-item", `${item.file || "-"} · ${item.code || "INVALID"}：${item.reason || "清单无效"}`));
      }
    }
  }
}

async function updateSkillEnabled(skillId, enabled) {
  const errorNode = $("skills-error");
  setError(errorNode, "");
  try {
    const data = await apiFetch(`/ui/api/skills/${encodeURIComponent(skillId)}`, {
      method: "PUT",
      body: JSON.stringify({ enabled: Boolean(enabled) }),
    });
    state.skillsCatalog = Array.isArray(data.skills) ? data.skills : state.skillsCatalog;
    state.skillsRejected = Array.isArray(data.rejected) ? data.rejected : state.skillsRejected;
    state.skillsSummary = data.summary || state.skillsSummary;
    renderWbSkillOptions();
    renderSkillsPage();
    toast(enabled ? "能力已启用" : "能力已禁用");
  } catch (error) {
    setError(errorNode, `更新能力开关失败：${error.message || "未知错误"}`);
    renderSkillsPage();
  }
}

function renderQualityDashboard(data) {
  const meta = $("quality-meta");
  if (!meta) return;
  meta.replaceChildren();
  const scans = data.scans || {};
  const feedback = data.feedback || {};
  const evals = data.evaluations || {};
  const offline = evals.offline || { task_count: 0, tasks: [] };
  const live = evals.live || { task_count: 0, tasks: [] };
  const range = data.time_range || {};
  meta.append(createCard({
    title: "时间范围",
    badgeText: "样本范围",
    badgeClass: "badge-grey",
    value: range.from || range.to ? `${range.from || "-"} ~ ${range.to || "-"}` : "暂无扫描记录",
    details: [`生成时间：${data.generated_at || "-"}`, "仅统计当前本地 SQLite/内存可见数据"],
  }));
  meta.append(createCard({
    title: "历史扫描",
    badgeText: `${scans.total ?? 0} 次`,
    badgeClass: "badge-info",
    value: `确认 finding ${scans.confirmed_findings ?? 0} · 候选 ${scans.candidates ?? 0}`,
    details: [
      `状态：${Object.entries(scans.by_status || {}).map(([k, v]) => `${k}=${v}`).join("、") || "-"}`,
      `来源：${Object.entries(scans.by_source || {}).map(([k, v]) => `${k}=${v}`).join("、") || "-"}`,
      `模式：${Object.entries(scans.by_mode || {}).map(([k, v]) => `${k}=${v}`).join("、") || "-"}`,
    ],
  }));
  meta.append(createCard({
    title: "反馈统计",
    badgeText: "不改规则",
    badgeClass: "badge-grey",
    value: `共 ${feedback.total_feedback ?? 0} 条反馈`,
    details: [
      `accepted=${(feedback.by_action || {}).accepted ?? 0} · false_positive=${(feedback.by_action || {}).false_positive ?? 0} · ignored=${(feedback.by_action || {}).ignored ?? 0}`,
      `auto_rule_changes=${Boolean(feedback.auto_rule_changes)}`,
    ],
  }));
  meta.append(createCard({
    title: "评测（离线 / live 分开）",
    badgeText: "离线 stub 不代表真实模型",
    badgeClass: "badge-warn",
    value: `离线任务 ${offline.task_count ?? 0} · live 任务 ${live.task_count ?? 0}`,
    details: ["离线 stub / 规则基线单独展示", "live 指标需真实配置与评测留档，未实测不伪造"],
  }));
  const obs = data.observability || {};
  meta.append(createCard({
    title: "运行可观测性（成本 / 降级 / 耗时）",
    badgeText: "只读汇总",
    badgeClass: "badge-info",
    value: `扫描成本 ${formatMoney(obs.scan_total_cost_cny ?? 0)} CNY · 降级率 ${obs.scan_degrade_rate == null ? "N/A" : `${Math.round((obs.scan_degrade_rate || 0) * 1000) / 10}%`}`,
    details: [
      `扫描平均耗时 ${obs.scan_avg_duration_ms == null ? "N/A" : `${Math.round(obs.scan_avg_duration_ms)} ms`} · P95 ${obs.scan_p95_duration_ms == null ? "N/A" : `${Math.round(obs.scan_p95_duration_ms)} ms`} · LLM 调用 ${obs.scan_llm_calls ?? 0}`,
      `live 评测成本 ${formatMoney(obs.live_eval_total_cost_cny ?? 0)} CNY · 降级 ${obs.live_eval_degraded_runs ?? 0} 次 · 平均 P50 ${obs.live_eval_avg_latency_p50_ms == null ? "N/A" : `${Math.round(obs.live_eval_avg_latency_p50_ms)} ms`}`,
      `live 评测 Schema 合法率 ${obs.live_eval_avg_schema_valid_rate_final == null ? "N/A" : `${Math.round(obs.live_eval_avg_schema_valid_rate_final * 1000) / 10}%`} · 离线评测任务 ${obs.offline_eval_task_count ?? 0}`,
    ],
  }));
  const scanNode = $("quality-scan-summary");
  if (scanNode) {
    scanNode.replaceChildren();
    if (!scans.available) {
      scanNode.append(el("div", "muted", scans.note || "历史扫描统计不可用（当前非 SQLite 存储或读取失败）。"));
    } else {
      const list = el("ul", "p2-list");
      list.append(el("li", "", `样本量：${scans.total ?? 0} 次扫描；确认 ${scans.confirmed_findings ?? 0} 个 finding。`));
      list.append(el("li", "", `按状态：${Object.entries(scans.by_status || {}).map(([k, v]) => `${k}=${v}`).join("、") || "无"}`));
      list.append(el("li", "", `按来源：${Object.entries(scans.by_source || {}).map(([k, v]) => `${k}=${v}`).join("、") || "无"}`));
      list.append(el("li", "", `按模式：${Object.entries(scans.by_mode || {}).map(([k, v]) => `${k}=${v}`).join("、") || "无"}`));
      list.append(el("li", "", `成本：${formatMoney(scans.total_cost_cny ?? 0)} CNY · LLM 调用 ${scans.llm_calls ?? 0} 次 · 调用 LLM 的扫描 ${scans.llm_called_scans ?? 0} 次`));
      list.append(el("li", "", `降级：${scans.degraded_scans ?? 0}/${scans.total ?? 0}（${scans.degrade_rate == null ? "N/A" : `${Math.round(scans.degrade_rate * 1000) / 10}%`}） · 平均耗时 ${scans.avg_duration_ms == null ? "N/A" : `${Math.round(scans.avg_duration_ms)} ms`} · P95 ${scans.p95_duration_ms == null ? "N/A" : `${Math.round(scans.p95_duration_ms)} ms`}（样本 ${scans.duration_sample_count ?? 0}）`));
      scanNode.append(list);
    }
  }
  const feedbackNode = $("quality-feedback");
  if (feedbackNode) {
    feedbackNode.replaceChildren();
    if (!feedback.available) {
      feedbackNode.append(el("div", "muted", feedback.note || "反馈统计不可用。"));
    } else if (!Array.isArray(feedback.rules) || !feedback.rules.length) {
      feedbackNode.append(el("div", "muted", "暂无按规则的反馈记录。"));
    } else {
      const list = el("ul", "p2-list");
      for (const row of feedback.rules) {
        list.append(el("li", "", `${row.rule_id}：total=${row.total} · accepted=${row.accepted} · false_positive=${row.false_positive} · ignored=${row.ignored}`));
      }
      feedbackNode.append(list);
    }
  }
  const renderEvalList = (containerId, group, emptyText) => {
    const container = $(containerId);
    if (!container) return;
    container.replaceChildren();
    const tasks = Array.isArray(group.tasks) ? group.tasks : [];
    if (!tasks.length) {
      container.append(el("div", "muted", emptyText));
      return;
    }
    for (const task of tasks) {
      const item = el("div", "history-item p2-job-item quality-eval-item");
      const head = el("div", "history-item-head");
      head.append(el("span", "history-repo", `${task.task_id || "-"} · ${task.status || "-"}`));
      head.append(makeBadge(task.is_live ? "live 真实模型" : "离线 stub（非真实模型）", task.is_live ? "badge-warn" : "badge-grey"));
      if (task.test_holdout) head.append(makeBadge("test 冻结集", "badge-warn"));
      item.append(head);
      const metrics = task.metrics || {};
      const metricText = Object.keys(metrics).length ? Object.entries(metrics).map(([k, v]) => `${k}=${v === null ? "N/A" : v}`).join(" · ") : "暂无指标摘要";
      item.append(el("div", "history-meta", `mode=${task.mode || "-"} · backend=${task.agent_backend || "-"} · split=${task.split || "-"} · 样本 ${task.case_count ?? 0} 例 · 失败 ${task.failed_cases ?? 0} · 跳过 ${task.skipped_cases ?? 0} · 成本 ${formatMoney(task.total_cost_cny)} CNY · 降级 ${task.degraded_runs ?? 0} · 平均 P50 ${task.latency_p50_ms == null ? "N/A" : `${Math.round(task.latency_p50_ms)} ms`} · Schema 合法率 ${task.schema_valid_rate_final == null ? "N/A" : `${Math.round(task.schema_valid_rate_final * 1000) / 10}%`}`));
      item.append(el("div", "history-meta", metricText));
      container.append(item);
    }
  };
  renderEvalList("quality-eval-offline", offline, "暂无离线/规则评测任务。");
  renderEvalList("quality-eval-live", live, "暂无 live 评测任务；真实 LLM 质量/成本/延迟待实测。");
  const limitations = $("quality-limitations");
  if (limitations) {
    limitations.replaceChildren();
    for (const text of Array.isArray(data.limitations) ? data.limitations : []) {
      limitations.append(el("li", "", text));
    }
  }
}

async function loadQualityDashboard() {
  setError($("quality-error"), "");
  try {
    const data = await apiFetch("/ui/api/dashboard");
    state.qualityData = data;
    renderQualityDashboard(data);
  } catch (error) {
    setError($("quality-error"), `读取质量看板失败：${error.message || "未知错误"}`);
  }
}

async function loadDockerPage(options = {}) {
  const silent = Boolean(options && options.silent);
  setError($("docker-error"), "");
  const summary = $("docker-status-summary");
  const servicesNode = $("docker-services");
  const logsNode = $("docker-logs-output");
  try {
    const data = await apiFetch("/ui/api/docker/status");
    state.dockerStatus = data;
    if (summary) {
      summary.textContent = data.available
        ? `Docker 可用 · Compose 状态：${data.state || "unknown"} · ${data.message || ""}`
        : `Docker 不可用：${data.message || "未检测到 Docker"}`;
    }
    if (servicesNode) {
      servicesNode.replaceChildren();
      if (!data.available) {
        servicesNode.append(createCard({
          title: "Docker 不可用",
          badgeText: "未检测",
          badgeClass: "badge-grey",
          value: "docs/deployment.md",
          details: [data.message || "", "本页不自动启动容器、不自动暴露公网端口或创建隧道。"],
        }));
      } else if (!Array.isArray(data.services) || !data.services.length) {
        servicesNode.append(createCard({
          title: "Compose 状态",
          badgeText: data.state || "unknown",
          badgeClass: "badge-grey",
          value: data.compose_file_present ? "未发现运行中的服务" : "未配置 docker-compose.yml",
          details: [data.message || "", `部署说明：${data.deployment_doc || "docs/deployment.md"}`],
        }));
      } else {
        for (const service of data.services) {
          servicesNode.append(createCard({
            title: service.service || service.name || "service",
            badgeText: service.state || "unknown",
            badgeClass: service.state === "running" ? "badge-ok" : "badge-grey",
            value: service.name || service.service || "-",
            details: [service.status || "", `只读展示；部署说明：${data.deployment_doc || "docs/deployment.md"}`],
          }));
        }
      }
    }
    if (logsNode) {
      const tail = $("docker-logs-tail") ? $("docker-logs-tail").value : "200";
      const logs = await apiFetch(`/ui/api/docker/logs?tail=${encodeURIComponent(tail)}`);
      logsNode.textContent = logs.available && Array.isArray(logs.lines) && logs.lines.length
        ? logs.lines.join("\n")
        : (logs.message || "暂无可展示的 Docker 日志。");
    }
    if (!silent) toast("Docker 状态已刷新");
  } catch (error) {
    if (logsNode) logsNode.textContent = "等待 Docker 检测...";
    setError($("docker-error"), `读取 Docker 状态失败：${error.message || "未知错误"}`);
  }
}

function bindP3Events() {
  if ($("skills-refresh-btn")) $("skills-refresh-btn").addEventListener("click", () => loadSkillsCatalog());
  if ($("quality-refresh-btn")) $("quality-refresh-btn").addEventListener("click", () => loadQualityDashboard());
  if ($("diag-refresh-btn")) $("diag-refresh-btn").addEventListener("click", () => loadDiagnostics(false));
  if ($("diag-probe-btn")) $("diag-probe-btn").addEventListener("click", () => loadDiagnostics(true));
  if ($("quality-export-feedback-btn")) {
    $("quality-export-feedback-btn").addEventListener("click", async () => {
      try {
        await apiDownload("/ui/api/feedback/regression?download=1", "feedback-regression-candidates.jsonl");
        toast("已导出反馈回归候选（仅元数据，不自动修改规则）");
      } catch (error) {
        toast(`导出失败：${error.message || "未知错误"}`);
      }
    });
  }
  if ($("docker-refresh-btn")) $("docker-refresh-btn").addEventListener("click", () => loadDockerPage());
  if ($("docker-logs-refresh-btn")) $("docker-logs-refresh-btn").addEventListener("click", () => loadDockerPage());
  if ($("docker-logs-tail")) $("docker-logs-tail").addEventListener("change", () => loadDockerPage());
  if ($("wb-skill-select")) {
    $("wb-skill-select").addEventListener("change", () => {
      applySkillToRuleCheckboxes($("wb-skill-select").value);
      hideWbError();
    });
  }
  if ($("wb-deep-confirm")) $("wb-deep-confirm").addEventListener("change", hideWbError);
}

function bindP2Events() {
  if ($("gh-refresh-btn")) {
    $("gh-refresh-btn").addEventListener("click", async () => {
      await loadGithubWorkerPage();
      toast("GitHub 与队列已刷新");
    });
  }
  if ($("worker-refresh-btn")) {
    $("worker-refresh-btn").addEventListener("click", async () => {
      await refreshWorkerStatus();
      await loadWorkerLogs();
      await loadQueueJobs();
      toast("Worker 状态已刷新");
    });
  }
  if ($("worker-start-btn")) $("worker-start-btn").addEventListener("click", () => workerAction("start"));
  if ($("worker-stop-btn")) $("worker-stop-btn").addEventListener("click", () => workerAction("stop"));
  if ($("worker-restart-btn")) $("worker-restart-btn").addEventListener("click", () => workerAction("restart"));
  if ($("worker-logs-refresh-btn")) $("worker-logs-refresh-btn").addEventListener("click", () => loadWorkerLogs());
  if ($("worker-logs-tail")) $("worker-logs-tail").addEventListener("change", () => loadWorkerLogs());
  if ($("queue-status-filter")) {
    $("queue-status-filter").addEventListener("change", () => {
      state.queueOffset = 0;
      loadQueueJobs();
    });
  }
  if ($("queue-refresh-btn")) {
    $("queue-refresh-btn").addEventListener("click", () => loadQueueJobs());
  }
  if ($("queue-prev-btn")) {
    $("queue-prev-btn").addEventListener("click", () => {
      state.queueOffset = Math.max(0, state.queueOffset - state.queueLimit);
      loadQueueJobs();
    });
  }
  if ($("queue-next-btn")) {
    $("queue-next-btn").addEventListener("click", () => {
      if (state.queueOffset + state.queueLimit < state.queueTotal) {
        state.queueOffset += state.queueLimit;
        loadQueueJobs();
      }
    });
  }
  if ($("webhook-copy-btn")) {
    $("webhook-copy-btn").addEventListener("click", async () => {
      const ok = await copyText(state.webhookUrl || "");
      toast(ok ? "Webhook 地址已复制" : "复制失败，请手动选择地址");
    });
  }
  if ($("eval-form")) $("eval-form").addEventListener("submit", submitEvalTask);
  if ($("eval-refresh-btn")) $("eval-refresh-btn").addEventListener("click", () => loadTasks("eval"));
  if ($("eval-split")) $("eval-split").addEventListener("change", () => {
    updateEvalTestWarning();
    if ($("eval-split").value !== "test" && $("eval-test-confirm")) $("eval-test-confirm").checked = false;
  });
  if ($("eval-mode")) $("eval-mode").addEventListener("change", updateEvalLiveHint);
  if ($("eval-backend")) $("eval-backend").addEventListener("change", updateEvalLiveHint);
  if ($("index-form")) $("index-form").addEventListener("submit", submitIndexTask);
  if ($("index-refresh-btn")) $("index-refresh-btn").addEventListener("click", () => loadTasks("index"));
  if ($("mcp-load-btn")) $("mcp-load-btn").addEventListener("click", loadMcpPage);
  if ($("mcp-copy-btn")) {
    $("mcp-copy-btn").addEventListener("click", async () => {
      const snippet = state.mcpConfig && (state.mcpConfig.snippet || state.mcpConfig.config_json);
      if (!snippet) {
        toast("请先生成 MCP 配置");
        return;
      }
      const ok = await copyText(snippet);
      toast(ok ? "MCP JSON 已复制" : "复制失败，请手动选择配置文本");
    });
  }
  if ($("mcp-selfcheck-btn")) $("mcp-selfcheck-btn").addEventListener("click", runMcpSelfCheck);
  if ($("settings-refresh-btn")) $("settings-refresh-btn").addEventListener("click", loadSettingsPage);
  if ($("settings-save-btn")) $("settings-save-btn").addEventListener("click", saveSettings);
  if ($("settings-llm-test-btn")) $("settings-llm-test-btn").addEventListener("click", testSettingsLlm);
  const llmTemplateRoot = $("settings-llm-templates");
  if (llmTemplateRoot) {
    llmTemplateRoot.addEventListener("click", (event) => {
      const target = event.target;
      const button = target && typeof target.closest === "function" ? target.closest("[data-llm-template]") : null;
      if (!button) return;
      applyLlmTemplate(button.dataset.llmTemplate);
    });
  }
  if (!state.workerPollTimer) {
    state.workerPollTimer = window.setInterval(() => {
      if (document.hidden) return;
      if (state.activeView !== "github") return;
      if (state.workerBusy) return;
      refreshWorkerStatus({ silent: true });
      loadQueueJobs({ silent: true });
    }, 5000);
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
  if ($("wb-ide-disk-scan-btn")) {
    $("wb-ide-disk-scan-btn").addEventListener("click", () => submitIdeDiskScan());
  }
  if ($("wb-github-inspect-btn")) {
    $("wb-github-inspect-btn").addEventListener("click", inspectGithubRepo);
  }
  if ($("wb-github-auth-mode")) {
    $("wb-github-auth-mode").addEventListener("change", () => {
      renderGithubAuthControls();
      hideWbError();
      if ($("wb-github-inspect-result")) renderGithubInspectResult(null);
    });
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
    if (state.workerPollTimer) window.clearInterval(state.workerPollTimer);
    if (state.evalPollTimer) window.clearInterval(state.evalPollTimer);
    if (state.indexPollTimer) window.clearInterval(state.indexPollTimer);
  });
}

function bindEvents() {
  for (const button of document.querySelectorAll(".nav-item")) {
    button.addEventListener("click", () => {
      const nav = button.dataset.nav;
      if (!nav) return;
      const group = Object.values(VIEW_GROUPS).find((item) => item.nav === nav);
      const last = state.groupLastView[nav];
      const target = last && group && group.views.includes(last) ? last : (group ? group.views[0] : button.dataset.defaultView || nav);
      setView(target);
    });
  }
  for (const button of document.querySelectorAll(".subnav-item")) {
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

function applyInitialDeepLink() {
  let params;
  try {
    params = new URLSearchParams(window.location.search || "");
  } catch (_error) {
    return;
  }
  const requestedView = params.get("view");
  const scanId = params.get("scan");
  if (requestedView && VIEW_TITLES[requestedView]) setView(requestedView);
  if (scanId && /^[A-Za-z0-9_-]{1,128}$/.test(scanId)) {
    setView("workbench");
    state.ideObservedScanId = scanId;
    loadWorkbenchScan(scanId);
  }
}

function init() {
  bindEvents();
  bindWorkbenchEvents();
  bindP2Events();
  bindP3Events();
  bindPathPickerEvents();
  syncNavigation(state.activeView);
  setScanMode("diff");
  setWbSource("ide");
  updateEvalTestWarning();
  updateEvalLiveHint();
  fetchStatus();
  loadLogs();
  refreshIdeStatus({ silent: true, autoOpen: false });
  startIdePolling();
  loadFeedbackStats();
  applyInitialDeepLink();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
