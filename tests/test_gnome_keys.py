import re

import pytest

from pisar import gnome_keys as gk


class FakeGsettings:
    """Мини-gsettings в памяти: get/set/reset-recursively/list-recursively."""

    def __init__(self, schemas=None):
        self.store = {(gk.MEDIA, "custom-keybindings"): "@as []"}
        self.schemas = schemas or {}

    def __call__(self, args):
        op = args[0]
        if op == "get":
            return self.store.get((args[1], args[2]), "''")
        if op == "set":
            self.store[(args[1], args[2])] = args[3]
            return ""
        if op == "reset-recursively":
            for k in [k for k in self.store if k[0] == args[1]]:
                del self.store[k]
            return ""
        if op == "list-recursively":
            return "\n".join(f"{args[1]} {k} {v}" for k, v in self.schemas.get(args[1], {}).items())
        return ""


@pytest.fixture
def fake(monkeypatch):
    f = FakeGsettings({"org.gnome.desktop.wm.keybindings": {"switch-input-source": "['<Super>space']",
                                                            "close": "['<Alt>F4']"}})
    monkeypatch.setattr(gk, "runner", f)
    return f


def test_ensure_creates_defaults(fake):
    keys = gk.ensure()
    assert keys == gk.DEFAULTS
    listed = gk._list()
    assert set(gk.PATHS.values()) <= set(listed)
    cmd = gk._get(gk.PATHS["dictate-send"], "command")
    assert "toggle --send --source gnome-key" in cmd


def test_ensure_keeps_user_choice(fake):
    gk.apply({"dictate": "F9"})
    assert gk.ensure()["dictate"] == "F9"


def test_remove_keeps_foreign(fake):
    other = gk.BASE + "custom0/"
    fake.store[(gk.MEDIA, "custom-keybindings")] = f"['{other}']"
    gk.ensure()
    assert gk.remove() is True
    assert gk._list() == [other]
    assert gk.current() == {}
    assert gk.remove() is False


def test_conflict(fake):
    assert gk.conflict("<Super>space").startswith("switch-input-source")
    assert gk.conflict("<Primary><alt>Space") is None
    other = gk.BASE + "custom0/"
    fake.store[(gk.MEDIA, "custom-keybindings")] = f"['{other}']"
    fake.store[(f"{gk.CUSTOM}:{other}", "binding")] = "'<Control><Alt>space'"
    fake.store[(f"{gk.CUSTOM}:{other}", "name")] = "'Терминал'"
    assert "Терминал" in gk.conflict("<Alt><Control>space")


def test_default_taken_is_skipped(monkeypatch):
    f = FakeGsettings({"org.gnome.shell.keybindings": {"x": "['F9']"}})
    monkeypatch.setattr(gk, "runner", f)
    keys = gk.ensure()
    assert "dictate" not in keys and keys["dictate-send"] == "<Alt>F9"


def test_normalize():
    assert gk.normalize("<Primary><Alt>Space") == gk.normalize("<alt><control>space")
    assert gk.normalize("") == ""


def test_gstr_escapes():
    assert gk._gstr("a'b") == "'a\\'b'"
    assert re.match(r"^'.*'$", gk._gstr("x"))
