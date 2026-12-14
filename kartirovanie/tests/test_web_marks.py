"""Пункт 1: выходы за норму помечаются, цифры логгера не меняются.
Мониторинг — красная подсветка (условное форматирование Excel), жёлтые строки суток и теста;
отчёт Word — красные цифры, текст как в образце (причину и действие пишет оператор сам);
сайт — красный список «Проверить перед отправкой».
Аптека и логгеры вымышленные."""
from datetime import datetime, timedelta

import docx
import openpyxl
from docx.oxml.ns import qn

from kartirovanie.web import build, db, uploads
from test_web_build import INSTALLED, OFF, ON, REPORT, conn, fridge_temps, pharmacy, run_build  # noqa: F401

MON = "мониторинг"
ROOM_START = INSTALLED - timedelta(minutes=10)     # 10001 пишет с 09:50 шагом 30 минут
N_ROOM = 3 * 24 * 2 + 1


def replace_file(conn, pharmacy, make_logger, number, start, step, temps, hum=None, batch="b2"):
    """Новая выгрузка логгера вместо прежней на той же точке или полке."""
    p = make_logger(number, start, step, temps, hum=hum, name=f"{number} {batch}.xls")
    f = uploads.save_upload(conn, pharmacy["files"], p.name, p.read_bytes(), batch)
    row = conn.execute("SELECT id FROM points WHERE logger=?", (number,)).fetchone()
    if row:
        uploads.assign(conn, f["id"], "point", row[0])
    else:
        sid = conn.execute("SELECT id FROM shelves WHERE logger=?", (number,)).fetchone()[0]
        uploads.assign(conn, f["id"], "shelf", sid)
    return f


def room_ts(i):
    return ROOM_START + timedelta(minutes=30 * i)


def data_rows(ws):
    """{время замера: номер строки} по строкам с данными файла мониторинга."""
    out = {}
    for r in range(11, ws.max_row + 1):
        b, c = ws[f"B{r}"].value, ws[f"C{r}"].value
        if isinstance(b, datetime) and c is not None:
            out[datetime.combine(b.date(), c)] = r
    return out


def cf_rules(ws, column):
    """[(диапазоны, формула)] условного форматирования по колонке."""
    out = []
    for cf in ws.conditional_formatting:
        ranges = str(cf.sqref).split()
        if all(x.startswith(column) for x in ranges):
            for rule in cf.rules:
                out.append((ranges, rule.formula[0], rule))
    return out


def covered(ranges, column, row):
    for x in ranges:
        a, _, b = x.partition(":")
        lo, hi = int(a[len(column):]), int((b or a)[len(column):])
        if lo <= row <= hi:
            return True
    return False


def yellow(cell):
    return cell.fill is not None and cell.fill.fill_type == "solid" and cell.fill.fgColor.rgb.endswith("FFFF00")


# ---------- мониторинг (Excel) ----------

def test_monitoring_values_unchanged_and_out_of_norm_rule(conn, pharmacy, tmp_path, make_logger):
    temps = [21.0] * N_ROOM
    for i in range(60, 64):                                  # 21.11 15:50 – 17:20: +27 °C
        temps[i] = 27.0
    hum = [50.0] * N_ROOM
    hum[70] = 70.0
    replace_file(conn, pharmacy, make_logger, "10001", ROOM_START, 30, temps, hum)
    res = run_build(conn, pharmacy, tmp_path)
    ws = openpyxl.load_workbook(res.folder / MON / "торговый зал" / "А1 1,6 10001.xlsx").active
    rows = data_rows(ws)
    assert ws[f"D{rows[room_ts(60)]}"].value == 27.0          # цифра логгера как есть
    assert ws[f"E{rows[room_ts(70)]}"].value == 70.0
    (t_ranges, t_formula, t_rule), = cf_rules(ws, "D")
    assert "15" in t_formula and "25" in t_formula and "ISNUMBER" in t_formula, t_formula
    assert t_rule.dxf.fill.bgColor.rgb.endswith("FFC7CE") and t_rule.dxf.font.color.rgb.endswith("9C0006")
    assert covered(t_ranges, "D", rows[room_ts(60)]) and covered(t_ranges, "D", rows[room_ts(2)])
    (h_ranges, h_formula, _), = cf_rules(ws, "E")
    assert "65" in h_formula and covered(h_ranges, "E", rows[room_ts(70)])


def test_monitoring_day_start_rows_are_yellow(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    ws = openpyxl.load_workbook(res.folder / MON / "торговый зал" / "А1 1,6 10001.xlsx").active
    rows = data_rows(ws)
    day2 = min(ts for ts in rows if ts >= INSTALLED + timedelta(days=1))
    day3 = min(ts for ts in rows if ts >= INSTALLED + timedelta(days=2))
    assert yellow(ws[f"A{rows[day2]}"]) and yellow(ws[f"A{rows[day3]}"])
    assert not yellow(ws[f"A{rows[min(rows)]}"]) and not yellow(ws[f"A{rows[day2] + 1}"])


def test_monitoring_fridge_test_rows_labelled_and_not_red(conn, pharmacy, tmp_path):
    """Строки «отключение» и «включение» жёлтые с подписью, как у коллег; выход за норму во время теста
    не красится — это сам тест."""
    res = run_build(conn, pharmacy, tmp_path)
    ws = openpyxl.load_workbook(res.folder / MON / "торговый зал" / "А3-п1 10003.xlsx").active
    rows = data_rows(ws)
    r_off, r_on = rows[OFF], rows[ON]
    assert ws[f"E{r_off}"].value == "отключение" and ws[f"E{r_on}"].value == "включение"
    assert yellow(ws[f"A{r_off}"]) and yellow(ws[f"D{r_on}"])
    (ranges, formula, _), = cf_rules(ws, "D")
    assert "2" in formula and "8" in formula
    first_out = min(ts for ts, r in rows.items() if OFF <= ts and ws[f"D{r}"].value > 8)
    assert not covered(ranges, "D", rows[first_out])
    assert covered(ranges, "D", rows[OFF - timedelta(hours=5)]) and covered(ranges, "D", rows[ON + timedelta(hours=3)])


# ---------- отчёт (Word) ----------

def cell_marked(tc):
    shd = tc.find(qn("w:tcPr") + "/" + qn("w:shd"))
    colors = {c.get(qn("w:val")) for c in tc.iter(qn("w:color"))}
    return shd is not None and shd.get(qn("w:fill")) == "FFC7CE" and colors == {"C00000"}


def third_day_hot(conn, pharmacy, make_logger):
    """А1 1,6: третьи сутки целиком +26 °C (норма 15–25)."""
    temps = [21.0] * N_ROOM
    for i in range(97, N_ROOM):
        temps[i] = 26.0
    replace_file(conn, pharmacy, make_logger, "10001", ROOM_START, 30, temps, [50.0] * N_ROOM)


def red_run(r):
    c = r.find(qn("w:rPr") + "/" + qn("w:color"))
    return c is not None and c.get(qn("w:val")) == "C00000"


def report_text(path):
    return [p.text for p in docx.Document(str(path)).paragraphs]


TEMPLATE_PHRASES = ("Измеренная температура не превышает допустимые нормы.",
                    "считается проведенным успешно",
                    "по всем точкам измерения находилась в требуемых пределах - +15…+25")


def test_report_cell_out_of_norm_is_red_without_comments(conn, pharmacy, tmp_path, make_logger):
    """Итоговая цифра вне нормы — красная ячейка; цифра логгера та же; примечаний на полях нет."""
    third_day_hot(conn, pharmacy, make_logger)
    res = run_build(conn, pharmacy, tmp_path)
    d = docx.Document(str(res.folder / REPORT))
    marked, plain = [], []
    for t in d.tables:
        for tr in t._tbl.findall(qn("w:tr")):
            for tc in tr.findall(qn("w:tc")):
                txt = "".join(t.text or "" for t in tc.iter(qn("w:t"))).strip()
                if txt in ("26,0", "21,0"):
                    (marked if cell_marked(tc) else plain).append(txt)
    assert marked == ["26,0"] and "26,0" not in plain and "21,0" in plain
    assert list(d.comments) == []


def test_report_text_numbers_out_of_norm_are_red(conn, pharmacy, tmp_path, make_logger):
    """В тексте «составляет от +21,0 до +26,0» красная только +26,0; высота точки — подстрочная, как в образце."""
    third_day_hot(conn, pharmacy, make_logger)
    res = run_build(conn, pharmacy, tmp_path)
    d = docx.Document(str(res.folder / REPORT))
    p = next(p for p in d.paragraphs if "составляет от +21,0 до +26,0" in p.text)
    red = [r.text for r in p.runs if red_run(r._r)]
    assert red == ["+26,0"], red
    assert any(r.text == "1,6" and r.font.subscript for r in p.runs)


def test_report_text_as_in_template_with_excursion(conn, pharmacy, tmp_path, make_logger):
    """Выход за норму: никакого автотекста — ни раздела «Отклонения», ни причины и действия, ни «н/д»-оговорок;
    формулировки — как в образце, оператор перепишет их сам."""
    third_day_hot(conn, pharmacy, make_logger)
    for season in ("теплое", "холодное"):
        db.update(conn, "visit", pharmacy["visit"], "season", season)
        res = run_build(conn, pharmacy, tmp_path)
        text = "\n".join(report_text(res.folder / build.templates_for(season)[0]))
        for bad in ("Отклонения и корректирующие", "Причина", "Корректирующее действие", "см. раздел",
                    "Зафиксированы выходы", "зафиксированы выходы", "оценка не проводилась",
                    "Выявленные отклонения"):
            assert bad not in text, (season, bad)
        for phrase in TEMPLATE_PHRASES:
            assert phrase in text, (season, phrase)


def test_report_summary_like_template(conn, pharmacy, tmp_path):
    """Вывод «По результатам…» — абзац образца: на холодное как есть, на тёплое — режимы своих холодильников."""
    def summary(season):
        db.update(conn, "visit", pharmacy["visit"], "season", season)
        res = run_build(conn, pharmacy, tmp_path)
        out = next(t for t in report_text(res.folder / build.templates_for(season)[0]) if t.startswith("По результатам"))
        tpl = next(t for t in report_text(build.PROJECT / "шаблоны" / build.templates_for(season)[0])
                   if t.startswith("По результатам"))
        return out, tpl
    out, tpl = summary("холодное")
    assert out == tpl
    out, tpl = summary("теплое")                      # в аптеке один холодильник, режим 2–8
    assert out == tpl.replace("+2…+8С, +8…+15С.", "+2…+8С."), out


def test_report_without_excursions_has_no_comments(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    d = docx.Document(str(res.folder / REPORT))
    assert list(d.comments) == []
    assert not any(red_run(r) for r in d.element.body.iter(qn("w:r")))


# ---------- честно меньше красного: выход на режим, сбой, снятие ----------

def test_acclimatization_after_install_is_not_a_deviation(conn, pharmacy, tmp_path, make_logger):
    """Первые замеры после установки, пока логгер «привыкает», — выход на режим, не отклонение."""
    temps = fridge_temps(1.5, 1.0)
    temps[0:3] = [12.0, 10.5, 9.0]                    # 10:00–10:20, потом +5
    replace_file(conn, pharmacy, make_logger, "10004", INSTALLED, 10, temps)
    res = run_build(conn, pharmacy, tmp_path)
    devs = [d for d in res.proc.deviations if d.logger == "10004"]
    assert [d.kind for d in devs] == ["Выход на режим"] and not devs[0].in_report
    ws = openpyxl.load_workbook(res.folder / MON / "торговый зал" / "А4-п5 10004.xlsx").active
    (ranges, _, _), = cf_rules(ws, "D")
    assert not covered(ranges, "D", data_rows(ws)[INSTALLED])


def test_long_excursion_from_start_stays_a_deviation(conn, pharmacy, tmp_path, make_logger):
    temps = fridge_temps(1.5, 1.0)
    temps[0:20] = [12.0] * 20                         # больше 2 часов — это уже не выход на режим
    replace_file(conn, pharmacy, make_logger, "10004", INSTALLED, 10, temps)
    res = run_build(conn, pharmacy, tmp_path)
    kinds = [d.kind for d in res.proc.deviations if d.logger == "10004" and d.kind.startswith("Выход")]
    assert kinds == ["Выход за норму"]


def test_logger_failure_is_flagged(conn, pharmacy, tmp_path, make_logger):
    temps = fridge_temps(1.5, 1.0)
    temps[50] = 3251.2
    temps[51] = -2342.4
    replace_file(conn, pharmacy, make_logger, "10004", INSTALLED, 10, temps)
    res = run_build(conn, pharmacy, tmp_path)
    devs = [d for d in res.proc.deviations if d.logger == "10004"]
    assert [d.kind for d in devs] == ["Сбой логгера"], [d.kind for d in devs]
    item = next(x for x in build.last_build(tmp_path / "out", pharmacy["visit"])["проверить"] if "10004" in x)
    assert "сбой" in item.lower() and "2 замера" in item, item


def test_loggers_removed_early_are_flagged(conn, pharmacy, tmp_path, make_logger):
    """Все логгеры помещения разом ушли на одну температуру и так до конца записи — похоже, их сняли."""
    for number in ("10001", "10002"):
        temps = [21.0] * N_ROOM
        for i in range(120, N_ROOM):                  # с 22.11 21:50 до конца: +28 °C
            temps[i] = 28.0
        if number == "10002":
            p = make_logger(number, ROOM_START, 30, temps, hum=[50.0] * N_ROOM)
            uploads.save_upload(conn, pharmacy["files"], p.name, p.read_bytes(), "b2")
            pid = conn.execute("SELECT id FROM points WHERE logger='10002'").fetchone()[0]
            f = conn.execute("SELECT id FROM files WHERE logger='10002'").fetchone()[0]
            uploads.assign(conn, f, "point", pid)
        else:
            replace_file(conn, pharmacy, make_logger, number, ROOM_START, 30, temps, [50.0] * N_ROOM)
    run_build(conn, pharmacy, tmp_path)
    check = build.last_build(tmp_path / "out", pharmacy["visit"])["проверить"]
    item = next(x for x in check if "сняли" in x)
    assert "22.11 21:50" in item and "А1 1,6" in item and "А2 1,6" in item, item


# ---------- тест на отключение ----------

def test_off_test_not_visible_in_data(conn, pharmacy, tmp_path, make_logger):
    """Холодильник в окне теста не грелся — похоже, его не выключали: нужен повтор теста."""
    flat = [5.0] * (3 * 24 * 6)
    replace_file(conn, pharmacy, make_logger, "10003", INSTALLED, 10, flat)
    replace_file(conn, pharmacy, make_logger, "10004", INSTALLED, 10, flat, batch="b3")
    res = run_build(conn, pharmacy, tmp_path)
    w = next(w for w in res.warnings if "не видно" in w)
    assert w.startswith("Холодильник №1:") and "повтор" in w, w
    assert "не видно" in "\n".join(build.last_build(tmp_path / "out", pharmacy["visit"])["замечания"])


def test_hold_and_recovery_counted_like_colleagues(conn, pharmacy, tmp_path):
    """Как у коллег: сохранение — до последнего замера в норме, нагнетание — до последнего замера вне нормы."""
    res = run_build(conn, pharmacy, tmp_path)
    fr = next(r for r in res.proc.visit.rooms if r.is_fridge)
    assert (fr.hold_time, fr.recovery_time) == ("50 минут", "10 минут")


# ---------- сайт ----------

def test_check_list_lists_each_excursion(conn, pharmacy, tmp_path, make_logger):
    temps = [21.0] * N_ROOM
    for i in range(60, 64):
        temps[i] = 27.0
    replace_file(conn, pharmacy, make_logger, "10001", ROOM_START, 30, temps, [50.0] * N_ROOM)
    res = run_build(conn, pharmacy, tmp_path)
    info = build.last_build(tmp_path / "out", pharmacy["visit"])
    assert info["вне нормы"] == [["Торговый зал, А1 1,6 (логгер 10001)", "до +27,0 °C",
                                  "при норме 15–25 °C: 21.11 15:50 – 21.11 17:20, 4 замера — в мониторинге красным"]]
    every = "\n".join(info["проверить"] + info["замечания"] + res.warnings)
    for bad in ("примечани", "Причин", "причин", "корректирующ", "рекомендаци"):
        assert bad not in every, bad


def test_check_list_has_report_numbers_out_of_norm(conn, pharmacy, tmp_path, make_logger):
    """Итоговая цифра отчёта вне нормы — тоже в красном списке, с подсказкой дописать текст самому."""
    third_day_hot(conn, pharmacy, make_logger)
    run_build(conn, pharmacy, tmp_path)
    info = build.last_build(tmp_path / "out", pharmacy["visit"])
    assert ["Торговый зал, А1 1,6, 3 сутки", "+26,0 °C", "при норме +15…+25 °C — в отчёте красным"] in info["вне нормы"]
    assert any("как в образце" in x for x in info["проверить"]), info["проверить"]


def test_check_list_on_documents_screen(conn, pharmacy, tmp_path, make_logger):
    from fastapi.testclient import TestClient
    from kartirovanie.web.app import create_app
    temps = [21.0] * N_ROOM
    temps[60] = 27.0
    replace_file(conn, pharmacy, make_logger, "10001", ROOM_START, 30, temps, [50.0] * N_ROOM)
    # база сайта — tmp_path/test.db, файлы — tmp_path/files, документы — tmp_path/documents
    build.build_visit(conn, pharmacy["visit"], pharmacy["files"], build.PROJECT / "шаблоны", tmp_path / "documents")
    with TestClient(create_app(tmp_path / "test.db", templates_dir=build.PROJECT / "шаблоны")) as c:
        html = c.get(f"/visit/{pharmacy['visit']}").text
    assert "Проверить перед отправкой" in html and "21.11 15:50" in html
    assert '<ul class="bad">' in html and "<b>до +27,0 °C</b>" in html


def test_old_build_without_red_list_still_shows(tmp_path):
    """Сборка до этого изменения (без «вне нормы» в сборка.json) открывается как раньше."""
    import json
    folder = tmp_path / "visit-1"
    folder.mkdir()
    (folder / build.INFO).write_text(json.dumps({"собрано": "2026-11-26T10:00", "проверить": ["x"]}), encoding="utf-8")
    assert build.last_build(tmp_path, 1)["вне нормы"] == []
