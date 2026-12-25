package de.pixelphotouploader.companion;

import android.app.KeyguardManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Looper;
import android.os.SystemClock;

import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Bidirektionaler HTTP-Kanal zum ZimaOS-Server. Sendet Telemetrie an
 * {@link ServerLinkPolicy#HEARTBEAT_PATH} und fuehrt zurueckgegebene Befehle
 * aus. Resilio-Sync und der Batch-Ablauf bleiben unberuehrt.
 *
 * <p>Der Kanal ist bewusst komplett defensiv: jede Messung und jeder Aufruf
 * ist abgesichert, damit ein nicht erreichbarer Server niemals die Sicherung
 * verzoegert oder die App abstuerzen laesst.
 */
final class ServerLinkClient {
    private static final String PREF_SERVER_URL = "serverUrl";
    private static final String PREF_LAST_SYNC_AT = "lastServerSyncAt";
    private static final String PREF_LAST_SYNC_STATUS = "lastServerSyncStatus";
    private static final String PREF_LAST_SYNC_ATTEMPT_AT = "lastServerSyncAttemptAt";

    private static final int CONNECT_TIMEOUT_MS = 5_000;
    private static final int READ_TIMEOUT_MS = 8_000;
    private static final int RECEIPT_CONNECT_TIMEOUT_MS = 10_000;
    private static final int RECEIPT_READ_TIMEOUT_MS = 15_000;
    private static final int MAX_RESPONSE_BYTES = 256 * 1024;
    private static final int LOG_TAIL_LINES = 30;

    private static final ExecutorService EXECUTOR = Executors.newSingleThreadExecutor(runnable -> {
        Thread thread = new Thread(runnable, "ServerLink");
        thread.setDaemon(true);
        return thread;
    });
    private static final AtomicBoolean QUEUED = new AtomicBoolean(false);

    private ServerLinkClient() {}

    static void triggerAsync(Context context) {
        if (context == null) return;
        final Context app;
        try {
            Context application = context.getApplicationContext();
            app = application == null ? context : application;
        } catch (Throwable ignored) {
            return;
        }
        if (!QUEUED.compareAndSet(false, true)) return;
        try {
            EXECUTOR.execute(() -> {
                try {
                    syncNow(app);
                } catch (Throwable ignored) {
                } finally {
                    QUEUED.set(false);
                }
            });
        } catch (Throwable ignored) {
            QUEUED.set(false);
        }
    }

    static void triggerIfDue(Context context, long minIntervalMs) {
        if (context == null) return;
        try {
            Context application = context.getApplicationContext();
            Context app = application == null ? context : application;
            long now = System.currentTimeMillis();
            long last = AppState.prefs(app).getLong(PREF_LAST_SYNC_ATTEMPT_AT, 0L);
            long interval = Math.max(0L, minIntervalMs);
            if (last > 0L && now >= last && now - last < interval) return;
            triggerAsync(app);
        } catch (Throwable ignored) { }
    }

    static void syncNow(Context context) {
        if (context == null) return;
        final Context app;
        try {
            Context application = context.getApplicationContext();
            app = application == null ? context : application;
        } catch (Throwable ignored) {
            return;
        }
        try {
            if (Looper.myLooper() == Looper.getMainLooper()) {
                triggerAsync(app);
                return;
            }
        } catch (Throwable ignored) { }

        SharedPreferences prefs = null;
        try {
            prefs = AppState.prefs(app);
            String baseUrl = ServerLinkPolicy.normalizeBaseUrl(
                    prefs.getString(PREF_SERVER_URL, ServerLinkPolicy.DEFAULT_SERVER_URL));
            if (baseUrl.isEmpty()) return;
            String token = AppState.serverToken(app);
            prefs.edit().putLong(PREF_LAST_SYNC_ATTEMPT_AT, System.currentTimeMillis()).apply();

            ServerLinkPolicy.Heartbeat heartbeat = collectHeartbeat(app, prefs);
            String target = baseUrl + ServerLinkPolicy.HEARTBEAT_PATH;
            HttpResult response = postJson(target,
                    ServerLinkPolicy.buildHeartbeatJson(heartbeat, null),
                    token, CONNECT_TIMEOUT_MS, READ_TIMEOUT_MS);
            if (response.code < 200 || response.code >= 300) {
                storeStatus(prefs, "HTTP " + response.code + bodySuffix(response.body));
                return;
            }

            List<ServerLinkPolicy.RemoteCommand> commands =
                    ServerLinkPolicy.parseCommands(response.body);
            List<ServerLinkPolicy.CommandResult> results = new ArrayList<>();
            for (ServerLinkPolicy.RemoteCommand command : commands) {
                ServerLinkPolicy.CommandResult result = executeCommand(app, command, heartbeat);
                results.add(result);
                try {
                    AppState.log(app, "[SERVER] " + command.action + " -> "
                            + (result.ok ? "OK" : "FEHLER") + ": " + result.message);
                } catch (Throwable ignored) { }
            }
            if (results.isEmpty()) {
                storeStatus(prefs, "OK");
                return;
            }

            HttpResult followUp = postJson(target,
                    ServerLinkPolicy.buildHeartbeatJson(heartbeat, results),
                    token, CONNECT_TIMEOUT_MS, READ_TIMEOUT_MS);
            if (followUp.code >= 200 && followUp.code < 300) {
                storeStatus(prefs, "OK");
            } else {
                storeStatus(prefs, "Befehlsantwort: HTTP " + followUp.code
                        + bodySuffix(followUp.body));
            }
        } catch (Throwable error) {
            try {
                if (prefs == null) prefs = AppState.prefs(app);
                storeStatus(prefs, "Fehler: " + shortError(error));
            } catch (Throwable ignored) { }
        }
    }

    private static ServerLinkPolicy.Heartbeat collectHeartbeat(Context context,
            SharedPreferences prefs) {
        ServerLinkPolicy.Heartbeat heartbeat = new ServerLinkPolicy.Heartbeat();
        try { heartbeat.appVersion = safe(BuildConfig.VERSION_NAME); } catch (Throwable ignored) { }
        try { heartbeat.deviceModel = safe(Build.MODEL); } catch (Throwable ignored) { }
        try { heartbeat.androidVersion = safe(Build.VERSION.RELEASE); } catch (Throwable ignored) { }
        try { heartbeat.phase = safe(AppState.phase(context)); } catch (Throwable ignored) { }
        try {
            String detail = safe(prefs.getString("detail", ""));
            if (AppState.isHttpSync(context)) {
                String pullStatus = AppState.pullStatus(context);
                if (!pullStatus.isEmpty()) {
                    detail = detail.isEmpty() ? pullStatus : detail + " | " + pullStatus;
                }
            }
            heartbeat.detail = detail;
        } catch (Throwable ignored) { }
        try { heartbeat.serviceStatus = safe(prefs.getString("serviceStatus", "")); } catch (Throwable ignored) { }
        try { heartbeat.enabled = prefs.getBoolean("enabled", false); } catch (Throwable ignored) { }
        try { heartbeat.monitorRunning = BackupMonitorService.isRunning(context); } catch (Throwable ignored) { }
        try { heartbeat.accessibilityEnabled = BackupMonitorService.accessibilityEnabled(context); } catch (Throwable ignored) { }
        try {
            KeyguardManager manager =
                    (KeyguardManager) context.getSystemService(Context.KEYGUARD_SERVICE);
            heartbeat.keyguardLocked = manager != null && manager.isKeyguardLocked();
        } catch (Throwable ignored) { }
        try { heartbeat.wifiIp = wifiIp(); } catch (Throwable ignored) { }
        try { fillBattery(context, heartbeat); } catch (Throwable ignored) { }
        try {
            long[] storage = HeartbeatWorker.measureStorage(context);
            heartbeat.storageFreeBytes = storage[0];
            heartbeat.storageTotalBytes = storage[1];
        } catch (Throwable ignored) { }
        try { heartbeat.visibleFiles = prefs.getInt("visibleFiles", 0); } catch (Throwable ignored) { }
        try { heartbeat.visibleBytes = prefs.getLong("visibleBytes", 0L); } catch (Throwable ignored) { }
        try { heartbeat.photosRemaining = prefs.getInt("photosRemaining", -1); } catch (Throwable ignored) { }
        try { heartbeat.completedTotal = prefs.getInt("completedTotal", 0); } catch (Throwable ignored) { }
        try { heartbeat.refusedCount = AppState.refusedTokens(context).size(); } catch (Throwable ignored) { }
        try { heartbeat.uptimeSeconds = SystemClock.elapsedRealtime() / 1000L; } catch (Throwable ignored) { }
        try {
            String tail = AppState.readLogTail(context, LOG_TAIL_LINES);
            if (tail != null) {
                for (String line : tail.split("\\r?\\n")) {
                    if (!line.isEmpty()) heartbeat.logTail.add(line);
                }
                while (heartbeat.logTail.size() > LOG_TAIL_LINES) heartbeat.logTail.remove(0);
            }
        } catch (Throwable ignored) { }
        return heartbeat;
    }

    private static void fillBattery(Context context, ServerLinkPolicy.Heartbeat heartbeat) {
        Intent battery = context.registerReceiver(null,
                new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (battery == null) return;
        int level = battery.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = battery.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
        if (level >= 0 && scale > 0) {
            heartbeat.batteryPct = Math.min(100, Math.max(0, level * 100 / scale));
        }
        int status = battery.getIntExtra(BatteryManager.EXTRA_STATUS, -1);
        heartbeat.charging = status == BatteryManager.BATTERY_STATUS_CHARGING
                || status == BatteryManager.BATTERY_STATUS_FULL;
    }

    private static String wifiIp() {
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            if (interfaces == null) return "";
            while (interfaces.hasMoreElements()) {
                NetworkInterface network = interfaces.nextElement();
                if (network == null || network.isLoopback() || !network.isUp()) continue;
                Enumeration<InetAddress> addresses = network.getInetAddresses();
                while (addresses.hasMoreElements()) {
                    InetAddress address = addresses.nextElement();
                    if (address instanceof Inet4Address && !address.isLoopbackAddress()) {
                        String host = address.getHostAddress();
                        if (host != null && !host.isEmpty()) return host;
                    }
                }
            }
        } catch (Throwable ignored) { }
        return "";
    }

    private static ServerLinkPolicy.CommandResult executeCommand(Context context,
            ServerLinkPolicy.RemoteCommand command, ServerLinkPolicy.Heartbeat heartbeat) {
        try {
            if ("diagnose".equals(command.action)) {
                return new ServerLinkPolicy.CommandResult(command.id, true,
                        diagnoseText(heartbeat));
            }
            if ("clear_archive".equals(command.action)) {
                int deleted = 0;
                for (String folder : AppState.effectiveFolders(context)) {
                    deleted += ResilioArchiveCleaner.purge(new File(folder, ".sync/Archive"));
                }
                return new ServerLinkPolicy.CommandResult(command.id, true,
                        deleted + " Datei(en) aus .sync/Archive gelöscht.");
            }
            if ("pull_now".equals(command.action)) {
                BatchPullClient.triggerAsync(context);
                return new ServerLinkPolicy.CommandResult(command.id, true,
                        "HTTP-Abruf angestoßen");
            }
            if ("reset_error".equals(command.action)) {
                AppState.resetErrorState(context,
                        "Fehlerzustand per Fernbefehl zurückgesetzt.");
                return new ServerLinkPolicy.CommandResult(command.id, true,
                        "Fehlerzustand zurückgesetzt.");
            }
            if ("restart_photos".equals(command.action)) {
                boolean posted = PhotosAccessibilityService.requestRemoteRestart(
                        "Neustart per Fernbefehl vom Server");
                return new ServerLinkPolicy.CommandResult(command.id, posted, posted
                        ? "Google Fotos wird neu gestartet."
                        : "Bedienungshilfe ist nicht aktiv; Neustart nicht möglich.");
            }
        } catch (Throwable error) {
            return new ServerLinkPolicy.CommandResult(command.id, false,
                    "Fehler: " + shortError(error));
        }
        return new ServerLinkPolicy.CommandResult(command.id, false,
                "Unbekannter Befehl.");
    }

    private static String diagnoseText(ServerLinkPolicy.Heartbeat heartbeat) {
        StringBuilder text = new StringBuilder();
        text.append("Phase: ")
                .append(heartbeat.phase.isEmpty() ? "unbekannt" : heartbeat.phase);
        if (!heartbeat.detail.isEmpty()) text.append(" – ").append(heartbeat.detail);
        text.append("\nBedienungshilfe: ")
                .append(heartbeat.accessibilityEnabled ? "aktiv" : "aus");
        try {
            text.append('\n').append(PhotosAccessibilityService.captureDiagnosticsSummary());
        } catch (Throwable error) {
            text.append("\nDiagnose nicht verfügbar: ").append(shortError(error));
        }
        text.append("\nSpeicher: ").append(formatBytes(heartbeat.storageFreeBytes))
                .append(" frei von ").append(formatBytes(heartbeat.storageTotalBytes));
        text.append("\nAkku: ")
                .append(heartbeat.batteryPct >= 0 ? heartbeat.batteryPct + " %" : "unbekannt")
                .append(heartbeat.charging ? " (lädt)" : "");
        text.append("\nWLAN-IP: ")
                .append(heartbeat.wifiIp.isEmpty() ? "unbekannt" : heartbeat.wifiIp);
        return text.toString();
    }

    private static String formatBytes(long bytes) {
        if (bytes < 0L) return "unbekannt";
        return String.format(Locale.GERMANY, "%.1f GiB", bytes / 1073741824.0);
    }

    static boolean postReceipt(Context context, String receiptJson) {
        if (context == null || receiptJson == null || receiptJson.trim().isEmpty()) return false;
        try {
            Context application = context.getApplicationContext();
            Context app = application == null ? context : application;
            String baseUrl = ServerLinkPolicy.normalizeBaseUrl(AppState.serverUrl(app));
            if (baseUrl.isEmpty()) {
                AppState.log(app, "[HTTP] Rückbeleg nicht gesendet: Server-URL ist leer.");
                return false;
            }
            String target = baseUrl + ServerLinkPolicy.RECEIPT_PATH;
            String token = AppState.serverToken(app);
            HttpResult response = postJson(target, receiptJson, token,
                    RECEIPT_CONNECT_TIMEOUT_MS, RECEIPT_READ_TIMEOUT_MS);
            if (response.code >= 200 && response.code < 300) {
                return true;
            }
            AppState.log(app, "[HTTP] Rückbeleg abgelehnt: HTTP " + response.code
                    + bodySuffix(response.body));
            return false;
        } catch (Throwable error) {
            try {
                AppState.log(context, "[HTTP] Rückbeleg-POST fehlgeschlagen: " + shortError(error));
            } catch (Throwable ignored) { }
            return false;
        }
    }

    private static HttpResult postJson(String target, String body, String token,
                                       int connectTimeoutMs, int readTimeoutMs) throws Exception {
        HttpURLConnection connection = null;
        try {
            byte[] payload = body.getBytes(StandardCharsets.UTF_8);
            connection = (HttpURLConnection) new URL(target).openConnection();
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(connectTimeoutMs);
            connection.setReadTimeout(readTimeoutMs);
            connection.setDoOutput(true);
            connection.setUseCaches(false);
            connection.setFixedLengthStreamingMode(payload.length);
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            connection.setRequestProperty("Accept", "application/json");
            if (token != null && !token.isEmpty()) {
                connection.setRequestProperty(ServerLinkPolicy.TOKEN_HEADER, token);
            }
            try (OutputStream output = connection.getOutputStream()) {
                output.write(payload);
            }
            int code = connection.getResponseCode();
            InputStream input = code >= 200 && code < 300
                    ? connection.getInputStream() : connection.getErrorStream();
            String text = input == null ? "" : readLimited(input, MAX_RESPONSE_BYTES);
            return new HttpResult(code, text);
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static String readLimited(InputStream input, int limit) {
        StringBuilder out = new StringBuilder();
        try (InputStream stream = input) {
            byte[] buffer = new byte[4096];
            int total = 0;
            int read;
            while (total < limit && (read = stream.read(buffer)) >= 0) {
                int allowed = Math.min(read, limit - total);
                out.append(new String(buffer, 0, allowed, StandardCharsets.UTF_8));
                total += allowed;
            }
        } catch (Throwable ignored) { }
        return out.toString();
    }

    private static void storeStatus(SharedPreferences prefs, String status) {
        if (prefs == null) return;
        try {
            prefs.edit()
                    .putLong(PREF_LAST_SYNC_AT, System.currentTimeMillis())
                    .putString(PREF_LAST_SYNC_STATUS, status == null ? "" : status)
                    .apply();
        } catch (Throwable ignored) { }
    }

    private static String bodySuffix(String body) {
        if (body == null) return "";
        String flat = body.replaceAll("\\s+", " ").trim();
        if (flat.isEmpty()) return "";
        if (flat.length() > 160) flat = flat.substring(0, 160);
        return " – " + flat;
    }

    private static String shortError(Throwable error) {
        if (error == null) return "unbekannt";
        String message = error.getMessage();
        if (message == null || message.trim().isEmpty()) {
            message = error.getClass().getSimpleName();
        }
        message = message.replaceAll("\\s+", " ").trim();
        if (message.length() > 160) message = message.substring(0, 160);
        return message;
    }

    private static String safe(String value) {
        return value == null ? "" : value;
    }

    private static final class HttpResult {
        final int code;
        final String body;

        HttpResult(int code, String body) {
            this.code = code;
            this.body = body == null ? "" : body;
        }
    }
}
