package de.pixelphotouploader.companion;

import android.content.Context;
import android.content.SharedPreferences;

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
            String message = HeartbeatPolicy.message(decision);
            if (message != null) AppState.logHeartbeat(context, message);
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
}
