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

## On-Device-Wächter ab 1.2.17

- Die App misst den Stillstand selbst (`OnDeviceWatchdog`, 30-s-Takt im 5-s-Poll der
  Bedienungshilfe) und startet Google Fotos **einmal pro Batch** per UI neu:
  Home → Recents → oberste Karte wegwischen → Google Fotos öffnen. Kein Force-Stop,
  kein Root, kein Geräteneustart.
- Zeitplan: 20 min ohne sinkenden Restzähler → Neustart; 20 min später der bisherige
  Freigabeversuch; 30 min nach dem Neustart ohne Fortschritt → eine Stunde Wartezeit,
  danach Warnung in Benachrichtigung und Protokoll (`[WÄCHTER] …`).
- Fortschritt ist ausschließlich ein sinkender `photosRemaining`. Ein fehlender oder
  veralteter Zähler (älter als 120 s) löst nie einen Neustart aus.
- Der Zustand liegt in SharedPreferences (`wd_*`) und überlebt einen App-Neustart.
  Ein neuer Batch setzt das Neustartbudget zurück.
- Grenze: Der Wächter lebt in der Bedienungshilfe. Ist sie aus oder die App im
  Fehlerzustand, kann er nichts tun. Dafür bleibt der ADB-Wächter auf ZimaOS der
  einzige Weg.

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
