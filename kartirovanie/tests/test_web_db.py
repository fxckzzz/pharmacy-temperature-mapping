"""Сайт, шаг 1: база выездов (аптека → помещения → точки, холодильники → полки).
Все названия и номера логгеров вымышленные."""
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.web import db
from kartirovanie.web.db import ValidationError

DAY = datetime(2026, 11, 25, 9, 30)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture
def clock(monkeypatch):
    """Подменяемые «часы» сайта."""
    t = {"now": DAY}
    monkeypatch.setattr(db, "now", lambda: t["now"])
    return t


def test_new_visit_is_empty_and_dated(conn):
    vid = db.create_visit(conn, when=DAY)
    v = db.get_visit(conn, vid)
    assert v["started_at"] == "2026-11-25T09:30"
    assert v["name"] == "" and v["rooms"] == [] and v["fridges"] == []


def test_today_lists_only_that_day_in_time_order(conn):
    late = db.create_visit(conn, when=datetime(2026, 11, 25, 15, 0))
    early = db.create_visit(conn, when=datetime(2026, 11, 25, 8, 0))
    db.create_visit(conn, when=datetime(2026, 11, 24, 12, 0))
    assert [v["id"] for v in db.list_visits(conn, date(2026, 11, 25))] == [early, late]


def test_point_codes_go_A1_A2_A3_per_room(conn):
    vid = db.create_visit(conn, when=DAY)
    r1, r2 = db.add_room(conn, vid), db.add_room(conn, vid)
    codes = [db.get_point(conn, db.add_point(conn, r1))["code"] for _ in range(3)]
    assert codes == ["А1", "А2", "А3"]
    assert db.get_point(conn, db.add_point(conn, r2))["code"] == "А1"
    # код можно поправить руками (в т.ч. латиницей) — следующий идёт после наибольшего
    p = db.add_point(conn, r2)
    db.update(conn, "point", p, "code", "A7")
    assert db.get_point(conn, db.add_point(conn, r2))["code"] == "А8"


def test_logger_number_sets_install_time_once(conn, clock):
    vid = db.create_visit(conn, when=DAY)
    p = db.add_point(conn, db.add_room(conn, vid))
    clock["now"] = datetime(2026, 11, 25, 10, 5)
    res = db.update(conn, "point", p, "logger", " 10 001 ")
    assert res["value"] == "10001"
    assert res["set"] == {"installed_at": "2026-11-25T10:05"}
    # исправление опечатки в номере не сдвигает время установки
    clock["now"] = datetime(2026, 11, 25, 11, 0)
    res = db.update(conn, "point", p, "logger", "10002")
    assert res["set"] == {} and db.get_point(conn, p)["installed_at"] == "2026-11-25T10:05"
    # время можно поправить вручную
    db.update(conn, "point", p, "installed_at", "2026-11-25T09:50")
    assert db.get_point(conn, p)["installed_at"] == "2026-11-25T09:50"


def test_logger_validation(conn):
    vid = db.create_visit(conn, when=DAY)
    p = db.add_point(conn, db.add_room(conn, vid))
    with pytest.raises(ValidationError):
        db.update(conn, "point", p, "logger", "12a45")
    res = db.update(conn, "point", p, "logger", "1234")
    assert res["value"] == "1234" and any("5 цифр" in w for w in res["warnings"])


def test_same_logger_same_day_warns_with_place(conn):
    a = db.create_visit(conn, when=datetime(2026, 11, 25, 9, 0))
    db.update(conn, "visit", a, "name", "Аптека Пример")
    room = db.add_room(conn, a)
    db.update(conn, "room", room, "name", "Торговый зал")
    db.update(conn, "point", db.add_point(conn, room), "logger", "10001")

    b = db.create_visit(conn, when=datetime(2026, 11, 25, 14, 0))
    shelf = db.add_shelf(conn, db.add_fridge(conn, b))
    res = db.update(conn, "shelf", shelf, "logger", "10001")
    assert len(res["warnings"]) == 1
    w = res["warnings"][0]
    assert "10001" in w and "Аптека Пример" in w and "Торговый зал" in w and "А1" in w

    # другой день — тот же логгер можно ставить без предупреждения
    c = db.create_visit(conn, when=datetime(2026, 11, 26, 9, 0))
    p = db.add_point(conn, db.add_room(conn, c))
    assert db.update(conn, "point", p, "logger", "10001")["warnings"] == []
    # предупреждение видно и при открытии страницы аптеки
    v = db.get_visit(conn, b)
    assert v["fridges"][0]["shelves"][0]["warnings"]


def test_temperature_parsing(conn):
    vid = db.create_visit(conn, when=DAY)
    r = db.add_room(conn, vid)
    assert db.update(conn, "room", r, "t_install", "+20°C")["value"] == "20"
    assert db.update(conn, "room", r, "t_install", "20,5")["value"] == "20,5"
    assert db.update(conn, "room", r, "t_install", "")["value"] == ""
    f = db.add_fridge(conn, vid)
    # термометр не работает → поле пустое, текст не принимаем
    with pytest.raises(ValidationError, match="пуст"):
        db.update(conn, "fridge", f, "t_thermometer", "не работает")
    assert db.update(conn, "fridge", f, "t_thermometer", "+5")["value"] == "5"


def test_toggles_and_choices(conn):
    vid = db.create_visit(conn, when=DAY)
    r = db.add_room(conn, vid)
    db.update(conn, "room", r, "windows", "+")
    db.update(conn, "room", r, "ventilation", "-")
    db.update(conn, "room", r, "ac_type", "настенный")
    room = db.get_visit(conn, vid)["rooms"][0]
    assert (room["windows"], room["heating"], room["ventilation"], room["ac_type"]) == (1, None, 0, "настенный")
    with pytest.raises(ValidationError):
        db.update(conn, "room", r, "ac_type", "потолочный")
    f = db.add_fridge(conn, vid)
    db.update(conn, "fridge", f, "mode", "8-15")
    with pytest.raises(ValidationError):
        db.update(conn, "fridge", f, "mode", "2-9")
    with pytest.raises(ValidationError):
        db.update(conn, "visit", vid, "id", "5")  # служебные поля не меняются


def test_fridge_numbers_and_default_shelves(conn):
    vid = db.create_visit(conn, when=DAY)
    f1, f2 = db.add_fridge(conn, vid), db.add_fridge(conn, vid)
    fr = db.get_visit(conn, vid)["fridges"]
    assert [x["number"] for x in fr] == [1, 2]
    db.update(conn, "fridge", f1, "shelves_count", "5")
    shelves = [db.get_shelf(conn, db.add_shelf(conn, f1))["shelf"] for _ in range(3)]
    assert shelves == [1, 5, None]  # обычно первая и последняя полка, дальше — вручную


def test_fridge_room_and_test_window(conn):
    vid = db.create_visit(conn, when=DAY)
    other = db.add_room(conn, db.create_visit(conn, when=DAY))
    room = db.add_room(conn, vid)
    f = db.add_fridge(conn, vid)
    db.update(conn, "fridge", f, "room_id", str(room))
    with pytest.raises(ValidationError):
        db.update(conn, "fridge", f, "room_id", str(other))
    db.update(conn, "fridge", f, "test_off", "2026-11-26T10:00")
    db.update(conn, "fridge", f, "test_on", "2026-11-26T11:30")
    with pytest.raises(ValidationError):
        db.update(conn, "fridge", f, "test_on", "завтра")
    fr = db.get_visit(conn, vid)["fridges"][0]
    assert (fr["room_id"], fr["test_off"], fr["test_on"]) == (room, "2026-11-26T10:00", "2026-11-26T11:30")


def test_deletes(conn):
    vid = db.create_visit(conn, when=DAY)
    room = db.add_room(conn, vid)
    db.add_point(conn, room)
    f = db.add_fridge(conn, vid)
    db.update(conn, "fridge", f, "room_id", str(room))
    db.add_shelf(conn, f)
    db.delete(conn, "room", room)
    v = db.get_visit(conn, vid)
    assert v["rooms"] == [] and v["fridges"][0]["room_id"] is None
    db.delete(conn, "visit", vid)
    assert db.get_visit(conn, vid) is None
    for t in ("rooms", "points", "fridges", "shelves"):
        assert conn.execute(f"select count(*) from {t}").fetchone()[0] == 0
