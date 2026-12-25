package de.pixelphotouploader.companion;

import android.content.Context;
import android.content.SharedPreferences;
import android.media.MediaScannerConnection;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Eigenstaendiger HTTP-Batch-Downloader auf einem separaten Daemon-Thread,
 * damit laufende Dateiuebertragungen niemals den Herzschlagkanal in
 * {@link ServerLinkClient} blockieren.
 */
final class BatchPullClient {
    private static final String PREF_LAST_PULL_ATTEMPT_AT = "lastBatchPullAttemptAt";

    private static final int CONNECT_TIMEOUT_MS = 10_000;
    private static final int LIST_READ_TIMEOUT_MS = 15_000;
    private static final int FILE_READ_TIMEOUT_MS = 60_000;
    private static final int MAX_LIST_BYTES = 2 * 1024 * 1024;
    private static final int BUFFER_SIZE = 64 * 1024;
    private static final int MAX_FILE_ATTEMPTS = 3;
    private static final long[] RETRY_BACKOFF_MS = new long[]{2_000L, 5_000L};
    private static final long PROGRESS_THROTTLE_MS = 1_000L;

    private static final ExecutorService EXECUTOR = Executors.newSingleThreadExecutor(runnable -> {
        Thread thread = new Thread(runnable, "BatchPull");
        thread.setDaemon(true);
        return thread;
    });
    private static final AtomicBoolean RUNNING = new AtomicBoolean(false);

    private enum DownloadOutcome {
        OK,
        SKIP_MISSING,
        RETRY_LATER
    }

    private BatchPullClient() {}

    static void triggerAsync(Context context) {
        if (context == null) return;
        final Context app;
        try {
            Context application = context.getApplicationContext();
            app = application == null ? context : application;
        } catch (Throwable ignored) {
            return;
        }
        try {
            if (!AppState.isEnabled(app) || !AppState.isHttpSync(app)) return;
            if (ServerLinkPolicy.normalizeBaseUrl(AppState.serverUrl(app)).isEmpty()) return;
        } catch (Throwable ignored) {
            return;
        }
        if (!RUNNING.compareAndSet(false, true)) return;
        try {
            EXECUTOR.execute(() -> {
                try {
                    pullNow(app);
                } catch (Throwable error) {
                    try {
                        AppState.log(app, "[HTTP] Batch-Abruf fehlgeschlagen: " + shortError(error));
                        AppState.setPullStatus(app, "Abruffehler: " + shortError(error));
                    } catch (Throwable ignored) { }
                } finally {
                    RUNNING.set(false);
                }
            });
        } catch (Throwable ignored) {
            RUNNING.set(false);
        }
    }

    static void triggerIfDue(Context context, long minIntervalMs) {
        if (context == null) return;
        try {
            Context application = context.getApplicationContext();
            Context app = application == null ? context : application;
            if (!AppState.isEnabled(app) || !AppState.isHttpSync(app)) return;
            if (ServerLinkPolicy.normalizeBaseUrl(AppState.serverUrl(app)).isEmpty()) return;
            long now = System.currentTimeMillis();
            long last = AppState.prefs(app).getLong(PREF_LAST_PULL_ATTEMPT_AT, 0L);
            long interval = Math.max(0L, minIntervalMs);
            if (last > 0L && now >= last && now - last < interval) return;
            triggerAsync(app);
        } catch (Throwable ignored) { }
    }

    private static void pullNow(Context app) {
        if (!AppState.isEnabled(app) || !AppState.isHttpSync(app)) return;
        String baseUrl = ServerLinkPolicy.normalizeBaseUrl(AppState.serverUrl(app));
        if (baseUrl.isEmpty()) return;

        SharedPreferences prefs = AppState.prefs(app);
        prefs.edit().putLong(PREF_LAST_PULL_ATTEMPT_AT, System.currentTimeMillis()).apply();
        String token = AppState.serverToken(app);

        String listUrl = baseUrl + ServerLinkPolicy.BATCHES_PATH;
        HttpResult listResponse;
        try {
            listResponse = getText(listUrl, token);
        } catch (Throwable error) {
            AppState.log(app, "[HTTP] Batch-Liste nicht erreichbar: " + shortError(error));
            AppState.setPullStatus(app, "Server nicht erreichbar");
            return;
        }
        if (listResponse.code < 200 || listResponse.code >= 300) {
            AppState.log(app, "[HTTP] Batch-Liste abgelehnt: HTTP " + listResponse.code);
            AppState.setPullStatus(app, "Batch-Abruf HTTP " + listResponse.code);
            return;
        }

        List<BatchPullPolicy.RemoteBatch> remoteBatches =
                BatchPullPolicy.parseBatchesResponse(listResponse.body);
        File httpRoot = new File(AppState.httpFolder(app));
        File batchesDir = new File(httpRoot, "Batches");

        cleanupStaleBatches(app, prefs, batchesDir, remoteBatches);

        if (remoteBatches.isEmpty()) {
            AppState.setPullStatus(app, "Keine offenen Batches");
            return;
        }
        if (!batchesDir.exists() && !batchesDir.mkdirs()) {
            AppState.log(app, "[HTTP] Batch-Verzeichnis konnte nicht erstellt werden: " + batchesDir);
            AppState.setPullStatus(app, "Zielordner nicht beschreibbar");
            return;
        }

        for (BatchPullPolicy.RemoteBatch batch : remoteBatches) {
            if (!AppState.isEnabled(app) || !AppState.isHttpSync(app)) return;
            File batchDir = new File(batchesDir, batch.batchId);
            if (isAlreadyComplete(batchDir, batch)) {
                continue;
            }
            if (!batchDir.exists() && !batchDir.mkdirs()) {
                AppState.log(app, "[HTTP] Batch-Ordner konnte nicht erstellt werden: " + batchDir);
                AppState.setPullStatus(app, "Ordnerfehler bei Batch " + batch.batchId);
                return;
            }

            long remainingBytes = computeRemainingBytes(batchDir, batch);
            long[] storage = HeartbeatWorker.measureStorage(app);
            if (!BatchPullPolicy.hasEnoughSpace(storage[0], remainingBytes)) {
                String message = String.format(Locale.GERMANY,
                        "Nicht genug Speicher für Batch %s (frei: %s, benötigt: %s, Reserve: 1,0 GiB)",
                        batch.batchId, formatBytes(storage[0]), formatBytes(remainingBytes));
                AppState.log(app, "[HTTP] " + message);
                AppState.setPullStatus(app, "Speicher voll – " + batch.batchId + " pausiert");
                return;
            }

            if (!downloadBatch(app, prefs, baseUrl, token, batch, batchDir)) {
                return;
            }
        }
    }

    private static boolean downloadBatch(Context app, SharedPreferences prefs, String baseUrl, String token,
                                         BatchPullPolicy.RemoteBatch batch, File batchDir) {
        int totalFiles = batch.files.size();
        int doneFiles = 0;
        long doneBytes = 0L;
        List<String> mediaPaths = new ArrayList<>();

        for (BatchPullPolicy.RemoteFile file : batch.files) {
            if (!AppState.isEnabled(app) || !AppState.isHttpSync(app)) return false;

            File finalFile = new File(batchDir, file.stagedName);
            if (finalFile.isFile() && finalFile.length() == file.size
                    && verifyFileSha256(finalFile, file.sha256)) {
                doneFiles++;
                doneBytes += file.size;
                mediaPaths.add(finalFile.getAbsolutePath());
                AppState.setPullStatus(app,
                        BatchPullPolicy.formatPullStatus(batch.batchId, doneFiles, totalFiles, doneBytes));
                continue;
            }
            if (finalFile.isFile()) {
                finalFile.delete();
            }

            File partFile = new File(batchDir, file.stagedName + ".part");
            if (partFile.isFile() && partFile.length() == file.size) {
                if (verifyFileSha256(partFile, file.sha256) && replaceFinal(partFile, finalFile)) {
                    doneFiles++;
                    doneBytes += file.size;
                    mediaPaths.add(finalFile.getAbsolutePath());
                    AppState.setPullStatus(app,
                            BatchPullPolicy.formatPullStatus(batch.batchId, doneFiles, totalFiles, doneBytes));
                    continue;
                } else {
                    partFile.delete();
                }
            }

            DownloadOutcome outcome = DownloadOutcome.RETRY_LATER;
            for (int attempt = 1; attempt <= MAX_FILE_ATTEMPTS; attempt++) {
                if (!AppState.isEnabled(app) || !AppState.isHttpSync(app)) return false;
                AppState.setPullStatus(app,
                        BatchPullPolicy.formatPullStatus(batch.batchId, doneFiles, totalFiles, doneBytes));
                outcome = downloadFile(app, baseUrl, token, batch.batchId, file, partFile, finalFile,
                        doneFiles, totalFiles, doneBytes);
                if (outcome == DownloadOutcome.OK || outcome == DownloadOutcome.SKIP_MISSING) {
                    break;
                }
                if (attempt < MAX_FILE_ATTEMPTS) {
                    long backoff = RETRY_BACKOFF_MS[Math.min(attempt - 1, RETRY_BACKOFF_MS.length - 1)];
                    try {
                        Thread.sleep(backoff);
                    } catch (InterruptedException ignored) {
                        Thread.currentThread().interrupt();
                        return false;
                    }
                }
            }

            if (outcome != DownloadOutcome.OK) {
                String reason = outcome == DownloadOutcome.SKIP_MISSING ? "Datei fehlt auf Server (404)" : "Übertragung fehlgeschlagen";
                AppState.log(app, "[HTTP] Batch " + batch.batchId + " gestoppt bei "
                        + file.stagedName + ": " + reason);
                AppState.setPullStatus(app, "Batch " + batch.batchId + " pausiert: " + reason);
                return false;
            }
            doneFiles++;
            doneBytes += file.size;
            mediaPaths.add(finalFile.getAbsolutePath());
            AppState.setPullStatus(app,
                    BatchPullPolicy.formatPullStatus(batch.batchId, doneFiles, totalFiles, doneBytes));
        }

        if (doneFiles != totalFiles) return false;

        pruneShrunkBatchExtras(app, prefs, batchDir, batch);

        try {
            File manifest = new File(batchDir, "_batch-manifest.json");
            File ready = new File(batchDir, "_batch-ready.txt");
            writeAtomic(manifest, BatchPullPolicy.buildBatchManifestJson(batch));
            writeAtomic(ready, "READY\n");
        } catch (Throwable error) {
            AppState.log(app, "[HTTP] Manifest/Ready für Batch " + batch.batchId
                    + " konnte nicht geschrieben werden: " + shortError(error));
            AppState.setPullStatus(app, "Abschlussfehler bei Batch " + batch.batchId);
            return false;
        }

        if (!MediaFolderScanner.isCompleteBatch(batchDir)) {
            AppState.log(app, "[HTTP] Batch " + batch.batchId
                    + " nach Abschluss inkonsistent; warte auf nächsten Abruf.");
            return false;
        }

        try {
            if (!mediaPaths.isEmpty()) {
                MediaScannerConnection.scanFile(app, mediaPaths.toArray(new String[0]), null, null);
            }
        } catch (Throwable ignored) { }

        AppState.log(app, "[HTTP] Batch " + batch.batchId + " komplett geladen ("
                + doneFiles + " Dateien, " + formatBytes(doneBytes) + ").");
        AppState.setPullStatus(app,
                "Batch " + batch.batchId + " bereit (" + doneFiles + "/" + totalFiles + ")");
        return true;
    }

    private static DownloadOutcome downloadFile(Context app, String baseUrl, String token,
                                                String batchId, BatchPullPolicy.RemoteFile file,
                                                File partFile, File finalFile,
                                                int doneFiles, int totalFiles, long baseDoneBytes) {
        if (partFile.isFile() && partFile.length() > file.size) {
            partFile.delete();
        }
        long existingBytes = partFile.isFile() ? partFile.length() : 0L;
        boolean sendRange = existingBytes > 0L && existingBytes < file.size;

        String urlPath = BatchPullPolicy.buildBatchFilePath(batchId, file.stagedName);
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(baseUrl + urlPath).openConnection();
            connection.setRequestMethod("GET");
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(FILE_READ_TIMEOUT_MS);
            connection.setUseCaches(false);
            if (!token.isEmpty()) {
                connection.setRequestProperty(ServerLinkPolicy.TOKEN_HEADER, token);
            }
            if (sendRange) {
                connection.setRequestProperty("Range", "bytes=" + existingBytes + "-");
            }

            int code = connection.getResponseCode();
            BatchPullPolicy.RangeAction action =
                    BatchPullPolicy.decideRangeAction(code, sendRange ? existingBytes : 0L, file.size);
            if (action == BatchPullPolicy.RangeAction.SKIP_MISSING) {
                return DownloadOutcome.SKIP_MISSING;
            }
            if (action == BatchPullPolicy.RangeAction.RESTART_CLEAN) {
                partFile.delete();
                return DownloadOutcome.RETRY_LATER;
            }
            if (action == BatchPullPolicy.RangeAction.RETRY_LATER) {
                return DownloadOutcome.RETRY_LATER;
            }

            boolean append = action == BatchPullPolicy.RangeAction.APPEND;
            if (!append && partFile.exists() && existingBytes > 0L) {
                existingBytes = 0L;
            }
            String headerSha256 = connection.getHeaderField("X-File-Sha256");
            String expectedSha256 = !file.sha256.isEmpty()
                    ? file.sha256 : (headerSha256 == null ? "" : headerSha256.trim());

            long written = existingBytes;
            long lastProgressAt = System.currentTimeMillis();
            try (InputStream input = connection.getInputStream();
                 FileOutputStream output = new FileOutputStream(partFile, append)) {
                byte[] buffer = new byte[BUFFER_SIZE];
                int read;
                while ((read = input.read(buffer)) >= 0) {
                    if (!AppState.isEnabled(app) || !AppState.isHttpSync(app)) {
                        return DownloadOutcome.RETRY_LATER;
                    }
                    output.write(buffer, 0, read);
                    written += read;
                    long now = System.currentTimeMillis();
                    if (now - lastProgressAt >= PROGRESS_THROTTLE_MS) {
                        lastProgressAt = now;
                        AppState.setPullStatus(app,
                                BatchPullPolicy.formatPullStatus(batchId, doneFiles, totalFiles,
                                        baseDoneBytes + written));
                    }
                }
                output.flush();
            }

            long actualLen = partFile.length();
            if (actualLen != file.size) {
                AppState.log(app, "[HTTP] Größe passt nicht bei " + file.stagedName
                        + " (erwartet " + file.size + ", erhalten " + actualLen + ")");
                if (actualLen > file.size) {
                    partFile.delete();
                }
                return DownloadOutcome.RETRY_LATER;
            }
            if (!verifyFileSha256(partFile, expectedSha256)) {
                AppState.log(app, "[HTTP] SHA-256-Prüfung fehlgeschlagen bei " + file.stagedName);
                partFile.delete();
                return DownloadOutcome.RETRY_LATER;
            }
            if (!replaceFinal(partFile, finalFile)) {
                AppState.log(app, "[HTTP] Umbenennen fehlgeschlagen bei " + file.stagedName);
                return DownloadOutcome.RETRY_LATER;
            }
            return DownloadOutcome.OK;
        } catch (Throwable error) {
            AppState.log(app, "[HTTP] Ladefehler bei " + file.stagedName + ": " + shortError(error));
            return DownloadOutcome.RETRY_LATER;
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static void cleanupStaleBatches(Context app, SharedPreferences prefs, File batchesDir,
                                            List<BatchPullPolicy.RemoteBatch> remoteBatches) {
        if (!batchesDir.isDirectory()) return;
        File[] children = batchesDir.listFiles();
        if (children == null || children.length == 0) return;

        Set<String> localIds = new HashSet<>();
        for (File child : children) {
            if (child.isDirectory() && !child.getName().startsWith(".")) {
                localIds.add(child.getName());
            }
        }
        Set<String> remoteIds = new HashSet<>();
        for (BatchPullPolicy.RemoteBatch batch : remoteBatches) {
            remoteIds.add(batch.batchId);
        }

        boolean hasPendingReceipt =
                !prefs.getString("pendingReceiptPaths", "").trim().isEmpty()
                        || !prefs.getString("pendingReceiptRefused", "").trim().isEmpty();
        String phase = AppState.phase(app);
        boolean hasReleaseSnapshot =
                !prefs.getString("releaseSnapshot", "").trim().isEmpty()
                        || prefs.getBoolean("releaseConfirmed", false)
                        || AppState.PHASE_CONFIRM_FREE_UP.equals(phase)
                        || AppState.PHASE_VERIFY.equals(phase);

        Set<String> stale = BatchPullPolicy.staleLocalBatches(
                localIds, remoteIds, hasPendingReceipt, hasReleaseSnapshot);
        int removedDirs = 0;
        for (String batchId : stale) {
            File target = new File(batchesDir, batchId);
            if (deleteRecursively(target)) removedDirs++;
        }
        if (removedDirs > 0) {
            AppState.log(app, "[HTTP] " + removedDirs + " veraltete Batch-Ordner bereinigt.");
            MediaStoreCleaner.purgeGhosts(app);
        }
    }

    private static void pruneShrunkBatchExtras(Context app, SharedPreferences prefs,
                                               File batchDir, BatchPullPolicy.RemoteBatch batch) {
        boolean hasPendingReceipt =
                !prefs.getString("pendingReceiptPaths", "").trim().isEmpty()
                        || !prefs.getString("pendingReceiptRefused", "").trim().isEmpty();
        String phase = AppState.phase(app);
        boolean busyRelease =
                !prefs.getString("releaseSnapshot", "").trim().isEmpty()
                        || prefs.getBoolean("releaseConfirmed", false)
                        || AppState.PHASE_CONFIRM_FREE_UP.equals(phase)
                        || AppState.PHASE_VERIFY.equals(phase);
        if (hasPendingReceipt || busyRelease) return;

        Set<String> expected = new HashSet<>();
        for (BatchPullPolicy.RemoteFile file : batch.files) {
            expected.add(file.stagedName);
        }
        File[] children = batchDir.listFiles();
        if (children == null) return;
        int pruned = 0;
        for (File child : children) {
            if (!child.isFile()) continue;
            String name = child.getName();
            if (name.startsWith(".") || name.startsWith("_batch-") || name.endsWith(".part")) {
                continue;
            }
            if (!expected.contains(name) && child.delete()) {
                pruned++;
            }
        }
        if (pruned > 0) {
            AppState.log(app, "[HTTP] " + pruned + " überholte Dateien in Batch "
                    + batch.batchId + " bereinigt.");
            MediaStoreCleaner.purgeGhosts(app);
        }
    }

    private static boolean isAlreadyComplete(File batchDir, BatchPullPolicy.RemoteBatch batch) {
        if (!new File(batchDir, "_batch-ready.txt").isFile()
                || !new File(batchDir, "_batch-manifest.json").isFile()
                || !MediaFolderScanner.isCompleteBatch(batchDir)) {
            return false;
        }
        Set<String> expected = new HashSet<>();
        for (BatchPullPolicy.RemoteFile file : batch.files) {
            File local = new File(batchDir, file.stagedName);
            if (!local.isFile() || local.length() != file.size) {
                return false;
            }
            expected.add(file.stagedName);
        }
        File[] children = batchDir.listFiles();
        if (children == null) return false;
        for (File child : children) {
            if (!child.isFile()) continue;
            String name = child.getName();
            if (name.startsWith(".") || name.startsWith("_batch-")) continue;
            if (!expected.contains(name)) return false;
        }
        return true;
    }

    private static long computeRemainingBytes(File batchDir, BatchPullPolicy.RemoteBatch batch) {
        long needed = 0L;
        for (BatchPullPolicy.RemoteFile file : batch.files) {
            File finalFile = new File(batchDir, file.stagedName);
            if (finalFile.isFile() && finalFile.length() == file.size) continue;
            File partFile = new File(batchDir, file.stagedName + ".part");
            long partLen = partFile.isFile() && partFile.length() <= file.size
                    ? partFile.length() : 0L;
            needed += Math.max(0L, file.size - partLen);
        }
        return needed;
    }

    private static boolean verifyFileSha256(File file, String expectedHex) {
        if (expectedHex == null || expectedHex.trim().isEmpty()) return true;
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            try (FileInputStream input = new FileInputStream(file)) {
                byte[] buffer = new byte[BUFFER_SIZE];
                int read;
                while ((read = input.read(buffer)) >= 0) {
                    digest.update(buffer, 0, read);
                }
            }
            byte[] hash = digest.digest();
            StringBuilder hex = new StringBuilder(hash.length * 2);
            for (byte b : hash) {
                hex.append(String.format(Locale.ROOT, "%02x", b & 0xff));
            }
            return BatchPullPolicy.matchesSha256(hex.toString(), expectedHex);
        } catch (Throwable error) {
            return false;
        }
    }

    private static boolean replaceFinal(File tempFile, File finalFile) {
        if (tempFile.renameTo(finalFile)) return true;
        if (finalFile.exists()) {
            finalFile.delete();
            return tempFile.renameTo(finalFile);
        }
        return false;
    }

    private static void writeAtomic(File target, String content) throws Exception {
        File temp = new File(target.getParentFile(), "." + target.getName() + ".tmp");
        try (FileOutputStream output = new FileOutputStream(temp, false)) {
            output.write(content.getBytes(StandardCharsets.UTF_8));
            output.flush();
        }
        if (!replaceFinal(temp, target)) {
            temp.delete();
            throw new IllegalStateException("Konnte Datei nicht atomar schreiben: " + target);
        }
    }

    static boolean deleteRecursively(File file) {
        if (file == null || !file.exists()) return false;
        if (file.isDirectory()) {
            File[] children = file.listFiles();
            if (children != null) {
                for (File child : children) deleteRecursively(child);
            }
        }
        return file.delete();
    }

    private static HttpResult getText(String target, String token) throws Exception {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection) new URL(target).openConnection();
            connection.setRequestMethod("GET");
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(LIST_READ_TIMEOUT_MS);
            connection.setUseCaches(false);
            connection.setRequestProperty("Accept", "application/json");
            if (!token.isEmpty()) {
                connection.setRequestProperty(ServerLinkPolicy.TOKEN_HEADER, token);
            }
            int code = connection.getResponseCode();
            InputStream input = code >= 200 && code < 300
                    ? connection.getInputStream() : connection.getErrorStream();
            String body = input == null ? "" : readLimited(input, MAX_LIST_BYTES);
            return new HttpResult(code, body);
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static String readLimited(InputStream input, int limit) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try (InputStream stream = input) {
            byte[] buffer = new byte[8192];
            int total = 0;
            int read;
            while (total < limit && (read = stream.read(buffer)) >= 0) {
                int allowed = Math.min(read, limit - total);
                out.write(buffer, 0, allowed);
                total += allowed;
            }
        } catch (Throwable ignored) { }
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }

    private static String formatBytes(long bytes) {
        if (bytes < 0L) return "unbekannt";
        if (bytes >= 1073741824L) {
            return String.format(Locale.GERMANY, "%.1f GiB", bytes / 1073741824.0);
        }
        return String.format(Locale.GERMANY, "%.1f MB", bytes / (1024.0 * 1024.0));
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

    private static final class HttpResult {
        final int code;
        final String body;

        HttpResult(int code, String body) {
            this.code = code;
            this.body = body == null ? "" : body;
        }
    }
}
