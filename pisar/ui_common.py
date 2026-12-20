"""Общее для окон на GTK4 и на GTK3 — всё, что не виджеты.

Связь с демоном, названия клавиш, профили Мозга, словарь, сохранение только
изменённых настроек. Модуль не импортирует gi: его можно проверять тестами
и подключать к окнам любой версии GTK.
"""
from __future__ import annotations

import copy
import json
import os
import re
import socket
import subprocess
import sys

from pisar import config, identity
from pisar.config import tomllib

DAEMON_ID = config.APP_ID
REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STARTER_PATH = os.path.join(REPO_DIR, "assets", "dictionary-starter.toml")
PORTAL_DCONF = f"/org/gnome/settings-daemon/global-shortcuts/{DAEMON_ID}/shortcuts"
SHORTCUTS = (("dictate", "Диктовка"), ("dictate-send", "Диктовка и Enter"))
MODIFIER_KEYS = {"Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R",
                 "Super_L", "Super_R", "Meta_L", "Meta_R", "ISO_Level3_Shift"}

# Названия клавиш XKB по-человечески; остальные показываем как есть.
KEY_NAMES = {
    "Control_R": "правый Ctrl", "Control_L": "левый Ctrl",
    "Alt_R": "правый Alt", "Alt_L": "левый Alt",
    "Shift_R": "правый Shift", "Shift_L": "левый Shift",
    "Super_R": "правый Super", "Super_L": "Super",
    "Caps_Lock": "Caps Lock", "Scroll_Lock": "Scroll Lock", "Pause": "Pause",
    "space": "Пробел", "Return": "Enter",
}
MOD_NAMES = {"Control": "Ctrl", "Primary": "Ctrl", "Alt": "Alt", "Shift": "Shift", "Super": "Super"}


# ── демон

def ask(req: dict, timeout: float = 1.0):
    """Один запрос к демону; None, если демон недоступен."""
    if not config.SOCKET_PATH:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(config.SOCKET_PATH)
            s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        return json.loads(data.decode("utf-8")) if data.strip() else {}
    except (OSError, ValueError):
        return None


def notify_daemon() -> None:
    """Сказать демону перечитать настройки; не запущен — не страшно."""
    ask({"cmd": "reload"}, timeout=0.5)


def clean_env() -> dict:
    """Чистое окружение: окно может быть запущено из среды со «своими» библиотеками
    (snap, venv), с которыми GTK падает. Берём только нужное."""
    keep = ("HOME", "USER", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
            "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS", "LANG",
            "PISAR_UI")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("LC_")})
    env["PATH"] = "/usr/local/bin:/usr/bin:/bin:" + os.path.expanduser("~/.local/bin")
    return env


def spawn(cmd, cwd=None) -> bool:
    """Запустить отдельный процесс, не привязанный к окну; True, если запустился."""
    try:
        subprocess.Popen(cmd, cwd=cwd, env=clean_env(), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        return True
    except OSError as e:
        print(f"[окно] не запустил {cmd[0]}: {e}", file=sys.stderr, flush=True)
        return False


def lazy(name):
    """Модуль может отсутствовать — окно всё равно должно жить."""
    try:
        return __import__(f"pisar.{name}", fromlist=["x"])
    except Exception as e:  # noqa: BLE001
        print(f"[окно] нет модуля {name}: {e}", file=sys.stderr, flush=True)
        return None


def launcher() -> str | None:
    """Обёртка запуска диктовки: указанная явно, из пакета, из install.sh; последними —
    прежние имена pisar-hotkey (старые установки, до переименования в Гига Голос)."""
    for path in (os.environ.get("PISAR_LAUNCHER"),
                 f"/usr/bin/{identity.SLUG}-daemon", f"/usr/local/bin/{identity.SLUG}-daemon",
                 "/usr/bin/pisar-hotkey", "/usr/local/bin/pisar-hotkey"):
        if path and os.access(path, os.X_OK):
            return path
    return None


def start_daemon() -> bool:
    """Запустить диктовку: через службу автозапуска, иначе напрямую. Блокирует до 15 с."""
    try:
        if subprocess.run(["systemctl", "--user", "start", f"app-{DAEMON_ID}@autostart.service"],
                          capture_output=True, timeout=15, env=clean_env()).returncode == 0:
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    path = launcher()
    return bool(path) and spawn(["setsid", "-f", path])


def settings_cmd() -> list:
    """Команда открытия окна настроек — того же оформления, что и текущее окно."""
    return ["/usr/bin/python3", "-m", "pisar.launch", "settings"]


def recent_history(limit: int = 30) -> list:
    """Последние записи истории в том же виде, что status["history"] демона."""
    from pisar import history
    try:
        items = history.recent(limit)
    except OSError:
        return []
    return [{"time": history.short_label(e["t"]), "t": e["t"], "text": e["text"]} for e in items]


def history_cmd() -> list:
    """Команда открытия окна «История» — того же оформления, что и текущее окно."""
    return ["/usr/bin/python3", "-m", "pisar.launch", "history"]


# ── клавиши

def accel_parts(accel: str) -> tuple[list, str]:
    return re.findall(r"<(\w+)>", accel), accel.split(">")[-1]


def human(accel: str, sep: str = " + ") -> str:
    """«<Alt>Control_R» → «Alt + правый Ctrl»."""
    if not accel:
        return "не назначена"
    mods, base = accel_parts(accel)
    return sep.join([MOD_NAMES.get(m, m) for m in mods] + [KEY_NAMES.get(base, base)])


def to_portal(accel: str) -> str:
    """«<Alt>Control_R» → «ALT+Control_R» (так портал ждёт предпочитаемую клавишу)."""
    mods, base = accel_parts(accel)
    names = {"Control": "CTRL", "Primary": "CTRL", "Alt": "ALT", "Shift": "SHIFT", "Super": "LOGO"}
    return "+".join([names.get(m, m.upper()) for m in mods] + [base])


def is_lone_modifier(accel: str) -> bool:
    return accel_parts(accel)[1] in MODIFIER_KEYS


def accel_problem(accel: str, backend: str, sid: str = "") -> str:
    """Почему сочетание нельзя назначить; пустая строка — можно."""
    if backend != "gnome":
        return ""
    if is_lone_modifier(accel):
        return ("На этой версии GNOME клавиша должна быть с буквой, цифрой или F-клавишей, "
                "например F9 или Ctrl+Alt+Пробел")
    gk = lazy("gnome_keys")
    taken = gk.conflict(accel) if gk else None
    return f"Сочетание уже занято: {taken}" if taken else ""


def parse_portal_dump(out: str) -> dict[str, str]:
    """Значение dconf портала → {"dictate": "<Alt>Control_R", ...}."""
    found = {}
    for sid, _ in SHORTCUTS:
        m = re.search(r"\('" + re.escape(sid) + r"',\s*\{'shortcuts':\s*<\[\s*'([^']+)'", out)
        if m:
            found[sid] = m.group(1)
    return found


def portal_hotkeys() -> dict[str, str]:
    try:
        out = subprocess.run(["dconf", "read", PORTAL_DCONF], capture_output=True, text=True,
                             timeout=2, env=clean_env()).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return parse_portal_dump(out)


def hotkey_backend(status: dict | None = None) -> str:
    """Чем ловится клавиша: portal | gnome (своё сочетание GNOME) | x11.
    Знает демон; если он не ответил — догадываемся по сеансу."""
    if status and status.get("hotkey_backend"):
        return status["hotkey_backend"]
    if os.environ.get("XDG_SESSION_TYPE") == "x11":
        return "x11"
    gk = lazy("gnome_keys")
    if gk and not portal_hotkeys() and gk.current():
        return "gnome"
    return "portal"


def current_hotkeys(backend: str | None = None) -> dict[str, str]:
    backend = backend or hotkey_backend()
    if backend == "gnome":
        gk = lazy("gnome_keys")
        return gk.current() if gk else {}
    return portal_hotkeys()


def hotkey_name(backend: str | None = None) -> str:
    """Клавиша диктовки для фразы «Готов — нажмите …»."""
    accel = current_hotkeys(backend).get("dictate")
    return human(accel, "+") if accel else "горячую клавишу"


MODE_TITLE = "Запись без удержания клавиши"
MODE_SUB = ("Включено: первое нажатие начинает запись, второе заканчивает. "
            "Выключено: держите клавишу, пока говорите, — отпустили, и текст "
            "вставится. Короткое нажатие и так включает запись без удержания; "
            "одиночный модификатор (правый Ctrl) всегда работает без удержания.")
MODE_GNOME = ("На этой версии GNOME клавишу нажимают один раз, чтобы начать запись, "
              "и второй раз, чтобы закончить: GNOME не сообщает об отпускании клавиши. "
              "Остановить запись можно и крестиком на плашке.")


def key_row_subtitle(backend: str) -> str:
    """Пояснение у строки «Клавиша диктовки» для текущего способа."""
    if backend == "gnome":
        return ("Нажмите кнопку и новое сочетание, например F9 или Ctrl+Alt+Пробел. "
                "Оно сразу появится в «Настройки → Клавиатура → Свои сочетания».")
    if backend == "x11":
        return "Клавиша задаётся в hotkey.conf; кнопка откроет выбор."
    return ("Нажмите кнопку и новое сочетание — любое, можно одну клавишу. "
            "GNOME попросит подтвердить его в своём окне.")


def rebind_in_app(status: dict | None) -> bool:
    """Открывать своё окно выбора клавиш (GNOME под Wayland и диктовка запущена)."""
    return ("GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "")
            and os.environ.get("XDG_SESSION_TYPE") != "x11" and status is not None)


def save_hotkeys(values: dict[str, str]) -> tuple[bool, str]:
    """values: {"dictate": "<Control><Alt>space", ...} в записи GTK.
    → (успех, что сказать пользователю)."""
    reply = ask({"cmd": "set_hotkeys", **{sid: v for sid, v in values.items()}}, timeout=3)
    if reply and reply.get("ok"):
        return True, reply.get("message") or "Подтвердите новую клавишу в окне GNOME"
    return False, f"Не получилось: {(reply or {}).get('error') or 'диктовка не ответила'}"


def rebind_fallback() -> list:
    """Команда смены клавиши вне GNOME/Wayland: giga-golos-daemon --rebind или параметры GNOME."""
    hk = launcher()
    venv_py = os.path.join(REPO_DIR, ".venv", "bin", "python")
    script = os.path.join(REPO_DIR, "hotkey.py")
    if hk:
        return [hk, "--rebind"]
    if os.path.exists(venv_py) and os.path.exists(script):
        return [venv_py, script, "--rebind"]
    return ["gnome-control-center", "keyboard"]


# ── Мозг

def brain_items(cfg: dict, has_local: bool) -> tuple[list, list]:
    """Пункты выбора источника: ([(brain, profile)], [подписи])."""
    names = list(cfg.get("profiles", {}))
    items = [("off", ""), ("local", "")] + [("server", n) for n in names]
    labels = ["Выключен", "На этом компьютере"] + names
    return items, labels


def brain_index(items: list, status_or_cfg: dict) -> int:
    brain = status_or_cfg.get("brain", "off")
    prof = status_or_cfg.get("profile", status_or_cfg.get("brain_profile", ""))
    want = (brain, prof if brain == "server" else "")
    return items.index(want) if want in items else 0


def brain_label(status: dict) -> str:
    brain = status.get("brain", "off")
    return {"off": "Мозг выключен: текст вставляется как услышан",
            "local": "Мозг: на этом компьютере"}.get(brain, f"Мозг: {status.get('profile') or 'сервер'}")


def select_brain(item: tuple, ask_fn=ask) -> None:
    """Сказать демону новый источник; профиль — раньше brain, чтобы переключиться сразу."""
    kind, name = item
    if kind == "server":
        ask_fn({"cmd": "set", "key": "brain_profile", "value": name})
    ask_fn({"cmd": "set", "key": "brain", "value": kind})


def has_local_brain() -> bool:
    lb = lazy("local_brain")
    try:
        return bool(lb and lb.downloaded())
    except Exception:  # noqa: BLE001
        return False


def headers_text(headers: dict) -> str:
    return "\n".join(f"{k}: {v}" for k, v in (headers or {}).items())


def parse_headers(text: str) -> dict:
    h = {}
    for line in text.splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip():
            h[k.strip()] = v.strip()
    return h


def params_text(params: dict) -> str:
    return json.dumps(params, ensure_ascii=False, indent=2) if params else ""


def parse_params(text: str) -> tuple[dict | None, str]:
    """→ (параметры, ошибка). Плохой JSON не сохраняется."""
    text = text.strip()
    try:
        val = json.loads(text) if text else {}
        if not isinstance(val, dict):
            raise ValueError("нужен объект {…}")
    except ValueError as e:
        return None, f"Ошибка JSON: {e}"
    return val, ""


def builtin_prompt(key: str) -> str:
    from pisar import brain
    return {"prompt_cleanup": brain.CLEANUP_PROMPT_RU, "prompt_command": brain.COMMAND_PROMPT,
            "prompt_selection": brain.SELECTION_PROMPT}[key]


HISTORY_KEYS = ("history_persist", "history_max")
HISTORY_PERSIST_TITLE = "Хранить историю после перезагрузки"
HISTORY_PERSIST_SUB = ("Иначе история живёт до перезагрузки компьютера. "
                       f"Хранится только у вас: ~/.local/state/{identity.SLUG}")
HISTORY_CLEAR_BODY = "Удалятся все диктовки из истории. Вернуть их будет нельзя."


def clear_history() -> str:
    """Очистить историю; → сообщение для пользователя."""
    from pisar import history
    try:
        history.clear()
    except OSError as e:
        return f"Не удалось очистить историю: {e}"
    return "История очищена"


WAKE_WORDS_TITLE = "Обращения"
WAKE_WORDS_HINT = ("Через запятую. Одно слово срабатывает только после паузы и перед просьбой "
                   "(«Голос, переведи…»), несколько слов — всегда.")


def wake_words_text(words) -> str:
    """Список обращений из настроек → строка для поля ввода."""
    if isinstance(words, str):
        return words
    return ", ".join(w for w in (words or []) if isinstance(w, str))


def parse_wake_words(text: str) -> list[str]:
    """Строка из поля ввода → список обращений для wake_words (как его поймёт Мозг)."""
    from pisar import brain
    return brain.normalize_wake_words(text)


class Settings:
    """Настройки в окне: правится self.cfg, на диск уходят только отличия от того,
    что было прочитано, иначе затёрли бы то, что за это время поменяли демон и трей."""

    def __init__(self):
        self.cfg = config.load()
        self.base = copy.deepcopy(self.cfg)
        self.pending_key = None    # (профиль, ключ API) — в связку ключей при сохранении
        self.clearing = False      # «Очистить словарь»: разрешить записать пустой словарь

    def profiles(self) -> dict:
        return self.cfg.setdefault("profiles", {})

    def flush(self, dictionary: tuple | None = None) -> None:
        """dictionary: (всегда, по смыслу) — сохранить словарь. Исключения — наружу."""
        changes = {k: v for k, v in self.cfg.items() if self.base.get(k) != v}
        if changes:
            config.update(**copy.deepcopy(changes))
        self.base = copy.deepcopy(self.cfg)
        if set(changes) & set(HISTORY_KEYS):
            # Хранение включили или выключили — перенести записи сразу, а не при следующей диктовке.
            from pisar import history
            history.apply_settings(self.cfg)
        if dictionary is not None:
            config.save_dictionary(*dictionary, allow_empty=self.clearing)
            self.clearing = False
        if self.pending_key:
            name, key = self.pending_key
            self.pending_key = None
            config.set_key(name, key)

    def source_index(self) -> int:
        names = list(self.profiles())
        b = self.cfg["brain"]
        if b == "server" and self.cfg["brain_profile"] in names:
            return 2 + names.index(self.cfg["brain_profile"])
        return 1 if b == "local" else 0

    def set_source(self, i: int) -> None:
        names = list(self.profiles())
        if i >= 2 and i - 2 < len(names):
            self.cfg["brain"], self.cfg["brain_profile"] = "server", names[i - 2]
        else:
            self.cfg["brain"] = "local" if i == 1 else "off"

    def profile(self, name: str | None) -> dict:
        return {**config.PROFILE_DEFAULTS, **(self.profiles().get(name) or {})} if name \
            else dict(config.PROFILE_DEFAULTS)

    def add_profile(self, name: str) -> str:
        """→ ошибка или пустая строка."""
        if not name or name in self.profiles():
            return "Имя пустое или уже занято"
        self.profiles()[name] = dict(config.PROFILE_DEFAULTS, headers={}, params={})
        return ""

    def rename_profile(self, old: str, new: str) -> str:
        if not new or new == old or new in self.profiles():
            return "Имя пустое или уже занято"
        self.cfg["profiles"] = {(new if k == old else k): v for k, v in self.profiles().items()}
        key = config.get_key(old)
        if key:
            config.set_key(new, key)
            config.set_key(old, "")
        if self.cfg["brain_profile"] == old:
            self.cfg["brain_profile"] = new
        return ""

    def delete_profile(self, name: str) -> None:
        del self.profiles()[name]
        config.set_key(name, "")
        if self.cfg["brain_profile"] == name:
            self.cfg["brain_profile"] = ""
            if self.cfg["brain"] == "server":
                self.cfg["brain"] = "off"


# ── словарь

def dictionary_rows() -> list[tuple[str, str, bool]]:
    """[(как распознаётся, как писать, по смыслу)] из словаря пользователя."""
    rows = [(k, v, False) for k, v in config.load_dictionary().items()]
    rows += [(k, v, True) for k, v in config.load_context_dictionary().items()]
    return rows


def starter_rows(path: str = STARTER_PATH) -> list[tuple[str, str, bool]]:
    """Готовый словарь; OSError/TOMLDecodeError — наружу."""
    with open(path, "rb") as f:
        data = tomllib.load(f)
    rows = []
    for section, ctx in (("replace", False), ("context", True)):
        rows += [(k, v, ctx) for k, v in data.get(section, {}).items()]
    return rows


def new_rows(existing_keys, rows) -> list[tuple[str, str, bool]]:
    """Записи из rows, которых ещё нет (без учёта регистра и пробелов по краям)."""
    have = {k.strip().lower() for k in existing_keys}
    out = []
    for k, v, ctx in rows:
        if k.strip().lower() not in have:
            have.add(k.strip().lower())
            out.append((k, v, ctx))
    return out


def dict_pairs(rows) -> tuple[dict, dict]:
    """[(ключ, значение, по смыслу)] → (всегда, по смыслу); пустые ключи пропускаются."""
    always, context = {}, {}
    for k, v, ctx in rows:
        if k.strip():
            (context if ctx else always)[k.strip()] = v
    return always, context


def row_matches(query: str, key: str, value: str) -> bool:
    q = query.strip().lower()
    return not q or q in key.lower() or q in value.lower()
