"""Мелкие помощники для правки Word без потери оформления."""
from __future__ import annotations

import copy
import re

from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from docx.shared import RGBColor
from docx.text.run import Run

NA = "н/д"
RED = "C00000"          # красные цифры вне нормы в отчёте

# латиница → кириллица для букв-двойников
_TWINS = str.maketrans("ABCEHKMOPTXaceopxy", "АВСЕНКМОРТХасеорху")


def norm_text(s: str) -> str:
    """Для сравнения: без пробелов, регистр и буквы-двойники не важны."""
    return re.sub(r"\s+", "", s or "").translate(_TWINS).lower()


def _first_rpr(p):
    r = p.find(qn("w:r"))
    if r is not None and r.find(qn("w:rPr")) is not None:
        return copy.deepcopy(r.find(qn("w:rPr")))
    ppr = p.find(qn("w:pPr"))
    if ppr is not None and ppr.find(qn("w:rPr")) is not None:
        return copy.deepcopy(ppr.find(qn("w:rPr")))
    return None


def _make_run(rpr, text, subscript=False, highlight=False, bold=None, superscript=False, red=False):
    r = OxmlElement("w:r")
    rp = copy.deepcopy(rpr) if rpr is not None else OxmlElement("w:rPr")
    for tag in ("w:vertAlign", "w:highlight") + (("w:color",) if red else ()):
        for el in rp.findall(qn(tag)):
            rp.remove(el)
    if bold is not None:
        for el in rp.findall(qn("w:b")) + rp.findall(qn("w:bCs")):
            rp.remove(el)
        if bold:
            rp.append(OxmlElement("w:b"))
    if highlight:
        h = OxmlElement("w:highlight"); h.set(qn("w:val"), "yellow"); rp.append(h)
    if subscript or superscript:
        v = OxmlElement("w:vertAlign"); v.set(qn("w:val"), "subscript" if subscript else "superscript"); rp.append(v)
    r.append(rp)
    t = OxmlElement("w:t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text
    r.append(t)
    if red:                                     # цвет — через python-docx: он ставит w:color на своё место в w:rPr
        Run(r, None).font.color.rgb = RGBColor.from_string(RED)
    return r


def set_par(p, parts, bold=None):
    """parts: строка или список (text, {"sub":bool, "sup":bool, "hl":bool, "red":bool}).
    «н/д» подсвечивается автоматически; red — красные цифры (значение вне нормы).
    Оформление берётся из первого прогона абзаца."""
    if isinstance(parts, str):
        parts = [(parts, {})]
    rpr = _first_rpr(p)
    for r in p.findall(qn("w:r")) + p.findall(qn("w:hyperlink")):
        p.remove(r)
    for text, opt in parts:
        for chunk in re.split(f"({re.escape(NA)})", text):
            if not chunk:
                continue
            p.append(_make_run(rpr, chunk, subscript=opt.get("sub", False),
                               highlight=opt.get("hl", False) or chunk == NA, bold=opt.get("bold", bold),
                               superscript=opt.get("sup", False), red=opt.get("red", False)))


def set_cell(tc, parts):
    ps = tc.findall(qn("w:p"))
    for extra in ps[1:]:
        tc.remove(extra)
    set_par(ps[0], parts)


def cells(tr):
    return tr.findall(qn("w:tc"))


def row_text(tr) -> str:
    return "".join(tr.itertext()).strip()


def point_parts(name: str, prefix: str = "Точка ") -> list:
    """«А1 1,6» → «Точка А1» + подстрочное «1,6» (высота), как в шаблоне."""
    m = re.match(r"^(.*?)\s+(\d+[,.]\d+)$", name.strip())
    if m:
        return [(prefix + m.group(1), {}), (m.group(2).replace(".", ","), {"sub": True})]
    return [(prefix + name, {})]


def strip_vmerge(tr):
    for tc in cells(tr):
        pr = tc.find(qn("w:tcPr"))
        if pr is not None:
            for v in pr.findall(qn("w:vMerge")):
                pr.remove(v)


def remove(el):
    el.getparent().remove(el)
