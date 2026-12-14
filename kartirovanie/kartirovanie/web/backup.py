"""Ежедневная копия базы (на сервере её запускает таймер systemd каждую ночь).

python -m kartirovanie.web.backup                    — сделать копию сейчас
python -m kartirovanie.web.backup --restore ФАЙЛ     — вернуть базу из копии (сайт перед этим остановить!)

Что делает:
1. Снимок базы через «резервное копирование» SQLite (backup API): копия целая, даже если в эту
   секунду кто-то сохраняет поле. Сжимает в kartirovanie-ГГГГ-ММ-ДД_ЧЧММ.db.gz.
2. Проверяет копию: открывает, PRAGMA integrity_check, считает аптеки. Битая копия — ошибка.
3. Хранит KEEP последних копий на сервере, старые удаляет.
4. Пишет итог в backup-status.json рядом с базой — его видно внизу главной страницы.

Копия на самом сервере не спасёт, если пропадёт сервер, поэтому копии вместе с файлами логгеров
и схемами скачиваются на Mac: deploy/vps.sh pull. Когда это было в последний раз, сервер узнаёт
из файла last-pull рядом с базой — и тоже пишет внизу главной.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

KEEP = 14
STATUS = "backup-status.json"
LAST_PULL = "last-pull"


class BackupError(Exception):
    pass


def check_backup(gz: Path) -> dict:
    """Открыть копию и убедиться, что она целая. Возвращает, сколько в ней аптек."""
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "check.db"
        try:
            raw.write_bytes(gzip.decompress(Path(gz).read_bytes()))
            c = sqlite3.connect(raw)
            try:
                ok = c.execute("PRAGMA integrity_check").fetchone()[0]
                visits = c.execute("SELECT COUNT(*) FROM visits").fetchone()[0]
            finally:
                c.close()
        except (OSError, EOFError, sqlite3.DatabaseError, gzip.BadGzipFile) as e:
            raise BackupError(f"копия {Path(gz).name} не читается: {e}") from e
    if ok != "ok":
        raise BackupError(f"копия {Path(gz).name} битая: {ok}")
    return {"visits": visits}


def make_backup(db_path: Path, dest: Path, when: datetime | None = None, keep: int = KEEP) -> Path:
    when = when or datetime.now()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / f"kartirovanie-{when:%Y-%m-%d_%H%M}.db.gz"
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        snap = Path(tmp) / "snap.db"
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        part = out.with_suffix(".part")
        with open(snap, "rb") as f, gzip.open(part, "wb", compresslevel=6) as g:
            shutil.copyfileobj(f, g)
        check_backup(part)
        os.replace(part, out)                 # готовая копия появляется целиком или никак
    for old in sorted(dest.glob("kartirovanie-*.db.gz"))[:-keep]:
        old.unlink()
    return out


def restore(gz: Path, db_path: Path) -> Path:
    """Вернуть базу из копии. Текущая база не стирается — откладывается рядом (…before-restore-…)."""
    check_backup(gz)
    db_path = Path(db_path)
    kept = db_path.with_name(f"{db_path.stem}.before-restore-{datetime.now():%Y%m%d-%H%M%S}.db")
    if db_path.exists():
        shutil.copy2(db_path, kept)
    for extra in (db_path.with_name(db_path.name + "-wal"), db_path.with_name(db_path.name + "-journal")):
        if extra.exists():
            extra.unlink()
    part = db_path.with_suffix(".restore-part")
    part.write_bytes(gzip.decompress(Path(gz).read_bytes()))
    os.replace(part, db_path)
    return kept


def run_backup(db_path: Path, dest: Path, when: datetime | None = None, keep: int = KEEP) -> Path:
    db_path = Path(db_path)
    when = when or datetime.now()
    status = {"at": when.isoformat(timespec="minutes"), "ok": False}
    try:
        out = make_backup(db_path, dest, when, keep)
        status.update(file=out.name, **check_backup(out))
        status["ok"] = True
        return out
    except Exception as e:
        status["error"] = str(e)[:300]
        raise
    finally:
        (db_path.parent / STATUS).write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")


def status_line(db_path: Path) -> str:
    """Строка для главной: когда была копия и когда её скачивали на Mac. Нет копий — пусто."""
    folder = Path(db_path).parent
    try:
        s = json.loads((folder / STATUS).read_text(encoding="utf-8"))
        at = datetime.fromisoformat(s["at"])
    except (OSError, ValueError, KeyError):
        return ""
    if not s.get("ok"):
        return f"Копия базы {at:%d.%m %H:%M} НЕ получилась — проверьте сервер (docs/сервер.md)."
    if os.environ.get("KART_ON_MAC") == "1":          # сайт работает на самом Mac — копии уже здесь
        return f"Копия базы: {at:%d.%m %H:%M} ✓ (на этом Mac, папка data/backups)"
    try:
        pulled = datetime.fromisoformat((folder / LAST_PULL).read_text(encoding="utf-8").strip()[:16])
        mac = f"на Mac скачана {pulled:%d.%m}"
    except (OSError, ValueError):
        mac = "на Mac ещё не скачивали"
    return f"Копия базы: {at:%d.%m %H:%M} ✓ · {mac}"


def main():
    from .app import default_db_path

    ap = argparse.ArgumentParser(description="Копия базы картирования")
    ap.add_argument("--dest", default=os.environ.get("KART_BACKUP_DIR"), help="папка для копий на сервере")
    ap.add_argument("--keep", type=int, default=KEEP)
    ap.add_argument("--restore", metavar="ФАЙЛ", help="вернуть базу из копии (сайт должен быть остановлен)")
    a = ap.parse_args()
    db_path = default_db_path()
    if a.restore:
        kept = restore(Path(a.restore), db_path)
        print(f"База восстановлена из {a.restore}. Прежняя база отложена: {kept}")
        return
    dest = Path(a.dest) if a.dest else db_path.parent / "backups"
    out = run_backup(db_path, dest, keep=a.keep)
    print(f"Копия готова: {out}")


if __name__ == "__main__":
    main()
