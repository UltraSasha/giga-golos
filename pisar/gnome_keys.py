"""Горячая клавиша на GNOME без портала GlobalShortcuts (GNOME 42–47).

Портал глобальных сочетаний появился в GNOME 48. На более старых заводим своё
пользовательское сочетание GNOME («Настройки → Клавиатура → Свои сочетания»):
по нажатию GNOME запускает giga-golos-ctl, а тот говорит диктовке «начать или
закончить». Отпускания GNOME не сообщает, поэтому режим только «нажал — нажал»,
а одиночный модификатор (правый Ctrl) GNOME назначить не даёт.

Трогаем только свои пути giga-golos-*: чужие сочетания остаются как были.
"""
from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess

MEDIA = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM = MEDIA + ".custom-keybinding"
BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
PATHS = {"dictate": BASE + "giga-golos-dictate/", "dictate-send": BASE + "giga-golos-send/"}
# Сочетания прежнего имени (Гига Писарь): убираются при переносе, см. rename.py.
OLD_PATHS = (BASE + "giga-pisar-dictate/", BASE + "giga-pisar-send/")
NAMES = {"dictate": "Гига Голос: диктовка", "dictate-send": "Гига Голос: диктовка и Enter"}
DEFAULTS = {"dictate": "F9", "dictate-send": "<Alt>F9"}
# Где ещё живут сочетания GNOME — для проверки занятости.
SCHEMAS = ("org.gnome.desktop.wm.keybindings", "org.gnome.shell.keybindings",
           "org.gnome.mutter.keybindings", "org.gnome.mutter.wayland.keybindings", MEDIA)
REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(args: list[str]) -> str:
    """gsettings …; ошибка — пустая строка (схемы может не быть)."""
    try:
        r = subprocess.run(["gsettings", *args], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


runner = _run   # подменяется в тестах


def _gvalue(text: str):
    """Значение gsettings в Python: '…', ['…'], @as [] и т. п."""
    text = text.strip()
    if text.startswith("@"):
        text = text.split(" ", 1)[1] if " " in text else ""
    try:
        return ast.literal_eval(text) if text else None
    except (ValueError, SyntaxError):
        return text


def _gstr(value: str) -> str:
    """Строка в записи GVariant для gsettings set."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def available() -> bool:
    return bool(shutil.which("gsettings")) and bool(runner(["get", MEDIA, "custom-keybindings"]))


def _list() -> list[str]:
    value = _gvalue(runner(["get", MEDIA, "custom-keybindings"]))
    return list(value) if isinstance(value, (list, tuple)) else []


def _set_list(paths: list[str]) -> None:
    runner(["set", MEDIA, "custom-keybindings", "[" + ", ".join(_gstr(p) for p in paths) + "]"])


def _get(path: str, key: str):
    return _gvalue(runner(["get", f"{CUSTOM}:{path}", key]))


def _set(path: str, key: str, value: str) -> None:
    runner(["set", f"{CUSTOM}:{path}", key, _gstr(value)])


def ctl_command(send: bool) -> str:
    """Что запускает GNOME по нажатию."""
    tail = "toggle --send --source gnome-key" if send else "toggle --source gnome-key"
    if os.path.exists("/usr/bin/giga-golos-ctl"):
        return f"/usr/bin/giga-golos-ctl {tail}"
    script = os.path.join(REPO_DIR, "giga-golos-ctl.py")
    return f"/usr/bin/python3 -I '{script}' {tail}"


def current() -> dict[str, str]:
    """Свои сочетания, которые сейчас есть в GNOME: {"dictate": "<Control><Alt>space"}."""
    listed = set(_list())
    found = {}
    for sid, path in PATHS.items():
        if path in listed:
            binding = _get(path, "binding")
            if isinstance(binding, str) and binding:
                found[sid] = binding
    return found


def apply(values: dict[str, str]) -> None:
    """Записать сочетания (запись GTK) и команды; пути добавить в список GNOME."""
    paths = _list()
    for sid, accel in values.items():
        path = PATHS[sid]
        _set(path, "name", NAMES[sid])
        _set(path, "command", ctl_command(sid == "dictate-send"))
        _set(path, "binding", accel)
        if path not in paths:
            paths.append(path)
    _set_list(paths)


def ensure() -> dict[str, str]:
    """Есть свои сочетания — оставить (и обновить команду), нет — завести по умолчанию."""
    have = current()
    want = {sid: have.get(sid) or DEFAULTS[sid] for sid in PATHS}
    # Сочетание по умолчанию занято чем-то другим — не заводим его, пусть выберут сами.
    for sid in list(want):
        if sid not in have and conflict(want[sid]):
            del want[sid]
    apply(want)
    return current()


def remove_old() -> bool:
    """Убрать сочетания прежнего имени (giga-pisar-*). True — было что убрать."""
    paths = _list()
    old = [p for p in paths if p in OLD_PATHS]
    if not old:
        return False
    _set_list([p for p in paths if p not in OLD_PATHS])
    for path in old:
        runner(["reset-recursively", f"{CUSTOM}:{path}"])
    return True


def remove() -> bool:
    """Убрать свои сочетания (появился портал или выключили). True — было что убрать."""
    paths = _list()
    ours = [p for p in paths if p in PATHS.values()]
    if not ours:
        return False
    _set_list([p for p in paths if p not in PATHS.values()])
    for path in ours:
        runner(["reset-recursively", f"{CUSTOM}:{path}"])
    return True


def normalize(accel: str) -> str:
    """«<Primary><alt>Space» и «<Alt><Control>space» — одно и то же."""
    if not accel:
        return ""
    mods = sorted({{"primary": "control", "ctrl": "control", "control": "control", "alt": "alt",
                    "shift": "shift", "super": "super", "meta": "meta", "mod4": "super"}
                   .get(m.lower(), m.lower()) for m in re.findall(r"<(\w+)>", accel)})
    return "".join(f"<{m}>" for m in mods) + accel.split(">")[-1].lower()


def conflict(accel: str) -> str | None:
    """Чем занято сочетание в GNOME (кроме наших); None — свободно."""
    want = normalize(accel)
    if not want:
        return None
    for schema in SCHEMAS:
        for line in runner(["list-recursively", schema]).splitlines():
            parts = line.split(" ", 2)
            if len(parts) < 3:
                continue
            value = _gvalue(parts[2])
            values = value if isinstance(value, (list, tuple)) else [value]
            if any(isinstance(v, str) and normalize(v) == want for v in values):
                return f"{parts[1]} ({schema.rsplit('.', 1)[-1]})"
    for path in _list():
        if path in PATHS.values():
            continue
        binding = _get(path, "binding")
        if isinstance(binding, str) and normalize(binding) == want:
            return f"своё сочетание «{_get(path, 'name') or path}»"
    return None
