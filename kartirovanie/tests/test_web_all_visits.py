"""Главный экран: раскрывающийся список «Все аптеки» за все дни, новые сверху."""
import json
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.web import app as web_app
from kartirovanie.web.app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "web.db")) as c:
        yield c


def visit(client, day: str, name: str = "", address: str = "") -> int:
    r = client.post(f"/visits?day={day}", follow_redirects=False)
    vid = int(r.headers["location"].rsplit("/", 1)[1])
    for field, value in (("name", name), ("address", address)):
        if value:
            assert client.post(f"/api/visit/{vid}", json={"field": field, "value": value}).json()["ok"]
    return vid


def links(html: str) -> list[int]:
    return [int(x) for x in re.findall(r'href="/visit/(\d+)"', html)]


def test_home_keeps_date_picker_and_has_closed_block(client):
    visit(client, "2026-11-20", "Аптека Ромашка")
    page = client.get("/").text
    assert 'type="date"' in page                       # выбор даты остался
    assert "Все аптеки" in page and "<details" in page   # блок открывается и скрывается
    assert 'data-src="/visits/all"' in page
    assert "Ромашка" not in page   # список не грузится вместе с главной, только когда его открыли


def test_all_visits_newest_first_with_date_name_address(client):
    old = visit(client, "2026-09-05", "Аптека Ромашка", "ул. Абая, 1")
    new = visit(client, "2026-11-20", "Аптека Василёк", "пр. Достык, 7")
    mid = visit(client, "2026-10-01")
    html = client.get("/visits/all").text
    assert links(html) == [new, mid, old]
    for text in ("20.11.2026", "Аптека Василёк", "пр. Достык, 7", "05.09.2026",
                 "Аптека Ромашка", "ул. Абая, 1", "Без названия"):
        assert text in html, text
    assert "<html" not in html     # это кусок страницы, не целая страница


def test_all_visits_shows_if_documents_ready(client, tmp_path):
    ready = visit(client, "2026-11-20", "Готовая")
    visit(client, "2026-11-21", "Несобранная")
    folder = tmp_path / "documents" / f"visit-{ready}"
    folder.mkdir(parents=True)
    (folder / "сборка.json").write_text(json.dumps({"собрано": "2026-11-23T10:00"}), encoding="utf-8")
    html = client.get("/visits/all").text
    parts = html.split('href="/visit/')
    by_id = {int(p.split('"', 1)[0]): p for p in parts[1:]}
    assert "Документы готовы" in by_id[ready]
    assert "Документы не собраны" in by_id[ready + 1]


def test_all_visits_search_ignores_case_and_yo(client):
    a = visit(client, "2026-11-20", "Аптека ЗДОРОВЬЕ №3", "ул. Примерная, 10")
    b = visit(client, "2026-11-21", "Аптека Василёк", "ул. Абая, 1")
    assert links(client.get("/visits/all", params={"q": "здоровье"}).text) == [a]
    assert links(client.get("/visits/all", params={"q": "василек"}).text) == [b]
    assert links(client.get("/visits/all", params={"q": "абая"}).text) == [b]   # и по адресу
    nothing = client.get("/visits/all", params={"q": "ромашка"}).text
    assert links(nothing) == [] and "Ничего не найдено" in nothing


def test_all_visits_empty(client):
    assert "Аптек пока нет" in client.get("/visits/all").text


def test_all_visits_pages_by_portions(client, monkeypatch):
    monkeypatch.setattr(web_app, "ALL_PAGE", 2)
    ids = [visit(client, f"2026-11-{d:02d}") for d in (1, 2, 3, 4, 5)]
    first = client.get("/visits/all").text
    assert links(first) == ids[::-1][:2]
    assert 'data-more="/visits/all?offset=2"' in first and "Показать ещё" in first
    last = client.get("/visits/all", params={"offset": 4}).text
    assert links(last) == [ids[0]] and "Показать ещё" not in last
    # при поиске «Показать ещё» продолжает тот же поиск
    for d in (6, 7, 8):
        visit(client, f"2026-11-{d:02d}", f"Здоровье {d}")
    found = client.get("/visits/all", params={"q": "здоровье"}).text
    assert len(links(found)) == 2
    assert 'data-more="/visits/all?offset=2&amp;q=%D0%B7%D0%B4%D0%BE%D1%80%D0%BE%D0%B2%D1%8C%D0%B5"' in found
