# Pixel Photo Uploader — ZimaOS & Container (App + Resilio)

Automatisiert den Foto-Upload auf Google Fotos über ein altes Google Pixel mit
unbegrenztem Speicherplatz: Sortiert Aufnahmen aus Cloud-Eingängen (Dropbox /
OneDrive) ins lokale Archiv (nach `YYYY.MM`), packt Abhol-Batches in eine
Resilio-Sync-Freigabe für das Pixel und rechnet die Rückbelege der Android
Companion-App ab, sobald Google Fotos die Sicherung bestätigt hat.

Kein ADB, kein USB-Kabel nötig — läuft 24/7 als Container auf ZimaOS.

## Was wo läuft

```
 OneDrive / Dropbox ──> [_eingang] ──> sortieren ──> [Archiv YYYY.MM]
                                                            │ nur KOPIEREN
                                                            v
                                            [PixelSync/staging/Batches/<id>]
                                                            │ Resilio Sync
                                                            v
                                            Pixel + „Pixel Photo Companion"
                                            wartet „Sicherung abgeschlossen"
                                                            │ receipt-*.json
                                                            v
                                            [PixelSync/control] ──> Uploader löscht
                                            bestätigte Batches vom Pixel
```

1. **Clouds sind nur Eingänge:** Werden per Verschieben geleert, damit Speicher nicht voll läuft.
2. **Das Archiv ist die Bibliothek:** Daraus wird ausschließlich kopiert.
3. **Duplikate entscheidet SHA-256:** Nicht der Dateiname.
4. **Screenshots & Memes:** Bleiben im Eingang und gehen nie ans Pixel.
4a. **Vinted-Gate (optional):** Ist `VintedGateUrl` gesetzt, fragt die Sortierung den Dienst `vinted-kleidung` (`POST /gate`, nur Standbilder, 8 s Timeout, 2–4 parallel). `vinted` → `/data/vinted/_eingang/YYYY.MM`, `review` → `/data/vinted/_eingang/_pruefung`, HTTP `503` mit `action: defer` → `/data/vinted/_warteschlange/YYYY.MM` (Auto-Retry nach dem Gemini-Kontingent-Reset). Ist der Dienst offline oder ein Fehler passiert, landet das Bild wie bisher im Archiv (fail-open).
5. **Datei für Datei abgerechnet:** Eine offene Handreichung hält die Queue nicht auf – der nächste Batch läuft mit, das Telefon hält dabei nie mehr als eine Batchgröße.
6. **Keine Datei wartet ewig:** Was nach `BackupTimeoutHours` (Standard 24 h) keinen Rückbeleg hat, wandert in `unverified.csv` und gibt den Batch-Ordner frei. Das Archiv behält seine Kopie, nur die Handreichung aufs Pixel endet; die Datei wird später in kleinen Retry-Paketen automatisch erneut eingereiht.
7. **Eine Absage ist kein Erfolgsbeleg:** Sagt Google Fotos zweimal „Nichts freizugeben", bleibt der Upload unbestätigt. Die Datei kommt nach `unverified.csv`, ihre Handreichung wird sofort vom Pixel entfernt und die Archiv-Kopie bleibt erhalten. Frühestens nach 24 h läuft sie in einem kleinen Verifikations-Retry (max. 0,5 GiB pro Auffüllung) erneut ein.
8. **Erst der Beleg, dann die Nachlage:** Fehlt eine Handreichungskopie im Batch-Ordner, wartet der Server zehn Minuten auf den Rückbeleg, bevor er aus dem Archiv nachlegt. Resilio trägt die Löschung einer gelungenen Speicherfreigabe schneller zurück, als der Beleg des Pixels läuft – ein sofortiges Nachlegen würde die Freigabe des Telefons selbst rückgängig machen.

Ausführlich zu Reihenfolge, Latenz, Zählern und offenen Punkten:
**[BEFUNDE-DE.md](BEFUNDE-DE.md)** — Sync-Verhalten, gemessen am Stand 2026-10-07.

## Was die Statusseite zählt

- **im Katalog** – jede Datei im Archiv, die der Abgleich gesehen hat.
- **offen** – Dateien, die noch auf ihren Upload warten, mit Gesamtgröße.
- **auf dem Pixel** – offene Handreichungen im Batch-Ordner.
- **abgeschlossen / hochgeladen / in den letzten 24 h** – Belege aus `completed.csv`, dazu die Byte-Summen: „hochgeladen" ist alles seit der ersten Buchung, „in den letzten 24 h" das Fenster davor. Grundlage ist `CompletedUtc`; die Fingerabdrücke aus dem Duplikat-Kurzschluss (`Identical content already completed`) sind mitgezählt.
- **letzte Nacht / diese Nacht bisher** – 22–08 Uhr in `Europe/Berlin`, mit Sommer-/Winterzeit. Die GiB-Zahl zählt nur Pixel-Erfolgsbelege; Duplikate stehen separat. Die API liefert unter `night` zusätzlich Start, Ende, Auswertungsende, Dateizahlen und sonstige Buchungen. Gemessen wird der Zeitpunkt der Belegbuchung, nicht der tatsächliche Transferzeitpunkt. Ohne Deploy auswertbar: `python3 app/night_report.py /pfad/zu/completed.csv` (nur lesend, Standardbibliothek).
- **unbestätigt** – Google Fotos sagte zweimal „Nichts freizugeben": kein Erfolgsbeleg, Archiv-Kopie bleibt, Retry frühestens nach 24 h.
- **blockiert** – endgültig aus der Queue, aus einem von zwei Gründen: entweder ist eine Datei per Hand gesperrt worden, oder es ist eine 0-Byte-Datei, die Google Fotos nicht sichern kann. Die Archiv-Kopie bleibt, nur die Handreichung aufs Pixel endet; ein blockierter Fingerabdruck läuft nie wieder ein.
- Ohne Rückbeleg nach `BackupTimeoutHours` (Standard 24 h) landet eine Datei nicht mehr in `blocked.csv`, sondern im Retry-Register **unbestätigt**.

Alle Zahlen stehen in deutscher Schreibweise (Punkt als Tausender-, Komma als Dezimaltrenner).

## Unbeaufsichtigter Betrieb auf dem Pixel

Ab Companion 1.2.17 läuft der [Google-Fotos-Wächter](PHOTOS-WATCHDOG-DE.md) **auf dem Pixel selbst** und braucht kein WLAN-ADB: Nach 20 Minuten ohne sinkenden Restzähler macht er einen UI-Neustart von Google Fotos (Home → Recents → Karte wegwischen → neu öffnen); seit Companion 1.2.18 bis zu **dreimal pro Batch** (danach je 30 Minuten Schonfrist, dann eine Stunde Wartezeit und eine Warnung in Benachrichtigung und Protokoll). 20 Minuten nach einem Neustart folgt der Freigabeversuch. Kein Force-Stop, kein Root, kein Geräteneustart. Der frühere ADB-Wächter auf ZimaOS bleibt als Fallback für den Fall, dass die Bedienungshilfe aus ist. Companion leert weiterhin automatisch den Resilio-Papierkorb (`.sync/Archive`), um ein Vollaufen des 24-GiB-Telefonspeichers zu verhindern. Seit 1.2.18 schreibt außerdem ein WorkManager-Herzschlag alle 15 Minuten eine `[LEBENSZEICHEN]`-Zeile ins geteilte Log und weckt eine tote Überwachung wieder auf; Bedienungshilfen-Fehler landen getaggt als `[BEDIENUNGSHILFE]` im selben Log.

Companion erholt sich automatisch von vorübergehenden Fehlern (Wiederholung nach 5/15/30 Minuten), ohne den laufenden Batch neu zu scannen oder dessen 72-Stunden-Frist zu verlängern. Deaktivierte Sicherung, voller Kontospeicher, fehlendes Google Fotos und das 72-Stunden-Limit erfordern einen Eingriff. Das Pixel bleibt entsperrt am Ladegerät; Companion, Google Fotos und Resilio sollten von der Akkuoptimierung ausgenommen sein. Details und Android-Prüfbefehle stehen in [android/PixelPhotoCompanion/README-DE.md](android/PixelPhotoCompanion/README-DE.md).

## Paketinhalt

```
docker-compose.yml         ZimaOS-App-Definition (für "Custom Install")
docker-compose.local.yml   Lokale Entwicklung & Tests (Mac / Linux / Windows)
Dockerfile                 python:3.12-slim, unprivilegierter Nutzer
app/                       Python-Kern
  config.py                Konfiguration, Wurzel- und Schachtelprüfung
  fingerprints.py          Zeitstempel + SHA-256 Fingerabdruck
  store.py                 catalog / completed / staged / blocked / lastscan
  pipeline.py              Import -> Archiv/YYYY.MM (optional mit Vinted-Gate)
  vinted_gate.py           Client fuer vinted-kleidung POST /gate (fail-open)
  batches.py               Übergabe in Batches/ + Rückbelege
  sync.py                  Sync-Durchlauf & Zähler
  runner.py                Job-Sperre & Sync-Anforderung
  watch.py                 Hintergrund-Watcher (Polling)
  alerts.py                Stillstands- und Ausfall-Benachrichtigungen (ntfy/Telegram/Webhook)
  server.py                Web-UI (Status, Setup, Manuelle Aktionen)
  cli.py                   Kommandozeile (setup, sync, status, watch)
android/                   Android Companion-App (PixelPhotoCompanion)
  app/build/outputs/apk/   Fertige app-debug.apk für das Pixel
data/                      Ordnerstruktur für Bind-Mounts
tests/                     pytest-Suite (kein Netzwerk nötig)
```

## Installation auf ZimaOS

### 1. Image auf ZimaOS bereitstellen

Entweder direkt auf dem ZimaOS-NAS bauen:
```bash
cd /DATA/AppData/pixel-photo-uploader
docker build -t pixel-photo-uploader:3.4.0 .
```

Oder vom Entwicklungsrechner übertragen:
```bash
# Auf dem Mac/PC:
docker save pixel-photo-uploader:3.4.0 | gzip > pixel-photo-uploader-3.4.0.tar.gz
scp pixel-photo-uploader-3.4.0.tar.gz user@<ZIMAOS-IP>:/DATA/AppData/pixel-photo-uploader/

# Auf ZimaOS via SSH:
docker load < /DATA/AppData/pixel-photo-uploader/pixel-photo-uploader-3.4.0.tar.gz
```

### 2. Im ZimaOS App-Manager installieren

1. In ZimaOS auf **App Store** -> **Install a customized app** klicken.
2. Den Inhalt der [docker-compose.yml](docker-compose.yml) einfügen.
3. Die Hostpfade bei Bedarf anpassen (Standard: `/media/Data_1/Pictures`, `/DATA/AppData/pixel-photo-uploader/...`).
4. Installieren & starten.

### 3. Resilio Sync einrichten

In Resilio Sync genau **einen** Ordner teilen:
- **Server-Pfad:** `/DATA/AppData/resilio-sync/data/pixelsync` (Resilio kann nur
  Ordner unterhalb seiner Freigabe-Wurzel `/sync` teilen)
- **Pixel-Pfad:** `/storage/emulated/0/DCIM/PixelSync`

### 4. Pixel Companion App installieren

Die fertige APK liegt unter:
[`android/PixelPhotoCompanion/app/build/outputs/apk/debug/app-debug.apk`](android/PixelPhotoCompanion/app/build/outputs/apk/debug/app-debug.apk)

Auf dem Pixel installieren, Berechtigungen für Speicher und Barrierefreiheit (für Google Fotos Status-Erkennung) erteilen.

### 5. Benachrichtigungen bei Upload-Stillstand einrichten

In der Web-UI unter **Einrichtung** kann eine `Benachrichtigungs-URL` (`NotifyUrl`) hinterlegt werden:
- **ntfy** (z. B. `https://ntfy.sh/<eigenes-topic>` — empfohlen für Android-Push, optional mit Bearer-Token)
- **Telegram** (`https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<CHAT_ID>`)
- **Discord / Slack / Home-Assistant-Webhook** (JSON-POST bei `/api/webhooks/`, `hooks.slack.com`, `/api/webhook/` oder `?format=json`)

Gemeldet werden (inkl. sichtbarem Warnbanner in der Web-UI und einmaliger Entwarnung bei Behebung):
- **Upload-Stillstand**: offene/gestagete Arbeit wartet mindestens `AlertStallHours` (Standard: 6 h) ohne echten Pixel-Rückbeleg (reine „Assumed completed“-Einträge zählen nicht; bei leerer Queue kein Fehlalarm).
- **Pixel nicht erreichbar**: Google-Fotos-Wächter meldet `offline`/`stale` und `companion-log.txt` ist ebenfalls älter als `AlertStallHours`. Der Text unterscheidet einen reinen ADB-Messausfall („Wächter kann das Gerät nicht messen“) von einem wirklich weggebliebenen Pixel (kein Resilio-Lebenszeichen) — kein irreführender Hinweis auf „Strom/Freigabe“.
- **App braucht manuellen Reset**: die Companion-App hängt in Phase `FEHLER` ohne automatischen Rückweg (Spiegel von `RecoveryPolicy.retryable()`), z. B. „Google Fotos ist nicht installiert“ oder der 72-h-Timeout. Transiente Fehler, die sich nach 5/15/30 Minuten selbst zurücksetzen, lösen keinen Reset-Alarm aus.
- **Bedienungshilfe ausgefallen**: die Companion-App meldet einen Bedienungshilfen-Fehler (`[BEDIENUNGSHILFE]` im geteilten Log, z. B. Dienst beendet oder Ausnahme im Poll) und danach kommt keine Erholung („verbunden“/„arbeitet wieder“) mehr — etwa, weil die Bedienungshilfe in den Android-Einstellungen ausgeschaltet wurde.
- **Wächter-Alarm**: Google Fotos hängt oder Pixel ist gesperrt.
- **Watcher-Fehler / Hänger**: 3 aufeinanderfolgende Zyklusfehler oder Selbst-Neustart nach Hänger.

Mit **Testmeldung senden** in der Web-UI lässt sich die Zustellung direkt prüfen.

## Lokale Entwicklung & Tests (Mac / PC)

Mit lokalem Docker:
```bash
docker compose -f docker-compose.local.yml up -d --build
```
Danach ist das Web-UI unter `http://localhost:8000` erreichbar.

Ohne Docker:
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
```

Die pytest-Suite läuft ohne Docker und ohne Netzwerkzugriffe.
