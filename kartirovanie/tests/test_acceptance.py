"""Приёмочный тест: объект 1 против готового отчёта (шаблон = заполненный отчёт этого объекта)."""
import os
import re
import sys
from decimal import Decimal
from pathlib import Path

import docx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.calc import xround
from kartirovanie.cli import run
from kartirovanie.docxutil import norm_text

# Реальные выгрузки логгеров объекта 1 в репозиторий не входят (данные клиента).
# Чтобы прогнать тест: KART_DATA=/путь/к/папке/с/xls python -m pytest -q tests
DATA = Path(os.environ.get("KART_DATA", "/нет/данных"))
needs_data = pytest.mark.skipif(not DATA.is_dir(), reason="нет реальных выгрузок: задайте KART_DATA")
TPL = ROOT / "шаблоны" / "отчет тестирования на теплое.docx"
CHECK_ROOMS = {"холодильник№2", "помещениехранения", "холодильник№1"}
NA_ROOMS = {"торговыйзал", "холодильник№3", "холодильник№3нарежим8-15"}


def table_values(path):
    """{(сутки, помещение, строка, колонка): текст} по всем таблицам результатов."""
    d = docx.Document(str(path))
    out, day, room, section = {}, None, None, None
    for t in d.tables:
        for r in t.rows:
            cs = []
            for c in r.cells:
                if not cs or c._tc is not cs[-1]._tc:
                    cs.append(c)
            txt = norm_text(cs[0].text)
            if len(cs) == 1:
                m = re.match(r"(\d+)сутки", txt)
                if m:
                    day = int(m.group(1))
                elif txt:
                    room = txt
                continue
            if txt.startswith("точка") or txt == "ср.":
                for j in (1, 3):
                    out[(day, room, txt, j)] = cs[j].text.strip()
    return out


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    p, w = run(ROOT / "tests" / "объект1.yaml", DATA, out)
    return out, p


def test_excel_rounding():
    assert xround(Decimal("2.25")) == Decimal("2.3")
    assert xround(Decimal("-2.25")) == Decimal("-2.3")
    assert xround(Decimal("4.85")) == Decimal("4.9")


@needs_data
def test_tables_match_finished_report(generated):
    out, _ = generated
    exp, got = table_values(TPL), table_values(out / "Отчет.docx")
    keys = [k for k in exp if k[1] in CHECK_ROOMS and exp[k] not in ("-",)]
    mism = [(k, exp[k], got.get(k)) for k in keys if got.get(k) != exp[k]]
    print(f"\nСверено ячеек: {len(keys)}, расхождений: {len(mism)}")
    assert len(keys) == 30
    assert not mism, mism


@needs_data
def test_missing_points_are_na(generated):
    out, _ = generated
    got = table_values(out / "Отчет.docx")
    na = [k for k in got if k[1] in NA_ROOMS and k[3] == 1]
    assert na and all(got[k] == "н/д" for k in na)


@needs_data
def test_conclusion_ranges(generated):
    """Диапазоны «от … до …» в выводе совпадают с готовым отчётом."""
    out, _ = generated
    text = "\n".join(p.text for p in docx.Document(str(out / "Отчет.docx")).paragraphs)
    for s in ["в холодильнике №2 колеблется от +4,7 до +5,1",
              "в холодильнике №1 колеблется от +9,8 до +9,9",
              # высота точки «1,6» — подстрочным шрифтом, как в образце: в тексте абзаца «А11,6»
              "в точке А11,6 составляет от +21,8 до +22,9", "в точке А21,6 составляет от +21,5 до +22,0",
              "в точке А11,6 составляет от 62,2 до 62,8", "в точке А21,6 составляет от 62,2 до 63,3"]:
        assert s in text, s


@needs_data
def test_humidity_excursion_03363(generated):
    _, p = generated
    ex = [d for d in p.deviations if d.kind == "Выход за норму"]
    assert len(ex) == 1
    d = ex[0]
    assert d.logger == "03363" and d.extreme == "65,9 %" and d.start.day == 6 and "3 замер" in d.details
