"""Вход по паролю для сайта в интернете.

Как устроено (простыми словами):
• Пароль на сервере не хранится — только его «отпечаток» (scrypt с солью): даже прочитав файл
  настроек, пароль не узнать. Отпечаток лежит в KART_PASSWORD_HASH, сделать его:
  python3 kartirovanie/web/passwords.py  (или deploy/gcp.sh password — сразу на сервер)
• После входа телефон получает «пропуск» — cookie со сроком и подписью (HMAC с KART_SECRET).
  Подделать пропуск без секрета нельзя. Срок 30 дней и продлевается при каждом заходе,
  так что при обычной работе пароль больше не спросят.
• Сменили пароль — все старые пропуски перестают действовать (в подпись входит отпечаток пароля).
• 5 неверных паролей подряд с одного адреса — пауза 15 минут (защита от подбора).
• Без входа страницы открывают страницу входа, а запросы автосохранения получают 401 —
  app.js тогда держит введённое в памяти телефона и досылает после входа.
• KART_PASSWORD_HASH не задан — вход выключен (сайт на своём Mac, как раньше).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from html import escape
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from .passwords import check_password, fingerprint, hash_password  # noqa: F401  (hash_password — для тестов)

COOKIE = "kart_session"
DAYS = 30
MAX_AGE = DAYS * 86400
RENEW_AFTER = 86400            # пропуск старше суток — выдать новый (вход «помнится» 30 дней от последнего захода)
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
OPEN_PATHS = ("/login", "/healthz")
OPEN_PREFIXES = ("/static/",)

now = time.time                # тесты подменяют часы


# ---------- пропуск (cookie) ----------

def _sign(secret: str, fp: str, issued: int) -> str:
    return hmac.new(secret.encode(), f"v1:{issued}:{fp}".encode(), hashlib.sha256).hexdigest()


def make_token(secret: str, fp: str, issued: float) -> str:
    issued = int(issued)
    return f"{issued}.{_sign(secret, fp, issued)}"


def token_issued(secret: str, fp: str, token: str | None) -> int | None:
    """Когда выдан пропуск, если он настоящий и не просрочен; иначе None."""
    try:
        issued_s, sig = (token or "").split(".", 1)
        issued = int(issued_s)
    except ValueError:
        return None
    if not hmac.compare_digest(sig, _sign(secret, fp, issued)):
        return None
    if not (issued - 300 <= now() and now() - issued < MAX_AGE):   # 5 мин запаса на расхождение часов
        return None
    return issued


def safe_next(target: str | None) -> str:
    """Куда вернуть после входа — только страница этого же сайта."""
    t = (target or "").strip()
    if (not t.startswith("/") or t.startswith("//") or "\\" in t or t.startswith("/login")
            or any(ord(ch) < 32 for ch in t)):
        return "/"
    return t


# ---------- страница входа ----------

PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light"><title>Вход — Картирование</title>
<link rel="stylesheet" href="/static/style.css">
<style>
 .login{{max-width:340px;margin:18vh auto 0;padding:0 16px}}
 .login h1{{font-size:22px;margin:0 0 16px}}
 .login input{{width:100%;box-sizing:border-box;font-size:18px;padding:12px;margin:0 0 12px}}
 .login button{{width:100%;font-size:18px;padding:12px}}
 .login .err{{color:#b00020;margin:0 0 12px}}
 .login .note{{color:#666;font-size:14px;margin-top:16px}}
</style></head>
<body><main class="login">
<h1>Картирование</h1>
{error}
<form method="post" action="/login">
 <input type="password" name="password" autocomplete="current-password" placeholder="Пароль" required autofocus>
 <input type="hidden" name="next" value="{next}">
 <button type="submit">Войти</button>
</form>
<p class="note">{note}</p>
</main></body></html>"""


def page(next_: str, error: str = "", status: int = 200, note: str = "") -> HTMLResponse:
    note = note or f"Телефон запомнит вход на {DAYS} дней. Всё, что вы ввели до входа, сохранено в телефоне и отправится само."
    err = f'<p class="err">{escape(error)}</p>' if error else ""
    return HTMLResponse(PAGE.format(error=err, next=escape(safe_next(next_)), note=escape(note)), status_code=status)


# ---------- подключение к сайту ----------

def install(app: FastAPI, password_hash: str, secret: str) -> None:
    fp = fingerprint(password_hash)
    fails: dict[str, tuple[int, float]] = {}     # адрес → (неверных подряд, пауза до)

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    def locked(ip: str) -> bool:
        n, until = fails.get(ip, (0, 0.0))
        if until and now() >= until:
            fails.pop(ip, None)
            return False
        return bool(until)

    def failed(ip: str) -> None:
        if len(fails) > 10000:                   # не копить память на ботах
            fails.clear()
        n = fails.get(ip, (0, 0.0))[0] + 1
        fails[ip] = (n, now() + LOCK_SECONDS if n >= MAX_FAILS else 0.0)

    def set_pass(response, request: Request) -> None:
        response.set_cookie(COOKIE, make_token(secret, fp, now()), max_age=MAX_AGE, httponly=True,
                            secure=request.url.scheme == "https", samesite="lax", path="/")

    def back_to(request: Request) -> str:
        if request.method == "GET":
            return request.url.path + (f"?{request.url.query}" if request.url.query else "")
        ref = urlsplit(request.headers.get("referer", ""))
        if ref.netloc and ref.netloc != request.url.netloc:
            return "/"
        return ref.path or "/"

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path in OPEN_PATHS or path.startswith(OPEN_PREFIXES):
            return await call_next(request)
        issued = token_issued(secret, fp, request.cookies.get(COOKIE))
        if issued is None:
            mode = request.headers.get("sec-fetch-mode")
            page_open = mode == "navigate" if mode else (
                "text/html" in request.headers.get("accept", "") and request.method == "GET"
                and not path.startswith("/api/") and path != "/visits/all")
            if page_open:
                return RedirectResponse(f"/login?next={quote(safe_next(back_to(request)), safe='/')}",
                                        status_code=303)
            return JSONResponse({"ok": False, "login": True,
                                 "error": "Вход истёк. Откройте сайт в новой вкладке и войдите, потом вернитесь "
                                          "сюда — несохранённое на этой странице не пропадёт."},
                                status_code=401)
        response = await call_next(request)
        if now() - issued > RENEW_AFTER:
            set_pass(response, request)
        return response

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz():
        # скрипт развёртывания ждёт «ok <версия>» — так видно, что сервер уже на новой версии
        release = os.environ.get("KART_RELEASE", "")
        return f"ok {release}" if release else "ok"

    @app.get("/login", response_class=HTMLResponse)
    def login_page(next: str = "/"):
        return page(next)

    @app.post("/login", response_class=HTMLResponse)
    def login(request: Request, password: str = Form(""), next: str = Form("/")):
        ip = client_ip(request)
        if locked(ip):
            return page(next, f"Слишком много неверных паролей. Подождите {LOCK_SECONDS // 60} минут.", 429)
        if not check_password(password, password_hash):
            failed(ip)
            if locked(ip):
                return page(next, f"Неверный пароль. Это {MAX_FAILS}-я ошибка подряд — вход на паузе "
                                  f"{LOCK_SECONDS // 60} минут.", 401)
            return page(next, "Неверный пароль.", 401)
        fails.pop(ip, None)
        r = RedirectResponse(safe_next(next), status_code=303)
        set_pass(r, request)
        return r

    @app.post("/logout")
    def logout():
        r = RedirectResponse("/login", status_code=303)
        r.delete_cookie(COOKIE, path="/")
        return r
