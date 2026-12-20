"""Запуск окон с подходящим оформлением: GTK4 + libadwaita ≥ 1.5, иначе GTK3.

  /usr/bin/python3 -m pisar.launch [main|settings|history]

PISAR_UI=gtk3 — принудительно GTK3 (проверка запасных окон на новой системе).
"""
from __future__ import annotations

import sys


ADW_CHECK = ("import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1'); "
             "from gi.repository import Adw; "
             "raise SystemExit(0 if (Adw.get_major_version(), Adw.get_minor_version()) >= (1, 5) else 1)")


def adwaita_ok() -> bool:
    """Есть libadwaita не старше 1.5 (Adw.Dialog, AlertDialog, ToolbarView).

    Проверка — в отдельном процессе: загруженный здесь Gtk 4.0 не дал бы потом
    открыть окна GTK3 («Namespace Gtk is already loaded with version 4.0»)."""
    import subprocess
    try:
        return subprocess.run([sys.executable, "-c", ADW_CHECK], capture_output=True,
                              timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def choose_ui(env_ui: str | None, adw_ok) -> str:
    """→ "gtk4" или "gtk3". adw_ok — функция проверки, вызывается только если нужна."""
    if env_ui in ("gtk3", "gtk4"):
        return env_ui
    return "gtk4" if adw_ok() else "gtk3"


MODULES = {
    ("gtk4", "main"): "pisar.main_window",
    ("gtk4", "settings"): "pisar.settings_app",
    ("gtk4", "history"): "pisar.history_window",
    ("gtk3", "main"): "pisar.gtk3.main_window",
    ("gtk3", "settings"): "pisar.gtk3.settings",
    ("gtk3", "history"): "pisar.gtk3.history_window",
}
WINDOWS = ("main", "settings", "history")


def main(argv=None) -> int:
    import importlib
    import os
    argv = sys.argv[1:] if argv is None else argv
    what = argv[0] if argv else "main"
    if what not in WINDOWS:
        sys.exit(f"не знаю окна {what}: " + ", ".join(WINDOWS))
    try:
        from pisar import rename
        rename.migrate()   # окно открыли раньше диктовки — данные прежней установки переедут сразу
    except Exception as e:  # noqa: BLE001
        print(f"[перенос] {e}", file=sys.stderr)
    ui = choose_ui(os.environ.get("PISAR_UI"), adwaita_ok)
    mod = importlib.import_module(MODULES[(ui, what)])
    sys.argv = [sys.argv[0]] + argv[1:]
    return mod.main()


if __name__ == "__main__":
    sys.exit(main())
