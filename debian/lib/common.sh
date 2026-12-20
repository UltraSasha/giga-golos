# Гига Голос: общее для обёрток в /usr/bin. Подключается через «.».
# Код приложения лежит в /usr/lib/giga-golos; среда (venv, модель) — у
# пользователя, её готовит и описывает pisar.runtime.

LIB=/usr/lib/giga-golos
APP_ID=io.github.ultrasasha.GigaGolos
export PYTHONPATH="$LIB"
# Байткод не пишется в /usr/lib: туда нет прав, а пакет должен оставаться чистым.
export PYTHONPYCACHEPREFIX="${XDG_CACHE_HOME:-$HOME/.cache}/giga-golos/pycache"

# Системный python3 с модулями из $LIB. «-m» кладёт в sys.path текущую папку,
# поэтому запускаем из $LIB: чужая папка pisar/ рядом с пользователем не подменит код.
syspy() {
    (cd "$LIB" && exec /usr/bin/python3 "$@")
}

# Переход с install.sh: убрать его пункты меню и службу из домашней папки.
# Быстро и молча, если убирать нечего; ошибка запуску не мешает.
migrate_install_sh() {
    syspy -m pisar.migrate </dev/null >/dev/null || true
}

# Среда готова, иначе — окно первого запуска. Не вышло — код 1.
ensure_runtime() {
    syspy -m pisar.runtime check </dev/null >/dev/null 2>&1 && return 0
    syspy -m pisar.runtime setup </dev/null
}

# Переменные среды от pisar.runtime env (KEY=VALUE построчно) — в export.
# Принимаются только имена из заглавных букв, цифр и «_».
load_env() {
    local out line
    out="$(syspy -m pisar.runtime env </dev/null)" || return 1
    while IFS= read -r line; do
        case "$line" in
            [A-Z_]*=*)
                case "${line%%=*}" in *[!A-Z0-9_]*) continue ;; esac
                export "$line"
                ;;
        esac
    done <<< "$out"
    if [ -z "${PISAR_VENV_PYTHON:-}" ] || [ ! -x "$PISAR_VENV_PYTHON" ]; then
        echo "giga-golos: среда не готова (нет PISAR_VENV_PYTHON)" >&2
        return 1
    fi
}

# Диктовка запущена и отвечает в сокет.
daemon_alive() {
    local sock="${XDG_RUNTIME_DIR:-/nonexistent}/giga-golos.sock"
    [ -S "$sock" ] && /usr/bin/python3 -I -c 'import socket, sys
s = socket.socket(socket.AF_UNIX); s.settimeout(1); s.connect(sys.argv[1])
s.sendall(b"{\"cmd\":\"status\"}\n"); sys.exit(0 if s.recv(16) else 1)' "$sock" 2>/dev/null
}
