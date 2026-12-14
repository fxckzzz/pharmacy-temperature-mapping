"""Хранение выездов и реестра приборов в папке data/ (простые YAML-файлы, их можно открыть и поправить руками).

data/
  реестр.yaml                     — приборы: номер → заводской №, поверка
  состояние.yaml                  — активный выезд
  выезды/<дата>_<название>/
      выезд.yaml                  — данные выезда (тот же формат, что читает ядро)
      логгеры/                    — присланные файлы выгрузок
      результат/                  — Отчет.docx, Протокол.docx, отклонения.xlsx
"""
from __future__ import annotations

import re
from datetime import datetime, date
from pathlib import Path

import yaml

from ..parser import read_logger, LoggerFileError
from .forms import parse_mode

DT = "%d.%m.%Y %H:%M"


def _load(p: Path, default):
    if p.exists():
        return yaml.safe_load(p.read_text(encoding="utf-8")) or default
    return default


def _dump(p: Path, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")
    tmp.replace(p)


def _d(s) -> date | None:
    try:
        return datetime.strptime(str(s).strip(), "%d.%m.%Y").date()
    except (ValueError, TypeError):
        return None


class BotError(Exception):
    """Понятная пользователю ошибка."""


class Store:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        (self.root / "выезды").mkdir(parents=True, exist_ok=True)

    # ---------- реестр приборов ----------
    @property
    def registry_path(self):
        return self.root / "реестр.yaml"

    def registry(self) -> dict:
        return _load(self.registry_path, {})

    def add_device(self, d: dict) -> str:
        num = re.sub(r"\D", "", d["логгер"])[-5:].zfill(5)
        for k in ("поверка", "поверка_до"):
            if not _d(d.get(k)):
                raise BotError(f"Не понял дату «{d.get(k)}». Нужно ДД.ММ.ГГГГ.")
        reg = self.registry()
        reg[num] = {"серийный": d["серийный"].strip(), "поверка": d["поверка"].strip(), "поверка_до": d["поверка_до"].strip()}
        _dump(self.registry_path, dict(sorted(reg.items())))
        return num

    # ---------- выезды ----------
    def _state(self):
        return _load(self.root / "состояние.yaml", {})

    def _set_state(self, s):
        _dump(self.root / "состояние.yaml", s)

    def active_id(self) -> str | None:
        vid = self._state().get("активный")
        return vid if vid and (self.root / "выезды" / vid).exists() else None

    def set_active(self, vid: str):
        if not (self.root / "выезды" / vid).exists():
            raise BotError("Такого выезда нет.")
        s = self._state(); s["активный"] = vid; self._set_state(s)

    def list_visits(self) -> list[str]:
        return sorted((p.name for p in (self.root / "выезды").iterdir() if p.is_dir()), reverse=True)

    def vdir(self, vid: str | None = None) -> Path:
        vid = vid or self.active_id()
        if not vid:
            raise BotError("Нет активного выезда. Начните с /new.")
        return self.root / "выезды" / vid

    def visit(self, vid=None) -> dict:
        return _load(self.vdir(vid) / "выезд.yaml", {})

    def save_visit(self, v: dict, vid=None):
        _dump(self.vdir(vid) / "выезд.yaml", v)

    def new_visit(self, org: dict, now: datetime) -> str:
        slug = re.sub(r"[^\wА-Яа-яЁё]+", "_", org.get("название", "объект")).strip("_")[:40] or "объект"
        vid = f"{now:%Y-%m-%d_%H%M}_{slug}"
        org = {"вид": "Аптека", **org}
        org.setdefault("название_в_заголовке", org["название"])
        (self.root / "выезды" / vid / "логгеры").mkdir(parents=True, exist_ok=True)
        _dump(self.root / "выезды" / vid / "выезд.yaml",
              {"организация": org, "дата_выезда": f"{now:%d.%m.%Y}", "сутки": 3, "помещения": []})
        self.set_active(vid)
        return vid

    def update_org(self, org: dict):
        v = self.visit(); v["организация"].update(org); self.save_visit(v)

    def room_names(self, fridges: bool | None = None) -> list[str]:
        out = []
        for r in self.visit().get("помещения", []):
            is_fr = r.get("тип") == "холодильник"
            if fridges is None or fridges == is_fr:
                out.append(r["название"])
        return out

    def _room(self, v, name):
        for r in v.get("помещения", []):
            if r["название"].strip().lower() == name.strip().lower():
                return r
        return None

    def add_room(self, d: dict) -> list[str]:
        v = self.visit()
        warns = []
        r = self._room(v, d["название"])
        if r is None:
            r = {"название": d["название"].strip(), "тип": "помещение", "точки": []}
            v["помещения"].append(r)
        else:
            warns.append(f"«{r['название']}» уже было — данные обновлены.")
        for k, val in d.items():
            if k != "название":
                r[{"наблюдения": "наблюдения"}.get(k, k)] = val
        self.save_visit(v)
        return warns

    def add_fridge(self, d: dict) -> list[str]:
        v = self.visit()
        warns = []
        mode = parse_mode(d.get("режим", ""))
        if not mode:
            raise BotError("Режим холодильника: напишите 2-8 или 8-15.")
        name = d["название"].strip()
        if re.fullmatch(r"№?\s*\d+", name):
            name = "Холодильник №" + re.sub(r"\D", "", name)
        if not self._room(v, d["в_помещении"]):
            warns.append(f"Помещения «{d['в_помещении']}» пока нет — добавьте его через /room.")
        r = self._room(v, name)
        if r is None:
            r = {"название": name, "тип": "холодильник", "точки": []}
            v["помещения"].append(r)
        else:
            warns.append(f"«{name}» уже был — данные обновлены.")
        r["норма_t"] = list(mode)
        for k, val in d.items():
            if k not in ("название", "режим"):
                r[k] = val
        self.save_visit(v)
        return warns

    def busy_elsewhere(self, num: str) -> str | None:
        cur = self.active_id()
        for vid in self.list_visits():
            if vid == cur:
                continue
            v = self.visit(vid)
            for r in v.get("помещения", []):
                for p in r.get("точки", []):
                    if p.get("логгер") == num and not p.get("снятие"):
                        return vid
        return None

    def add_logger(self, room_name: str, d: dict, now: datetime) -> list[str]:
        v = self.visit()
        r = self._room(v, room_name)
        if r is None:
            raise BotError(f"Нет помещения «{room_name}».")
        num = re.sub(r"\D", "", d["логгер"])[-5:].zfill(5)
        warns = []
        reg = self.registry().get(num)
        if not reg:
            warns.append(f"Логгера {num} нет в реестре приборов — добавьте через /device (нужны заводской № и поверка).")
        else:
            until = _d(reg.get("поверка_до"))
            if until and until < now.date():
                raise BotError(f"У логгера {num} поверка истекла {until:%d.%m.%Y}. Его нельзя ставить.")
            if until and (until - now.date()).days < 3:
                raise BotError(f"У логгера {num} поверка истекает {until:%d.%m.%Y} — раньше конца теста.")
            if until and (until - now.date()).days <= 30:
                warns.append(f"У логгера {num} поверка истекает {until:%d.%m.%Y}.")
        other = self.busy_elsewhere(num)
        if other:
            warns.append(f"Логгер {num} числится установленным на другом выезде ({other}) — проверьте.")
        for rr in v["помещения"]:
            for p in rr["точки"]:
                if p["логгер"] == num and not p.get("снятие"):
                    raise BotError(f"Логгер {num} уже стоит здесь: {rr['название']}, точка {p['точка']}.")
        p = {"точка": d["точка"].strip(), "логгер": num, "установка": now.strftime(DT)}
        if reg:
            p.update({"серийный": str(reg["серийный"]), "поверка": reg["поверка"], "поверка_до": reg["поверка_до"]})
        for k in ("полка", "t_термометр"):
            if d.get(k):
                p[k] = d[k]
        if "t_термометр" not in p and r.get("тип") == "холодильник" and r.get("t_установка"):
            p["t_термометр"] = r["t_установка"]
        r["точки"].append(p)
        self.save_visit(v)
        return warns

    def installed(self) -> list[tuple[str, str, str, str | None]]:
        """(помещение, точка, логгер, снятие)"""
        return [(r["название"], p["точка"], p["логгер"], p.get("снятие"))
                for r in self.visit().get("помещения", []) for p in r.get("точки", [])]

    def remove_logger(self, num: str | None, now: datetime) -> list[str]:
        """num=None — снять все. Возвращает снятые номера."""
        v = self.visit(); done = []
        for r in v["помещения"]:
            for p in r["точки"]:
                if (num is None or p["логгер"] == num) and not p.get("снятие"):
                    p["снятие"] = now.strftime(DT); done.append(p["логгер"])
        self.save_visit(v)
        return done

    def undo_remove(self, num: str):
        v = self.visit()
        for r in v["помещения"]:
            for p in r["точки"]:
                if p["логгер"] == num:
                    p.pop("снятие", None)
        self.save_visit(v)

    def save_logger_file(self, name: str, content: bytes) -> tuple[str, str]:
        """Сохраняет файл, возвращает (номер логгера, сообщение)."""
        d = self.vdir() / "логгеры"; d.mkdir(exist_ok=True)
        safe = re.sub(r"[^\w.\-]+", "_", Path(name).name)
        p = d / safe
        p.write_bytes(content)
        try:
            lf = read_logger(p)
        except LoggerFileError as e:
            p.unlink()
            raise BotError(str(e))
        num = lf.logger_id
        where = [(r, t) for r, t, n, _ in self.installed() if n == num]
        if where:
            msg = f"Файл {safe}: логгер {num} → {where[0][0]}, точка {where[0][1]}. Записей: {len(lf.records)}."
        else:
            msg = f"Файл {safe}: логгер {num} — в этом выезде такого логгера нет. Файл сохранён, но в отчёт не попадёт."
        return num, msg

    def files_status(self) -> tuple[list[str], list[str]]:
        """(логгеры с файлами, логгеры без файлов)"""
        have = set()
        for f in (self.vdir() / "логгеры").glob("*"):
            try:
                have.add(read_logger(f).logger_id)
            except Exception:
                pass
        nums = [n for _, _, n, _ in self.installed()]
        return [n for n in nums if n in have], [n for n in nums if n not in have]
