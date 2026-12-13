package de.pixelphotouploader.companion;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;

public class HeartbeatPolicyTest {

    @Test
    public void pausierteUeberwachungBleibtStumm() {
        // Bewusst pausiert darf kein Lebenszeichen schreiben: sonst sieht der
        // Server die absichtliche Pause nicht von einem Ausfall unterscheiden.
        assertEquals(HeartbeatPolicy.Decision.PAUSED,
                HeartbeatPolicy.decide(false, true, false, true));
        assertEquals(HeartbeatPolicy.Decision.PAUSED,
                HeartbeatPolicy.decide(false, false, false, false));
        assertNull(HeartbeatPolicy.message(HeartbeatPolicy.Decision.PAUSED));
    }

    @Test
    public void laufendeUeberwachungSchreibtLebenszeichen() {
        assertEquals(HeartbeatPolicy.Decision.RUNNING,
                HeartbeatPolicy.decide(true, true, true, true));
        assertEquals("[LEBENSZEICHEN] WorkManager: Überwachung läuft.",
                HeartbeatPolicy.message(HeartbeatPolicy.Decision.RUNNING));
    }

    @Test
    public void toteUeberwachungWirdNeuGestartet() {
        assertEquals(HeartbeatPolicy.Decision.RESTART_MONITOR,
                HeartbeatPolicy.decide(true, true, false, true));
    }

    @Test
    public void fehlendeBedienungshilfeWirdGemeldet() {
        assertEquals(HeartbeatPolicy.Decision.ACCESSIBILITY_MISSING,
                HeartbeatPolicy.decide(true, true, true, false));
    }

    @Test
    public void fehlendeSicherheitsbestaetigungHatVorrangVorStart() {
        assertEquals(HeartbeatPolicy.Decision.SAFETY_MISSING,
                HeartbeatPolicy.decide(true, false, false, false));
    }
}
