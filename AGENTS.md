# pixel-photo-uploader

## Projekt-Kontext

Automatisiert den Foto-Upload auf Google Fotos über ein älteres Google Pixel (mit
unbegrenztem Original-Qualitäts-Speicherplatz):
- Sortiert Eingangsordner (Dropbox, OneDrive) ins Archiv (`YYYY.MM`).
- Packt Abhol-Batches (standardmäßig 5 GiB) in die Resilio-Sync-Freigabe `staging/Batches/`.
- Die Android Companion-App (`PixelPhotoCompanion`) auf dem Pixel übernimmt den Batch, wartet auf die Bestätigung von Google Fotos ("Sicherung abgeschlossen") und schreibt einen Rückbeleg `receipt-*.json` in den `control/`-Ordner.
- Der Uploader rechnet den Rückbeleg ab, markiert die Dateien in `completed.csv` als gesichert und löscht den Batch auf dem Pixel.
- Sagt Google Fotos zweimal in Folge „Nichts freizugeben", ist das **kein Erfolgsbeleg**: `settle_refused()` führt die Datei als unbestätigt in `unverified.csv` und gibt die Handreichung sofort frei. Die Archiv-Kopie bleibt. Nach 24 h werden unbestätigte Dateien in kleinen Retry-Paketen erneut geprüft; `migrate_refusal_blocks()` verschiebt alte, unbelegte Absagen aus `completed.csv`/`blocked.csv` in dieses Register.
- Eine offene Handreichung hält die Queue nicht mehr auf: `select_and_stage_batch()` reiht neue Dateien ein, solange die wartenden nicht mehr als die Batch-Kapazität belegen.
- Bleibt eine Datei ohne Rückbeleg, endet die Handreichung nach `BackupTimeoutHours` (Standard 24 h): Eintrag ins Retry-Register `unverified.csv`, Handreichung freigeben, Archiv-Kopie bleibt. `select_and_stage_batch()` zieht frische Katalogdateien zuerst ein und reserviert in **jeder** Charge bis zu 0,5 GiB für bereits probierte oder unbestätigte Dateien; der Rest wird mit frischen Bildern gefüllt. Angenommen („Assumed completed") wird eine solche Datei erst nach einer **echten Wiedervorlage**: mindestens ein zweiter Versuch, danach 72 h. Reines Warten befördert nichts.
- Läuft eine Handreichungskopie aus dem Batch-Ordner weg, wartet `repair_batches()`
  die `REPAIR_GRACE_SECONDS` (1800 s) auf den Rückbeleg, bevor es entscheidet: Resilio
  trägt die Freigabe-Löschung des Telefons schneller zurück, als der Beleg des Pixels
  eintrifft. Kommt auch nach der Frist kein Beleg, wird die Datei nicht blockiert,
  sondern ins Wiederholungsregister `unverified.csv` am Ende der Queue überführt.
  `migrate_abandoned_blocks()` holt alte abgebrochene Handreichungskopien und Timeouts
  aus `blocked.csv` dorthin zurück. Deshalb rechnet `sync_once()` erst ab
  (`confirm_staged`/`settle_refused`) und füllt danach auf.
- Läuft 24/7 als ZimaOS-Container mit integriertem Web-UI und Hintergrund-Watcher.
- Die Statusseite zählt Katalog, offen, Handreichungen, abgeschlossen, **hochgeladen
  (GiB, gesamt und letzte 24 h aus `completed.csv`)**, unbestätigt und blockiert.
  Alle Zahlen deutsch formatiert (Punkt als Tausender-, Komma als Dezimaltrenner).

- Companion 1.2.7 setzt vorübergehende Fehler automatisch nach 5/15/30 Minuten zurück; der laufende Batch und seine Timeout-Uhr bleiben erhalten. Fehlende Voraussetzungen und 72-h-Timeout benötigen weiterhin einen Eingriff.

- On-Device-Wächter ab Companion 1.2.17: Die App erkennt Stillstand selbst (sinkender Restzähler) und macht UI-Neustarts von Google Fotos pro Batch (Home → Recents → Karte wegwischen → neu öffnen), ohne Force-Stop und ohne ADB. Seit Companion 1.2.18 sind es bis zu **drei** Neustarts pro Batch (20 min bis zum ersten, danach je 30 min Schonfrist ab dem späteren von Neustart/Fortschritt; Fortschritt erstattet das Budget nicht zurück), dann eine Stunde Wartezeit und Warnung. Optionaler ADB-Wächter als Fallback: `app.photos_watchdog`, eigener Docker-Dienst `photos-watchdog` aus demselben Uploader-Image; ein Google-Fotos-Neustart pro Batch nach 30 Minuten ohne Fortschritt. **Niemals das Pixel rebooten ohne ausdrückliche Freigabe:** Kabel/Stromversorgung und WLAN-ADB sind speziell. Liveprüfung benötigt ADB zum Pixel 1; siehe `PHOTOS-WATCHDOG-DE.md`.
- Lebenszeichen & Bedienungshilfe-Fehler ab Companion 1.2.18: Ein WorkManager-Herzschlag (`HeartbeatWorker`, periodisch alle 15 min) schreibt eine `[LEBENSZEICHEN]`-Zeile in `control/companion-log.txt` und startet die Überwachung neu, wenn sie nicht läuft; bewusst pausierte Überwachung bleibt stumm. Bedienungshilfen-Fehler (Ausnahmen im 5-s-Poll, `onInterrupt`, `onDestroy`) landen getaggt als `[BEDIENUNGSHILFE]` im selben Log; der Poll wird bei Ausnahmen in jedem Fall neu eingeplant statt still zu sterben.
- Stillstands-Benachrichtigungen: `app.alerts` prüft im Watcher-Zyklus auf Upload-Stillstand (nur echte Pixel-Rückbelege zählen, kein Fehlalarm bei leerer Queue), Pixel-Ausfall (mit `companion-log.txt` als Lebensbeweis gegen ADB-IP-Wechsel; ein reiner ADB-Port-Ausfall wird als solcher benannt, nicht als „Strom/Freigabe"), Companion-Fehler ohne automatischen Rückweg (`[FEHLER]` im Log, das `RecoveryPolicy.retryable()` nicht heilt → „App braucht manuellen Reset"), Bedienungshilfen-Ausfall (`[BEDIENUNGSHILFE]`-Problem ohne folgende Erholung → „Bedienungshilfe ausgefallen"), Wächter-Alarm und Watcher-Fehler/Hänger. Konfiguration über `NotifyUrl`, `NotifyToken`, `AlertStallHours` (Standard 6 h) und `AlertRepeatHours` (Standard 24 h) in der Web-UI (ntfy, Telegram, Discord/Slack/HA-Webhook) samt Test-Button (`POST /api/notify/test`) und Warnbanner.
- Modernes Vanilla-Dashboard direkt unter `/` (`/dashboard` leitet per 307 auf `/` weiter; ohne Node-Build, `app/static/dashboard.{html,css,js}` + `/api/dashboard` via `app/dashboard.py`): 7-/30-Tage-Uploadverlauf nur aus echten Rückbelegen, Tempo & Restzeit, Nachtbilanz (22–08 Uhr Berlin), Gesamtanzahl abgeschlossener Dateien, angenommene 24-h-Bytes mit Hinweis („ohne Beleg, Archiv-Kopie bleibt“), kompakte Übersicht der Einstellungen & Pfade, Pixel-Speicherstand, durchsuchbare Problemdateien (`blocked.csv` + `unverified.csv`), Protokollsuche & Export, Dark/Light/System-Theme, Alarm-Banner und vollständige Einrichtung inkl. vorbelegter Standardwerte im unkonfigurierten Zustand. Ab Companion 1.2.19 hängt `HeartbeatWorker` den per `StatFs` gemessenen Speicher als `[SPEICHER frei=... gesamt=...]` an die Herzschlagzeile; fällt der freie Speicher unter die Batchgröße, löst `app.alerts` den Alarm `pixel_storage_low` aus.
- Vinted-Gate ab Server 3.4.0 (`app/vinted_gate.py`, `app/pipeline.py`): Ist `VintedGateUrl` gesetzt, prüft die Inbox-Sortierung jedes Standbild mit Kategorie `Archive` parallel (2–4) per `POST {VintedGateUrl}/gate` (Multipart-Feld `file`, max. 25 MB, Timeout 8 s, optional `X-VK-Token` aus `VintedGateToken`). `vinted` → `VintedRoot/_eingang/YYYY.MM`, `review` → `VintedRoot/_eingang/_pruefung`, HTTP 503 mit `action: "defer"` → `VintedRoot/_warteschlange/YYYY.MM` (atomar, `.part` → Rename). Videos, RAWs, Screenshots/Memes gehen nie ans Gate. Jeder Fehler ist fail-open (`archive`, Log-Eintrag `WARN`), `run_import()` bricht nie ab. Einstellungen `VintedGateUrl`, `VintedGateToken` (nie im Klartext ausliefern), `VintedRoot` (Default `/data/vinted`, Bind-Mount `/media/Data_1/Vinted:/data/vinted` in Server und Watcher).
- Reboot-sicherer HTTP-Diagnose- und Steuerkanal ab Companion 1.2.20 / Server 3.3.36 (`app/companion_link.py`, `ServerLinkClient.java`, `ServerLinkPolicy.java`): Companion sendet alle 30 s, bei Phasenwechsel und per WorkManager-Fallback Telemetrie (WLAN-IP, Akku, Speicher, Phase, Bedienungshilfe, Restzähler, Live-Log) an `POST /api/companion/heartbeat` (überlebt jeden Reboot über `BootReceiver`, ohne ADB). ZimaOS antwortet mit eingereihten Fernbefehlen (`diagnose`, `clear_archive`, `restart_photos`, `reset_error`), steuerbar direkt unter `/` über `POST /api/companion/command` und `GET /api/companion/link`. Frische HTTP-Heartbeats zählen als Pixel-Lebenszeichen in `app.alerts` und als aktuellste Speicherquelle in `app.dashboard`.
- `prune_completed_unverified()` + `expire_staged()` vor `promote_unverified_to_completed()` in `app.sync` verhindern, dass bereits abgeschlossene Fingerprints als Geistereinträge in `unverified.csv` verbleiben.

## Konventionen

- Python-Quelltext auf Deutsch / Englisch: Docstrings und Kommentare mit ASCII-Umlauten (`ueber`, `fuer`), nutzersichtbare Texte im Web-UI und README mit echten Umlauten.
- Keine Netzwerkzugriffe in Tests.
- Konfiguration und Status liegen immer unter `state_root()` (`PPU_STATE_DIR`, standardmäßig `/data/state`).
- `docker-compose.yml` ist die maßgebliche ZimaOS-App-Definition.
- `docker-compose.local.yml` dient für lokale Entwicklung und Tests.
- **`BEFUNDE-DE.md` ist das Sync-Nachschlagewerk**: Passreihenfolge, Resilio-Latenz
  (gemessen, nicht gefühlt), Register-Belegung, Durchsatz. Vor jeder neuen Aussage
  über Latenz, Blockierte oder Durchsatz dort nachlesen — und die Zahl neu messen,
  wenn sie älter ist als ein Deploy.

## Commands

```bash
.venv/bin/python -m pytest           # kein Netzwerk nötig
docker build -t pixel-photo-uploader:3.4.1 .
docker compose -f docker-compose.local.yml up -d --build
```

## Fallstricke

- `tests/test_container.py` prüft `docker-compose.yml` gegen die ZimaOS-Regeln.
  Beim Ändern der Datei beachten: kein `build:`, kein `$` in irgendeinem Wert,
  `port_map` als Zeichenkette statt Zahl, `title`/`tagline`/`description` als
  sprachgeschlüsselte Objekte mit `en_US`, Daten unter `/DATA/`.
- Alter Foto-Bestand läuft **nur als Mount unter dem Archiv** mit
  (`…/Pictures:/data/archive/Altbestand:ro`): der Walk ist rekursiv, eine zweite
  Config-Wurzel gibt es nicht. `:ro` ist die Sicherung gegen ein `rm -rf`, das durch
  den Mountpunkt hindurch in den Bestand greift — die App schreibt selbst nie dorthin,
  `move_media_file()` kennt nur `inbox`, `inbox/{Screenshots,Memes}`,
  `ScreenshotsRoot` (falls gesetzt, z. B. OneDrive/Screenshots) und `Archiv/JJJJ.MM` als Ziel. Nach dem Aktivieren ist **ein Vollabgleich Pflicht** —
  sonst überspringt der Grundabgleich den Ordner wegen zu alter Schreibzeit.
  Niemals `DropboxRoot`/`OneDriveRoot`/`InboxRoot` auf einen Bestand richten: diese
  drei Quellen werden beim Import **geleert**. `ScreenshotsRoot` muss deshalb
  außerhalb von `OneDriveRoot`/`DropboxRoot` liegen — sonst nimmt der nächste Sweep
  die abgelegten Screenshots wieder mit (Import-Loop); `_validate_roots()` weist
  eine solche Verschachtelung ab.
- Ein Bestand darf nicht aktiviert werden, während der Pixel offline ist: derselbe
  Durchlauf staged sofort den ersten Batch, und `expire_staged()` setzt nach
  `BackupTimeoutHours` mehrere hundert Bestandsdateien auf `blocked.csv`.
- **Reihenfolge Ledger → Löschung:** `_release_staged()` schreibt das Ledger, *bevor* es die
  Handreichungsdatei unlink't. Sähe Resilio die Löschung zuerst, verbuchte die App das
  Verschwinden über `healReceiptFromDisk()` als von Google Fotos freigegeben und der Server
  bekam einen zweiten, falschen Erfolgsbeleg. Seit Companion 1.2.14 setzt auch das
  Nachbuchen einen persistent bestaetigten Freigabeklick mit Dateiliste voraus;
  reine Abwesenheit erzeugt keinen Erfolgsbeleg. Die App ihrerseits merkt sich abgelehnte
  Content-Marken (`AppState.refusedTokens`, Schlüssel ist der Zwölfer-Fingerabdruck aus
  `NNNNNN-<fp12>.ext`) und bietet sie weder erneut an noch bucht ihre Löschung.
- **Resilio-Papierkorb (`.sync/Archive`):** Resilio verschiebt serverseitig gelöschte
  Staging-Batches standardmäßig in seinen lokalen Papierkorb `.sync/Archive` auf dem
  Telefon (30 Tage Haltefrist). Auf einem Gerät mit nur ~24 GiB Nutzerspeicher führt das
  nach 4–5 Batches unweigerlich zu vollem Speicher (`ENOSPC`), abgebrochenen Übertragungen
  (`completeBatch()` schlägt fehl) und Upload-Stillstand. Companion leert `.sync/Archive`
  daher automatisch in jedem Überwachungsdurchlauf.

