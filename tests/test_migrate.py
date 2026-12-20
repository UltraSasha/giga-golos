import os

import pytest

from pisar import migrate

APP = migrate.APP_ID


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    apps = home / ".local/share/applications"
    units = home / ".config/systemd/user"
    apps.mkdir(parents=True)
    units.mkdir(parents=True)
    marker = tmp_path / "usr/share/applications" / f"{APP}.desktop"
    marker.parent.mkdir(parents=True)
    marker.write_text("[Desktop Entry]\n")
    calls = []
    run = lambda **kw: migrate.cleanup_install_sh(
        home=str(home), package_desktop=str(marker),
        enable=lambda: calls.append("enable"), reload=lambda: calls.append("reload"), **kw)
    return home, apps, units, marker, calls, run


def desktop(path, exec_line):
    path.write_text(f"[Desktop Entry]\nType=Application\nName=x\nExec={exec_line}\n")


def test_nothing_without_package(env):
    home, apps, units, marker, calls, run = env
    desktop(apps / f"{APP}.desktop", "/usr/local/bin/pisar-hotkey")
    marker.unlink()
    assert run() == []
    assert (apps / f"{APP}.desktop").exists()


def test_removes_install_sh_files(env):
    home, apps, units, marker, calls, run = env
    desktop(apps / f"{APP}.desktop", "/usr/local/bin/pisar-hotkey")
    desktop(apps / f"{APP}.Window.desktop", "/usr/local/bin/giga-pisar")
    desktop(apps / f"{APP}.Settings.desktop",
            "sh -c 'cd \"/opt/giga-pisar\" && exec /usr/bin/python3 -m pisar.launch settings'")
    (units / migrate.UNIT_TEMPLATE).write_text("[Service]\nExecStart=/usr/local/bin/pisar-hotkey\n")
    removed = run()
    assert len(removed) == 4
    assert not list(apps.iterdir())
    assert not (units / migrate.UNIT_TEMPLATE).exists()
    assert calls == ["reload"]  # автозапуск не был включён — не включаем


def test_keeps_foreign_and_dev_files(env):
    home, apps, units, marker, calls, run = env
    dev = "/home/me/dev/run-window.sh"
    desktop(apps / f"{APP}.desktop", dev)
    desktop(apps / f"{APP}.Window.desktop", "/home/me/bin/giga-pisar")
    desktop(apps / f"{APP}.Settings.desktop", "/usr/bin/giga-pisar-settings")
    desktop(apps / "other.desktop", "/usr/local/bin/other")
    desktop(apps / f"{APP}.Extra.desktop", "/usr/local/binx/foo")  # не тот каталог
    unit = "[Service]\nExecStart=/home/me/dev/run-full.sh\n"
    (units / migrate.UNIT_TEMPLATE).write_text(unit)
    wants = units / "graphical-session.target.wants"
    wants.mkdir()
    (wants / migrate.UNIT).symlink_to(units / migrate.UNIT_TEMPLATE)
    assert run() == []
    assert len(list(apps.iterdir())) == 5
    assert (units / migrate.UNIT_TEMPLATE).read_text() == unit
    assert (wants / migrate.UNIT).is_symlink()
    assert calls == []


def test_mixed_exec_is_kept(env):
    home, apps, units, marker, calls, run = env
    p = apps / f"{APP}.desktop"
    p.write_text("[Desktop Entry]\nExec=/usr/local/bin/pisar-hotkey\n"
                 "[Desktop Action x]\nExec=/home/me/own.sh\n")
    assert run() == []
    assert p.exists()


def test_reenables_autostart_on_system_template(env):
    home, apps, units, marker, calls, run = env
    (units / migrate.UNIT_TEMPLATE).write_text("[Service]\nExecStart=/usr/local/bin/pisar-hotkey\n")
    for name in migrate.WANTS_DIRS:
        (units / name).mkdir()
        (units / name / migrate.UNIT).symlink_to(units / migrate.UNIT_TEMPLATE)
    removed = run()
    assert len(removed) == 3
    for name in migrate.WANTS_DIRS:
        assert not os.path.lexists(units / name / migrate.UNIT)
    assert calls == ["reload", "enable"]


def test_enable_failure_is_not_fatal(env, capsys):
    home, apps, units, marker, calls, run = env
    (units / migrate.UNIT_TEMPLATE).write_text("[Service]\nExecStart=/opt/giga-pisar/run\n")
    (units / "default.target.wants").mkdir()
    (units / "default.target.wants" / migrate.UNIT).symlink_to(units / migrate.UNIT_TEMPLATE)

    def boom():
        raise RuntimeError("masked")
    removed = migrate.cleanup_install_sh(home=str(home), package_desktop=str(marker),
                                         enable=boom, reload=lambda: None)
    assert len(removed) == 2
    assert "masked" in capsys.readouterr().err


def test_idempotent(env):
    home, apps, units, marker, calls, run = env
    desktop(apps / f"{APP}.desktop", "/usr/local/bin/pisar-hotkey")
    assert run()
    assert run() == []
