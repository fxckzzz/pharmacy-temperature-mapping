"""Сайт, шаг 2: экраны «Загрузка», «Собрать документы» и «Скачать всё за день». Данные вымышленные."""
import io
import zipfile
from datetime import datetime, timedelta
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from kartirovanie.web.app import create_app
from kartirovanie.web.build import doc_names

DOCS = doc_names("теплое")     # отчет/Протокол «тестирования на теплое» и отклонения.xlsx

DAY = "2026-11-20"
INSTALLED = datetime(2026, 11, 20, 10, 0)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "web.db")) as c:
        yield c


def save(client, kind, id_, field, value):
    r = client.post(f"/api/{kind}/{id_}", json={"field": field, "value": value})
    assert r.status_code == 200, r.text


def added_id(r) -> int:
    assert r.status_code == 303
    return int(r.headers["location"].rsplit("-", 1)[1])


def pharmacy(client, name, loggers):
    """Аптека на DAY: торговый зал, по точке на каждый логгер."""
    r = client.post(f"/visits?day={DAY}", follow_redirects=False)
    vid = int(r.headers["location"].rsplit("/", 1)[1])
    save(client, "visit", vid, "name", name)
    rid = added_id(client.post(f"/visit/{vid}/rooms", follow_redirects=False))
    save(client, "room", rid, "name", "Торговый зал")
    pids = []
    for lg in loggers:
        pid = added_id(client.post(f"/room/{rid}/points", follow_redirects=False))
        save(client, "point", pid, "installed_at", INSTALLED.strftime("%Y-%m-%dT%H:%M"))
        save(client, "point", pid, "logger", lg)
        pids.append(pid)
    return vid, pids


def room_file(make_logger, number):
    n = 3 * 24 * 2 + 1
    return make_logger(number, INSTALLED - timedelta(minutes=5), 30, [21.0] * n, hum=[50.0] * n)


def upload(client, *paths):
    files = [("files", (p.name, p.read_bytes(), "application/vnd.ms-excel")) for p in paths]
    r = client.post("/upload", files=files, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/upload?batch=")
    return client.get(r.headers["location"]).text


def test_upload_page_and_links(client):
    assert "Загрузка" in client.get("/").text
    page = client.get("/upload").text
    assert 'type="file"' in page and "multiple" in page


def test_batch_upload_sorts_files_by_pharmacy(client, make_logger):
    pharmacy(client, "Ромашка", ["10001"])
    pharmacy(client, "Василёк", ["10002"])
    page = upload(client, room_file(make_logger, "10001"), room_file(make_logger, "10002"),
                  room_file(make_logger, "10009"))
    assert "Ромашка · Торговый зал · А1" in page
    assert "Василёк · Торговый зал · А1" in page
    assert "Без пары" in page and "10009.xls" in page


def test_manual_assign_from_upload_page(client, make_logger):
    vid, [pid] = pharmacy(client, "Ромашка", ["10001"])
    upload(client, room_file(make_logger, "10009"))
    page = client.get("/upload").text
    assert f'value="point:{pid}"' in page
    file_id = int(page.split('action="/files/')[1].split("/", 1)[0])
    r = client.post(f"/files/{file_id}/assign", data={"target": f"point:{pid}"}, follow_redirects=False)
    assert r.status_code == 303
    assert "10009.xls" in client.get(f"/visit/{vid}").text
    r = client.post(f"/point/{pid}/unfile", follow_redirects=False)
    assert r.status_code == 303 and "10009.xls" not in client.get(f"/visit/{vid}").text


def test_build_documents_and_download(client, make_logger):
    vid, _ = pharmacy(client, "Ромашка", ["10001", "10002"])
    upload(client, room_file(make_logger, "10001"))
    page = client.get(f"/visit/{vid}").text
    assert "Собрать документы" in page and "нет файла" in page
    r = client.post(f"/visit/{vid}/build", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#docs")
    page = client.get(f"/visit/{vid}").text
    assert f"/visit/{vid}/doc/{quote(DOCS[0])}" in page and "А2" in page
    assert "Мониторинг (Приложение В): 1 файл" in page and f"/visit/{vid}/package.zip" in page
    d = client.get(f"/visit/{vid}/doc/{DOCS[0]}")
    assert d.status_code == 200 and d.content[:2] == b"PK"
    assert "attachment" in d.headers["content-disposition"]
    assert client.get(f"/visit/{vid}/doc/секрет.txt").status_code == 404
    z = client.get(f"/visit/{vid}/package.zip")
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert "Ромашка на теплое/мониторинг/торговый зал/А1 1,6 10001.xlsx" in names
    assert "Ромашка на теплое/мониторинг/логгеры/10001.xls" in names
    assert f"Ромашка на теплое/{DOCS[1]}" in names and not any(n.endswith("сборка.json") for n in names)


def test_day_zip_has_every_pharmacy(client, make_logger):
    pharmacy(client, "Ромашка", ["10001"])
    pharmacy(client, "Василёк", ["10002"])
    upload(client, room_file(make_logger, "10001"), room_file(make_logger, "10002"))
    assert "Скачать всё за день" in client.get(f"/?day={DAY}").text
    r = client.get(f"/day/{DAY}/documents.zip")
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    for folder, logger in (("Ромашка на теплое", "10001"), ("Василёк на теплое", "10002")):
        for doc in DOCS:
            assert f"{folder}/{doc}" in names, (folder, doc, names)
        assert f"{folder}/мониторинг/торговый зал/А1 1,6 {logger}.xlsx" in names
