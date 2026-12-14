"""Отчёт Word по шаблону «отчет тестирования на теплое.docx».

Шаблон не меняется: берём из него строки-образцы и собираем таблицы заново
под число суток, помещений и точек. Числа — только фактические (после окна и округления).
Итоговая цифра вне нормы (среднее в таблице, «от … до …» в тексте) — красная, сама цифра не меняется.
Текст выводов — как в образце; причину и корректирующее действие оператор пишет сам.

deviations=True — прежний режим для Telegram-бота и CLI: раздел «Отклонения и корректирующие действия»
с причинами из отклонения.xlsx и примечания на полях (Рецензирование → Удалить все примечания).
"""
from __future__ import annotations

import copy
import re
from decimal import Decimal
from pathlib import Path

import docx
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import RGBColor
from docx.text.run import Run

from .calc import fmt
from .docxutil import NA, RED, cells, point_parts, remove, row_text, set_cell, set_par, norm_text
from .process import Processed, zamer
from .visit import Room

DAYS_WORD = {1: "одних", 2: "двух", 3: "трех", 4: "четырех", 5: "пяти", 6: "шести", 7: "семи"}
MARK_FILL, MARK_INK = "FFC7CE", RED
AUTHOR, INITIALS = "Сайт картирования", "СК"
# элементы w:tcPr, которые по схеме идут после w:shd
_AFTER_SHD = {qn(f"w:{t}") for t in ("noWrap", "tcMar", "textDirection", "tcFitText", "vAlign", "hideMark",
                                    "headers", "cellIns", "cellDel", "cellMerge", "tcPrChange")}


def _p(x, plus=True):
    return fmt(x, plus=plus)


def _rh_norm(room: Room) -> str:
    return f"Не более {room.rh_max:g}" if room.rh_max is not None else "-"


def _fridge_word(name: str) -> str:
    return name.replace("Холодильник", "холодильнике").replace(" на режим ", " на режиме ")


def _out(x, lo, hi) -> bool:
    return x is not None and ((lo is not None and x < lo) or (hi is not None and x > hi))


def _mark_cell(tc) -> None:
    """Красная заливка и красные цифры в ячейке таблицы (сама цифра не меняется)."""
    tcPr = tc.find(qn("w:tcPr"))
    if tcPr is None:
        tcPr = OxmlElement("w:tcPr"); tc.insert(0, tcPr)
    shd = tcPr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        nxt = next((ch for ch in tcPr if ch.tag in _AFTER_SHD), None)
        nxt.addprevious(shd) if nxt is not None else tcPr.append(shd)
    shd.set(qn("w:val"), "clear"); shd.set(qn("w:color"), "auto"); shd.set(qn("w:fill"), MARK_FILL)
    for r in tc.iter(qn("w:r")):
        Run(r, None).font.color.rgb = RGBColor.from_string(MARK_INK)


def _num(x, lo, hi, plus=True) -> tuple:
    """Цифра для текста отчёта; вне нормы — красная."""
    return _p(x, plus), {"red": _out(x, lo, hi)}


def _deg(x) -> str:
    return f"+{x:g}" if x >= 0 else f"{x:g}"


def _with_heights(text: str) -> list:
    """«… в точке А1 1,6» → «А1» + подстрочное «1,6», как в шаблоне («А11,6»)."""
    parts, pos = [], 0
    for m in re.finditer(r"([АA]\d+)\s(\d+,\d+)", text):
        parts += [(text[pos:m.end(1)], {}), (m.group(2), {"sub": True})]
        pos = m.end()
    parts.append((text[pos:], {}))
    return [p for p in parts if p[0]]


def _summary_like_template(el, modes: list) -> None:
    """Абзац вывода «По результатам…» из образца как есть (со значками градуса образца).
    В образце «на теплое» перечислены режимы холодильников «+2…+8°С, +8…+15°С» — оставляем режимы
    этой аптеки, без холодильников — без этой части. Другой текст образца не трогаем."""
    runs = el.findall(qn("w:r"))
    txt = lambda r: "".join(t.text or "" for t in r.findall(qn("w:t")))
    i = next((k for k, r in enumerate(runs) if txt(r).startswith(", температура в холодильниках")), None)
    j = next((k for k, r in enumerate(runs) if i is not None and k > i and txt(r).startswith(".")), None)
    k8 = next((k for k, r in enumerate(runs) if j is not None and i < k < j and txt(r).startswith(", +8…+15")), None)
    if k8 is None:
        return                                  # образец «на холодное» или другой текст — как есть
    two, eight = (2, 8) in modes, (8, 15) in modes
    if two and eight:
        return
    if not two and not eight:
        drop = runs[i:j]
    else:
        drop = runs[k8:j]
        if eight:                               # только +8…+15
            t = runs[i].find(qn("w:t"))
            t.text = t.text.replace("+2…+8", "+8…+15")
    for r in drop:
        el.remove(r)


def _empty_like(el):
    """Пустой абзац с оформлением образца (в шаблоне «на холодное» пустых абзацев между разделами нет)."""
    el = copy.deepcopy(el)
    set_par(el, "")
    return el


class ReportBuilder:
    def __init__(self, template: str | Path, proc: Processed, deviations: bool = False):
        self.doc = docx.Document(str(template))
        self.proc = proc
        self.v = proc.visit
        self.deviations = deviations            # прежний режим бота: раздел «Отклонения» и примечания
        self.warnings: list[str] = []
        self.marks: list[list[str]] = []        # [где, цифра, при норме …] — красные ячейки, для сайта
        self._notes: list[tuple] = []          # (элемент, текст примечания на полях)
        self._dev_head = None
        self.notes = 0                          # сколько примечаний о выходах за норму в готовом отчёте

    # ---------------- таблицы результатов ----------------
    def _find_tables(self):
        body = self.doc.element.body
        tbls = [el for el in body if el.tag == qn("w:tbl")]
        head = next(t for t in tbls if "Место проведения измерений" in "".join(t.itertext()))
        i = list(body).index(head)
        seq = []
        for el in list(body)[i + 1:]:
            if el.tag != qn("w:tbl"):
                break
            seq.append(el)
        return head, seq

    def build_tables(self):
        head, seq = self._find_tables()
        data_tbls = [t for t in seq if any(row_text(r).startswith("Точка") for r in t.findall(qn("w:tr")))]
        title_tbls = [t for t in seq if t not in data_tbls]
        rows1 = data_tbls[0].findall(qn("w:tr"))
        proto = {}
        for r in rows1:
            txt = row_text(r)
            c = cells(r)
            if len(c) == 1 and "room" not in proto:
                proto["room"] = r
            elif txt.startswith("Точка") and len(c) >= 5:
                key = "pt_rh" if any(ch.isdigit() for ch in "".join(c[3].itertext())) else "pt"
                proto.setdefault(key, r)
            elif txt.startswith("Ср.") and "avg" not in proto:
                proto["avg"] = r
        for r in data_tbls[-1].findall(qn("w:tr")):
            if len(cells(r)) == 1 and "сутки" in row_text(r):
                proto["inner_day"] = r
                break
        proto.setdefault("inner_day", head.findall(qn("w:tr"))[-1])
        proto = {k: copy.deepcopy(v) for k, v in proto.items()}
        title_proto = copy.deepcopy(title_tbls[0])
        data_proto = copy.deepcopy(data_tbls[0])
        for r in data_proto.findall(qn("w:tr")):
            data_proto.remove(r)

        # строка «1 сутки» в шапке
        day_row = head.findall(qn("w:tr"))[-1]
        if "сутки" in row_text(day_row):
            set_cell(cells(day_row)[0], "1 сутки")

        anchor = head
        for t in seq:
            remove(t)
        regular = [r for r in self.v.rooms if not r.separate_section]
        separate = [r for r in self.v.rooms if r.separate_section]
        for d in range(self.v.days):
            if d > 0:
                tt = copy.deepcopy(title_proto)
                set_cell(cells(tt.find(qn("w:tr")))[0], f"{d + 1} сутки")
                anchor.addnext(tt); anchor = tt
            dt = copy.deepcopy(data_proto)
            for room in regular:
                if d < self.proc.room_days(room):  # у кого суток меньше, в таблице этих суток его нет
                    self._room_rows(dt, proto, room, d)
            if d == self.v.days - 1:
                for room in separate:
                    r = copy.deepcopy(proto["room"]); set_cell(cells(r)[0], room.name); dt.append(r)
                    for dd in range(self.v.days):
                        r = copy.deepcopy(proto["inner_day"]); set_cell(cells(r)[0], f"{dd + 1} сутки"); dt.append(r)
                        self._room_rows(dt, proto, room, dd, with_title=False)
            anchor.addnext(dt); anchor = dt

    def _room_rows(self, tbl, proto, room: Room, d: int, with_title=True):
        if with_title:
            r = copy.deepcopy(proto["room"]); set_cell(cells(r)[0], room.name); tbl.append(r)
        rh = (not room.is_fridge) and room.rh_max is not None
        for po in self.proc.room_points(room):
            r = copy.deepcopy(proto["pt_rh" if rh else "pt"])
            c = cells(r)
            set_cell(c[0], point_parts(po.point.name))
            t = self.proc.day_value(po, d, "t_mean")
            set_cell(c[1], fmt(t))
            if _out(t, room.t_min, room.t_max):
                self._mark(c[1], f"{room.name}, {po.point.name}, {d + 1} сутки", f"{fmt(t, plus=True)} °C",
                           self._t_norm(room))
            set_cell(c[2], room.norm_t)
            if rh:
                has = po.file is not None and po.file.has_humidity
                h = self.proc.day_value(po, d, "h_mean") if has else None
                set_cell(c[3], fmt(self.proc.day_value(po, d, "h_mean")) if (has or po.file is None) else "-")
                if _out(h, None, room.rh_max):
                    self._mark(c[3], f"{room.name}, {po.point.name}, {d + 1} сутки, влажность", f"{fmt(h)} %",
                               f"не более {room.rh_max:g} %")
                set_cell(c[4], _rh_norm(room))
            else:
                set_cell(c[3], "-"); set_cell(c[4], "-")
            tbl.append(r)
        if room.has_avg:
            r = copy.deepcopy(proto["avg"]); c = cells(r)
            set_cell(c[0], "Ср.")
            avg = self.proc.room_avg(room, d)
            set_cell(c[1], fmt(avg))
            if _out(avg, room.t_min, room.t_max):
                self._mark(c[1], f"{room.name}, среднее по помещению, {d + 1} сутки", f"{fmt(avg, plus=True)} °C",
                           self._t_norm(room))
            set_cell(c[2], room.norm_t)
            set_cell(c[3], fmt(None) if False else ("-" if not rh else NA))
            set_cell(c[4], "-" if not rh else _rh_norm(room))
            tbl.append(r)

    @staticmethod
    def _t_norm(room: Room) -> str:
        return f"{_deg(room.t_min)}…{_deg(room.t_max)} °C"

    def _mark(self, tc, where: str, value: str, norm: str) -> None:
        """Красная ячейка (цифра та же) + строка для красного списка сайта."""
        _mark_cell(tc)
        self.marks.append([where, value, f"при норме {norm} — в отчёте красным"])
        if self.deviations:
            self._notes.append((tc, f"Вне нормы: {where} — {value} при норме {norm}. "
                                    f"Это цифра логгера, сайт её не менял."))

    # ---------------- текст ----------------
    def _pars(self):
        return list(self.doc.paragraphs)

    def _find(self, start: str, after=None):
        ps = self._pars()
        i0 = 0
        if after is not None:
            i0 = next(i for i, p in enumerate(ps) if p._p is after._p) + 1
        for p in ps[i0:]:
            if p.text.strip().startswith(start):
                return p
        raise KeyError(f"В шаблоне не найден абзац «{start}…»")

    def _between(self, a, b):
        out, on = [], False
        for el in list(self.doc.element.body):
            if el is a._p:
                on = True; continue
            if el is b._p:
                break
            if on:
                out.append(el)
        return out

    def _point_range(self, po, what):
        vals = [getattr(s, what) for s in po.result.days] if po.result else [None]
        if any(v is None for v in vals):
            return None, None
        return min(vals), max(vals)

    def _ranges(self, room: Room, what: str, lo_norm, hi_norm, plus: bool, unit: str) -> list:
        """«в точке А1 1,6 составляет от +21,0 до +26,0 °С, в точке …»: высота подстрочная, цифра вне нормы красная."""
        out = []
        for i, po in enumerate(self.proc.room_points(room)):
            lo, hi = self._point_range(po, what)
            out += _with_heights(f"{', ' if i else ''}в точке {po.point.name} составляет от ")
            out += [_num(lo, lo_norm, hi_norm, plus), (" до ", {}), _num(hi, lo_norm, hi_norm, plus), (f" {unit}", {})]
        return out

    def _room_sentence(self, room: Room, end: str = ";") -> list:
        s = [("- " + (room.remark.rstrip(". ") + ". " if room.remark else ""), {})]
        s += [("Измеренная средняя температура помещения ", {})]
        s += self._ranges(room, "t_mean", room.t_min, room.t_max, True, "°С")
        s += [(f" при норме +{room.t_min:g}…+{room.t_max:g} °С.", {})]
        if room.rh_max is not None and self.proc.room_points(room):
            s += [(" Относительная влажность ", {})]
            s += self._ranges(room, "h_mean", None, room.rh_max, False, "%")
            s += [(f" при норме не более {room.rh_max:g} %", {})]
        else:
            end = ""
        return s + [(end, {})]

    def _fridge_sentence(self, room: Room) -> list:
        avgs = [self.proc.room_avg(room, d) for d in range(self.proc.room_days(room))]
        if any(a is None for a in avgs):
            lo = hi = None
        else:
            lo, hi = min(avgs), max(avgs)
        names = " и ".join(po.point.name for po in self.proc.room_points(room))
        return [(f"- Температура в {_fridge_word(room.name)} колеблется от ", {}), _num(lo, room.t_min, room.t_max),
                (" до ", {}), _num(hi, room.t_min, room.t_max),
                (f" °С при норме +{room.t_min:g}…+{room.t_max:g} °С – среднее точек {names};", {})]

    def _excursions(self, room: Room | None = None):
        return [d for d in self.proc.deviations if d.in_report and (room is None or d.room == room.name)]

    def _missing(self):
        return [po for po in self.proc.points if po.result is None or not po.result.records]

    def fill_text(self):
        v = self.v
        ps = self._pars()
        # заголовок
        title = next(p for p in ps[:10] if p.text.strip().startswith(v.org_type) or "«" in p.text)
        set_par(title._p, f"{v.org_type} {v.title_name}", bold=True)
        # «Мониторинг … в течение трех суток установил:»
        mon = self._find("Мониторинг температуры")
        if v.days != 3:
            set_par(mon._p, mon.text.replace("трех суток", f"{DAYS_WORD.get(v.days, v.days)} суток"))
        rec_head = self._find("Рекомендации")
        old = self._between(mon, rec_head)
        proto_head = next(el for el in old if "".join(el.itertext()).strip() and el.find(".//" + qn("w:b")) is not None)
        proto_line = next(el for el in old if "".join(el.itertext()).strip().startswith("-"))
        # обычный абзац: в шаблоне «на теплое» — «Время сохранения…», в шаблоне «на холодное» его нет
        proto_plain = next((el for el in old if "".join(el.itertext()).strip().startswith(
            ("Время сохранения", "Измеренная температура"))), proto_line)
        proto_empty = next((el for el in old if not "".join(el.itertext()).strip() and el.tag == qn("w:p")), None)
        proto_head, proto_line, proto_plain = map(copy.deepcopy, (proto_head, proto_line, proto_plain))
        proto_empty = _empty_like(proto_empty if proto_empty is not None else proto_plain)
        proto_summary = copy.deepcopy(next(el for el in old if "".join(el.itertext()).strip().startswith("По результатам")))
        # «Измеренная температура не превышает допустимые нормы.» — в образцах стоит перед выводом
        proto_ok = next((copy.deepcopy(el) for el in reversed(old)
                         if "".join(el.itertext()).strip().startswith("Измеренная температура не превышает")), None)
        for el in old:
            remove(el)

        new = [copy.deepcopy(proto_empty)]
        def add(proto, text, **kw):
            el = copy.deepcopy(proto); set_par(el, text, **kw); new.append(el)

        top = [r for r in v.rooms if not r.is_fridge]
        fridges = [r for r in v.rooms if r.is_fridge]
        orphan = [f for f in fridges if f.parent not in {r.name for r in top}]
        for room in top + ([None] if orphan else []):
            if room is not None:
                add(proto_head, room.name, bold=True)
                kids = [f for f in fridges if f.parent == room.name]
                add(proto_line, self._room_sentence(room, ";" if kids else "."))   # как в образцах
            else:
                add(proto_head, "Холодильное оборудование", bold=True)
                kids = orphan
            for f in kids:
                add(proto_line, self._fridge_sentence(f))
                if not f.separate_section:
                    add(proto_plain,
                        f"Время сохранения требуемой температуры при отключении холодильного оборудования - в течение "
                        f"{f.hold_time or NA}. Время нагнетания требуемой температуры при включении холодильного "
                        f"оборудования - в течение {f.recovery_time or NA} (Приложение В).")
                if self.deviations and self._excursions(f):
                    add(proto_plain, "Зафиксированы выходы температуры за норму – см. раздел «Отклонения и корректирующие действия».")
        if not self.deviations:
            # дальше всё как в образце: цифры вне нормы уже красные, текст оператор допишет сам
            if proto_ok is not None:
                new.append(proto_ok)
            new.append(copy.deepcopy(proto_empty))
            _summary_like_template(proto_summary, [(f.t_min, f.t_max) for f in fridges])
            new.append(proto_summary)
            new.append(copy.deepcopy(proto_empty))
        else:
            self._own_text(new, add, proto_empty, proto_head, proto_plain, proto_summary)
        anchor = mon._p
        for el in new:
            anchor.addnext(el); anchor = el
        self._recommendations(top, fridges, orphan)

    def _own_text(self, new, add, proto_empty, proto_head, proto_plain, proto_summary):
        """Прежний режим бота: свой вывод и раздел «Отклонения и корректирующие действия» с причинами."""
        new.append(copy.deepcopy(proto_empty))
        exc = self._excursions()
        miss = self._missing()
        if exc:
            summary = ("По результатам проведенной работы в ходе мониторинга зафиксированы выходы параметров за "
                       "установленные нормы (см. раздел «Отклонения и корректирующие действия»). По остальным точкам "
                       "измерения температура и влажность находились в требуемых пределах.")
        else:
            summary = ("По результатам проведенной работы выявлено, что температура и влажность в помещениях хранения "
                       "ЛС и МИ по всем точкам измерения находились в требуемых пределах.")
        if miss:
            summary += " По точкам без исходных данных (н/д) оценка не проводилась."
        summary += (" Определены критические точки для рутинного измерения температуры и влажности – выделены на "
                    "общей схеме данного отчета, Приложение А.")
        add(proto_summary, summary)

        # раздел отклонений
        add(proto_head, "Отклонения и корректирующие действия", bold=True)
        self._dev_head = new[-1]
        if not exc:
            add(proto_plain, "Выходов параметров за установленные нормы в период тестирования не зафиксировано.")
        for i, d in enumerate(exc, 1):
            what = "относительная влажность" if "Влажн" in d.details else "температура"
            n = d.details.split(":")[1].strip().split(" ")[0] if ":" in d.details else ""
            add(proto_plain,
                f"{i}. {d.room}, точка {d.point} (логгер {d.logger}): {what} достигала {d.extreme} при норме {d.norm}; "
                f"период {d.start:%d.%m.%Y %H:%M} – {d.end:%d.%m.%Y %H:%M}, замеров вне нормы подряд: {n}. "
                f"Причина: {d.cause or NA}. Корректирующее действие: {d.action or NA}.")
            self._notes.append((new[-1], f"Вне нормы по логгеру {d.logger}: {d.start:%d.%m %H:%M} – "
                                         f"{d.end:%d.%m %H:%M}, до {d.extreme} при норме {d.norm} "
                                         f"({zamer(d.count)}). Цифры логгера сайт не менял, в мониторинге "
                                         f"эти замеры красные."))
            if not (d.cause and d.action):
                self.warnings.append(f"Не заполнены причина/действие: {d.room}, {d.point}, {d.start:%d.%m %H:%M}.")
        new.append(copy.deepcopy(proto_empty))

        # вывод «считается проведенным успешно» — только если нет отклонений и пропусков
        ok = self._find("Тестирование зон температурных колебаний считается")
        if exc or miss:
            set_par(ok._p, "Результаты мониторинга температурного режима приведены ниже. Выявленные отклонения и "
                           "принятые корректирующие действия указаны в разделе «Отклонения и корректирующие действия».")

    def _recommendations(self, top, fridges, orphan):
        v = self.v
        # рекомендации
        intro = self._find("Приборы для измерения параметров воздуха размещать")
        status = self._find("Статус помещений")
        old = self._between(intro, status)
        rhead = copy.deepcopy(next(el for el in old if "".join(el.itertext()).strip() and el.find(".//" + qn("w:b")) is not None))
        rline = copy.deepcopy(next(el for el in old if "".join(el.itertext()).strip().startswith("-")))
        empty = _empty_like(next((el for el in old if not "".join(el.itertext()).strip()), rline))
        for el in old:
            remove(el)
        new = [copy.deepcopy(empty)]
        for room in top + ([None] if orphan else []):
            kids = [f for f in fridges if f.parent == (room.name if room else None)] if room else orphan
            el = copy.deepcopy(rhead); set_par(el, room.name if room else "Холодильное оборудование", bold=True); new.append(el)
            items = ([room] if room else []) + [f for f in kids if not f.separate_section]
            for j, it in enumerate(items):
                end = "." if j == len(items) - 1 else ";"
                el = copy.deepcopy(rline); set_par(el, _with_heights(f"- {(it.recommendation or NA).rstrip('.;')}{end}"))
                new.append(el)
        new.append(copy.deepcopy(empty))
        anchor = intro._p
        for el in new:
            anchor.addnext(el); anchor = el

        # текст статуса — из шаблона (теплый/холодный период, «в том числе холодильников»), меняется только организация
        m = re.match(r"(.*аптечной организации\s+).*?(\s+[–-]\s+тестирование.*)$", status.text.strip(), re.S)
        set_par(status._p, (m.group(1) + v.org_name + m.group(2)) if m else
                (f"Статус помещений хранения ЛС и МИ, в том числе холодильников, в теплый период аптечной "
                 f"организации {v.org_name} – тестирование зон температурного колебания проведено."), bold=True)
        ex = self._find("1 экз.")
        set_par(ex._p, f"1 экз. – {v.org_name}")
        for p in self._pars():
            t = p.text
            if t.strip().endswith(" г.") and t.strip()[:2].isdigit() and len(t.strip()) <= 14:
                lead = t[: len(t) - len(t.lstrip())]
                set_par(p._p, lead + (f"{v.report_date:%d.%m.%Y} г." if v.report_date else NA))

    def add_notes(self):
        """Примечания на полях у красных ячеек и строк «Отклонений» + одно у заголовка раздела: как их убрать."""
        items = list(self._notes)
        self.notes = len(items)
        if items and self._dev_head is not None:
            items.insert(0, (self._dev_head, "Примечания на полях — подсказки сайта: здесь цифры логгера вне "
                                             "нормы, сайт их не менял. Перед отправкой удалите все примечания: "
                                             "Рецензирование → Удалить все примечания."))
        for el, text in items:
            runs = [Run(r, None) for r in el.iter(qn("w:r")) if r.find(qn("w:t")) is not None]
            if runs:
                self.doc.add_comment(runs, text=text, author=AUTHOR, initials=INITIALS)

    def save(self, out: str | Path):
        self.build_tables()
        self.fill_text()
        self.add_notes()
        self.doc.save(str(out))
        return self.warnings
