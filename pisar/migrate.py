"""Переход с install.sh на пакет: уборка пользовательских пунктов меню и службы.

install.sh кладёт в домашнюю папку пункты меню и шаблон службы автозапуска.
Они перекрывают системные файлы пакета, поэтому приложение из пакета при
запуске их убирает — но только свои, от install.sh: те, чей Exec/ExecStart
ведёт в /usr/local/bin, /opt/giga-golos или /opt/giga-pisar (прежнее имя). Чужие файлы (свои ярлыки
пользователя, файлы разработки) не трогаются.

  /usr/bin/python3 -m pisar.migrate      ничего не печатает, если убирать нечего

Настройки, словарь и модель не трогаются: их пакет переиспользует.
"""
from __future__ import annotations

import glob
import os
import re
import subprocess
import sys

from .config import APP_ID
from .identity import OLD_APP_ID

PACKAGE_DESKTOP = f"/usr/share/applications/{APP_ID}.desktop"
UNIT_TEMPLATE = f"app-{APP_ID}@.service"
UNIT = f"app-{APP_ID}@autostart.service"
WANTS_DIRS = ("graphical-session.target.wants", "default.target.wants")

# Путь от install.sh: отдельным словом, в начале строки, после пробела, кавычки или «=».
_OLD_PATH = re.compile(r"""(?:^|[\s"'=])(?:/usr/local/bin/|/opt/giga-(?:golos|pisar)(?=[/\s"']|$))""")


def _exec_lines(path: str, keys: tuple) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() in keys:
            out.append(value.strip())
    return out


def from_install_sh(path: str, keys: tuple) -> bool:
    """Все строки Exec файла ведут в каталоги install.sh (и хотя бы одна есть)."""
    lines = _exec_lines(path, keys)
    return bool(lines) and all(_OLD_PATH.search(v) for v in lines)


def _reload() -> None:
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)


def _enable() -> None:
    from . import autostart
    autostart.set_enabled(True)


def cleanup_install_sh(home: str | None = None, package_desktop: str = PACKAGE_DESKTOP,
                       enable=None, reload=None) -> list[str]:
    """Убирает остатки install.sh, если стоит пакет; → список удалённых путей.

    home — домашняя папка (для тестов); без неё берутся XDG_DATA_HOME/XDG_CONFIG_HOME.
    enable, reload — включить автозапуск на системном шаблоне и daemon-reload
    (подменяются в тестах)."""
    if not os.path.exists(package_desktop):
        return []
    enable = enable or _enable
    reload = reload or _reload
    if home is None:
        data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        conf = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    else:
        data = os.path.join(home, ".local", "share")
        conf = os.path.join(home, ".config")
    removed: list[str] = []

    apps = os.path.join(data, "applications")
    found = []
    for app_id in (APP_ID, OLD_APP_ID):      # ярлыки install.sh и под прежним именем
        found += glob.glob(os.path.join(glob.escape(apps), f"{app_id}*.desktop"))
    for path in sorted(found):
        if os.path.isfile(path) and from_install_sh(path, ("Exec", "TryExec")):
            os.unlink(path)
            removed.append(path)

    units = os.path.join(conf, "systemd", "user")
    template = os.path.join(units, UNIT_TEMPLATE)
    if os.path.isfile(template) and not os.path.islink(template) \
            and from_install_sh(template, ("ExecStart",)):
        os.unlink(template)
        removed.append(template)
        # Автозапуск был включён на старом шаблоне — переносим на системный.
        was_enabled = False
        for wants in WANTS_DIRS:
            link = os.path.join(units, wants, UNIT)
            if os.path.islink(link):
                os.unlink(link)
                removed.append(link)
                was_enabled = True
        reload()
        if was_enabled:
            try:
                enable()
            except RuntimeError as e:
                print(f"[переход] автозапуск не включился: {e}", file=sys.stderr)
    return removed


def main() -> int:
    try:
        removed = cleanup_install_sh()
    except OSError as e:
        print(f"[переход] не убрал остатки install.sh: {e}", file=sys.stderr)
        return 1
    for path in removed:
        print(f"[переход] убран файл от install.sh: {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
