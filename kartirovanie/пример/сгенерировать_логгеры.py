"""Создаёт синтетические выгрузки логгеров для примера (формат программы логгера: текст UTF-16 с табуляцией).

Данные вымышленные, но правдоподобные: у логгера 10002 есть короткий выход влажности за 65 %,
чтобы в примере появилась запись в логе отклонений.
"""
import math
import random
from datetime import datetime, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent / "логгеры"
START = datetime(2025, 9, 5, 10, 0, 0)
DAYS = 3


def fmt(x):
    return f"{x:.1f}".replace(".", ",")


def write(serial, room, point, step_min, temp, hum=None, note=None):
    n = DAYS * 24 * 60 // step_min
    end = START + timedelta(minutes=step_min * (n - 1))
    head = [f">>Имя логгера:{serial}",
            f">>НАЧАЛО:{START:%d-%m-%Y %H:%M:%S}   КОНЕЦ:{end:%d-%m-%Y %H:%M:%S}",
            f">>Количество точек регистрации: {n}",
            f">>Период регистрации: {step_min} минут",
            ">>Единицы измерения температуры:°C"]
    if hum:
        head.append(">>Единица измерения отн.влажности: %")
    head.append(f">>Наименование тестируемого помещения: {room}")
    if note:
        head.append(f">>{note}")
    head += [f">>Точка: {point}", "", "-" * 94]
    cols = "No.  \tДАТА      \tВРЕМЯ    \tТЕМП." + ("\tОТН. ВЛАЖ." if hum else "\t")
    lines = [h + "\t\t\t\t" for h in head] + [cols]
    for i in range(n):
        ts = START + timedelta(minutes=step_min * i)
        row = [str(i + 1), f"{ts:%d.%m.%Y}", f"{ts:%H:%M:%S}", fmt(temp(i, ts))]
        row.append(fmt(hum(i, ts)) if hum else "")
        lines.append("\t".join(row))
    OUT.mkdir(exist_ok=True)
    (OUT / f"{serial[-5:]}.xls").write_text("\r\n".join(lines) + "\r\n", encoding="utf-16")


def daily(ts, base, amp):
    return base + amp * math.sin((ts.hour + ts.minute / 60 - 9) / 24 * 2 * math.pi)


if __name__ == "__main__":
    rnd = random.Random(1)
    write("00000000000010001", "помещение хранения", "А1 1,6", 30,
          lambda i, ts: daily(ts, 22.0, 0.8) + rnd.uniform(-0.2, 0.2),
          lambda i, ts: daily(ts, 58.0, 2.0) + rnd.uniform(-0.5, 0.5))
    write("00000000000010002", "помещение хранения", "А2 1,6", 30,
          lambda i, ts: daily(ts, 21.5, 0.6) + rnd.uniform(-0.2, 0.2),
          lambda i, ts: 66.0 + rnd.uniform(0, 0.8) if 60 <= i < 63 else daily(ts, 60.0, 2.0) + rnd.uniform(-0.5, 0.5))
    for serial, point, base in (("00000000000010003", "А3-п1", 4.8), ("00000000000010004", "А4-п3", 5.6)):
        write(serial, "холодильник №1", point, 10,
              lambda i, ts, b=base: b + 0.6 * math.sin(i / 9) + rnd.uniform(-0.15, 0.15),
              note="Холодильник №1  от +2°C до +8°C")
    print("Готово:", OUT)
