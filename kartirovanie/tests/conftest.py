"""Общие помощники тестов: вымышленные выгрузки логгеров в формате программы логгера."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _fmt(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def write_logger(path: Path, number: str, start: datetime, step_min: int, temps, hum=None) -> Path:
    """Текст UTF-16 с табуляцией, как выгружает программа логгера.
    temps (и hum) — список значений или функция (i, ts) → значение."""
    n = len(temps) if isinstance(temps, list) else None
    if n is None:
        raise ValueError("temps должен быть списком")
    end = start + timedelta(minutes=step_min * (n - 1))
    head = [f">>Имя логгера:000000000000{number}",
            f">>НАЧАЛО:{start:%d-%m-%Y %H:%M:%S}   КОНЕЦ:{end:%d-%m-%Y %H:%M:%S}",
            f">>Количество точек регистрации: {n}",
            f">>Период регистрации: {step_min} минут",
            ">>Единицы измерения температуры:°C"]
    if hum is not None:
        head.append(">>Единица измерения отн.влажности: %")
    head += ["", "-" * 94]
    cols = "No.  \tДАТА      \tВРЕМЯ    \tТЕМП." + ("\tОТН. ВЛАЖ." if hum is not None else "\t")
    lines = [h + "\t\t\t\t" for h in head] + [cols]
    for i in range(n):
        ts = start + timedelta(minutes=step_min * i)
        row = [str(i + 1), f"{ts:%d.%m.%Y}", f"{ts:%H:%M:%S}", _fmt(temps[i])]
        row.append(_fmt(hum[i]) if hum is not None else "")
        lines.append("\t".join(row))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-16")
    return path


@pytest.fixture
def make_logger(tmp_path):
    """make_logger("34712", start, step_min, temps, hum=None, name=None) → путь к файлу .xls"""
    def make(number, start, step_min, temps, hum=None, name=None):
        return write_logger(tmp_path / "выгрузки" / (name or f"{number}.xls"), number, start, step_min, temps, hum)
    return make
