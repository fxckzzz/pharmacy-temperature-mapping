"""Ежедневная копия базы: копия целая и из неё восстанавливается, старые удаляются,
на главной видно, когда была последняя копия и когда её скачивали на Mac."""
import gzip
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.web import backup, db
from kartirovanie.web.app import create_app


def make_db(tmp_path, name="Аптека до копии") -> Path:
    path = tmp_path / "data" / "kartirovanie.db"
    c = db.connect(path)
    vid = db.create_visit(c)
    db.update(c, "visit", vid, "name", name)
    c.commit()
    c.close()
    (path.parent / "files").mkdir()
    (path.parent / "files" / "1.xls").write_bytes(b"logger")
    (path.parent / "schemes").mkdir()
    (path.parent / "schemes" / "1.png").write_bytes(b"png")
    return path


def names(path: Path) -> list[str]:
    c = sqlite3.connect(path)
    try:
        return [r[0] for r in c.execute("SELECT name FROM visits ORDER BY id")]
    finally:
        c.close()


def test_backup_is_whole_and_restorable(tmp_path):
    path = make_db(tmp_path)
    out = backup.make_backup(path, tmp_path / "копии", when=datetime(2026, 11, 28, 3, 0))
    assert out.name == "kartirovanie-2026-11-28_0300.db.gz"
    assert backup.check_backup(out) == {"visits": 1}
    raw = tmp_path / "restored.db"
    raw.write_bytes(gzip.decompress(out.read_bytes()))
    assert names(raw) == ["Аптека до копии"]


def test_damaged_backup_is_detected(tmp_path):
    bad = tmp_path / "kartirovanie-2026-11-28_0300.db.gz"
    bad.write_bytes(gzip.compress(b"SQLite format 3\x00" + b"\x00" * 50 + b"garbage" * 500))
    with pytest.raises(backup.BackupError):
        backup.check_backup(bad)


def test_keeps_only_newest(tmp_path):
    path = make_db(tmp_path)
    dest = tmp_path / "копии"
    for day in range(1, 21):
        backup.make_backup(path, dest, when=datetime(2026, 11, day, 3, 0), keep=14)
    left = sorted(p.name for p in dest.glob("*.db.gz"))
    assert len(left) == 14
    assert left[0] == "kartirovanie-2026-11-07_0300.db.gz" and left[-1] == "kartirovanie-2026-11-20_0300.db.gz"


def test_restore_puts_data_back_and_keeps_current(tmp_path):
    path = make_db(tmp_path)
    out = backup.make_backup(path, tmp_path / "копии", when=datetime(2026, 11, 28, 3, 0))
    c = db.connect(path)
    db.update(c, "visit", 1, "name", "Испорчено после копии")
    c.commit()
    c.close()
    kept = backup.restore(out, path)
    assert names(path) == ["Аптека до копии"]
    assert names(kept) == ["Испорчено после копии"]            # текущая база не стёрта, а отложена


def test_status_shown_on_home_page(tmp_path):
    path = make_db(tmp_path)
    with TestClient(create_app(path)) as c:
        assert "Копия базы" not in c.get("/").text              # на своём Mac копий нет — строки нет
    backup.run_backup(path, tmp_path / "копии", when=datetime(2026, 11, 28, 3, 0))
    with TestClient(create_app(path)) as c:
        t = c.get("/").text
        assert "Копия базы: 28.11 03:00 ✓" in t and "на Mac ещё не скачивали" in t
    (path.parent / backup.LAST_PULL).write_text("2026-11-28T09:15+05:00\n")   # deploy/vps.sh pull
    with TestClient(create_app(path)) as c:
        assert "на Mac скачана 28.11" in c.get("/").text


def test_failed_backup_is_visible(tmp_path, monkeypatch):
    path = make_db(tmp_path)

    def broken(gz):
        raise backup.BackupError("копия битая")

    monkeypatch.setattr(backup, "check_backup", broken)
    with pytest.raises(backup.BackupError):
        backup.run_backup(path, tmp_path / "копии", when=datetime(2026, 11, 28, 3, 0))
    assert not list((tmp_path / "копии").glob("*.db.gz"))       # битая копия не выдаётся за готовую
    monkeypatch.undo()
    with TestClient(create_app(path)) as c:
        assert "НЕ получилась" in c.get("/").text


def test_status_on_mac_says_where_copies_are(tmp_path, monkeypatch):
    # сайт работает на самом Mac (deploy/mac_site.sh): «скачать на Mac» не нужно — копии уже тут
    monkeypatch.setenv("KART_ON_MAC", "1")
    path = make_db(tmp_path)
    backup.run_backup(path, tmp_path / "копии", when=datetime(2026, 11, 28, 3, 0))
    line = backup.status_line(path)
    assert line.startswith("Копия базы: 28.11 03:00 ✓") and "на этом Mac" in line and "скачивали" not in line
