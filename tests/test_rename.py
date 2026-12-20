import os
import subprocess

from pisar import identity, rename


def env_for(tmp_path):
    return {"HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "run")}


def test_move_dirs(tmp_path):
    for sub in (".config", ".local/share", ".local/state", ".cache"):
        d = tmp_path / sub / "giga-pisar"
        d.mkdir(parents=True)
        (d / "f.txt").write_text(sub)
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "giga-pisar-history.jsonl").write_text("{}\n")
    done = rename.move_dirs(env_for(tmp_path))
    assert len(done) == 5
    for sub in (".config", ".local/share", ".local/state", ".cache"):
        assert (tmp_path / sub / "giga-golos" / "f.txt").read_text() == sub
        assert not (tmp_path / sub / "giga-pisar").exists()
    assert (tmp_path / "run" / "giga-golos-history.jsonl").exists()
    assert rename.move_dirs(env_for(tmp_path)) == []           # второй раз — нечего


def test_move_dirs_empty_old_is_removed_when_new_exists(tmp_path):
    (tmp_path / ".config" / "giga-pisar").mkdir(parents=True)
    (tmp_path / ".config" / "giga-golos").mkdir(parents=True)
    assert rename.move_dirs(env_for(tmp_path)) == []
    assert not (tmp_path / ".config" / "giga-pisar").exists()
    assert (tmp_path / ".config" / "giga-golos").is_dir()


def test_move_dirs_merges_into_existing_new(tmp_path):
    """Новая папка уже есть (окно открыли раньше переноса): из старой переезжает то,
    чего в новой нет; совпадающее в новой не затирается, а старая копия остаётся."""
    old, new = tmp_path / ".config" / "giga-pisar", tmp_path / ".config" / "giga-golos"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    (old / "config.toml").write_text("old")
    (old / "dictionary.toml").write_text("dict")
    (old / "sub").mkdir()
    (old / "sub" / "x").write_text("x")
    (new / "config.toml").write_text("new")
    done = rename.move_dirs(env_for(tmp_path))
    assert len(done) == 1
    assert (new / "config.toml").read_text() == "new"
    assert (new / "dictionary.toml").read_text() == "dict"
    assert (new / "sub" / "x").read_text() == "x"
    assert (old / "config.toml").read_text() == "old"           # конфликт: старая копия цела
    assert sorted(p.name for p in old.iterdir()) == ["config.toml"]


def test_move_dirs_moves_venv_and_model_into_existing_data_dir(tmp_path):
    old = tmp_path / ".local" / "share" / "giga-pisar"
    new = tmp_path / ".local" / "share" / "giga-golos"
    (old / "venv" / "bin").mkdir(parents=True)
    (old / "venv" / "bin" / "python").write_text("py")
    (old / "model").mkdir()
    (old / "model" / "m.bin").write_text("m")
    new.mkdir(parents=True)
    (new / "last.wav").write_text("w")
    rename.move_dirs(env_for(tmp_path))
    assert (new / "venv" / "bin" / "python").read_text() == "py"
    assert (new / "model" / "m.bin").read_text() == "m"
    assert not old.exists()                                    # опустела — удалена


def test_move_dirs_error_in_one_does_not_stop_others(tmp_path, monkeypatch):
    for sub in (".config", ".cache"):
        (tmp_path / sub / "giga-pisar").mkdir(parents=True)
    real = os.rename

    def flaky(src, dst):
        if ".config" in str(src):
            raise PermissionError("нельзя")
        return real(src, dst)
    monkeypatch.setattr(rename.os, "rename", flaky)
    done = rename.move_dirs(env_for(tmp_path))
    assert (tmp_path / ".cache" / "giga-golos").is_dir() and len(done) == 1


def test_move_dirs_race_old_already_moved(tmp_path, monkeypatch):
    """Два процесса переносят одновременно: старую уже унёс другой — это не ошибка."""
    (tmp_path / ".config" / "giga-pisar").mkdir(parents=True)

    def gone(src, dst):
        raise FileNotFoundError(src)
    monkeypatch.setattr(rename.os, "rename", gone)
    assert rename.move_dirs(env_for(tmp_path)) == []


def test_move_keys(monkeypatch):
    store = {(identity.OLD_APP_ID, "Мой сервер"): "sk-old"}
    calls = []

    def fake(args, stdin=None):
        calls.append(args[0])
        op = args[0]
        if op == "lookup":
            key = store.get((args[2], args[4]), "")
            return subprocess.CompletedProcess(args, 0 if key else 1, key, "")
        if op == "store":
            store[(args[4], args[6])] = stdin
            return subprocess.CompletedProcess(args, 0, "", "")
        if op == "clear":
            store.pop((args[2], args[4]), None)
            return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(rename, "_secret", fake)
    monkeypatch.setattr(rename.shutil, "which", lambda n: "/usr/bin/" + n)
    assert rename.move_keys(["Мой сервер", "Пустой"]) == (["ключ профиля «Мой сервер»"], True)
    assert store == {(identity.APP_ID, "Мой сервер"): "sk-old"}
    assert rename.move_keys(["Мой сервер"]) == ([], True)      # уже под новым именем


def test_move_keys_not_final_when_keyring_fails(monkeypatch):
    monkeypatch.setattr(rename.shutil, "which", lambda n: "/usr/bin/" + n)
    # заперто / нет D-Bus: ненулевой код с текстом ошибки
    monkeypatch.setattr(rename, "_secret", lambda args, stdin=None: subprocess.CompletedProcess(
        args, 1, "", "Cannot autolaunch D-Bus without X11 $DISPLAY"))
    assert rename.move_keys(["Мой сервер"]) == ([], False)
    monkeypatch.setattr(rename, "_secret", lambda args, stdin=None: None)   # висит: таймаут
    assert rename.move_keys(["Мой сервер"]) == ([], False)
    assert rename.move_keys(None) == ([], False)               # профили не прочитались


def test_move_keys_without_secret_tool_is_final(monkeypatch):
    monkeypatch.setattr(rename.shutil, "which", lambda n: None)
    assert rename.move_keys(["Мой сервер"]) == ([], True)


def test_move_portal_keys(tmp_path, monkeypatch):
    dump = ("[('dictate', {'shortcuts': <['F9']>, 'description': <'Диктовка'>}), "
            "('dictate-send', {'shortcuts': <['<Alt>F9']>, 'description': <'x'>})]")
    runs = []

    def fake_run(cmd, **kw):
        runs.append(cmd)
        out = dump if cmd[:2] == ["dconf", "read"] else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.setattr(rename.subprocess, "run", fake_run)
    monkeypatch.setattr(rename.shutil, "which", lambda n: "/usr/bin/" + n)
    conf = tmp_path / "conf"
    done, final = rename.move_portal_keys(str(conf))
    assert done and final
    text = (conf / "hotkey.conf").read_text()
    assert "PISAR_WAYLAND_KEY=F9\n" in text and "PISAR_WAYLAND_SEND=ALT+F9\n" in text
    assert ["dconf", "reset", "-f", f"/org/gnome/settings-daemon/global-shortcuts/{identity.OLD_APP_ID}/"] in runs


def test_move_portal_keys_keeps_existing_wish(tmp_path, monkeypatch):
    dump = "[('dictate', {'shortcuts': <['F9']>, 'description': <'x'>})]"
    monkeypatch.setattr(rename.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, dump if "read" in cmd else "", ""))
    monkeypatch.setattr(rename.shutil, "which", lambda n: "/usr/bin/" + n)
    (tmp_path / "hotkey.conf").write_text("PISAR_WAYLAND_KEY=Pause\n")
    rename.move_portal_keys(str(tmp_path))
    assert (tmp_path / "hotkey.conf").read_text().count("PISAR_WAYLAND_KEY") == 1


def test_move_autostart(tmp_path, monkeypatch):
    user = tmp_path / ".config" / "systemd" / "user"
    wants = user / "graphical-session.target.wants"
    wants.mkdir(parents=True)
    tmpl = user / f"app-{identity.OLD_APP_ID}@.service"
    tmpl.write_text("[Unit]\nDescription=Гига Писарь — диктовка\n")
    os.symlink(str(tmpl), wants / f"app-{identity.OLD_APP_ID}@autostart.service")
    monkeypatch.setattr(rename.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    enabled = []
    from pisar import autostart
    monkeypatch.setattr(autostart, "set_enabled", lambda on: enabled.append(on))
    assert rename.move_autostart({"HOME": str(tmp_path)}) == (["автозапуск"], True)
    assert enabled == [True]
    assert not tmpl.exists() and not list(wants.iterdir())
    assert rename.move_autostart({"HOME": str(tmp_path)}) == ([], True)


def test_move_autostart_failure_keeps_old_for_retry(tmp_path, monkeypatch):
    user = tmp_path / ".config" / "systemd" / "user"
    wants = user / "default.target.wants"
    wants.mkdir(parents=True)
    link = wants / f"app-{identity.OLD_APP_ID}@autostart.service"
    os.symlink("/nonexistent", link)
    monkeypatch.setattr(rename.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""))
    from pisar import autostart

    def fail(on):
        raise RuntimeError("systemd не принял настройку")
    monkeypatch.setattr(autostart, "set_enabled", fail)
    assert rename.move_autostart({"HOME": str(tmp_path)}) == ([], False)
    assert os.path.lexists(link)                               # повторим в другой раз


def test_migrate_runs_once(tmp_path, monkeypatch, real_migrate):
    monkeypatch.setattr(rename, "_config_dir", lambda: str(tmp_path))
    calls = []
    monkeypatch.setattr(rename, "move_dirs", lambda *a: calls.append("move_dirs") or [])
    for name in ("move_portal_keys", "move_gnome_keys", "move_autostart"):
        monkeypatch.setattr(rename, name, lambda *a, n=name: calls.append(n) or ([], True))
    monkeypatch.setattr(rename, "move_keys", lambda p: calls.append("move_keys") or ([], True))
    monkeypatch.setattr(rename, "_profiles", lambda: [])
    rename.migrate()
    assert len(calls) == 5 and (tmp_path / rename.MARK).exists()
    rename.migrate()
    assert calls[5:] == ["move_dirs"]                         # с отметкой — только папки


def test_migrate_retries_unfinished_keys(tmp_path, monkeypatch, real_migrate):
    """Связка ключей была заперта — отметка не должна закрыть перенос ключей навсегда."""
    monkeypatch.setattr(rename, "_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(rename, "move_dirs", lambda *a: [])
    calls = []
    for name in ("move_portal_keys", "move_gnome_keys", "move_autostart"):
        monkeypatch.setattr(rename, name, lambda *a, n=name: calls.append(n) or ([], True))
    monkeypatch.setattr(rename, "_profiles", lambda: ["Мой сервер"])
    monkeypatch.setattr(rename.shutil, "which", lambda n: "/usr/bin/" + n)
    store = {(identity.OLD_APP_ID, "Мой сервер"): "sk-old"}
    locked = [True]

    def fake(args, stdin=None):
        calls.append(args[0])
        if locked[0]:
            return subprocess.CompletedProcess(args, 1, "", "Cannot create an item in a locked collection")
        if args[0] == "lookup":
            key = store.get((args[2], args[4]), "")
            return subprocess.CompletedProcess(args, 0 if key else 1, key, "")
        if args[0] == "store":
            store[(args[4], args[6])] = stdin
        if args[0] == "clear":
            store.pop((args[2], args[4]), None)
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(rename, "_secret", fake)
    assert rename.migrate() == []
    assert store == {(identity.OLD_APP_ID, "Мой сервер"): "sk-old"}
    calls.clear()
    locked[0] = False                                          # связку открыли
    assert rename.migrate() == ["ключ профиля «Мой сервер»"]
    assert store == {(identity.APP_ID, "Мой сервер"): "sk-old"}
    assert "move_portal_keys" not in calls                     # законченные не повторяются
    calls.clear()
    rename.migrate()
    assert calls == []                                         # всё закончено


def test_migrate_old_text_mark_reruns_steps(tmp_path, monkeypatch, real_migrate):
    """Отметка прежнего вида ставилась и после неудачи: шаги проходят ещё раз."""
    monkeypatch.setattr(rename, "_config_dir", lambda: str(tmp_path))
    (tmp_path / rename.MARK).write_text("ключ профиля «x»\n")
    monkeypatch.setattr(rename, "move_dirs", lambda *a: [])
    calls = []
    for name in ("move_keys", "move_portal_keys", "move_gnome_keys", "move_autostart"):
        monkeypatch.setattr(rename, name, lambda *a, n=name: calls.append(n) or ([], True))
    monkeypatch.setattr(rename, "_profiles", lambda: [])
    rename.migrate()
    assert len(calls) == 4
