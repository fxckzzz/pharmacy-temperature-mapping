"""Расчёты: окно теста, сутки, min/max/среднее, округление как в Excel."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .parser import LoggerFile, Record

ONE = Decimal("0.1")
# За этими пределами — не замер, а сбой логгера (бывает 3251,2 или −2342,4): в средние не берём,
# в мониторинге значение остаётся как есть.
FAIL_T = (Decimal(-50), Decimal(100))
FAIL_RH = (Decimal(0), Decimal(100))


def failed_t(t: Decimal | None) -> bool:
    return t is not None and not FAIL_T[0] <= t <= FAIL_T[1]


def failed_rh(h: Decimal | None) -> bool:
    return h is not None and not FAIL_RH[0] <= h <= FAIL_RH[1]


def xround(x: Decimal | None, places: str = "0.1") -> Decimal | None:
    """Округление «половина вверх», как ROUND в Excel: 2,25 → 2,3; −2,25 → −2,3."""
    if x is None:
        return None
    return Decimal(x).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def fmt(x: Decimal | None, plus: bool = False) -> str:
    """1 знак после запятой, запятая как разделитель. None → «н/д»."""
    if x is None:
        return "н/д"
    s = f"{xround(x):.1f}".replace(".", ",")
    if plus and x > 0:
        s = "+" + s
    return s


def fmt_reading(x: Decimal | None, plus: bool = False) -> str:
    """Отдельный замер логгера. Логгер100 пишет десятые (1 знак, как fmt), Eclerk — сотые:
    их показываем как есть (7,96), чтобы не превратить в «8,0» замер вне нормы."""
    if x is None:
        return "н/д"
    y = xround(x, "0.01")
    if y == xround(y):
        return fmt(y, plus)
    s = f"{y:.2f}".replace(".", ",")
    return "+" + s if plus and y > 0 else s


def mean(values: list[Decimal]) -> Decimal | None:
    return (sum(values) / len(values)) if values else None


@dataclass
class Stats:
    n: int = 0
    t_min: Decimal | None = None
    t_max: Decimal | None = None
    t_mean: Decimal | None = None   # уже округлено до 0,1
    h_min: Decimal | None = None
    h_max: Decimal | None = None
    h_mean: Decimal | None = None   # уже округлено до 0,1

    @classmethod
    def of(cls, recs: list[Record]) -> "Stats":
        t = [r.temp for r in recs if r.temp is not None]
        h = [r.hum for r in recs if r.hum is not None]
        return cls(
            n=len(recs),
            t_min=min(t) if t else None, t_max=max(t) if t else None, t_mean=xround(mean(t)),
            h_min=min(h) if h else None, h_max=max(h) if h else None, h_mean=xround(mean(h)),
        )


@dataclass
class PointResult:
    """Результат по одной точке (одному логгеру) за окно теста."""
    window_start: datetime
    window_end: datetime                     # не включительно
    records: list[Record]                    # только записи внутри окна
    days: list[Stats]                        # по суткам от начала окна
    total: Stats
    dropped_before: int = 0
    dropped_after: int = 0
    notes: list[str] = field(default_factory=list)
    failed: list[Record] = field(default_factory=list)   # сбой логгера: замеры как в файле


def compute_point(lf: LoggerFile, start: datetime | None, end: datetime | None, n_days: int) -> PointResult:
    """Окно = [start, end). Если start не задан — первая запись. Если end не задан — start + n_days суток.
    Окно в любом случае не длиннее n_days суток; хвост сверх этого отбрасывается."""
    recs = sorted(lf.records, key=lambda r: r.ts)
    notes = []
    if start is None:
        start = recs[0].ts
        notes.append("Время установки не задано — окно от первой записи логгера.")
    full_end = start + timedelta(days=n_days)
    if end is None:
        end = full_end
    elif end > full_end:
        end = full_end
    elif end < full_end:
        notes.append(f"Окно короче {n_days} суток: последние сутки неполные (до {end:%d.%m.%Y %H:%M}).")
    inside, failed = [], []
    for r in recs:
        if not start <= r.ts < end:
            continue
        bad_t, bad_h = failed_t(r.temp), failed_rh(r.hum)
        if bad_t or bad_h:
            failed.append(r)
            r = replace(r, temp=None if bad_t else r.temp, hum=None if bad_h else r.hum)
        inside.append(r)
    before = sum(1 for r in recs if r.ts < start)
    after = sum(1 for r in recs if r.ts >= end)
    days = []
    for k in range(n_days):
        a = start + timedelta(days=k)
        b = min(a + timedelta(days=1), end)
        days.append(Stats.of([r for r in inside if a <= r.ts < b]))
    return PointResult(start, end, inside, days, Stats.of(inside), before, after, notes, failed)


def avg_of_rounded(values: list[Decimal | None]) -> Decimal | None:
    """«Ср.» по помещению: среднее уже округлённых значений точек, затем округление.
    Если хоть одной точки нет — None (н/д), чтобы не выдавать среднее по неполным данным."""
    if not values or any(v is None for v in values):
        return None
    return xround(mean([xround(v) for v in values]))
