package com.repoguard.intellij;

import com.intellij.openapi.project.Project;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Map;

/** Local loopback endpoint read from .repoguard/run/ide-bridge.json or plugin settings. */
final class BridgeEndpoint {
    static final int PROTOCOL_VERSION = 1;
    static final String DESCRIPTOR_RELATIVE = ".repoguard/run/ide-bridge.json";
    private static final int MAX_DESCRIPTOR_BYTES = 64 * 1024;

    final String host;
    final int port;
    final String token;
    final Path descriptorPath;

    private BridgeEndpoint(String host, int port, String token, Path descriptorPath) {
        this.host = host;
        this.port = port;
        this.token = token;
        this.descriptorPath = descriptorPath;
    }

    static boolean isLoopbackHost(String host) {
        if (host == null) {
            return false;
        }
        String value = host.trim().toLowerCase();
        if (value.startsWith("[") && value.endsWith("]")) {
            value = value.substring(1, value.length() - 1);
        }
        if (value.equals("localhost") || value.equals("::1")) {
            return true;
        }
        String[] parts = value.split("\\.", -1);
        if (parts.length != 4 || !parts[0].equals("127")) {
            return false;
        }
        for (String part : parts) {
            if (part.isEmpty() || part.length() > 3) {
                return false;
            }
            for (int i = 0; i < part.length(); i++) {
                if (!Character.isDigit(part.charAt(i))) {
                    return false;
                }
            }
            int number = Integer.parseInt(part);
            if (number < 0 || number > 255) {
                return false;
            }
        }
        return true;
    }

    static BridgeEndpoint resolve(Project project, RepoGuardSettings.State state) {
        Path baseDir = projectBase(project);
        if (baseDir == null) {
            throw new BridgeException("未找到 IntelliJ 项目根目录，无法连接 RepoGuard 本地工作台");
        }
        Path configured = null;
        if (state != null && state.bridgeFile != null && !state.bridgeFile.trim().isEmpty()) {
            Path raw = Paths.get(state.bridgeFile.trim());
            configured = raw.isAbsolute() ? raw : baseDir.resolve(raw);
        }
        Path descriptor = configured != null ? configured.normalize() : baseDir.resolve(DESCRIPTOR_RELATIVE).normalize();
        if (Files.isRegularFile(descriptor)) {
            return readDescriptor(descriptor);
        }
        if (configured != null) {
            throw new BridgeException("未找到指定的 IDE Bridge 描述文件，请检查插件设置中的 bridgeFile 路径");
        }
        if (state != null && state.host != null && !state.host.trim().isEmpty()
                && state.port > 0 && state.token != null && !state.token.trim().isEmpty()) {
            String host = state.host.trim();
            if (!isLoopbackHost(host)) {
                throw new BridgeException("IDE Bridge 仅允许连接本机回环地址（127.0.0.1 / localhost / ::1）");
            }
            if (state.port < 1 || state.port > 65535) {
                throw new BridgeException("IDE Bridge 端口非法（需在 1-65535 之间）");
            }
            String token = state.token.trim();
            if (token.length() < 8 || token.length() > 512) {
                throw new BridgeException("IDE Bridge 令牌缺失或长度非法");
            }
            return new BridgeEndpoint(host, state.port, token, null);
        }
        throw new BridgeException("未找到 RepoGuard IDE Bridge 运行描述文件。请先运行 start.bat / start.sh 启动本地工作台，或在插件设置中配置回环地址与令牌。");
    }

    static Path projectBase(Project project) {
        String basePath = project == null ? null : project.getBasePath();
        if (basePath == null || basePath.trim().isEmpty()) {
            return null;
        }
        return Paths.get(basePath).toAbsolutePath().normalize();
    }

    private static BridgeEndpoint readDescriptor(Path path) {
        try {
            long size = Files.size(path);
            if (size <= 0 || size > MAX_DESCRIPTOR_BYTES) {
                throw new BridgeException("IDE Bridge 运行描述文件过大或为空");
            }
            String content = new String(Files.readAllBytes(path), StandardCharsets.UTF_8);
            Object parsed = Json.parse(content);
            Map<String, Object> map = Json.asObject(parsed);
            if (map == null) {
                throw new BridgeException("IDE Bridge 运行描述文件格式非法");
            }
            Object version = map.get("protocol_version");
            if (!(version instanceof Number) || ((Number) version).intValue() != PROTOCOL_VERSION) {
                throw new BridgeException("IDE Bridge 协议版本不兼容（仅支持 protocol_version=" + PROTOCOL_VERSION + "）");
            }
            Object hostRaw = map.get("host");
            String host = hostRaw instanceof String ? ((String) hostRaw).trim() : "";
            if (!isLoopbackHost(host)) {
                throw new BridgeException("IDE Bridge 仅允许连接本机回环地址（127.0.0.1 / localhost / ::1）");
            }
            Object portRaw = map.get("port");
            if (!(portRaw instanceof Number)) {
                throw new BridgeException("IDE Bridge 运行描述文件端口非法");
            }
            int port = ((Number) portRaw).intValue();
            if (port < 1 || port > 65535) {
                throw new BridgeException("IDE Bridge 运行描述文件端口非法");
            }
            Object tokenRaw = map.get("token");
            String token = tokenRaw instanceof String ? (String) tokenRaw : "";
            if (token.length() < 8 || token.length() > 512) {
                throw new BridgeException("IDE Bridge 运行描述文件令牌缺失或非法");
            }
            return new BridgeEndpoint(host, port, token, path);
        } catch (BridgeException exception) {
            throw exception;
        } catch (IOException | RuntimeException exception) {
            throw new BridgeException("无法读取或解析 IDE Bridge 运行描述文件");
        }
    }

    String websocketUri() {
        String schemeHost = host.contains(":") && !host.startsWith("[") ? "[" + host + "]" : host;
        return "ws://" + schemeHost + ":" + port + "/ui/ide/ws";
    }

    static final class BridgeException extends RuntimeException {
        BridgeException(String message) {
            super(message);
        }
    }
}
