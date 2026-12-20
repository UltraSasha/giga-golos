"""Пакет .deb (debian/): юнит, ярлыки и обёртки согласованы между собой и с кодом."""
import configparser
import os
import re

import pytest

from pisar import autostart, identity

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEB = os.path.join(REPO, "debian")
APPS = os.path.join(DEB, "applications")
BIN = os.path.join(DEB, "bin")
DAEMON = f"/usr/bin/{identity.SLUG}-daemon"

WRAPPERS = ("giga-golos", "giga-golos-settings", "giga-golos-history", "giga-golos-daemon",
            "giga-golos-ctl", "giga-golos-transcribe")


def _desktop(name):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    cp.read(os.path.join(APPS, name), encoding="utf-8")
    return cp["Desktop Entry"]


def _autostart_renamed():
    return autostart.UNIT_TEMPLATE == f"app-{identity.APP_ID}@.service" and \
        identity.APP_NAME in autostart.unit_text(DAEMON)


@pytest.mark.xfail(not _autostart_renamed(), strict=False,
                   reason="pisar/autostart.py ещё со старым именем (переименование идёт параллельно)")
def test_packaged_unit_matches_autostart():
    """Шаблон службы в пакете — тот же текст, что пишет autostart (и install.sh)."""
    path = os.path.join(DEB, autostart.UNIT_TEMPLATE)
    with open(path, encoding="utf-8") as f:
        assert f.read() == autostart.unit_text(DAEMON)


def test_unit_file_name_and_exec():
    path = os.path.join(DEB, f"app-{identity.APP_ID}@.service")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert f"ExecStart={DAEMON}\n" in text
    assert f"Description={identity.APP_NAME} — диктовка по горячей клавише\n" in text


def test_desktop_files_point_to_wrappers():
    names = sorted(os.listdir(APPS))
    assert names == sorted(f"{identity.APP_ID}{s}.desktop" for s in ("", ".Settings", ".Window"))
    for name in names:
        entry = _desktop(name)
        prog = entry["Exec"].split()[0]
        assert prog.startswith("/usr/bin/"), name
        wrapper = os.path.join(BIN, os.path.basename(prog))
        assert os.path.isfile(wrapper), f"{name}: нет обёртки {wrapper}"
        assert entry["Icon"] in (identity.APP_ID, f"{identity.APP_ID}.Settings")
    assert _desktop(f"{identity.APP_ID}.Window.desktop")["Name"] == identity.APP_NAME
    assert _desktop(f"{identity.APP_ID}.Window.desktop")["Name[en]"] == identity.APP_NAME_EN
    assert _desktop(f"{identity.APP_ID}.desktop")["Exec"] == DAEMON


def test_wrappers_executable_and_use_new_lib():
    assert sorted(os.listdir(BIN)) == sorted(WRAPPERS)
    for name in WRAPPERS:
        path = os.path.join(BIN, name)
        assert os.access(path, os.X_OK), name
        with open(path, encoding="utf-8") as f:
            text = f.read()
        assert f"/usr/lib/{identity.SLUG}/" in text, name
        assert identity.OLD_SLUG not in text and "pisar-hotkey" not in text, name


def test_control_replaces_old_package():
    with open(os.path.join(DEB, "control.in"), encoding="utf-8") as f:
        control = f.read()
    assert re.search(rf"^Package: {identity.SLUG}$", control, re.M)
    for field in ("Conflicts", "Replaces", "Breaks"):
        assert re.search(rf"^{field}: {identity.OLD_SLUG}$", control, re.M), field


def test_ctl_script_matches_identity():
    """giga-golos-ctl.py запускается с -I и не импортирует pisar — значения дублируются."""
    with open(os.path.join(REPO, "giga-golos-ctl.py"), encoding="utf-8") as f:
        text = f.read()
    assert f'APP_ID = "{identity.APP_ID}"' in text
    assert f'SLUG = "{identity.SLUG}"' in text
