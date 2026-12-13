package de.pixelphotouploader.companion;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

public class OnDeviceWatchdogTest {

    private static final long TICK = 5_000L;
    private static final long MIN = 60_000L;

    private static OnDeviceWatchdog.Result tick(OnDeviceWatchdog.State state, String batch,
                                                int remaining, boolean measurable, long now) {
        return OnDeviceWatchdog.advance(state, batch, remaining, measurable, now);
    }

    @Test
    public void sinkenderZaehlerVerhindertNeustart() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        OnDeviceWatchdog.Result r = tick(s, "b1", 50, true, 0L);
        s = r.state;
        int remaining = 50;
        for (long now = 0L; now <= 40 * MIN; now += TICK) {
            if (now % MIN == 0 && remaining > 0) remaining--;
            r = tick(s, "b1", remaining, true, now);
            s = r.state;
            assertEquals("Fortschritt darf nie neu starten", OnDeviceWatchdog.Action.NONE, r.action);
        }
    }

    @Test
    public void stillstandLoestGenauDreiNeustartsAus() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        java.util.List<Long> restartTimes = new java.util.ArrayList<>();
        for (long now = TICK; now <= 200 * MIN; now += TICK) {
            OnDeviceWatchdog.Result r = tick(s, "b1", 50, true, now);
            s = r.state;
            if (r.action == OnDeviceWatchdog.Action.RESTART) restartTimes.add(now);
        }
        // Budget 3/Batch (1.2.18): 20 min bis zum ersten, dann je 30 min Schonfrist.
        assertEquals(java.util.Arrays.asList(20 * MIN, 50 * MIN, 80 * MIN), restartTimes);
        assertEquals(OnDeviceWatchdog.MAX_RESTARTS_PER_BATCH, s.restarts);
    }

    @Test
    public void budgetVerbrauchtErstCooldownDannAlarm() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        OnDeviceWatchdog.Result r = null;
        int restarts = 0;
        for (long now = TICK; now <= 20 * MIN; now += TICK) {
            r = tick(s, "b1", 50, true, now);
            s = r.state;
            if (r.action == OnDeviceWatchdog.Action.RESTART) restarts++;
        }
        assertEquals(OnDeviceWatchdog.Action.RESTART, r.action);
        assertEquals(1, restarts);

        boolean cooldownSeen = false;
        boolean alertSeen = false;
        long cooldownAt = -1L;
        long alertAt = -1L;
        for (long now = 20 * MIN + TICK; now <= 190 * MIN; now += TICK) {
            r = tick(s, "b1", 50, true, now);
            s = r.state;
            if (r.action == OnDeviceWatchdog.Action.RESTART) restarts++;
            if ("cooldown".equals(s.stage) && cooldownAt < 0L) cooldownAt = now;
            if (r.action == OnDeviceWatchdog.Action.ALERT && alertAt < 0L) alertAt = now;
            if ("cooldown".equals(s.stage)) cooldownSeen = true;
            if (r.action == OnDeviceWatchdog.Action.ALERT) alertSeen = true;
        }
        assertEquals("kein vierter Neustart", OnDeviceWatchdog.MAX_RESTARTS_PER_BATCH, restarts);
        assertTrue("Cooldown nach dem dritten Neustart + 30 min", cooldownSeen);
        assertTrue("Cooldown ab 110 min", cooldownAt >= 110 * MIN && cooldownAt < 110 * MIN + TICK);
        assertTrue("Alarm nach der Stunde", alertSeen);
        assertTrue("Alarm ab 170 min", alertAt >= 170 * MIN && alertAt < 170 * MIN + TICK);
    }

    @Test
    public void fortschrittNachNeustartErstattetBudgetNichtUndVerschiebtSchonfrist() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        java.util.List<Long> restartTimes = new java.util.ArrayList<>();
        for (long now = TICK; now <= 70 * MIN; now += TICK) {
            // Bei 25 min sinkt der Zaehler einmal (50 -> 49), danach Stillstand.
            int remaining = now < 25 * MIN ? 50 : 49;
            OnDeviceWatchdog.Result r = tick(s, "b1", remaining, true, now);
            s = r.state;
            if (r.action == OnDeviceWatchdog.Action.RESTART) restartTimes.add(now);
        }
        // Neustart 1 bei 20 min bleibt verbraucht; Schonfrist laeuft ab dem
        // Fortschritt bei 25 min, also Neustart 2 bei 55 min (nicht bei 50 min).
        assertEquals(java.util.Arrays.asList(20 * MIN, 55 * MIN), restartTimes);
        assertEquals(2, s.restarts);
    }

    @Test
    public void altzustandOhneNeustartZaehlerZaehltEinenVerbrauchtenNeustart() {
        // Zustand aus 1.2.17: Stage "restarted" mit gesetzter Neustart-Uhr,
        // aber noch kein wd_restarts-Schluessel (Standard 0).
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s.batch = "b1";
        s.stage = "restarted";
        s.restartAt = 0L;
        s.lastProgressAt = 0L;
        s.lastSampleAt = 0L;
        s.remaining = 50;
        OnDeviceWatchdog.Result r = null;
        for (long now = TICK; now <= 31 * MIN; now += TICK) {
            r = tick(s, "b1", 50, true, now);
            s = r.state;
            if (r.action == OnDeviceWatchdog.Action.RESTART) break;
        }
        assertEquals(OnDeviceWatchdog.Action.RESTART, r.action);
        assertEquals("Alt-Neustart plus dieser = 2 verbraucht", 2, s.restarts);
    }

    @Test
    public void neuerBatchGibtDasBudgetFrei() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        for (long now = TICK; now <= 20 * MIN; now += TICK) s = tick(s, "b1", 50, true, now).state;
        assertEquals("restarted", s.stage);

        s = tick(s, "b2", 40, true, 21 * MIN).state;
        assertEquals("tracking", s.stage);
        assertEquals(0L, s.restartAt);
        assertEquals("Neustartbudget mit dem Batch zurueckgesetzt", 0, s.restarts);

        int restarts = 0;
        for (long now = 22 * MIN; now <= 42 * MIN; now += TICK) {
            OnDeviceWatchdog.Result r = tick(s, "b2", 40, true, now);
            s = r.state;
            if (r.action == OnDeviceWatchdog.Action.RESTART) restarts++;
        }
        assertEquals("neuer Batch darf wieder neu starten", 1, restarts);
    }

    @Test
    public void zeitsprungIstKeinStillstand() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        for (long now = TICK; now <= 19 * MIN; now += TICK) s = tick(s, "b1", 50, true, now).state;

        // Host schlief 10 Minuten: nur eine Messung mit grosser Luecke.
        OnDeviceWatchdog.Result r = tick(s, "b1", 50, true, 29 * MIN);
        assertEquals(OnDeviceWatchdog.Action.NONE, r.action);
        assertEquals(29 * MIN, r.state.lastProgressAt);

        // Direkt danach darf der Stillstand nicht sofort zuschlagen.
        r = tick(r.state, "b1", 50, true, 29 * MIN + TICK);
        assertEquals(OnDeviceWatchdog.Action.NONE, r.action);
    }

    @Test
    public void ohneFrischenZaehlerKeinNeustart() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        for (long now = TICK; now <= 60 * MIN; now += TICK) {
            OnDeviceWatchdog.Result r = tick(s, "b1", 50, false, now);
            s = r.state;
            assertEquals(OnDeviceWatchdog.Action.NONE, r.action);
        }
    }
}
