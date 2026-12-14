"""Чтение выгрузок логгеров.

Поддерживается:
* «.xls», который на деле текст UTF-16 с табуляцией (основной формат программы логгера);
* обычный .xlsx с той же структурой (шапка «>>…», затем таблица с «No.» и «ТЕМП.»);
* .xlsx логгера Eclerk-M-RHT: «Документ 1 | Время.Сессия 0 | T, °C | RH, %», номер в «Серийный номер: 65734».
Старый бинарный .xls не читается: выдаётся понятная ошибка LoggerFileError.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path


class LoggerFileError(Exception):
    """Файл не удалось прочитать как выгрузку логгера."""


@dataclass
class Record:
    no: int
    ts: datetime
    temp: Decimal | None
    hum: Decimal | None = None
    dew: Decimal | None = None


@dataclass
class LoggerFile:
    path: Path
    sha256: str
    serial: str                      # полное «Имя логгера»
    header: dict[str, str]           # все строки «>>Ключ: значение»
    header_notes: list[str]          # строки «>>» без двоеточия (напр. «Холодильник №2 от +2°C до +8°C»)
    records: list[Record]
    start: datetime | None = None    # НАЧАЛО из шапки
    end: datetime | None = None      # КОНЕЦ из шапки
    period_s: int | None = None      # шаг записи, сек
    room: str | None = None          # «Наименование тестируемого помещения» (если есть)
    point: str | None = None         # «Точка» (если есть)
    has_humidity: bool = False
    places: int = 1                  # знаков после запятой у прибора: Логгер100 — 1, Eclerk — 2
    warnings: list[str] = field(default_factory=list)

    @property
    def logger_id(self) -> str:
        """Номер логгера = последние 5 цифр имени."""
        digits = re.sub(r"\D", "", self.serial)
        return digits[-5:] if len(digits) >= 5 else self.serial


_DT_RE = r"(\d{2})[-.](\d{2})[-.](\d{4})\s+(\d{1,2}):(\d{2}):(\d{2})"


def _dt(m: re.Match) -> datetime:
    d, mo, y, h, mi, s = map(int, m.groups())
    return datetime(y, mo, d, h, mi, s)


def _num(s: str) -> Decimal | None:
    s = s.strip().replace(",", ".")
    if not s or s in {"-", "--"}:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _norm_key(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _is_monitoring(rows: list[list[str]]) -> bool:
    """Готовый файл Приложения В: строки «среднее:» в первой колонке или шапка «>>Точка:».
    В выгрузке логгера (.xlsx) их нет. Текстовые .xls не проверяем: там «среднее» бывает в итогах."""
    for r in rows:
        a = (r[0] if r else "").strip().lower()
        if a.startswith("среднее") or re.match(r">>\s*точка\s*:", a):
            return True
    return False


def _read_rows(path: Path, raw: bytes) -> list[list[str]]:
    """Возвращает строки файла как списки ячеек-строк."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16")
        return [line.split("\t") for line in text.splitlines()]
    if raw[:4] == b"PK\x03\x04":  # xlsx
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = []
        for r in ws.iter_rows(values_only=True):
            cells = []
            for v in r:
                if v is None:
                    cells.append("")
                elif isinstance(v, datetime):
                    cells.append(v.strftime("%d.%m.%Y %H:%M:%S"))
                elif isinstance(v, float):
                    cells.append(repr(v).replace(".", ","))
                else:
                    cells.append(str(v))
            rows.append(cells)
        if _is_monitoring(rows):
            raise LoggerFileError(
                f"{path.name}: это готовый файл мониторинга (Приложение В), его уже собрал сайт или "
                f"человек вручную. Загрузите исходную выгрузку логгера из его программы (файл .xls, "
                f"например 31528.xls) — сайт сам сделает из неё мониторинг."
            )
        return rows
    if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise LoggerFileError(
            f"{path.name}: это старый бинарный Excel (.xls). Откройте его в Excel и сохраните "
            f"как .xlsx или выгрузите из программы логгера заново."
        )
    # текст без BOM: пробуем utf-16 без BOM, затем utf-8 / cp1251
    for enc in ("utf-16-le", "utf-8", "cp1251"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if ">>" in text or "ТЕМП" in text:
            return [line.split("\t") for line in text.splitlines()]
    raise LoggerFileError(f"{path.name}: не похоже на выгрузку логгера (не найдены шапка и таблица).")


def read_logger(path: str | Path) -> LoggerFile:
    path = Path(path)
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    rows = _read_rows(path, raw)

    header: dict[str, str] = {}
    notes: list[str] = []
    table_start = None
    for i, cells in enumerate(rows):
        first = cells[0].strip() if cells else ""
        joined = " ".join(c.strip() for c in cells if c.strip())
        if first.startswith(">>"):
            body = joined[2:].strip()
            if ":" in body:
                k, v = body.split(":", 1)
                header[_norm_key(k)] = v.strip()
            else:
                notes.append(body)
            continue
        up = joined.upper()
        if "NO." in up and "ТЕМП" in up:
            table_start = i
            break
    if table_start is None:
        cols = _eclerk_columns(rows)
        if cols:
            return _read_eclerk(path, sha, rows, *cols)
        raise LoggerFileError(f"{path.name}: не найдена строка заголовка таблицы (No. / ТЕМП.).")

    lf = LoggerFile(path=path, sha256=sha, serial="", header=header, header_notes=notes, records=[])

    # шапка
    for k, v in header.items():
        if k.startswith("имя логгера"):
            lf.serial = v.strip()
        elif k.startswith("точка"):
            lf.point = v.strip()
        elif "наименование" in k and "помещ" in k:
            lf.room = v.strip()
        elif k.startswith("период регистрации"):
            m = re.match(r"\s*(\d+)\s*(\S*)", v)
            if m:
                n, unit = int(m.group(1)), m.group(2).lower()
                lf.period_s = n * 60 if unit.startswith("мин") else n
    # НАЧАЛО/КОНЕЦ: в одной строке «НАЧАЛО:05-09-2025 10:45:07   КОНЕЦ:08-09-2025 12:45:07»
    for k, v in header.items():
        line = f"{k}:{v}"
        if "начало" in line:
            m = re.search(r"начало\s*:\s*" + _DT_RE, line, re.I)
            if m:
                lf.start = _dt(m)
            m = re.search(r"конец\s*:\s*" + _DT_RE, line, re.I)
            if m:
                lf.end = _dt(m)
    if not lf.serial:
        lf.serial = path.stem
        lf.warnings.append("В шапке нет «Имя логгера», номер взят из имени файла.")

    # колонки
    hdr = [c.strip().upper() for c in rows[table_start]]
    def col(pred):
        for j, h in enumerate(hdr):
            if pred(h):
                return j
        return None
    c_no = col(lambda h: h.startswith("NO"))
    c_date = col(lambda h: h.startswith("ДАТА"))
    c_time = col(lambda h: h.startswith("ВРЕМЯ"))
    c_t = col(lambda h: h.startswith("ТЕМП"))
    c_h = col(lambda h: "ВЛАЖ" in h)
    c_d = col(lambda h: h.startswith("Т.Р"))
    if None in (c_date, c_time, c_t):
        raise LoggerFileError(f"{path.name}: в таблице нет колонок ДАТА/ВРЕМЯ/ТЕМП.")
    lf.has_humidity = c_h is not None

    bad = 0
    for cells in rows[table_start + 1:]:
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        get = lambda j: cells[j] if j is not None and j < len(cells) else ""
        d, t = get(c_date), get(c_time)
        if cells and cells[0].lower().startswith("среднее"):
            continue  # итоговые строки программы логгера («среднее:»), не замеры
        if " " in d and not t:  # xlsx: дата и время в одной ячейке
            d, t = d.split(" ", 1)
        try:
            ts = datetime.strptime(f"{d} {t}", "%d.%m.%Y %H:%M:%S")
        except ValueError:
            bad += 1
            continue
        no_s = get(c_no)
        lf.records.append(Record(
            no=int(no_s) if no_s.isdigit() else len(lf.records) + 1,
            ts=ts, temp=_num(get(c_t)),
            hum=_num(get(c_h)) if c_h is not None else None,
            dew=_num(get(c_d)) if c_d is not None else None,
        ))
    if bad:
        lf.warnings.append(f"Пропущено нечитаемых строк таблицы: {bad}.")
    if not lf.records:
        raise LoggerFileError(f"{path.name}: в таблице нет ни одной записи.")

    n_hdr = next((v for k, v in header.items() if k.startswith("количество точек")), None)
    if n_hdr and re.match(r"\d+", n_hdr.strip()):
        n = int(re.match(r"\d+", n_hdr.strip()).group())
        if n != len(lf.records):
            lf.warnings.append(f"В шапке {n} точек, в таблице {len(lf.records)}. Считаю по таблице.")
    return lf


def _eclerk_columns(rows: list[list[str]]) -> tuple[int, int, int, int | None] | None:
    """Строка заголовка Eclerk: «Документ 1 | Время.Сессия 0 | T, °C | RH,   %» → (строка, время, T, RH)."""
    for i, cells in enumerate(rows[:20]):
        up = [c.strip().upper() for c in cells]
        c_time = next((j for j, h in enumerate(up) if h.startswith("ВРЕМЯ")), None)
        c_t = next((j for j, h in enumerate(up) if re.match(r"[TТ]\s*,", h)), None)
        if c_time is not None and c_t is not None:
            c_h = next((j for j, h in enumerate(up) if h.startswith("RH")), None)
            return i, c_time, c_t, c_h
    return None


def _read_eclerk(path: Path, sha: str, rows: list[list[str]], i0: int, c_time: int, c_t: int,
                 c_h: int | None) -> LoggerFile:
    """Eclerk пишет числа в коротком формате: 19,80 лежит в файле как 19,799999237060547.
    Температуру возвращаем к сотым — это и есть показание прибора; влажность берём как в файле."""
    header, serial = {}, ""
    for cells in rows[i0 + 1:i0 + 21]:
        a = cells[0].strip() if cells else ""
        if ":" in a:
            k, v = a.split(":", 1)
            header[_norm_key(k)] = v.strip()
            if _norm_key(k).startswith("серийный номер"):
                serial = v.strip()
    lf = LoggerFile(path=path, sha256=sha, serial=serial or path.stem, header=header, header_notes=[],
                    records=[], has_humidity=c_h is not None, places=2)
    if not serial:
        lf.warnings.append("В файле Eclerk нет «Серийный номер», номер взят из имени файла.")
    if sum(1 for c in rows[i0] if c.strip().upper().startswith("ВРЕМЯ")) > 1:
        lf.warnings.append("В файле Eclerk несколько сессий записи — взята первая.")
    bad = 0
    for cells in rows[i0 + 1:]:
        get = lambda j: cells[j].strip() if j is not None and j < len(cells) else ""
        when = get(c_time)
        if not when:
            continue  # слева строки «Объект 1», «Организация 1» … без замера
        ts = None
        for f in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
            try:
                ts = datetime.strptime(when, f)
                break
            except ValueError:
                pass
        if ts is None:
            bad += 1
            continue
        t = _num(get(c_t))
        lf.records.append(Record(
            no=len(lf.records) + 1, ts=ts,
            temp=t.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if t is not None else None,
            hum=_num(get(c_h)) if c_h is not None else None,
        ))
    if bad:
        lf.warnings.append(f"Пропущено нечитаемых строк таблицы: {bad}.")
    if not lf.records:
        raise LoggerFileError(f"{path.name}: в файле Eclerk нет ни одной записи.")
    lf.start, lf.end = lf.records[0].ts, lf.records[-1].ts
    steps = Counter(int((b.ts - a.ts).total_seconds()) for a, b in zip(lf.records, lf.records[1:]))
    if steps:
        lf.period_s = steps.most_common(1)[0][0]
    return lf
