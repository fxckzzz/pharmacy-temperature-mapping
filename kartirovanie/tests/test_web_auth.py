"""Вход по паролю (сайт в интернете): без входа — только страница входа, подбор пароля тормозится,
телефон помнит вход 30 дней, просроченный вход не роняет автосохранение (сервер отвечает 401)."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.web import auth
from kartirovanie.web.app import create_app

PASSWORD = "синий-кит-42"
SECRET = "тестовый-секрет-не-для-сервера"
HASH = auth.hash_password(PASSWORD)
NAV = {"Sec-Fetch-Mode": "navigate", "Accept": "text/html"}   # так браузер открывает страницу


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 1_800_000_000.0}
    monkeypatch.setattr(auth, "now", lambda: t["now"])
    return t


@pytest.fixture
def site(tmp_path, clock):
    app = create_app(tmp_path / "web.db", password_hash=HASH, secret=SECRET)
    with TestClient(app, base_url="https://testserver") as c:
        yield c


def login(c, password=PASSWORD, next_="/"):
    return c.post("/login", data={"password": password, "next": next_}, follow_redirects=False)


# ---------- пароль ----------

def test_hash_roundtrip_and_salt():
    h1, h2 = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
    assert h1 != h2                                  # соль разная — одинаковые пароли не видны
    assert PASSWORD not in h1
    assert auth.check_password(PASSWORD, h1) and auth.check_password(PASSWORD, h2)
    assert not auth.check_password("синий-кит-43", h1)
    assert not auth.check_password(PASSWORD, "мусор")


# ---------- без входа ----------

def test_without_login_only_login_page(site):
    r = site.get("/", headers=NAV, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/"
    r = site.get("/visit/1", headers=NAV, follow_redirects=False)
    assert r.headers["location"] == "/login?next=/visit/1"
    r = site.get("/login")
    assert r.status_code == 200 and 'type="password"' in r.text
    assert site.get("/static/style.css").status_code == 200      # страница входа со стилями
    assert site.get("/healthz").text == "ok"                       # проверка сервера без входа


def test_without_login_api_answers_401_not_page(site):
    r = site.post("/api/visit/1", json={"field": "name", "value": "Аптека"})
    assert r.status_code == 401
    assert r.json()["ok"] is False and r.json()["login"] is True and "войд" in r.json()["error"].lower()
    # «Все аптеки» грузится через fetch — не страница входа внутрь списка, а 401
    r = site.get("/visits/all", headers={"Sec-Fetch-Mode": "cors", "Accept": "text/html"})
    assert r.status_code == 401
    r = site.get("/day/2026-11-28/documents.zip", headers={"Accept": "*/*"}, follow_redirects=False)
    assert r.status_code in (303, 401)
    assert site.get("/visits/all").status_code == 401           # без заголовков — тоже закрыто


def test_form_post_without_login_goes_to_login_and_back(site):
    r = site.post("/visits", headers={**NAV, "Referer": "https://testserver/visit/7"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/visit/7"
    r = site.post("/visits", headers={**NAV, "Referer": "https://evil.example/x"}, follow_redirects=False)
    assert r.headers["location"] == "/login?next=/"


# ---------- вход ----------

def test_wrong_password_no_cookie(site):
    r = login(site, "неверный")
    assert r.status_code == 401 and "Неверный пароль" in r.text
    assert auth.COOKIE not in r.cookies
    assert site.get("/", headers=NAV, follow_redirects=False).status_code == 303


def test_login_sets_safe_cookie_and_opens_site(site):
    r = login(site, next_="/visit/3")
    assert r.status_code == 303 and r.headers["location"] == "/visit/3"
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "secure" in sc and "samesite=lax" in sc and "max-age=2592000" in sc
    r = site.get("/", headers=NAV)
    assert r.status_code == 200 and "Новая аптека" in r.text
    assert site.post("/visits", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("bad", ["//evil.example/x", "https://evil.example", "javascript:alert(1)", "", "visit",
                                 "/\t/evil.example", "/\\evil.example"])
def test_next_only_inside_site(site, bad):
    assert login(site, next_=bad).headers["location"] == "/"


def test_logout(site):
    login(site)
    r = site.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert site.get("/", headers=NAV, follow_redirects=False).status_code == 303


# ---------- подбор пароля ----------

def test_five_wrong_passwords_pause_login(site, clock):
    for _ in range(auth.MAX_FAILS):
        assert login(site, "неверный").status_code == 401
    r = login(site)                                   # даже верный пароль — пауза
    assert r.status_code == 429 and "Подождите" in r.text
    assert auth.COOKIE not in r.cookies
    clock["now"] += auth.LOCK_SECONDS + 1
    assert login(site).status_code == 303             # пауза прошла


def test_success_resets_fail_counter(site, clock):
    for _ in range(auth.MAX_FAILS - 1):
        login(site, "неверный")
    assert login(site).status_code == 303
    for _ in range(auth.MAX_FAILS - 1):
        login(site, "неверный")
    assert login(site).status_code == 303


# ---------- сколько помнит вход ----------

def test_remembered_30_days_then_asks_again(site, clock):
    login(site)
    clock["now"] += 29 * 86400
    # прошло 29 дней без захода — ещё пускает (и продлевает)
    site.cookies.clear()
    site.cookies.set(auth.COOKIE, auth.make_token(SECRET, auth.fingerprint(HASH), clock["now"] - 29 * 86400))
    assert site.get("/", headers=NAV, follow_redirects=False).status_code == 200
    clock["now"] += 2 * 86400
    site.cookies.clear()
    site.cookies.set(auth.COOKIE, auth.make_token(SECRET, auth.fingerprint(HASH), clock["now"] - 31 * 86400))
    assert site.get("/", headers=NAV, follow_redirects=False).status_code == 303


def test_used_regularly_never_expires(site, clock):
    login(site)
    for _ in range(10):                               # заходит раз в 10 дней — 100 дней без повторного входа
        clock["now"] += 10 * 86400
        assert site.get("/", headers=NAV, follow_redirects=False).status_code == 200


def test_forged_or_foreign_token_rejected(site, clock):
    fp = auth.fingerprint(HASH)
    for token in ["", "abc", f"{int(clock['now']) + 999999}.deadbeef",
                  auth.make_token("чужой-секрет", fp, clock["now"]),
                  auth.make_token(SECRET, "другой-пароль", clock["now"])]:   # пароль сменили — старые входы не действуют
        site.cookies.clear()
        site.cookies.set(auth.COOKIE, token)
        assert site.get("/", headers=NAV, follow_redirects=False).status_code == 303, token


# ---------- настройка ----------

def test_no_password_configured_means_open_site_locally(tmp_path, monkeypatch):
    monkeypatch.delenv("KART_PASSWORD_HASH", raising=False)
    with TestClient(create_app(tmp_path / "web.db")) as c:
        assert c.get("/").status_code == 200


def test_password_from_env_requires_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("KART_PASSWORD_HASH", auth.hash_password(PASSWORD))
    monkeypatch.delenv("KART_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="KART_SECRET"):
        create_app(tmp_path / "web.db")
    monkeypatch.setenv("KART_SECRET", SECRET)
    with TestClient(create_app(tmp_path / "web.db"), base_url="https://testserver") as c:
        assert c.get("/", headers=NAV, follow_redirects=False).status_code == 303


def test_server_never_starts_without_password(tmp_path, monkeypatch):
    # на сервере KART_REQUIRE_LOGIN=1: забыли пароль — сайт не запустится открытым для всех
    monkeypatch.delenv("KART_PASSWORD_HASH", raising=False)
    monkeypatch.setenv("KART_REQUIRE_LOGIN", "1")
    with pytest.raises(RuntimeError, match="пароль"):
        create_app(tmp_path / "web.db")


def test_passwords_module_runs_without_fastapi():
    # скрипт развёртывания запускает его как файл в Cloud Shell / на Mac, где FastAPI нет
    import subprocess
    code = ("import sys; sys.modules['fastapi'] = None; "
            f"sys.path.insert(0, {str(ROOT / 'kartirovanie' / 'web')!r}); import passwords as p; "
            "h = p.hash_password('пароль-1234'); print(p.check_password('пароль-1234', h))")
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert r.stdout.strip() == "True", r.stderr
