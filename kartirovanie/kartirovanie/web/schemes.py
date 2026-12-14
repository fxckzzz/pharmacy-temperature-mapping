"""Экран «Схема»: план аптеки и рисунок поверх него.

Файлы лежат рядом с базой: schemes/visit-<id>/
  plan.png        — план аптеки (обрезан, ширина scheme.SCENE_W);
  base.png        — рисунок из редактора без точек логгеров (точки дорисовывает сборка);
  candidates/     — картинки из Word, пока не выбрано, какая аптека наша.
В базе (таблица schemes): размер плана, рисунок редактора (JSON Fabric.js) и meta:
  markers  [{ref: «p:12» | «s:5», x, y, side: l|r|t|b}] — где стоят точки логгеров;
  legend   [{num, type, ref, text}] — «Обозначения» в том порядке, как пронумерованы на схеме;
  ac       нарисован ли кондиционер; romans [{numeral: «I», room_id}].
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import re
import shutil
from pathlib import Path

from PIL import Image

from .. import scheme
from . import db

MAX_UPLOAD = 25 * 1024 * 1024
BLANK = (scheme.SCENE_W, 900)         # «Чистый лист»: как у коллег, лист шире, чем выше
_REF = re.compile(r"^[ps]:\d+$")


def folder(root: Path, visit_id: int) -> Path:
    return Path(root) / f"visit-{visit_id}"


def plan_path(root: Path, visit_id: int) -> Path:
    return folder(root, visit_id) / "plan.png"


def base_path(root: Path, visit_id: int) -> Path:
    return folder(root, visit_id) / "base.png"


def _row(conn, visit_id: int):
    return conn.execute("SELECT * FROM schemes WHERE visit_id=?", (visit_id,)).fetchone()


def put_upload(conn, root: Path, visit_id: int, filename: str, data: bytes) -> int:
    """Файл от аптеки → сколько планов в нём нашлось. Один — сразу план; несколько — выбрать."""
    plans = scheme.extract_plans(data, filename)
    cand = folder(root, visit_id) / "candidates"
    if cand.exists():
        shutil.rmtree(cand)
    if len(plans) == 1:
        _set_plan(conn, root, visit_id, plans[0].png)
    elif plans:
        cand.mkdir(parents=True)
        for k, p in enumerate(plans, 1):
            (cand / f"{k}.png").write_bytes(p.png)
        (cand / "list.json").write_text(json.dumps(
            [{"k": k, "caption": p.caption} for k, p in enumerate(plans, 1)], ensure_ascii=False), encoding="utf-8")
    return len(plans)


def candidates(root: Path, visit_id: int) -> list[dict]:
    f = folder(root, visit_id) / "candidates" / "list.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def drop_candidates(root: Path, visit_id: int) -> None:
    shutil.rmtree(folder(root, visit_id) / "candidates", ignore_errors=True)


def candidate_path(root: Path, visit_id: int, k: int) -> Path:
    return folder(root, visit_id) / "candidates" / f"{int(k)}.png"


def choose(conn, root: Path, visit_id: int, k: int) -> None:
    p = candidate_path(root, visit_id, k)
    if not p.exists():
        raise LookupError(k)
    _set_plan(conn, root, visit_id, p.read_bytes())
    shutil.rmtree(p.parent)


def blank(conn, root: Path, visit_id: int) -> bool:
    """«Начать без плана»: белый лист, стены рисуют сами (аптека пришлёт план позже или не пришлёт).
    → False, если план уже есть — тогда ничего не меняем."""
    if get(conn, root, visit_id):
        return False
    drop_candidates(root, visit_id)
    buf = io.BytesIO()
    Image.new("RGB", BLANK, "white").save(buf, "PNG")
    _store_plan(conn, root, visit_id, buf.getvalue())
    return True


def _set_plan(conn, root: Path, visit_id: int, raw: bytes) -> None:
    _store_plan(conn, root, visit_id, scheme.prepare_plan(raw))


def _store_plan(conn, root: Path, visit_id: int, png: bytes) -> None:
    """Новый план. Нарисованное остаётся (его можно подвинуть или стереть), а base.png
    пересохранит редактор, когда схему откроют."""
    w, h = Image.open(io.BytesIO(png)).size
    folder(root, visit_id).mkdir(parents=True, exist_ok=True)
    plan_path(root, visit_id).write_bytes(png)
    base_path(root, visit_id).unlink(missing_ok=True)
    when = db.now().strftime(db.DT)
    conn.execute("""INSERT INTO schemes(visit_id, width, height, plan_at) VALUES (?, ?, ?, ?)
                    ON CONFLICT(visit_id) DO UPDATE SET width=excluded.width, height=excluded.height,
                    plan_at=excluded.plan_at, saved_at=''""", (visit_id, w, h, when))
    conn.commit()


def get(conn, root: Path, visit_id: int) -> dict | None:
    r = _row(conn, visit_id)
    if r is None or not plan_path(root, visit_id).exists():
        return None
    return {
        "size": (r["width"], r["height"]),
        "canvas": json.loads(r["canvas"]) if r["canvas"] else None,
        "meta": json.loads(r["meta"]) if r["meta"] else {},
        "plan_at": r["plan_at"], "saved_at": r["saved_at"],
        "saved": base_path(root, visit_id).exists(),
    }


def decode_png(data_url: str) -> bytes:
    """«data:image/png;base64,…» → байты PNG; ValueError — не картинка."""
    head, _, b64 = (data_url or "").partition(",")
    if not head.startswith("data:image/png"):
        raise ValueError("нужна картинка PNG")
    try:
        raw = base64.b64decode(b64, validate=True)
        Image.open(io.BytesIO(raw)).verify()
    except (binascii.Error, ValueError, OSError) as e:
        raise ValueError("картинка не читается") from e
    if len(raw) > MAX_UPLOAD:
        raise ValueError("картинка слишком большая")
    return raw


def clean_meta(meta: dict) -> dict:
    """Только то, что нужно сборке, с проверкой типов (данные пришли из браузера)."""
    def num(x):
        return float(x) if isinstance(x, (int, float)) else 0.0
    markers = [{"ref": m["ref"], "x": num(m.get("x")), "y": num(m.get("y")),
                "side": m.get("side") if m.get("side") in ("l", "r", "t", "b") else "r"}
               for m in meta.get("markers") or [] if isinstance(m, dict) and _REF.match(str(m.get("ref", "")))]
    legend = []
    for e in meta.get("legend") or []:
        if isinstance(e, dict) and isinstance(e.get("num"), int):
            legend.append({"num": e["num"], "type": str(e.get("type", ""))[:40],
                           "ref": e.get("ref") if isinstance(e.get("ref"), int) else None,
                           "text": str(e.get("text", "")).strip()[:200]})
    romans = [{"numeral": r["numeral"], "room_id": r["room_id"]} for r in meta.get("romans") or []
              if isinstance(r, dict) and re.match(r"^[IVX]{1,6}$", str(r.get("numeral", "")))
              and isinstance(r.get("room_id"), int)]
    return {"markers": markers, "legend": legend, "ac": bool(meta.get("ac")), "romans": romans}


def save(conn, root: Path, visit_id: int, canvas: dict, meta: dict, base_png: bytes) -> str:
    """Сохраняет рисунок редактора. → время сохранения."""
    r = _row(conn, visit_id)
    if r is None:
        raise LookupError(visit_id)
    im = Image.open(io.BytesIO(base_png)).convert("RGB")
    if im.size != (r["width"], r["height"]):         # округление размеров в браузере
        im = im.resize((r["width"], r["height"]), Image.LANCZOS)
    im.save(base_path(root, visit_id), "PNG")
    when = db.now().strftime(db.DT)
    conn.execute("UPDATE schemes SET canvas=?, meta=?, saved_at=? WHERE visit_id=?",
                 (json.dumps(canvas, ensure_ascii=False), json.dumps(clean_meta(meta), ensure_ascii=False),
                  when, visit_id))
    conn.commit()
    return when


def for_build(conn, root: Path, visit_id: int) -> tuple[bytes, dict] | None:
    """→ (рисунок без точек, meta) или None, если схему не рисовали."""
    s = get(conn, root, visit_id)
    if not s or not s["saved"]:
        return None
    return base_path(root, visit_id).read_bytes(), s["meta"]


def delete(root: Path, visit_id: int) -> None:
    shutil.rmtree(folder(root, visit_id), ignore_errors=True)


def remove(conn, root: Path, visit_id: int) -> None:
    """«Удалить план»: план, рисунок и выбор из Word стираются. Помещения, точки и ★ остаются."""
    conn.execute("DELETE FROM schemes WHERE visit_id=?", (visit_id,))
    conn.commit()
    delete(root, visit_id)
