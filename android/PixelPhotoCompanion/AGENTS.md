# PixelPhotoCompanion

Android-Begleit-App (Android 10 / API 29) für das Google Pixel der 1. Generation als dediziertes Upload-Gerät für Google Fotos mit unbegrenztem Speicher in Originalqualität.

## Zielgerät & ADB-Deployment
- **Zielgerät**: Google Pixel 1 ("sailfish")
  - **Verbindung**: Keine feste IP (dynamisch via DHCP im WLAN oder per USB-Kabel).
  - **Zweck**: Exklusives Upload-Gerät — ausschließlich diese App wird hier installiert.
- **Paketname**: `de.pixelphotouploader.companion`
- **Architektur**:
  - Überwacht `DCIM/PixelSync` (Resilio-Freigabe `staging/Batches/` vom ZimaOS-Host).
  - Meldet Medien beim Android-Medienscanner an und steuert Google Fotos per Bedienungshilfedienst (`AccessibilityService`).
  - Bestätigt Uploads über Rückbeleg `receipt-*.json` in `control/`.

## Commands

```bash
# Debug-APK bauen
./gradlew testDebugUnitTest assembleDebug lintDebug

# Auf Pixel 1 via ADB installieren
adb install -r app/build/outputs/apk/debug/app-debug.apk

# App starten
adb shell am start -n de.pixelphotouploader.companion/.MainActivity
```

## On-Device-Wächter ab 1.2.17 (Budget 3 ab 1.2.18)

- Die App misst den Stillstand selbst (`OnDeviceWatchdog`, 30-s-Takt im 5-s-Poll der
  Bedienungshilfe) und startet Google Fotos **bis zu dreimal pro Batch** per UI neu:
  Home → Recents → oberste Karte wegwischen → Google Fotos öffnen. Kein Force-Stop,
  kein Root, kein Geräteneustart.
- Zeitplan: 20 min ohne sinkenden Restzähler → Neustart 1/3; 20 min später der bisherige
  Freigabeversuch; 30 min nach dem Neustart (ab dem späteren von Neustart bzw. letztem
  Fortschritt) ohne Fortschritt → Neustart 2/3, nach weiteren 30 min → 3/3; danach eine
  Stunde Wartezeit, dann Warnung in Benachrichtigung und Protokoll (`[WÄCHTER] …`).
  Fortschritt erstattet verbrauchte Neustarts nicht zurück.
- Fortschritt ist ausschließlich ein sinkender `photosRemaining`. Ein fehlender oder
  veralteter Zähler (älter als 120 s) löst nie einen Neustart aus.
- Der Zustand liegt in SharedPreferences (`wd_*`, inkl. `wd_restarts`) und überlebt einen
  App-Neustart. Ein neuer Batch setzt das Neustartbudget zurück. Alt-Zustände aus 1.2.17
  (Stage `restarted` ohne `wd_restarts`) zählen als einer verbrauchter Neustart.
- Grenze: Der Wächter lebt in der Bedienungshilfe. Ist sie aus oder die App im
  Fehlerzustand, kann er nichts tun. Dafür bleibt der ADB-Wächter auf ZimaOS der
  einzige Weg — plus das WorkManager-Lebenszeichen unten.

## Lebenszeichen & Bedienungshilfen-Fehler ab 1.2.18

- `HeartbeatWorker` (WorkManager, periodisch alle 15 min — Mindestintervall) schreibt
  eine `[LEBENSZEICHEN]`-Zeile in `control/companion-log.txt` (`AppState.logHeartbeat`,
  umgeht die Log-Deduplizierung) und startet `BackupMonitorService` neu, wenn er nicht
  läuft (`HeartbeatPolicy` entscheidet: pausiert = stumm, sonst warnen/starten).
  Eingereiht wird beim Dienststart, bei `onServiceConnected` und beim Boot.
  Nach einem Force-Stop (APK-Update) streicht Android auch diese Arbeit; dann greifen
  Bedienungshilfe-Verbindung und `MainActivity.onCreate` wie bisher.
- Jeder Bedienungshilfen-Fehler landet getaggt als `[BEDIENUNGSHILFE] …` im selben Log:
  Ausnahmen im 5-s-Poll und im Ereignispfad (`Fehler in Poll/Ereignis (…)`), `onInterrupt`
  (`wurde unterbrochen`) und `onDestroy` (`beendet`). Der Poll wird nach Ausnahmen in
  jedem Fall neu eingeplant und loggt nach dem nächsten fehlerfreien Lauf
  `arbeitet wieder`; die (erneute) Verbindung loggt `verbunden`. Gleiche Fehlermeldung
  höchstens alle 5 min (Drossel gegen 5-s-Spam). Der Server alarmiert
  (`accessibility_error`), wenn hinter dem letzten Problem keine Erholung steht.

## ADB-Wächter (Fallback, seit 1.2.17 nicht mehr der Regelfall)

- `photosRemaining` / `photosRemainingAt` enthalten nur den erkannten Restzähler, keine Scan-/CPU-Aktivität.
- Der externe ADB-Wächter schreibt atomar `files/photos-watchdog-status.json`; frische
  Warnungen zeigt die App in Status und Vordergrundbenachrichtigung. Der On-Device-Wächter
  schreibt dieselbe Datei. Die App selbst darf Google Fotos nicht force-stoppen.
- Kein Geräteneustart ohne ausdrückliche Freigabe; das Pixel braucht spezielle Kabel/Stromversorgung.

## Automatische Erholung

- Beim Öffnen der App startet eine zuvor aktive, bestätigte Überwachung sofort wieder; bewusst pausierte Überwachung bleibt pausiert.
- Seit Companion 1.2.7 werden vorübergehende Fehler nach 5/15/30 Minuten automatisch zurückgesetzt. `RecoveryPolicy` klassifiziert die Fehler und begrenzt die Wartezeit; die Frist liegt persistent in `errorRetryAt`.
- Ein Wiederanlauf mit laufendem Batch geht nach `WAIT_BACKUP`, setzt nur Abschluss- und Navigationszähler zurück und erhält `batchPaths`, `batchStartedAt`, Absage-Marken und ausstehende Rückbelege. Kein MediaScan beim Wiederanlauf.
- Deaktivierte Sicherung, fehlendes Google Fotos, voller Kontospeicher und 72-h-Timeout bleiben Eingriffsfälle. Eine bewusst pausierte Überwachung wird niemals automatisch aktiviert.

## Fallstricke

- **Ein APK-Update entlässt die Überwachung:** `adb install -r` beendet die App per
  Force-Stop, und der START_STICKY-Neustart von `BackupMonitorService` überlebt das —
  der Service-Record bleibt ohne Prozess hängen (`dumpsys activity services … | grep app=`
  zeigt `app=null`), der 30-Sekunden-Tick läuft nie wieder an. Die App meldet dann nur
  „Pausiert", auf der NAS fällt keine Fehlerzeile auf. Dagegen weckt
  `PhotosAccessibilityService.keepMonitorAlive()` die Überwachung alle 60 s neu, solange
  die Bedienungshilfe eingeschaltet ist und `enabled` nicht selbst pausiert wurde.
- **`updatedAt` ist kein Lebenszeichen:** `AppState.phase()` schreibt bei jedem
  Phasenwechsel auch `updatedAt`. Zwei Stichproben im Abstand von >30 s zusammen mit dem
  `app=`-Feld aus `dumpsys` sind die einzige belastbare Antwort darauf, ob die Schleife lebt.
- **„Free up space" nie von Hand bestätigen:** der Dialog löscht Telefon-Medien. Nur die
  App darf ihn bestätigen, und nur nach ihrer Haken-Abfrage.
- **Kein `uiautomator dump`** auf dem Gerät, Screenshots nur nach `/data/local/tmp` —
  beides schreibt sonst in den MediaStore-Ordner, den die App selbst überwacht.
- **Niemals Dateien im Batch-Baum auf dem Telefon anfassen:** Resilio überträgt jede
  Löschung zurück auf die NAS.
