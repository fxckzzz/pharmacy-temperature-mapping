"""Сайт, шаг 1: страницы «Сегодня» и «Аптека», автосохранение полей."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.web.app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "web.db")) as c:
        yield c


def new_visit(client) -> str:
    r = client.post("/visits", follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]  # /visit/<id>


def added_id(r) -> int:
    assert r.status_code == 303
    return int(r.headers["location"].rsplit("-", 1)[1])  # …#room-<id>


def save(client, kind, id_, field, value):
    return client.post(f"/api/{kind}/{id_}", json={"field": field, "value": value})


def test_today_empty(client):
    r = client.get("/")
    assert r.status_code == 200 and "Новая аптека" in r.text


def test_visit_page_and_today_list(client):
    url = new_visit(client)
    vid = int(url.rsplit("/", 1)[1])
    page = client.get(url).text
    for label in ("Наименование организации", "Адрес организации", "Дата и время проведения",
                  "Должность и ФИО представителя", "Год постройки", "Материал стен",
                  "Осуществляемая деятельность", "Помещения", "Холодильники"):
        assert label in page, label
    r = save(client, "visit", vid, "name", "Аптека Пример")
    assert r.status_code == 200 and r.json()["ok"]
    assert "Аптека Пример" in client.get("/").text


def test_room_points_flow(client):
    vid = int(new_visit(client).rsplit("/", 1)[1])
    rid = added_id(client.post(f"/visit/{vid}/rooms", follow_redirects=False))
    pid = added_id(client.post(f"/room/{rid}/points", follow_redirects=False))
    r = save(client, "point", pid, "logger", "10001")
    assert r.status_code == 200 and r.json()["set"]["installed_at"]
    page = client.get(f"/visit/{vid}").text
    for label in ("Название и номер кабинета", "Наличие окон", "Наличие системы отопления",
                  "приточно-вытяжной вентиляции", "Кондиционер", "настенный", "t на момент установки"):
        assert label in page, label
    assert "А1" in page and "10001" in page

    bad = save(client, "room", rid, "t_install", "тепло")
    assert bad.status_code == 400 and bad.json()["error"]

    assert client.post(f"/point/{pid}/delete", follow_redirects=False).status_code == 303
    assert "10001" not in client.get(f"/visit/{vid}").text


def test_fridge_flow(client):
    vid = int(new_visit(client).rsplit("/", 1)[1])
    fid = added_id(client.post(f"/visit/{vid}/fridges", follow_redirects=False))
    assert save(client, "fridge", fid, "mode", "2-8").status_code == 200
    sid = added_id(client.post(f"/fridge/{fid}/shelves", follow_redirects=False))
    assert save(client, "shelf", sid, "logger", "10003").status_code == 200
    page = client.get(f"/visit/{vid}").text
    for label in ("Холодильник №", "Марка, модель", "t требуемая по приказу", "по термометру",
                  "Кол-во полок", "Наполняемость", "Тест на отключение", "10003"):
        assert label in page, label


def test_missing_and_unknown(client):
    assert save(client, "visit", 999, "name", "x").status_code == 404
    assert client.get("/visit/999").status_code == 404
    vid = int(new_visit(client).rsplit("/", 1)[1])
    assert save(client, "visit", vid, "started_at", "").status_code == 400
    assert save(client, "nothing", vid, "name", "x").status_code == 404


def test_delete_visit(client):
    url = new_visit(client)
    vid = int(url.rsplit("/", 1)[1])
    save(client, "visit", vid, "name", "Аптека Удалить")
    assert client.post(f"/visit/{vid}/delete", follow_redirects=False).status_code == 303
    assert "Аптека Удалить" not in client.get("/").text


def test_static_files_have_version_in_url(client):
    """Телефон кэширует app.js: после обновления сайта адрес меняется, и берётся новый скрипт."""
    page = client.get(new_visit(client)).text
    assert '/static/app.js?v=' in page and '/static/style.css?v=' in page
