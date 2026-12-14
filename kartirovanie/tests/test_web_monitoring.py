"""Сайт, шаг 3: мониторинг (Приложение В), режим «на холодное», высота и поправка точки.
Аптека и логгеры вымышленные; форма файлов мониторинга — как в готовых комплектах заказчика."""
from datetime import datetime, time, timedelta
from decimal import Decimal

import re
from pathlib import Path

import docx
import openpyxl
import pytest

from kartirovanie.calc import xround
from kartirovanie.web import build, db, uploads
from test_web_build import INSTALLED, ON, TEMPLATES, conn, fridge_temps, pharmacy, run_build  # noqa: F401

MON = "мониторинг"
DASH = "-" * 94


def sheet(path):
    return openpyxl.load_workbook(path).active


def col(ws, c, rows):
    return [ws.cell(r, c).value for r in rows]


def point_id(conn, visit_id, code):
    return conn.execute("SELECT p.id FROM points p JOIN rooms r ON p.room_id=r.id "
                        "WHERE r.visit_id=? AND p.code=?", (visit_id, code)).fetchone()[0]


def block_means(ws, column="D", first=11, size=48, blocks=3):
    """Средние по суткам, как их посчитает Excel по формулам AVERAGE в файле."""
    out = []
    for k in range(blocks):
        a = first + k * (size + 1)
        avg = ws[f"A{a + size}"].value, ws[f"{column}{a + size}"].value
        assert avg == ("среднее:", f"=AVERAGE({column}{a}:{column}{a + size - 1})"), avg
        vals = [Decimal(str(ws[f"{column}{r}"].value)) for r in range(a, a + size)]
        out.append(xround(sum(vals) / len(vals)))
    return out


# ---------- раскладка комплекта ----------

def test_package_like_etalon(conn, pharmacy, tmp_path):
    """Отчёт и Протокол названы как шаблоны, мониторинг — по папкам помещений, исходники — в «логгеры»."""
    res = run_build(conn, pharmacy, tmp_path)
    for name in ("отчет тестирования на теплое.docx", "Протокол тестирования на теплое.docx", "отклонения.xlsx"):
        assert (res.folder / name).exists(), name
    mon = res.folder / MON
    files = sorted(p.relative_to(mon).as_posix() for p in mon.rglob("*.xlsx"))
    # холодильник стоит в торговом зале — его файлы в папке зала; у А2 нет файла — нет и мониторинга
    assert files == ["торговый зал/А1 1,6 10001.xlsx", "торговый зал/А3-п1 10003.xlsx",
                     "торговый зал/А4-п5 10004.xlsx"]
    assert sorted(p.name for p in (mon / "логгеры").iterdir()) == ["10001.xls", "10003.xls", "10004.xls"]


def test_room_file_like_etalon(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    ws = sheet(res.folder / MON / "торговый зал" / "А1 1,6 10001.xlsx")
    assert ws.title == "10001"
    assert col(ws, 1, range(1, 10)) == [
        ">>Имя логгера:00000000000010001",
        ">>НАЧАЛО:20-11-2026 10:20:00   КОНЕЦ:23-11-2026 09:50:00",
        ">>Количество точек регистрации: 144",
        ">>Период регистрации: 30 минут",
        ">>Единицы измерения температуры:°C",
        ">>Единица измерения отн.влажности: %",
        ">>Наименование тестируемого помещения: торговый зал",
        ">>Точка: А1 1,6",
        DASH]
    assert ws["F1"].value == "Приложение В"          # первый файл приложения
    assert col(ws, 1, [10])[0].strip() == "No." and ws["D10"].value == "ТЕМП." and ws["E10"].value == "ОТН. ВЛАЖ."
    assert [ws["A11"].value, ws["B11"].value, ws["C11"].value, ws["D11"].value, ws["E11"].value] == \
        [1, datetime(2026, 11, 20), time(10, 20), 21.0, 50.0]
    assert ws["B11"].number_format == "mm-dd-yy" and ws["C11"].number_format == "h:mm:ss"
    assert ws["D11"].number_format == "0.0"
    # сутки по 48 замеров, после каждых — «среднее:» (строки 59, 108, 157), как в эталоне
    assert [ws[f"A{r}"].value for r in (59, 108, 157)] == ["среднее:"] * 3
    assert ws["E108"].value == "=AVERAGE(E60:E107)" and ws["A59"].font.b
    assert ws["A156"].value == 144 and ws["A158"].value is None
    assert ws["H10"].value is None                    # без поправки колонок H–I нет


def test_fridge_file_like_etalon(conn, pharmacy, tmp_path):
    """Холодильник: 3 суток по 10 минут (вместе с тестом на отключение), шапка «Холодильник №N от … до …»."""
    res = run_build(conn, pharmacy, tmp_path)
    ws = sheet(res.folder / MON / "торговый зал" / "А3-п1 10003.xlsx")
    assert col(ws, 1, range(1, 10)) == [
        ">>Имя логгера:00000000000010003",
        ">>НАЧАЛО:20-11-2026 10:00:00   КОНЕЦ:23-11-2026 09:50:00",
        ">>Количество точек регистрации: 432",
        ">>Период регистрации: 10 минут",
        ">>Единица измерения температуры:°C",
        ">>Холодильник №1  от +2°C до +8°C",
        ">> Точка: А3-п1",
        None,
        DASH]
    assert ws["F1"].value is None and ws["E10"].value is None
    assert [ws[f"D{r}"].value for r in (155, 300, 445)] == \
        ["=AVERAGE(D11:D154)", "=AVERAGE(D156:D299)", "=AVERAGE(D301:D444)"]
    assert ws["A444"].value == 432


def test_fridge_file_is_three_days_even_if_switched_on_late(conn, pharmacy, tmp_path, make_logger):
    """Холодильник, как и помещение, — ровно 3 суток от установки; «выход на норму» после них не показываем."""
    on = INSTALLED + timedelta(days=3, hours=2)
    db.update(conn, "fridge", pharmacy["fridge"], "test_off", (on - timedelta(hours=1)).strftime(db.DT))
    db.update(conn, "fridge", pharmacy["fridge"], "test_on", on.strftime(db.DT))
    p = make_logger("10003", INSTALLED, 10, [5.0] * (4 * 24 * 6), name="10003 длинный.xls")
    uploads.save_upload(conn, pharmacy["files"], p.name, p.read_bytes(), "b2")
    res = run_build(conn, pharmacy, tmp_path)
    ws = sheet(res.folder / MON / "торговый зал" / "А3-п1 10003.xlsx")
    assert ws["A3"].value == ">>Количество точек регистрации: 432"
    assert ws["A2"].value.endswith("КОНЕЦ:23-11-2026 09:50:00")
    assert ws["A444"].value == 432 and ws["A445"].value == "среднее:" and ws["A446"].value is None


def test_monitoring_means_match_report(conn, pharmacy, tmp_path, make_logger):
    """Среднее за сутки в файле мониторинга (формула Excel) равно цифре в отчёте."""
    n = 3 * 24 * 2
    temps = [round(18 + (i * 7 % 23) / 10, 1) for i in range(n)]
    hum = [round(40 + (i * 5 % 31) / 10, 1) for i in range(n)]
    p = make_logger("10002", INSTALLED, 30, temps, hum=hum)
    uploads.save_upload(conn, pharmacy["files"], p.name, p.read_bytes(), "b2")
    res = run_build(conn, pharmacy, tmp_path)
    po = next(po for po in res.proc.points if po.point.logger == "10002")
    ws = sheet(res.folder / MON / "торговый зал" / "А2 1,6 10002.xlsx")
    assert block_means(ws, "D") == [res.proc.day_value(po, d, "t_mean") for d in range(3)]
    assert block_means(ws, "E") == [res.proc.day_value(po, d, "h_mean") for d in range(3)]


def test_journal_lists_monitoring(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    assert any("мониторинг/торговый зал/А1 1,6 10001.xlsx: 144 замера" in j for j in res.proc.journal)


# ---------- высота точки ----------

def test_new_point_gets_height_1_6(conn, pharmacy):
    vid = pharmacy["visit"]
    v = db.get_visit(conn, vid)
    assert [p["height"] for p in v["rooms"][0]["points"]] == [1.6, 1.6]
    assert db.update(conn, "point", point_id(conn, vid, "А1"), "height", "2")["value"] == "2"
    with pytest.raises(db.ValidationError):
        db.update(conn, "point", point_id(conn, vid, "А1"), "height", "высоко")


def test_height_goes_to_point_name(conn, pharmacy, tmp_path):
    vid = pharmacy["visit"]
    db.update(conn, "point", point_id(conn, vid, "А1"), "height", "2")
    db.update(conn, "point", point_id(conn, vid, "А2"), "height", "")
    res = run_build(conn, pharmacy, tmp_path)
    assert [po.point.name for po in res.proc.points][:2] == ["А1 2,0", "А2"]
    assert (res.folder / MON / "торговый зал" / "А1 2,0 10001.xlsx").exists()


def test_no_correction_fields(conn, pharmacy):
    """Поправки «исходное ± X» сотрудницам не нужны: полей нет, в Приложении В нет формул кроме AVERAGE."""
    pid = point_id(conn, pharmacy["visit"], "А1")
    with pytest.raises(Exception):
        db.update(conn, "point", pid, "t_corr", "-0,4")


# ---------- режим «на холодное» ----------

def test_season_field(conn, pharmacy):
    vid = pharmacy["visit"]
    assert db.get_visit(conn, vid)["season"] == "теплое"
    assert db.update(conn, "visit", vid, "season", "холодное")["value"] == "холодное"
    with pytest.raises(db.ValidationError):
        db.update(conn, "visit", vid, "season", "лето")


def test_cold_mode_rooms_only(conn, pharmacy, tmp_path):
    """На холодное: только помещения, свои шаблоны; холодильники — только строкой оборудования в протоколе."""
    vid = pharmacy["visit"]
    db.update(conn, "visit", vid, "season", "холодное")
    db.update(conn, "fridge", pharmacy["fridge"], "mode", "")     # в холодном режим не нужен
    res = run_build(conn, pharmacy, tmp_path)
    assert res.problems == []
    rep = res.folder / "отчет тестирования на холодное.docx"
    prot = res.folder / "Протокол тестирования на холодное.docx"
    assert rep.exists() and prot.exists()
    assert not (res.folder / "отчет тестирования на теплое.docx").exists()
    assert [r.name for r in res.proc.visit.rooms] == ["Торговый зал"]
    files = sorted(p.relative_to(res.folder / MON).as_posix() for p in (res.folder / MON).rglob("*.xlsx"))
    assert files == ["торговый зал/А1 1,6 10001.xlsx"]
    text = "\n".join(p.text for p in docx.Document(str(rep)).paragraphs)
    assert "на холодное время года" in text
    assert "в холодный период аптечной организации ИП «Ромашка» – тестирование" in text
    assert "Время сохранения" not in text
    tables = "\n".join(c.text for t in docx.Document(str(rep)).tables for r in t.rows for c in r.cells)
    assert "Холодильник" not in tables
    ptext = "\n".join(p.text for p in docx.Document(str(prot)).paragraphs)
    assert "Холодильник №1 ATLANT" in ptext
    assert "в том числе и холодильники" not in ptext
    assert "Тепловая завеса" not in ptext and "Примерова" not in ptext   # строки шаблона не остаются


# В шаблонах из git только выдуманные реквизиты. Проверка «от обратного»: любая организация,
# город и ФИО по инициалам должны быть из этого списка, тогда настоящее имя не пройдёт незамеченным.
ALLOWED_ORGS = {"Примерова", "Примерова А.А.", "Компания"}
ALLOWED_CITIES = {"Город"}
CITY = r"(?<!\d)(?<!\d\s)\bг\.[ \t]*([А-ЯЁ][а-яё-]+)"   # «г. Город», но не «2025 г. Окончание»
ALLOWED_SURNAMES = {"Иванова", "Петрова", "Примерова", "Примеровой"}
# Свои стоп-слова (настоящие имена клиентов) можно держать только у себя: data/ в git не попадает.
STOP_WORDS = Path(__file__).resolve().parents[1] / "data" / "стоп_слова.txt"


def template_text(path):
    d = docx.Document(str(path))
    parts = [p.text for p in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells]
    for s in d.sections:
        parts += [p.text for p in s.header.paragraphs + s.footer.paragraphs]
    return "\n".join(parts)


@pytest.mark.parametrize("path", sorted(Path(TEMPLATES).glob("*.docx")), ids=lambda p: p.name)
def test_templates_have_no_client_data(path):
    text = template_text(path)
    assert set(re.findall(r"(?:ИП|ТОО)\s*«([^»]+)»", text)) <= ALLOWED_ORGS
    assert set(re.findall(CITY, text)) <= ALLOWED_CITIES
    initials = re.findall(r"([А-ЯЁ][а-яё]+)\s+[А-ЯЁ]\.\s?[А-ЯЁ]\.|[А-ЯЁ]\.\s?[А-ЯЁ]\.\s?([А-ЯЁ][а-яё]+)", text)
    assert {a or b for a, b in initials} <= ALLOWED_SURNAMES
    if STOP_WORDS.exists():
        low = text.lower()
        for word in filter(None, (w.strip().lower() for w in STOP_WORDS.read_text(encoding="utf-8").splitlines())):
            assert word not in low, (path.name, "стоп-слово из data/стоп_слова.txt")


def test_template_check_catches_real_names(tmp_path):
    """Проверка выше ловит реквизиты, которых нет в списке выдуманных."""
    d = docx.Document()
    d.add_paragraph("Заказчик: ИП «Настоящая Б.Б.», г. Нурград, ответственный Сидоров В.В.")
    d.save(tmp_path / "x.docx")
    text = template_text(tmp_path / "x.docx")
    assert not set(re.findall(r"(?:ИП|ТОО)\s*«([^»]+)»", text)) <= ALLOWED_ORGS
    assert not set(re.findall(CITY, text)) <= ALLOWED_CITIES


def test_missing_cold_template_is_explained(conn, pharmacy, tmp_path):
    db.update(conn, "visit", pharmacy["visit"], "season", "холодное")
    res = build.build_visit(conn, pharmacy["visit"], pharmacy["files"], tmp_path, tmp_path / "out")
    assert any("отчет тестирования на холодное.docx" in p for p in res.problems)


# ---------- готовый файл мониторинга вместо выгрузки ----------

def test_monitoring_file_upload_explained(conn, pharmacy, tmp_path):
    """Если на «Загрузку логгеров» положить уже обработанный файл мониторинга, сайт объясняет, что нужно."""
    res = run_build(conn, pharmacy, tmp_path)
    mon = res.folder / MON / "торговый зал" / "А1 1,6 10001.xlsx"
    f = uploads.save_upload(conn, pharmacy["files"], mon.name, mon.read_bytes(), "b3")
    assert "готовый файл мониторинга" in f["error"] and "исходную выгрузку" in f["error"], f["error"]
    assert f["places"] == []
