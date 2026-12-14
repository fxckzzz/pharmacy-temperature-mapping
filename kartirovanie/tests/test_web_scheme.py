"""Сайт: экран «Схема» — план аптеки, рисунок поверх плана, схема в протоколе и отчёте.
Аптека, планы и логгеры вымышленные."""
import base64
import io

import docx
import pytest
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from PIL import Image

from kartirovanie.web import build, db, schemes
from kartirovanie.web.app import create_app
from test_scheme import legend_cells, plans_docx, png, scheme_blob, texts
from test_web_build import TEMPLATES, conn, pharmacy, run_build  # noqa: F401 (фикстуры)

REPORT, PROTOCOL, _ = build.doc_names("теплое")


def data_url(b: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(b).decode()


def doc_text(path) -> str:
    return "".join(t.text or "" for t in docx.Document(str(path)).element.body.iter(qn("w:t")))


# ---------- экран «Схема» ----------

@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "web.db", templates_dir=TEMPLATES)) as c:
        yield c


def new_visit(client) -> int:
    r = client.post("/visits", follow_redirects=False)
    return int(r.headers["location"].rsplit("/", 1)[1])


def upload(client, vid, name, data):
    return client.post(f"/visit/{vid}/scheme/plan", files={"file": (name, data)}, follow_redirects=False)


def test_word_with_two_plans_asks_which(client):
    vid = new_visit(client)
    assert "Загрузите план" in client.get(f"/visit/{vid}/scheme").text
    r = upload(client, vid, "схема на лицензию.docx", plans_docx())
    assert r.status_code == 303 and r.headers["location"] == f"/visit/{vid}/scheme"
    page = client.get(f"/visit/{vid}/scheme").text
    assert "Какая аптека" in page and "№ 1" in page and "№ 2" in page
    assert client.get(f"/visit/{vid}/scheme/candidate/1.png").status_code == 200
    r = client.post(f"/visit/{vid}/scheme/choose", data={"k": "1"}, follow_redirects=False)
    assert r.status_code == 303
    img = client.get(f"/visit/{vid}/scheme/plan.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert 'id="cv"' in client.get(f"/visit/{vid}/scheme").text          # открылся редактор


def test_photo_goes_straight_to_editor_and_bad_file_explained(client):
    vid = new_visit(client)
    upload(client, vid, "план.png", png())
    assert 'id="cv"' in client.get(f"/visit/{vid}/scheme").text
    vid2 = new_visit(client)
    r = upload(client, vid2, "план.pdf", b"%PDF-1.4")
    page = client.get(r.headers["location"]).text
    assert "Не нашёл план" in page


def test_save_drawing_and_preview(client):
    vid = new_visit(client)
    upload(client, vid, "план.png", png())
    w, h = Image.open(io.BytesIO(client.get(f"/visit/{vid}/scheme/plan.png").content)).size
    meta = {"markers": [], "legend": [{"num": 1, "type": "door", "text": "дверь"}], "ac": False, "romans": []}
    r = client.post(f"/visit/{vid}/scheme/save",
                    json={"canvas": {"objects": []}, "meta": meta, "base_png": data_url(png(w, h))})
    assert r.status_code == 200 and r.json()["ok"]
    for which in ("protocol", "report"):
        p = client.get(f"/visit/{vid}/scheme/preview/{which}.png")
        assert p.status_code == 200 and Image.open(io.BytesIO(p.content)).size == (w, h)
    bad = client.post(f"/visit/{vid}/scheme/save", json={"canvas": {}, "meta": meta, "base_png": "data:image/png;base64,AAAA"})
    assert bad.status_code == 400
    assert "Схема" in client.get(f"/visit/{vid}").text                   # ссылка с карточки аптеки


def test_delete_wrong_plan_keeps_points(client, tmp_path):
    """Загрузили не то фото — «Удалить план» стирает план и рисунок, помещения и точки остаются."""
    vid = new_visit(client)
    r = client.post(f"/visit/{vid}/rooms", follow_redirects=False)
    room_id = int(r.headers["location"].rsplit("room-", 1)[1])
    client.post(f"/room/{room_id}/points")
    upload(client, vid, "не то фото.png", png())
    w, h = Image.open(io.BytesIO(client.get(f"/visit/{vid}/scheme/plan.png").content)).size
    client.post(f"/visit/{vid}/scheme/save", json={"canvas": {"objects": []}, "meta": {}, "base_png": data_url(png(w, h))})
    folder = tmp_path / "schemes" / f"visit-{vid}"
    assert (folder / "plan.png").exists() and (folder / "base.png").exists()
    page = client.get(f"/visit/{vid}/scheme").text
    assert "Заменить план" in page and "Удалить план" in page

    r = client.post(f"/visit/{vid}/scheme/delete", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/visit/{vid}/scheme"
    assert "Загрузите план" in client.get(f"/visit/{vid}/scheme").text
    assert client.get(f"/visit/{vid}/scheme/plan.png").status_code == 404
    assert not folder.exists()
    assert "Схема нарисована" not in client.get(f"/visit/{vid}").text
    c = db.connect(tmp_path / "web.db")
    assert c.execute("SELECT COUNT(*) FROM schemes WHERE visit_id=?", (vid,)).fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM points WHERE room_id=?", (room_id,)).fetchone()[0] == 1
    c.close()
    # плана уже нет — кнопка ничего не ломает; чужой аптеки нет — 404
    assert client.post(f"/visit/{vid}/scheme/delete", follow_redirects=False).status_code == 303
    assert client.post("/visit/999/scheme/delete", follow_redirects=False).status_code == 404

def test_blank_sheet_when_pharmacy_has_not_sent_plan(client):
    """Аптека ещё не прислала план — «Начать без плана»: белый лист, стены рисуем сами."""
    vid = new_visit(client)
    assert "Начать без плана" in client.get(f"/visit/{vid}/scheme").text
    r = client.post(f"/visit/{vid}/scheme/blank", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/visit/{vid}/scheme"
    page = client.get(f"/visit/{vid}/scheme").text
    assert 'id="cv"' in page and "Комната" in page and "Стена" in page
    im = Image.open(io.BytesIO(client.get(f"/visit/{vid}/scheme/plan.png").content))
    assert im.size == schemes.BLANK and im.convert("L").getextrema() == (255, 255)
    # нарисовали стены — повторное нажатие ничего не стирает
    w, h = im.size
    client.post(f"/visit/{vid}/scheme/save", json={"canvas": {"objects": [{"type": "rect"}]}, "meta": {},
                                                    "base_png": data_url(png(w, h, (40, 40, w - 40, h - 40)))})
    client.post(f"/visit/{vid}/scheme/blank")
    assert '"rect"' in client.get(f"/visit/{vid}/scheme").text
    p = client.get(f"/visit/{vid}/scheme/preview/protocol.png")
    assert p.status_code == 200 and Image.open(io.BytesIO(p.content)).size == (w, h)
    assert client.post("/visit/999/scheme/blank", follow_redirects=False).status_code == 404

def put_logger(client, vid, **body):
    return client.post(f"/visit/{vid}/scheme/logger", json=body)


def test_logger_placed_on_scheme_goes_into_card(client, tmp_path):
    """На месте: нажали на план → «Логгер» → номер. Точка А1 сразу в карточке и на схеме."""
    vid = new_visit(client)
    assert put_logger(client, vid, where="new", room_name="Торговый зал", logger="03361").status_code == 404  # нет плана
    client.post(f"/visit/{vid}/scheme/blank")
    r = put_logger(client, vid, where="new", room_name="Торговый зал", logger="03361")
    assert r.status_code == 200, r.text
    d = r.json()
    a1 = next(p for p in d["points"] if p["ref"] == d["ref"])
    assert (a1["main"], a1["sub"], a1["where"]) == ("А1", "1,6", "Торговый зал")
    room = next(x for x in d["rooms"] if x["name"] == "Торговый зал")
    r = put_logger(client, vid, where=f"room:{room['id']}", logger="03362", height="1,2")
    a2 = next(p for p in r.json()["points"] if p["ref"] == r.json()["ref"])
    assert (a2["main"], a2["sub"]) == ("А2", "1,2")
    # тот же логгер ещё раз (двойное нажатие, повтор после обрыва связи) — новая точка не появляется
    again = put_logger(client, vid, where=f"room:{room['id']}", logger="03361").json()
    assert again["ref"] == d["ref"]

    c = db.connect(tmp_path / "web.db")
    rows = c.execute("SELECT code, logger, height, installed_at FROM points WHERE room_id=? ORDER BY id",
                     (room["id"],)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [("А1", "03361", 1.6), ("А2", "03362", 1.2)]
    assert all(r[3] for r in rows)                                    # время установки — «сейчас»
    page = client.get(f"/visit/{vid}").text                           # в карточке аптеки
    assert "03361" in page and "03362" in page and "Торговый зал" in page

    # холодильник в этом помещении: полка продолжает номер помещения — А3-п2
    client.post(f"/visit/{vid}/fridges")
    (fid,) = c.execute("SELECT id FROM fridges WHERE visit_id=?", (vid,)).fetchone()
    client.post(f"/api/fridge/{fid}", json={"field": "room_id", "value": str(room["id"])})
    r = put_logger(client, vid, where=f"fridge:{fid}", shelf="2", logger="03363")
    assert r.status_code == 200, r.text
    sh = next(p for p in r.json()["points"] if p["ref"] == r.json()["ref"])
    assert r.json()["ref"].startswith("s:") and sh["main"] == "А3-п2"
    assert [tuple(x) for x in c.execute("SELECT shelf, logger FROM shelves WHERE fridge_id=?", (fid,))] == [(2, "03363")]

    # ошибки: ничего не создаётся, сообщение понятное
    n = c.execute("SELECT (SELECT count(*) FROM points) + (SELECT count(*) FROM shelves) + "
                  "(SELECT count(*) FROM rooms)").fetchone()[0]
    for bad in ({"where": "new", "room_name": "Склад", "logger": "абв"},
                {"where": "new", "room_name": "Склад", "logger": ""},
                {"where": f"room:{room['id']}", "logger": "03364", "height": "99"},
                {"where": f"fridge:{fid}", "shelf": "0", "logger": "03365"}):
        r = put_logger(client, vid, **bad)
        assert r.status_code == 400 and r.json()["error"], bad
    assert c.execute("SELECT (SELECT count(*) FROM points) + (SELECT count(*) FROM shelves) + "
                     "(SELECT count(*) FROM rooms)").fetchone()[0] == n
    other = new_visit(client)
    client.post(f"/visit/{other}/scheme/blank")
    assert put_logger(client, vid, where="room:99999", logger="03366").status_code == 404
    r = put_logger(client, other, where=f"room:{room['id']}", logger="03366")  # чужое помещение
    assert r.status_code == 404
    # тот же логгер в другой аптеке в тот же день — предупреждение
    r = put_logger(client, other, where="new", room_name="Зал", logger="03361")
    assert r.status_code == 200 and any("уже стоит" in w for w in r.json()["warnings"])
    c.close()

def test_recommended_point_is_one_per_room(conn):
    vid = db.create_visit(conn)
    rid = db.add_room(conn, vid)
    a, b = db.add_point(conn, rid), db.add_point(conn, rid)
    db.update(conn, "point", a, "recommended", "1")
    db.update(conn, "point", b, "recommended", "1")
    flags = [r[0] for r in conn.execute("SELECT recommended FROM points ORDER BY id")]
    assert flags == [0, 1]
    db.update(conn, "point", b, "recommended", "0")
    assert [r[0] for r in conn.execute("SELECT recommended FROM points ORDER BY id")] == [0, 0]


# ---------- схема в документах ----------

def ids(conn, table):
    return [r[0] for r in conn.execute(f"SELECT id FROM {table} ORDER BY id")]


def draw(conn, tmp_path, pharmacy, refs, ac=True):
    """Рисует схему: план, дверь, холодильник №1, все точки из refs, «I» на торговом зале."""
    root = tmp_path / "schemes"
    vid = pharmacy["visit"]
    assert schemes.put_upload(conn, root, vid, "план.png", png(700, 400, (20, 20, 680, 380))) == 1
    w, h = schemes.get(conn, root, vid)["size"]
    markers = [{"ref": r, "x": 60 + 90 * i, "y": 120, "side": "r"} for i, r in enumerate(refs)]
    meta = {"markers": markers, "ac": ac,
            "legend": [{"num": 1, "type": "door", "text": "дверь"},
                       {"num": 2, "type": "fridge", "ref": pharmacy["fridge"], "text": "холодильник"}],
            "romans": [{"numeral": "I", "room_id": ids(conn, "rooms")[0]}]}
    schemes.save(conn, root, vid, {"objects": []}, meta, png(w, h, (10, 10, w - 10, h - 10)))


def test_build_puts_scheme_into_protocol_and_report(conn, pharmacy, tmp_path):
    p1, p2 = ids(conn, "points")
    s1, s2 = ids(conn, "shelves")
    draw(conn, tmp_path, pharmacy, [f"p:{p1}", f"p:{p2}", f"s:{s1}", f"s:{s2}"])
    res = run_build(conn, pharmacy, tmp_path)
    assert not res.problems
    assert not any("схем" in w.lower() for w in res.warnings), res.warnings

    d, left, right = legend_cells(res.folder / PROTOCOL)
    assert texts(left)[:2] == ["1 – дверь", "2 – холодильник №1 (от +2 до +80С)"]
    assert "кондиционер" in texts(left)[-1]
    assert [t for t in texts(right) if t.startswith("I ")] == ["I – торговый зал"]
    proto_img, _, _ = scheme_blob(d)
    rep_img, _, _ = scheme_blob(docx.Document(str(res.folder / REPORT)))
    tpl_img, _, _ = scheme_blob(docx.Document(str(TEMPLATES / PROTOCOL)))
    assert proto_img != tpl_img and rep_img != proto_img              # в отчёте только рекомендованные точки

    def ink(b):
        return sum(Image.open(io.BytesIO(b)).convert("L").histogram()[:128])
    assert ink(rep_img) < ink(proto_img)

    # рекомендации: сайт сам выбрал точки по цифрам (у А2 нет файла; полка 1 ближе к границе +8)
    text = doc_text(res.folder / REPORT)
    assert "в зоне хранения – приборы для измерения параметров воздуха в точке А11,6" in text
    assert "в холодильнике №1 – 1 прибор для измерения параметров воздуха на первой полке" in text
    info = build.last_build(tmp_path / "out", pharmacy["visit"])
    assert any("сайт выбрал по цифрам" in x and "А1 1,6" in x for x in info["проверить"])


def test_build_uses_chosen_point_and_reports_missing(conn, pharmacy, tmp_path):
    p1, p2 = ids(conn, "points")
    s1, s2 = ids(conn, "shelves")
    db.update(conn, "shelf", s2, "recommended", "1")
    draw(conn, tmp_path, pharmacy, [f"p:{p1}", f"s:{s1}", f"s:{s2}"], ac=False)
    res = run_build(conn, pharmacy, tmp_path)
    assert "на пятой полке" in doc_text(res.folder / REPORT)
    assert any("На схеме нет точек: А2 1,6" in w for w in res.warnings)
    _, left, _ = legend_cells(res.folder / PROTOCOL)
    assert left.find(".//" + qn("w:drawing")) is None                  # кондиционер не нарисован


def test_build_with_blank_sheet_puts_scheme_into_protocol(conn, pharmacy, tmp_path):
    root = tmp_path / "schemes"
    vid = pharmacy["visit"]
    assert schemes.blank(conn, root, vid)
    assert not schemes.blank(conn, root, vid)                         # план уже есть — не трогаем
    w, h = schemes.get(conn, root, vid)["size"]
    p1 = ids(conn, "points")[0]
    meta = {"markers": [{"ref": f"p:{p1}", "x": 200, "y": 200, "side": "r"}], "legend": [], "ac": False, "romans": []}
    schemes.save(conn, root, vid, {"objects": []}, meta, png(w, h, (30, 30, w - 30, h - 30)))
    res = run_build(conn, pharmacy, tmp_path)
    assert not any("Схема помещений не нарисована" in x for x in res.warnings)
    proto_img, _, _ = scheme_blob(docx.Document(str(res.folder / PROTOCOL)))
    tpl_img, _, _ = scheme_blob(docx.Document(str(TEMPLATES / PROTOCOL)))
    assert proto_img != tpl_img
    assert Image.open(io.BytesIO(proto_img)).size == (w, h)

def test_build_without_scheme_warns(conn, pharmacy, tmp_path):
    res = run_build(conn, pharmacy, tmp_path)
    assert any("Схема помещений не нарисована" in w for w in res.warnings)
