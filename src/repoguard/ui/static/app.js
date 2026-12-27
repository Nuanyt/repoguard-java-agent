const UI_HEADER = { "X-RepoGuard-UI": "1" };
const VIEW_TITLES = {
  dashboard: ["启动中心", "查看服务、模型、存储与扫描能力状态"],
  scan: ["代码扫描", "审查本次提供的 diff 或本地 git 提交范围"],
  history: ["历史记录", "查看已保存的审查报告摘要"],
  report: ["报告详情", "完整发现、证据与导出"],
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
  try {
    const contentType = response.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      const data = await response.json();
      if (data && data.error) {
        if (data.error.code) code = String(data.error.code);
        if (data.error.message) message = String(data.error.message);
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
  } else if (view === "history") {
    loadHistory();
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

  cards.append(
    createCard({
      title: "审查存储",
      badgeText: database.available ? "可用" : "不可用",
      badgeClass: database.available ? "badge-ok" : "badge-danger",
      value: database.backend === "sqlite" ? "SQLite" : database.backend === "memory" ? "内存存储" : database.backend || "-",
      details: [
        `已保存报告：${formatValue(database.reviews, " 条")}`,
        database.backend === "sqlite" ? "报告持久化到本地数据库，重启后仍可查看。" : "内存模式重启后历史记录会丢失。",
      ],
    }),
  );

  cards.append(
    createCard({
      title: "大模型模式",
      badgeText: model.live_configured ? "真实 LLM" : "离线 stub",
      badgeClass: model.live_configured ? "badge-ok" : "badge-grey",
      value: model.name || "deterministic-offline-stub",
      details: [
        `provider：${model.provider || "offline-stub"}`,
        model.live_configured ? "已检测到真实模型配置；勾选后才会调用外部模型。" : "未启用真实 LLM；默认使用本地确定性离线审查。",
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
        "P0 仅展示状态，不读取或修改凭据。",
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
        "P0 不支持界面启停 Worker；请使用 repoguard worker 命令。",
      ],
    }),
  );

  cards.append(
    createCard({
      title: "当前可用能力",
      badgeText: "P0",
      badgeClass: "badge-grey",
      value: "diff / git 范围审查",
      details: [
        "支持：上传/粘贴 diff、本地 git 范围、历史记录、报告详情与 JSON/Markdown 导出。",
        "暂未开放：文件夹整体扫描、IDE 桥接、GitHub 仓库在线扫描（P1/P2）。",
      ],
    }),
  );
}

function renderRules(rules) {
  const container = $("rules-list");
  container.replaceChildren();
  if (!Array.isArray(rules) || rules.length === 0) {
    container.append(el("span", "muted", "暂无可用规则。"));
    return;
  }
  for (const rule of rules) {
    const label = el("label", "rule-item");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = "rules";
    checkbox.value = rule.id;
    checkbox.checked = true;
    label.append(checkbox);
    label.append(el("span", "rule-id", rule.id));
    label.append(el("span", "rule-meta", `${rule.category || "-"} · ${rule.severity || "-"}`));
    container.append(label);
  }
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
  setScanMode("diff");
  fetchStatus();
  loadLogs();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
