package de.pixelphotouploader.companion;

import android.Manifest;
import android.app.ActivityManager;
import android.app.KeyguardManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.PowerManager;
import android.provider.Settings;

import java.io.File;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

public class BackupMonitorService extends Service {
    static final String ACTION_STOP = "de.pixelphotouploader.companion.STOP";
    private static final int NOTIFICATION_ID = 1401;
    private static final String CHANNEL_ID = "backup_monitor";
    private static final long POLL_MILLIS = 30_000L;
    private static final long STABLE_MILLIS = 120_000L;
    private static final long HTTP_STABLE_MILLIS = 10_000L;
    private static final long HTTP_PULL_INTERVAL_MILLIS = 60_000L;

    private HandlerThread workerThread;
    private Handler worker;
    private MediaFolderScanner scanner;
    private PowerManager.WakeLock wakeLock;
    private long lastGhostPurgeAt = 0L;

    @Override public void onCreate() {
        super.onCreate();
        // WorkManager-Lebenszeichen (15 min) bei jedem Dienststart einreihen:
        // laeuft der Dienst, schreibt es nur; ist er tot, weckt es ihn wieder.
        HeartbeatScheduler.enqueue(this);
        scanner = new MediaFolderScanner(this);
        createChannel();
        workerThread = new HandlerThread("PixelPhotoMonitor");
        workerThread.start();
        worker = new Handler(workerThread.getLooper());
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PixelPhotoCompanion:monitor");
        wakeLock.acquire();
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            AppState.prefs(this).edit().putBoolean("enabled", false).apply();
            AppState.phase(this, AppState.PHASE_MONITORING, "Überwachung pausiert.");
            stopSelf();
            return START_NOT_STICKY;
        }
        startForeground(NOTIFICATION_ID, notification("Überwachung wird gestartet …"));
        worker.removeCallbacks(loop);
        worker.post(loop);
        return START_STICKY;
    }

    private final Runnable loop = new Runnable() {
        @Override public void run() {
            try { tick(); }
            catch (Throwable error) {
                AppState.phase(BackupMonitorService.this, AppState.PHASE_ERROR,
                        "Überwachungsfehler: " + error.getMessage());
            }
            if (AppState.prefs(BackupMonitorService.this).getBoolean("enabled", false)) {
                worker.postDelayed(this, POLL_MILLIS);
            } else stopSelf();
        }
    };

    private void tick() {
        try {
            tickScan();
        } finally {
            ServerLinkClient.triggerIfDue(this, 30_000L);
        }
    }

    private void tickScan() {
        SharedPreferences prefs = AppState.prefs(this);
        if (!prefs.getBoolean("enabled", false)) { stopSelf(); return; }
        if (checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            update("Dateizugriff fehlt – App öffnen");
            return;
        }
        if (!prefs.getBoolean("safetyAccepted", false)) {
            update("Sicherheitsbestätigung fehlt");
            return;
        }

        boolean httpSync = AppState.isHttpSync(this);
        if (!httpSync) {
            purgeResilioArchive();
        } else {
            BatchPullClient.triggerIfDue(this, HTTP_PULL_INTERVAL_MILLIS);
        }
        long now = System.currentTimeMillis();
        if (now - lastGhostPurgeAt >= 60_000L) {
            lastGhostPurgeAt = now;
            MediaStoreCleaner.purgeGhosts(this);
        }

        String phase = AppState.phase(this);
        MediaFolderScanner.Snapshot stable =
                scanner.scanStable(httpSync ? HTTP_STABLE_MILLIS : STABLE_MILLIS);
        // Eine abgelehnte Datei, die nicht mehr liegt, ist vom Server abgerechnet: ihre Marke
        // wird fallengelassen, sobald sie vom Gerät verschwunden ist. Der laufende Batch zählt
        // mit — ein nur halb synchronisierter Batch-Ordner erscheint im Bestand noch nicht.
        List<String> stillPresent = new ArrayList<>(stable.seen);
        stillPresent.addAll(split(prefs.getString("batchPaths", "")));
        AppState.forgetRefusedGone(this, stillPresent);
        prefs.edit().putInt("visibleFiles", stable.paths.size()).putLong("visibleBytes", stable.bytes).apply();

        if (AppState.PHASE_ERROR.equals(phase)) {
            if (!RecoveryPolicy.retryable(prefs.getString("detail", ""))
                    && healReceiptFromDisk(prefs, phase)) return;
            if (!recoverError(prefs)) return;
            phase = AppState.phase(this);
        }

        if (!prefs.getString("pendingReceiptPaths", "").trim().isEmpty()) {
            flushPendingReceipt();
            return;
        }
        if (healReceiptFromDisk(prefs, phase)) return;
        if (!prefs.getString("pendingReceiptRefused", "").trim().isEmpty()) {
            flushRefusalReceipt();
            return;
        }

        if (AppState.PHASE_VERIFY.equals(phase)) {
            long verifyAfter = prefs.getLong("verifyAfter", Long.MAX_VALUE);
            if (System.currentTimeMillis() >= verifyAfter) verifyCleanup();
            else update("Google Fotos gibt lokalen Speicher frei …");
            return;
        }
        if (!AppState.PHASE_MONITORING.equals(phase)) {
            update(statusForPhase(phase));
            return;
        }
        long nextAttempt = prefs.getLong("nextAttemptAt", 0L);
        if (System.currentTimeMillis() < nextAttempt) {
            update("Warte vor dem nächsten Versuch");
            return;
        }
        if (stable.paths.isEmpty()) {
            update("Bereit – warte auf neue Fotos");
            return;
        }
        if (!accessibilityEnabled(this)) {
            update("Bedienungshilfe fehlt – App öffnen");
            return;
        }
        KeyguardManager km = (KeyguardManager) getSystemService(KEYGUARD_SERVICE);
        if (km != null && km.isKeyguardLocked()) {
            update("Pixel gesperrt – bitte einmal entsperren");
            return;
        }

        List<String> offerable = AppState.withoutRefused(this, stable.paths);
        if (offerable.isEmpty()) {
            update("Nur abgelehnte Dateien liegen noch – warte auf den Server");
            return;
        }
        String newPaths = join(offerable);
        List<String> currentList = split(prefs.getString("batchPaths", ""));
        boolean isNewBatch = currentList.isEmpty() || !new HashSet<>(currentList).equals(new HashSet<>(offerable));
        long offerBytes = 0;
        for (String path : offerable) offerBytes += new File(path).length();

        SharedPreferences.Editor edit = prefs.edit()
                .putString("batchPaths", newPaths)
                .putLong("batchBytes", offerBytes)
                .putBoolean("sawActiveBackup", false)
                .putBoolean("releaseConfirmed", false).putString("releaseSnapshot", "")
                .putInt("completeStreak", 0)
                .putLong("lastCompleteAt", 0L)
                .putInt("freeUpRound", 0);
        if (isNewBatch) {
            scanner.mediaScan(offerable);
            edit.putLong("batchStartedAt", System.currentTimeMillis())
                    .putInt("nothingToFreeRounds", 0)
                    .putInt("unproductiveStallProbes", 0)
                    .putLong("lastProgressAt", System.currentTimeMillis())
                    .putLong("lastStallProbeAt", 0L)
                    .putInt("lastRemaining", Integer.MAX_VALUE)
                    .putBoolean("hasFailedItems", false);
        }
        edit.apply();
        AppState.phase(this, AppState.PHASE_WAIT_BACKUP,
                String.format(Locale.GERMANY, "%d stabile Dateien an Google Fotos übergeben.", offerable.size()));
        openGooglePhotos();
        update("Google Fotos sichert den aktuellen Batch");
    }

    private boolean recoverError(SharedPreferences prefs) {
        String detail = prefs.getString("detail", "");
        if (!RecoveryPolicy.retryable(detail)) {
            update("Eingriff nötig: " + detail);
            return false;
        }
        long now = System.currentTimeMillis();
        long retryAt = prefs.getLong("errorRetryAt", 0L);
        if (retryAt == 0L) {
            // Auch Fehler einer alten App-Version werden nach dem Update automatisch aufgenommen.
            retryAt = now + RecoveryPolicy.delayMillis(prefs.getInt("recoveryAttempts", 0));
            prefs.edit().putLong("errorRetryAt", retryAt).apply();
            AppState.log(this, "Vorübergehender Fehler: automatische Wiederholung eingeplant.");
        }
        if (now < retryAt) {
            update("Automatische Wiederholung in " + ((retryAt - now + 59_999L) / 60_000L) + " Minuten");
            return false;
        }
        if (!accessibilityEnabled(this)) { update("Bedienungshilfe fehlt – App öffnen"); return false; }
        KeyguardManager km = (KeyguardManager) getSystemService(KEYGUARD_SERVICE);
        if (km != null && km.isKeyguardLocked()) { update("Pixel gesperrt – bitte einmal entsperren"); return false; }
        boolean hasBatch = !prefs.getString("batchPaths", "").trim().isEmpty();
        prefs.edit().putInt("recoveryAttempts", Math.min(2, prefs.getInt("recoveryAttempts", 0) + 1))
                .putInt("completeStreak", 0).putLong("lastCompleteAt", 0L)
                .putInt("freeUpRound", 0).putLong("nextAttemptAt", 0L).apply();
        // Batch, Absage-Marken und 72-h-Beginn bleiben erhalten; kein erneuter MediaScan.
        AppState.phase(this, RecoveryPolicy.resumePhase(hasBatch),
                "Vorübergehenden Fehler automatisch zurückgesetzt; Sicherung wird erneut geprüft.");
        if (hasBatch) openGooglePhotos();
        return !AppState.PHASE_ERROR.equals(AppState.phase(this));
    }

    private void verifyCleanup() {
        observeReleasedFiles(AppState.prefs(this), true);
    }

    private boolean healReceiptFromDisk(SharedPreferences prefs, String phase) {
        if (AppState.PHASE_VERIFY.equals(phase)) return false;
        return observeReleasedFiles(prefs, false);
    }

    private boolean observeReleasedFiles(SharedPreferences prefs, boolean verifying) {
        List<String> paths = split(prefs.getString("batchPaths", ""));
        if (paths.isEmpty() && !verifying) return false;
        List<String> present = new ArrayList<>();
        List<String> refused = new ArrayList<>();
        boolean missing = false;
        for (String path : paths) {
            if (new File(path).isFile()) present.add(path);
            else missing = true;
            if (AppState.isRefused(this, path)) refused.add(path);
        }
        if (!missing && !verifying) return false;
        List<String> removed = ReleaseEvidence.removed(
                split(prefs.getString("releaseSnapshot", "")), present, refused,
                prefs.getBoolean("releaseConfirmed", false));
        if (!removed.isEmpty()) {
            MediaStoreCleaner.purgeGhosts(this);
            prefs.edit().putString("pendingReceiptPaths", join(removed))
                    .putInt("pendingReceiptRemaining", present.size())
                    .putInt("pendingReceiptCount", removed.size()).apply();
            flushPendingReceipt();
        } else if (missing) {
            // Resilio/Server kann Dateien entfernen. Ohne bestaetigten Klick kein Erfolgsbeleg.
            AppState.log(this, "Batchdateien fehlen ohne bestätigte Google-Fotos-Freigabe; kein Erfolgsbeleg.");
            resumeRemaining(prefs, present, 60_000L);
        } else {
            resumeRemaining(prefs, present, 15 * 60_000L);
        }
        return true;
    }

    private void resumeRemaining(SharedPreferences prefs, List<String> present, long delay) {
        String previousPhase = AppState.phase(this);
        String previousDetail = prefs.getString("detail", "");
        prefs.edit().putString("batchPaths", join(present))
                .putBoolean("releaseConfirmed", false).putString("releaseSnapshot", "")
                .putInt("completeStreak", 0).putLong("lastCompleteAt", 0L)
                .putLong("lastStallProbeAt", System.currentTimeMillis())
                .putInt("lastRemaining", Integer.MAX_VALUE)
                .putLong("nextAttemptAt", System.currentTimeMillis() + delay).apply();
        if (AppState.PHASE_ERROR.equals(previousPhase) && !RecoveryPolicy.retryable(previousDetail)) return;
        AppState.phase(this, present.isEmpty() ? AppState.PHASE_MONITORING : AppState.PHASE_WAIT_BACKUP,
                present.isEmpty() ? "Handreichung beendet; warte auf neue Fotos."
                        : present.size() + " Dateien bleiben zur Sicherungsprüfung vorgemerkt.");
    }

    private void flushRefusalReceipt() {
        SharedPreferences prefs = AppState.prefs(this);
        List<String> refused = new ArrayList<>();
        for (String path : split(prefs.getString("pendingReceiptRefused", ""))) {
            // Fehlende Dateien liefern weder eine neue Absage noch einen Erfolgsbeleg.
            if (new File(path).exists()) refused.add(path);
        }
        if (refused.isEmpty()) {
            prefs.edit().putString("pendingReceiptRefused", "").apply();
            AppState.clearPendingReceiptId(this);
            return;
        }
        boolean httpSync = AppState.isHttpSync(this);
        try {
            String lastReceiptRef;
            if (httpSync) {
                String receiptId = AppState.getOrCreatePendingReceiptId(this);
                String payload = ReceiptWriter.buildPayload(receiptId,
                        System.currentTimeMillis(), new ArrayList<String>(), refused,
                        refused.size());
                if (!ServerLinkClient.postReceipt(this, payload)) {
                    throw new IllegalStateException("HTTP-POST fehlgeschlagen (Receipt-ID "
                            + receiptId + ")");
                }
                lastReceiptRef = "http:" + receiptId;
                deleteRefusedFilesLocally(refused);
                removeEmptyHttpBatchDirs(refused);
                MediaStoreCleaner.purgeGhosts(this);
                AppState.clearPendingReceiptId(this);
            } else {
                prefs.edit().putString("pendingReceiptRefused", "").apply();
                File receipt = ReceiptWriter.write(this, new ArrayList<String>(), refused,
                        refused.size());
                lastReceiptRef = receipt.getAbsolutePath();
            }
            // Die Marke entsteht hier: Von jetzt an bietet die Automatik keine dieser Dateien
            // noch einmal an und verbucht ihre Löschung nicht als Google-Freigabe — die
            // Handreichung gibt nämlich der Server selbst frei, und Resilio löscht sie vom
            // Gerät, ohne dass Google Fotos je etwas damit getan hätte.
            AppState.rememberRefused(this, refused);
            prefs.edit()
                    .putString("pendingReceiptRefused", "")
                    .putString("pendingReceiptPaths", "")
                    .putString("lastReceipt", lastReceiptRef)
                    .putString("batchPaths", "")
                    // Das Urteil ist übergeben; die Zählung beginnt mit dem nächsten Batch von vorn.
                    .putInt("nothingToFreeRounds", 0)
                    .putLong("nextAttemptAt", System.currentTimeMillis() + 60_000L)
                    .apply();
            AppState.phase(this, AppState.PHASE_MONITORING,
                    refused.size() + " Dateien gibt Google Fotos nicht frei; Urteil als Rückbeleg "
                            + "an den Server übergeben."
                            + (httpSync ? " Lokale Kopien wurden bereinigt."
                                       : " Die Archiv-Kopien bleiben erhalten."));
            if (httpSync) {
                BatchPullClient.triggerAsync(this);
            }
        } catch (Exception error) {
            prefs.edit().putString("pendingReceiptRefused", join(refused)).apply();
            AppState.phase(this, AppState.PHASE_ERROR,
                    "Das Absage-Urteil konnte nicht als Rückbeleg übergeben werden: "
                            + error.getMessage());
        }
    }

    private void flushPendingReceipt() {
        SharedPreferences prefs = AppState.prefs(this);
        List<String> removedPaths = split(prefs.getString("pendingReceiptPaths", ""));
        if (removedPaths.isEmpty()) return;
        if (!ReleaseEvidence.authorizes(split(prefs.getString("releaseSnapshot", "")), removedPaths,
                prefs.getBoolean("releaseConfirmed", false))) {
            // Auch alte, vor dem Update vorgemerkte Belege brauchen einen belastbaren Nachweis.
            AppState.log(this, "Vorgemerkter Rückbeleg ohne bestätigte Freigabeliste verworfen; kein Erfolg gebucht.");
            prefs.edit().putString("pendingReceiptPaths", "").apply();
            AppState.clearPendingReceiptId(this);
            List<String> present = new ArrayList<>();
            for (String path : split(prefs.getString("batchPaths", ""))) {
                if (new File(path).isFile()) present.add(path);
            }
            resumeRemaining(prefs, present, 60_000L);
            return;
        }
        int remaining = prefs.getInt("pendingReceiptRemaining", 0);
        boolean httpSync = AppState.isHttpSync(this);
        try {
            String lastReceiptRef;
            if (httpSync) {
                String receiptId = AppState.getOrCreatePendingReceiptId(this);
                String payload = ReceiptWriter.buildPayload(receiptId,
                        System.currentTimeMillis(), removedPaths, new ArrayList<String>(),
                        remaining);
                if (!ServerLinkClient.postReceipt(this, payload)) {
                    AppState.phase(this, AppState.PHASE_ERROR,
                            "Dateien wurden lokal freigegeben, aber der Server-Rückbeleg konnte nicht per HTTP übermittelt werden (Receipt-ID "
                                    + receiptId + ").");
                    return;
                }
                lastReceiptRef = "http:" + receiptId;
                removeEmptyHttpBatchDirs(removedPaths);
                MediaStoreCleaner.purgeGhosts(this);
                AppState.clearPendingReceiptId(this);
            } else {
                File receipt = ReceiptWriter.write(this, removedPaths, new ArrayList<String>(), remaining);
                lastReceiptRef = receipt.getAbsolutePath();
            }
            int total = prefs.getInt("completedTotal", 0) + removedPaths.size();
            prefs.edit()
                    .putInt("completedTotal", total)
                    .putInt("lastRemoved", removedPaths.size())
                    .putString("lastReceipt", lastReceiptRef)
                    .putString("pendingReceiptPaths", "")
                    .putString("pendingReceiptRefused", "")
                    // Echter Fortschritt: Dateien sind weg. Die Absage-Zählung der Bedienungshilfe
                    // beginnt damit von vorn — sonst zählten sich alte Absagen gegen die neuen
                    // Dateien an.
                    .putInt("nothingToFreeRounds", 0)
                    .putLong("nextAttemptAt", System.currentTimeMillis() + 60_000L)
                    .apply();
            List<String> present = new ArrayList<>();
            for (String path : split(prefs.getString("batchPaths", ""))) {
                if (new File(path).isFile()) present.add(path);
            }
            resumeRemaining(prefs, present, 60_000L);
            AppState.log(this, removedPaths.size() + " Dateien nach bestätigter Freigabe als Rückbeleg übergeben; "
                    + remaining + " Dateien blieben erhalten.");
            if (httpSync) {
                BatchPullClient.triggerAsync(this);
            }
        } catch (Exception error) {
            AppState.phase(this, AppState.PHASE_ERROR,
                    "Dateien wurden lokal freigegeben, aber der Server-Rückbeleg konnte nicht geschrieben werden: " +
                            error.getMessage());
        }
    }

    private void deleteRefusedFilesLocally(List<String> refusedPaths) {
        String httpRoot = AppState.httpFolder(this);
        String rootPrefix = httpRoot.endsWith("/") ? httpRoot : httpRoot + "/";
        for (String path : refusedPaths) {
            if (path == null || path.trim().isEmpty()) continue;
            try {
                File target = new File(path);
                if (!target.exists()) continue;
                String abs = target.getCanonicalPath();
                String canonicalRoot = new File(httpRoot).getCanonicalPath();
                if (!abs.startsWith(canonicalRoot + File.separator) && !path.startsWith(rootPrefix)) {
                    AppState.log(this, "[HTTP] Löschen abgelehnt außerhalb von HTTP-Ordner: " + path);
                    continue;
                }
                if (!target.delete()) {
                    AppState.log(this, "[HTTP] Konnte abgelehnte Datei nicht löschen: " + path);
                }
            } catch (Throwable error) {
                AppState.log(this, "[HTTP] Fehler beim Löschen von " + path + ": " + error.getMessage());
            }
        }
    }

    private void removeEmptyHttpBatchDirs(List<String> candidatePaths) {
        File batchesDir = new File(AppState.httpFolder(this), "Batches");
        if (!batchesDir.isDirectory() || candidatePaths == null || candidatePaths.isEmpty()) return;
        String batchesCanonical;
        try {
            batchesCanonical = batchesDir.getCanonicalPath();
        } catch (Throwable ignored) {
            return;
        }
        Set<String> checked = new HashSet<>();
        for (String path : candidatePaths) {
            if (path == null || path.trim().isEmpty()) continue;
            try {
                File dir = new File(path).getParentFile();
                while (dir != null) {
                    String dirCanonical = dir.getCanonicalPath();
                    if (dirCanonical.equals(batchesCanonical)) break;
                    if (!dirCanonical.startsWith(batchesCanonical + File.separator)) break;
                    if (checked.add(dirCanonical) && dir.isDirectory() && !hasActiveFiles(dir)) {
                        BatchPullClient.deleteRecursively(dir);
                    }
                    dir = dir.getParentFile();
                }
            } catch (Throwable ignored) { }
        }
    }

    private static boolean hasActiveFiles(File dir) {
        File[] children = dir.listFiles();
        if (children == null) return false;
        for (File child : children) {
            if (child.isDirectory()) {
                if (hasActiveFiles(child)) return true;
            } else {
                String name = child.getName();
                if (!name.startsWith("_batch-") && !name.startsWith(".")) {
                    return true;
                }
            }
        }
        return false;
    }

    private void openGooglePhotos() {
        Intent launch = getPackageManager().getLaunchIntentForPackage("com.google.android.apps.photos");
        if (launch == null) {
            AppState.phase(this, AppState.PHASE_ERROR, "Google Fotos ist nicht installiert.");
            return;
        }
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        startActivity(launch);
    }

    static boolean accessibilityEnabled(Context context) {
        String enabled = Settings.Secure.getString(context.getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
        if (enabled == null) return false;
        ComponentName component = new ComponentName(context, PhotosAccessibilityService.class);
        return enabled.toLowerCase(Locale.ROOT).contains(component.flattenToString().toLowerCase(Locale.ROOT));
    }

    private String statusForPhase(String phase) {
        if (AppState.PHASE_WAIT_BACKUP.equals(phase)) return "Google Fotos: Sicherung wird geprüft";
        if (AppState.PHASE_OPEN_FREE_UP.equals(phase)) return "Öffne „Speicherplatz freigeben“";
        if (AppState.PHASE_CONFIRM_FREE_UP.equals(phase)) return "Bestätige lokale Freigabe";
        return phase;
    }

    private void update(String text) {
        // Der ADB-Waechter besitzt das Prozess-Neustartrecht; die App zeigt seine Warnung.
        File watchdog = new File(getFilesDir(), "photos-watchdog-status.json");
        if (watchdog.isFile()) {
            try {
                String raw = new String(java.nio.file.Files.readAllBytes(watchdog.toPath()),
                        java.nio.charset.StandardCharsets.UTF_8);
                org.json.JSONObject status = new org.json.JSONObject(raw);
                double age = System.currentTimeMillis() / 1000.0 - status.optDouble("observedAt", 0);
                String state = status.optString("state");
                if (age >= 0 && age <= 150 && ("alert".equals(state) || "cooldown".equals(state))) {
                    text = status.optString("message", text);
                }
            } catch (Exception ignored) { }
        }
        AppState.prefs(this).edit().putString("serviceStatus", text).putLong("updatedAt", System.currentTimeMillis()).apply();
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_ID, notification(text));
    }

    private Notification notification(String text) {
        Intent open = new Intent(this, MainActivity.class);
        PendingIntent pending = PendingIntent.getActivity(this, 1, open,
                Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE : PendingIntent.FLAG_UPDATE_CURRENT);
        Intent stop = new Intent(this, BackupMonitorService.class).setAction(ACTION_STOP);
        PendingIntent stopPending = PendingIntent.getService(this, 2, stop,
                Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE : PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setContentTitle("Pixel Photo Companion")
                .setContentText(text)
                .setContentIntent(pending)
                .setOngoing(true)
                .addAction(new Notification.Action.Builder(null, "Pausieren", stopPending).build())
                .build();
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(CHANNEL_ID, "Foto-Sicherungsüberwachung", NotificationManager.IMPORTANCE_LOW);
            channel.setDescription("Zeigt den aktuellen Zustand der Pixel-Fotoautomatisierung.");
            NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (manager != null) manager.createNotificationChannel(channel);
        }
    }

    static boolean isRunning(Context context) {
        ActivityManager manager = (ActivityManager) context.getSystemService(ACTIVITY_SERVICE);
        if (manager == null) return false;
        for (ActivityManager.RunningServiceInfo info : manager.getRunningServices(Integer.MAX_VALUE)) {
            if (BackupMonitorService.class.getName().equals(info.service.getClassName())) return true;
        }
        return false;
    }

    static void start(Context context) {
        Intent intent = new Intent(context, BackupMonitorService.class);
        if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(intent); else context.startService(intent);
    }

    private static String join(List<String> values) {
        StringBuilder out = new StringBuilder();
        for (String value : values) { if (out.length() > 0) out.append('\n'); out.append(value); }
        return out.toString();
    }

    private static List<String> split(String raw) {
        List<String> out = new ArrayList<>();
        for (String line : raw.split("\\n")) if (!line.trim().isEmpty()) out.add(line.trim());
        return out;
    }

    private void purgeResilioArchive() {
        for (String folder : AppState.effectiveFolders(this)) {
            File archiveDir = new File(folder, ".sync/Archive");
            ResilioArchiveCleaner.purge(archiveDir);
        }
    }

    @Override public void onDestroy() {
        if (worker != null) worker.removeCallbacksAndMessages(null);
        if (workerThread != null) workerThread.quitSafely();
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
