#!/bin/bash
# Сайт картирования на своём сервере (VPS с Ubuntu 24.04). Запускать на Mac из папки kartirovanie:
#
#   deploy/vps.sh setup root@1.2.3.4   — первый раз: спросит пароль сайта, всё поставит, даст адрес
#   deploy/vps.sh release              — выложить новую версию сайта (последний коммит git)
#   deploy/vps.sh password             — сменить пароль сайта (старые входы на телефонах сбросятся)
#   deploy/vps.sh pull                 — скачать на Mac свежую копию базы, файлы логгеров и схемы
#   deploy/vps.sh status               — адрес, версия, последние копии
#   deploy/vps.sh move root@5.6.7.8    — переехать на другой сервер вместе с данными
#   deploy/vps.sh ssh                  — открыть консоль сервера
#
# Адрес сервера запоминается в data/server.txt. Рабочие шаблоны Word берутся из data/шаблоны
# (или TEMPLATES_DIR). Свой домен вместо бесплатного *.sslip.io: KART_DOMAIN=kart.example.kz
set -euo pipefail
cd "$(dirname "$0")/.."
CONF=data/server.txt
PULL=data/сервер
SSH_OPTS=(-o ControlMaster=auto -o "ControlPath=/tmp/kart-ssh-%C" -o ControlPersist=120
          -o ServerAliveInterval=15 -o StrictHostKeyChecking=accept-new)
SETUP=/opt/kart/current/deploy/server/setup.sh

saved_server() {
  [ -s "$CONF" ] || { echo "Сервер ещё не задан: deploy/vps.sh setup root@IP-сервера"; exit 1; }
  head -1 "$CONF"
}
host_for() {             # бесплатный адрес с HTTPS: 1.2.3.4 → 1-2-3-4.sslip.io
  local h=${1#*@}
  if [ -n "${KART_DOMAIN:-}" ]; then echo "$KART_DOMAIN"
  elif echo "$h" | grep -Eq '^[0-9]+(\.[0-9]+){3}$'; then echo "$(echo "$h" | tr . -).sslip.io"
  else echo "$h"; fi
}
rsh() { ssh "${SSH_OPTS[@]}" "$S" "$@"; }
sudo_() { [ "${S%%@*}" = root ] && echo "" || echo "sudo -n"; }
pybin() { if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi; }
ask_password() {
  echo "Придумайте пароль для сайта, не меньше 10 знаков. Его вводят на телефоне один раз." >&2
  "$(pybin)" kartirovanie/web/passwords.py
}

build() {                # собрать архив версии: код из git + рабочие шаблоны → $OUT, $TAG
  if ! git diff --quiet HEAD -- .; then
    echo "⚠ Есть незакоммиченные изменения — на сервер уйдёт последний коммит."
  fi
  TAG=$(date +%Y%m%d-%H%M)-$(git rev-parse --short HEAD)
  local tmp top sub tpl
  tmp=$(mktemp -d)
  top=$(git rev-parse --show-toplevel)
  sub=$(git rev-parse --show-prefix)
  git -C "$top" archive --format=tar "HEAD:${sub%/}" | tar -x -C "$tmp"
  rm -rf "$tmp/tests" "$tmp/пример"
  tpl=${TEMPLATES_DIR:-data/шаблоны}
  if [ -d "$tpl" ]; then
    cp -R "$tpl" "$tmp/templates"
  else
    echo "⚠ Нет рабочих шаблонов Word ($tpl) — документы выйдут с обезличенными реквизитами."
    [ "${KART_DEMO_TEMPLATES:-}" = 1 ] || { echo "Положите шаблоны в $tpl или запустите с KART_DEMO_TEMPLATES=1"; exit 1; }
  fi
  echo "$TAG" > "$tmp/RELEASE"
  chmod 755 "$tmp"
  OUT="$tmp.tar.gz"
  COPYFILE_DISABLE=1 tar -czf "$OUT" -C "$tmp" .
  rm -rf "$tmp"
}

send_release() {         # send_release ОТПЕЧАТОК_ПАРОЛЯ (пусто — оставить прежний)
  build
  echo "Отправляю версию $TAG на $S"
  scp "${SSH_OPTS[@]}" -q "$OUT" "$S:/tmp/kart-release.tar.gz"
  rm -f "$OUT"
  printf '%s\n' "$1" | rsh "tar -xzOf /tmp/kart-release.tar.gz ./deploy/server/setup.sh > /tmp/kart-setup.sh \
    && $(sudo_) bash /tmp/kart-setup.sh install /tmp/kart-release.tar.gz '$(host_for "$S")'"
}

cmd_pull() {
  echo "Делаю свежую копию базы на сервере"
  rsh "$(sudo_) bash $SETUP backup" </dev/null >/dev/null
  mkdir -p "$PULL"
  local e="ssh ${SSH_OPTS[*]}"
  rsync -az -e "$e" "$S:/var/backups/kart/" "$PULL/копии/"
  for d in files schemes documents; do
    rsync -az -e "$e" "$S:/var/lib/kart/$d/" "$PULL/$d/" 2>/dev/null || true
  done
  rsh "$(sudo_) sh -c 'date -Iminutes > /var/lib/kart/last-pull && chown kart:kart /var/lib/kart/last-pull'" </dev/null
  echo "Скачано в $PULL: копии базы ($(ls "$PULL/копии" | wc -l | tr -d ' ') шт.), файлы логгеров, схемы, документы."
}

case "${1:-}" in
  setup)
    S=${2:?"Укажите сервер: deploy/vps.sh setup root@IP-сервера"}
    echo "Проверяю связь с $S"
    rsh true </dev/null
    mkdir -p data
    echo "$S" > "$CONF"
    HASH=$(ask_password)
    send_release "$HASH"
    echo
    echo "Готово. Откройте на телефоне: https://$(host_for "$S")"
    ;;
  release)
    S=$(saved_server)
    send_release ""
    ;;
  password)
    S=$(saved_server)
    HASH=$(ask_password)
    printf '%s\n' "$HASH" | rsh "$(sudo_) bash $SETUP password"
    ;;
  pull)
    S=$(saved_server)
    cmd_pull
    ;;
  status)
    S=$(saved_server)
    rsh "$(sudo_) bash $SETUP status" </dev/null
    ;;
  ssh)
    S=$(saved_server)
    ssh "${SSH_OPTS[@]}" "$S"
    ;;
  move)
    OLD=$(saved_server)
    NEW=${2:?"Укажите новый сервер: deploy/vps.sh move root@IP-нового"}
    echo "Переезд $OLD → $NEW. Пока идёт переезд, в сайте ничего не вводите."
    S=$OLD
    echo "1/4 Скачиваю всё со старого сервера"
    cmd_pull
    HASH=$(rsh "$(sudo_) grep '^KART_PASSWORD_HASH=' /etc/kartirovanie.env | cut -d= -f2- | tr -d \"'\"" </dev/null)
    S=$NEW
    echo "2/4 Ставлю сайт на новый сервер (пароль прежний)"
    rsh true </dev/null
    send_release "$HASH"
    echo "3/4 Переношу данные"
    e="ssh ${SSH_OPTS[*]}"
    for d in files schemes documents; do
      if [ -d "$PULL/$d" ]; then rsync -az -e "$e" "$PULL/$d/" "$S:/var/lib/kart/$d/"; fi
    done
    latest=$(ls -1t "$PULL"/копии/kartirovanie-*.db.gz | head -1)
    scp "${SSH_OPTS[@]}" -q "$latest" "$S:/tmp/kart-restore.db.gz"
    rsh "$(sudo_) chown -R kart:kart /var/lib/kart && $(sudo_) bash $SETUP restore /tmp/kart-restore.db.gz" </dev/null
    echo "$NEW" > "$CONF"
    echo "4/4 Готово: https://$(host_for "$NEW"). Старый сервер не удаляйте, пока не проверите новый."
    ;;
  *)
    sed -n '2,13p' "$0"
    exit 1
    ;;
esac
