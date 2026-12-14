"""Схема помещений (Приложение А): план аптеки из Word или фото, точки логгеров, вставка в Word.
Планы и подписи вымышленные: нарисованы в тесте."""
import io
import shutil

import docx
import pytest
from docx.oxml.ns import qn
from docx.shared import Cm
from PIL import Image, ImageDraw

from kartirovanie import scheme
from kartirovanie.web import build

TEMPLATES = build.PROJECT / "шаблоны"


def png(w=400, h=300, box=(100, 80, 300, 220), color="white") -> bytes:
    im = Image.new("RGB", (w, h), color)
    if box:
        ImageDraw.Draw(im).rectangle(box, outline="black", width=4)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def plans_docx() -> bytes:
    """Как присылают аптеки: на каждую аптеку заголовок, адрес, площади и картинка плана."""
    d = docx.Document()
    d.add_picture(io.BytesIO(png(20, 20, None, "red")))          # мелкий логотип — не план
    for n, street in ((1, "Первая"), (2, "Вторая")):
        d.add_paragraph("УТВЕРЖДАЮ")
        d.add_paragraph(f"План помещения аптеки № {n}")
        d.add_paragraph(f"по адресу – г. Тест, ул. {street}, 1")
        d.add_paragraph("Общая площадь помещения – 50 кв. м")
        d.add_picture(io.BytesIO(png()), width=Cm(12))
        d.add_page_break()
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def dark_bbox(data: bytes):
    im = Image.open(io.BytesIO(data)).convert("L")
    return im.point(lambda v: 255 if v < 128 else 0).getbbox(), im.size


# ---------- план от аптеки ----------

def test_extract_plans_from_word():
    plans = scheme.extract_plans(plans_docx(), "схема на лицензию.docx")
    assert len(plans) == 2                                   # логотип пропущен
    assert "№ 1" in plans[0].caption and "Первая" in plans[0].caption
    assert "№ 2" in plans[1].caption and "Вторая" in plans[1].caption
    assert Image.open(io.BytesIO(plans[0].png)).format == "PNG"


def test_extract_plan_from_photo_and_bad_file():
    plans = scheme.extract_plans(png(), "план.jpg")
    assert len(plans) == 1 and plans[0].caption == "план.jpg"
    assert scheme.extract_plans(b"%PDF-1.4 not an image", "план.pdf") == []
    assert scheme.extract_plans(b"garbage", "план.docx") == []


def test_prepare_plan_crops_white_margins_and_scales():
    out = scheme.prepare_plan(png(1000, 800, (200, 150, 600, 450)))
    (x0, y0, x1, y1), (w, h) = dark_bbox(out)
    assert w == scheme.SCENE_W
    assert x1 - x0 > 0.9 * w and y1 - y0 > 0.85 * h        # белые поля обрезаны
    assert abs(w / h - 400 / 300) < 0.1


# ---------- точки на схеме ----------

def test_labels():
    assert scheme.label_of("А1 1,6") == scheme.Label("А1", "1,6", oval=True)
    assert scheme.label_of("А3-п1", shelf="1") == scheme.Label("А3-п1")
    assert scheme.label_of("А3-п1", shelf="1", report=True) == scheme.Label("п1")
    assert scheme.label_of("А2") == scheme.Label("А2", "", oval=True)


def test_render_draws_only_known_markers():
    base = png(600, 400, None)
    same = scheme.render(base, [{"ref": "p:99", "x": 100, "y": 100, "side": "r"}], {})
    assert dark_bbox(same)[0] is None                        # неизвестная точка не рисуется
    out = scheme.render(base, [{"ref": "p:1", "x": 100, "y": 100, "side": "r"},
                               {"ref": "s:2", "x": 300, "y": 200, "side": "l"}],
                        {"p:1": scheme.Label("А1", "1,6", oval=True), "s:2": scheme.Label("А3-п1")})
    im = Image.open(io.BytesIO(out)).convert("L")
    assert im.size == (600, 400)
    assert im.getpixel((100, 100)) < 100 and im.getpixel((300, 200)) < 100   # точки
    (x0, y0, x1, y1), _ = dark_bbox(out)
    assert x1 > 130 and x0 < 280                             # подписи справа от А1 и слева от А3-п1


def test_ordinal():
    assert [scheme.ordinal(n) for n in (1, 2, 3, 5, 10)] == ["первой", "второй", "третьей", "пятой", "десятой"]
    assert scheme.roman(1) == "I" and scheme.roman(4) == "IV" and scheme.roman(9) == "IX"


# ---------- Приложение А в Word ----------

def texts(cell):
    return ["".join(t.text or "" for t in p.iter(qn("w:t"))).strip() for p in cell.findall(qn("w:p"))]


def legend_cells(path):
    d = docx.Document(str(path))
    for tc in d.element.body.iter(qn("w:tc")):
        own = texts(tc)
        if any(t.startswith("1 –") for t in own):
            right = tc.getnext()
            return d, tc, right
    raise AssertionError("нет таблицы «Обозначения»")


def scheme_blob(d):
    body = list(d.element.body)
    head = next(i for i, e in enumerate(body) if "".join(t.text or "" for t in e.iter(qn("w:t"))).strip() == "Схема помещений")
    pic = next(e for e in body[head + 1:] if e.find(".//" + qn("a:blip")) is not None)
    rid = pic.find(".//" + qn("a:blip")).get(qn("r:embed"))
    ext = pic.find(".//" + qn("wp:extent"))
    return d.part.related_parts[rid].blob, int(ext.get("cx")), int(ext.get("cy"))


@pytest.mark.parametrize("season", ["теплое", "холодное"])
def test_apply_to_word(tmp_path, season):
    _, protocol = build.templates_for(season)
    path = tmp_path / protocol
    shutil.copy(TEMPLATES / protocol, path)
    old = scheme_blob(docx.Document(str(path)))[0]
    image = png(700, 350, (10, 10, 690, 340))
    scheme.apply_to_docx(path, image, ["1 – дверь", "2 – холодильник №1 (от +2 до +8°С)"],
                         ac=False, heights=["1,6"], shelves=True, romans=[("I", "торговый зал")])
    d, left, right = legend_cells(path)
    assert texts(left) == ["1 – дверь", "2 – холодильник №1 (от +2 до +80С)"]   # «0» — надстрочный, как в шаблоне
    assert left.find(".//" + qn("w:drawing")) is None                         # кондиционера нет — строки нет
    sup = [r for r in left.iter(qn("w:r")) if r.find(".//" + qn("w:vertAlign")) is not None]
    assert ["".join(t.text for t in r.iter(qn("w:t"))) for r in sup] == ["0"]
    rt = [t for t in texts(right) if t]
    assert rt[0].startswith("*«1,6»")
    assert any(t.startswith("«п»") for t in rt)
    assert [t for t in rt if t.startswith(("I ", "II "))] == ["I – торговый зал"]
    blob, cx, cy = scheme_blob(d)
    assert blob == image and abs(cx / cy - 2) < 0.01
    assert all(p.blob != old for p in d.part.package.parts if hasattr(p, "blob"))  # чужой схемы из шаблона нет


def test_apply_keeps_ac_and_heights(tmp_path):
    _, protocol = build.templates_for("теплое")
    path = tmp_path / protocol
    shutil.copy(TEMPLATES / protocol, path)
    scheme.apply_to_docx(path, png(), ["1 – витрина"], ac=True, heights=["1,6", "0,3"], shelves=False,
                         romans=[("I", "торговый зал"), ("II", "помещение хранения")])
    _, left, right = legend_cells(path)
    assert left.find(".//" + qn("w:drawing")) is not None and "кондиционер" in texts(left)[-1]
    rt = [t for t in texts(right) if t]
    assert rt[0] == "*«1,6», «0,3» - расположение приборов на высоте 1,6 м и 0,3 м от пола"
    assert not any(t.startswith("«п»") for t in rt)
    assert rt[-2:] == ["I – торговый зал", "II – помещение хранения"]
