"""Сборка: данные выезда + файлы логгеров → результаты по точкам и список отклонений."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, date
from decimal import Decimal
from pathlib import Path

from .calc import PointResult, compute_point, avg_of_rounded, failed_rh, failed_t, fmt, fmt_reading
from .parser import LoggerFile, LoggerFileError, read_logger
from .visit import Visit, Room, Point

# Допущения (можно поменять):
JUMP_T = Decimal("3.0")      # скачок температуры между соседними записями, °C
JUMP_RH = Decimal("10.0")    # скачок влажности, %
THERMO_DIFF = Decimal("2.0") # расхождение термометр ↔ первый замер логгера, °C
CALIB_WARN_DAYS = 30         # предупреждать, если поверка истекает в течение N дней
SETTLE_START = timedelta(minutes=30)  # выход на режим: вне нормы с первых замеров после установки…
SETTLE = timedelta(hours=2)           # …и вернулся в норму в первые 2 часа — логгер «привыкал», не отклонение


@dataclass
class Deviation:
    kind: str            # «Выход за норму», «Выход на режим», «Сбой логгера», «Скачок», «Пропуск», «Дубль»,
                         # «Поверка», «Термометр», «Нет файла», «Нет данных», «Тест на отключение»
    room: str
    point: str
    logger: str
    start: datetime | None = None
    end: datetime | None = None
    extreme: str = ""
    norm: str = ""
    details: str = ""
    cause: str = ""      # вписывает оператор
    action: str = ""     # вписывает оператор
    count: int = 0       # замеров вне нормы (или со сбоем)

    @property
    def in_report(self) -> bool:
        """В раздел отчёта «Отклонения и корректирующие действия» идут выходы за норму."""
        return self.kind == "Выход за норму"

    @property
    def duration(self) -> str:
        if not (self.start and self.end):
            return ""
        m = int((self.end - self.start).total_seconds() // 60)
        return f"{m // 60} ч {m % 60:02d} мин" if m >= 60 else f"{m} мин"

    @property
    def key(self) -> str:
        s = self.start.strftime("%d.%m.%Y %H:%M") if self.start else ""
        return f"{self.kind}|{self.room}|{self.point}|{self.logger}|{s}"


@dataclass
class PointOut:
    room: Room
    point: Point
    file: LoggerFile | None
    result: PointResult | None


@dataclass
class Processed:
    visit: Visit
    points: list[PointOut]
    deviations: list[Deviation]
    journal: list[str] = field(default_factory=list)
    files: dict[str, dict] = field(default_factory=dict)

    def room_days(self, room: Room) -> int:
        return room.days or self.visit.days

    def room_points(self, room: Room) -> list[PointOut]:
        return [p for p in self.points if p.room is room]

    def day_value(self, po: PointOut, day: int, what: str) -> Decimal | None:
        if po.result is None or day >= len(po.result.days):
            return None
        return getattr(po.result.days[day], what)

    def room_avg(self, room: Room, day: int) -> Decimal | None:
        return avg_of_rounded([self.day_value(p, day, "t_mean") for p in self.room_points(room)])


def zamer(n: int) -> str:
    """4 → «4 замера»."""
    word = "замер" if n % 10 == 1 and n % 100 != 11 else (
        "замера" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "замеров")
    return f"{n} {word}"


def load_logger_files(folder: str | Path) -> tuple[dict[str, LoggerFile], list[str]]:
    """Все файлы папки → {номер логгера: файл}. Возвращает и список ошибок чтения."""
    out, errors = {}, []
    for f in sorted(Path(folder).iterdir()):
        if f.is_dir() or f.name.startswith((".", "~$")) or f.suffix.lower() not in (".xls", ".xlsx", ".txt", ".csv"):
            continue
        try:
            lf = read_logger(f)
        except LoggerFileError as e:
            errors.append(str(e))
            continue
        if lf.logger_id in out:
            errors.append(f"Логгер {lf.logger_id}: два файла ({out[lf.logger_id].path.name} и {f.name}), взят первый.")
            continue
        out[lf.logger_id] = lf
    return out, errors


def _excursions(room: Room, pt: Point, res: PointResult, field_: str, lo, hi, unit: str) -> list[Deviation]:
    devs, run = [], []
    norm = (f"{lo:g}–{hi:g} {unit}" if lo is not None else f"не более {hi:g} {unit}")

    def flush():
        if not run:
            return
        vals = [getattr(r, field_) for r in run]
        hi_side = hi is not None and max(vals) > hi
        ext = max(vals) if hi_side else min(vals)
        devs.append(Deviation(
            "Выход за норму", room.name, pt.name, pt.logger, run[0].ts, run[-1].ts,
            extreme=f"{fmt_reading(ext, plus=field_ == 'temp')} {unit}", norm=norm,
            details=f"{'Влажность' if field_ == 'hum' else 'Температура'}: {len(run)} замер(ов) подряд вне нормы",
            count=len(run),
        ))
        run.clear()

    for r in res.records:
        v = getattr(r, field_)
        bad = v is not None and ((lo is not None and v < lo) or (hi is not None and v > hi))
        if bad:
            run.append(r)
        else:
            flush()
    flush()
    return devs


def _failures(room: Room, pt: Point, res: PointResult) -> list[Deviation]:
    """Замеры с невозможными значениями подряд → одна строка «Сбой логгера»."""
    bad = {r.ts: r for r in res.failed}
    devs, run = [], []

    def flush():
        if not run:
            return
        vals = []
        for r in run:
            vals += [f"{fmt_reading(r.temp, plus=True)} °C"] if failed_t(r.temp) else []
            vals += [f"{fmt_reading(r.hum)} %"] if failed_rh(r.hum) else []
        devs.append(Deviation(
            "Сбой логгера", room.name, pt.name, pt.logger, run[0].ts, run[-1].ts,
            extreme=", ".join(dict.fromkeys(vals[:4])), count=len(run),
            details=f"{zamer(len(run))} с невозможными значениями — сбой логгера; в средние не взяты, "
                    f"в мониторинге стоят как в файле."))
        run.clear()

    for r in res.records:
        if r.ts in bad:
            run.append(bad[r.ts])
        else:
            flush()
    flush()
    return devs


def process(visit: Visit, logger_folder: str | Path) -> Processed:
    files, errors = load_logger_files(logger_folder)
    journal = [f"Обработка {datetime.now():%d.%m.%Y %H:%M:%S}. Папка логгеров: {Path(logger_folder).name}"]
    journal += [f"ОШИБКА ЧТЕНИЯ: {e}" for e in errors]
    devs: list[Deviation] = []
    points: list[PointOut] = []
    used = set()
    for room in visit.rooms:
        for pt in room.points:
            lf = files.get(pt.logger)
            if lf is None:
                devs.append(Deviation("Нет файла", room.name, pt.name, pt.logger,
                                      details="Нет файла выгрузки — в отчёте «н/д»."))
                points.append(PointOut(room, pt, None, None))
                continue
            used.add(pt.logger)
            res = compute_point(lf, pt.installed, pt.removed, room.days or visit.days)
            points.append(PointOut(room, pt, lf, res))
            journal.append(
                f"{room.name} / {pt.name} / логгер {pt.logger} ({lf.path.name}, SHA-256 {lf.sha256}): "
                f"окно {res.window_start:%d.%m.%Y %H:%M:%S} – {res.window_end:%d.%m.%Y %H:%M:%S}, "
                f"взято {len(res.records)} записей, отброшено до окна {res.dropped_before}, после {res.dropped_after}."
            )
            journal += [f"  {w}" for w in lf.warnings + res.notes]
            if lf.room and lf.room.strip().lower() != room.name.strip().lower():
                journal.append(f"  Внимание: в шапке файла помещение «{lf.room}», в данных выезда «{room.name}».")
            if lf.point and lf.point.replace(" ", "") != pt.name.replace(" ", ""):
                journal.append(f"  Внимание: в шапке файла точка «{lf.point}», в данных выезда «{pt.name}».")
            if not res.records:
                ts = [r.ts for r in lf.records]
                span = f"{min(ts):%d.%m.%Y %H:%M} – {max(ts):%d.%m.%Y %H:%M}" if ts else "в файле нет замеров"
                when = f"время установки {pt.installed:%d.%m.%Y %H:%M}" if pt.installed else "период теста"
                devs.append(Deviation("Нет данных", room.name, pt.name, pt.logger,
                                      details=f"{when} вне периода файла {lf.path.name} ({span}) — "
                                              f"исправьте время установки в карточке, в отчёте «н/д»."))
                continue
            # выходы за норму; вне нормы сразу после установки и в норме в первые 2 часа — выход на режим
            exc = _excursions(room, pt, res, "temp", room.t_min, room.t_max, "°C")
            if not room.is_fridge and room.rh_max is not None and lf.has_humidity:
                exc += _excursions(room, pt, res, "hum", None, room.rh_max, "%")
            settled = None
            for d in exc:
                if d.start - res.window_start <= SETTLE_START and d.end - res.window_start <= SETTLE:
                    d.kind = "Выход на режим"
                    d.details = "Логгер выходил на режим после установки — не отклонение. " + d.details
                    settled = max(settled or d.end, d.end)
            devs += exc + _failures(room, pt, res)
            # скачки, пропуски, дубли
            step = timedelta(seconds=lf.period_s) if lf.period_s else None
            recs = res.records
            for a, b in zip(recs, recs[1:]):
                if settled and a.ts <= settled:
                    continue                   # перепады, пока логгер выходил на режим
                if a.ts == b.ts:
                    devs.append(Deviation("Дубль", room.name, pt.name, pt.logger, a.ts, b.ts,
                                          details="Две записи с одинаковым временем"))
                elif step and (b.ts - a.ts) > step * 1.5:
                    devs.append(Deviation("Пропуск", room.name, pt.name, pt.logger, a.ts, b.ts,
                                          details=f"Нет записей {b.ts - a.ts} при шаге {step}"))
                if a.temp is not None and b.temp is not None and abs(b.temp - a.temp) > JUMP_T:
                    devs.append(Deviation("Скачок", room.name, pt.name, pt.logger, a.ts, b.ts,
                                          extreme=f"{fmt_reading(a.temp)} → {fmt_reading(b.temp)} °C",
                                          details=f"Изменение температуры больше {fmt(JUMP_T)} °C за один шаг"))
                if a.hum is not None and b.hum is not None and abs(b.hum - a.hum) > JUMP_RH:
                    devs.append(Deviation("Скачок", room.name, pt.name, pt.logger, a.ts, b.ts,
                                          extreme=f"{fmt_reading(a.hum)} → {fmt_reading(b.hum)} %",
                                          details=f"Изменение влажности больше {fmt(JUMP_RH)} % за один шаг"))
            # термометр
            if pt.t_thermometer is not None and recs[0].temp is not None:
                diff = abs(recs[0].temp - pt.t_thermometer)
                if diff > THERMO_DIFF:
                    devs.append(Deviation("Термометр", room.name, pt.name, pt.logger, recs[0].ts,
                                          extreme=f"термометр {fmt(pt.t_thermometer)}, логгер {fmt_reading(recs[0].temp)} °C",
                                          details=f"Расхождение {fmt(diff)} °C больше {fmt(THERMO_DIFF)} °C"))
            # поверка
            if pt.calib_until:
                t_start, t_end = res.window_start.date(), res.window_end.date()
                if pt.calib_until < t_end:
                    devs.append(Deviation("Поверка", room.name, pt.name, pt.logger,
                                          details=f"Поверка до {pt.calib_until:%d.%m.%Y} — истекла до конца теста!"))
                elif (pt.calib_until - (visit.report_date or t_end)).days <= CALIB_WARN_DAYS:
                    devs.append(Deviation("Поверка", room.name, pt.name, pt.logger,
                                          details=f"Поверка до {pt.calib_until:%d.%m.%Y} — истекает скоро."))
            else:
                journal.append("  Нет даты окончания поверки — проверить по реестру приборов.")
    for lid, lf in files.items():
        if lid not in used:
            journal.append(f"Файл {lf.path.name} (логгер {lid}) не привязан ни к одной точке выезда — не использован.")
    p = Processed(visit, points, devs, journal,
                  {lid: {"файл": lf.path.name, "sha256": lf.sha256} for lid, lf in files.items()})
    return p


def _tail_start(recs, lo, hi) -> datetime | None:
    """Начало «хвоста»: температура скачком ушла из нормы и так до конца записи (≥ 2 замеров)."""
    t = [(r.ts, r.temp) for r in recs if r.temp is not None]
    out = lambda v: (lo is not None and v < lo) or (hi is not None and v > hi)
    j = len(t)
    while j > 0 and out(t[j - 1][1]):
        j -= 1
    if len(t) - j < 2 or j == 0 or abs(t[j][1] - t[j - 1][1]) <= JUMP_T:
        return None
    return t[j][0]


def removal_hints(p: Processed) -> list[str]:
    """Все логгеры помещения (холодильника) разом скачком ушли из нормы и не вернулись до конца записи —
    похоже, их сняли раньше. Только подсказка: цифры и отчёт не меняются."""
    out = []
    for room in p.visit.rooms:
        pos = [po for po in p.room_points(room) if po.result and po.result.records]
        starts = [_tail_start(po.result.records, room.t_min, room.t_max) for po in pos]
        if len(pos) < 2 or None in starts or max(starts) - min(starts) > timedelta(hours=1):
            continue
        out.append(f"{room.name}: похоже, логгеры сняли раньше конца теста — с {min(starts):%d.%m %H:%M} "
                   f"все ({', '.join(po.point.name for po in pos)}) разом ушли из нормы и не вернулись до конца "
                   f"записи. Если сняли, это не выход за норму: проверьте раздел «Отклонения» и мониторинг.")
    return out


# ---------- лог отклонений для оператора (Excel) ----------

LOG_COLUMNS = ["№", "Тип", "Помещение", "Точка", "Логгер", "Начало", "Конец", "Длительность",
               "Экстремум", "Норма", "Описание", "Причина (заполнить)", "Корректирующее действие (заполнить)", "ключ"]


def write_deviation_log(p: Processed, path: str | Path, previous: str | Path | None = None) -> None:
    """Пишет Excel-лог. Если есть прошлый заполненный лог — переносит из него причины/действия."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    old = read_deviation_answers(previous) if previous and Path(previous).exists() else {}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Отклонения"
    ws.append(LOG_COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True)
    fill = PatternFill("solid", fgColor="FFF2CC")
    for i, d in enumerate(p.deviations, 1):
        cause, action = old.get(d.key, (d.cause, d.action))
        ws.append([i, d.kind, d.room, d.point, d.logger,
                   d.start.strftime("%d.%m.%Y %H:%M") if d.start else "",
                   d.end.strftime("%d.%m.%Y %H:%M") if d.end else "",
                   d.duration, d.extreme, d.norm, d.details, cause, action, d.key])
        if d.in_report:
            for c in ws[ws.max_row][11:13]:
                c.fill = fill
    widths = [4, 16, 22, 10, 8, 17, 17, 12, 16, 14, 45, 40, 40, 10]
    for col, w in zip("ABCDEFGHIJKLMN", widths):
        ws.column_dimensions[col].width = w
    ws.column_dimensions["N"].hidden = True
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    j = wb.create_sheet("Журнал обработки")
    for line in p.journal:
        j.append([line])
    j.column_dimensions["A"].width = 160
    wb.save(path)


def read_deviation_answers(path: str | Path) -> dict[str, tuple[str, str]]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["Отклонения"]
    hdr = [c.value for c in ws[1]]
    ik, ic, ia = hdr.index("ключ"), hdr.index("Причина (заполнить)"), hdr.index("Корректирующее действие (заполнить)")
    out = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[ik]:
            out[row[ik]] = ((row[ic] or "").strip(), (row[ia] or "").strip())
    return out


def apply_answers(p: Processed, path: str | Path) -> None:
    ans = read_deviation_answers(path)
    for d in p.deviations:
        if d.key in ans:
            d.cause, d.action = ans[d.key]
