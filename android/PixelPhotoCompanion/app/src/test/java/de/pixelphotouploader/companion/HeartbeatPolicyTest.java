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

    @Test
    public void speicherTagBeiGueltigerMessung() {
        assertEquals("[SPEICHER frei=18000000000 gesamt=25600000000]",
                HeartbeatPolicy.formatStorage(18000000000L, 25600000000L));
        // Grenzfaelle, die noch gueltig sind: 0 frei und frei == gesamt.
        assertEquals("[SPEICHER frei=0 gesamt=100]", HeartbeatPolicy.formatStorage(0L, 100L));
        assertEquals("[SPEICHER frei=100 gesamt=100]", HeartbeatPolicy.formatStorage(100L, 100L));
    }

    @Test
    public void speicherTagEntfaelltBeiUngueltigenWerten() {
        // -1L ist der Fehlerwert des Workers, wenn StatFs nicht messen konnte.
        assertEquals("", HeartbeatPolicy.formatStorage(-1L, -1L));
        assertEquals("", HeartbeatPolicy.formatStorage(-1L, 25600000000L));
        assertEquals("", HeartbeatPolicy.formatStorage(-5L, 100L));
        assertEquals("", HeartbeatPolicy.formatStorage(10L, 0L));
        assertEquals("", HeartbeatPolicy.formatStorage(0L, 0L));
        assertEquals("", HeartbeatPolicy.formatStorage(101L, 100L));
    }

    @Test
    public void lebenszeichenMitSpeicher() {
        assertEquals("[LEBENSZEICHEN] WorkManager: Überwachung läuft. "
                        + "[SPEICHER frei=18000000000 gesamt=25600000000]",
                HeartbeatPolicy.messageWithStorage(HeartbeatPolicy.Decision.RUNNING,
                        18000000000L, 25600000000L));
        // Auch die Neustart-Zeile traegt den Tag, der Wortlaut bleibt erhalten.
        assertEquals(HeartbeatPolicy.message(HeartbeatPolicy.Decision.RESTART_MONITOR) + " "
                        + "[SPEICHER frei=1 gesamt=2]",
                HeartbeatPolicy.messageWithStorage(HeartbeatPolicy.Decision.RESTART_MONITOR, 1L, 2L));
    }

    @Test
    public void pausierteUeberwachungBleibtAuchMitSpeicherStumm() {
        assertNull(HeartbeatPolicy.messageWithStorage(HeartbeatPolicy.Decision.PAUSED,
                18000000000L, 25600000000L));
    }

    @Test
    public void lebenszeichenOhneGueltigeMessungBleibtUnveraendert() {
        assertEquals(HeartbeatPolicy.message(HeartbeatPolicy.Decision.RUNNING),
                HeartbeatPolicy.messageWithStorage(HeartbeatPolicy.Decision.RUNNING, -1L, -1L));
        assertEquals("[LEBENSZEICHEN] WorkManager: Überwachung läuft.",
                HeartbeatPolicy.messageWithStorage(HeartbeatPolicy.Decision.RUNNING, 50L, 0L));
        assertEquals(HeartbeatPolicy.message(HeartbeatPolicy.Decision.RUNNING),
                HeartbeatPolicy.messageWithStorage(HeartbeatPolicy.Decision.RUNNING, 200L, 100L));
    }
}
