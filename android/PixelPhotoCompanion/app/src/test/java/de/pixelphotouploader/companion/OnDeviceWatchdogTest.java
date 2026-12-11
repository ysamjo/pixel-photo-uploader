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
    public void stillstandLoestGenauEinenNeustartAus() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        int restarts = 0;
        long firstRestartAt = -1L;
        for (long now = TICK; now <= 90 * MIN; now += TICK) {
            OnDeviceWatchdog.Result r = tick(s, "b1", 50, true, now);
            s = r.state;
            if (r.action == OnDeviceWatchdog.Action.RESTART) {
                restarts++;
                firstRestartAt = now;
            }
        }
        assertEquals(1, restarts);
        assertTrue(firstRestartAt >= 20 * MIN && firstRestartAt < 20 * MIN + TICK);
    }

    @Test
    public void zweiterStillstandErstCooldownDannAlarm() {
        OnDeviceWatchdog.State s = new OnDeviceWatchdog.State();
        s = tick(s, "b1", 50, true, 0L).state;
        OnDeviceWatchdog.Result r = null;
        for (long now = TICK; now <= 20 * MIN; now += TICK) {
            r = tick(s, "b1", 50, true, now);
            s = r.state;
        }
        assertEquals(OnDeviceWatchdog.Action.RESTART, r.action);
        long restartAt = 20 * MIN;

        boolean cooldownSeen = false;
        boolean alertSeen = false;
        for (long now = restartAt + TICK; now <= restartAt + 2 * 60 * MIN; now += TICK) {
            r = tick(s, "b1", 50, true, now);
            s = r.state;
            if ("cooldown".equals(s.stage)) cooldownSeen = true;
            if (r.action == OnDeviceWatchdog.Action.ALERT) alertSeen = true;
        }
        assertTrue("Cooldown nach 30 min", cooldownSeen);
        assertTrue("Alarm nach der Stunde", alertSeen);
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
