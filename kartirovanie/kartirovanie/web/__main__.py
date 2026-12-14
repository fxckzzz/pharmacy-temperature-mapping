"""Запуск сайта: python -m kartirovanie.web [--phone] [--port 8000]

Без флагов сайт открывается только на этом компьютере: http://localhost:8000
С --phone — и с телефона в той же Wi-Fi сети (адрес будет напечатан). Без KART_PASSWORD_HASH
входа по паролю нет, поэтому --phone включайте только в своей домашней или рабочей сети.
Сайт в интернете: свой сервер — deploy/vps.sh, запасной план с Mac — deploy/mac_tunnel.sh
(подробно: docs/сервер.md).
"""
import argparse
import os
import socket

import uvicorn

from .app import create_app, default_db_path


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "IP-адрес-компьютера"


def main():
    ap = argparse.ArgumentParser(description="Сайт для выезда (картирование)")
    ap.add_argument("--phone", action="store_true", help="открыть доступ с телефона в той же Wi-Fi сети")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()
    host = "0.0.0.0" if a.phone else "127.0.0.1"
    print(f"База: {default_db_path()}")
    print(f"На этом компьютере: http://localhost:{a.port}")
    if a.phone:
        print(f"С телефона (та же Wi-Fi): http://{lan_ip()}:{a.port}")
    if os.environ.get("KART_PASSWORD_HASH"):
        print("Вход по паролю: включён")
    print("Остановить: Ctrl+C")
    uvicorn.run(create_app(), host=host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
