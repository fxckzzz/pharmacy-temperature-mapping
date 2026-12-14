"""Логгеры Eclerk-M-RHT: выгрузка .xlsx «Документ 1 | Время.Сессия 0 | T, °C | RH, %». Данные вымышленные."""
import io
import struct
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal

import openpyxl
import pytest

from kartirovanie.calc import compute_point, fmt_reading
from kartirovanie.parser import read_logger

START = datetime(2026, 11, 20, 10, 2, 38)


def f32(x: float) -> float:
    """Как значение лежит в файле Eclerk: 19.8 → 19.799999237060547."""
    return struct.unpack("f", struct.pack("f", x))[0]


def write_eclerk(path, serial, start, step_min, temps, hum=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Лист1"
    ws.append(["Документ 1", "Время.Сессия 0", "T, °C"] + (["RH,   %"] if hum is not None else []))
    labels = ["Объект 1", "Организация 1", "Исполнитель 1", "Имя устройства: ", f"Серийный номер: {serial}"]
    for i in range(max(len(temps), len(labels))):
        row = [labels[i] if i < len(labels) else None]
        if i < len(temps):
            row += [start + timedelta(minutes=step_min * i), f32(temps[i])] + ([f32(hum[i])] if hum is not None else [])
        ws.append(row)
    wb.create_sheet("Лист2")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def test_reads_eclerk_file(tmp_path):
    p = write_eclerk(tmp_path / "65734.xlsx", "65734", START, 10, [19.8, 14.08, 12.51, 8.0], [42.21, 45.2, 39.7, 47.8])
    lf = read_logger(p)
    assert lf.logger_id == "65734" and lf.serial == "65734"
    assert [r.temp for r in lf.records] == [Decimal("19.80"), Decimal("14.08"), Decimal("12.51"), Decimal("8.00")]
    assert lf.has_humidity and abs(lf.records[0].hum - Decimal("42.21")) < Decimal("0.00001")  # как в файле
    assert lf.period_s == 600 and lf.places == 2
    assert lf.start == START and lf.end == START + timedelta(minutes=30)
    assert [r.no for r in lf.records] == [1, 2, 3, 4]


def test_eclerk_only_temperature_and_empty_rows(tmp_path):
    """Eclerk без влажности; строки шапки слева без замеров (как в файле с одной записью) пропускаются."""
    p = write_eclerk(tmp_path / "x.xlsx", "65735", START, 10, [26.87])
    lf = read_logger(p)
    assert lf.logger_id == "65735" and not lf.has_humidity and len(lf.records) == 1


def test_eclerk_daily_mean_uses_hundredths(tmp_path):
    temps = [10.04, 10.04, 10.07] * 48 + [10.01, 10.02] * 72     # 10 мин, 2 суток
    p = write_eclerk(tmp_path / "65749.xlsx", "65749", START, 10, temps)
    res = compute_point(read_logger(p), START, None, 2)
    assert [d.n for d in res.days] == [144, 144]
    # по сотым: 10,05 → 10,1 (если бы сначала округлили каждый замер до десятых, вышло бы 10,0); 10,015 → 10,0
    assert [d.t_mean for d in res.days] == [Decimal("10.1"), Decimal("10.0")]
    assert res.days[0].t_max == Decimal("10.07") and res.days[1].t_min == Decimal("10.01")


def test_reading_shown_with_logger_precision():
    assert fmt_reading(Decimal("25.04"), plus=True) == "+25,04"
    assert fmt_reading(Decimal("7.96")) == "7,96"
    assert fmt_reading(Decimal("8.00")) == "8,0"        # сотых нет — как раньше, 1 знак
    assert fmt_reading(Decimal("21.3"), plus=True) == "+21,3"
    assert fmt_reading(None) == "н/д"


def test_eclerk_through_site(tmp_path):
    """Загрузка файла Eclerk на сайт → точка привязана, мониторинг с сотыми, выход за норму с сотыми."""
    from fastapi.testclient import TestClient
    from kartirovanie.web.app import create_app
    from test_web_upload_api import DAY, INSTALLED, pharmacy, upload

    n = 3 * 24 * 6 + 1
    temps = [21.43] * n
    temps[200] = 25.04                                   # один замер вне нормы 15–25
    p = write_eclerk(tmp_path / "выгрузки" / "65734.xlsx", "65734", INSTALLED - timedelta(minutes=5), 10,
                     temps, [50.27] * n)
    with TestClient(create_app(tmp_path / "web.db")) as client:
        vid, _ = pharmacy(client, "Ромашка", ["65734"])
        page = upload(client, p)
        assert "Ромашка · Торговый зал · А1" in page and "Без пары — назначьте" not in page
        r = client.post(f"/visit/{vid}/build", follow_redirects=False)
        assert r.status_code == 303
        page = client.get(f"/visit/{vid}").text
        assert "+25,04" in page
        z = zipfile.ZipFile(io.BytesIO(client.get(f"/visit/{vid}/package.zip").content))
        name = next(x for x in z.namelist() if x.endswith("мониторинг/торговый зал/А1 1,6 65734.xlsx"))
        ws = openpyxl.load_workbook(io.BytesIO(z.read(name))).active
        assert ws["A1"].value == ">>Имя логгера:65734"
        assert ">>Период регистрации: 10 минут" in [ws.cell(i, 1).value for i in range(1, 9)]
        assert ws["D11"].value == pytest.approx(21.43) and ws["D11"].number_format == "0.00"
        assert ws["E11"].value == pytest.approx(50.27) and ws["E11"].number_format == "0.00"
        avg = next(r for r in range(11, ws.max_row + 1) if ws.cell(r, 1).value == "среднее:")
        assert ws.cell(avg, 4).number_format == "0.0"
        assert any(x.endswith("мониторинг/логгеры/65734.xlsx") for x in z.namelist())
