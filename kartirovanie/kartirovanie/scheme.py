"""Схема помещений (Приложение А протокола и отчёта), как у коллег:
план аптеки → поверх мебель с номерами, двери, окна, I/II на помещениях, точки логгеров.

План аптеки приходит в Word (на каждую аптеку страница: «План помещения аптеки № …», адрес,
площади и картинка плана) или фото. Сайт достаёт картинки, обрезает белые поля и приводит
к ширине SCENE_W — в этих же единицах редактор хранит рисунок.

Точки логгеров сайт дорисовывает сам при сборке (render): так подписи «А1 1,6» и выбор
рекомендованных точек всегда совпадают с карточкой аптеки. Протокол — все точки,
отчёт — только рекомендованные (у холодильника подпись «п2»).
Геометрия точки здесь и в static/scheme.js одна и та же (константы ниже).
"""
from __future__ import annotations

import copy
import io
import os
import re
from dataclasses import dataclass
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.shared import Cm
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .docxutil import remove, set_par

SCENE_W = 1400          # ширина плана в редакторе и в картинке для Word, px
MIN_SIDE = 150          # картинки меньше — логотипы и значки, не планы
# точка логгера: чёрная точка + подпись сбоку («А1₁,₆» в овале, у холодильника «А3-п1» без овала)
DOT_R, MAIN, SUB, PAD_X, PAD_Y, GAP, LINE = 6, 26, 17, 10, 6, 5, 2
MAX_HEIGHT = Cm(16)     # схема в Word не выше 16 см

# предметы для «Обозначений»: порядок = порядок номеров, вид значка на схеме
CATALOG = [
    ("door", "дверь", "mark"), ("window", "окно", "mark"), ("radiator", "радиатор", "bar"),
    ("curtain", "тепловая завеса", "bar"), ("showcase", "витрина", "box"),
    ("showcase_cab", "шкаф-витрина", "box"), ("wall_cab", "навесной шкаф", "box"),
    ("cabinet", "шкаф для хранения ЛС и МИ", "box"), ("rack", "стеллаж для хранения", "box"),
    ("fridge", "холодильник", "box"), ("pallet", "поддон", "box"), ("safe", "сейф", "box"),
    ("cooler", "воздухоохладитель (переносной)", "box"), ("tonometer", "столик с тонометром", "box"),
    ("custom", "свой предмет", "box"),
]
_FONTS = [
    "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf",   # Mac
    "/Library/Fonts/Times New Roman Bold.ttf",
    "C:/Windows/Fonts/timesbd.ttf",
    "/usr/share/fonts/truetype/msttcorefonts/Times_New_Roman_Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",  # сервер: fonts-liberation
    "/usr/share/fonts/truetype/liberation2/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/liberation-serif/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSerif-Bold.ttf",
]
_ORD = ("первой", "второй", "третьей", "четвёртой", "пятой", "шестой", "седьмой", "восьмой", "девятой",
        "десятой", "одиннадцатой", "двенадцатой")
_NUM = re.compile(r"^\d+\s*[–-]")
_ROMAN = re.compile(r"^[IVXLC]+\s*[–-]")


@dataclass
class Plan:
    caption: str            # «План помещения аптеки № 45 по адресу – …» или имя файла
    png: bytes


@dataclass(frozen=True)
class Label:
    main: str               # «А1», «А3-п1», «п2»
    sub: str = ""           # высота «1,6» (подстрочная)
    oval: bool = False      # точка помещения — в овале


def _t(el) -> str:
    return re.sub(r"[\s\u200b]+", " ", "".join(t.text or "" for t in el.iter(qn("w:t")))).strip()


def ordinal(n: int) -> str:
    """1 → «первой» (… на первой полке)."""
    return _ORD[n - 1] if 1 <= n <= len(_ORD) else f"{n}-й"


def roman(n: int) -> str:
    out = ""
    for v, s in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= v:
            out, n = out + s, n - v
    return out


# ---------- план аптеки ----------

def _png(im: Image.Image) -> bytes:
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, "white")
        bg.paste(im, mask=im.split()[-1])
        im = bg
    im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _image(data: bytes) -> Image.Image | None:
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception:
        return None
    return im if min(im.size) >= MIN_SIDE else None


def extract_plans(data: bytes, filename: str) -> list[Plan]:
    """Картинки планов из Word (с подписью «План помещения аптеки № …») или одно фото."""
    if Path(filename).suffix.lower() == ".docx" or data[:2] == b"PK":
        try:
            d = docx.Document(io.BytesIO(data))
        except Exception:
            return []
        return _from_word(d)
    im = _image(data)
    return [Plan(Path(filename).name, _png(im))] if im is not None else []


def _from_word(d) -> list[Plan]:
    plans, caption, want_address = [], "", False
    vml = "{urn:schemas-microsoft-com:vml}imagedata"
    for p in d.element.body.iter(qn("w:p")):
        text = _t(p)
        if re.match(r"План\s+помещени", text, re.I):
            caption, want_address = text, True
        elif want_address and text:
            if re.match(r"п\s*о\s+адрес", text, re.I):
                caption += " " + text
            want_address = False
        rids = [b.get(qn("r:embed")) for b in p.iter(qn("a:blip"))] + [v.get(qn("r:id")) for v in p.iter(vml)]
        for rid in rids:
            part = d.part.related_parts.get(rid) if rid else None
            im = _image(part.blob) if part is not None and hasattr(part, "blob") else None
            if im is not None:
                plans.append(Plan(caption or f"Картинка {len(plans) + 1}", _png(im)))
    return plans


def prepare_plan(data: bytes) -> bytes:
    """Обрезает белые поля вокруг плана и приводит ширину к SCENE_W."""
    im = Image.open(io.BytesIO(_png(Image.open(io.BytesIO(data)))))
    ink = im.convert("L").point(lambda v: 255 if v < 200 else 0).getbbox()
    if ink:
        x0, y0, x1, y1 = ink
        pad = max(8, int(0.03 * max(x1 - x0, y1 - y0)))
        im = im.crop((max(0, x0 - pad), max(0, y0 - pad), min(im.width, x1 + pad), min(im.height, y1 + pad)))
    h = max(1, round(im.height * SCENE_W / im.width))
    im = im.resize((SCENE_W, h), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---------- точки логгеров ----------

def label_of(name: str, shelf: str = "", report: bool = False) -> Label:
    """«А1 1,6» → А1 + подстрочное 1,6 в овале; полка холодильника «А3-п1» (в отчёте «п1»)."""
    name = name.strip()
    if shelf:
        return Label(f"п{shelf}") if report else Label(name)
    m = re.match(r"^(.*?)\s+(\d+[,.]\d+)$", name)
    if m:
        return Label(m.group(1), m.group(2).replace(".", ","), oval=True)
    return Label(name, "", oval=True)


_font_cache: dict[int, tuple[ImageFont.ImageFont, bool]] = {}


def font(size: int) -> tuple[ImageFont.ImageFont, bool]:
    """→ (шрифт, найден ли настоящий). KART_FONT — свой путь к .ttf."""
    if size not in _font_cache:
        for path in [os.environ.get("KART_FONT", "")] + _FONTS:
            if path and Path(path).exists():
                _font_cache[size] = (ImageFont.truetype(path, size), True)
                break
        else:
            _font_cache[size] = (ImageFont.load_default(size), False)
    return _font_cache[size]


def font_found() -> bool:
    return font(MAIN)[1]


def label_box(lb: Label, measure) -> tuple[float, float, float]:
    """→ (ширина текста, ширина и высота рамки подписи); measure(text, size) → ширина."""
    wm = measure(lb.main, MAIN)
    tw = wm + (measure(lb.sub, SUB) + 1 if lb.sub else 0)
    bw = tw + (2 * PAD_X if lb.oval else 0)
    bh = MAIN + (2 * PAD_Y if lb.oval else 0)
    return tw, bw, bh


def _draw_marker(dr: ImageDraw.ImageDraw, x: float, y: float, side: str, lb: Label) -> None:
    fm, fs = font(MAIN)[0], font(SUB)[0]
    measure = lambda s, size: (fm if size == MAIN else fs).getlength(s)
    tw, bw, bh = label_box(lb, measure)
    d = DOT_R + GAP
    cx, cy = {"l": (x - d - bw / 2, y), "t": (x, y - d - bh / 2), "b": (x, y + d + bh / 2)}.get(side, (x + d + bw / 2, y))
    if lb.oval:
        dr.ellipse((cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2), outline="black", width=LINE, fill="white")
    base = cy + MAIN * 0.35
    tx = cx - tw / 2
    dr.text((tx, base), lb.main, font=fm, fill="black", anchor="ls")
    if lb.sub:
        dr.text((tx + measure(lb.main, MAIN) + 1, base + SUB * 0.22), lb.sub, font=fs, fill="black", anchor="ls")
    dr.ellipse((x - DOT_R, y - DOT_R, x + DOT_R, y + DOT_R), fill="black")


def render(base_png: bytes, markers: list[dict], labels: dict[str, Label]) -> bytes:
    """Рисунок схемы + точки логгеров. markers: [{ref, x, y, side}]; рисуются только точки из labels."""
    im = Image.open(io.BytesIO(base_png)).convert("RGB")
    dr = ImageDraw.Draw(im)
    for m in markers:
        lb = labels.get(m.get("ref"))
        if lb is not None:
            _draw_marker(dr, float(m["x"]), float(m["y"]), m.get("side", "r"), lb)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# ---------- Приложение А в Word ----------

def _deg(text: str) -> list:
    """«…до +8°С» → «…до +8» + надстрочный «0» + «С», как в шаблоне."""
    parts = []
    for i, chunk in enumerate(text.split("°")):
        if i:
            parts.append(("0", {"sup": True}))
        if chunk:
            parts.append((chunk, {}))
    return parts


def heights_text(heights: list[str]) -> str:
    """["1,6"] → «*«1,6» - расположение приборов на высоте 1,6 м от пола»."""
    quoted = ", ".join(f"«{h}»" for h in heights)
    ms = [f"{h} м" for h in heights]
    where = ms[0] if len(ms) == 1 else ", ".join(ms[:-1]) + " и " + ms[-1]
    return f"*{quoted} - расположение приборов на высоте {where} от пола"


def _set_image(d, pic, png: bytes) -> None:
    blip = pic.find(".//" + qn("a:blip"))
    old = blip.get(qn("r:embed"))
    rid, _ = d.part.get_or_add_image(io.BytesIO(png))
    blip.set(qn("r:embed"), rid)
    if old != rid and not d.element.xpath(f'.//a:blip[@r:embed="{old}"]'):
        d.part.rels.pop(old)                   # картинка из шаблона (чужая схема) в документ не попадёт
    w, h = Image.open(io.BytesIO(png)).size
    ext = pic.find(".//" + qn("wp:extent"))
    cx = int(ext.get("cx"))
    cy = int(cx * h / w)
    if cy > MAX_HEIGHT:
        cy, cx = int(MAX_HEIGHT), int(MAX_HEIGHT * w / h)
    for e in (ext, pic.find(".//" + qn("a:xfrm") + "/" + qn("a:ext"))):
        if e is not None:
            e.set("cx", str(cx))
            e.set("cy", str(cy))


def apply_to_docx(path: str | Path, png: bytes, legend: list[str], ac: bool, heights: list[str],
                  shelves: bool, romans: list[tuple[str, str]]) -> None:
    """Ставит схему в Приложение А и пересобирает «Обозначения» по тому, что на схеме.
    legend: «1 – дверь»…; ac — нарисован кондиционер; heights — высоты точек («1,6»);
    shelves — есть точки на полках («п»); romans: [(«I», «торговый зал»)]."""
    d = docx.Document(str(path))
    heads = [p for p in d.element.body.iter(qn("w:p")) if _t(p) == "Схема помещений"]
    if not heads:
        raise LookupError("В шаблоне нет «Схема помещений» (Приложение А)")
    head = heads[-1]
    pic = next((e for e in head.itersiblings() if e.find(".//" + qn("a:blip")) is not None), None)
    if pic is None:
        raise LookupError("В шаблоне нет картинки схемы после «Схема помещений»")
    _set_image(d, pic, png)

    title = next((e for e in head.itersiblings() if _t(e) == "Обозначения"), None)
    tbl = next((e for e in title.itersiblings() if e.tag == qn("w:tbl")), None) if title is not None else None
    left = next((tc for tc in tbl.iter(qn("w:tc"))
                 if any(_NUM.match(_t(p)) for p in tc.findall(qn("w:p")))), None) if tbl is not None else None
    if left is not None:
        _fill_left(left, legend, ac)
        right = next((s for s in left.itersiblings() if s.tag == qn("w:tc")), None)
        if right is not None:
            _fill_right(right, heights, shelves, romans)
    d.save(str(path))


def _fill_left(cell, legend: list[str], ac: bool) -> None:
    ps = cell.findall(qn("w:p"))
    nums = [p for p in ps if _NUM.match(_t(p))]
    acp = next((p for p in ps if p.find(".//" + qn("w:drawing")) is not None), None)
    proto = copy.deepcopy(nums[0])
    after = nums[0].getprevious()
    for p in nums:
        remove(p)
    new = []
    for line in legend:
        el = copy.deepcopy(proto)
        set_par(el, _deg(line))
        new.append(el)
    for el in new:
        if acp is not None:
            acp.addprevious(el)
        elif after is not None:
            after.addnext(el)
            after = el
        else:
            cell.append(el)
    if not ac and acp is not None:
        remove(acp)
    if cell.find(qn("w:p")) is None:
        cell.append(copy.deepcopy(proto))
        set_par(cell.findall(qn("w:p"))[-1], "")


def _fill_right(cell, heights: list[str], shelves: bool, romans: list[tuple[str, str]]) -> None:
    ps = cell.findall(qn("w:p"))
    hp = next((p for p in ps if _t(p).startswith("*«")), None)
    pp = next((p for p in ps if _t(p).startswith("«п»")), None)
    rom = [p for p in ps if _ROMAN.match(_t(p))]
    proto = copy.deepcopy(rom[0] if rom else (hp if hp is not None else ps[0]))
    if shelves and pp is None and hp is not None:
        pp = copy.deepcopy(hp)
        set_par(pp, "«п» - полка, нумерация полки определяется сверху вниз")
        hp.addnext(pp)
    elif not shelves and pp is not None:
        remove(pp)
        pp = None
    if hp is not None:
        if heights:
            set_par(hp, heights_text(heights))
        else:
            remove(hp)
            hp = None
    anchor = pp if pp is not None else hp
    first_rom = rom[0].getprevious() if rom else None
    for p in rom:
        remove(p)
    if anchor is None:
        anchor = first_rom
    for numeral, name in romans:
        el = copy.deepcopy(proto)
        set_par(el, f"{numeral} – {name}")
        if anchor is not None:
            anchor.addnext(el)
        else:
            first = cell.find(qn("w:p"))
            (first.addprevious if first is not None else cell.append)(el)
        anchor = el
