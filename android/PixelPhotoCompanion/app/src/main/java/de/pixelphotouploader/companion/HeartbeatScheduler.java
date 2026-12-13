package de.pixelphotouploader.companion;

import android.content.Context;

import androidx.work.ExistingPeriodicWorkPolicy;
import androidx.work.PeriodicWorkRequest;
import androidx.work.WorkManager;

import java.util.concurrent.TimeUnit;

/**
 * Reihenfolge: genau eine periodische WorkManager-Arbeit (15 Minuten,
 * Mindestintervall) unter festem Namen. {@code KEEP} laesst eine bereits
 * eingereihte Arbeit unberuehrt — Einreihen passiert an mehreren Stellen
 * (Dienststart, Bedienungshilfe, Boot) und darf den 15-min-Takt nicht bei
 * jedem Aufruf neu starten. Die Arbeit selbst kommt mit jeder App-Version
 * neu zur Ausfuehrung, der Zeitplan bleibt gleich. Einreihen darf nie den
 * Aufrufer brechen (Dienststart, Bedienungshilfe).
 */
final class HeartbeatScheduler {

    private static final String UNIQUE_WORK = "companion-heartbeat";
    /** Mindestintervall fuer PeriodicWorkRequest; zugleich das Lebenszeichen-Intervall. */
    static final long PERIOD_MINUTES = 15L;

    private HeartbeatScheduler() {}

    static void enqueue(Context context) {
        try {
            PeriodicWorkRequest request = new PeriodicWorkRequest.Builder(
                    HeartbeatWorker.class, PERIOD_MINUTES, TimeUnit.MINUTES).build();
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                    UNIQUE_WORK, ExistingPeriodicWorkPolicy.KEEP, request);
        } catch (Exception ignored) {
            // WorkManager nicht verfuegbar (z. B. unvollstaendige Initialisierung):
            // die Bedienungshilfe weckt die Ueberwachung weiter wie bisher.
        }
    }
}
