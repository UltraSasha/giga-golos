import os
import subprocess

import pytest

from pisar import autostart

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def fake(tmp_path, monkeypatch):
    state = {"enabled": False, "calls": [], "written": []}
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setattr(autostart, "UNIT_DIR", str(user))
    # Системного шаблона по умолчанию нет — даже если пакет стоит на этой машине.
    monkeypatch.setattr(autostart, "SYSTEM_UNIT_DIRS", (str(tmp_path / "system"),))

    def systemctl(*args):
        state["calls"].append(args)
        if args[0] == "is-enabled":
            return subprocess.CompletedProcess(args, 0, "enabled\n" if state["enabled"] else "disabled\n", "")
        if args[0] in ("enable", "disable"):
            state["enabled"] = args[0] == "enable"
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(autostart, "_systemctl", systemctl)
    monkeypatch.setattr(autostart.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    return state


def test_installs_template_when_missing(fake, tmp_path, monkeypatch):
    launcher = tmp_path / "pisar-hotkey"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    monkeypatch.setenv("PISAR_LAUNCHER", str(launcher))
    autostart.set_enabled(True)
    unit = (tmp_path / "user" / autostart.UNIT_TEMPLATE).read_text()
    assert f"ExecStart={launcher}" in unit
    assert autostart.enabled()
    autostart.set_enabled(False)
    assert not autostart.enabled()


def test_no_launcher_explains(fake, monkeypatch):
    monkeypatch.setattr(autostart, "find_launcher", lambda: None)
    with pytest.raises(RuntimeError, match="пакета giga-golos"):
        autostart.set_enabled(True)
    assert not any(c[0] == "enable" for c in fake["calls"])


def test_system_template_is_used_not_copied(fake, tmp_path, monkeypatch):
    system = tmp_path / "system"
    system.mkdir()
    (system / autostart.UNIT_TEMPLATE).write_text("[Service]\nExecStart=/usr/bin/giga-golos-daemon\n")
    monkeypatch.setattr(autostart, "find_launcher", lambda: pytest.fail("обёртка не нужна"))
    autostart.set_enabled(True)
    assert not (tmp_path / "user" / autostart.UNIT_TEMPLATE).exists()
    assert ("enable", autostart.UNIT) in fake["calls"]
    assert autostart.enabled()


def test_user_template_kept(fake, tmp_path, monkeypatch):
    own = tmp_path / "user" / autostart.UNIT_TEMPLATE
    own.write_text("[Service]\nExecStart=/home/me/run-full.sh\n")
    monkeypatch.setattr(autostart, "find_launcher", lambda: pytest.fail("обёртка не нужна"))
    autostart.set_enabled(True)
    assert own.read_text() == "[Service]\nExecStart=/home/me/run-full.sh\n"


def test_launcher_order(monkeypatch, tmp_path):
    launcher = tmp_path / "x"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    monkeypatch.setenv("PISAR_LAUNCHER", str(launcher))
    assert autostart.find_launcher() == str(launcher)


def test_systemd_refuses(fake, tmp_path, monkeypatch):
    (tmp_path / "user" / autostart.UNIT_TEMPLATE).write_text("[Service]\n")
    monkeypatch.setattr(autostart, "_systemctl", lambda *a: subprocess.CompletedProcess(
        a, 1, "disabled\n", "Failed to enable unit: Unit file is masked."))
    with pytest.raises(RuntimeError, match="masked"):
        autostart.set_enabled(True)


def test_packaged_unit_matches_unit_text():
    """Шаблон в пакете и тот, что пишет install.sh, — один и тот же текст."""
    path = os.path.join(REPO, "debian", autostart.UNIT_TEMPLATE)
    with open(path, encoding="utf-8") as f:
        assert f.read() == autostart.unit_text("/usr/bin/giga-golos-daemon")
