"""Мониторинг (Приложение В): по каждой точке Excel-файл с замерами её логгера за период теста.

Форма повторяет готовые комплекты, которые раньше собирали вручную:
  • шапка как у выгрузки логгера: имя логгера, НАЧАЛО/КОНЕЦ, число замеров, период, единицы,
    «Наименование тестируемого помещения: торговый зал» или «Холодильник №2  от +2°C до +8°C», точка;
  • таблица №, дата, время, температура (и влажность), после каждых суток строка «среднее:»
    с формулой AVERAGE;
  • файл «А1 1,6 03360.xlsx» лежит в папке своего помещения, холодильник — в папке помещения,
    где он стоит.
Цифры — только из файла логгера этой точки, без поправок и формул (кроме AVERAGE).

Пометки (цифры не меняются):
  • вне нормы — красным, условным форматированием: исправят значение на норму — красное снимется само;
    не красим выход на режим после установки и окно теста на отключение холодильника (это сам тест);
  • жёлтым, как у коллег: первая строка 2-х и 3-х суток, строки «отключение» и «включение».
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .parser import Record
from .process import PointOut, Processed, zamer

FOLDER = "мониторинг"
DAYS = 3                 # средние по суткам: 3 строки «среднее:», как в комплектах
APPENDIX = "Приложение В"
DASH = "-" * 94
WIDTHS = {"A": 5.14, "B": 15.29, "C": 12.57, "D": 15.14, "E": 14.86}
QUIET = ("Выход на режим", "Тест на отключение")   # эти выходы из нормы красным не помечаем
RED_FILL, RED_FONT, YELLOW = "FFC7CE", "9C0006", "FFFFFF00"


@dataclass
class MonFile:
    path: Path          # относительно папки комплекта: мониторинг/торговый зал/А1 1,6 03360.xlsx
    records: int
    start: datetime
    end: datetime


def lower_first(s: str) -> str:
    """«Торговый зал» → «торговый зал», как в шапках и папках комплекта; «ТЗ» не трогаем."""
    s = s.strip()
    return s[0].lower() + s[1:] if len(s) > 1 and s[1].islower() else s


def safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', " ", name).strip() or "без названия"


def window(po: PointOut) -> tuple[datetime, datetime]:
    """3 суток от установки — и у помещений, и у холодильников (тест на отключение внутри этих суток).
    Хвост файла после этого не берём: логгер мог лежать уже вне холодильника."""
    start = po.result.window_start
    return start, start + timedelta(days=DAYS)


def _segments(rows: list[int]) -> list[str]:
    """[11, 12, 13, 20] → [(11, 13), (20, 20)] (строки подряд — один диапазон)."""
    out, a = [], None
    for i, r in enumerate(rows):
        if a is None:
            a = r
        if i + 1 == len(rows) or rows[i + 1] != r + 1:
            out.append((a, r)); a = None
    return out


def write_point(path: Path, po: PointOut, recs: list[Record], appendix: bool, start: datetime,
                quiet: list[tuple[datetime, datetime]] = (), labels: dict[datetime, str] | None = None) -> None:
    """quiet — периоды, которые не красим; labels — {время замера: «отключение»/«включение»}."""
    import openpyxl
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import Font, PatternFill

    lf, room, pt = po.file, po.room, po.point
    hum = (not room.is_fridge) and lf.has_humidity
    period = f"{lf.period_s // 60} минут" if lf.period_s and lf.period_s % 60 == 0 else f"{lf.period_s or ''} секунд"
    head = [f">>Имя логгера:{lf.serial}",
            f">>НАЧАЛО:{recs[0].ts:%d-%m-%Y %H:%M:%S}   КОНЕЦ:{recs[-1].ts:%d-%m-%Y %H:%M:%S}",
            f">>Количество точек регистрации: {len(recs)}",
            f">>Период регистрации: {period}"]
    if room.is_fridge:
        head += [">>Единица измерения температуры:°C",
                 f">>{room.name}  от +{room.t_min:g}°C до +{room.t_max:g}°C",
                 f">> Точка: {pt.name}"]
    else:
        head += [">>Единицы измерения температуры:°C"]
        if hum:
            head += [">>Единица измерения отн.влажности: %"]
        head += [f">>Наименование тестируемого помещения: {lower_first(room.name)}", f">>Точка: {pt.name}"]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = pt.logger[:31] or "логгер"
    for i, line in enumerate(head, 1):
        ws.cell(i, 1, line)
    ws.cell(9, 1, DASH)
    if appendix:
        ws["F1"] = APPENDIX
    titles = {"A": "No.  ", "B": "ДАТА      ", "C": "ВРЕМЯ    ", "D": "ТЕМП."}
    if hum:
        titles["E"] = "ОТН. ВЛАЖ."
    for c, t in titles.items():
        ws[f"{c}10"] = t
    bold = Font(bold=True)
    num = "0.00" if lf.places == 2 else "0.0"   # замеры — с точностью прибора (Eclerk пишет сотые)

    def put(row, c, value, fmt=None, b=False):
        cell = ws[f"{c}{row}"]
        cell.value = value
        if fmt:
            cell.number_format = fmt
        if b:
            cell.font = bold

    row, first, k = 11, 11, 0
    data_cols = ["D"] + (["E"] if hum else [])
    labels = labels or {}
    red_rows, yellow_rows = [], []

    def average(last_row):
        nonlocal row
        put(row, "A", "среднее:", b=True)
        for c in data_cols:
            put(row, c, f"=AVERAGE({c}{first}:{c}{last_row})", "0.0", b=True)
        row += 1

    for no, r in enumerate(recs, 1):
        day = int((r.ts - start).total_seconds() // 86400)
        while k < DAYS and day > k:           # сутки закончились — строка «среднее:»
            if row > first:
                average(row - 1)
            first, k = row, k + 1
            if no > 1:
                yellow_rows.append(row)         # первая строка новых суток
        if not any(a <= r.ts <= b for a, b in quiet):
            red_rows.append(row)
        if r.ts in labels:
            put(row, "E", labels[r.ts])
            yellow_rows.append(row)
        put(row, "A", no)
        put(row, "B", datetime(r.ts.year, r.ts.month, r.ts.day), "mm-dd-yy")
        put(row, "C", r.ts.time(), "h:mm:ss")
        t = float(r.temp) if r.temp is not None else None
        h = float(r.hum) if hum and r.hum is not None else None
        put(row, "D", t, num)
        if hum:
            put(row, "E", h, num)
        row += 1
    if k < DAYS and row > first:
        average(row - 1)
    last_col = "E" if (hum or labels) else "D"
    fill = PatternFill("solid", fgColor=YELLOW)
    for y in yellow_rows:
        for c in "ABCDE":
            ws[f"{c}{y}"].fill = fill
            if c == last_col:
                break
    red = dict(fill=PatternFill(bgColor=RED_FILL), font=Font(color=RED_FONT))
    seg = _segments(red_rows)
    if seg:
        r0 = seg[0][0]
        lo, hi = room.t_min, room.t_max
        cond = [f"D{r0}<{lo:g}"] * (lo is not None) + [f"D{r0}>{hi:g}"] * (hi is not None)
        if cond:
            ws.conditional_formatting.add(" ".join(f"D{a}:D{b}" for a, b in seg), FormulaRule(
                formula=[f"AND(ISNUMBER(D{r0}),OR({','.join(cond)}))"], **red))
        if hum and room.rh_max is not None:
            ws.conditional_formatting.add(" ".join(f"E{a}:E{b}" for a, b in seg), FormulaRule(
                formula=[f"AND(ISNUMBER(E{r0}),E{r0}>{room.rh_max:g})"], **red))
    for c, w in WIDTHS.items():
        ws.column_dimensions[c].width = w
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def _nearest(recs: list[Record], ts: datetime) -> datetime | None:
    """Время замера, ближайшего к ts (не дальше 30 минут)."""
    best = min(recs, key=lambda r: abs(r.ts - ts), default=None)
    return best.ts if best and abs(best.ts - ts) <= timedelta(minutes=30) else None


def write_monitoring(proc: Processed, out: Path,
                     tests: dict[str, tuple[datetime | None, datetime | None]] | None = None) -> list[MonFile]:
    """Пишет мониторинг/<помещение>/<точка> <логгер>.xlsx по всем точкам, у которых есть файл.
    tests — {холодильник: (выключить, включить)} для пометок теста на отключение."""
    rooms = {r.name: r for r in proc.visit.rooms if not r.is_fridge}
    written: list[MonFile] = []
    for po in proc.points:
        if po.file is None or po.result is None or not po.result.records:
            continue
        start, end = window(po)
        recs = sorted((r for r in po.file.records if start <= r.ts < end), key=lambda r: r.ts)
        if not recs:
            continue
        quiet = [(d.start, d.end) for d in proc.deviations if d.kind in QUIET and d.start and d.end
                 and (d.room, d.point, d.logger) == (po.room.name, po.point.name, po.point.logger)]
        labels = {}
        off, on = (tests or {}).get(po.room.name, (None, None)) if po.room.is_fridge else (None, None)
        if off and on and off < on:
            quiet.append((off, on))
            for when, text in ((off, "отключение"), (on, "включение")):
                ts = _nearest(recs, when)
                if ts:
                    labels.setdefault(ts, text)
        home = rooms.get(po.room.parent) if po.room.is_fridge else po.room
        folder = safe(lower_first((home or po.room).name))
        rel = Path(FOLDER) / folder / f"{safe(po.point.name)} {po.point.logger}.xlsx"
        write_point(Path(out) / rel, po, recs, appendix=not written, start=start, quiet=quiet, labels=labels)
        written.append(MonFile(rel, len(recs), recs[0].ts, recs[-1].ts))
        proc.journal.append(f"{APPENDIX}, {rel.as_posix()}: {zamer(len(recs))}, "
                            f"{recs[0].ts:%d.%m.%Y %H:%M} – {recs[-1].ts:%d.%m.%Y %H:%M}.")
    return written
