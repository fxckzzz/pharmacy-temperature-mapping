#!/bin/bash
# Сайт на Mac дома, телефон в городе по мобильному интернету — через Tailscale.
# Запускать в терминале VS Code из папки kartirovanie:
#
#   deploy/mac_site.sh start      — первый раз: спросит пароль, включит автозапуск, даст адрес для телефона
#   deploy/mac_site.sh status     — работает ли сайт, адрес, последняя копия базы
#   deploy/mac_site.sh restart    — перезапустить (после git pull — чтобы заработала новая версия)
#   deploy/mac_site.sh password   — сменить пароль (старые входы на телефоне сбросятся)
#   deploy/mac_site.sh stop       — выключить сайт и автозапуск
#
# Как устроено:
# • Tailscale — закрытая сеть только из ваших устройств (Mac + iPhone). Сайт не виден в интернете
#   никому, кроме них. Адрес постоянный: https://<имя-mac>.<ваша-сеть>.ts.net
# • Сайт запускает macOS сама (launchd): при входе в систему, и снова — если он упал.
# • Пока сайт работает, Mac не засыпает (caffeinate). Крышку не закрывать, Mac — на зарядке.
# • Каждую ночь в 03:00 — копия базы в data/backups (14 последних).
# Пароль хранится отпечатком в data/mac-auth.env (папка data/ не попадает в git).
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=$(pwd)
AUTH=data/mac-auth.env
AGENTS=$HOME/Library/LaunchAgents
SITE_ID=kz.kartirovanie.site
BACKUP_ID=kz.kartirovanie.backup
PY="$DIR/.venv/bin/python"
TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
command -v tailscale >/dev/null 2>&1 && TS=$(command -v tailscale)
UIDN=$(id -u)

load_env() {
  set -a
  # shellcheck disable=SC1090
  . "$DIR/$AUTH"
  set +a
  export KART_REQUIRE_LOGIN=1 KART_ON_MAC=1 KART_TZ=Asia/Almaty
  export TEMPLATES_DIR="${TEMPLATES_DIR:-$DIR/data/шаблоны}"
}

ask_password() {
  echo "Придумайте пароль для сайта, не меньше 10 знаков. Его вводят на телефоне один раз." >&2
  "$PY" kartirovanie/web/passwords.py
}

write_auth() {           # write_auth ОТПЕЧАТОК — секрет пропусков сохраняем, если уже есть
  local secret=""
  [ -s "$AUTH" ] && secret=$(sed -n "s/^KART_SECRET='\(.*\)'$/\1/p" "$AUTH")
  [ -n "$secret" ] || secret=$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')
  (umask 077; printf "KART_PASSWORD_HASH='%s'\nKART_SECRET='%s'\n" "$1" "$secret" > "$AUTH")
}

plist() {                # plist ИМЯ КОМАНДА [час запуска]
  local when=""
  if [ -n "${3:-}" ]; then
    when="<key>StartCalendarInterval</key><dict><key>Hour</key><integer>$3</integer><key>Minute</key><integer>0</integer></dict>"
  else
    when="<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>"
  fi
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$1</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$DIR/deploy/mac_site.sh</string><string>$2</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  $when
  <key>StandardOutPath</key><string>$DIR/data/site.log</string>
  <key>StandardErrorPath</key><string>$DIR/data/site.log</string>
</dict>
</plist>
EOF
}

agent_on() {             # agent_on ИМЯ КОМАНДА [час]
  mkdir -p "$AGENTS"
  plist "$@" > "$AGENTS/$1.plist"
  launchctl bootout "gui/$UIDN/$1" 2>/dev/null || true
  launchctl bootstrap "gui/$UIDN" "$AGENTS/$1.plist"
}

agent_off() {
  launchctl bootout "gui/$UIDN/$1" 2>/dev/null || true
  rm -f "$AGENTS/$1.plist"
}

wait_site() {
  for _ in $(seq 1 30); do
    curl -sf http://127.0.0.1:8000/healthz >/dev/null && return 0
    sleep 1
  done
  echo "Сайт не отвечает. Последние строки журнала:"
  tail -20 data/site.log 2>/dev/null || true
  return 1
}

address() {
  "$TS" status --json 2>/dev/null \
    | "$PY" -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true
}

case "${1:-}" in
  run)                   # это запускает macOS (launchd), руками не нужно
    load_env
    "$PY" -m kartirovanie.web &
    SITE=$!
    trap 'kill $SITE 2>/dev/null; exit 0' TERM INT
    caffeinate -ims -w "$SITE" &
    wait "$SITE"
    ;;
  backup)                # это запускает macOS каждую ночь
    load_env
    "$PY" -m kartirovanie.web.backup
    ;;
  start)
    [ -x "$PY" ] || { echo "Нет .venv — сначала установите сайт по ЗАПУСК.md"; exit 1; }
    [ -x "$TS" ] || { echo "Нет Tailscale. Скачайте: https://tailscale.com/download/mac и войдите через Google"; exit 1; }
    "$TS" status >/dev/null 2>&1 || { echo "Tailscale не подключён: откройте его в строке меню и войдите"; exit 1; }
    for season in теплое холодное; do
      [ -f "data/шаблоны/отчет тестирования на $season.docx" ] \
        || echo "⚠ Нет рабочего шаблона «на $season» в data/шаблоны — документы «на $season» не соберутся."
    done
    mkdir -p data
    [ -s "$AUTH" ] || write_auth "$(ask_password)"
    lsof -ti tcp:8000 | xargs kill 2>/dev/null || true     # сайт, запущенный раньше вручную
    agent_on "$SITE_ID" run
    agent_on "$BACKUP_ID" backup 3
    wait_site
    echo "Сайт работает и будет сам запускаться при входе в систему."
    echo "Включаю постоянный адрес Tailscale (если попросит — откройте ссылку и нажмите Enable)…"
    "$TS" serve --bg 8000
    echo
    echo "Адрес для телефона: https://$(address)"
    echo "На iPhone: приложение Tailscale включено, тот же аккаунт Google."
    ;;
  restart)
    launchctl kickstart -k "gui/$UIDN/$SITE_ID"
    wait_site && echo "Перезапущен."
    ;;
  password)
    write_auth "$(ask_password)"
    launchctl kickstart -k "gui/$UIDN/$SITE_ID"
    wait_site && echo "Пароль сменён. На телефоне войдите заново."
    ;;
  status)
    if curl -sf http://127.0.0.1:8000/healthz >/dev/null; then echo "Сайт: работает"; else echo "Сайт: НЕ отвечает"; fi
    echo "Адрес: https://$(address)"
    echo "Последние копии базы:"; ls -1t data/backups 2>/dev/null | head -3 | sed 's/^/  /'
    pmset -g | grep -E ' sleep ' | sed 's/^/Сон Mac:/' || true
    ;;
  stop)
    agent_off "$SITE_ID"
    agent_off "$BACKUP_ID"
    "$TS" serve reset 2>/dev/null || true
    echo "Сайт выключен, автозапуск убран."
    ;;
  *)
    sed -n '2,10p' "$0"
    exit 1
    ;;
esac
