#!/bin/bash
# Запуск Гига Голоса прямо из рабочей копии репозитория (для разработки).
#
#   scripts/dev-run.sh daemon     диктовка (для пункта меню и автозапуска)
#   scripts/dev-run.sh main       главное окно (поднимет диктовку, если её нет)
#   scripts/dev-run.sh settings   окно настроек
#   scripts/dev-run.sh history    окно «История»
#
# Окружение Python и модель — те же, что у пакета: ~/.local/share/giga-golos
# (pisar.runtime). Нет их — откроется окно первого запуска.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
APP_ID="io.github.ultrasasha.GigaGolos"
cd "$REPO"

# Чистое окружение: из терминала VS Code (snap) приходят библиотеки, с которыми
# GTK падает. Токен активации передаём, иначе GNOME долго крутит курсор ожидания.
keep=(HOME="$HOME" USER="${USER:-}" PATH=/usr/local/bin:/usr/bin:/bin
      DISPLAY="${DISPLAY:-:0}" XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
      LANG="${LANG:-C.UTF-8}")
for v in WAYLAND_DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS XDG_SESSION_TYPE \
         XDG_CURRENT_DESKTOP XDG_ACTIVATION_TOKEN DESKTOP_STARTUP_ID PISAR_UI \
         PISAR_HOTKEY_BACKEND; do
  [ -n "${!v:-}" ] && keep+=("$v=${!v}")
done
run_clean() { exec env -i "${keep[@]}" "$@"; }

ensure_runtime() {
  /usr/bin/python3 -m pisar.runtime check || env -i "${keep[@]}" /usr/bin/python3 -m pisar.runtime setup
  while IFS='=' read -r k v; do
    case "$k" in [A-Z_]*) keep+=("$k=$v") ;; esac
  done < <(/usr/bin/python3 -m pisar.runtime env)
}

sock_alive() {
  /usr/bin/python3 -I "$REPO/giga-golos-ctl.py" status >/dev/null 2>&1
}

case "${1:-daemon}" in
  daemon)
    ensure_runtime
    py=""
    for kv in "${keep[@]}"; do case "$kv" in PISAR_VENV_PYTHON=*) py="${kv#*=}" ;; esac; done
    [ -x "$py" ] || { echo "dev-run: среда не готова" >&2; exit 1; }
    log="${XDG_RUNTIME_DIR:-/tmp}/giga-golos-daemon.log"
    run_clean "$py" -u -m pisar.daemon >"$log" 2>&1
    ;;
  main)
    if ! sock_alive; then
      systemctl --user start "app-$APP_ID@autostart.service" 2>/dev/null \
        || gtk-launch "$APP_ID" 2>/dev/null || true
    fi
    run_clean /usr/bin/python3 -m pisar.launch main
    ;;
  settings)
    run_clean /usr/bin/python3 -m pisar.launch settings
    ;;
  history)
    run_clean /usr/bin/python3 -m pisar.launch history
    ;;
  *)
    echo "dev-run.sh daemon|main|settings|history" >&2
    exit 2
    ;;
esac
