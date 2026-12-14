"""Сценарий бота без Telegram: бланки → логгеры → снятие → файлы → отчёт → ответы по отклонениям."""
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.bot import app as appmod
from kartirovanie.bot.forms import parse, blank
from kartirovanie.bot.storage import BotError, Store

# Реальные выгрузки логгеров объекта 1 в репозиторий не входят (данные клиента).
# Чтобы прогнать тест: KART_DATA=/путь/к/папке/с/xls python -m pytest -q tests
DATA = Path(os.environ.get("KART_DATA", "/нет/данных"))
needs_data = pytest.mark.skipif(not DATA.is_dir(), reason="нет реальных выгрузок: задайте KART_DATA")


def test_parse_tolerant():
    d, miss, unk = parse("холодильник", "холодильник №: Холодильник №2\nв помещении: Торговый зал\nРЕЖИМ: 2 - 8\nерунда")
    assert d["название"] == "Холодильник №2" and d["режим"] == "2 - 8" and not miss and unk == ["ерунда"]
    _, miss, _ = parse("логгер", "Логгер №: 34712")
    assert miss == ["Точка"]
    assert "Организация:" in blank("организация")


@pytest.fixture
def app(tmp_path, monkeypatch):
    a = appmod.App(Store(tmp_path / "data"), {1})
    clock = {"t": datetime(2025, 9, 5, 10, 45)}
    monkeypatch.setattr(appmod, "now", lambda: clock["t"])
    a.clock = clock
    return a


def say(a, kind, text, ctx=None):
    a.ask_form(7, kind, ctx)
    return a.handle_form(7, text)


@needs_data
def test_full_flow(app):
    s = app.store
    r = say(app, "прибор", "Логгер №: 34712\nЗаводской №: 46675210132034712\nДата поверки: 29.01.2025\nПоверка до: 29.01.2026")
    assert "34712" in r
    r = say(app, "организация", "Организация: ИП «Тест»\nАдрес: г. Город, ул. Примерная, 1", {"new": True})
    assert "Не хватает: Представитель" in r
    r = app.handle_form(7, "Представитель (должность ФИО): Заведующего аптекой Иванова И.И.")
    assert "Выезд создан" in r
    say(app, "помещение", "Помещение: Помещение хранения")
    say(app, "холодильник", "Холодильник №: 2\nВ помещении: Помещение хранения\nРежим: 2-8\nt по термометру при установке: 11")
    say(app, "логгер", "Логгер №: 34712\nТочка: А4-п1", {"room": "Холодильник №2"})
    r = say(app, "логгер", "Логгер №: 31528\nТочка: А1 1,6", {"room": "Помещение хранения"})
    assert "нет в реестре" in r
    with pytest.raises(BotError):
        say(app, "логгер", "Логгер №: 34712\nТочка: X", {"room": "Холодильник №2"})
    say(app, "логгер", "Логгер №: 03363\nТочка: А2 1,6", {"room": "Помещение хранения"})
    app.clock["t"] = datetime(2025, 9, 8, 10, 45)
    assert sorted(s.remove_logger(None, app.clock["t"])) == ["03363", "31528", "34712"]
    for n in ("34712", "31528", "03363"):
        num, msg = s.save_logger_file(f"{n}.xls", (DATA / f"{n}.xls").read_bytes())
        assert num == n and "точка" in msg
    with pytest.raises(BotError):
        s.save_logger_file("мусор.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 100)
    out, p, w = app.build()
    assert (out / "Отчет.docx").exists() and (out / "Протокол.docx").exists()
    kinds = {d.kind for d in p.deviations}
    assert "Термометр" in kinds  # 11 °C по термометру против 8,0 у логгера


    assert "Выход за норму" in kinds          # влажность 65,9 % у 03363
    # оператор заполняет причины и присылает файл обратно
    wb = openpyxl.load_workbook(out / "отклонения.xlsx"); ws = wb["Отклонения"]
    hdr = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2):
        if row[hdr.index("Тип")].value == "Выход за норму":
            row[hdr.index("Причина (заполнить)")].value = "Открыта дверь при приёмке товара"
            row[hdr.index("Корректирующее действие (заполнить)")].value = "Инструктаж персонала"
    ans = s.vdir() / "отклонения_ответы.xlsx"; wb.save(ans)
    out, p, w = app.build(ans)
    import docx
    txt = "\n".join(x.text for x in docx.Document(str(out / "Отчет.docx")).paragraphs)
    assert "Причина: Открыта дверь при приёмке товара" in txt and not w
    # повторная сборка без ответа сохраняет уже вписанные причины
    out, p, w = app.build()
    txt = "\n".join(x.text for x in docx.Document(str(out / "Отчет.docx")).paragraphs)
    assert "Инструктаж персонала" in txt
