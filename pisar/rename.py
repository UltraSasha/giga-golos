"""Перенос данных прежней установки «Гига Писарь» на новое имя «Гига Голос».

Вызывается в начале каждого запуска (демон, окна, первый запуск) и ничего не
делает, если переносить нечего. Переносит:
- папки ~/.config, ~/.local/share (окружение и модель), ~/.local/state, ~/.cache;
- историю до перезагрузки в $XDG_RUNTIME_DIR;
- ключи API в связке ключей (атрибут app);
- выбранные клавиши: из привязки портала GNOME в hotkey.conf, старая привязка снимается;
- свои сочетания GNOME (GNOME 42–47) — старые убираются, новые заведёт демон;
- автозапуск: старая служба выключается, новая включается.
Чужое не трогает. Если новая папка уже есть, из старой переезжает то, чего в новой
нет; совпадающее остаётся в старой (в новой ничего не затирается).
Каждый шаг, кроме папок, отмечается выполненным, только если он точно закончен;
не вышло (связка ключей заперта, нет D-Bus…) — повторится при следующем запуске.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

from pisar import identity

OLD, NEW = identity.OLD_SLUG, identity.SLUG


def _bases(env: dict) -> list[str]:
    home = env.get("HOME") or os.path.expanduser("~")
    return [env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"),
            env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"),
            env.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state"),
            env.get("XDG_CACHE_HOME") or os.path.join(home, ".cache")]


def _log(msg: str) -> None:
    print(f"[перенос] {msg}", file=sys.stderr, flush=True)


def _merge(old: str, new: str) -> int:
    """Перенести из old в new то, чего в new нет; совпадающее оставить в old.
    Опустевшую old удалить. → сколько элементов перенесено."""
    moved = 0
    for name in os.listdir(old):
        src, dst = os.path.join(old, name), os.path.join(new, name)
        if os.path.lexists(dst):
            continue                               # есть в обеих: новое не трогаем
        try:
            os.rename(src, dst)
            moved += 1
        except FileNotFoundError:
            pass                                   # перенёс другой процесс
    try:
        os.rmdir(old)
    except OSError:
        pass                                       # осталось совпадающее или уже нет
    return moved


def _move_dir(old: str, new: str) -> str | None:
    if not os.path.isdir(old) or os.path.islink(old):
        return None
    if not os.path.exists(new):
        try:
            os.rename(old, new)                    # та же файловая система: мгновенно
            return f"{old} → {new}"
        except FileNotFoundError:
            return None                            # другой процесс успел раньше
        except OSError:
            if not os.path.isdir(new):             # новую успели создать — сольём
                raise
    if os.path.islink(new) or not os.path.isdir(new):
        return None
    n = _merge(old, new)
    return f"{old} → {new} ({n} шт.)" if n else None


def move_dirs(env: dict | None = None) -> list[str]:
    """Папки giga-pisar → giga-golos; новая уже есть — сливаем. → что перенесено.
    В ~/.local/share так целиком переезжают venv/ и model/, если их в новой нет."""
    env = os.environ if env is None else env
    done = []
    for base in _bases(env):
        old, new = os.path.join(base, OLD), os.path.join(base, NEW)
        try:
            what = _move_dir(old, new)
            if what:
                done.append(what)
        except Exception as e:  # noqa: BLE001
            _log(f"{old}: {e}")
    run = env.get("XDG_RUNTIME_DIR")
    if run:
        old = os.path.join(run, f"{OLD}-history.jsonl")
        new = os.path.join(run, f"{NEW}-history.jsonl")
        try:
            if os.path.isfile(old) and not os.path.exists(new):
                os.rename(old, new)
                done.append(f"{old} → {new}")
        except FileNotFoundError:
            pass
        except OSError as e:
            _log(f"{old}: {e}")
    return done


def _secret(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["secret-tool", *args], input=stdin, capture_output=True,
                              text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None


def _lookup(app_id: str, name: str):
    """→ (ключ или "", ответ окончательный). Код 1 без stderr — ключа нет;
    таймаут, ошибка со stderr (заперто, нет D-Bus) — не знаем, спросим потом."""
    r = _secret(["lookup", "app", app_id, "profile", name])
    if r is None:
        return "", False
    if r.returncode == 0:
        return r.stdout.strip(), True
    return "", not (r.stderr or "").strip()


def move_keys(profiles: list[str] | None) -> tuple[list[str], bool]:
    """Ключи API из связки: app=старый id → app=новый id. → (что перенесено, шаг закончен).
    Без secret-tool закончен сразу: ключи тогда в secrets.toml, а он переезжает с папкой."""
    if not shutil.which("secret-tool"):
        return [], True
    if profiles is None:
        return [], False                           # профили не прочитались
    done, final = [], True
    for name in profiles:
        new, ok = _lookup(identity.APP_ID, name)
        if not ok:
            final = False
            continue
        if new:
            continue                               # уже есть под новым именем
        key, ok = _lookup(identity.OLD_APP_ID, name)
        if not ok:
            final = False
            continue
        if not key:
            continue
        stored = _secret(["store", "--label", f"{identity.APP_NAME}: {name}",
                          "app", identity.APP_ID, "profile", name], stdin=key)
        if stored and stored.returncode == 0:
            _secret(["clear", "app", identity.OLD_APP_ID, "profile", name])
            done.append(f"ключ профиля «{name}»")
        else:
            final = False
    return done, final


def _portal_path(app_id: str) -> str:
    return f"/org/gnome/settings-daemon/global-shortcuts/{app_id}/"


def move_portal_keys(config_dir: str) -> tuple[list[str], bool]:
    """Клавиши, привязанные порталом старому приложению, → пожелание в hotkey.conf
    (портал спросит разрешение заново уже для нового имени), старая привязка снимается.
    → (что перенесено, шаг закончен). Без dconf закончен: это не GNOME."""
    if not shutil.which("dconf"):
        return [], True
    try:
        r = subprocess.run(["dconf", "read", _portal_path(identity.OLD_APP_ID) + "shortcuts"],
                           capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return [], False
    if r.returncode != 0:
        return [], False
    out = r.stdout or ""
    if not out.strip():
        return [], True
    from pisar import ui_common
    found = ui_common.parse_portal_dump(out)
    conf = os.path.join(config_dir, "hotkey.conf")
    have = ""
    try:
        with open(conf, encoding="utf-8") as f:
            have = f.read()
    except OSError:
        pass
    wish = {}
    if found.get("dictate") and not re.search(r"^PISAR_WAYLAND_KEY=", have, re.M):
        wish["PISAR_WAYLAND_KEY"] = ui_common.to_portal(found["dictate"])
    if found.get("dictate-send") and not re.search(r"^PISAR_WAYLAND_SEND=", have, re.M):
        wish["PISAR_WAYLAND_SEND"] = ui_common.to_portal(found["dictate-send"])
    if wish:
        os.makedirs(config_dir, exist_ok=True)
        with open(conf, "a", encoding="utf-8") as f:
            if have and not have.endswith("\n"):
                f.write("\n")
            f.writelines(f"{k}={v}\n" for k, v in wish.items())
    # Пожелание уже записано: повтор после неудачного reset его не задвоит.
    reset = subprocess.run(["dconf", "reset", "-f", _portal_path(identity.OLD_APP_ID)],
                           capture_output=True, timeout=3, check=False)
    return [f"клавиши портала {found}"], reset.returncode == 0


def move_gnome_keys() -> tuple[list[str], bool]:
    """Нет сочетаний GNOME (не GNOME, нет gsettings) — шаг закончен: убирать нечего.
    Ошибка — повторим."""
    try:
        from pisar import gnome_keys
        if not gnome_keys.available():
            return [], True
        return (["свои сочетания GNOME"] if gnome_keys.remove_old() else []), True
    except Exception as e:  # noqa: BLE001
        _log(f"сочетания GNOME: {e}")
        return [], False


def move_autostart(env: dict | None = None) -> tuple[list[str], bool]:
    """Была включена старая служба автозапуска — включить новую и выключить старую.
    Сначала новую: не включилась — старую не трогаем, и шаг повторится в другой раз
    (иначе по отсутствию старой уже не узнать, что автозапуск был нужен)."""
    env = os.environ if env is None else env
    home = env.get("HOME") or os.path.expanduser("~")
    user = os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "systemd", "user")
    old_unit = f"app-{identity.OLD_APP_ID}@autostart.service"
    wants = [os.path.join(user, d, old_unit)
             for d in ("graphical-session.target.wants", "default.target.wants")]
    if not any(os.path.lexists(w) for w in wants):
        return [], True
    try:
        from pisar import autostart
        autostart.set_enabled(True)
    except Exception as e:  # noqa: BLE001
        _log(f"автозапуск не включился: {e}")
        return [], False
    subprocess.run(["systemctl", "--user", "disable", old_unit], capture_output=True,
                   timeout=15, check=False)
    for w in wants:
        if os.path.lexists(w):
            os.unlink(w)
    # Свой шаблон старой службы (install.sh, разработка) больше не нужен.
    tmpl = os.path.join(user, f"app-{identity.OLD_APP_ID}@.service")
    try:
        with open(tmpl, encoding="utf-8") as f:
            if identity.OLD_APP_NAME in f.read():
                os.unlink(tmpl)
    except OSError:
        pass
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=15,
                   check=False)
    return ["автозапуск"], True


MARK = ".renamed-from-giga-pisar"
STEPS = ("keys", "portal", "gnome_keys", "autostart")


def _read_mark(path: str) -> set[str]:
    """Какие шаги уже закончены. Отметка прежнего вида (просто текст) ставилась и после
    неудачи — тогда все шаги проходят ещё раз: они повторяемы."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set()
    steps = data.get("done") if isinstance(data, dict) else None
    return {s for s in steps if isinstance(s, str)} if isinstance(steps, list) else set()


def _write_mark(path: str, steps: set[str], done: list[str]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"done": sorted(steps), "moved": done}, f, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        _log(f"отметка не записалась: {e}")


def migrate() -> list[str]:
    """Всё сразу; ошибки не роняют запуск. → что перенесено (пусто — нечего было).
    В папке настроек — отметка со списком законченных шагов; их больше не проверяем,
    незаконченные повторяются при следующем запуске."""
    done: list[str] = []
    # Папки проверяем всегда (это несколько stat): если однажды перенос прервался
    # на полпути, оставшееся переедет при следующем запуске, а не скачается заново.
    try:
        done += move_dirs()
    except Exception as e:  # noqa: BLE001
        _log(str(e))
    mark = os.path.join(_config_dir(), MARK)
    finished = _read_mark(mark)
    todo = [s for s in STEPS if s not in finished]
    if todo:
        steps = {
            "keys": lambda: move_keys(_profiles()),
            "portal": lambda: move_portal_keys(_config_dir()),
            "gnome_keys": lambda: move_gnome_keys(),
            "autostart": lambda: move_autostart(),
        }
        for name in todo:
            try:
                what, final = steps[name]()
            except Exception as e:  # noqa: BLE001
                _log(f"{name}: {e}")
                continue
            done += what
            if final:
                finished.add(name)
            else:
                _log(f"{name}: не закончен, повторю при следующем запуске")
        _write_mark(mark, finished, done)
    if done:
        _log(f"{identity.OLD_APP_NAME} → {identity.APP_NAME}: " + "; ".join(done))
    return done


def _config_dir() -> str:
    from pisar import config
    return config.CONFIG_DIR


def _profiles() -> list[str] | None:
    """Имена профилей; None — настройки не прочитались (ключи перенесём в другой раз)."""
    from pisar import config
    try:
        return list(config.load().get("profiles", {}))
    except Exception:  # noqa: BLE001
        return None


if __name__ == "__main__":
    migrate()
