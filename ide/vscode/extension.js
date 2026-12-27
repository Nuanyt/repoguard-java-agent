"use strict";

const vscode = require("vscode");
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const { LoopbackWebSocket } = require("./ws-client");

const PROTOCOL_VERSION = 1;
const EXTENSION_VERSION = "0.1.0";
const SUPPORTED_EXTENSIONS = new Set([".java", ".xml"]);
const CAPABILITIES = ["active_context", "scan_current_file", "scan_selection", "jump_to", "ping"];
const DESCRIPTOR_RELATIVE = path.join(".repoguard", "run", "ide-bridge.json");

let statusBarItem = null;
let client = null;
let connecting = false;
let connected = false;
let silentConnect = true;
let disposed = false;
let reconnectTimer = null;
let helloTimeout = null;
let contextTimer = null;
let selectionTimer = null;
let connection = null; // { host, port, token, projectRoot, workspaceFolder, descriptorPath }
let lastScanId = null;
let requestCounter = 0;
let subscriptions = [];

function nextRequestId(prefix) {
  requestCounter += 1;
  return `${prefix}-${Date.now().toString(36)}-${requestCounter}`;
}

function getConfig() {
  return vscode.workspace.getConfiguration("repoguard");
}

function isLoopbackHost(host) {
  if (typeof host !== "string") return false;
  const value = host.trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (value === "localhost" || value === "::1") return true;
  const parts = value.split(".");
  if (parts.length !== 4 || parts[0] !== "127") return false;
  return parts.every((part) => /^\d{1,3}$/.test(part) && Number(part) <= 255);
}

function sha256Normalized(text) {
  const normalized = String(text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  return crypto.createHash("sha256").update(normalized, "utf8").digest("hex");
}

function isSupportedDocument(document) {
  if (!document || document.uri.scheme !== "file") return false;
  const ext = path.extname(document.uri.fsPath || document.fileName || "").toLowerCase();
  return SUPPORTED_EXTENSIONS.has(ext);
}

function workspaceFolders() {
  return (vscode.workspace.workspaceFolders || []).filter((folder) => folder.uri.scheme === "file");
}

function folderContains(rootPath, targetPath) {
  const root = path.resolve(rootPath);
  const target = path.resolve(targetPath);
  const rel = path.relative(root, target);
  return rel !== "" && !rel.startsWith("..") && !path.isAbsolute(rel);
}

function readJsonSmall(filePath) {
  const stat = fs.statSync(filePath);
  if (!stat.isFile() || stat.size > 64 * 1024) {
    throw new Error("运行描述文件过大或不是普通文件");
  }
  return JSON.parse(fs.readFileSync(filePath, "utf8"));
}

function candidateDescriptorPaths() {
  const folders = workspaceFolders();
  const configured = String(getConfig().get("bridgeFile") || "").trim();
  const candidates = [];
  if (configured) {
    if (path.isAbsolute(configured)) {
      candidates.push(configured);
    } else if (folders.length) {
      candidates.push(path.join(folders[0].uri.fsPath, configured));
    }
  } else {
    for (const folder of folders) {
      candidates.push(path.join(folder.uri.fsPath, DESCRIPTOR_RELATIVE));
    }
  }
  return candidates;
}

function findWorkspaceFolderFor(descriptorPath, folders) {
  for (const folder of folders) {
    if (folderContains(folder.uri.fsPath, descriptorPath)) return folder;
  }
  return folders.length === 1 ? folders[0] : null;
}

function readDescriptor() {
  const folders = workspaceFolders();
  if (!folders.length) return { error: "请先在 VS Code 中打开 RepoGuard 对应的项目文件夹。" };
  for (const candidate of candidateDescriptorPaths()) {
    let raw;
    try {
      raw = readJsonSmall(candidate);
    } catch (_error) {
      continue;
    }
    const folder = findWorkspaceFolderFor(candidate, folders);
    if (!folder) {
      return { error: "无法确定 IDE Bridge 描述文件所属的工作区文件夹。" };
    }
    if (!raw || typeof raw !== "object" || raw.protocol_version !== PROTOCOL_VERSION) {
      return { error: "IDE Bridge 运行描述文件协议版本不兼容或格式非法。" };
    }
    if (!isLoopbackHost(raw.host)) {
      return { error: "IDE Bridge 仅允许连接本机回环地址（127.0.0.1/localhost/::1）。" };
    }
    const port = Number(raw.port);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      return { error: "IDE Bridge 运行描述文件端口非法。" };
    }
    if (typeof raw.token !== "string" || raw.token.length < 8 || raw.token.length > 512) {
      return { error: "IDE Bridge 运行描述文件令牌缺失或非法。" };
    }
    return {
      host: String(raw.host).trim(),
      port,
      token: raw.token,
      projectRoot: folder.uri.fsPath,
      workspaceFolder: folder,
      descriptorPath: candidate,
    };
  }
  return {
    error: "未找到 RepoGuard IDE Bridge 运行描述文件。请先运行 start.bat 或 start.sh 启动 RepoGuard 本地工作台。",
  };
}

function updateStatusBar() {
  if (!statusBarItem) return;
  if (connected) {
    statusBarItem.text = "$(plug) RepoGuard: 已连接";
    statusBarItem.tooltip = `已连接 RepoGuard 本地工作台${connection ? `\n项目：${connection.projectRoot}` : ""}`;
    statusBarItem.backgroundColor = undefined;
  } else {
    statusBarItem.text = "$(debug-disconnect) RepoGuard: 未连接";
    statusBarItem.tooltip = "点击连接/查看 RepoGuard IDE Bridge 状态";
    statusBarItem.backgroundColor = undefined;
  }
  statusBarItem.show();
}

function sendJson(payload) {
  if (!client || !client.ready) return false;
  try {
    client.sendText(JSON.stringify(payload));
    return true;
  } catch (_error) {
    return false;
  }
}

function scheduleReconnect() {
  if (disposed || reconnectTimer) return;
  if (!getConfig().get("autoConnect")) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (!disposed && !client && !connecting) {
      connectBridge({ silent: true });
    }
  }, 3000);
}

function clearConnectionTimers() {
  if (helloTimeout) {
    clearTimeout(helloTimeout);
    helloTimeout = null;
  }
}

function handleClosed(ws) {
  if (client !== ws) return;
  clearConnectionTimers();
  client = null;
  connected = false;
  connecting = false;
  connection = null;
  updateStatusBar();
  scheduleReconnect();
}

function connectBridge({ silent = false } = {}) {
  if (disposed) return;
  if (client && client.ready && connected) {
    if (!silent) showConnectionInfo();
    return;
  }
  if (connecting) return;
  const descriptor = readDescriptor();
  if (descriptor.error) {
    if (!silent) vscode.window.showInformationMessage(descriptor.error);
    updateStatusBar();
    scheduleReconnect();
    return;
  }
  connecting = true;
  silentConnect = silent;
  connection = descriptor;
  const ws = new LoopbackWebSocket({
    host: descriptor.host,
    port: descriptor.port,
    path: "/ui/ide/ws",
    timeoutMs: 5000,
  });
  client = ws;
  ws.on("open", () => {
    if (client !== ws) return;
    const hello = {
      protocol_version: PROTOCOL_VERSION,
      type: "hello",
      request_id: nextRequestId("hello"),
      token: descriptor.token,
      client_type: "vscode",
      project_root: descriptor.projectRoot,
      capabilities: CAPABILITIES,
      extension_version: EXTENSION_VERSION,
    };
    sendJson(hello);
    helloTimeout = setTimeout(() => {
      if (client === ws && !connected) {
        try {
          ws.close(1000, "hello timeout");
        } catch (_error) {
          // 忽略关闭失败。
        }
      }
    }, 6000);
  });
  ws.on("message", (raw) => {
    if (client !== ws) return;
    handleServerMessage(raw);
  });
  ws.on("error", (error) => {
    if (!silentConnect) {
      vscode.window.showWarningMessage(`RepoGuard IDE Bridge：${error.message}`);
    }
  });
  ws.on("close", () => handleClosed(ws));
  try {
    ws.connect();
  } catch (error) {
    connecting = false;
    client = null;
    if (!silent) vscode.window.showWarningMessage(`RepoGuard IDE Bridge 连接失败：${error.message}`);
    updateStatusBar();
    scheduleReconnect();
  }
}

function showConnectionInfo() {
  if (!connected || !connection) {
    const descriptor = readDescriptor();
    const hint = descriptor.error || "请先运行 start.bat 或 start.sh 启动 RepoGuard 本地工作台，然后再次执行本命令。";
    vscode.window.showInformationMessage(`RepoGuard IDE Bridge 未连接。${hint}`);
    return;
  }
  vscode.window.showInformationMessage(
    `RepoGuard IDE Bridge 已连接（VS Code）。\n项目根：${connection.projectRoot}\n请使用“扫描当前文件/扫描选区”触发扫描，未触发时不发送源码。`,
  );
}

function handleServerMessage(raw) {
  let message;
  try {
    message = JSON.parse(String(raw));
  } catch (_error) {
    return;
  }
  if (!message || typeof message !== "object") return;
  if (message.protocol_version !== undefined && message.protocol_version !== PROTOCOL_VERSION) {
    return;
  }
  const type = message.type;
  if (type === "hello_ack") {
    clearConnectionTimers();
    connected = true;
    connecting = false;
    updateStatusBar();
    if (!silentConnect) showConnectionInfo();
    sendActiveContext();
    return;
  }
  if (type === "error") {
    const code = typeof message.code === "string" ? message.code : "IDE_ERROR";
    const text = typeof message.message === "string" ? message.message : "RepoGuard 返回错误";
    if (!silentConnect || code.startsWith("IDE_") || code === "SCAN_FAILED") {
      vscode.window.showWarningMessage(`RepoGuard：${text}（${code}）`);
    }
    return;
  }
  if (type === "scan_accepted") {
    lastScanId = typeof message.scan_id === "string" ? message.scan_id : null;
    const scopeLabel = message.scope === "selection" ? "选区" : "当前文件";
    const scanId = lastScanId || "-";
    vscode.window.showInformationMessage(
      `RepoGuard 已创建扫描（${scopeLabel}，scan_id: ${scanId}）。请打开本地工作台“代码扫描”查看逐行结果，或稍后在历史记录中打开。`,
    );
    return;
  }
  if (type === "request_scan") {
    const target = message.target === "scan_selection" ? "selection" : "current_file";
    const options = message.options && typeof message.options === "object" ? message.options : {};
    triggerScan(target, options);
    return;
  }
  if (type === "jump_to") {
    handleJumpTo(message);
    return;
  }
  if (type === "ping") {
    sendJson({
      protocol_version: PROTOCOL_VERSION,
      type: "pong",
      request_id: message.request_id || nextRequestId("pong"),
      timestamp: new Date().toISOString(),
    });
  }
}

function selectionLines(selection) {
  const start = selection.start;
  const end = selection.end;
  let lineStart = start.line + 1;
  let lineEnd = end.line + 1;
  if (end.line > start.line && end.character === 0) {
    lineEnd = end.line;
  }
  if (lineEnd < lineStart) lineEnd = lineStart;
  return { line_start: lineStart, line_end: lineEnd };
}

function relativePathFor(document, root) {
  const fsPath = document.uri.fsPath;
  const rel = path.relative(root, fsPath);
  if (!rel || rel.startsWith("..") || path.isAbsolute(rel)) {
    return null;
  }
  const canonical = rel.split(path.sep).join("/");
  if (!canonical || canonical.includes("\0") || canonical.includes("\\")) return null;
  return canonical;
}

function activeEditorInsideProject() {
  const editor = vscode.window.activeTextEditor;
  if (!editor) {
    return { error: "请先打开一个 Java 或 XML 文件。" };
  }
  if (!connection) {
    return { error: "IDE Bridge 尚未连接。" };
  }
  if (!isSupportedDocument(editor.document)) {
    return { error: "当前文件不是受支持的 Java 或 MyBatis XML 文件。" };
  }
  if (!folderContains(connection.projectRoot, editor.document.uri.fsPath)) {
    return { error: "当前文件不在已连接的 RepoGuard 项目根目录内，请切换到对应工作区文件夹。" };
  }
  const relative = relativePathFor(editor.document, connection.projectRoot);
  if (!relative) return { error: "无法计算项目内相对路径。" };
  return { editor, relative };
}

function sendActiveContext() {
  if (!connected || !client || !client.ready) return;
  const result = activeEditorInsideProject();
  if (result.error) return;
  const { editor, relative } = result;
  const document = editor.document;
  const payload = {
    protocol_version: PROTOCOL_VERSION,
    type: "active_context",
    request_id: nextRequestId("ctx"),
    file_path: relative,
    content_hash: sha256Normalized(document.getText()),
    document_version: document.version,
    is_dirty: Boolean(document.isDirty),
    cursor_line: editor.selection.active.line + 1,
  };
  if (!editor.selection.isEmpty) {
    payload.selection = selectionLines(editor.selection);
  }
  sendJson(payload);
}

function scheduleActiveContext(delayMs, includeSelection) {
  if (!connected) return;
  if (includeSelection) {
    if (selectionTimer) clearTimeout(selectionTimer);
    selectionTimer = setTimeout(() => {
      selectionTimer = null;
      sendActiveContext();
    }, delayMs);
    return;
  }
  if (contextTimer) clearTimeout(contextTimer);
  contextTimer = setTimeout(() => {
    contextTimer = null;
    sendActiveContext();
  }, delayMs);
}

function triggerScan(target, options = {}) {
  const result = activeEditorInsideProject();
  if (result.error) {
    vscode.window.showWarningMessage(`RepoGuard：${result.error}`);
    return;
  }
  if (!connected || !client || !client.ready) {
    vscode.window.showInformationMessage(
      "RepoGuard IDE Bridge 未连接。请先运行 start.bat 或 start.sh 启动本地工作台，再点击底部状态栏或执行“RepoGuard: 连接状态 / 重新连接本地工作台”。",
    );
    connectBridge({ silent: true });
    return;
  }
  const { editor, relative } = result;
  const document = editor.document;
  const message = {
    protocol_version: PROTOCOL_VERSION,
    type: target === "selection" ? "scan_selection" : "scan_current_file",
    request_id: nextRequestId("scan"),
    file_path: relative,
    text: document.getText(),
    document_version: document.version,
    is_dirty: Boolean(document.isDirty),
    content_hash: sha256Normalized(document.getText()),
  };
  if (target === "selection") {
    if (editor.selection.isEmpty) {
      vscode.window.showWarningMessage("RepoGuard：请先在编辑器中选中要扫描的代码行范围。");
      return;
    }
    const lines = selectionLines(editor.selection);
    message.line_start = lines.line_start;
    message.line_end = lines.line_end;
  }
  if (options && typeof options === "object") {
    for (const key of [
      "rules",
      "mode",
      "max_findings",
      "agent_backend",
      "max_cost_cny",
      "max_llm_calls",
      "timeout_s",
    ]) {
      if (options[key] !== undefined && options[key] !== null) message[key] = options[key];
    }
  }
  if (!sendJson(message)) {
    vscode.window.showWarningMessage("RepoGuard：发送扫描请求失败，请重新连接本地工作台。");
  }
}

async function handleJumpTo(message) {
  const requestId = typeof message.request_id === "string" ? message.request_id : nextRequestId("jump");
  const reply = (success, text) => {
    sendJson({
      protocol_version: PROTOCOL_VERSION,
      type: "jump_ack",
      request_id: requestId,
      success,
      message: text,
    });
  };
  try {
    if (!connection) {
      reply(false, "IDE Bridge 未连接");
      return;
    }
    const filePath = message.file_path;
    if (typeof filePath !== "string" || !filePath.trim() || path.isAbsolute(filePath)) {
      reply(false, "文件路径非法");
      return;
    }
    if (filePath.includes("\\") || filePath.includes("\0")) {
      reply(false, "文件路径必须为项目内相对 POSIX 路径");
      return;
    }
    const targetPath = path.resolve(connection.projectRoot, filePath);
    if (!folderContains(connection.projectRoot, targetPath)) {
      reply(false, "文件路径超出项目根目录");
      return;
    }
    const lineStart = Number(message.line_start);
    const lineEnd = message.line_end === undefined || message.line_end === null ? lineStart : Number(message.line_end);
    if (!Number.isInteger(lineStart) || !Number.isInteger(lineEnd) || lineStart < 1 || lineEnd < lineStart) {
      reply(false, "行号范围非法");
      return;
    }
    const document = await vscode.workspace.openTextDocument(vscode.Uri.file(targetPath));
    if (document.uri.scheme !== "file" || !folderContains(connection.projectRoot, document.uri.fsPath)) {
      reply(false, "目标文件不在项目根目录内");
      return;
    }
    const maxLine = Math.max(1, document.lineCount);
    const startLine = Math.min(lineStart, maxLine) - 1;
    const endLine = Math.min(lineEnd, maxLine) - 1;
    const endCharacter = document.lineAt(endLine).text.length;
    const range = new vscode.Range(startLine, 0, endLine, endCharacter);
    const editor = await vscode.window.showTextDocument(document, { preview: false, selection: range });
    editor.revealRange(range, vscode.TextEditorRevealType.InCenterIfOutsideViewport);
    reply(true, "已定位");
  } catch (_error) {
    reply(false, "无法打开或定位目标文件/行号");
  }
}

function registerListeners(context) {
  subscriptions = [
    vscode.window.onDidChangeActiveTextEditor(() => scheduleActiveContext(120, false)),
    vscode.workspace.onDidChangeTextDocument((event) => {
      if (event.document === (vscode.window.activeTextEditor && vscode.window.activeTextEditor.document)) {
        scheduleActiveContext(180, false);
      }
    }),
    vscode.window.onDidChangeTextEditorSelection(() => scheduleActiveContext(180, true)),
  ];
  context.subscriptions.push(...subscriptions);
}

function activate(context) {
  disposed = false;
  statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 20);
  statusBarItem.command = "repoguard.connect";
  context.subscriptions.push(statusBarItem);
  updateStatusBar();

  context.subscriptions.push(
    vscode.commands.registerCommand("repoguard.connect", async () => {
      if (connected && client && client.ready) {
        showConnectionInfo();
        return;
      }
      connectBridge({ silent: false });
    }),
    vscode.commands.registerCommand("repoguard.scanCurrentFile", () => triggerScan("current_file")),
    vscode.commands.registerCommand("repoguard.scanSelection", () => triggerScan("selection")),
  );
  registerListeners(context);
  context.subscriptions.push(
    vscode.workspace.onDidChangeWorkspaceFolders(() => {
      if (!connected) scheduleReconnect();
    }),
  );
  if (getConfig().get("autoConnect")) {
    connectBridge({ silent: true });
  }
}

function deactivate() {
  disposed = true;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (contextTimer) clearTimeout(contextTimer);
  if (selectionTimer) clearTimeout(selectionTimer);
  contextTimer = null;
  selectionTimer = null;
  clearConnectionTimers();
  if (client) {
    try {
      client.close(1000, "extension deactivated");
    } catch (_error) {
      // 忽略关闭失败。
    }
    client = null;
  }
  connected = false;
  connecting = false;
  connection = null;
  for (const subscription of subscriptions) {
    try {
      subscription.dispose();
    } catch (_error) {
      // 忽略释放失败。
    }
  }
  subscriptions = [];
  if (statusBarItem) {
    statusBarItem.dispose();
    statusBarItem = null;
  }
}

module.exports = { activate, deactivate };
