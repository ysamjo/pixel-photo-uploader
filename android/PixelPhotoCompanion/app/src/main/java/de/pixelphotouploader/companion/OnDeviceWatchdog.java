package de.pixelphotouploader.companion;

/**
 * On-Device-Waechter: erkennt Sicherungsstillstand und gibt hoechstens einen
 * Google-Fotos-Neustart pro Batch frei. Portiert den Automaten aus
 * {@code app/photos_watchdog.py:advance()}.
 *
 * <p>Reine Java-Logik ohne Android-Abhaengigkeiten, damit sie sich ohne Geraet
 * testen laesst. Fortschritt ist ausschliesslich ein sinkender Restzaehler;
 * wiederholte Statustexte und fehlende Zaehler zaehlen nicht.
 */
final class OnDeviceWatchdog {
    /** Ab hier gilt die Sicherung als haengend (entspricht BACKUP_STALL_MILLIS). */
    static final long STALL_MILLIS = 20 * 60_000L;
    /** Nach dem Neustart so lange auf echten Fortschritt warten, bevor der Alarm kommt. */
    static final long RESTART_GRACE_MILLIS = 30 * 60_000L;
    /** Wartezeit nach dem zweiten Stillstand; danach nur noch melden. */
    static final long COOLDOWN_MILLIS = 60 * 60_000L;
    /** Laengere Luecke (Schlaf, Offline, Uhrsprung) beweist keinen Stillstand. */
    static final long MAX_SAMPLE_GAP_MILLIS = 150_000L;

    enum Action { NONE, RESTART, ALERT }

    static final class State {
        String batch = "";
        String stage = "tracking";
        long lastProgressAt = 0L;
        long restartAt = 0L;
        long cooldownUntil = 0L;
        long lastSampleAt = 0L;
        int remaining = -1;
    }

    static final class Result {
        final State state;
        final Action action;
        final String message;

        Result(State state, Action action, String message) {
            this.state = state;
            this.action = action;
            this.message = message;
        }
    }

    private OnDeviceWatchdog() {}

    /**
     * Ein Messschritt. {@code remaining} ist der zuletzt gelesene Restzaehler,
     * {@code measurable} sagt, ob er frisch genug ist (sonst kein Urteil).
     */
    static Result advance(State state, String batch, int remaining, boolean measurable, long now) {
        State s = state;

        // Neuer Batch: Budget und Stufe zuruecksetzen.
        if (!batch.equals(s.batch)) {
            s = new State();
            s.batch = batch;
            s.lastProgressAt = now;
            s.lastSampleAt = now;
            s.remaining = remaining;
            return new Result(s, Action.NONE, "Uploadfortschritt wird ueberwacht.");
        }

        // Messluecke: kein nachgewiesener Stillstand.
        if (now < s.lastSampleAt || now - s.lastSampleAt > MAX_SAMPLE_GAP_MILLIS) {
            s.lastProgressAt = now;
            s.lastSampleAt = now;
            if ("cooldown".equals(s.stage)) s.cooldownUntil = now + COOLDOWN_MILLIS;
            if ("alert".equals(s.stage)) s.stage = "restarted";
            return new Result(s, Action.NONE, "Messluecke: kein Stillstand.");
        }
        s.lastSampleAt = now;

        // Ohne frischen Zaehler ist kein Stillstand beweisbar: Uhr weiterlaufen lassen.
        if (!measurable) {
            s.lastProgressAt = now;
            return new Result(s, Action.NONE, "Kein Restzaehler sichtbar; keine Messung.");
        }

        boolean progressed = s.remaining >= 0 && remaining >= 0 && remaining < s.remaining;
        if (remaining >= 0) s.remaining = remaining;
        if (progressed) {
            s.lastProgressAt = now;
            s.cooldownUntil = 0L;
            // Fortschritt nach einem Neustart verbraucht das Budget weiterhin.
            if (!"tracking".equals(s.stage)) s.stage = "restarted";
            return new Result(s, Action.NONE, "Fortschritt erkannt.");
        }

        switch (s.stage) {
            case "tracking":
                if (now - s.lastProgressAt >= STALL_MILLIS) {
                    s.stage = "restarted";
                    s.restartAt = now;
                    s.lastProgressAt = now;
                    return new Result(s, Action.RESTART,
                            "20 Minuten ohne Fortschritt: Google Fotos wird neu gestartet.");
                }
                break;
            case "restarted":
                if (now - s.restartAt >= RESTART_GRACE_MILLIS) {
                    s.stage = "cooldown";
                    s.cooldownUntil = now + COOLDOWN_MILLIS;
                    return new Result(s, Action.NONE,
                            "Erneuter Stillstand: eine Stunde Wartezeit, kein weiterer Neustart.");
                }
                break;
            case "cooldown":
                if (now >= s.cooldownUntil) {
                    s.stage = "alert";
                    return new Result(s, Action.ALERT,
                            "Google Fotos bleibt ohne Fortschritt. Bitte pruefen; kein weiterer automatischer Neustart.");
                }
                break;
            case "alert":
                return new Result(s, Action.ALERT,
                        "Google Fotos bleibt ohne Fortschritt. Bitte pruefen.");
            default:
                break;
        }
        return new Result(s, Action.NONE, "Uploadfortschritt wird ueberwacht.");
    }
}
