package de.pixelphotouploader.companion;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Reine Java-Richtlinie fuer den HTTP-Diagnosekanal: URL-Normalisierung,
 * defensives Parsen der Serverbefehle und Bau des Telemetrie-JSON.
 *
 * <p>Bewusst ohne Android- und org.json-Abhaengigkeit, damit die JUnit-Tests
 * ohne Robolectric und ohne Android-Framework laufen.
 */
final class ServerLinkPolicy {
    static final String DEFAULT_SERVER_URL = "http://192.168.178.162:8088";
    static final String HEARTBEAT_PATH = "/api/companion/heartbeat";
    static final String BATCHES_PATH = "/api/companion/batches";
    static final String RECEIPT_PATH = "/api/companion/receipt";
    static final String TOKEN_HEADER = "X-PPU-Token";

    private static final int MAX_JSON_CHARS = 2 * 1024 * 1024;
    private static final int MAX_JSON_DEPTH = 32;

    private static final Set<String> ALLOWED_ACTIONS = Collections.unmodifiableSet(
            new HashSet<>(Arrays.asList(
                    "diagnose", "clear_archive", "restart_photos", "reset_error", "pull_now")));

    private ServerLinkPolicy() {}

    static String normalizeBaseUrl(String raw) {
        if (raw == null) return "";
        String value = raw.trim();
        if (value.isEmpty()) return "";
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (Character.isWhitespace(c) || Character.isISOControl(c)) return "";
        }
        String lower = value.toLowerCase(Locale.ROOT);
        int schemeEnd;
        if (lower.startsWith("http://")) schemeEnd = 7;
        else if (lower.startsWith("https://")) schemeEnd = 8;
        else return "";
        String rest = value.substring(schemeEnd);
        if (rest.indexOf('?') >= 0 || rest.indexOf('#') >= 0) return "";
        while (rest.endsWith("/")) rest = rest.substring(0, rest.length() - 1);
        if (rest.isEmpty()) return "";

        int authorityEnd = rest.indexOf('/');
        String authority = authorityEnd >= 0 ? rest.substring(0, authorityEnd) : rest;
        if (authority.isEmpty() || authority.indexOf('@') >= 0) return "";
        String hostPort = authority;

        String host;
        String port = "";
        if (hostPort.startsWith("[")) {
            int close = hostPort.indexOf(']');
            if (close <= 1) return "";
            host = hostPort.substring(1, close);
            String after = hostPort.substring(close + 1);
            if (!after.isEmpty()) {
                if (!after.startsWith(":")) return "";
                port = after.substring(1);
                if (port.isEmpty()) return "";
            }
        } else {
            int colon = hostPort.indexOf(':');
            if (colon >= 0) {
                host = hostPort.substring(0, colon);
                port = hostPort.substring(colon + 1);
                if (port.isEmpty()) return "";
            } else {
                host = hostPort;
            }
        }
        if (host.isEmpty()) return "";
        if (!port.isEmpty()) {
            int portNumber;
            try {
                portNumber = Integer.parseInt(port);
            } catch (NumberFormatException error) {
                return "";
            }
            if (portNumber < 1 || portNumber > 65535) return "";
        }
        return (lower.startsWith("https://") ? "https://" : "http://") + rest;
    }

    static final class RemoteCommand {
        final String id;
        final String action;

        RemoteCommand(String id, String action) {
            this.id = id;
            this.action = action;
        }
    }

    static final class CommandResult {
        final String id;
        final boolean ok;
        final String message;

        CommandResult(String id, boolean ok, String message) {
            this.id = id;
            this.ok = ok;
            this.message = message;
        }
    }

    static final class Heartbeat {
        String appVersion = "";
        String deviceModel = "";
        String androidVersion = "";
        String phase = "";
        String detail = "";
        String serviceStatus = "";
        boolean enabled;
        boolean monitorRunning;
        boolean accessibilityEnabled;
        boolean keyguardLocked;
        String wifiIp = "";
        int batteryPct = -1;
        boolean charging;
        long storageFreeBytes = -1L;
        long storageTotalBytes = -1L;
        int visibleFiles;
        long visibleBytes;
        int photosRemaining = -1;
        int completedTotal;
        int refusedCount;
        long uptimeSeconds;
        List<String> logTail = new ArrayList<>();
    }

    static Object parseJson(String responseJson) {
        if (responseJson == null) return null;
        String raw = responseJson.trim();
        if (raw.isEmpty() || raw.length() > MAX_JSON_CHARS) return null;
        try {
            Parser parser = new Parser(raw);
            Object root = parser.parse();
            parser.expectEnd();
            return root;
        } catch (RuntimeException error) {
            return null;
        }
    }

    static List<RemoteCommand> parseCommands(String responseJson) {
        List<RemoteCommand> commands = new ArrayList<>();
        if (responseJson == null) return commands;
        String raw = responseJson.trim();
        if (raw.isEmpty() || raw.length() > 512 * 1024) return commands;
        Object root = parseJson(raw);
        if (!(root instanceof Map)) return commands;
        Object value = ((Map<?, ?>) root).get("commands");
        if (!(value instanceof List)) return commands;
        for (Object item : (List<?>) value) {
            if (commands.size() >= 10) break;
            if (!(item instanceof Map)) continue;
            Map<?, ?> entry = (Map<?, ?>) item;
            Object idValue = entry.get("id");
            Object actionValue = entry.get("action");
            if (!(idValue instanceof String) || !(actionValue instanceof String)) continue;
            String id = ((String) idValue).trim();
            String action = ((String) actionValue).trim().toLowerCase(Locale.ROOT);
            if (id.isEmpty() || !ALLOWED_ACTIONS.contains(action)) continue;
            commands.add(new RemoteCommand(id, action));
        }
        return commands;
    }

    static String jsonEscape(String value) {
        if (value == null) return "";
        StringBuilder out = new StringBuilder(value.length() + 16);
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '"': out.append("\\\""); break;
                case '\\': out.append("\\\\"); break;
                case '\b': out.append("\\b"); break;
                case '\f': out.append("\\f"); break;
                case '\n': out.append("\\n"); break;
                case '\r': out.append("\\r"); break;
                case '\t': out.append("\\t"); break;
                default:
                    if (c < 0x20) out.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
                    else out.append(c);
            }
        }
        return out.toString();
    }

    static String buildHeartbeatJson(Heartbeat heartbeat, List<CommandResult> results) {
        Heartbeat hb = heartbeat == null ? new Heartbeat() : heartbeat;
        StringBuilder out = new StringBuilder(1024);
        out.append('{');
        field(out, "app_version", hb.appVersion);
        field(out, "device_model", hb.deviceModel);
        field(out, "android_version", hb.androidVersion);
        field(out, "phase", hb.phase);
        field(out, "detail", hb.detail);
        field(out, "service_status", hb.serviceStatus);
        field(out, "enabled", hb.enabled);
        field(out, "monitor_running", hb.monitorRunning);
        field(out, "accessibility_enabled", hb.accessibilityEnabled);
        field(out, "keyguard_locked", hb.keyguardLocked);
        field(out, "wifi_ip", hb.wifiIp);
        field(out, "battery_pct", hb.batteryPct);
        field(out, "charging", hb.charging);
        field(out, "storage_free_bytes", hb.storageFreeBytes);
        field(out, "storage_total_bytes", hb.storageTotalBytes);
        field(out, "visible_files", hb.visibleFiles);
        field(out, "visible_bytes", hb.visibleBytes);
        field(out, "photos_remaining", hb.photosRemaining);
        field(out, "completed_total", hb.completedTotal);
        field(out, "refused_count", hb.refusedCount);
        field(out, "uptime_seconds", hb.uptimeSeconds);

        List<String> logTail = hb.logTail == null ? Collections.<String>emptyList() : hb.logTail;
        out.append(",\"log_tail\":[");
        for (int i = 0; i < logTail.size(); i++) {
            if (i > 0) out.append(',');
            out.append('"').append(jsonEscape(logTail.get(i))).append('"');
        }
        out.append(']');

        List<CommandResult> list = results == null
                ? Collections.<CommandResult>emptyList() : results;
        out.append(",\"results\":[");
        for (int i = 0; i < list.size(); i++) {
            CommandResult result = list.get(i);
            if (i > 0) out.append(',');
            out.append('{');
            field(out, "id", result == null ? "" : result.id);
            field(out, "ok", result != null && result.ok);
            field(out, "message", result == null ? "" : result.message);
            out.append('}');
        }
        out.append(']');
        out.append('}');
        return out.toString();
    }

    private static void field(StringBuilder out, String name, String value) {
        if (out.charAt(out.length() - 1) != '{') out.append(',');
        out.append('"').append(name).append("\":\"").append(jsonEscape(value)).append('"');
    }

    private static void field(StringBuilder out, String name, long value) {
        if (out.charAt(out.length() - 1) != '{') out.append(',');
        out.append('"').append(name).append("\":").append(value);
    }

    private static void field(StringBuilder out, String name, boolean value) {
        if (out.charAt(out.length() - 1) != '{') out.append(',');
        out.append('"').append(name).append("\":").append(value);
    }

    private static final class Parser {
        private final String text;
        private int index;

        Parser(String text) {
            this.text = text;
        }

        Object parse() {
            return parseValue(0);
        }

        void expectEnd() {
            skipWhitespace();
            if (index != text.length()) throw new IllegalArgumentException("trailing data");
        }

        private Object parseValue(int depth) {
            if (depth > MAX_JSON_DEPTH) throw new IllegalArgumentException("too deep");
            skipWhitespace();
            if (index >= text.length()) throw new IllegalArgumentException("unexpected end");
            char c = text.charAt(index);
            if (c == '{') return parseObject(depth + 1);
            if (c == '[') return parseArray(depth + 1);
            if (c == '"') return parseString();
            if (c == 't') { expect("true"); return Boolean.TRUE; }
            if (c == 'f') { expect("false"); return Boolean.FALSE; }
            if (c == 'n') { expect("null"); return null; }
            if (c == '-' || (c >= '0' && c <= '9')) return parseNumber();
            throw new IllegalArgumentException("unexpected character");
        }

        private Map<String, Object> parseObject(int depth) {
            Map<String, Object> out = new LinkedHashMap<>();
            index++;
            skipWhitespace();
            if (peek('}')) { index++; return out; }
            while (true) {
                skipWhitespace();
                if (!peek('"')) throw new IllegalArgumentException("expected key");
                String key = parseString();
                skipWhitespace();
                if (!peek(':')) throw new IllegalArgumentException("expected colon");
                index++;
                out.put(key, parseValue(depth));
                skipWhitespace();
                if (peek(',')) { index++; continue; }
                if (peek('}')) { index++; return out; }
                throw new IllegalArgumentException("expected comma or brace");
            }
        }

        private List<Object> parseArray(int depth) {
            List<Object> out = new ArrayList<>();
            index++;
            skipWhitespace();
            if (peek(']')) { index++; return out; }
            while (true) {
                out.add(parseValue(depth));
                skipWhitespace();
                if (peek(',')) { index++; continue; }
                if (peek(']')) { index++; return out; }
                throw new IllegalArgumentException("expected comma or bracket");
            }
        }

        private String parseString() {
            index++;
            StringBuilder out = new StringBuilder();
            while (index < text.length()) {
                char c = text.charAt(index++);
                if (c == '"') return out.toString();
                if (c != '\\') {
                    out.append(c);
                    continue;
                }
                if (index >= text.length()) throw new IllegalArgumentException("escape at end");
                char escaped = text.charAt(index++);
                switch (escaped) {
                    case '"': out.append('"'); break;
                    case '\\': out.append('\\'); break;
                    case '/': out.append('/'); break;
                    case 'b': out.append('\b'); break;
                    case 'f': out.append('\f'); break;
                    case 'n': out.append('\n'); break;
                    case 'r': out.append('\r'); break;
                    case 't': out.append('\t'); break;
                    case 'u':
                        if (index + 4 > text.length()) {
                            throw new IllegalArgumentException("bad unicode escape");
                        }
                        int code = 0;
                        for (int i = 0; i < 4; i++) {
                            int digit = Character.digit(text.charAt(index++), 16);
                            if (digit < 0) {
                                throw new IllegalArgumentException("bad unicode escape");
                            }
                            code = (code << 4) | digit;
                        }
                        out.append((char) code);
                        break;
                    default:
                        throw new IllegalArgumentException("bad escape");
                }
            }
            throw new IllegalArgumentException("unterminated string");
        }

        private Object parseNumber() {
            int start = index;
            if (peek('-')) index++;
            while (index < text.length() && Character.isDigit(text.charAt(index))) index++;
            boolean fraction = false;
            if (index < text.length() && text.charAt(index) == '.') {
                fraction = true;
                index++;
                while (index < text.length() && Character.isDigit(text.charAt(index))) index++;
            }
            if (index < text.length()
                    && (text.charAt(index) == 'e' || text.charAt(index) == 'E')) {
                fraction = true;
                index++;
                if (index < text.length()
                        && (text.charAt(index) == '+' || text.charAt(index) == '-')) index++;
                while (index < text.length() && Character.isDigit(text.charAt(index))) index++;
            }
            String number = text.substring(start, index);
            if (number.isEmpty() || "-".equals(number)) {
                throw new IllegalArgumentException("bad number");
            }
            try {
                if (!fraction) return Long.valueOf(number);
                return Double.valueOf(number);
            } catch (NumberFormatException error) {
                throw new IllegalArgumentException("bad number");
            }
        }

        private void expect(String literal) {
            if (!text.startsWith(literal, index)) {
                throw new IllegalArgumentException("expected " + literal);
            }
            index += literal.length();
        }

        private boolean peek(char c) {
            return index < text.length() && text.charAt(index) == c;
        }

        private void skipWhitespace() {
            while (index < text.length()) {
                char c = text.charAt(index);
                if (c == ' ' || c == '\t' || c == '\n' || c == '\r') index++;
                else return;
            }
        }
    }
}
