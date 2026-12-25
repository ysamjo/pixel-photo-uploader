package de.pixelphotouploader.companion;

import org.junit.Test;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class ServerLinkPolicyTest {

    @Test
    public void normalizeBaseUrlTrimsAndStripsTrailingSlashes() {
        assertEquals("http://192.168.178.162:8088",
                ServerLinkPolicy.normalizeBaseUrl("  http://192.168.178.162:8088///  "));
        assertEquals("https://photos.example.com/api",
                ServerLinkPolicy.normalizeBaseUrl("HTTPS://photos.example.com/api/"));
        assertEquals("http://192.168.178.162:8088",
                ServerLinkPolicy.normalizeBaseUrl(ServerLinkPolicy.DEFAULT_SERVER_URL));
        assertEquals("https://[::1]:8443",
                ServerLinkPolicy.normalizeBaseUrl("https://[::1]:8443/"));
    }

    @Test
    public void normalizeBaseUrlRejectsInvalidValues() {
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl(null));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl(""));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("   "));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("ftp://192.168.178.162:8088"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("192.168.178.162:8088"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://///"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http:///path"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http:// host:8088"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://ho st:8088"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://:8088"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://host:"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://host:abc"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://host:70000"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://host:0"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://host\n/x"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://user@host:8088/"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://host:8088?foo=1"));
        assertEquals("", ServerLinkPolicy.normalizeBaseUrl("http://host:8088#frag"));
    }

    @Test
    public void jsonEscapeEscapesControlAndQuoteCharacters() {
        assertEquals("", ServerLinkPolicy.jsonEscape(null));
        assertEquals("unveraendert", ServerLinkPolicy.jsonEscape("unveraendert"));
        assertEquals("a\\\"b\\\\c", ServerLinkPolicy.jsonEscape("a\"b\\c"));
        assertEquals("zeile1\\nzeile2\\r\\t\\b\\f",
                ServerLinkPolicy.jsonEscape("zeile1\nzeile2\r\t\b\f"));
        assertEquals("\\u0001\\u001f", ServerLinkPolicy.jsonEscape("\u0001\u001f"));
        assertEquals("Überwachung läuft – „ok“", ServerLinkPolicy.jsonEscape("Überwachung läuft – „ok“"));
    }

    @Test
    public void buildHeartbeatJsonContainsAllFieldsAndEscapesValues() {
        ServerLinkPolicy.Heartbeat heartbeat = new ServerLinkPolicy.Heartbeat();
        heartbeat.appVersion = "1.2.20";
        heartbeat.deviceModel = "Pixel \"1\"";
        heartbeat.androidVersion = "10";
        heartbeat.phase = "WAIT_BACKUP";
        heartbeat.detail = "line1\nline2";
        heartbeat.serviceStatus = "Bereit";
        heartbeat.enabled = true;
        heartbeat.monitorRunning = true;
        heartbeat.accessibilityEnabled = true;
        heartbeat.keyguardLocked = false;
        heartbeat.wifiIp = "192.168.178.117";
        heartbeat.batteryPct = 87;
        heartbeat.charging = true;
        heartbeat.storageFreeBytes = 1000L;
        heartbeat.storageTotalBytes = 2000L;
        heartbeat.visibleFiles = 12;
        heartbeat.visibleBytes = 3456L;
        heartbeat.photosRemaining = 7;
        heartbeat.completedTotal = 99;
        heartbeat.refusedCount = 2;
        heartbeat.uptimeSeconds = 3600L;
        heartbeat.logTail = new ArrayList<>(Arrays.asList("a", "b\"c"));

        List<ServerLinkPolicy.CommandResult> results = new ArrayList<>(Arrays.asList(
                new ServerLinkPolicy.CommandResult("c1", true, "ok"),
                new ServerLinkPolicy.CommandResult("c2", false, "Fehler: \"x\"\nneu")));

        String expected = "{"
                + "\"app_version\":\"1.2.20\","
                + "\"device_model\":\"Pixel \\\"1\\\"\","
                + "\"android_version\":\"10\","
                + "\"phase\":\"WAIT_BACKUP\","
                + "\"detail\":\"line1\\nline2\","
                + "\"service_status\":\"Bereit\","
                + "\"enabled\":true,"
                + "\"monitor_running\":true,"
                + "\"accessibility_enabled\":true,"
                + "\"keyguard_locked\":false,"
                + "\"wifi_ip\":\"192.168.178.117\","
                + "\"battery_pct\":87,"
                + "\"charging\":true,"
                + "\"storage_free_bytes\":1000,"
                + "\"storage_total_bytes\":2000,"
                + "\"visible_files\":12,"
                + "\"visible_bytes\":3456,"
                + "\"photos_remaining\":7,"
                + "\"completed_total\":99,"
                + "\"refused_count\":2,"
                + "\"uptime_seconds\":3600,"
                + "\"log_tail\":[\"a\",\"b\\\"c\"],"
                + "\"results\":["
                + "{\"id\":\"c1\",\"ok\":true,\"message\":\"ok\"},"
                + "{\"id\":\"c2\",\"ok\":false,\"message\":\"Fehler: \\\"x\\\"\\nneu\"}"
                + "]"
                + "}";
        assertEquals(expected, ServerLinkPolicy.buildHeartbeatJson(heartbeat, results));
    }

    @Test
    public void buildHeartbeatJsonIsNullSafe() {
        String json = ServerLinkPolicy.buildHeartbeatJson(null, null);
        assertTrue(json.startsWith("{\"app_version\":\"\","));
        assertTrue(json.contains("\"enabled\":false"));
        assertTrue(json.contains("\"battery_pct\":-1"));
        assertTrue(json.contains("\"storage_free_bytes\":-1"));
        assertTrue(json.contains("\"storage_total_bytes\":-1"));
        assertTrue(json.contains("\"photos_remaining\":-1"));
        assertTrue(json.contains("\"log_tail\":[]"));
        assertTrue(json.contains("\"results\":[]"));
        assertTrue(json.endsWith("}"));

        List<ServerLinkPolicy.CommandResult> results = new ArrayList<>();
        results.add(new ServerLinkPolicy.CommandResult(null, false, null));
        String withNullResult = ServerLinkPolicy.buildHeartbeatJson(new ServerLinkPolicy.Heartbeat(), results);
        assertTrue(withNullResult.contains(
                "\"results\":[{\"id\":\"\",\"ok\":false,\"message\":\"\"}]"));
    }

    @Test
    public void parseCommandsAcceptsAllowedActionsInOrder() {
        String json = "{\"commands\":["
                + "{\"id\":\"1\",\"action\":\"diagnose\"},"
                + "{\"id\":\"2\",\"action\":\"clear_archive\"},"
                + "{\"id\":\"3\",\"action\":\"restart_photos\"},"
                + "{\"id\":\"4\",\"action\":\"reset_error\"},"
                + "{\"id\":\"5\",\"action\":\"pull_now\"}"
                + "]}";
        List<ServerLinkPolicy.RemoteCommand> commands = ServerLinkPolicy.parseCommands(json);
        assertEquals(5, commands.size());
        assertEquals("1", commands.get(0).id);
        assertEquals("diagnose", commands.get(0).action);
        assertEquals("2", commands.get(1).id);
        assertEquals("clear_archive", commands.get(1).action);
        assertEquals("3", commands.get(2).id);
        assertEquals("restart_photos", commands.get(2).action);
        assertEquals("4", commands.get(3).id);
        assertEquals("reset_error", commands.get(3).action);
        assertEquals("5", commands.get(4).id);
        assertEquals("pull_now", commands.get(4).action);
    }

    @Test
    public void parseCommandsFiltersUnknownAndMalformedEntries() {
        String json = "{\"commands\":["
                + "{\"id\":\"a\",\"action\":\"diagnose\"},"
                + "{\"id\":\"b\",\"action\":\"reboot\"},"
                + "{\"id\":\"\",\"action\":\"diagnose\"},"
                + "{\"id\":\"   \",\"action\":\"diagnose\"},"
                + "{\"id\":5,\"action\":\"diagnose\"},"
                + "{\"action\":\"diagnose\"},"
                + "{\"id\":\"x\"},"
                + "42,null,\"text\",[],"
                + "{\"id\":\" e \",\"action\":\" RESET_ERROR \"},"
                + "{\"id\":\"c\",\"action\":\"DIAGNOSE\"}"
                + "]}";
        List<ServerLinkPolicy.RemoteCommand> commands = ServerLinkPolicy.parseCommands(json);
        assertEquals(3, commands.size());
        assertEquals("a", commands.get(0).id);
        assertEquals("diagnose", commands.get(0).action);
        assertEquals("e", commands.get(1).id);
        assertEquals("reset_error", commands.get(1).action);
        assertEquals("c", commands.get(2).id);
        assertEquals("diagnose", commands.get(2).action);
    }

    @Test
    public void parseCommandsDecodesEscapesAndIgnoresExtraFields() {
        String json = "{\"version\":2,\"commands\":[{\"id\":\"a\\\"b\\\\c\","
                + "\"action\":\"diagnose\",\"extra\":{\"nested\":[1,2,3]}}],\"ok\":true}";
        List<ServerLinkPolicy.RemoteCommand> commands = ServerLinkPolicy.parseCommands(json);
        assertEquals(1, commands.size());
        assertEquals("a\"b\\c", commands.get(0).id);
        assertEquals("diagnose", commands.get(0).action);
    }

    @Test
    public void parseCommandsReturnsEmptyOnInvalidJson() {
        assertTrue(ServerLinkPolicy.parseCommands(null).isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("   ").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("not json").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{\"commands\":").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{\"commands\":[}").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{\"commands\":[]} extra").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{\"commands\":\"diagnose\"}").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{\"commands\":{}}").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{}").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("[]").isEmpty());
        assertTrue(ServerLinkPolicy.parseCommands("{\"commands\":[{\"id\":\"1\",\"action\":\"diagnose\"}")
                .isEmpty());
    }

    @Test
    public void parseCommandsRejectsDeepNesting() {
        StringBuilder deep = new StringBuilder("{\"commands\":[");
        for (int i = 0; i < 60; i++) deep.append('[');
        for (int i = 0; i < 60; i++) deep.append(']');
        deep.append("]}");
        assertTrue(ServerLinkPolicy.parseCommands(deep.toString()).isEmpty());
    }

    @Test
    public void policyConstantsMatchContract() {
        assertEquals("http://192.168.178.162:8088", ServerLinkPolicy.DEFAULT_SERVER_URL);
        assertEquals("/api/companion/heartbeat", ServerLinkPolicy.HEARTBEAT_PATH);
        assertEquals("/api/companion/batches", ServerLinkPolicy.BATCHES_PATH);
        assertEquals("/api/companion/receipt", ServerLinkPolicy.RECEIPT_PATH);
        assertEquals("X-PPU-Token", ServerLinkPolicy.TOKEN_HEADER);
        assertFalse(ServerLinkPolicy.HEARTBEAT_PATH.startsWith("http"));
    }
}
