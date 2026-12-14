"""Сайт, шаг 2: загрузка выгрузок логгеров и раскладка по аптекам и точкам.
Все названия и номера логгеров вымышленные."""
import sqlite3
from datetime import datetime, timedelta

import pytest

from kartirovanie.web import db, uploads

STEP = 30  # минут между замерами


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture
def files_dir(tmp_path):
    return tmp_path / "files"


def visit_with_point(conn, name, when, logger, room="Торговый зал"):
    vid = db.create_visit(conn, when=when)
    db.update(conn, "visit", vid, "name", name)
    rid = db.add_room(conn, vid)
    db.update(conn, "room", rid, "name", room)
    pid = db.add_point(conn, rid)
    db.update(conn, "point", pid, "installed_at", when.strftime(db.DT))
    db.update(conn, "point", pid, "logger", logger)
    return vid, pid


def visit_with_shelf(conn, name, when, logger, shelf=1):
    vid = db.create_visit(conn, when=when)
    db.update(conn, "visit", vid, "name", name)
    fid = db.add_fridge(conn, vid)
    sid = db.add_shelf(conn, fid)
    db.update(conn, "shelf", sid, "shelf", str(shelf))
    db.update(conn, "shelf", sid, "installed_at", when.strftime(db.DT))
    db.update(conn, "shelf", sid, "logger", logger)
    return vid, sid


def three_days(start):
    return [20.0 + (i % 5) * 0.1 for i in range(3 * 24 * 60 // STEP)]


def upload(conn, files_dir, path, batch="b1"):
    return uploads.save_upload(conn, files_dir, path.name, path.read_bytes(), batch)


def test_file_goes_to_point_by_logger_number_and_date(conn, files_dir, make_logger):
    when = datetime(2026, 11, 20, 10, 0)
    vid, pid = visit_with_point(conn, "Аптека «Ромашка»", when, "20001")
    f = make_logger("20001", when - timedelta(minutes=10), STEP, three_days(when))
    res = upload(conn, files_dir, f)
    assert res["error"] == "" and res["logger"] == "20001"
    assert res["places"] == ["Аптека «Ромашка» · Торговый зал · А1"]
    assert db.get_point(conn, pid)["file_id"] == res["id"]
    assert (files_dir / res["stored"]).exists()


def test_same_logger_in_two_pharmacies_on_different_days(conn, files_dir, make_logger):
    """Логгер 20001 стоял в «Ромашке» 10-го, потом в «Василёк» 20-го (в холодильнике)."""
    d1, d2 = datetime(2026, 11, 10, 9, 0), datetime(2026, 11, 20, 11, 0)
    _, pid = visit_with_point(conn, "Ромашка", d1, "20001")
    _, sid = visit_with_shelf(conn, "Василёк", d2, "20001", shelf=5)
    f1 = make_logger("20001", d1, STEP, three_days(d1), name="20001_10.xls")
    f2 = make_logger("20001", d2, STEP, three_days(d2), name="20001_20.xls")
    r1, r2 = upload(conn, files_dir, f1), upload(conn, files_dir, f2)
    assert r1["places"] == ["Ромашка · Торговый зал · А1"]
    assert r2["places"] == ["Василёк · Холодильник №1 · полка 5"]
    assert db.get_point(conn, pid)["file_id"] == r1["id"]
    assert db.get_shelf(conn, sid)["file_id"] == r2["id"]


def test_file_without_pair_is_listed_with_candidates(conn, files_dir, make_logger):
    when = datetime(2026, 11, 20, 10, 0)
    _, pid = visit_with_point(conn, "Ромашка", when, "20001")
    f = make_logger("20009", when, STEP, three_days(when))  # в тетради записан другой номер
    res = upload(conn, files_dir, f)
    assert res["places"] == []
    [u] = uploads.unmatched(conn)
    assert u["id"] == res["id"]
    labels = [c["label"] for c in u["candidates"]]
    assert any("Ромашка · Торговый зал · А1 (логгер 20001)" in s for s in labels)


def test_manual_assign_and_unassign(conn, files_dir, make_logger):
    when = datetime(2026, 11, 20, 10, 0)
    _, pid = visit_with_point(conn, "Ромашка", when, "20001")
    res = upload(conn, files_dir, make_logger("20009", when, STEP, three_days(when)))
    uploads.assign(conn, res["id"], "point", pid)
    assert db.get_point(conn, pid)["file_id"] == res["id"]
    assert uploads.unmatched(conn) == []
    uploads.unassign(conn, "point", pid)
    assert db.get_point(conn, pid)["file_id"] is None
    assert [u["id"] for u in uploads.unmatched(conn)] == [res["id"]]


def test_assign_rejects_unknown_target(conn, files_dir, make_logger):
    when = datetime(2026, 11, 20, 10, 0)
    res = upload(conn, files_dir, make_logger("20009", when, STEP, three_days(when)))
    with pytest.raises(LookupError):
        uploads.assign(conn, res["id"], "point", 12345)


def test_same_file_twice_is_one_row(conn, files_dir, make_logger):
    when = datetime(2026, 11, 20, 10, 0)
    visit_with_point(conn, "Ромашка", when, "20001")
    f = make_logger("20001", when, STEP, three_days(when))
    r1, r2 = upload(conn, files_dir, f, "b1"), upload(conn, files_dir, f, "b2")
    assert r1["id"] == r2["id"]
    assert [x["id"] for x in uploads.batch_files(conn, "b2")] == [r1["id"]]
    assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 1


def test_longer_file_replaces_shorter(conn, files_dir, make_logger):
    """Сначала выгрузили логгер посреди теста, потом полностью — берётся полный файл."""
    when = datetime(2026, 11, 20, 10, 0)
    _, pid = visit_with_point(conn, "Ромашка", when, "20001")
    short = make_logger("20001", when, STEP, three_days(when)[:48], name="short.xls")
    full = make_logger("20001", when, STEP, three_days(when), name="full.xls")
    r1 = upload(conn, files_dir, short)
    r2 = upload(conn, files_dir, full)
    assert db.get_point(conn, pid)["file_id"] == r2["id"]
    assert r2["replaced"] == ["short.xls"]
    r3 = upload(conn, files_dir, short)  # короткий ещё раз — полный остаётся
    assert db.get_point(conn, pid)["file_id"] == r2["id"] and r3["places"] == []


def test_unreadable_file_reports_error(conn, files_dir):
    res = uploads.save_upload(conn, files_dir, "фото.xls", b"not a logger file", "b1")
    assert res["error"] and res["places"] == []
    assert uploads.unmatched(conn) == []  # нечитаемый файл назначать некуда


def test_old_database_gets_file_columns(tmp_path):
    """База шага 1 (без колонки file_id) открывается и дополняется."""
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE visits(id INTEGER PRIMARY KEY, name TEXT NOT NULL DEFAULT '', started_at TEXT NOT NULL);
        CREATE TABLE rooms(id INTEGER PRIMARY KEY, visit_id INTEGER NOT NULL, name TEXT NOT NULL DEFAULT '');
        CREATE TABLE points(id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL, code TEXT NOT NULL DEFAULT '',
                            logger TEXT NOT NULL DEFAULT '', installed_at TEXT NOT NULL DEFAULT '');
        INSERT INTO visits(id, started_at) VALUES (1, '2026-11-20T10:00');
        INSERT INTO rooms(id, visit_id) VALUES (1, 1);
        INSERT INTO points(id, room_id, code, logger) VALUES (1, 1, 'А1', '20001');
    """)
    old.commit(); old.close()
    c = db.connect(path)
    cols = {r[1] for r in c.execute("PRAGMA table_info(points)")}
    assert "file_id" in cols
    assert db.get_point(c, 1)["file_id"] is None and db.get_point(c, 1)["logger"] == "20001"
    c.close()


def test_point_with_same_logger_but_wrong_date_is_explained(conn, files_dir, make_logger):
    """Точка с этим логгером есть, но время установки вне периода файла: говорим, что поправить."""
    when = datetime(2026, 11, 20, 10, 0)
    visit_with_point(conn, "Аптека «Ромашка»", when + timedelta(days=30), "20001")
    f = make_logger("20001", when - timedelta(minutes=10), STEP, three_days(when))
    res = upload(conn, files_dir, f)
    assert res["places"] == []
    assert res["hints"] == [
        "Логгер 20001 есть в «Аптека «Ромашка» · Торговый зал · А1», но время установки там "
        "20.12.2026 10:00, а файл записан с 20.11.2026 09:50 по 23.11.2026 09:20. Исправьте время "
        "установки в карточке аптеки и загрузите файл ещё раз или назначьте его вручную ниже."]


def test_no_hint_when_file_found_its_point(conn, files_dir, make_logger):
    when = datetime(2026, 11, 20, 10, 0)
    visit_with_point(conn, "Аптека «Ромашка»", when, "20001")
    res = upload(conn, files_dir, make_logger("20001", when - timedelta(minutes=10), STEP, three_days(when)))
    assert res["places"] and res["hints"] == []


def test_upload_screen_stays_fast_after_a_year_of_history(conn):
    """Год работы: ~2500 аптек, 20 тыс. файлов. Список «Без пары» не должен перебирать все точки для каждого файла."""
    import time
    vid = db.create_visit(conn, datetime(2026, 1, 10, 9, 0))
    rid = db.add_room(conn, vid)
    fids = []
    for i in range(20000):
        fids.append(conn.execute(
            "INSERT INTO files(sha256, name, stored, logger, first_at, last_at, uploaded_at) VALUES (?,?,?,?,?,?,?)",
            (f"h{i}", "f.xls", "f.xls", "40000", "2026-01-10T09:00:00", "2026-01-13T09:00:00", "2026-01-13T10:00")).lastrowid)
    conn.executemany("INSERT INTO points(room_id, code, logger, installed_at, file_id) VALUES (?, 'А1', '40000', '', ?)",
                     [(rid, f) for f in fids[:19990]])
    conn.executemany("INSERT INTO shelves(fridge_id, shelf, logger, file_id) VALUES (?, 1, '40000', ?)",
                     [(db.add_fridge(conn, vid), f) for f in fids[19990:19997]])     # 3 файла без пары
    conn.commit()
    t = time.perf_counter()
    assert len(uploads.unmatched(conn)) == 3
    assert time.perf_counter() - t < 1.0
