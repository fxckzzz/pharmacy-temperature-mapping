"""База выездов для сайта (SQLite, один файл).

Аптека (выезд) → помещения → точки (А1, А2… + номер логгера + время установки).
Аптека → холодильники (№, режим по приказу, тест на отключение) → полки (полка + логгер).

Все поля бланка меняются одной функцией update(): она проверяет значение и возвращает,
что показать в поле, предупреждения и поля, которые заполнились сами (время установки).
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS visits(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    representative TEXT NOT NULL DEFAULT '',
    build_year TEXT NOT NULL DEFAULT '',
    wall_material TEXT NOT NULL DEFAULT '',
    activity TEXT NOT NULL DEFAULT '',
    season TEXT NOT NULL DEFAULT 'теплое'
);
CREATE TABLE IF NOT EXISTS rooms(
    id INTEGER PRIMARY KEY,
    visit_id INTEGER NOT NULL REFERENCES visits(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    windows INTEGER,
    heating INTEGER,
    ventilation INTEGER,
    ac_model TEXT NOT NULL DEFAULT '',
    ac_type TEXT NOT NULL DEFAULT '',
    t_install REAL
);
CREATE TABLE IF NOT EXISTS points(
    id INTEGER PRIMARY KEY,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    code TEXT NOT NULL DEFAULT '',
    logger TEXT NOT NULL DEFAULT '',
    installed_at TEXT NOT NULL DEFAULT '',
    height REAL
);
CREATE TABLE IF NOT EXISTS fridges(
    id INTEGER PRIMARY KEY,
    visit_id INTEGER NOT NULL REFERENCES visits(id) ON DELETE CASCADE,
    room_id INTEGER REFERENCES rooms(id) ON DELETE SET NULL,
    number INTEGER,
    serial TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT '',
    t_thermometer REAL,
    shelves_count INTEGER,
    fill TEXT NOT NULL DEFAULT '',
    test_off TEXT NOT NULL DEFAULT '',
    test_on TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS shelves(
    id INTEGER PRIMARY KEY,
    fridge_id INTEGER NOT NULL REFERENCES fridges(id) ON DELETE CASCADE,
    shelf INTEGER,
    logger TEXT NOT NULL DEFAULT '',
    installed_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS files(
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    stored TEXT NOT NULL,
    logger TEXT NOT NULL DEFAULT '',
    first_at TEXT NOT NULL DEFAULT '',
    last_at TEXT NOT NULL DEFAULT '',
    uploaded_at TEXT NOT NULL,
    batch TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS schemes(
    visit_id INTEGER PRIMARY KEY REFERENCES visits(id) ON DELETE CASCADE,
    width INTEGER,
    height INTEGER,
    canvas TEXT NOT NULL DEFAULT '',
    meta TEXT NOT NULL DEFAULT '',
    plan_at TEXT NOT NULL DEFAULT '',
    saved_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS visits_day ON visits(started_at);
CREATE INDEX IF NOT EXISTS files_batch ON files(batch);
CREATE INDEX IF NOT EXISTS points_logger ON points(logger);
CREATE INDEX IF NOT EXISTS shelves_logger ON shelves(logger);
"""

DT = "%Y-%m-%dT%H:%M"          # формат поля datetime-local в браузере
AC_TYPES = ("напольный", "настенный", "мобильный")
MODES = ("2-8", "8-15")
SEASONS = ("теплое", "холодное")  # тестирование «на теплое» / «на холодное» — свои шаблоны
HEIGHT = 1.6                    # высота точки по умолчанию, м («А1 1,6»)
# поздние поля: старая база дополняется при подключении
_ADDED = {
    "visits": {"season": "TEXT NOT NULL DEFAULT 'теплое'"},
    "points": {"file_id": "INTEGER REFERENCES files(id) ON DELETE SET NULL",
               "height": "REAL", "recommended": "INTEGER NOT NULL DEFAULT 0"},
    "shelves": {"file_id": "INTEGER REFERENCES files(id) ON DELETE SET NULL",
                "recommended": "INTEGER NOT NULL DEFAULT 0"},
}
TABLES = {"visit": "visits", "room": "rooms", "point": "points", "fridge": "fridges", "shelf": "shelves"}


class ValidationError(ValueError):
    """Значение поля не подходит; текст показывается под полем."""


def now() -> datetime:
    """Текущее время с точностью до минуты. KART_TZ (например Asia/Almaty) — для сервера в другом поясе."""
    tz = os.environ.get("KART_TZ")
    if tz:
        from zoneinfo import ZoneInfo
        t = datetime.now(ZoneInfo(tz)).replace(tzinfo=None)
    else:
        t = datetime.now()
    return t.replace(second=0, microsecond=0)


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    # шаг 2: файл выгрузки у точки и полки; шаг 3: режим аптеки и высота точки;
    # шаг 5: рекомендованная точка (для отчёта и его схемы)
    for table, cols in _ADDED.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    # «Загрузка логгеров», список «Без пары»: без этих индексов за год работы (20 тыс. файлов) экран открывается секундами
    conn.execute("CREATE INDEX IF NOT EXISTS points_file ON points(file_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS shelves_file ON shelves(file_id)")
    conn.execute("PRAGMA user_version = 6")
    conn.commit()
    return conn


# ---------- разбор значений полей ----------

def _text(v: str, conn, row):
    return v.strip(), []


def _plusminus(v: str, conn, row):
    v = v.strip()
    if v in ("", "+", "-", "−"):
        return {"": None, "+": 1, "-": 0, "−": 0}[v], []
    raise ValidationError("Выберите + или −")


def _choice(options, default: str = ""):
    def parse(v: str, conn, row):
        v = v.strip() or default
        if v and v not in options:
            raise ValidationError("Выберите: " + ", ".join(options))
        return v, []
    return parse


def _integer(lo: int, hi: int):
    def parse(v: str, conn, row):
        v = v.strip()
        if not v:
            return None, []
        if not v.isdigit() or not lo <= int(v) <= hi:
            raise ValidationError(f"Нужно целое число от {lo} до {hi}")
        return int(v), []
    return parse


def parse_temp(v: str) -> float | None:
    s = re.sub(r"[\s°CcСс]", "", v or "").replace(",", ".").replace("−", "-")
    if not s:
        return None
    try:
        t = float(s)
    except ValueError:
        raise ValidationError("Нужно число, например 20,5. Если термометр не работает — оставьте поле пустым")
    if not -50 <= t <= 60:
        raise ValidationError("Температура вне разумных пределов (−50…+60)")
    return t


def fmt_temp(t) -> str:
    if t is None:
        return ""
    return f"{t:g}".replace(".", ",")


def _temp(v: str, conn, row):
    return parse_temp(v), []


def _number(lo: float, hi: float, what: str):
    """Необязательное число с запятой или точкой («1,6», «-0,4», «+1,2»)."""
    def parse(v: str, conn, row):
        s = re.sub(r"\s", "", v or "").replace(",", ".").replace("−", "-")
        if not s:
            return None, []
        try:
            x = float(s)
        except ValueError:
            raise ValidationError(f"Нужно число, например {what}")
        if not lo <= x <= hi:
            raise ValidationError(f"Допустимо от {fmt_temp(lo)} до {fmt_temp(hi)}")
        return round(x, 2), []
    return parse


def _datetime(required: bool = False):
    def parse(v: str, conn, row):
        v = v.strip()
        if not v:
            if required:
                raise ValidationError("Укажите дату и время")
            return "", []
        try:
            return datetime.strptime(v[:16], DT).strftime(DT), []
        except ValueError:
            raise ValidationError("Нужны дата и время")
    return parse


def _logger(v: str, conn, row):
    num = re.sub(r"\s", "", v)
    if num and not num.isdigit():
        raise ValidationError("Номер логгера — только цифры")
    warns = []
    if num and len(num) != 5:
        warns.append("Обычно номер логгера из 5 цифр — проверьте")
    return num, warns


def _flag(v: str, conn, row):
    v = v.strip()
    if v not in ("", "0", "1"):
        raise ValidationError("Нужно 0 или 1")
    return int(v == "1"), []


def _fridge_room(v: str, conn, row):
    v = v.strip()
    if not v:
        return None, []
    ok = v.isdigit() and conn.execute(
        "SELECT 1 FROM rooms WHERE id=? AND visit_id=?", (int(v), row["visit_id"])).fetchone()
    if not ok:
        raise ValidationError("Помещение не найдено в этой аптеке")
    return int(v), []


FIELDS = {
    "visit": {
        "name": _text, "address": _text, "started_at": _datetime(required=True),
        "representative": _text, "build_year": _text, "wall_material": _text, "activity": _text,
        "season": _choice(SEASONS, default=SEASONS[0]),
    },
    "room": {
        "name": _text, "windows": _plusminus, "heating": _plusminus, "ventilation": _plusminus,
        "ac_model": _text, "ac_type": _choice(AC_TYPES), "t_install": _temp,
    },
    "point": {"code": _text, "logger": _logger, "installed_at": _datetime(),
              "height": _number(0.1, 10, "1,6"), "recommended": _flag},
    "fridge": {
        "number": _integer(1, 99), "serial": _text, "model": _text, "mode": _choice(MODES),
        "t_thermometer": _temp, "shelves_count": _integer(1, 30), "fill": _text,
        "room_id": _fridge_room, "test_off": _datetime(), "test_on": _datetime(),
    },
    "shelf": {"shelf": _integer(1, 30), "logger": _logger, "installed_at": _datetime(), "recommended": _flag},
}


def _display(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return fmt_temp(v)
    return str(v)


# ---------- выезды ----------

def create_visit(conn, when: datetime | None = None) -> int:
    when = when or now()
    cur = conn.execute("INSERT INTO visits(started_at) VALUES (?)", (when.strftime(DT),))
    conn.commit()
    return cur.lastrowid


def list_visits(conn, day: date) -> list[dict]:
    rows = conn.execute(
        """SELECT v.*,
             (SELECT count(*) FROM rooms r WHERE r.visit_id=v.id) AS rooms_n,
             (SELECT count(*) FROM fridges f WHERE f.visit_id=v.id) AS fridges_n,
             (SELECT count(*) FROM points p JOIN rooms r ON p.room_id=r.id
                WHERE r.visit_id=v.id AND p.logger<>'')
           + (SELECT count(*) FROM shelves s JOIN fridges f ON s.fridge_id=f.id
                WHERE f.visit_id=v.id AND s.logger<>'') AS loggers_n
           FROM visits v WHERE substr(v.started_at,1,10)=? ORDER BY v.started_at, v.id""",
        (day.isoformat(),)).fetchall()
    return [dict(r) for r in rows]


def _fold(s: str | None) -> str:
    """Для поиска: без разницы между «Ё» и «е», большими и маленькими буквами."""
    return (s or "").casefold().replace("ё", "е")


def all_visits(conn, q: str = "", limit: int = 50, offset: int = 0) -> list[dict]:
    """Все аптеки за все дни, новые сверху. Только то, что нужно для списка (лёгкий запрос).
    q — часть названия или адреса."""
    conn.create_function("fold", 1, _fold, deterministic=True)
    where, args = "", []
    if q.strip():
        where, args = "WHERE instr(fold(name) || ' ' || fold(address), ?) > 0", [_fold(q.strip())]
    rows = conn.execute(
        f"SELECT id, name, address, started_at FROM visits {where} "
        "ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    return [dict(r) for r in rows]


def get_visit(conn, visit_id: int) -> dict | None:
    v = conn.execute("SELECT * FROM visits WHERE id=?", (visit_id,)).fetchone()
    if not v:
        return None
    v = dict(v)
    day = v["started_at"][:10]
    v["rooms"] = []
    for r in conn.execute("SELECT * FROM rooms WHERE visit_id=? ORDER BY id", (visit_id,)):
        r = dict(r)
        r["points"] = []
        for p in conn.execute("SELECT * FROM points WHERE room_id=? ORDER BY id", (r["id"],)):
            p = dict(p)
            p["warnings"] = conflicts(conn, p["logger"], day, "point", p["id"])
            p["file"] = _file_name(conn, p["file_id"])
            r["points"].append(p)
        v["rooms"].append(r)
    v["fridges"] = []
    for f in conn.execute("SELECT * FROM fridges WHERE visit_id=? ORDER BY id", (visit_id,)):
        f = dict(f)
        f["shelves"] = []
        for s in conn.execute("SELECT * FROM shelves WHERE fridge_id=? ORDER BY id", (f["id"],)):
            s = dict(s)
            s["warnings"] = conflicts(conn, s["logger"], day, "shelf", s["id"])
            s["file"] = _file_name(conn, s["file_id"])
            f["shelves"].append(s)
        v["fridges"].append(f)
    return v


def _file_name(conn, file_id) -> str:
    """Имя привязанного файла выгрузки ("" — файла нет)."""
    if not file_id:
        return ""
    r = conn.execute("SELECT name FROM files WHERE id=?", (file_id,)).fetchone()
    return r[0] if r else ""


# ---------- добавление строк ----------

_CODE = re.compile(r"^[AaАа]\s*(\d+)")


def add_room(conn, visit_id: int) -> int:
    cur = conn.execute("INSERT INTO rooms(visit_id) VALUES (?)", (visit_id,))
    conn.commit()
    return cur.lastrowid


def add_point(conn, room_id: int) -> int:
    nums = [int(m.group(1)) for (c,) in conn.execute("SELECT code FROM points WHERE room_id=?", (room_id,))
            if (m := _CODE.match(c.strip()))]
    code = f"А{max(nums, default=0) + 1}"     # кириллическая «А», как в отчёте
    # высота — как у предыдущей точки помещения, у первой 1,6 м (её можно поправить или стереть)
    last = conn.execute("SELECT height FROM points WHERE room_id=? ORDER BY id DESC LIMIT 1", (room_id,)).fetchone()
    height = last[0] if last else HEIGHT
    cur = conn.execute("INSERT INTO points(room_id, code, height) VALUES (?, ?, ?)", (room_id, code, height))
    conn.commit()
    return cur.lastrowid


def add_fridge(conn, visit_id: int) -> int:
    (n,) = conn.execute("SELECT coalesce(max(number), 0) + 1 FROM fridges WHERE visit_id=?",
                        (visit_id,)).fetchone()
    cur = conn.execute("INSERT INTO fridges(visit_id, number) VALUES (?, ?)", (visit_id, n))
    conn.commit()
    return cur.lastrowid


def add_shelf(conn, fridge_id: int) -> int:
    """Первая строка — полка 1, вторая — последняя полка (по «Кол-во полок»), дальше пусто."""
    (count,) = conn.execute("SELECT count(*) FROM shelves WHERE fridge_id=?", (fridge_id,)).fetchone()
    (last,) = conn.execute("SELECT shelves_count FROM fridges WHERE id=?", (fridge_id,)).fetchone()
    shelf = 1 if count == 0 else (last if count == 1 and last and last > 1 else None)
    cur = conn.execute("INSERT INTO shelves(fridge_id, shelf) VALUES (?, ?)", (fridge_id, shelf))
    conn.commit()
    return cur.lastrowid


def place_logger(conn, visit_id: int, where: str, logger: str, *, room_name: str = "",
                 height: str = "", shelf: str = "") -> tuple[str, list[str]]:
    """Логгер со схемы одним действием: точка А{n} в помещении («room:<id>» или «new» — новое помещение)
    или полка холодильника («fridge:<id>»). Время установки — «сейчас» (как при вводе номера в карточке).
    → (ref для схемы «p:12» / «s:5», предупреждения). Если что-то введено неверно — ValidationError
    и ничего не создано; чужое помещение/холодильник — LookupError.
    Тот же логгер в том же месте второй раз (двойное нажатие, повтор после обрыва связи) — та же точка."""
    num, warns = _logger(logger or "", conn, None)
    if not num:
        raise ValidationError("Введите номер логгера")
    kind, _, id_ = (where or "").partition(":")
    id_ = int(id_) if id_.isdigit() else 0
    if kind == "fridge":
        if not conn.execute("SELECT 1 FROM fridges WHERE id=? AND visit_id=?", (id_, visit_id)).fetchone():
            raise LookupError(where)
        shelf_no, _ = _integer(1, 30)(shelf or "", conn, None)
        old = conn.execute("SELECT id FROM shelves WHERE fridge_id=? AND logger=?", (id_, num)).fetchone()
        sid = old[0] if old else add_shelf(conn, id_)
        if shelf_no is not None:
            update(conn, "shelf", sid, "shelf", str(shelf_no))
        return f"s:{sid}", warns + update(conn, "shelf", sid, "logger", num)["warnings"]
    if kind not in ("room", "new"):
        raise LookupError(where)
    h, _ = FIELDS["point"]["height"](height or "", conn, None)
    if kind == "room":
        if not conn.execute("SELECT 1 FROM rooms WHERE id=? AND visit_id=?", (id_, visit_id)).fetchone():
            raise LookupError(where)
        rid = id_
    else:
        rid = add_room(conn, visit_id)
        update(conn, "room", rid, "name", room_name or "")
    old = conn.execute("SELECT id FROM points WHERE room_id=? AND logger=?", (rid, num)).fetchone()
    pid = old[0] if old else add_point(conn, rid)
    if h is not None:
        update(conn, "point", pid, "height", str(h))
    return f"p:{pid}", warns + update(conn, "point", pid, "logger", num)["warnings"]


def get_point(conn, point_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM points WHERE id=?", (point_id,)).fetchone()
    return dict(r) if r else None


def get_shelf(conn, shelf_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM shelves WHERE id=?", (shelf_id,)).fetchone()
    return dict(r) if r else None


def visit_of(conn, kind: str, id_: int) -> int | None:
    """id аптеки, к которой относится строка."""
    q = {
        "visit": "SELECT id FROM visits WHERE id=?",
        "room": "SELECT visit_id FROM rooms WHERE id=?",
        "point": "SELECT r.visit_id FROM points p JOIN rooms r ON p.room_id=r.id WHERE p.id=?",
        "fridge": "SELECT visit_id FROM fridges WHERE id=?",
        "shelf": "SELECT f.visit_id FROM shelves s JOIN fridges f ON s.fridge_id=f.id WHERE s.id=?",
    }[kind]
    r = conn.execute(q, (id_,)).fetchone()
    return r[0] if r else None


# ---------- изменение и удаление ----------

def update(conn, kind: str, id_: int, field: str, value: str) -> dict:
    """Сохраняет одно поле. → {"value": что показать в поле, "warnings": [...], "set": {поле: значение}}."""
    spec = FIELDS.get(kind, {})
    if field not in spec:
        raise ValidationError("Такого поля нет")
    table = TABLES[kind]
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (id_,)).fetchone()
    if row is None:
        raise LookupError(kind)
    stored, warnings = spec[field](str(value if value is not None else ""), conn, row)
    changes = {field: stored}
    if field == "logger" and stored and not row["installed_at"]:
        changes["installed_at"] = now().strftime(DT)
    sets = ", ".join(f"{k}=?" for k in changes)
    conn.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*changes.values(), id_))
    if field == "recommended" and stored:      # рекомендованная точка — одна на помещение и на холодильник
        parent = {"point": "room_id", "shelf": "fridge_id"}[kind]
        conn.execute(f"UPDATE {table} SET recommended=0 WHERE {parent}=? AND id<>?", (row[parent], id_))
    conn.commit()
    if field == "logger" and stored:
        warnings += conflicts(conn, stored, _day_of(conn, kind, id_), kind, id_)
    return {
        "value": _display(stored),
        "warnings": warnings,
        "set": {k: _display(v) for k, v in changes.items() if k != field},
    }


def delete(conn, kind: str, id_: int) -> None:
    conn.execute(f"DELETE FROM {TABLES[kind]} WHERE id=?", (id_,))
    conn.commit()


# ---------- один логгер в двух местах ----------

def _day_of(conn, kind: str, id_: int) -> str:
    vid = visit_of(conn, kind, id_)
    (started,) = conn.execute("SELECT started_at FROM visits WHERE id=?", (vid,)).fetchone()
    return started[:10]


def conflicts(conn, logger: str, day: str, kind: str, id_: int) -> list[str]:
    """Где ещё стоит этот логгер в тот же день (в любой аптеке, кроме этой строки)."""
    if not logger:
        return []
    rows = conn.execute(
        """SELECT 'point' AS kind, p.id, v.name AS visit, r.name AS place, p.code AS spot
             FROM points p JOIN rooms r ON p.room_id=r.id JOIN visits v ON r.visit_id=v.id
            WHERE p.logger=? AND substr(v.started_at,1,10)=?
           UNION ALL
           SELECT 'shelf', s.id, v.name, 'холодильник №' || coalesce(f.number, '?'),
                  'полка ' || coalesce(s.shelf, '?')
             FROM shelves s JOIN fridges f ON s.fridge_id=f.id JOIN visits v ON f.visit_id=v.id
            WHERE s.logger=? AND substr(v.started_at,1,10)=?""",
        (logger, day, logger, day)).fetchall()
    out = []
    for r in rows:
        if (r["kind"], r["id"]) == (kind, id_):
            continue
        visit = r["visit"] or "аптека без названия"
        place = r["place"] or "помещение без названия"
        out.append(f"Логгер {logger} в этот день уже стоит: «{visit}», {place}, {r['spot']}")
    return out
