package de.pixelphotouploader.companion;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Environment;
import android.os.StatFs;

import androidx.annotation.NonNull;
import androidx.work.Worker;
import androidx.work.WorkerParameters;

/**
 * WorkManager-Lebenszeichen alle 15 Minuten (Mindestintervall der
 * periodischen Arbeit): schreibt eine getaggte Zeile nach
 * {@code control/companion-log.txt} und startet die Ueberwachung neu, wenn
 * sie nicht laeuft. Das haelt die Datei frisch (Resilio-Lebenszeichen des
 * Servers) und weckt einen toten Vordergrunddienst unabhaengig von der
 * Bedienungshilfe wieder auf — die Bedienungshilfe bleibt der zweite Weg.
 *
 * <p>Nach einem Force-Stop (APK-Update) streicht Android auch diese Arbeit,
 * bis die App wieder laeuft; genau dann greifen aber Bedienungshilfe
 * ({@code onServiceConnected}) und {@code MainActivity.onCreate}, die die
 * Arbeit erneut einreihen.
 */
public class HeartbeatWorker extends Worker {

    public HeartbeatWorker(@NonNull Context context, @NonNull WorkerParameters params) {
        super(context, params);
    }

    @NonNull @Override public Result doWork() {
        Context context = getApplicationContext();
        try {
            SharedPreferences prefs = AppState.prefs(context);
            HeartbeatPolicy.Decision decision = HeartbeatPolicy.decide(
                    prefs.getBoolean("enabled", false),
                    prefs.getBoolean("safetyAccepted", false),
                    BackupMonitorService.isRunning(context),
                    BackupMonitorService.accessibilityEnabled(context));
            if (decision == HeartbeatPolicy.Decision.RESTART_MONITOR) {
                BackupMonitorService.start(context);
            }
            long[] storage = measureStorage(context);
            long freeBytes = storage[0];
            long totalBytes = storage[1];
            String message = HeartbeatPolicy.messageWithStorage(decision, freeBytes, totalBytes);
            if (message != null) AppState.logHeartbeat(context, message);
            try {
                ServerLinkClient.syncNow(context);
            } catch (Throwable ignored) { }
            return Result.success();
        } catch (Throwable error) {
            // Auch ein gescheiterter Weckruf muss sichtbar werden. Kein Retry
            // mit Rueckoff: bei dauerhaftem Fehler (z. B. Vordergrundstart aus
            // dem Hintergrund untersagt) wuerde der Worker sonst im immer
            // kuerzeren Takt Fehlerzeilen schreiben. Die naechste Periode in
            // 15 min ist der naechste Versuch.
            try {
                AppState.logHeartbeat(context,
                        "[LEBENSZEICHEN] WorkManager-Fehler: " + error.getMessage());
            } catch (Throwable ignored) { }
            return Result.failure();
        }
    }

    /**
     * Misst freien und gesamten Speicher am Staging-Ort. Liefert
     * {@code {-1L, -1L}}, wenn die Messung scheitert, damit weder das
     * Lebenszeichen noch der HTTP-Kanal daran haengen bleiben.
     */
    static long[] measureStorage(Context context) {
        long freeBytes = -1L;
        long totalBytes = -1L;
        try {
            StatFs stat = new StatFs(storageProbePath(context).getAbsolutePath());
            freeBytes = stat.getAvailableBytes();
            totalBytes = stat.getTotalBytes();
        } catch (Throwable ignored) {
            // Eine gescheiterte Speichermessung darf das Lebenszeichen
            // niemals verhindern: dann eben ohne Speicher-Tag.
            freeBytes = -1L;
            totalBytes = -1L;
        }
        return new long[]{freeBytes, totalBytes};
    }

    /**
     * Verzeichnis fuer die Speichermessung: zuerst der konfigurierte
     * Staging-Ordner (dort landen die Batches), dann der Kontrollordner, dann
     * das Datenverzeichnis der App. Gemessen wird nur auf einem existierenden
     * Ordner; {@link StatFs} braucht einen echten Pfad.
     */
    private static java.io.File storageProbePath(Context context) {
        java.io.File staging = firstExistingFolder(context);
        if (staging != null) return staging;
        java.io.File data = Environment.getDataDirectory();
        if (data != null && data.exists()) return data;
        return context.getFilesDir();
    }

    private static java.io.File firstExistingFolder(Context context) {
        try {
            SharedPreferences prefs = AppState.prefs(context);
            for (String candidate : prefs.getString("folders", AppState.DEFAULT_FOLDERS).split("\\r?\\n")) {
                String trimmed = candidate.trim();
                if (trimmed.isEmpty()) continue;
                java.io.File folder = new java.io.File(trimmed);
                if (folder.isDirectory()) return folder;
            }
            String control = prefs.getString("controlFolder", AppState.DEFAULT_CONTROL_FOLDER).trim();
            if (!control.isEmpty()) {
                java.io.File folder = new java.io.File(control);
                if (folder.isDirectory()) return folder;
            }
        } catch (Throwable ignored) { }
        return null;
    }
}
