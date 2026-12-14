#!/bin/bash
# Настройка сервера картирования (Ubuntu 22.04/24.04 или Debian 12/13), запускается от root.
# Обычно его вызывает deploy/vps.sh с Mac — руками запускать не нужно.
#
#   setup.sh install АРХИВ АДРЕС   — поставить или обновить сайт (отпечаток пароля можно подать на вход)
#   setup.sh password              — новый отпечаток пароля со входа (stdin), все старые входы сбрасываются
#   setup.sh backup                — сделать копию базы сейчас
#   setup.sh restore ФАЙЛ          — вернуть базу из копии (сайт на минуту остановится)
#   setup.sh status                — версия, адрес, последние копии
#
# Повторный запуск ничего не ломает: меняется только то, что изменилось.
#
# Что где на сервере:
#   /opt/kart/current       — код сайта (ссылка на /opt/kart/releases/<версия>), /opt/kart/venv — библиотеки
#   /var/lib/kart           — база, файлы логгеров, схемы, документы (ДАННЫЕ)
#   /var/backups/kart       — ночные копии базы (14 последних)
#   /etc/kartirovanie.env   — настройки: отпечаток пароля, секрет пропусков, где база
#   /etc/caddy/Caddyfile    — HTTPS: Caddy сам получает и продлевает сертификат Let's Encrypt
set -euo pipefail

APP=/opt/kart
DATA=/var/lib/kart
BK=/var/backups/kart
ENVF=/etc/kartirovanie.env
say() { echo "▸ $*"; }

[ "$(id -u)" = 0 ] || { echo "Запускать от root"; exit 1; }
exec 9>/run/kart-setup.lock
flock 9

env_get() { grep -s "^$1=" "$ENVF" | head -1 | cut -d= -f2- | sed "s/^'//; s/'\$//" || true; }

write_if_changed() {     # write_if_changed ПУТЬ ПРАВА < содержимое; ответ 0 — файл изменился
  local new
  new=$(mktemp)
  cat > "$new"
  if cmp -s "$new" "$1"; then rm -f "$new"; return 1; fi
  install -m "$2" -o root -g root "$new" "$1"
  rm -f "$new"
  return 0
}

write_env() {            # write_env ОТПЕЧАТОК_ПАРОЛЯ ВЕРСИЯ АДРЕС
  local secret tpl
  secret=$(env_get KART_SECRET)
  [ -n "$secret" ] || secret=$(head -c 32 /dev/urandom | base64 | tr -d '/+=\n')   # один раз, не покидает сервер
  tpl="$APP/current/templates"               # рабочие шаблоны Word с реквизитами (их нет в git)
  [ -d "$tpl" ] || tpl="$APP/current/шаблоны"
  write_if_changed "$ENVF" 600 <<EOF
KART_DB=$DATA/kartirovanie.db
TEMPLATES_DIR=$tpl
KART_TZ=Asia/Almaty
KART_REQUIRE_LOGIN=1
KART_PASSWORD_HASH='$1'
KART_SECRET=$secret
KART_RELEASE=$2
KART_HOST=$3
KART_BACKUP_DIR=$BK
EOF
}

write_caddy() {          # без пароля сайт наружу не открываем
  local host=$1
  if [ -n "$(env_get KART_PASSWORD_HASH)" ]; then
    write_if_changed /etc/caddy/Caddyfile 644 <<EOF
$host {
	encode gzip
	header Strict-Transport-Security "max-age=31536000"
	reverse_proxy 127.0.0.1:8000
}
EOF
  else
    write_if_changed /etc/caddy/Caddyfile 644 <<EOF
$host {
	header Content-Type "text/plain; charset=utf-8"
	respond "Сайт настраивается: пароль ещё не задан." 503
}
EOF
  fi
}

start_and_check() {
  systemctl enable caddy kartirovanie >/dev/null 2>&1
  systemctl reload-or-restart caddy
  if [ -z "$(env_get KART_PASSWORD_HASH)" ]; then
    systemctl stop kartirovanie 2>/dev/null || true
    say "Пароль не задан — сайт закрыт. Задайте: deploy/vps.sh password"
    return 0
  fi
  systemctl restart kartirovanie
  for _ in $(seq 1 60); do
    if curl -sf http://127.0.0.1:8000/healthz >/dev/null; then
      say "Сайт работает: https://$(env_get KART_HOST) (версия $(env_get KART_RELEASE))"
      return 0
    fi
    sleep 1
  done
  journalctl -u kartirovanie -n 30 --no-pager || true
  echo "ОШИБКА: сайт не отвечает после запуска"
  return 1
}

first_setup() {          # один раз: пакеты, пользователь, папки, своп, часовой пояс, сеть
  [ -f /var/lib/kart-setup-done ] && return 0
  say "Первая настройка сервера (несколько минут)"
  timedatectl set-timezone Asia/Almaty || true
  export DEBIAN_FRONTEND=noninteractive
  local apt="apt-get -o DPkg::Lock::Timeout=600 -yq"
  $apt update
  $apt install python3-venv sqlite3 unattended-upgrades curl rsync fonts-liberation
  if ! $apt install caddy; then            # в Ubuntu 22.04 Caddy нет — берём из официального репозитория Caddy
    $apt install debian-keyring debian-archive-keyring apt-transport-https gnupg
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
      | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
    $apt update
    $apt install caddy
  fi
  if [ "$(free -m | awk '/^Mem:/{print $2}')" -lt 1900 ] && ! swapon --show | grep -q .; then
    say "Памяти мало — добавляю своп 1 ГБ"
    fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    swapon /swapfile
  fi
  id kart >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin kart
  mkdir -p "$APP/releases" "$DATA" "$BK"
  chown kart:kart "$DATA" "$BK"
  chmod 750 "$DATA" "$BK"
  if command -v ufw >/dev/null; then       # снаружи открыты только SSH и сайт
    ufw allow 22/tcp >/dev/null
    ufw allow 80/tcp >/dev/null
    ufw allow 443/tcp >/dev/null
    ufw --force enable >/dev/null
  fi
  touch /var/lib/kart-setup-done
}

write_units() {
  local changed=1
  write_if_changed /etc/systemd/system/kartirovanie.service 644 <<'EOF' && changed=0
[Unit]
Description=Сайт картирования
After=network-online.target
Wants=network-online.target

[Service]
User=kart
Group=kart
WorkingDirectory=/opt/kart/current
EnvironmentFile=/etc/kartirovanie.env
ExecStart=/opt/kart/venv/bin/uvicorn --factory kartirovanie.web.app:create_app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1 --log-level warning --no-access-log
Restart=always
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=/var/lib/kart /var/backups/kart

[Install]
WantedBy=multi-user.target
EOF
  write_if_changed /etc/systemd/system/kart-backup.service 644 <<'EOF' && changed=0
[Unit]
Description=Копия базы картирования

[Service]
Type=oneshot
User=kart
Group=kart
WorkingDirectory=/opt/kart/current
EnvironmentFile=/etc/kartirovanie.env
ExecStart=/opt/kart/venv/bin/python -m kartirovanie.web.backup
EOF
  write_if_changed /etc/systemd/system/kart-backup.timer 644 <<'EOF' && changed=0
[Unit]
Description=Копия базы каждую ночь в 03:00 (время Алматы)

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
RandomizedDelaySec=10min

[Install]
WantedBy=timers.target
EOF
  if [ "$changed" = 0 ]; then systemctl daemon-reload; fi
  systemctl enable --now kart-backup.timer >/dev/null 2>&1
}

install_release() {      # install_release АРХИВ АДРЕС
  local tgz=$1 host=$2 release dest req hash
  release=$(tar -xzOf "$tgz" ./RELEASE 2>/dev/null || tar -xzOf "$tgz" RELEASE)
  release=$(echo "$release" | tr -cd 'A-Za-z0-9._-')
  [ -n "$release" ] || { echo "В архиве нет файла RELEASE"; exit 1; }
  hash=""
  if [ ! -t 0 ]; then read -r hash || true; fi
  [ -n "$hash" ] || hash=$(env_get KART_PASSWORD_HASH)
  first_setup
  say "Ставлю версию $release"
  dest="$APP/releases/$release"
  rm -rf "$dest"
  mkdir -p "$dest"
  tar -xzf "$tgz" -C "$dest" --no-same-owner
  chmod -R u=rwX,go=rX "$dest"                # код читает пользователь kart (архив с Mac бывает с правами 700)
  req=$(sha256sum "$dest/requirements.txt" | cut -c1-16)
  if [ "$req" != "$(cat "$APP/venv/.req" 2>/dev/null || true)" ]; then
    say "Ставлю библиотеки Python (пара минут)"
    [ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
    "$APP/venv/bin/pip" install -q --upgrade pip
    "$APP/venv/bin/pip" install -q -r "$dest/requirements.txt"
    echo "$req" > "$APP/venv/.req"
  fi
  ln -sfn "$dest" "$APP/current"
  # хранить 3 последние версии
  ls -1dt "$APP"/releases/* | tail -n +4 | xargs -r rm -rf
  write_env "$hash" "$release" "$host" || true
  write_units
  write_caddy "$host" || true
  rm -f "$tgz"
  start_and_check
}

case "${1:-}" in
  install)
    [ -f "${2:-}" ] && [ -n "${3:-}" ] || { echo "setup.sh install АРХИВ АДРЕС"; exit 1; }
    install_release "$2" "$3"
    ;;
  password)
    read -r hash
    case "$hash" in scrypt\$*) ;; *) echo "Это не отпечаток пароля"; exit 1 ;; esac
    write_env "$hash" "$(env_get KART_RELEASE)" "$(env_get KART_HOST)" || true
    write_caddy "$(env_get KART_HOST)" || true
    start_and_check
    say "Пароль сменён. Старые входы на всех телефонах сброшены."
    ;;
  backup)
    systemctl start kart-backup.service
    ls -1t "$BK" | head -3
    ;;
  restore)
    [ -f "${2:-}" ] || { echo "setup.sh restore ФАЙЛ (копии: ls $BK)"; exit 1; }
    systemctl stop kartirovanie
    install -o kart -g kart -m 640 "$2" "$BK/restore-from.db.gz"
    runuser -u kart -- env KART_DB="$DATA/kartirovanie.db" "$APP/venv/bin/python" -c \
      'import sys; from pathlib import Path; sys.path.insert(0, "/opt/kart/current"); from kartirovanie.web import backup; print("Прежняя база отложена:", backup.restore(Path(sys.argv[1]), Path(sys.argv[2])))' \
      "$BK/restore-from.db.gz" "$DATA/kartirovanie.db"
    rm -f "$BK/restore-from.db.gz"
    start_and_check
    ;;
  status)
    echo "Адрес:   https://$(env_get KART_HOST)"
    echo "Версия:  $(env_get KART_RELEASE)"
    echo "Сайт:    $(systemctl is-active kartirovanie) · HTTPS: $(systemctl is-active caddy)"
    echo "Копии:"; ls -1t "$BK" 2>/dev/null | head -5 | sed 's/^/  /'
    df -h / | awk 'NR==2{print "Диск:    занято " $3 " из " $2}'
    ;;
  *)
    sed -n '2,10p' "$0"
    exit 1
    ;;
esac
