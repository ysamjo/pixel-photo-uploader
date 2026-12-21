"""Setup ohne SSH: apply_setup ist ohne HTTP und ohne Browser prüfbar."""
from app import config_path
from app.config import load_config, save_config_atomic
from app.setup import apply_setup


def _values(tmp_path, **over) -> dict:
    v = {
        "DropboxRoot": "", "OneDriveRoot": "", "InboxRoot": "",
        "SourceRoot": str(tmp_path / "archive"),
        "StagingRoot": str(tmp_path / "staging"),
        "ControlRoot": str(tmp_path / "control"),
        "BatchGiB": "5", "StableSeconds": "120",
        "RescanMinutes": "360", "DeepRescanDays": "7",
    }
    v.update(over)
    return v


def test_gueltiges_setup_schreibt_config_und_leggt_ordner_an(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    result = apply_setup(_values(tmp_path))
    assert result["ok"], result["errors"]
    cfg = load_config()
    assert cfg["SourceRoot"] == str(tmp_path / "archive")
    assert cfg["StableMinutes"] == 2.0
    assert cfg["ImportEnabled"] is False
    assert (tmp_path / "staging" / "Batches").is_dir()


def test_abbruchschwelle_ohne_beleg_wird_geklemt(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    apply_setup(_values(tmp_path, BackupTimeoutHours="5000"))
    assert load_config()["BackupTimeoutHours"] == 720
    apply_setup(_values(tmp_path, BackupTimeoutHours="0"))
    assert load_config()["BackupTimeoutHours"] == 1
    apply_setup(_values(tmp_path))
    assert load_config()["BackupTimeoutHours"] == 24


def test_verschachtelte_ordner_werden_abgewiesen(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    result = apply_setup(_values(tmp_path, StagingRoot=str(tmp_path / "archive" / "handover")))
    assert not result["ok"]
    assert any("nested" in e or "Schachtel" in e for e in result["errors"])
    assert not config_path().exists()


def test_import_braucht_beide_wolken_ordner(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    result = apply_setup(_values(tmp_path, InboxRoot=str(tmp_path / "inbox")))
    assert not result["ok"]
    assert any("Dropbox" in e for e in result["errors"])

    both = apply_setup(_values(tmp_path, InboxRoot=str(tmp_path / "inbox"),
                               DropboxRoot=str(tmp_path / "dropbox")))
    assert both["ok"], both["errors"]
    assert load_config()["ImportEnabled"] is True

    onedrive_only = apply_setup(_values(tmp_path, InboxRoot=str(tmp_path / "inbox"),
                                        OneDriveRoot=str(tmp_path / "onedrive")))
    assert onedrive_only["ok"], onedrive_only["errors"]
    assert load_config()["ImportEnabled"] is True


def test_groesse_und_stabilitaet_bleiben_im_erlaubten_band(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    apply_setup(_values(tmp_path, BatchGiB="900", StableSeconds="999999",
                        DeepRescanDays="0"))
    cfg = load_config()
    assert cfg["BatchGiB"] == 10.0
    assert cfg["StableMinutes"] == 43200 / 60
    assert cfg["DeepRescanDays"] == 1


def test_benachrichtigungsfelder_werden_gespeichert_und_geklemmt(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    result = apply_setup(_values(tmp_path, NotifyUrl=" https://ntfy.sh/mein-topic ",
                                 NotifyToken="  geheim  ", AlertStallHours="5000",
                                 AlertRepeatHours="-3"))
    assert result["ok"], result["errors"]
    cfg = load_config()
    assert cfg["NotifyUrl"] == "https://ntfy.sh/mein-topic"
    assert cfg["NotifyToken"] == "geheim"
    assert cfg["AlertStallHours"] == 168
    assert cfg["AlertRepeatHours"] == 0

    apply_setup(_values(tmp_path, NotifyUrl="", NotifyToken="",
                        AlertStallHours="0", AlertRepeatHours="999"))
    cfg = load_config()
    assert cfg["NotifyUrl"] == "" and cfg["NotifyToken"] == ""
    assert cfg["AlertStallHours"] == 1 and cfg["AlertRepeatHours"] == 168


def test_ungueltige_notify_url_wird_abgewiesen(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    for url in ("ftp://host/topic", "https://", "https://host/topic\nX",
                "https://host name/topic"):
        result = apply_setup(_values(tmp_path, NotifyUrl=url))
        assert not result["ok"], url
        assert any("NotifyUrl" in e for e in result["errors"])
    assert not config_path().exists()


def test_token_mit_umbruch_abgewiesen_und_bestehendes_token_bleibt_erhalten(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    bad = apply_setup(_values(tmp_path, NotifyUrl="https://ntfy.sh/x", NotifyToken="ab\r\ncd"))
    assert not bad["ok"]
    assert any("NotifyToken" in e for e in bad["errors"])

    ok = apply_setup(_values(tmp_path, NotifyUrl="https://ntfy.sh/x", NotifyToken="secret-1"))
    assert ok["ok"], ok["errors"]
    # Leeres Passwortfeld beim Aendern anderer Einstellungen behaelt das Token.
    keep = apply_setup(_values(tmp_path, NotifyUrl="https://ntfy.sh/x", NotifyToken="", BatchGiB="4"))
    assert keep["ok"], keep["errors"]
    assert load_config()["NotifyToken"] == "secret-1"


def test_setup_erhaelt_nicht_sichtbare_config_werte(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    initial = apply_setup(_values(tmp_path))
    assert initial["ok"], initial["errors"]
    cfg = load_config()
    cfg.update({"ReserveGiB": 3.25, "KeepAwake": False,
                "RequireUnlocked": False, "RemoteRoot": "/custom/photos"})
    save_config_atomic(cfg)

    result = apply_setup(_values(tmp_path, BatchGiB="4"))

    assert result["ok"], result["errors"]
    saved = load_config()
    assert saved["BatchGiB"] == 4.0
    assert saved["ReserveGiB"] == 3.25
    assert saved["KeepAwake"] is False
    assert saved["RequireUnlocked"] is False
    assert saved["RemoteRoot"] == "/custom/photos"


def test_vinted_gate_url_wird_geprueft_und_token_bleibt(tmp_path, monkeypatch):
    monkeypatch.setenv("PPU_STATE_DIR", str(tmp_path / "state"))
    bad = apply_setup(_values(tmp_path, VintedGateUrl="ftp://192.168.178.162:8090"))
    assert not bad["ok"]
    assert any("VintedGateUrl" in e for e in bad["errors"])

    ok = apply_setup(_values(tmp_path, VintedGateUrl="http://192.168.178.162:9090/",
                             VintedGateToken="geheim", VintedRoot=str(tmp_path / "vinted")))
    assert ok["ok"], ok["errors"]
    cfg = load_config()
    assert cfg["VintedGateUrl"] == "http://192.168.178.162:9090/"
    assert cfg["VintedGateToken"] == "geheim"
    assert cfg["VintedRoot"] == str(tmp_path / "vinted")

    # Leeres Token-Feld behaelt das gespeicherte Token, solange die URL bleibt.
    again = apply_setup(_values(tmp_path, VintedGateUrl="http://192.168.178.162:9090/"))
    assert again["ok"], again["errors"]
    assert load_config()["VintedGateToken"] == "geheim"

    # URL leeren schaltet das Gate ab und entfernt das Token.
    off = apply_setup(_values(tmp_path))
    assert off["ok"], off["errors"]
    assert load_config()["VintedGateUrl"] == ""
    assert load_config()["VintedGateToken"] == ""
