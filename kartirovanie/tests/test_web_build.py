"""Сайт, шаг 2: сборка Отчёта, Протокола и лога отклонений из базы сайта.
Аптека, адрес и логгеры вымышленные."""
import re
from datetime import datetime, timedelta

import docx
import pytest

from kartirovanie.docxutil import norm_text
from kartirovanie.web import build, db, uploads

ROOT = build.PROJECT
TEMPLATES = ROOT / "шаблоны"
REPORT, PROTOCOL, DEVIATIONS = build.doc_names("теплое")
INSTALLED = datetime(2026, 11, 20, 10, 0)
OFF = INSTALLED + timedelta(days=2, hours=1)     # 22.11 11:00 — выключить по плану
ON = OFF + timedelta(minutes=90)                 # 22.11 12:30 — включить


def fridge_temps(rise_per_hour, drop_per_10min):
    """Замеры каждые 10 минут 3 суток: ровно +5,0, во время отключения растёт, после включения падает."""
    out = []
    for i in range(3 * 24 * 6):
        ts = INSTALLED + timedelta(minutes=10 * i)
        if OFF <= ts < ON:
            t = 5.0 + (ts - OFF).total_seconds() / 3600 * rise_per_hour
        elif ts >= ON:
            peak = 5.0 + 1.5 * rise_per_hour
            t = max(5.0, peak - (ts - ON).total_seconds() / 600 * drop_per_10min)
        else:
            t = 5.0
        out.append(round(t, 1))
    return out


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture
def pharmacy(conn, tmp_path, make_logger):
    """«Ромашка»: торговый зал (А1 — есть файл, А2 — нет файла) и холодильник №1 в зале (полки 1 и 5)."""
    files = tmp_path / "files"
    vid = db.create_visit(conn, when=INSTALLED)
    for k, v in {"name": "ИП «Ромашка»", "address": "г. Город, ул. Примерная, 1",
                 "representative": "Заведующей аптекой Ивановой И.И."}.items():
        db.update(conn, "visit", vid, k, v)
    rid = db.add_room(conn, vid)
    db.update(conn, "room", rid, "name", "Торговый зал")
    db.update(conn, "room", rid, "ac_model", "MIDEA")
    db.update(conn, "room", rid, "ac_type", "настенный")
    for logger in ("10001", "10002"):
        pid = db.add_point(conn, rid)
        db.update(conn, "point", pid, "installed_at", INSTALLED.strftime(db.DT))
        db.update(conn, "point", pid, "logger", logger)
    fid = db.add_fridge(conn, vid)
    for k, v in {"mode": "2-8", "room_id": str(rid), "shelves_count": "5", "model": "ATLANT",
                 "test_off": OFF.strftime(db.DT), "test_on": ON.strftime(db.DT)}.items():
        db.update(conn, "fridge", fid, k, v)
    for logger in ("10003", "10004"):
        sid = db.add_shelf(conn, fid)
        db.update(conn, "shelf", sid, "installed_at", INSTALLED.strftime(db.DT))
        db.update(conn, "shelf", sid, "logger", logger)
    n = 3 * 24 * 2 + 1
    paths = [
        make_logger("10001", INSTALLED - timedelta(minutes=10), 30, [21.0] * n, hum=[50.0] * n),
        # 10003: выходит за +8 через час после отключения, возвращается через 20 минут после включения
        make_logger("10003", INSTALLED, 10, fridge_temps(3.5, 1.2)),
        # 10004: за всё время теста остаётся в норме
        make_logger("10004", INSTALLED, 10, fridge_temps(1.5, 1.0)),
    ]
    for p in paths:
        uploads.save_upload(conn, files, p.name, p.read_bytes(), "b1")
    return {"visit": vid, "fridge": fid, "files": files}


def run_build(conn, pharmacy, tmp_path):
    return build.build_visit(conn, pharmacy["visit"], pharmacy["files"], TEMPLATES, tmp_path / "out")


def days_and_rooms(path):
    """{(сутки, помещение)} по таблицам результатов отчёта."""
    out, day = set(), None
    for t in docx.Document(str(path)).tables:
        for r in t.rows:
            cs = []
            for c in r.cells:
                if not cs or c._tc is not cs[-1]._tc:
                    cs.append(c)
            txt = norm_text(cs[0].text)
            if len(cs) == 1:
                m = re.match(r"(\d+)сутки", txt)
                if m:
                    day = int(m.group(1))
                elif txt and day:
                    out.add((day, txt))
    return out


def test_ru_duration():
    assert build.ru_duration(90) == "1 часа 30 минут"
    assert build.ru_duration(60) == "1 часа"
    assert build.ru_duration(30) == "30 минут"
    assert build.ru_duration(121) == "2 часов 1 минуты"
    assert build.ru_duration(0) == "0 минут"


def test_builds_three_documents(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    assert res.problems == []
    for name in (REPORT, PROTOCOL, DEVIATIONS):
        assert (res.folder / name).exists(), name


def test_fridge_points_are_named_after_room_points(conn, pharmacy, tmp_path):
    """Нумерация точек холодильника продолжает точки помещения, где он стоит: А3-п1, А4-п5.
    У точек помещения в имени высота (по умолчанию 1,6 м), как в отчётах: «А1 1,6»."""
    res = run_build(conn, pharmacy, tmp_path)
    names = [(po.room.name, po.point.name) for po in res.proc.points]
    assert names == [("Торговый зал", "А1 1,6"), ("Торговый зал", "А2 1,6"),
                     ("Холодильник №1", "А3-п1"), ("Холодильник №1", "А4-п5")]


def test_rooms_and_fridges_three_days(conn, pharmacy, tmp_path):
    """Холодильник пишется 3 суток, как помещение; тест на отключение — внутри этих суток."""
    res = run_build(conn, pharmacy, tmp_path)
    by_name = {po.point.name: po for po in res.proc.points}
    room, fridge = by_name["А1 1,6"].result, by_name["А3-п1"].result
    assert room.window_start == INSTALLED and room.window_end == INSTALLED + timedelta(days=3)
    assert fridge.window_start == INSTALLED and fridge.window_end == INSTALLED + timedelta(days=3)
    seen = days_and_rooms(res.folder / REPORT)
    assert (3, "торговыйзал") in seen and (3, "холодильник№1") in seen


def test_off_test_excursion_is_not_a_deviation(conn, pharmacy, tmp_path):
    """Выход за норму, начавшийся во время отключения, — это сам тест: в отчёт идут время сохранения
    и нагнетания, а в раздел «Отклонения» он не попадает (в отклонения.xlsx — строкой «Тест на отключение»)."""
    res = run_build(conn, pharmacy, tmp_path)
    assert not [d for d in res.proc.deviations if d.in_report]
    test = [d for d in res.proc.deviations if d.kind == "Тест на отключение"]
    assert [d.logger for d in test] == ["10003"] and OFF <= test[0].start < ON


def test_excursion_outside_off_test_stays_in_report(conn, pharmacy, tmp_path, make_logger):
    temps = fridge_temps(3.5, 1.2)
    temps[10] = 9.5                                   # 20.11 11:40 — до отключения
    p = make_logger("10003", INSTALLED, 10, temps, name="10003 б.xls")
    f = uploads.save_upload(conn, pharmacy["files"], p.name, p.read_bytes(), "b2")
    sid = conn.execute("SELECT id FROM shelves WHERE logger='10003'").fetchone()[0]
    uploads.assign(conn, f["id"], "shelf", sid)
    res = run_build(conn, pharmacy, tmp_path)
    exc = [d for d in res.proc.deviations if d.in_report]
    assert [(d.logger, d.start) for d in exc] == [("10003", INSTALLED + timedelta(minutes=100))]


def test_off_test_times_from_logger_data(conn, pharmacy, tmp_path):
    """Как у коллег (хуже из полок): сохранение — до последнего замера в норме, нагнетание — до последнего
    замера вне нормы после «Включить»."""
    res = run_build(conn, pharmacy, tmp_path)
    fr = next(r for r in res.proc.visit.rooms if r.is_fridge)
    assert (fr.hold_time, fr.recovery_time) == ("50 минут", "10 минут")
    text = "\n".join(p.text for p in docx.Document(str(res.folder / REPORT)).paragraphs)
    assert "оборудования - в течение 50 минут. Время нагнетания" in text
    assert "оборудования - в течение 10 минут (Приложение В)" in text


def test_off_test_without_plan_is_na(conn, pharmacy, tmp_path):
    db.update(conn, "fridge", pharmacy["fridge"], "test_on", "")
    res = run_build(conn, pharmacy, tmp_path)
    fr = next(r for r in res.proc.visit.rooms if r.is_fridge)
    assert fr.hold_time == "" and fr.recovery_time == ""
    assert any("время теста на отключение" in w for w in res.warnings)


def test_point_without_file_is_na_and_warned(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    assert any(d.kind == "Нет файла" and d.point == "А2 1,6" for d in res.proc.deviations)
    assert any("А2" in w and "нет файла" in w for w in res.warnings)


def test_fridge_without_mode_blocks_build(conn, pharmacy, tmp_path):
    db.update(conn, "fridge", pharmacy["fridge"], "mode", "")
    res = run_build(conn, pharmacy, tmp_path)
    assert res.problems == ["Холодильник №1: не выбран режим по приказу (2–8 или 8–15)."]
    assert not (res.folder / REPORT).exists()


def test_report_header_from_visit(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    d = docx.Document(str(res.folder / PROTOCOL))
    text = "\n".join(p.text for p in d.paragraphs)
    assert "ИП «Ромашка» расположена по адресу: г. Город, ул. Примерная, 1." in text
    assert "Кондиционер MIDEA (настенный)" in text
    assert "Холодильник №1 ATLANT" in text
    devices = [r.cells[1].text for r in d.tables[2].rows[1:] if len({id(c._tc) for c in r.cells}) > 1]
    assert devices and set(devices) == {"Логгер100"}, devices      # без «Логгер100Логгер100Логгер100»


# ---------- понятные причины «н/д» ----------

def test_install_time_outside_file_period_is_explained(conn, pharmacy, tmp_path):
    """Время установки позже конца файла: пишем, в каком периоде файл, а не «нет файла»."""
    p = db.get_visit(conn, pharmacy["visit"])["rooms"][0]["points"][0]
    db.update(conn, "point", p["id"], "installed_at", (INSTALLED + timedelta(days=30)).strftime(db.DT))
    # файл прикреплён вручную, а дату не поправили
    conn.execute("UPDATE points SET file_id=(SELECT id FROM files WHERE logger='10001') WHERE id=?", (p["id"],))
    res = run_build(conn, pharmacy, tmp_path)
    w = next(w for w in res.warnings if w.startswith("Торговый зал, А1"))
    assert "время установки 20.12.2026 10:00 вне периода файла" in w, w
    assert "(20.11.2026 09:50 – 23.11.2026 09:50)" in w, w
    assert "нет файла" not in w


def test_off_test_window_outside_files_is_explained(conn, pharmacy, tmp_path):
    for k, d in (("test_off", OFF), ("test_on", ON)):
        db.update(conn, "fridge", pharmacy["fridge"], k, (d + timedelta(days=30)).strftime(db.DT))
    res = run_build(conn, pharmacy, tmp_path)
    w = next(w for w in res.warnings if w.startswith("Холодильник №1:"))
    assert "окно теста на отключение 22.12.2026 11:00 – 22.12.2026 12:30 не попадает в период файлов" in w, w
    assert "20.11.2026 10:00 – 23.11.2026 09:50" in w, w


def test_off_test_not_back_to_norm_points_to_mode(conn, pharmacy, tmp_path):
    """Холодильник +5 °C, а режим выбран 8–15: в норму не возвращается — подсказываем проверить режим."""
    db.update(conn, "fridge", pharmacy["fridge"], "mode", "8-15")
    res = run_build(conn, pharmacy, tmp_path)
    w = next(w for w in res.warnings if w.startswith("Холодильник №1:"))
    assert "не вернулась в норму +8…+15 °C" in w and "10004" in w, w
    assert "проверьте режим" in w, w
    assert "нет замеров" not in w
