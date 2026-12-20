#!/bin/bash
# Установка Гига Голоса (основан на Гига Писаре). Проверено на Ubuntu 22.04 и 24.04.
#   bash install.sh [папка]            по умолчанию /opt/giga-golos
#   bash install.sh --service [папка]  ещё и поднять сервер службой
#   bash install.sh --hotkey [папка]   диктовка по горячей клавише (X11 и Wayland)
#   bash install.sh --hotkey --no-mic-sleep   и не усыплять микрофон
#   bash install.sh --v3 [папка]       прежняя модель GigaAM v3 вместо v4
set -euo pipefail

SERVICE=0
HOTKEY=0
NO_MIC_SLEEP=0
V3=0
while [ $# -gt 0 ]; do
  case "$1" in
    --service) SERVICE=1 ;;
    --hotkey) HOTKEY=1 ;;
    --no-mic-sleep) NO_MIC_SLEEP=1 ;;
    --v3) V3=1 ;;
    --*) echo "не знаю флага $1"; exit 1 ;;
    *) break ;;
  esac
  shift
done
# Запуск от root поставил бы автозапуск и ярлык не тому пользователю.
if [ "$(id -u)" = "0" ]; then
  echo "запускайте от своего пользователя, без sudo: пароль скрипт спросит сам"; exit 1
fi
# Два запуска сразу толкались бы в одних и тех же файлах.
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/giga-golos-install.$(id -u).lock"
flock -n 9 || { echo "установка уже идёт в другом окне"; exit 1; }

if [ "$NO_MIC_SLEEP" = "1" ] && [ "$HOTKEY" = "0" ]; then
  echo "--no-mic-sleep имеет смысл только вместе с --hotkey"; exit 1
fi

DEST="${1:-/opt/giga-golos}"
REPO="https://github.com/UltraSasha/giga-golos"
APP_ID="io.github.ultrasasha.GigaGolos"
# Wayland или X11: от этого зависит, чем ловить клавишу и вставлять текст.
WAYLAND=0
if [ "${XDG_SESSION_TYPE:-}" = "wayland" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then WAYLAND=1; fi
# Запущен из клона репозитория — берём скрипты рядом, а не из main на GitHub.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
# Ядро берёт v4, если она лежит в папке, иначе v3. Обе в одной папке не мешают
# друг другу, поэтому повторная установка поверх v3 просто добавит v4.
# Адреса и суммы — в assets/runtime.json: его же читает пакет .deb.
if [ "$V3" = "1" ]; then
  MODEL_KEY="model_v3"
  MODEL_NOTE="GigaAM v3, 204 МБ архив, 309 МБ на диске"
else
  MODEL_KEY="model"
  MODEL_NOTE="GigaAM v4, 164 МБ архив, 242 МБ на диске"
fi

echo "── системные пакеты"
if command -v apt-get >/dev/null; then
  sudo apt-get update -qq
  sudo apt-get install -y -qq python3 python3-venv ffmpeg curl >/dev/null
  # Для диктовки: parec из pulseaudio-utils пишет звук. Вставляет текст
  # под X11 xclip, под Wayland wl-clipboard; клавишу под Wayland даёт
  # портал, с ним говорит помощник на системном python3 с PyGObject.
  if [ "$HOTKEY" = "1" ]; then
    if [ "$WAYLAND" = "1" ]; then
      sudo apt-get install -y -qq wl-clipboard python3-gi pulseaudio-utils >/dev/null
    else
      sudo apt-get install -y -qq xclip pulseaudio-utils >/dev/null
    fi
    # Плашка, трей и окно настроек — GTK на системном python3; ключи Мозга —
    # в связке ключей GNOME через secret-tool.
    sudo apt-get install -y -qq python3-gi gir1.2-gtk-3.0 gir1.2-gtk-4.0 gir1.2-adw-1 \
      gir1.2-ayatanaappindicator3-0.1 libsecret-tools >/dev/null
  fi
else
  echo "   не Debian/Ubuntu — поставьте python3, python3-venv и ffmpeg сами"
  [ "$HOTKEY" = "1" ] && echo "   для диктовки ещё parec (pulseaudio-utils) и xclip (X11)" \
    "или wl-clipboard и python3-gi (Wayland)"
fi

sudo mkdir -p "$DEST"
sudo chown "$(id -u):$(id -g)" "$DEST"

fetch() {
  if [ -n "$HERE" ] && [ -f "$HERE/$1" ]; then
    cp "$HERE/$1" "$DEST/$1"
  else
    curl -fsSL "$REPO/raw/main/$1" -o "$DEST/$1"
  fi
}
# Общий с пакетом список закачек и закреплённые версии библиотек.
mkdir -p "$DEST/assets"
fetch assets/runtime.json
fetch requirements-runtime.txt
manifest() {  # manifest model url  ->  значение из assets/runtime.json
  python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]][sys.argv[3]])' \
    "$DEST/assets/runtime.json" "$1" "$2"
}
MODEL_URL="$(manifest "$MODEL_KEY" url)"
MODEL_SHA="$(manifest "$MODEL_KEY" sha256)"

echo "── окружение"
python3 -m venv "$DEST/.venv"
"$DEST/.venv/bin/pip" install -q --upgrade pip

# Всё, что нужно для счёта, и ничего лишнего.
# Раньше здесь ставились пакет gigaam и PyTorch на четверть гигабайта:
# gigaam импортирует torch при загрузке, хотя считает не им, а onnxruntime.
# Теперь распознавание живёт в giga_core.py рядом, и ни то ни другое не нужно —
# окружение похудело примерно с гигабайта до полутора сотен мегабайт.
# Версии закреплены вместе с зависимостями, отсюда --no-deps: так pip не
# тянет evdev за pynput (см. ниже). Под X11 pynput из списка и нужен.
echo "── зависимости (около 150 МБ)"
"$DEST/.venv/bin/pip" install -q --no-deps -r "$DEST/requirements-runtime.txt"
# pynput тянет evdev, а тот собирается из исходников и просит заголовки
# ядра и компилятор. Под X11 он не нужен: там хватает python-xlib.
# Под Wayland pynput не нужен вовсе: клавишу даёт портал, нажатия — uinput.
[ "$HOTKEY" = "1" ] && [ "$WAYLAND" = "0" ] && "$DEST/.venv/bin/pip" install -q --no-deps pynput python-xlib six
# Настройки читаются tomllib, а он появился в Python 3.11; на 3.10 — пакет tomli.
if [ "$HOTKEY" = "1" ] && ! "$DEST/.venv/bin/python" -c 'import tomllib' 2>/dev/null; then
  "$DEST/.venv/bin/pip" install -q tomli
  sudo apt-get install -y -qq python3-tomli >/dev/null 2>&1 || true
fi

echo "── модель ($MODEL_NOTE)"
mkdir -p "$DEST/model"
# С --v3 поверх v4: ядро предпочло бы оставшуюся v4, поэтому её файлы убираем.
[ "$V3" = "1" ] && rm -f "$DEST"/model/v4_rnnt*
# CDN GitHub бывает медленным на одно соединение (замерено ~330 КБ/с), а
# на несколько параллельных кусков — в разы быстрее. Сервер не дал размер
# или куски — качаем как обычно, одним потоком.
download() {  # download URL FILE
  local url="$1" out="$2" size n=6 i from to
  size=$(curl -fsIL "$url" | tr -d '\r' | awk 'tolower($1)=="content-length:"{v=$2} END{print v}') || size=""
  case "$size" in ''|*[!0-9]*) size="" ;; esac
  if [ -z "$size" ] || [ "$size" -lt 10000000 ]; then
    curl -fL --progress-bar "$url" -o "$out"; return
  fi
  echo "   $((size / 1048576)) МБ, $n потоков"
  for i in $(seq 0 $((n - 1))); do
    from=$((size * i / n)); to=$((size * (i + 1) / n - 1))
    curl -fsL --retry 3 -r "$from-$to" "$url" -o "$out.part$i" &
  done
  wait || true
  cat $(for i in $(seq 0 $((n - 1))); do echo "$out.part$i"; done) > "$out" 2>/dev/null || true
  rm -f "$out".part*
  if [ "$(stat -c %s "$out" 2>/dev/null)" != "$size" ]; then
    echo "   куски не сошлись, качаю одним потоком"
    curl -fL --progress-bar "$url" -o "$out"
  fi
}
TMP_ARCHIVE="$(mktemp "$DEST/model.XXXXXX.tar.gz")"
download "$MODEL_URL" "$TMP_ARCHIVE"
if ! echo "$MODEL_SHA  $TMP_ARCHIVE" | sha256sum -c --status; then
  rm -f "$TMP_ARCHIVE"
  echo "   архив модели повреждён: сумма не сходится. Запустите установку ещё раз"; exit 1
fi
tar xzf "$TMP_ARCHIVE" -C "$DEST/model" --strip-components=1
rm -f "$TMP_ARCHIVE"
# Путь к токенизатору в yaml прописан с той машины, где делали экспорт.
# Править его больше не нужно: ядро сперва ищет токенизатор рядом с моделью.

echo "── скрипты"
fetch giga_core.py
fetch pisar.py
if [ "$HOTKEY" = "1" ]; then
  fetch hotkey.py
  fetch uinput.py
  fetch portal_helper.py
  mkdir -p "$DEST/pisar"
  for f in __init__ identity config textproc brain llm local_brain vad backends daemon overlay tray settings_app main_window autostart; do
    fetch "pisar/$f.py"
  done
  # Детектор голоса для дослушивания фразы, 2,3 МБ. Сумма сверяется.
  mkdir -p "$DEST/assets" "$HOME/.local/share/icons/hicolor/scalable/apps"
  fetch assets/giga-golos.svg
  fetch assets/giga-golos-settings.svg
  fetch assets/dictionary-starter.toml
  cp "$DEST/assets/giga-golos.svg" "$HOME/.local/share/icons/hicolor/scalable/apps/$APP_ID.svg"
  cp "$DEST/assets/giga-golos-settings.svg" "$HOME/.local/share/icons/hicolor/scalable/apps/$APP_ID.Settings.svg"
  VAD_URL="$(manifest vad url)"
  VAD_SHA="$(manifest vad sha256)"
  if ! echo "$VAD_SHA  $DEST/model/silero_vad.onnx" | sha256sum -c --status 2>/dev/null; then
    curl -fsSL "$VAD_URL" -o "$DEST/model/silero_vad.onnx"
    echo "$VAD_SHA  $DEST/model/silero_vad.onnx" | sha256sum -c --status \
      || { rm -f "$DEST/model/silero_vad.onnx"; echo "   детектор голоса не сошёлся по сумме, дослушивания не будет"; }
  fi
fi

sudo tee /usr/local/bin/giga-golos-transcribe >/dev/null <<LAUNCHER
#!/bin/bash
PISAR_MODEL_DIR="$DEST/model" exec "$DEST/.venv/bin/python" "$DEST/pisar.py" "\$@"
LAUNCHER
sudo chmod +x /usr/local/bin/giga-golos-transcribe

if [ "$SERVICE" = "1" ]; then
  # Под кем крутить сервер. По умолчанию — тот, кто ставит; если ставят
  # от root, лучше назвать отдельного пользователя: PISAR_USER=имя.
  # Прав ему нужно немного — только читать папку с моделью.
  RUN_AS="${PISAR_USER:-$(id -un)}"
  if [ "$RUN_AS" = "root" ]; then
    echo "   сервер будет работать от root — лучше указать PISAR_USER=имя"
  fi
  echo "── служба (сервер держит модель в памяти), пользователь $RUN_AS"
  # Служба прежнего имени (Гига Писарь) заняла бы тот же порт.
  if [ -f /etc/systemd/system/pisar.service ]; then
    sudo systemctl disable -q --now pisar 2>/dev/null || true
    sudo rm -f /etc/systemd/system/pisar.service
  fi
  sudo tee /etc/systemd/system/giga-golos.service >/dev/null <<UNIT
[Unit]
Description=Гига Голос — сервер распознавания речи
After=network.target

[Service]
Type=simple
User=$RUN_AS
Environment=PISAR_MODEL_DIR=$DEST/model
ExecStart=$DEST/.venv/bin/python $DEST/pisar.py --serve
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
  sudo systemctl daemon-reload
  sudo systemctl enable -q giga-golos
  sudo systemctl restart giga-golos
  echo "   сервер: http://127.0.0.1:8737"
fi

if [ "$HOTKEY" = "1" ]; then
  echo "── диктовка по горячей клавише"
  sudo tee /usr/local/bin/giga-golos-daemon >/dev/null <<LAUNCHER
#!/bin/bash
export PISAR_MODEL_DIR="$DEST/model"
# С аргументами (--rebind, --show ...) — команда, её вывод нужен в терминале.
if [ \$# -gt 0 ]; then exec "$DEST/.venv/bin/python" "$DEST/hotkey.py" "\$@"; fi
# Без XDG_RUNTIME_DIR лог в ~/.cache, а не в общий /tmp под известным именем.
LOG="\${XDG_RUNTIME_DIR:-\$HOME/.cache}"
mkdir -p "\$LOG"
cd "$DEST"
exec "$DEST/.venv/bin/python" -m pisar.daemon > "\$LOG/giga-golos-daemon.log" 2>&1
LAUNCHER
  sudo chmod +x /usr/local/bin/giga-golos-daemon

  # Главное окно из меню: диктовка не запущена — сначала запустить её.
  sudo tee /usr/local/bin/giga-golos >/dev/null <<LAUNCHER
#!/bin/bash
SOCK="\${XDG_RUNTIME_DIR:-/nonexistent}/giga-golos.sock"
alive() {
  [ -S "\$SOCK" ] && /usr/bin/python3 -c 'import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(1); s.connect(sys.argv[1])
s.sendall(b"{\"cmd\":\"status\"}\n"); sys.exit(0 if s.recv(16) else 1)' "\$SOCK" 2>/dev/null
}
if ! alive; then
  systemctl --user start "app-$APP_ID@autostart.service" 2>/dev/null || setsid -f /usr/local/bin/giga-golos-daemon
  for i in \$(seq 40); do alive && break; sleep 0.25; done
fi
cd "$DEST" && exec /usr/bin/python3 -m pisar.launch main
LAUNCHER
  sudo chmod +x /usr/local/bin/giga-golos

  # Служебный ярлык диктовки. Под Wayland он паспорт для портала: по имени
  # файла система узнаёт приложение, а программа в Exec обязана существовать —
  # иначе портал отвечает «An app id is required». Поэтому после лаунчера.
  # В меню его не показываем: GNOME считает фоновую диктовку запущенным
  # экземпляром этого ярлыка, и клик по нему ничего бы не открыл.
  mkdir -p "$HOME/.local/share/applications"
  cat > "$HOME/.local/share/applications/$APP_ID.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Гига Голос — диктовка
Name[en]=Giga Golos dictation
Exec=/usr/local/bin/giga-golos-daemon
Icon=$APP_ID
Terminal=false
NoDisplay=true
DESKTOP

  # Главное окно — отдельный ярлык: имя файла совпадает с id окна.
  cat > "$HOME/.local/share/applications/$APP_ID.Window.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Гига Голос
Name[en]=Giga Golos
Comment=Диктовка по горячей клавише
Comment[en]=Dictation on a hotkey
Keywords=голос;диктовка;писарь;dictation;voice;golos;pisar;
Exec=/usr/local/bin/giga-golos
Icon=$APP_ID
Terminal=false
StartupNotify=true
Categories=Utility;Accessibility;
DESKTOP

  # Настройки открываются из главного окна; ярлык нужен только для значка окна.
  cat > "$HOME/.local/share/applications/$APP_ID.Settings.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Гига Голос — настройки
Name[en]=Giga Golos settings
Exec=sh -c 'cd "$DEST" && exec /usr/bin/python3 -m pisar.launch settings'
Icon=$APP_ID.Settings
Terminal=false
NoDisplay=true
DESKTOP
  gtk-update-icon-cache -q -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

  # Автозапуск — пользовательская служба systemd: перезапустит, если упадёт,
  # а имя app-<id>@autostart.service даёт порталу app id. Прежний автозапуск
  # через ~/.config/autostart убираем, чтобы не было двух демонов.
  rm -f "$HOME/.config/autostart/giga-pisar.desktop" "$HOME/.config/autostart/giga-golos.desktop" \
    "$HOME/.config/autostart/$APP_ID.desktop"
  (cd "$DEST" && "$DEST/.venv/bin/python" -c \
    "from pisar import autostart; autostart.install_unit('/usr/local/bin/giga-golos-daemon'); autostart.set_enabled(True)")

  if [ "$WAYLAND" = "1" ] && [ ! -w /dev/uinput ]; then
    # Вставка под Wayland нажимает Shift+Insert своей виртуальной клавиатурой.
    # uaccess даёт /dev/uinput только тому, кто сейчас сидит за компьютером,
    # и сразу, без перезахода. Группа input дала бы ещё и чтение всех
    # клавиатур — этого не нужно.
    echo "── доступ к /dev/uinput (правило udev)"
    echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' \
      | sudo tee /etc/udev/rules.d/60-giga-golos-uinput.rules >/dev/null
    sudo udevadm control --reload
    sudo udevadm trigger --name-match=uinput
    sudo udevadm settle
    [ -w /dev/uinput ] || echo "   доступа к /dev/uinput всё ещё нет — выйдите из сеанса и войдите снова"
  fi

  if [ "$NO_MIC_SLEEP" = "1" ]; then
    # Звуковая карта просыпается ~0,2 с, и начало фразы пропадает.
    # Не даём микрофонам засыпать. Звук при этом никто не читает,
    # пока не зажата клавиша, но карта не спит — это батарея.
    echo "── микрофон не засыпает (WirePlumber)"
    # Файлы прежнего имени (Гига Писарь) — те же правила, второй раз не нужны.
    rm -f "$HOME/.config/wireplumber/main.lua.d/51-pisar-mic-nosuspend.lua" \
      "$HOME/.config/wireplumber/wireplumber.conf.d/51-pisar-mic-nosuspend.conf"
    if wireplumber --version 2>/dev/null | grep -q "libwireplumber 0\.4"; then
      mkdir -p "$HOME/.config/wireplumber/main.lua.d"
      cat > "$HOME/.config/wireplumber/main.lua.d/51-giga-golos-mic-nosuspend.lua" <<'WP'
-- Гига Голос: не усыплять микрофоны. Удалить файл, чтобы вернуть.
table.insert(alsa_monitor.rules, {
  matches = { { { "node.name", "matches", "alsa_input.*" } } },
  apply_properties = { ["session.suspend-timeout-seconds"] = 0 },
})
WP
    else
      mkdir -p "$HOME/.config/wireplumber/wireplumber.conf.d"
      cat > "$HOME/.config/wireplumber/wireplumber.conf.d/51-giga-golos-mic-nosuspend.conf" <<'WP'
# Гига Голос: не усыплять микрофоны. Удалить файл, чтобы вернуть.
monitor.alsa.rules = [
  {
    matches = [ { node.name = "~alsa_input.*" } ]
    actions = { update-props = { session.suspend-timeout-seconds = 0 } }
  }
]
WP
    fi
    systemctl --user restart wireplumber 2>/dev/null || true
  fi

  # Блокировку установки отпускаем: иначе её унаследовал бы запущенный демон,
  # и следующий install.sh решил бы, что установка ещё идёт.
  exec 9>&-
  pkill -f "$DEST/hotkey.py" 2>/dev/null || true
  pkill -f "pisar.daemon" 2>/dev/null || true
  if [ "$WAYLAND" = "1" ]; then
    # Службой: так процесс сразу в своём scope, и systemd за ним присмотрит.
    systemctl --user restart "app-$APP_ID@autostart.service" 2>/dev/null \
      || gtk-launch "$APP_ID" 2>/dev/null || setsid -f /usr/local/bin/giga-golos-daemon
    echo "   запущена. Система покажет окно «Разрешить» — нажмите его."
    echo "   Правый Ctrl: нажал — пишет, нажал ещё раз — вставил (держать модификатор GNOME не даёт)."
    echo "   Обычную клавишу (F8, Pause, Menu...) можно держать: giga-golos-daemon --rebind F8"
  elif [ "${XDG_SESSION_TYPE:-}" = "x11" ]; then
    systemctl --user restart "app-$APP_ID@autostart.service" 2>/dev/null || setsid -f /usr/local/bin/giga-golos-daemon
    echo "   запущена: держите правый Ctrl и говорите"
  else
    echo "   диктовка работает в графическом сеансе, а здесь ${XDG_SESSION_TYPE:-не графический сеанс}"
  fi
fi

echo
echo "Готово. Проверка:  giga-golos-transcribe запись.ogg"
# без «|| true» set -e счёл бы обычную установку неудачной
[ "$SERVICE" = "1" ] && echo "           и:      curl http://127.0.0.1:8737/health" || true
