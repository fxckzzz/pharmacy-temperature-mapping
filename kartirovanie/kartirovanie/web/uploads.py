"""Загрузка выгрузок логгеров и раскладка по аптекам и точкам.

Файл сохраняется в папку files/ под своим SHA-256, поэтому тот же файл второй раз не дублируется.
Номер логгера и период записи берутся из самого файла (ядро: parser.read_logger).
Пара для файла: тот же номер логгера в карточке аптеки и время установки внутри периода записи файла.
Поэтому один логгер, который стоял в разных аптеках в разные дни, не путается.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from pathlib import Path

from ..parser import LoggerFileError, read_logger
from . import db

TS = "%Y-%m-%dT%H:%M:%S"
SLACK = timedelta(days=1)   # логгер могли запустить чуть позже, чем вписано время установки
KNOWN = (".xls", ".xlsx", ".txt", ".csv")

# все места, куда может стоять логгер: точки помещений и полки холодильников
PLACES = """
SELECT 'point' AS kind, p.id, p.logger, p.installed_at, p.file_id, v.id AS visit_id, v.name AS visit,
       v.started_at, coalesce(nullif(r.name, ''), 'помещение без названия') AS place, p.code AS spot
  FROM points p JOIN rooms r ON p.room_id=r.id JOIN visits v ON r.visit_id=v.id
UNION ALL
SELECT 'shelf', s.id, s.logger, s.installed_at, s.file_id, v.id, v.name, v.started_at,
       'Холодильник №' || coalesce(f.number, '?'), 'полка ' || coalesce(s.shelf, '?')
  FROM shelves s JOIN fridges f ON s.fridge_id=f.id JOIN visits v ON f.visit_id=v.id
"""
ORDER = " ORDER BY started_at, visit_id, kind, id"


def label(row) -> str:
    return f"{row['visit'] or 'аптека без названия'} · {row['place']} · {row['spot']}"


def get_file(conn, file_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    return dict(r) if r else None


def places(conn, file_id: int) -> list[str]:
    """Куда назначен файл: «Аптека · Помещение · А1»."""
    return [label(r) for r in conn.execute(f"SELECT * FROM ({PLACES}) WHERE file_id=?" + ORDER, (file_id,))]


def info(conn, file_id: int) -> dict:
    f = get_file(conn, file_id)
    f["places"] = places(conn, file_id)
    f["hints"] = date_hints(conn, f)
    return f


def date_hints(conn, f: dict) -> list[str]:
    """Файл без пары, хотя точка с этим логгером есть: почти всегда не то время установки."""
    if f["error"] or not f["logger"] or f["places"]:
        return []
    first, last = datetime.strptime(f["first_at"], TS), datetime.strptime(f["last_at"], TS)
    lo, hi = (first - SLACK).strftime(db.DT), f["last_at"][:16]
    out = []
    for r in conn.execute(f"SELECT * FROM ({PLACES}) WHERE logger=?" + ORDER, (f["logger"],)):
        if r["installed_at"] and lo <= r["installed_at"] <= hi:
            continue    # дата подходит, там просто остался другой файл этого логгера
        when = (f"время установки там {datetime.strptime(r['installed_at'], db.DT):%d.%m.%Y %H:%M}"
                if r["installed_at"] else "время установки там не указано")
        out.append(f"Логгер {f['logger']} есть в «{label(r)}», но {when}, а файл записан "
                   f"с {first:%d.%m.%Y %H:%M} по {last:%d.%m.%Y %H:%M}. Исправьте время установки "
                   f"в карточке аптеки и загрузите файл ещё раз или назначьте его вручную ниже.")
    return out


# ---------- загрузка ----------

def save_upload(conn, files_dir: Path, name: str, data: bytes, batch: str) -> dict:
    """Сохраняет файл, читает номер логгера и период, назначает на точки.
    → info(файл) + {"replaced": [имена файлов, которые этот файл заменил]}."""
    name = Path(name).name or "файл"
    sha = hashlib.sha256(data).hexdigest()
    now = db.now().strftime(db.DT)
    row = conn.execute("SELECT id FROM files WHERE sha256=?", (sha,)).fetchone()
    if row:
        file_id = row["id"]
        conn.execute("UPDATE files SET batch=?, uploaded_at=? WHERE id=?", (batch, now, file_id))
    else:
        suffix = Path(name).suffix.lower()
        stored = sha + (suffix if suffix in KNOWN else ".dat")
        files_dir = Path(files_dir)
        files_dir.mkdir(parents=True, exist_ok=True)
        (files_dir / stored).write_bytes(data)
        logger = first = last = error = ""
        try:
            lf = read_logger(files_dir / stored)
            ts = [r.ts for r in lf.records]
            logger, first, last = lf.logger_id, min(ts).strftime(TS), max(ts).strftime(TS)
        except LoggerFileError as e:
            error = str(e).replace(stored, name)
        except Exception as e:  # повреждённый файл не должен ронять загрузку остальных
            error = f"{name}: не удалось прочитать ({e.__class__.__name__})."
        file_id = conn.execute(
            """INSERT INTO files(sha256, name, stored, logger, first_at, last_at, uploaded_at, batch, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (sha, name, stored, logger, first, last, now, batch, error)).lastrowid
    conn.commit()
    replaced = auto_assign(conn, file_id)
    return info(conn, file_id) | {"replaced": replaced}


def auto_assign(conn, file_id: int) -> list[str]:
    """Назначает файл на все точки с тем же логгером, где время установки внутри периода записи.
    Если у точки уже есть файл этого логгера, остаётся тот, что записан дольше."""
    f = get_file(conn, file_id)
    if not f or f["error"] or not f["logger"]:
        return []
    lo = (datetime.strptime(f["first_at"], TS) - SLACK).strftime(db.DT)
    hi = f["last_at"][:16]
    rows = conn.execute(
        f"SELECT * FROM ({PLACES}) WHERE logger=? AND installed_at<>'' AND installed_at BETWEEN ? AND ?" + ORDER,
        (f["logger"], lo, hi)).fetchall()
    replaced = []
    for r in rows:
        if r["file_id"] == file_id:
            continue
        old = get_file(conn, r["file_id"]) if r["file_id"] else None
        if old and old["logger"] == f["logger"] and old["last_at"] >= f["last_at"]:
            continue
        if old:
            replaced.append(old["name"])
        conn.execute(f"UPDATE {db.TABLES[r['kind']]} SET file_id=? WHERE id=?", (file_id, r["id"]))
    conn.commit()
    return replaced


# ---------- ручное назначение ----------

def assign(conn, file_id: int, kind: str, row_id: int) -> None:
    f = get_file(conn, file_id)
    if kind not in ("point", "shelf") or not f or f["error"]:
        raise LookupError("Файл или точка не найдены")
    cur = conn.execute(f"UPDATE {db.TABLES[kind]} SET file_id=? WHERE id=?", (file_id, row_id))
    if cur.rowcount == 0:
        raise LookupError("Точка не найдена")
    conn.commit()


def unassign(conn, kind: str, row_id: int) -> None:
    if kind not in ("point", "shelf"):
        raise LookupError(kind)
    conn.execute(f"UPDATE {db.TABLES[kind]} SET file_id=NULL WHERE id=?", (row_id,))
    conn.commit()


# ---------- списки для экрана «Загрузка» ----------

def batch_files(conn, batch: str) -> list[dict]:
    return [info(conn, r["id"]) for r in conn.execute("SELECT id FROM files WHERE batch=? ORDER BY id", (batch,))]


def candidates(conn, f: dict) -> list[dict]:
    """Точки аптек, где этот логгер мог стоять: аптеки в дни записи файла."""
    lo = (datetime.strptime(f["first_at"], TS) - SLACK).strftime("%Y-%m-%d")
    hi = f["last_at"][:10]
    out = []
    for r in conn.execute(f"SELECT * FROM ({PLACES}) WHERE substr(started_at,1,10) BETWEEN ? AND ?" + ORDER,
                          (lo, hi)):
        day = datetime.strptime(r["started_at"][:10], "%Y-%m-%d")
        text = f"{day:%d.%m} · {label(r)} (логгер {r['logger'] or '—'})"
        if r["file_id"]:
            text += " — уже есть файл"
        out.append({"value": f"{r['kind']}:{r['id']}", "label": text, "busy": bool(r["file_id"])})
    return out


def unmatched(conn, limit: int = 100) -> list[dict]:
    """Прочитанные файлы, которые не назначены ни на одну точку."""
    rows = conn.execute(
        """SELECT * FROM files f WHERE f.error=''
             AND NOT EXISTS (SELECT 1 FROM points p WHERE p.file_id=f.id)
             AND NOT EXISTS (SELECT 1 FROM shelves s WHERE s.file_id=f.id)
           ORDER BY f.id DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(r) | {"candidates": candidates(conn, dict(r))} for r in rows]
