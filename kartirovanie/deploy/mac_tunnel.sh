#!/bin/bash
# Запасной план без сервера: сайт с этого Mac в интернет через Cloudflare Tunnel.
#
#   deploy/mac_tunnel.sh       (в терминале VS Code, из папки kartirovanie)
#
# Первый раз спросит пароль сайта. Потом напечатает адрес https://….trycloudflare.com —
# его открыть на телефоне. Пока окно терминала открыто, сайт работает. Остановить — Ctrl+C.
#
# ВАЖНО: Mac всё время выезда включён, на зарядке, крышка открыта, домашний интернет есть.
# Адрес меняется при каждом запуске — после перезапуска откройте на телефоне новый и войдите заново.
# Бесплатный туннель Cloudflare без гарантий работы: это запасной вариант, а не основной.
set -euo pipefail
cd "$(dirname "$0")/.."
AUTH=data/mac-auth.env
command -v cloudflared >/dev/null || { echo "Нет программы cloudflared. Поставьте: brew install cloudflared"; exit 1; }
[ -x .venv/bin/python ] || { echo "Нет .venv — сначала установите сайт по ЗАПУСК.md"; exit 1; }
mkdir -p data
if [ ! -s "$AUTH" ]; then                  # отпечаток пароля и секрет — только в data/ (не в git)
  echo "Придумайте пароль для сайта, не меньше 10 знаков. Его вводят на телефоне один раз."
  HASH=$(.venv/bin/python kartirovanie/web/passwords.py)
  SECRET=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
  (umask 077; printf "KART_PASSWORD_HASH='%s'\nKART_SECRET='%s'\n" "$HASH" "$SECRET" > "$AUTH")
fi
set -a
. "./$AUTH"
set +a
export KART_REQUIRE_LOGIN=1 KART_TZ=Asia/Almaty TEMPLATES_DIR="${TEMPLATES_DIR:-data/шаблоны}"
lsof -ti tcp:8000 | xargs kill 2>/dev/null || true      # старый процесс сайта
.venv/bin/python -m kartirovanie.web &
SITE=$!
trap 'kill $SITE 2>/dev/null || true' EXIT INT TERM
caffeinate -ims -w "$SITE" &                            # Mac не уснёт, пока работает сайт
sleep 2
echo "Подключаюсь к Cloudflare…"
cloudflared tunnel --no-autoupdate --url http://localhost:8000 2>&1 \
  | tee data/tunnel.log \
  | grep --line-buffered -o 'https://[-a-z0-9]*\.trycloudflare\.com' \
  | while read -r url; do
      echo
      echo "Сайт в интернете: $url   ← откройте на телефоне"
      echo "Остановить: Ctrl+C"
    done
