"""Данные выезда (пока из YAML-файла; позже их будет заполнять бот)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path

import yaml


def _dt(v) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v
    s = str(v).strip()
    for f in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    raise ValueError(f"Не понял дату/время: {v!r} (нужно ДД.ММ.ГГГГ ЧЧ:ММ)")


def _d(v) -> date | None:
    x = _dt(v)
    return x.date() if x else None


def _dec(v) -> Decimal | None:
    if v in (None, ""):
        return None
    return Decimal(str(v).replace(",", "."))


@dataclass
class Point:
    name: str                 # «А4-п1», «А1 1,6»
    logger: str               # 5 цифр
    serial: str = ""
    calib_date: date | None = None
    calib_until: date | None = None
    installed: datetime | None = None
    removed: datetime | None = None
    t_thermometer: Decimal | None = None   # t по термометру при установке
    shelf: str = ""
    ref: str = ""             # сайт: строка базы «p:12» (точка) или «s:5» (полка) — для схемы


@dataclass
class Room:
    name: str                       # «Холодильник №2», «Торговый зал»
    kind: str                       # «помещение» | «холодильник»
    t_min: Decimal
    t_max: Decimal
    rh_max: Decimal | None
    points: list[Point]
    parent: str = ""                # для холодильника: в каком помещении стоит
    model: str = ""
    serial: str = ""
    remark: str = ""                # наблюдения для вывода («Потоки тёплого воздуха от дверей…»)
    recommendation: str = ""        # рекомендация по размещению приборов
    hold_time: str = ""             # время сохранения t при отключении
    recovery_time: str = ""         # время нагнетания t при включении
    separate_section: bool = False  # отдельный раздел (второй режим того же холодильника)
    average_row: bool | None = None # строка «Ср.»; по умолчанию — только у холодильников
    days: int | None = None         # своё число суток теста (сайт: холодильники 2); None — как у выезда

    @property
    def is_fridge(self) -> bool:
        return self.kind.startswith("холод")

    @property
    def has_avg(self) -> bool:
        return self.is_fridge if self.average_row is None else self.average_row

    @property
    def norm_t(self) -> str:
        return f"{self.t_min:g}-{self.t_max:g}"


@dataclass
class Visit:
    org_name: str                 # «ИП «Ромашка»»
    org_type: str                 # «Аптека»
    title_name: str               # как в заголовке отчёта
    address: str
    representative: str
    contract: str
    report_date: date | None
    days: int
    rooms: list[Room]
    extra: dict = field(default_factory=dict)


def load_visit(path: str | Path) -> Visit:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    org = data.get("организация", {})
    rooms = []
    for r in data.get("помещения", []):
        kind = r.get("тип", "помещение")
        is_fr = kind.startswith("холод")
        norm = r.get("норма_t") or ([2, 8] if is_fr else [15, 25])
        rh = r.get("норма_влажность", None if is_fr else 65)
        pts = []
        for p in r.get("точки", []):
            pts.append(Point(
                name=str(p["точка"]), logger=str(p["логгер"]).zfill(5),
                serial=str(p.get("серийный", "") or ""),
                calib_date=_d(p.get("поверка")), calib_until=_d(p.get("поверка_до")),
                installed=_dt(p.get("установка")), removed=_dt(p.get("снятие")),
                t_thermometer=_dec(p.get("t_термометр")), shelf=str(p.get("полка", "") or ""),
            ))
        rooms.append(Room(
            name=r["название"], kind=kind, t_min=_dec(norm[0]), t_max=_dec(norm[1]),
            rh_max=_dec(rh), points=pts, parent=r.get("в_помещении", ""),
            model=r.get("модель", ""), serial=str(r.get("серийный", "") or ""),
            remark=r.get("наблюдения", ""), recommendation=r.get("рекомендация", ""),
            hold_time=r.get("время_сохранения", ""), recovery_time=r.get("время_нагнетания", ""),
            separate_section=bool(r.get("отдельный_раздел", False)),
            average_row=r.get("строка_ср"),
        ))
    return Visit(
        org_name=org.get("название", ""), org_type=org.get("вид", "Аптека"),
        title_name=org.get("название_в_заголовке", org.get("название", "")),
        address=org.get("адрес", ""), representative=org.get("представитель", ""),
        contract=org.get("договор", ""), report_date=_d(data.get("дата_отчёта")),
        days=int(data.get("сутки", 3)), rooms=rooms, extra=data,
    )
