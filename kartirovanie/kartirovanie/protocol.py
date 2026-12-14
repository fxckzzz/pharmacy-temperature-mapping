"""Протокол по шаблону «Протокол тестирования на теплое.docx»."""
from __future__ import annotations

import copy
from pathlib import Path

import docx
from docx.oxml.ns import qn

from .docxutil import NA, cells, point_parts, remove, row_text, set_cell, set_par, strip_vmerge
from .process import Processed

# строки оборудования в шаблоне (заменяются оборудованием аптеки)
EQUIPMENT = ("Холодильник №", "Кондиционер", "Воздухоохладитель", "Тепловая завеса", "Обогреватель", "Конвектор")
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]


def _range(a, b) -> str:
    if a is None or b is None:
        return NA
    if (a.year, a.month) == (b.year, b.month):
        return f"{a:%d} - {b:%d} {MONTHS[a.month - 1]} {a.year} год"
    return f"{a:%d} {MONTHS[a.month - 1]} - {b:%d} {MONTHS[b.month - 1]} {b.year} год"


class ProtocolBuilder:
    def __init__(self, template, proc: Processed):
        self.doc = docx.Document(str(template))
        self.proc, self.v = proc, proc.visit
        self.warnings: list[str] = []

    def _room_dates(self, room):
        rs = [po.result for po in self.proc.room_points(room) if po.result]
        if not rs:
            return None, None
        from datetime import timedelta
        return min(r.window_start for r in rs), max(r.window_end - timedelta(seconds=1) for r in rs)

    def _all_dates(self):
        ds = [self._room_dates(r) for r in self.v.rooms]
        ds = [d for d in ds if d[0]]
        return (min(d[0] for d in ds), max(d[1] for d in ds)) if ds else (None, None)

    def fill(self):
        v, doc = self.v, self.doc
        a, b = self._all_dates()
        # T0: шапка
        c = doc.tables[0].rows[0].cells[1]._tc
        ps = c.findall(qn("w:p"))
        txt = ["".join(p.itertext()) for p in ps]
        def setp(i, s): set_par(ps[i], s)
        setp(0, v.org_name or NA)
        place = [i for i, t in enumerate(txt) if t.strip()][1:3]
        addr = v.address.split(",", 1)
        setp(place[0], f"{v.org_type}, {addr[0].strip()}")
        setp(place[1], addr[1].strip() if len(addr) > 1 else "")
        for i, t in enumerate(txt):
            if t.strip().startswith("Начало"):
                setp(i, f"Начало: {a:%d.%m.%Y} г. " if a else f"Начало: {NA}")
            elif t.strip().startswith("Окончание"):
                setp(i, f"Окончание: {b:%d.%m.%Y} г. " if b else f"Окончание: {NA}")
            elif t.strip().startswith("Договор"):
                setp(i, v.contract or NA)
        rep = [i for i, t in enumerate(txt) if t.strip()][-2:]
        r = v.representative.split(" ", 2)
        if len(r) >= 3:
            setp(rep[0], " ".join(r[:2])); setp(rep[1], r[2])
        else:
            setp(rep[0], v.representative or NA); setp(rep[1], "")

        # T1: помещения и даты
        t1 = doc.tables[1]._tbl
        rows = t1.findall(qn("w:tr"))
        proto_room, proto_kid = copy.deepcopy(rows[1]), copy.deepcopy(rows[2])
        strip_vmerge(proto_room); strip_vmerge(proto_kid)
        for r in rows[1:]:
            t1.remove(r)
        top = [r for r in v.rooms if not r.is_fridge]
        fr = [r for r in v.rooms if r.is_fridge and not r.separate_section]
        n = 0
        groups = [(t, [f for f in fr if f.parent == t.name]) for t in top]
        orphan = [f for f in fr if f.parent not in {t.name for t in top}]
        for room, kids in groups + [(None, orphan)] if orphan else groups:
            items = ([room] if room else []) + kids
            for j, it in enumerate(items):
                n += 1 if j == 0 else 0
                rr = copy.deepcopy(proto_room if j == 0 else proto_kid)
                c = cells(rr)
                set_cell(c[0], f"{n}." if j == 0 else "")
                set_cell(c[1], it.name)
                lo, hi = self._room_dates(it)
                # второй режим того же холодильника продлевает даты
                for s in v.rooms:
                    if s.separate_section and s.name.startswith(it.name):
                        _, hi2 = self._room_dates(s)
                        if hi2 and (hi is None or hi2 > hi):
                            hi = hi2
                set_cell(c[2], _range(lo, hi))
                t1.append(rr)

        # T2: приборы
        t2 = doc.tables[2]._tbl
        rows = t2.findall(qn("w:tr"))
        p_head = copy.deepcopy(next(r for r in rows[1:] if len(cells(r)) == 1))
        p_dev = copy.deepcopy(next(r for r in rows[1:] if len(cells(r)) > 1))
        # только текст прогонов (w:t): itertext() захватывает служебные копии текста и давал «Логгер100Логгер100…»
        device_name = "".join(t.text or "" for t in cells(p_dev)[1].iter(qn("w:t"))).strip() or "Логгер100"
        for r in rows[1:]:
            t2.remove(r)
        k = 0
        for room in [r for r in v.rooms if not r.separate_section]:
            h = copy.deepcopy(p_head); set_cell(cells(h)[0], room.name); t2.append(h)
            for po in self.proc.room_points(room):
                k += 1
                rr = copy.deepcopy(p_dev); c = cells(rr)
                pt = po.point
                set_cell(c[0], str(k)); set_cell(c[1], device_name)
                set_cell(c[2], point_parts(pt.name, prefix=""))
                set_cell(c[3], pt.serial or (po.file.serial if po.file else NA))
                set_cell(c[4], f"{pt.calib_date:%d.%m.%Y}" if pt.calib_date else NA)
                set_cell(c[5], f"{pt.calib_until:%d.%m.%Y}" if pt.calib_until else NA)
                t2.append(rr)

        # текст
        ex = v.extra
        org = ex.get("организация", {})
        ps = doc.paragraphs
        def find(start):
            return next((p for p in ps if p.text.strip().startswith(start)), None)
        p = next((p for p in ps if "расположена по адресу" in p.text), None)
        if p:
            lead = p.text[: len(p.text) - len(p.text.lstrip())]
            set_par(p._p, f"{lead}{v.org_type} {v.org_name} расположена по адресу: {v.address}.")
        p = find("Общая площадь")
        if p:
            set_par(p._p, f"Общая площадь – {org.get('площадь_общая') or NA} м².")
        p = find("Площадь помещений хранения")
        if p:
            s = org.get("площадь_хранения")
            set_par(p._p, (f"Площадь помещений хранения ЛС и МИ – {s or NA} м²" +
                           (f" ({org['площади_помещений']})" if org.get("площади_помещений") else "") +
                           ", которые имеют физическое и визуальное разделение на отдельные зоны хранения для снижения "
                           "рисков перепутывания, обеспечения поточности и логичности размещения товаров."))
        # оборудование: холодильники + прочее
        eq = [p for p in ps if p.text.strip().startswith(EQUIPMENT) or (
            "предназначен" in p.text and "климатических условий" in p.text)]
        if eq:
            proto = copy.deepcopy(eq[0]._p)
            anchor = eq[0]._p.getprevious()
            for p in eq:
                remove(p._p)
            lines = []
            for f in [r for r in v.rooms if r.is_fridge and not r.separate_section]:
                s = f"{f.name} {f.model or NA}"
                s += f", серийный номер {f.serial}" if f.serial else ""
                lines.append(s + ", используют для хранения лекарственных препаратов.")
            lines += list(org.get("оборудование", []) or [])
            for s in lines:
                el = copy.deepcopy(proto); set_par(el, s); anchor.addnext(el); anchor = el
        p = find("Помещения хранения ЛС и МИ, где проводилось")
        if p:
            names = ", ".join(r.name.lower() for r in v.rooms if not r.is_fridge)
            fridges = ", в том числе и холодильники" if any(r.is_fridge for r in v.rooms) else ""
            set_par(p._p, f"Помещения хранения ЛС и МИ, где проводилось тестирование зон температурных колебаний: "
                          f"{names}{fridges}. Схема помещений приведена в Приложении А.")
        p = find("1 экз.")
        if p:
            set_par(p._p, f"1 экз. – {v.org_name}")
        d = ex.get("дата_протокола") or (f"{v.report_date:%d.%m.%Y}" if v.report_date else None)
        for p in ps:
            t = p.text
            if t.strip().endswith(" г.") and t.strip()[:2].isdigit() and len(t.strip()) <= 14:
                lead = t[: len(t) - len(t.lstrip())]
                set_par(p._p, lead + (f"{d} г." if d else NA))

    def save(self, out):
        self.fill()
        self.doc.save(str(out))
        return self.warnings
