package com.repoguard.intellij;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Minimal JSON parser/serializer for local IDE bridge messages (no third-party runtime deps). */
final class Json {
    private final String text;
    private int index;

    private Json(String text) {
        this.text = text;
        this.index = 0;
    }

    static Object parse(String text) {
        if (text == null) {
            throw new IllegalArgumentException("empty json");
        }
        Json parser = new Json(text);
        parser.skipWhitespace();
        Object value = parser.parseValue();
        parser.skipWhitespace();
        if (parser.index != text.length()) {
            throw new IllegalArgumentException("trailing json content");
        }
        return value;
    }

    static String stringify(Object value) {
        StringBuilder builder = new StringBuilder();
        writeValue(builder, value);
        return builder.toString();
    }

    @SuppressWarnings("unchecked")
    static Map<String, Object> asObject(Object value) {
        if (value instanceof Map<?, ?>) {
            return (Map<String, Object>) value;
        }
        return null;
    }

    private void skipWhitespace() {
        while (index < text.length()) {
            char ch = text.charAt(index);
            if (ch == ' ' || ch == '\n' || ch == '\r' || ch == '\t') {
                index++;
            } else {
                break;
            }
        }
    }

    private Object parseValue() {
        if (index >= text.length()) {
            throw new IllegalArgumentException("unexpected end");
        }
        char ch = text.charAt(index);
        if (ch == '{') {
            return parseObject();
        }
        if (ch == '[') {
            return parseArray();
        }
        if (ch == '"') {
            return parseString();
        }
        if (ch == 't' && text.startsWith("true", index)) {
            index += 4;
            return Boolean.TRUE;
        }
        if (ch == 'f' && text.startsWith("false", index)) {
            index += 5;
            return Boolean.FALSE;
        }
        if (ch == 'n' && text.startsWith("null", index)) {
            index += 4;
            return null;
        }
        return parseNumber();
    }

    private Map<String, Object> parseObject() {
        Map<String, Object> map = new LinkedHashMap<>();
        index++;
        skipWhitespace();
        if (index < text.length() && text.charAt(index) == '}') {
            index++;
            return map;
        }
        while (true) {
            skipWhitespace();
            String key = parseString();
            skipWhitespace();
            if (index >= text.length() || text.charAt(index) != ':') {
                throw new IllegalArgumentException("missing colon");
            }
            index++;
            skipWhitespace();
            map.put(key, parseValue());
            skipWhitespace();
            if (index >= text.length()) {
                throw new IllegalArgumentException("unterminated object");
            }
            char ch = text.charAt(index);
            if (ch == ',') {
                index++;
                continue;
            }
            if (ch == '}') {
                index++;
                return map;
            }
            throw new IllegalArgumentException("bad object delimiter");
        }
    }

    private List<Object> parseArray() {
        List<Object> list = new ArrayList<>();
        index++;
        skipWhitespace();
        if (index < text.length() && text.charAt(index) == ']') {
            index++;
            return list;
        }
        while (true) {
            skipWhitespace();
            list.add(parseValue());
            skipWhitespace();
            if (index >= text.length()) {
                throw new IllegalArgumentException("unterminated array");
            }
            char ch = text.charAt(index);
            if (ch == ',') {
                index++;
                continue;
            }
            if (ch == ']') {
                index++;
                return list;
            }
            throw new IllegalArgumentException("bad array delimiter");
        }
    }

    private String parseString() {
        if (index >= text.length() || text.charAt(index) != '"') {
            throw new IllegalArgumentException("expected string");
        }
        index++;
        StringBuilder builder = new StringBuilder();
        while (index < text.length()) {
            char ch = text.charAt(index++);
            if (ch == '"') {
                return builder.toString();
            }
            if (ch == '\\') {
                if (index >= text.length()) {
                    throw new IllegalArgumentException("bad escape");
                }
                char esc = text.charAt(index++);
                switch (esc) {
                    case '"': builder.append('"'); break;
                    case '\\': builder.append('\\'); break;
                    case '/': builder.append('/'); break;
                    case 'b': builder.append('\b'); break;
                    case 'f': builder.append('\f'); break;
                    case 'n': builder.append('\n'); break;
                    case 'r': builder.append('\r'); break;
                    case 't': builder.append('\t'); break;
                    case 'u':
                        if (index + 4 > text.length()) {
                            throw new IllegalArgumentException("bad unicode escape");
                        }
                        builder.append((char) Integer.parseInt(text.substring(index, index + 4), 16));
                        index += 4;
                        break;
                    default:
                        throw new IllegalArgumentException("bad escape");
                }
            } else {
                builder.append(ch);
            }
        }
        throw new IllegalArgumentException("unterminated string");
    }

    private Number parseNumber() {
        int start = index;
        while (index < text.length()) {
            char ch = text.charAt(index);
            if ((ch >= '0' && ch <= '9') || ch == '-' || ch == '+' || ch == '.' || ch == 'e' || ch == 'E') {
                index++;
            } else {
                break;
            }
        }
        if (start == index) {
            throw new IllegalArgumentException("expected value");
        }
        String raw = text.substring(start, index);
        if (raw.contains(".") || raw.contains("e") || raw.contains("E")) {
            return Double.parseDouble(raw);
        }
        return Long.parseLong(raw);
    }

    private static void writeValue(StringBuilder builder, Object value) {
        if (value == null) {
            builder.append("null");
        } else if (value instanceof Boolean || value instanceof Number) {
            builder.append(value);
        } else if (value instanceof Map<?, ?>) {
            builder.append('{');
            boolean first = true;
            for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
                if (!first) {
                    builder.append(',');
                }
                first = false;
                writeString(builder, String.valueOf(entry.getKey()));
                builder.append(':');
                writeValue(builder, entry.getValue());
            }
            builder.append('}');
        } else if (value instanceof Iterable<?>) {
            builder.append('[');
            boolean first = true;
            for (Object item : (Iterable<?>) value) {
                if (!first) {
                    builder.append(',');
                }
                first = false;
                writeValue(builder, item);
            }
            builder.append(']');
        } else {
            writeString(builder, String.valueOf(value));
        }
    }

    private static void writeString(StringBuilder builder, String value) {
        builder.append('"');
        for (int i = 0; i < value.length(); i++) {
            char ch = value.charAt(i);
            switch (ch) {
                case '"': builder.append("\\\""); break;
                case '\\': builder.append("\\\\"); break;
                case '\b': builder.append("\\b"); break;
                case '\f': builder.append("\\f"); break;
                case '\n': builder.append("\\n"); break;
                case '\r': builder.append("\\r"); break;
                case '\t': builder.append("\\t"); break;
                default:
                    if (ch < 32) {
                        builder.append(String.format("\\u%04x", (int) ch));
                    } else {
                        builder.append(ch);
                    }
            }
        }
        builder.append('"');
    }
}
