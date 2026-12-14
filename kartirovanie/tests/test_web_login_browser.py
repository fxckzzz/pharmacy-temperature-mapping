"""Вход по паролю в настоящем браузере (экран iPhone): вход истёк посреди работы — введённое
не пропало и дошло после входа. Сам сценарий — tests/e2e/login.js (Playwright для Node).
Если Node или Playwright не установлены (обычный Mac), тест пропускается."""
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from kartirovanie.web import auth
from kartirovanie.web.app import create_app

SCRIPT = ROOT / "tests" / "e2e" / "login.js"
PASSWORD = "тест-пароль-для-браузера"


def _have_playwright() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    return subprocess.run([node, "-e", "require('playwright')"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _have_playwright(), reason="нет Node с Playwright")


@pytest.fixture
def site(tmp_path):
    import uvicorn

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = create_app(tmp_path / "web.db", password_hash=auth.hash_password(PASSWORD), secret="тест-секрет")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(5)


def test_expired_login_keeps_typed_values(site):
    r = subprocess.run(["node", str(SCRIPT), site, PASSWORD], capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
