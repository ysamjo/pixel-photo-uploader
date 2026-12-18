package de.pixelphotouploader.companion;

/**
 * Entscheidung des WorkManager-Lebenszeichens (Companion 1.2.18): Bewusst
 * pausierte Ueberwachung bleibt stumm (kein Lebenszeichen, damit der Server
 * die Pause von einem Ausfall unterscheiden kann). Sonst wird jede Fahrt
 * protokolliert; laeuft die Ueberwachung nicht, startet der Worker sie neu.
 *
 * <p>Reine Java-Logik ohne Android-Abhaengigkeiten, damit sie sich ohne
 * Geraet testen laesst (gleiches Muster wie {@link OnDeviceWatchdog}).
 */
final class HeartbeatPolicy {

    enum Decision {
        /** Ueberwachung bewusst pausiert: weder Start noch Protokollzeile. */
        PAUSED,
        /** Ueberwachung und Bedienungshilfe laufen: nur Lebenszeichen schreiben. */
        RUNNING,
        /** Ueberwachung laeuft nicht (z. B. nach Update tot): neu starten. */
        RESTART_MONITOR,
        /** Ueberwachung laeuft, aber die Bedienungshilfe fehlt: melden. */
        ACCESSIBILITY_MISSING,
        /** Sicherheitsbestaetigung fehlt: Ueberwachung darf nicht starten. */
        SAFETY_MISSING
    }

    private HeartbeatPolicy() {}

    static Decision decide(boolean enabled, boolean safetyAccepted,
                           boolean monitorRunning, boolean accessibilityEnabled) {
        if (!enabled) return Decision.PAUSED;
        if (!safetyAccepted) return Decision.SAFETY_MISSING;
        if (!monitorRunning) return Decision.RESTART_MONITOR;
        if (!accessibilityEnabled) return Decision.ACCESSIBILITY_MISSING;
        return Decision.RUNNING;
    }

    /** Protokollzeile zur Entscheidung; {@code null} heisst: nichts schreiben. */
    static String message(Decision decision) {
        switch (decision) {
            case PAUSED:
                return null;
            case RUNNING:
                return "[LEBENSZEICHEN] WorkManager: Überwachung läuft.";
            case RESTART_MONITOR:
                return "[LEBENSZEICHEN] WorkManager: Überwachung lief nicht – wird neu gestartet.";
            case ACCESSIBILITY_MISSING:
                return "[LEBENSZEICHEN] WorkManager: Überwachung läuft, aber Bedienungshilfe fehlt – App öffnen.";
            case SAFETY_MISSING:
                return "[LEBENSZEICHEN] WorkManager: Sicherheitsbestätigung fehlt – App öffnen.";
            default:
                return null;
        }
    }

    /**
     * Speicher-Tag fuer die Protokollzeile, z. B. {@code [SPEICHER frei=1 gesamt=2]}.
     * Leerer String heisst: keine (gueltige) Messung, also nichts anhaengen.
     */
    static String formatStorage(long freeBytes, long totalBytes) {
        if (totalBytes > 0 && freeBytes >= 0 && freeBytes <= totalBytes) {
            return "[SPEICHER frei=" + freeBytes + " gesamt=" + totalBytes + "]";
        }
        return "";
    }

    /**
     * Protokollzeile mit angehaengtem Speicher-Tag. {@code null} bleibt
     * {@code null} (bewusst pausierte Ueberwachung schreibt nichts); eine
     * ungueltige Messung laesst die Zeile unveraendert.
     */
    static String messageWithStorage(Decision decision, long freeBytes, long totalBytes) {
        String message = message(decision);
        if (message == null) return null;
        String storage = formatStorage(freeBytes, totalBytes);
        if (storage.isEmpty()) return message;
        return message + " " + storage;
    }
}
