"""Автозапуск Гига Голоса при входе в систему: пользовательская служба systemd.

Служба, а не .desktop в ~/.config/autostart: systemd перезапустит демон,
если тот упадёт, и пишет его вывод в журнал (journalctl --user -u ...).
Имя службы app-<app id>@autostart.service не случайно: по нему портал
GlobalShortcuts узнаёт приложение. Проверено на GNOME 50.

Шаблон службы кладёт пакет (/usr/lib/systemd/user) или install.sh
(~/.config/systemd/user). Если системный шаблон есть, свой не пишем —
только включаем и выключаем.
"""
from __future__ import annotations

import os
import subprocess

from .config import APP_ID

UNIT_TEMPLATE = f"app-{APP_ID}@.service"
UNIT = f"app-{APP_ID}@autostart.service"
UNIT_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                        "systemd", "user")
# Где шаблон кладёт пакет; /lib — для систем без слияния /usr.
SYSTEM_UNIT_DIRS = ("/usr/lib/systemd/user", "/lib/systemd/user")


def unit_text(launcher: str) -> str:
    return f"""[Unit]
Description=Гига Голос — диктовка по горячей клавише
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
ExecStart={launcher}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=graphical-session.target
"""


def install_unit(launcher: str) -> None:
    os.makedirs(UNIT_DIR, exist_ok=True)
    path = os.path.join(UNIT_DIR, UNIT_TEMPLATE)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(unit_text(launcher))
    os.replace(path + ".tmp", path)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def enabled() -> bool:
    return _systemctl("is-enabled", UNIT).stdout.strip() == "enabled"


def system_template() -> str | None:
    """Путь к шаблону службы из пакета, если пакет стоит."""
    for d in SYSTEM_UNIT_DIRS:
        path = os.path.join(d, UNIT_TEMPLATE)
        if os.path.exists(path):
            return path
    return None


def find_launcher() -> str | None:
    """Обёртка диктовки: PISAR_LAUNCHER → /usr/bin → /usr/local/bin (как в окнах)."""
    from .ui_common import launcher
    return launcher()


def set_enabled(on: bool) -> None:
    """Включает или выключает автозапуск; при неудаче бросает RuntimeError с причиной.
    Шаблон службы берётся из пакета или из ~/.config/systemd/user; если нет ни того,
    ни другого, создаётся свой на найденную обёртку."""
    if on and not system_template() and not os.path.exists(os.path.join(UNIT_DIR, UNIT_TEMPLATE)):
        launcher = find_launcher()
        if not launcher:
            raise RuntimeError("автозапуск заработает после установки пакета giga-golos "
                               "(или install.sh --hotkey)")
        install_unit(launcher)
    # Без --now: выключение автозапуска не должно гасить работающий демон,
    # а включение — запускать второй.
    r = _systemctl("enable" if on else "disable", UNIT)
    if r.returncode != 0 or enabled() != on:
        raise RuntimeError((r.stderr or "").strip().splitlines()[-1:][0] if r.stderr.strip()
                           else "systemd не принял настройку")
