"""Сборка комплекта аптеки из базы сайта, как в готовых комплектах заказчика:
  отчет тестирования на теплое.docx, Протокол тестирования на теплое.docx (или «на холодное»),
  мониторинг/<помещение>/<точка> <логгер>.xlsx (Приложение В), мониторинг/логгеры/ (исходные выгрузки),
  отклонения.xlsx (лог для оператора).

Расчёты не переписаны: карточка аптеки переводится в данные выезда ядра (visit.Visit),
дальше работает то же ядро, что и для YAML (process → report/protocol).
Сайт добавляет только то, чего в тетради не было:
  • период: помещения и холодильники 3 суток от времени установки;
  • режим «на холодное»: только помещения, свои шаблоны, холодильники — строкой оборудования в протоколе;
  • имя точки помещения с высотой: «А1 1,6»;
  • имена точек холодильника «А3-п1»: номер продолжает точки помещения, где он стоит;
  • время сохранения и нагнетания при отключении холодильника — по замерам логгеров
    в плановом окне теста (Выключить … Включить из карточки холодильника), считаем как коллеги;
  • список «Проверить перед отправкой»: цифры вне нормы — красным (в отчёте и мониторинге они тоже красные,
    сами цифры не меняются); причину и корректирующее действие сайт не пишет — их пишет оператор;
  • схема помещений (Приложение А): рисунок с экрана «Схема» + точки логгеров; в отчёте —
    только рекомендованные точки и текст «Рекомендации» (точку выбирают ★ или сайт по цифрам).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from .. import scheme
from ..calc import failed_t
from ..docxutil import NA
from ..monitoring import FOLDER as MON_FOLDER, write_monitoring
from ..process import Processed, PointOut, process, removal_hints, write_deviation_log, zamer
from ..protocol import ProtocolBuilder
from ..report import ReportBuilder
from ..visit import Point, Room, Visit
from . import db, schemes

PROJECT = Path(__file__).resolve().parent.parent.parent
ROOM_DAYS = 3        # помещения: логгеры висят 3 суток
FRIDGE_DAYS = 3      # холодильники: тоже 3 суток (шаг 10 мин), тест на отключение внутри них
OFF_VISIBLE = Decimal("0.5")   # за время отключения хоть одна полка теплеет больше чем на 0,5 °C
ROOM_NORM = (Decimal(15), Decimal(25), Decimal(65))
MODES = {"2-8": (Decimal(2), Decimal(8)), "8-15": (Decimal(8), Decimal(15))}
DEVIATIONS = "отклонения.xlsx"
INFO = "сборка.json"
WARM, COLD = db.SEASONS
_CODE = re.compile(r"^[AaАа]\s*(\d+)")


def default_templates() -> Path:
    return Path(os.environ.get("TEMPLATES_DIR") or PROJECT / "шаблоны")


def templates_for(season: str) -> tuple[str, str]:
    """Шаблоны Word режима; готовые документы называются так же, как в комплектах заказчика."""
    return f"отчет тестирования на {season}.docx", f"Протокол тестирования на {season}.docx"


def doc_names(season: str) -> tuple[str, str, str]:
    return (*templates_for(season), DEVIATIONS)


def season_of(v: dict) -> str:
    return v.get("season") if v.get("season") in db.SEASONS else WARM


def height_str(h) -> str:
    """1.6 → «1,6», 2 → «2,0» (в отчёте высота — подстрочная часть «А1 1,6»)."""
    if h is None:
        return ""
    s = f"{h:g}"
    return (s if "." in s else s + ".0").replace(".", ",")


@dataclass
class BuildResult:
    folder: Path
    problems: list[str]                       # без этого собрать нельзя
    warnings: list[str] = field(default_factory=list)
    proc: Processed | None = None


@dataclass
class _Source:
    visit: Visit | None
    files: list[tuple[str, Path]]             # (имя файла, путь в files/)
    tests: dict[str, tuple[datetime | None, datetime | None]]   # холодильник → (выкл, вкл) по плану
    problems: list[str]
    warnings: list[str]
    season: str = WARM


def _dt(s: str) -> datetime | None:
    return datetime.strptime(s[:16], db.DT) if s else None


def _dec(x) -> Decimal | None:
    return None if x is None else Decimal(str(x))


def ru_duration(minutes: int) -> str:
    """90 → «1 часа 30 минут» (после «в течение»)."""
    def gen(n, one, many):
        return f"{n} {one if n % 10 == 1 and n % 100 != 11 else many}"
    h, m = divmod(int(minutes), 60)
    parts = [gen(h, "часа", "часов")] if h else []
    if m or not h:
        parts.append(gen(m, "минуты", "минут"))
    return " ".join(parts)


def visit_label(v: dict) -> str:
    """Название для имён файлов и папок архива."""
    s = re.sub(r'[\\/:*?"<>|]+', " ", v.get("name") or "").strip()
    return re.sub(r"\s+", " ", s) or f"Аптека {v['id']}"


# ---------- карточка аптеки → данные выезда ядра ----------

def _source(conn, visit_id: int, files_dir: Path) -> _Source:
    v = db.get_visit(conn, visit_id)
    if v is None:
        raise LookupError(visit_id)
    problems, warnings, files, tests = [], [], [], {}
    season = season_of(v)
    cold = season == COLD
    if not v["name"].strip():
        problems.append("Не указано наименование организации.")

    def link(row, logger: str) -> str:
        """Прикрепляет файл точки; номер логгера для ядра — из файла (он точнее тетради)."""
        if not row["file_id"]:
            return logger
        f = conn.execute("SELECT name, stored, logger FROM files WHERE id=?", (row["file_id"],)).fetchone()
        files.append((f["name"], Path(files_dir) / f["stored"]))
        return f["logger"] or logger

    rooms, names = [], {}
    for i, r in enumerate(v["rooms"], 1):
        name = r["name"].strip()
        if not name:
            problems.append(f"Помещение {i}: не указано название.")
        pts, top = [], 0
        for p in r["points"]:
            code = p["code"].strip()
            if not (code or p["logger"] or p["file_id"]):
                continue  # пустая строка
            if m := _CODE.match(code):
                top = max(top, int(m.group(1)))
            name_ = " ".join(x for x in (code, height_str(p["height"])) if x) or NA
            pts.append(Point(name=name_, logger=link(p, p["logger"]),
                             installed=_dt(p["installed_at"]), t_thermometer=_dec(r["t_install"]),
                             ref=f"p:{p['id']}"))
        lo, hi, rh = ROOM_NORM
        room = Room(name=name or f"Помещение {i}", kind="помещение", t_min=lo, t_max=hi, rh_max=rh,
                    points=pts, days=ROOM_DAYS)
        rooms.append(room)
        names[r["id"]] = (room, top)

    fridges: dict[int | None, list[Room]] = {}
    counters = {rid: top for rid, (_, top) in names.items()}
    counters[None] = 0
    fridge_lines = []
    for f in sorted(v["fridges"], key=lambda f: (f["number"] is None, f["number"] or 0, f["id"])):
        if cold:
            # на холодное холодильники не тестируются, в протоколе они только в перечне оборудования
            if f["number"]:
                fridge_lines.append(f"Холодильник №{f['number']} {f['model'].strip() or NA}"
                                    + (f", серийный номер {f['serial'].strip()}" if f["serial"].strip() else "")
                                    + ", используют для хранения лекарственных препаратов.")
            continue
        if not f["number"]:
            problems.append("Холодильник без номера: укажите номер.")
            continue
        name = f"Холодильник №{f['number']}"
        if f["mode"] not in MODES:
            problems.append(f"{name}: не выбран режим по приказу (2–8 или 8–15).")
        lo, hi = MODES.get(f["mode"], (None, None))
        off, on = _dt(f["test_off"]), _dt(f["test_on"])
        tests[name] = (off, on)
        parent = f["room_id"] if f["room_id"] in names else None
        pts = []
        for s in f["shelves"]:
            if not (s["shelf"] or s["logger"] or s["file_id"]):
                continue
            counters[parent] += 1
            installed = _dt(s["installed_at"])
            pt = Point(
                name=f"А{counters[parent]}" + (f"-п{s['shelf']}" if s["shelf"] else ""),
                logger=link(s, s["logger"]), installed=installed, t_thermometer=_dec(f["t_thermometer"]),
                shelf=str(s["shelf"] or ""), ref=f"s:{s['id']}")
            pts.append(pt)
        fridges.setdefault(parent, []).append(Room(
            name=name, kind="холодильник", t_min=lo, t_max=hi, rh_max=None, points=pts,
            parent=names[parent][0].name if parent else "", model=f["model"], serial=f["serial"],
            days=FRIDGE_DAYS))

    ordered = []
    for rid, (room, _) in names.items():          # помещение, за ним его холодильники
        ordered += [room] + fridges.get(rid, [])
    ordered += fridges.get(None, [])

    equipment = [
        f"Кондиционер {r['ac_model'].strip()}" + (f" ({r['ac_type']})" if r["ac_type"] else "")
        + " предназначен для поддержания оптимальных климатических условий в помещениях хранения ЛС и МИ (1 шт.)."
        for r in v["rooms"] if r["ac_model"].strip()]
    org = v["name"].strip()
    title = re.sub(r"^аптека\s+", "", org, flags=re.I)
    visit = Visit(
        org_name=org, org_type="Аптека", title_name=title, address=v["address"].strip(),
        representative=v["representative"].strip(), contract="", report_date=db.now().date(),
        days=ROOM_DAYS, rooms=ordered, extra={"организация": {"оборудование": fridge_lines + equipment}})
    return _Source(visit, files, tests, problems, warnings, season)


def check(conn, visit_id: int) -> list[str]:
    """Чего не хватает, чтобы собрать документы (для экрана аптеки)."""
    return _source(conn, visit_id, Path(".")).problems


# ---------- тест на отключение холодильника ----------

def _temps(po: PointOut):
    """Замеры температуры по времени, без сбоев логгера."""
    return sorted((r for r in po.file.records if r.temp is not None and not failed_t(r.temp)), key=lambda r: r.ts)


def _off_test_point(po: PointOut, lo, hi, off: datetime, on: datetime) -> tuple[int | None, int | None]:
    """→ (сохранение, нагнетание) в минутах по одному логгеру; None — данных не хватает.
    Как у коллег: сохранение — до последнего замера в норме перед первым замером вне нормы,
    нагнетание — до последнего замера вне нормы после «Включить»."""
    recs = _temps(po)
    during = [r for r in recs if off <= r.ts < on]
    after = [r for r in recs if r.ts >= on]
    if not during or not after:
        return None, None
    out = lambda r: r.temp < lo or r.temp > hi
    minutes = lambda d: max(0, int(d.total_seconds() // 60))
    i = next((k for k, r in enumerate(during) if out(r)), None)
    hold = minutes((during[i - 1].ts if i else off) - off) if i is not None else minutes(on - off)
    if i is None and not out(after[0]):
        return hold, 0                           # температура из нормы не выходила
    j = next((k for k, r in enumerate(after) if not out(r)), None)
    if j is None:
        return hold, None
    return hold, minutes(after[j - 1].ts - on) if j else 0


def _off_visible(pos: list[PointOut], off: datetime, on: datetime) -> bool:
    """Видно ли отключение: хоть одна полка за время «Выключить … Включить» потеплела больше чем на 0,5 °C."""
    for po in pos:
        recs = _temps(po)
        base = [r.temp for r in recs if r.ts <= off]
        during = [r.temp for r in recs if off <= r.ts <= on]
        if not base or not during or max(during) - base[-1] > OFF_VISIBLE:
            return True
    return False


def _off_tests(src: _Source, proc: Processed) -> list[str]:
    warnings = []
    for room in proc.visit.rooms:
        if not room.is_fridge or room.t_min is None:
            continue
        off, on = src.tests.get(room.name, (None, None))
        if not (off and on) or on <= off:
            warnings.append(f"{room.name}: не указано время теста на отключение (Выключить и Включить) — в отчёте «н/д».")
            continue
        pos = [po for po in proc.room_points(room) if po.file]
        res = [_off_test_point(po, room.t_min, room.t_max, off, on) for po in pos]
        holds, recs = [h for h, _ in res], [r for _, r in res]
        hold = min(holds) if holds and None not in holds else None      # худшая полка
        rec = max(recs) if recs and None not in recs else None
        room.hold_time = ru_duration(hold) if hold is not None else ""
        room.recovery_time = ru_duration(rec) if rec is not None else ""
        proc.journal.append(
            f"{room.name}: тест на отключение по плану {off:%d.%m.%Y %H:%M} – {on:%d.%m.%Y %H:%M}. "
            f"Сохранение: {room.hold_time or NA}, нагнетание: {room.recovery_time or NA} "
            f"(по логгерам: {', '.join(po.point.logger for po in pos) or 'нет файлов'}).")
        if hold is None or rec is None:
            warnings.append(_off_reason(room, pos, res, off, on))
        elif pos and not _off_visible(pos, off, on):
            warnings.append(
                f"{room.name}: отключение не видно в данных — с {off:%d.%m %H:%M} по {on:%d.%m %H:%M} температура "
                f"на полках почти не менялась. Похоже, холодильник не выключали: нужен повтор теста "
                f"(или данные этой марки из прошлого комплекта).")
    return warnings


def _mark_off_test(src: _Source, proc: Processed) -> None:
    """Выход за норму, начавшийся между «Выключить» и «Включить», — это сам тест на отключение:
    в отчёт идут время сохранения и нагнетания, а не строка в разделе «Отклонения».
    В отклонения.xlsx он остаётся строкой «Тест на отключение»."""
    for d in proc.deviations:
        off, on = src.tests.get(d.room, (None, None))
        if d.kind == "Выход за норму" and off and on and d.start and off <= d.start < on:
            d.kind = "Тест на отключение"
            d.details = (f"Выход за норму во время отключения по тесту ({off:%d.%m.%Y %H:%M} – {on:%d.%m.%Y %H:%M}); "
                         f"в отчёте — время сохранения и нагнетания. " + d.details).strip()


def _off_reason(room, pos: list[PointOut], res, off: datetime, on: datetime) -> str:
    """Почему время теста на отключение «н/д» — словами, с тем, что поправить."""
    if not pos:
        return f"{room.name}: у полок нет файлов логгеров — время теста на отключение в отчёте «н/д»."
    if any(h is None for h, _ in res):
        ts = [r.ts for po in pos for r in po.file.records]
        return (f"{room.name}: окно теста на отключение {off:%d.%m.%Y %H:%M} – {on:%d.%m.%Y %H:%M} "
                f"не попадает в период файлов ({min(ts):%d.%m.%Y %H:%M} – {max(ts):%d.%m.%Y %H:%M}) — "
                f"проверьте «Выключить» и «Включить». Время в отчёте «н/д».")
    stuck = ", ".join(po.point.logger for po, (_, r) in zip(pos, res) if r is None)
    return (f"{room.name}: после «Включить» температура не вернулась в норму +{room.t_min:g}…+{room.t_max:g} °C "
            f"до конца файла (логгер {stuck}) — проверьте режим холодильника по приказу (2–8 или 8–15) "
            f"и время теста. Время нагнетания в отчёте «н/д».")


# ---------- «Проверить перед отправкой» ----------

def out_of_norm(proc: Processed, report_marks: list[list[str]]) -> list[list[str]]:
    """Красный список «Проверить перед отправкой»: [где, цифра, при норме …].
    Сначала итоговые цифры отчёта (красные ячейки), потом выходы за норму в мониторинге (Приложение В)."""
    out = [list(m) for m in report_marks]
    for d in proc.deviations:
        if d.in_report:
            what = ", влажность" if d.details.startswith("Влажн") else ""
            out.append([f"{d.room}, {d.point}{what} (логгер {d.logger})", f"до {d.extreme}",
                        f"при норме {d.norm}: {d.start:%d.%m %H:%M} – {d.end:%d.%m %H:%M}, {zamer(d.count)} "
                        f"— в мониторинге красным"])
    return out


def check_list(proc: Processed, red: bool) -> list[str]:
    """Остальное «Проверить перед отправкой»: сбои логгера, раннее снятие. red — есть цифры вне нормы."""
    out = []
    span = lambda d: f"{d.start:%d.%m %H:%M} – {d.end:%d.%m %H:%M}"
    for d in proc.deviations:
        if d.kind == "Сбой логгера":
            out.append(f"{d.room}, {d.point} (логгер {d.logger}): сбой логгера {span(d)}, {zamer(d.count)} "
                       f"с невозможными значениями ({d.extreme}). В средние отчёта не взяты, в мониторинге стоят "
                       f"как в файле.")
    out += removal_hints(proc)
    if red:
        out.append("Текст отчёта — как в образце («не превышает допустимые нормы», «в требуемых пределах», "
                   "«проведенным успешно»). Где цифры красные, допишите текст сами.")
    return out


# ---------- схема помещений и рекомендации ----------

def fridge_legend(f: dict) -> str:
    """Строка «Обозначений» для холодильника: «холодильник №1 (от +2 до +8°С)»."""
    lo_hi = MODES.get(f.get("mode") or "")
    s = f"холодильник №{f['number']}" if f.get("number") else "холодильник"
    return s + (f" (от +{lo_hi[0]:g} до +{lo_hi[1]:g}°С)" if lo_hi else "")


def _flagged(conn, visit_id: int) -> set[str]:
    """Точки и полки, отмеченные ★ на экране «Схема»: {«p:12», «s:5»}."""
    rows = conn.execute(
        """SELECT 'p:' || p.id FROM points p JOIN rooms r ON p.room_id=r.id WHERE r.visit_id=? AND p.recommended=1
           UNION SELECT 's:' || s.id FROM shelves s JOIN fridges f ON s.fridge_id=f.id
           WHERE f.visit_id=? AND s.recommended=1""", (visit_id, visit_id))
    return {r[0] for r in rows}


def recommended(proc: Processed, flagged: set[str]) -> list[tuple[Room, Point, bool]]:
    """Рекомендованная точка каждого помещения и холодильника → [(помещение, точка, выбрал ли сайт)].
    Отмеченная ★ — она; иначе сайт берёт по цифрам точку, у которой средняя температура ближе всех
    к границе нормы (летом самая тёплая, зимой самая холодная). Без данных — не выбирается."""
    out = []
    for room in proc.visit.rooms:
        pos = proc.room_points(room)
        mine = next((po for po in pos if po.point.ref in flagged), None)
        if mine:
            out.append((room, mine.point, False))
            continue
        best = None
        for po in pos:
            st = po.result.total if po.result else None
            if st is None or st.t_mean is None or room.t_min is None or room.t_max is None:
                continue
            margin = min(st.t_mean - room.t_min, room.t_max - st.t_mean)
            if best is None or margin < best[0]:
                best = (margin, po.point)
        if best:
            out.append((room, best[1], True))
    return out


def recommendation_text(room: Room, pt: Point) -> str:
    """Строка раздела «Рекомендации», как у коллег."""
    if room.is_fridge:
        where = "в " + room.name.replace("Холодильник", "холодильнике", 1)
        shelf = f"на {scheme.ordinal(int(pt.shelf))} полке" if pt.shelf.isdigit() else f"в точке {pt.name}"
        return f"{where} – 1 прибор для измерения параметров воздуха {shelf}"
    zone = "в зоне хранения" if "торгов" in room.name.lower() else "в помещении хранения"
    return f"{zone} – приборы для измерения параметров воздуха в точке {pt.name}"


def scheme_labels(rooms: list[Room], picks=None) -> dict[str, scheme.Label]:
    """Подписи точек на схеме: протокол — все точки; отчёт (picks) — только рекомендованные."""
    if picks is None:
        return {pt.ref: scheme.label_of(pt.name, pt.shelf) for r in rooms for pt in r.points if pt.ref}
    return {pt.ref: scheme.label_of(pt.name, pt.shelf, report=True) for _, pt, _ in picks if pt.ref}


def _lower_first(s: str) -> str:
    return s[:1].lower() + s[1:]


def _apply_scheme(v: dict, rooms: list[Room], picks, base: bytes, meta: dict, out: Path,
                  docs: tuple[str, str]) -> list[str]:
    """Схема в Приложение А отчёта и протокола + картинки схем рядом. → замечания."""
    warnings = []
    markers = meta.get("markers", [])
    placed = {m["ref"] for m in markers}
    missing = [pt.name for r in rooms for pt in r.points if pt.ref and pt.ref not in placed]
    if missing:
        warnings.append(f"На схеме нет точек: {', '.join(missing)} — поставьте их на экране «Схема».")
    fridges = {f["id"]: f for f in v["fridges"]}
    legend = []
    for e in sorted(meta.get("legend", []), key=lambda e: e["num"]):
        text = fridge_legend(fridges[e["ref"]]) if e["type"] == "fridge" and e.get("ref") in fridges else e["text"]
        if text:
            legend.append(f"{e['num']} – {text}")
    names = {r["id"]: r["name"].strip() or f"Помещение {i}" for i, r in enumerate(v["rooms"], 1)}
    order = [scheme.roman(i) for i in range(1, 40)]
    romans = {}
    for r in meta.get("romans", []):
        if r["room_id"] in names and r["numeral"] in order:
            romans.setdefault(r["numeral"], _lower_first(names[r["room_id"]]))
    romans = sorted(romans.items(), key=lambda x: order.index(x[0]))
    report_name, protocol_name = docs
    for name, labels, picture in ((protocol_name, scheme_labels(rooms), "Схема протокол.png"),
                                  (report_name, scheme_labels(rooms, picks), "Схема отчет.png")):
        drawn = [labels[m["ref"]] for m in markers if m["ref"] in labels]
        heights = list(dict.fromkeys(lb.sub for lb in drawn if lb.sub))
        png = scheme.render(base, markers, labels)
        try:
            scheme.apply_to_docx(out / name, png, legend, meta.get("ac", False), heights,
                                 any(not lb.oval for lb in drawn), romans)
        except LookupError as e:
            warnings.append(f"{name}: схема не вставлена — {e}.")
        (out / picture).write_bytes(png)
    if not scheme.font_found():
        warnings.append("Не найден шрифт Times New Roman (или Liberation Serif): подписи точек на схеме "
                        "нарисованы простым шрифтом. На сервере поставьте пакет fonts-liberation.")
    return warnings


def _copy_logs(src: _Source, logs: Path) -> None:
    for name, path in src.files:
        dest = logs / name
        k = 1
        while dest.exists():
            k += 1
            dest = logs / f"{Path(name).stem} ({k}){Path(name).suffix}"
        shutil.copyfile(path, dest)


def scheme_preview(conn, visit_id: int, which: str, files_dir: Path, schemes_root: Path) -> bytes | None:
    """Картинка схемы, как она встанет в протокол (все точки) или в отчёт (рекомендованные)."""
    sch = schemes.for_build(conn, schemes_root, visit_id)
    if sch is None:
        return None
    base, meta = sch
    src = _source(conn, visit_id, files_dir)
    if which == "protocol":
        return scheme.render(base, meta.get("markers", []), scheme_labels(src.visit.rooms))
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        _copy_logs(src, logs)
        proc = process(src.visit, logs)
    picks = recommended(proc, _flagged(conn, visit_id))
    return scheme.render(base, meta.get("markers", []), scheme_labels(proc.visit.rooms, picks))


# ---------- сборка ----------

def build_visit(conn, visit_id: int, files_dir: Path, templates: Path, out_root: Path,
                schemes_root: Path | None = None) -> BuildResult:
    folder = Path(out_root) / f"visit-{visit_id}"
    schemes_root = Path(schemes_root) if schemes_root else Path(files_dir).parent / "schemes"
    src = _source(conn, visit_id, files_dir)
    templates = Path(templates)
    names = doc_names(src.season)
    report_tpl, protocol_tpl = templates_for(src.season)   # готовые документы называются как шаблоны
    for t in (report_tpl, protocol_tpl):
        if not (templates / t).exists():
            src.problems.append(f"Нет шаблона «{t}» в папке {templates}.")
    if src.problems:
        return BuildResult(folder, src.problems)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        logs, out = tmp / "логгеры", tmp / "документы"
        logs.mkdir(); out.mkdir()
        _copy_logs(src, logs)
        proc = process(src.visit, logs)
        # рекомендации по размещению приборов: точка со ★ или выбранная сайтом по цифрам
        picks = recommended(proc, _flagged(conn, visit_id))
        for room, pt, _ in picks:
            if not room.recommendation:
                room.recommendation = recommendation_text(room, pt)
        auto = [f"{room.name} — {pt.name}" for room, pt, by_site in picks if by_site]
        _mark_off_test(src, proc)
        warnings = src.warnings + _off_tests(src, proc)
        warnings += [j.replace("ОШИБКА ЧТЕНИЯ: ", "Файл не прочитан: ") for j in proc.journal if j.startswith("ОШИБКА")]
        for d in proc.deviations:
            if d.kind == "Нет файла":
                warnings.append(f"{d.room}, {d.point}: нет файла выгрузки — в отчёте «н/д», в Приложении В файла нет.")
            elif d.kind == "Нет данных":
                warnings.append(f"{d.room}, {d.point}: {d.details}")
        other = [d for d in proc.deviations if d.kind not in ("Нет файла", "Нет данных") and not d.in_report]
        if other:
            warnings.append(f"Прочих замечаний (скачки, пропуски, выход на режим и др.): {len(other)} — "
                            f"см. отклонения.xlsx.")
        # Приложение В: файл на каждую точку + исходные выгрузки, как в комплектах заказчика
        mon = write_monitoring(proc, out, src.tests)
        if src.files:
            shutil.copytree(logs, out / MON_FOLDER / "логгеры")
        write_deviation_log(proc, out / DEVIATIONS)
        report = ReportBuilder(templates / report_tpl, proc)
        report.save(out / report_tpl)
        ProtocolBuilder(templates / protocol_tpl, proc).save(out / protocol_tpl)
        sch = schemes.for_build(conn, schemes_root, visit_id)
        if sch:
            warnings += _apply_scheme(db.get_visit(conn, visit_id), proc.visit.rooms, picks, *sch, out,
                                      (report_tpl, protocol_tpl))
        else:
            warnings.append("Схема помещений не нарисована: в Приложении А протокола и отчёта осталась картинка "
                            "из шаблона. Нарисуйте схему на экране «Схема».")
        red = out_of_norm(proc, report.marks)
        check = check_list(proc, bool(red))
        if auto:
            check.append("Рекомендованные точки сайт выбрал по цифрам (ближе всех к границе нормы): "
                         + "; ".join(auto) + ". Поменять — звёздочкой на экране «Схема».")
        (out / INFO).write_text(json.dumps({
            "собрано": db.now().strftime(db.DT), "режим": src.season, "документы": list(names),
            "мониторинг": [m.path.as_posix() for m in mon], "замечания": warnings,
            "вне нормы": red, "проверить": check,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        if folder.exists():
            shutil.rmtree(folder)              # старая сборка (в т.ч. другого режима) не смешивается с новой
        folder.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(out, folder)
    return BuildResult(folder, [], warnings, proc)


def last_build(out_root: Path, visit_id: int) -> dict | None:
    """Последняя сборка аптеки: {"собрано", "режим", "документы", "мониторинг", "замечания", "вне нормы", "проверить"}."""
    p = Path(out_root) / f"visit-{visit_id}" / INFO
    if not p.exists():
        return None
    info = json.loads(p.read_text(encoding="utf-8"))
    info.setdefault("документы", [n for n in ("Отчет.docx", "Протокол.docx", DEVIATIONS) if (p.parent / n).exists()])
    info.setdefault("мониторинг", [])
    info.setdefault("проверить", [])
    info.setdefault("вне нормы", [])          # сборки до красного списка
    return info


def package_name(v: dict) -> str:
    """Папка комплекта, как у заказчика: «ИП Ромашка на теплое»."""
    return f"{visit_label(v)} на {season_of(v)}"


def add_package(z, folder: Path, prefix: str) -> None:
    """Кладёт собранный комплект в zip-архив под папкой prefix (без служебного сборка.json)."""
    for f in sorted(Path(folder).rglob("*")):
        if f.is_file() and f.name != INFO:
            z.write(f, f"{prefix}/{f.relative_to(folder).as_posix()}")
