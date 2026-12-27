package com.repoguard.intellij;

import com.intellij.openapi.application.ApplicationManager;
import com.intellij.openapi.fileEditor.FileDocumentManager;
import com.intellij.openapi.fileEditor.FileEditorManager;
import com.intellij.openapi.fileEditor.OpenFileDescriptor;
import com.intellij.openapi.editor.Document;
import com.intellij.openapi.editor.Editor;
import com.intellij.openapi.editor.SelectionModel;
import com.intellij.openapi.editor.event.CaretEvent;
import com.intellij.openapi.editor.event.CaretListener;
import com.intellij.openapi.editor.event.SelectionEvent;
import com.intellij.openapi.editor.event.SelectionListener;
import com.intellij.openapi.fileEditor.FileEditorManagerListener;
import com.intellij.openapi.editor.EditorFactory;
import com.intellij.openapi.project.Project;
import com.intellij.openapi.ui.Messages;
import com.intellij.openapi.vfs.LocalFileSystem;
import com.intellij.openapi.vfs.VfsUtilCore;
import com.intellij.openapi.vfs.VirtualFile;
import com.intellij.util.Alarm;
import com.intellij.util.messages.MessageBusConnection;
import org.jetbrains.annotations.NotNull;
import org.jetbrains.annotations.Nullable;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.WebSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/** IntelliJ project service: loopback bridge connection, explicit scans, jump_to handling. */
public final class RepoGuardService {
    static final String EXTENSION_VERSION = "0.1.0";
    static final String[] CAPABILITIES = {"active_context", "scan_current_file", "scan_selection", "jump_to", "ping"};
    private static final int MAX_MESSAGE_CHARS = 3 * 1024 * 1024;

    private final Project project;
    private final AtomicInteger requestCounter = new AtomicInteger();
    private final CopyOnWriteArrayList<Runnable> listeners = new CopyOnWriteArrayList<>();
    private final Alarm contextAlarm;
    private WebSocket webSocket;
    private volatile boolean connected = false;
    private volatile boolean connecting = false;
    private volatile String statusText = "未连接";
    private volatile String lastError;
    private volatile String lastScanId;
    private volatile String connectedProjectRoot;
    private BridgeEndpoint endpoint;
    private MessageBusConnection messageBusConnection;

    public RepoGuardService(Project project) {
        this.project = project;
        this.contextAlarm = new Alarm(Alarm.ThreadToUse.SWING_TIMER, project);
        attachMetadataListeners();
    }

    public void addListener(@NotNull Runnable listener) {
        listeners.add(listener);
    }

    public void removeListener(@NotNull Runnable listener) {
        listeners.remove(listener);
    }

    private void notifyListeners() {
        Runnable task = () -> {
            for (Runnable listener : listeners) {
                try {
                    listener.run();
                } catch (RuntimeException ignored) {
                    // Listener failures should not affect bridge state.
                }
            }
        };
        if (ApplicationManager.getApplication().isDispatchThread()) {
            task.run();
        } else {
            ApplicationManager.getApplication().invokeLater(task);
        }
    }

    public void notifyUser(String message) {
        if (message == null || message.isEmpty()) {
            return;
        }
        Runnable task = () -> Messages.showInfoMessage(project, message, "RepoGuard");
        if (ApplicationManager.getApplication().isDispatchThread()) {
            task.run();
        } else {
            ApplicationManager.getApplication().invokeLater(task);
        }
    }

    public boolean isConnected() {
        return connected;
    }

    public String statusSummary() {
        if (connected) {
            BridgeEndpoint current = endpoint;
            String scan = lastScanId == null ? "" : ("，最近扫描 " + lastScanId);
            return "已连接 RepoGuard 本地工作台（IntelliJ 插件，端口 " + (current == null ? "-" : String.valueOf(current.port)) + scan + "）。仅在手动触发时发送当前文档文本（含未保存内容）。";
        }
        if (connecting) {
            return "正在连接 RepoGuard 本地工作台…";
        }
        String suffix = lastError == null || lastError.isEmpty() ? "" : ("：" + lastError);
        return "未连接 RepoGuard 本地工作台（仅扫描磁盘文件，无法读取未保存内容）" + suffix;
    }

    public String statusText() {
        return statusText;
    }

    public String lastError() {
        return lastError;
    }

    private void setState(boolean nowConnected, boolean nowConnecting, String text, String error) {
        this.connected = nowConnected;
        this.connecting = nowConnecting;
        this.statusText = text;
        this.lastError = error;
        notifyListeners();
    }

    private String nextRequestId(String prefix) {
        return prefix + "-" + Long.toString(System.currentTimeMillis(), 36) + "-" + requestCounter.incrementAndGet();
    }

    private void attachMetadataListeners() {
        try {
            messageBusConnection = project.getMessageBus().connect(project);
            messageBusConnection.subscribe(FileEditorManagerListener.FILE_EDITOR_MANAGER, new FileEditorManagerListener() {
                @Override
                public void selectionChanged(@NotNull com.intellij.openapi.fileEditor.FileEditorManagerEvent event) {
                    scheduleActiveContext();
                }
            });
            EditorFactory.getInstance().getEventMulticaster().addCaretListener(new CaretListener() {
                @Override
                public void caretPositionChanged(@NotNull CaretEvent event) {
                    if (event.getEditor().getProject() == project) {
                        scheduleActiveContext();
                    }
                }
            }, project);
            EditorFactory.getInstance().getEventMulticaster().addSelectionListener(new SelectionListener() {
                @Override
                public void selectionChanged(@NotNull SelectionEvent event) {
                    if (event.getEditor().getProject() == project) {
                        scheduleActiveContext();
                    }
                }
            }, project);
        } catch (RuntimeException ignored) {
            // Metadata listeners are best-effort; explicit actions still work.
        }
    }

    private void scheduleActiveContext() {
        if (!connected || project.isDisposed()) {
            return;
        }
        contextAlarm.cancelAllRequests();
        contextAlarm.addRequest(this::sendActiveContext, 180);
    }

    public void connect() {
        if (connected || connecting) {
            notifyUser(statusSummary());
            return;
        }
        RepoGuardSettings.State state = RepoGuardSettings.getInstance().getState();
        final BridgeEndpoint resolved;
        try {
            resolved = BridgeEndpoint.resolve(project, state);
        } catch (BridgeEndpoint.BridgeException exception) {
            endpoint = null;
            connectedProjectRoot = null;
            setState(false, false, "未连接", exception.getMessage());
            notifyUser("RepoGuard：" + exception.getMessage());
            return;
        }
        endpoint = resolved;
        connectedProjectRoot = project.getBasePath();
        connecting = true;
        setState(false, true, "正在连接", null);
        HttpClient client = HttpClient.newBuilder()
                .connectTimeout(Duration.ofSeconds(5))
                .build();
        try {
            client.newWebSocketBuilder()
                    .connectTimeout(Duration.ofSeconds(5))
                    .buildAsync(URI.create(resolved.websocketUri()), new BridgeListener(resolved))
                    .orTimeout(8, TimeUnit.SECONDS)
                    .whenComplete((socket, error) -> {
                        if (error != null) {
                            endpoint = null;
                            connectedProjectRoot = null;
                            setState(false, false, "未连接", "无法连接 RepoGuard 本地工作台（请确认已启动 start.bat / start.sh）");
                        }
                    });
        } catch (RuntimeException exception) {
            endpoint = null;
            connectedProjectRoot = null;
            setState(false, false, "未连接", "无法连接 RepoGuard 本地工作台（地址或端口非法）");
        }
    }

    public void disconnect() {
        WebSocket socket = webSocket;
        webSocket = null;
        if (socket != null) {
            try {
                socket.sendClose(WebSocket.NORMAL_CLOSURE, "disconnect");
            } catch (RuntimeException ignored) {
                // ignore close failure
            }
            try {
                socket.abort();
            } catch (RuntimeException ignored) {
                // ignore abort failure
            }
        }
        endpoint = null;
        connectedProjectRoot = null;
        lastScanId = null;
        setState(false, false, "未连接", null);
    }

    private boolean sendJson(Map<String, Object> payload) {
        WebSocket socket = webSocket;
        if (socket == null || !connected) {
            return false;
        }
        try {
            socket.sendText(Json.stringify(payload), true).orTimeout(5, TimeUnit.SECONDS);
            return true;
        } catch (RuntimeException exception) {
            lastError = "发送 IDE Bridge 消息失败，请重新连接";
            notifyListeners();
            return false;
        }
    }

    private void sendHello(BridgeEndpoint resolved) {
        Map<String, Object> hello = new LinkedHashMap<>();
        hello.put("protocol_version", BridgeEndpoint.PROTOCOL_VERSION);
        hello.put("type", "hello");
        hello.put("request_id", nextRequestId("hello"));
        hello.put("token", resolved.token);
        hello.put("client_type", "intellij");
        hello.put("project_root", project.getBasePath());
        hello.put("capabilities", Arrays.asList(CAPABILITIES));
        hello.put("extension_version", EXTENSION_VERSION);
        WebSocket socket = webSocket;
        if (socket != null) {
            try {
                socket.sendText(Json.stringify(hello), true);
            } catch (RuntimeException exception) {
                setState(false, false, "未连接", "发送 IDE Bridge 握手失败");
            }
        }
    }

    private void handleIncoming(String raw) {
        if (raw == null || raw.isEmpty() || raw.length() > MAX_MESSAGE_CHARS) {
            return;
        }
        final Object parsed;
        try {
            parsed = Json.parse(raw);
        } catch (RuntimeException exception) {
            return;
        }
        Map<String, Object> message = Json.asObject(parsed);
        if (message == null) {
            return;
        }
        Object version = message.get("protocol_version");
        if (version != null && (!(version instanceof Number) || ((Number) version).intValue() != BridgeEndpoint.PROTOCOL_VERSION)) {
            lastError = "IDE Bridge 协议版本不兼容（仅支持 protocol_version=" + BridgeEndpoint.PROTOCOL_VERSION + "）";
            notifyListeners();
            return;
        }
        Object typeRaw = message.get("type");
        String type = typeRaw instanceof String ? (String) typeRaw : "";
        if (type.equals("hello_ack")) {
            setState(true, false, "已连接", null);
            sendActiveContext();
            return;
        }
        if (type.equals("error")) {
            String code = message.get("code") instanceof String ? (String) message.get("code") : "IDE_ERROR";
            String text = message.get("message") instanceof String ? (String) message.get("message") : "RepoGuard 返回错误";
            if (code.equals("UNSUPPORTED_PROTOCOL")) {
                lastError = "IDE Bridge 协议版本不兼容：" + text;
            } else {
                lastError = text + "（" + code + "）";
            }
            notifyListeners();
            return;
        }
        if (type.equals("scan_accepted")) {
            lastScanId = message.get("scan_id") instanceof String ? (String) message.get("scan_id") : null;
            String scope = "selection".equals(message.get("scope")) ? "选区" : "当前文件";
            notifyListeners();
            notifyUser("RepoGuard 已创建扫描（" + scope + "，scan_id: " + (lastScanId == null ? "-" : lastScanId) + "）。请打开本地工作台查看逐行结果。");
            return;
        }
        if (type.equals("request_scan")) {
            String target = "scan_selection".equals(message.get("target")) ? "selection" : "current_file";
            ApplicationManager.getApplication().invokeLater(() -> {
                if (target.equals("selection")) {
                    scanSelection();
                } else {
                    scanCurrentFile();
                }
            });
            return;
        }
        if (type.equals("jump_to")) {
            ApplicationManager.getApplication().invokeLater(() -> handleJumpTo(message));
            return;
        }
        if (type.equals("ping")) {
            Map<String, Object> pong = new LinkedHashMap<>();
            pong.put("protocol_version", BridgeEndpoint.PROTOCOL_VERSION);
            pong.put("type", "pong");
            pong.put("request_id", message.get("request_id") instanceof String ? message.get("request_id") : nextRequestId("pong"));
            sendJson(pong);
        }
    }

    private Editor selectedEditor() {
        Editor editor = FileEditorManager.getInstance(project).getSelectedTextEditor();
        if (editor == null) {
            notifyUser("RepoGuard：请先在编辑器中打开一个 Java 或 MyBatis XML 文件。");
            return null;
        }
        return editor;
    }

    private boolean isSupportedVirtualFile(VirtualFile file) {
        if (file == null || file.isDirectory()) {
            return false;
        }
        String name = file.getName().toLowerCase(Locale.ROOT);
        return name.endsWith(".java") || name.endsWith(".xml");
    }

    private String relativePath(VirtualFile file) {
        if (file == null) {
            return null;
        }
        VirtualFile baseDir = LocalFileSystem.getInstance().findFileByPath(project.getBasePath());
        if (baseDir == null) {
            return null;
        }
        String relative = VfsUtilCore.getRelativePath(file, baseDir, '/');
        if (relative == null || relative.isEmpty() || relative.startsWith("../") || relative.equals("..")
                || relative.contains("\\") || relative.indexOf('\0') >= 0 || relative.startsWith("/")) {
            return null;
        }
        return relative;
    }

    private static String sha256Normalized(String text) {
        try {
            String normalized = String.valueOf(text == null ? "" : text).replace("\r\n", "\n").replace('\r', '\n');
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] bytes = digest.digest(normalized.getBytes(StandardCharsets.UTF_8));
            StringBuilder builder = new StringBuilder(bytes.length * 2);
            for (byte value : bytes) {
                builder.append(String.format("%02x", value & 0xff));
            }
            return builder.toString();
        } catch (Exception exception) {
            return "";
        }
    }

    private Map<String, Object> editorContext(Editor editor) {
        Document document = editor.getDocument();
        VirtualFile file = FileDocumentManager.getInstance().getFile(document);
        if (!isSupportedVirtualFile(file)) {
            return null;
        }
        String relative = relativePath(file);
        if (relative == null) {
            return null;
        }
        Map<String, Object> context = new LinkedHashMap<>();
        context.put("editor", editor);
        context.put("document", document);
        context.put("file", file);
        context.put("file_path", relative);
        return context;
    }

    @SuppressWarnings("unchecked")
    private void sendActiveContext() {
        if (!connected) {
            return;
        }
        Editor editor = FileEditorManager.getInstance(project).getSelectedTextEditor();
        if (editor == null) {
            return;
        }
        Map<String, Object> context = editorContext(editor);
        if (context == null) {
            return;
        }
        Document document = (Document) context.get("document");
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("protocol_version", BridgeEndpoint.PROTOCOL_VERSION);
        payload.put("type", "active_context");
        payload.put("request_id", nextRequestId("ctx"));
        payload.put("file_path", context.get("file_path"));
        payload.put("content_hash", sha256Normalized(document.getText()));
        payload.put("document_version", document.getModificationStamp());
        payload.put("is_dirty", FileDocumentManager.getInstance().isDocumentUnsaved(document));
        payload.put("cursor_line", editor.getCaretModel().getLogicalPosition().getLine() + 1);
        SelectionModel selection = editor.getSelectionModel();
        if (selection.hasSelection()) {
            int[] lines = selectionLines(document, selection);
            Map<String, Object> range = new LinkedHashMap<>();
            range.put("line_start", lines[0]);
            range.put("line_end", lines[1]);
            payload.put("selection", range);
        }
        sendJson(payload);
    }

    private static int[] selectionLines(Document document, SelectionModel selection) {
        int startLine = document.getLineNumber(selection.getSelectionStart()) + 1;
        int endLine = document.getLineNumber(selection.getSelectionEnd()) + 1;
        if (endLine > startLine) {
            int endOffset = selection.getSelectionEnd();
            if (endOffset == document.getLineStartOffset(endLine - 1)) {
                endLine--;
            }
        }
        if (endLine < startLine) {
            endLine = startLine;
        }
        return new int[]{startLine, endLine};
    }

    public void scanCurrentFile() {
        triggerScan(false);
    }

    public void scanSelection() {
        triggerScan(true);
    }

    private void triggerScan(boolean selectionOnly) {
        if (!connected) {
            String message = lastError == null || lastError.isEmpty()
                    ? "未连接 RepoGuard 本地工作台，仅扫描磁盘文件，无法读取未保存内容。请先启动 start.bat / start.sh 并连接。"
                    : lastError;
            notifyUser("RepoGuard：" + message);
            return;
        }
        Editor editor = selectedEditor();
        if (editor == null) {
            return;
        }
        Map<String, Object> context = editorContext(editor);
        if (context == null) {
            notifyUser("RepoGuard：当前文件不在项目根目录内，或不是受支持的 Java / MyBatis XML 文件。");
            return;
        }
        Document document = (Document) context.get("document");
        SelectionModel selection = editor.getSelectionModel();
        if (selectionOnly && !selection.hasSelection()) {
            notifyUser("RepoGuard：请先在编辑器中选中要扫描的代码行范围。");
            return;
        }
        String text = document.getText();
        Map<String, Object> message = new LinkedHashMap<>();
        message.put("protocol_version", BridgeEndpoint.PROTOCOL_VERSION);
        message.put("type", selectionOnly ? "scan_selection" : "scan_current_file");
        message.put("request_id", nextRequestId("scan"));
        message.put("file_path", context.get("file_path"));
        message.put("text", text);
        message.put("document_version", document.getModificationStamp());
        message.put("is_dirty", FileDocumentManager.getInstance().isDocumentUnsaved(document));
        message.put("content_hash", sha256Normalized(text));
        if (selectionOnly) {
            int[] lines = selectionLines(document, selection);
            message.put("line_start", lines[0]);
            message.put("line_end", lines[1]);
        }
        if (!sendJson(message)) {
            notifyUser("RepoGuard：发送扫描请求失败，请重新连接本地工作台。");
        }
    }

    private void sendJumpAck(String requestId, boolean success, String message) {
        Map<String, Object> ack = new LinkedHashMap<>();
        ack.put("protocol_version", BridgeEndpoint.PROTOCOL_VERSION);
        ack.put("type", "jump_ack");
        ack.put("request_id", requestId == null ? nextRequestId("jump") : requestId);
        ack.put("success", success);
        ack.put("message", message);
        sendJson(ack);
    }

    private void handleJumpTo(Map<String, Object> message) {
        String requestId = message.get("request_id") instanceof String ? (String) message.get("request_id") : null;
        try {
            Path baseDir = BridgeEndpoint.projectBase(project);
            if (baseDir == null) {
                sendJumpAck(requestId, false, "未找到项目根目录");
                return;
            }
            Object fileRaw = message.get("file_path");
            if (!(fileRaw instanceof String) || ((String) fileRaw).trim().isEmpty()) {
                sendJumpAck(requestId, false, "文件路径非法");
                return;
            }
            String filePath = (String) fileRaw;
            if (filePath.startsWith("/") || filePath.contains("\\") || filePath.indexOf('\0') >= 0 || filePath.contains("..")) {
                sendJumpAck(requestId, false, "文件路径必须为项目内相对 POSIX 路径");
                return;
            }
            Path target = baseDir.resolve(filePath).normalize();
            if (!target.startsWith(baseDir) || target.equals(baseDir)) {
                sendJumpAck(requestId, false, "文件路径超出项目根目录");
                return;
            }
            if (!Files.isRegularFile(target)) {
                sendJumpAck(requestId, false, "目标文件不存在");
                return;
            }
            int lineStart = toPositiveInt(message.get("line_start"));
            Object lineEndRaw = message.get("line_end");
            int lineEnd = lineEndRaw == null ? lineStart : toPositiveInt(lineEndRaw);
            if (lineStart < 1 || lineEnd < lineStart) {
                sendJumpAck(requestId, false, "行号范围非法");
                return;
            }
            int column = 1;
            if (message.get("column") != null) {
                column = toPositiveInt(message.get("column"));
                if (column < 1) {
                    sendJumpAck(requestId, false, "列号非法");
                    return;
                }
            }
            VirtualFile virtualFile = LocalFileSystem.getInstance().refreshAndFindFileByNioFile(target);
            if (virtualFile == null || virtualFile.isDirectory()) {
                sendJumpAck(requestId, false, "无法打开目标文件");
                return;
            }
            Document document = FileDocumentManager.getInstance().getDocument(virtualFile);
            if (document != null) {
                int maxLine = Math.max(1, document.getLineCount());
                if (lineStart > maxLine || lineEnd > maxLine) {
                    sendJumpAck(requestId, false, "目标行号超出当前文件范围");
                    return;
                }
            }
            OpenFileDescriptor descriptor = new OpenFileDescriptor(project, virtualFile, lineStart - 1, column - 1);
            try {
                descriptor.navigate(true);
            } catch (RuntimeException navigationError) {
                sendJumpAck(requestId, false, "无法定位目标文件或行号");
                return;
            }
            sendJumpAck(requestId, true, "已定位到 " + filePath + ":" + lineStart);
        } catch (RuntimeException exception) {
            sendJumpAck(requestId, false, "无法打开或定位目标文件/行号");
        }
    }

    private static int toPositiveInt(Object value) {
        if (value instanceof Number) {
            return ((Number) value).intValue();
        }
        if (value instanceof String) {
            try {
                return Integer.parseInt(((String) value).trim());
            } catch (NumberFormatException ignored) {
                return -1;
            }
        }
        return -1;
    }

    private final class BridgeListener implements WebSocket.Listener {
        private final BridgeEndpoint resolved;
        private final StringBuilder buffer = new StringBuilder();

        BridgeListener(BridgeEndpoint resolved) {
            this.resolved = resolved;
        }

        @Override
        public void onOpen(WebSocket socket) {
            webSocket = socket;
            socket.request(1);
            sendHello(resolved);
        }

        @Override
        public CompletionStage<?> onText(WebSocket socket, CharSequence data, boolean last) {
            buffer.append(data);
            if (buffer.length() > MAX_MESSAGE_CHARS) {
                buffer.setLength(0);
                socket.abort();
                return null;
            }
            if (last) {
                String raw = buffer.toString();
                buffer.setLength(0);
                ApplicationManager.getApplication().invokeLater(() -> handleIncoming(raw));
            }
            socket.request(1);
            return null;
        }

        @Override
        public CompletionStage<?> onClose(WebSocket socket, int statusCode, String reason) {
            if (webSocket == socket) {
                webSocket = null;
                endpoint = null;
                connectedProjectRoot = null;
                setState(false, false, "未连接", "IDE Bridge 连接已断开");
            }
            return null;
        }

        @Override
        public void onError(WebSocket socket, Throwable error) {
            if (webSocket == socket || webSocket == null) {
                webSocket = null;
                endpoint = null;
                connectedProjectRoot = null;
                setState(false, false, "未连接", "IDE Bridge 连接异常，请重新启动本地工作台后连接");
            }
        }
    }
}
