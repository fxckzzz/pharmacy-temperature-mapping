"""Сайт для выезда: экраны «Сегодня» (с блоком «Все аптеки»), «Аптека», «Схема» и «Загрузка».

Страницы собирает сервер (Jinja2). Поля сохраняются сразу при вводе:
static/app.js шлёт POST /api/<что>/<id> {"field", "value"}, сервер проверяет и отвечает JSON.
Добавление и удаление строк — обычные формы с переходом обратно к нужной карточке.
Выгрузки логгеров лежат рядом с базой в files/, собранные документы — в documents/,
план аптеки и рисунок схемы — в schemes/.
"""
from __future__ import annotations

import io
import os
import uuid
import zipfile
from urllib.parse import quote
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from .. import scheme as scheme_core
from . import auth, backup, build, db, schemes, uploads

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря")
ALL_PAGE = 50   # «Все аптеки»: сколько строк за раз, дальше — «Показать ещё»


def default_db_path() -> Path:
    return Path(os.environ.get("KART_DB") or PROJECT / "data" / "kartirovanie.db")


def ru_date(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def ru_time(s: str) -> str:
    return s[11:16] if s else ""


def ru_dt(s: str) -> str:
    """2026-11-20T10:05:00 → 20.11 10:05"""
    return f"{s[8:10]}.{s[5:7]} {s[11:16]}" if s else ""


def ru_d(s: str) -> str:
    """2026-11-20T10:05 → 20.11.2026"""
    return f"{s[8:10]}.{s[5:7]}.{s[:4]}" if s else ""


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} {few}"
    return f"{n} {many}"


class FieldIn(BaseModel):
    field: str
    value: str | None = ""


class SchemeIn(BaseModel):
    canvas: dict
    meta: dict
    base_png: str


class LoggerIn(BaseModel):
    where: str = ""        # «room:<id>», «new» (новое помещение) или «fridge:<id>»
    logger: str = ""
    room_name: str = ""
    height: str = ""
    shelf: str = ""


def scheme_data(c, v: dict, sch: dict) -> dict:
    """Всё, что нужно редактору схемы: план, рисунок, точки логгеров с подписями, значки."""
    src = build._source(c, v["id"], Path("."))
    flagged = build._flagged(c, v["id"])
    points = []
    for room in src.visit.rooms:
        for pt in room.points:
            if pt.ref:
                lb = scheme_core.label_of(pt.name, pt.shelf)
                points.append({"ref": pt.ref, "main": lb.main, "sub": lb.sub, "oval": lb.oval,
                               "where": room.name, "api": "point" if pt.ref[0] == "p" else "shelf",
                               "id": int(pt.ref[2:]), "star": pt.ref in flagged})
    g = scheme_core
    return {
        "visit": v["id"], "size": list(sch["size"]), "canvas": sch["canvas"], "meta": sch["meta"],
        "plan": f"/visit/{v['id']}/scheme/plan.png?v={quote(sch['plan_at'])}", "stale": not sch["saved"],
        "points": points,
        "fridges": [{"id": f["id"], "number": f["number"], "text": build.fridge_legend(f)}
                    for f in v["fridges"] if f["number"]],
        "rooms": [{"id": r["id"], "name": r["name"].strip() or f"Помещение {i}", "numeral": g.roman(i)}
                  for i, r in enumerate(v["rooms"], 1)],
        "catalog": [{"type": t, "text": text, "shape": shape} for t, text, shape in g.CATALOG],
        "geom": {"DOT_R": g.DOT_R, "MAIN": g.MAIN, "SUB": g.SUB, "PAD_X": g.PAD_X, "PAD_Y": g.PAD_Y,
                 "GAP": g.GAP, "LINE": g.LINE},
    }


def create_app(db_path: str | Path | None = None, templates_dir: str | Path | None = None,
               password_hash: str | None = None, secret: str | None = None) -> FastAPI:
    path = Path(db_path) if db_path else default_db_path()
    # вход по паролю — когда сайт в интернете (на сервере задан KART_PASSWORD_HASH); на своём Mac его нет
    password_hash = password_hash or os.environ.get("KART_PASSWORD_HASH") or None
    secret = secret or os.environ.get("KART_SECRET") or None
    if password_hash and not secret:
        raise RuntimeError("Задан KART_PASSWORD_HASH, но нет KART_SECRET — без него вход не подписать")
    if not password_hash and os.environ.get("KART_REQUIRE_LOGIN") == "1":
        raise RuntimeError("Сайт в интернете без пароля не запускаю: задайте пароль (deploy/gcp.sh password)")
    db.connect(path).close()  # создать файл и таблицы при старте
    files_dir, docs_dir, schemes_dir = path.parent / "files", path.parent / "documents", path.parent / "schemes"
    word_templates = Path(templates_dir) if templates_dir else build.default_templates()

    app = FastAPI(title="Картирование", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    if password_hash:
        auth.install(app, password_hash, secret)
    tpl = Jinja2Templates(directory=HERE / "templates")
    tpl.env.filters.update(temp=db.fmt_temp, ru_time=ru_time, ru_dt=ru_dt, ru_d=ru_d)
    # версия файлов в адресе (app.js?v=…): после обновления сайта телефон возьмёт новый скрипт, а не старый из кэша
    asset_v = int(max(f.stat().st_mtime for f in (HERE / "static").glob("*.*")))
    tpl.env.globals.update(AC_TYPES=db.AC_TYPES, MODES=db.MODES, plural=plural, ASSET_V=asset_v)

    def conn():
        c = db.connect(path)
        try:
            yield c
        finally:
            c.close()

    def back(visit_id: int, anchor: str = "") -> RedirectResponse:
        return RedirectResponse(f"/visit/{visit_id}" + (f"#{anchor}" if anchor else ""), status_code=303)

    def need_visit(c, kind: str, id_: int) -> int:
        vid = db.visit_of(c, kind, id_)
        if vid is None:
            raise HTTPException(404, "Не найдено")
        return vid

    # ---------- «Сегодня» ----------

    @app.get("/", response_class=HTMLResponse)
    def today(request: Request, day: str | None = None, c=Depends(conn)):
        today_ = db.now().date()
        try:
            d = date.fromisoformat(day) if day else today_
        except ValueError:
            d = today_
        return tpl.TemplateResponse(request, "today.html", {
            "day": d, "is_today": d == today_, "title": ru_date(d),
            "prev": (d - timedelta(days=1)).isoformat(), "next": (d + timedelta(days=1)).isoformat(),
            "visits": db.list_visits(c, d),
            "backup_line": backup.status_line(path),   # на сервере: когда была ночная копия базы
        })

    @app.get("/visits/all", response_class=HTMLResponse)
    def all_visits(request: Request, q: str = "", offset: int = 0, c=Depends(conn)):
        """Кусок страницы для блока «Все аптеки»: грузится, только когда блок открыли."""
        offset = max(offset, 0)
        rows = db.all_visits(c, q, ALL_PAGE + 1, offset)
        more = None
        if len(rows) > ALL_PAGE:
            rows = rows[:ALL_PAGE]
            more = f"/visits/all?offset={offset + ALL_PAGE}" + (f"&q={quote(q.strip())}" if q.strip() else "")
        for r in rows:
            r["ready"] = (docs_dir / f"visit-{r['id']}" / build.INFO).exists()
        return tpl.TemplateResponse(request, "all_visits.html", {
            "rows": rows, "more": more, "q": q.strip(), "first": offset == 0})

    @app.post("/visits")
    def new_visit(day: str | None = None, c=Depends(conn)):
        when = db.now()
        if day:  # аптека на другой день (из архива) — та же минута, другая дата
            try:
                when = datetime.combine(date.fromisoformat(day), when.time())
            except ValueError:
                pass
        return back(db.create_visit(c, when))

    # ---------- «Аптека» ----------

    @app.get("/visit/{visit_id}", response_class=HTMLResponse)
    def visit_page(request: Request, visit_id: int, c=Depends(conn)):
        v = db.get_visit(c, visit_id)
        if v is None:
            raise HTTPException(404, "Аптека не найдена")
        return tpl.TemplateResponse(request, "visit.html", {
            "v": v, "day": v["started_at"][:10], "problems": build.check(c, visit_id),
            "built": build.last_build(docs_dir, visit_id), "SEASONS": db.SEASONS,
            "scheme": schemes.get(c, schemes_dir, visit_id),
        })

    @app.post("/visit/{visit_id}/delete")
    def delete_visit(visit_id: int, c=Depends(conn)):
        v = db.get_visit(c, visit_id)
        if v is None:
            raise HTTPException(404, "Аптека не найдена")
        db.delete(c, "visit", visit_id)
        schemes.delete(schemes_dir, visit_id)
        return RedirectResponse(f"/?day={v['started_at'][:10]}", status_code=303)

    @app.post("/visit/{visit_id}/rooms")
    def add_room(visit_id: int, c=Depends(conn)):
        need_visit(c, "visit", visit_id)
        return back(visit_id, f"room-{db.add_room(c, visit_id)}")

    @app.post("/room/{room_id}/points")
    def add_point(room_id: int, c=Depends(conn)):
        vid = need_visit(c, "room", room_id)
        return back(vid, f"point-{db.add_point(c, room_id)}")

    @app.post("/visit/{visit_id}/fridges")
    def add_fridge(visit_id: int, c=Depends(conn)):
        need_visit(c, "visit", visit_id)
        return back(visit_id, f"fridge-{db.add_fridge(c, visit_id)}")

    @app.post("/fridge/{fridge_id}/shelves")
    def add_shelf(fridge_id: int, c=Depends(conn)):
        vid = need_visit(c, "fridge", fridge_id)
        return back(vid, f"shelf-{db.add_shelf(c, fridge_id)}")

    @app.post("/{kind}/{id_}/delete")
    def delete_row(kind: str, id_: int, c=Depends(conn)):
        if kind not in ("room", "point", "fridge", "shelf"):
            raise HTTPException(404, "Не найдено")
        vid = need_visit(c, kind, id_)
        anchor = {"room": "rooms", "fridge": "fridges"}.get(kind, "")
        if kind == "point":
            anchor = f"room-{c.execute('SELECT room_id FROM points WHERE id=?', (id_,)).fetchone()[0]}"
        elif kind == "shelf":
            anchor = f"fridge-{c.execute('SELECT fridge_id FROM shelves WHERE id=?', (id_,)).fetchone()[0]}"
        db.delete(c, kind, id_)
        return back(vid, anchor)

    # ---------- «Схема» ----------

    @app.get("/visit/{visit_id}/scheme", response_class=HTMLResponse)
    def scheme_page(request: Request, visit_id: int, err: str = "", c=Depends(conn)):
        v = db.get_visit(c, visit_id)
        if v is None:
            raise HTTPException(404, "Аптека не найдена")
        sch = schemes.get(c, schemes_dir, visit_id)
        cands = schemes.candidates(schemes_dir, visit_id)
        return tpl.TemplateResponse(request, "scheme.html", {
            "v": v, "sch": sch, "cands": cands, "err": err,
            "data": scheme_data(c, v, sch) if sch and not cands else None,
        })

    @app.post("/visit/{visit_id}/scheme/plan")
    async def scheme_plan(visit_id: int, file: UploadFile, c=Depends(conn)):
        need_visit(c, "visit", visit_id)
        data = await file.read(schemes.MAX_UPLOAD + 1)
        n = 0 if len(data) > schemes.MAX_UPLOAD else schemes.put_upload(c, schemes_dir, visit_id, file.filename or "", data)
        return RedirectResponse(f"/visit/{visit_id}/scheme" + ("" if n else "?err=noplan"), status_code=303)

    @app.post("/visit/{visit_id}/scheme/choose")
    def scheme_choose(visit_id: int, k: int = Form(0), c=Depends(conn)):
        need_visit(c, "visit", visit_id)
        if k:
            try:
                schemes.choose(c, schemes_dir, visit_id, k)
            except LookupError:
                raise HTTPException(404, "Такой картинки нет — загрузите файл ещё раз")
        else:
            schemes.drop_candidates(schemes_dir, visit_id)
        return RedirectResponse(f"/visit/{visit_id}/scheme", status_code=303)

    @app.post("/visit/{visit_id}/scheme/logger")
    def scheme_logger(visit_id: int, body: LoggerIn, c=Depends(conn)):
        """Нажали на план → «Логгер»: точка сразу в базе (в карточке), схема получает её подпись."""
        need_visit(c, "visit", visit_id)
        sch = schemes.get(c, schemes_dir, visit_id)
        if sch is None:
            return JSONResponse({"ok": False, "error": "Сначала загрузите план"}, status_code=404)
        try:
            ref, warnings = db.place_logger(c, visit_id, body.where, body.logger, room_name=body.room_name.strip(),
                                            height=body.height, shelf=body.shelf)
        except db.ValidationError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        except LookupError:
            return JSONResponse({"ok": False, "error": "Помещение не найдено — обновите страницу"}, status_code=404)
        d = scheme_data(c, db.get_visit(c, visit_id), sch)
        return {"ok": True, "ref": ref, "warnings": warnings,
                "points": d["points"], "rooms": d["rooms"], "fridges": d["fridges"]}

    @app.post("/visit/{visit_id}/scheme/blank")
    def scheme_blank(visit_id: int, c=Depends(conn)):
        need_visit(c, "visit", visit_id)
        schemes.blank(c, schemes_dir, visit_id)
        return RedirectResponse(f"/visit/{visit_id}/scheme", status_code=303)

    @app.post("/visit/{visit_id}/scheme/delete")
    def scheme_delete(visit_id: int, c=Depends(conn)):
        need_visit(c, "visit", visit_id)
        schemes.remove(c, schemes_dir, visit_id)
        return RedirectResponse(f"/visit/{visit_id}/scheme", status_code=303)

    @app.get("/visit/{visit_id}/scheme/plan.png")
    def scheme_plan_png(visit_id: int):
        f = schemes.plan_path(schemes_dir, visit_id)
        if not f.exists():
            raise HTTPException(404, "План не загружен")
        return FileResponse(f, media_type="image/png")

    @app.get("/visit/{visit_id}/scheme/candidate/{k}.png")
    def scheme_candidate(visit_id: int, k: int):
        f = schemes.candidate_path(schemes_dir, visit_id, k)
        if not f.exists():
            raise HTTPException(404, "Нет такой картинки")
        return FileResponse(f, media_type="image/png")

    @app.post("/visit/{visit_id}/scheme/save")
    def scheme_save(visit_id: int, body: SchemeIn, c=Depends(conn)):
        try:
            png = schemes.decode_png(body.base_png)
            when = schemes.save(c, schemes_dir, visit_id, body.canvas, body.meta, png)
        except ValueError as e:
            return JSONResponse({"ok": False, "error": f"Схема не сохранилась: {e}"}, status_code=400)
        except LookupError:
            return JSONResponse({"ok": False, "error": "Сначала загрузите план"}, status_code=404)
        return {"ok": True, "saved": ru_dt(when)}

    @app.get("/visit/{visit_id}/scheme/preview/{which}.png")
    def scheme_preview(visit_id: int, which: str, c=Depends(conn)):
        if which not in ("protocol", "report"):
            raise HTTPException(404, "Не найдено")
        need_visit(c, "visit", visit_id)
        png = build.scheme_preview(c, visit_id, which, files_dir, schemes_dir)
        if png is None:
            raise HTTPException(404, "Схему ещё не рисовали")
        return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})

    # ---------- загрузка выгрузок логгеров ----------

    @app.get("/upload", response_class=HTMLResponse)
    def upload_page(request: Request, batch: str = "", c=Depends(conn)):
        return tpl.TemplateResponse(request, "upload.html", {
            "batch": uploads.batch_files(c, batch) if batch else [],
            "unmatched": uploads.unmatched(c), "day": db.now().date().isoformat(),
        })

    @app.post("/upload")
    async def upload_files(files: list[UploadFile], c=Depends(conn)):
        batch = uuid.uuid4().hex[:12]
        for f in files:
            if f.filename:
                uploads.save_upload(c, files_dir, f.filename, await f.read(), batch)
        return RedirectResponse(f"/upload?batch={batch}", status_code=303)

    @app.post("/files/{file_id}/assign")
    def assign_file(file_id: int, target: str = Form(""), c=Depends(conn)):
        kind, _, row = target.partition(":")
        try:
            uploads.assign(c, file_id, kind, int(row))
        except (LookupError, ValueError):
            raise HTTPException(404, "Файл или точка не найдены")
        return RedirectResponse("/upload#unmatched", status_code=303)

    @app.post("/{kind}/{id_}/unfile")
    def unfile(kind: str, id_: int, c=Depends(conn)):
        if kind not in ("point", "shelf"):
            raise HTTPException(404, "Не найдено")
        vid = need_visit(c, kind, id_)
        uploads.unassign(c, kind, id_)
        return back(vid, "docs")

    # ---------- документы ----------

    @app.post("/visit/{visit_id}/build")
    def build_docs(visit_id: int, c=Depends(conn)):
        need_visit(c, "visit", visit_id)
        build.build_visit(c, visit_id, files_dir, word_templates, docs_dir, schemes_dir)
        return back(visit_id, "docs")

    @app.get("/visit/{visit_id}/doc/{name}")
    def download_doc(visit_id: int, name: str, c=Depends(conn)):
        v = db.get_visit(c, visit_id)
        info = build.last_build(docs_dir, visit_id) or {}
        f = docs_dir / f"visit-{visit_id}" / name
        if v is None or name not in info.get("документы", []) or not f.exists():
            raise HTTPException(404, "Документ не найден — нажмите «Собрать документы»")
        return FileResponse(f, filename=f"{build.visit_label(v)} — {name}")

    def zip_response(buf: io.BytesIO, name: str) -> Response:
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})

    @app.get("/visit/{visit_id}/package.zip")
    def visit_zip(visit_id: int, c=Depends(conn)):
        """Весь комплект аптеки одной папкой: Отчёт, Протокол, мониторинг, отклонения."""
        v = db.get_visit(c, visit_id)
        folder = docs_dir / f"visit-{visit_id}"
        if v is None or not (folder / build.INFO).exists():
            raise HTTPException(404, "Комплект не собран — нажмите «Собрать документы»")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            build.add_package(z, folder, build.package_name(v))
        return zip_response(buf, f"{build.package_name(v)}.zip")

    @app.get("/day/{day}/documents.zip")
    def day_zip(day: str, c=Depends(conn)):
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise HTTPException(404, "Нет такой даты")
        buf, used = io.BytesIO(), set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for row in db.list_visits(c, d):
                folder, k = build.package_name(row), 1
                while folder in used:      # две аптеки с одинаковым названием
                    k += 1
                    folder = f"{build.package_name(row)} ({k})"
                used.add(folder)
                res = build.build_visit(c, row["id"], files_dir, word_templates, docs_dir, schemes_dir)
                if res.problems:
                    z.writestr(f"{folder}/НЕ СОБРАНО.txt", "Заполните в карточке аптеки:\n- " + "\n- ".join(res.problems))
                    continue
                build.add_package(z, res.folder, folder)
                if res.warnings:
                    z.writestr(f"{folder}/замечания.txt", "\n".join(res.warnings))
        return zip_response(buf, f"Документы {d:%d.%m.%Y}.zip")

    # ---------- автосохранение ----------

    @app.post("/api/{kind}/{id_}")
    def save_field(kind: str, id_: int, body: FieldIn, c=Depends(conn)):
        if kind not in db.TABLES:
            return JSONResponse({"ok": False, "error": "Не найдено"}, status_code=404)
        try:
            res = db.update(c, kind, id_, body.field, body.value or "")
        except LookupError:
            return JSONResponse({"ok": False, "error": "Запись не найдена — обновите страницу"}, status_code=404)
        except db.ValidationError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return {"ok": True, **res}

    return app
