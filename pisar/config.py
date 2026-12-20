"""Настройки Гига Голоса: ~/.config/giga-golos/config.toml.

Один словарь с настройками по умолчанию (DEFAULTS); файл хранит только то,
что отличается. Читаем tomllib, пишем своим маленьким сериализатором
(значения у нас простые: строки, числа, булевы, списки и таблицы профилей).

API-ключи в файл не пишутся: они в Secret Service (GNOME Keyring) через
secret-tool, а если его нет — в secrets.toml рядом с правами 0600.
"""
from __future__ import annotations

import copy
import os
import shutil
import subprocess
import tempfile
import fcntl
from contextlib import contextmanager

try:
    import tomllib
except ImportError:                      # Python 3.10 (Ubuntu 22.04)
    import tomli as tomllib              # type: ignore[no-redef]

from pisar import identity  # noqa: E402

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                          identity.SLUG)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.toml")
SECRETS_PATH = os.path.join(CONFIG_DIR, "secrets.toml")
DICTIONARY_PATH = os.path.join(CONFIG_DIR, "dictionary.toml")
DATA_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                        identity.SLUG)
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR") or ""
SOCKET_PATH = os.path.join(RUNTIME_DIR, f"{identity.SLUG}.sock") if RUNTIME_DIR else ""

APP_ID = identity.APP_ID

DEFAULTS: dict = {
    # ── диктовка
    "insert_mode": "paste",          # paste | type (type — только X11)
    "keep_on_clipboard": False,      # оставлять надиктованное в буфере
    "clipboard_restore_ms": 1500,    # через сколько вернуть прежний буфер после вставки
    "min_hold_ms": 400,
    "min_db": -35.0,
    "hotkey_mode": "auto",           # auto (держать, где можно) | toggle
    "drop_hesitations": True,        # убирать «э-э», «м-м»
    "simple_syntax": False,          # одно предложение — строчными и без точки
    "end_mark": "",                  # свой знак в конце диктовки, до 3 символов
    "dictionary": True,              # применять словарь замен
    "spoken_punctuation": True,      # «запятая», «новая строка» → знаки, если по смыслу это команда
    "show_overlay": True,
    "overlay_x": None,               # None — внизу по центру
    "overlay_y": None,
    "overlay_reset_position": True,  # каждая новая диктовка — плашка снова на своём месте
    "overlay_style": "sber",         # sber (тёмная, волны в градиенте Сбера) | classic
    "user_gender": "male",           # male | female: в каком роде Мозг пишет о самом авторе
    "keep_last_recording": False,    # last.wav в DATA_DIR
    "free_model_minutes": 0,         # выгружать модель после простоя, 0 — никогда
    "use_server": True,              # распознавать через запущенный pisar --serve
    "server_url": "http://127.0.0.1:8737",
    "voice_tail": True,              # после «стоп» дослушать, пока говорят
    "voice_tail_ms": 1200,           # после «стоп» ждём столько тишины в голосе
    "voice_tail_max_s": 8,           # дольше не ждём
    "duck_volume": True,             # приглушать звук на время записи
    "duck_percent": 25,
    # ── история (pisar/history.py)
    "history_persist": False,        # хранить после перезагрузки: ~/.local/state/giga-golos
    "history_max": 5000,             # больше записей не хранить, старые удаляются
    # ── Мозг
    "brain": "off",                  # off | local | server
    "brain_every_take": False,       # править каждую диктовку
    "brain_skip_short": True,        # короче 12 слов — без правки
    "brain_on_selection": True,      # выделенный текст + речь = команда над ним
    "brain_profile": "",             # имя активного профиля сервера
    "prompt_cleanup": "",            # свой промпт правки; пусто — встроенный
    "wake_words": ["голос", "гига голос"],  # обращения для команд; одно слово — только после паузы и перед просьбой
    "prompt_command": "",            # свой промпт для команды по обращению; пусто — встроенный
    "prompt_selection": "",          # свой промпт для выделенного; пусто — встроенный
    # Профили серверов: {"имя": {...}}. Ключ API хранится отдельно (secrets).
    "profiles": {},
}

PROFILE_DEFAULTS: dict = {
    "url": "",                       # базовый адрес OpenAI-совместимого API или полный …/chat/completions
    "model": "",
    "headers": {},                   # свои HTTP-заголовки
    "params": {},                    # доп. поля запроса: temperature, max_tokens …
    "timeout": 30,
    "reasoning_effort": True,        # слать reasoning_effort: "none" (до первой ошибки 400)
}


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(CONFIG_PATH, "rb") as f:
            cfg.update(tomllib.load(f))
    except FileNotFoundError:
        pass
    except (OSError, tomllib.TOMLDecodeError) as e:
        print(f"[настройки] не прочитал {CONFIG_PATH}: {e}", flush=True)
    for name, prof in list(cfg.get("profiles", {}).items()):
        cfg["profiles"][name] = {**PROFILE_DEFAULTS, **prof}
    return cfg


def save(cfg: dict) -> None:
    """Пишет только отличия от DEFAULTS, атомарно."""
    diff = {k: v for k, v in cfg.items() if k in DEFAULTS and v != DEFAULTS[k] and v is not None}
    os.makedirs(CONFIG_DIR, exist_ok=True)
    text = dumps(diff)
    # Свой временный файл у каждого писателя: демон, плашка и окно настроек
    # могут сохранять одновременно.
    fd, tmp = tempfile.mkstemp(dir=CONFIG_DIR, prefix=".config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, CONFIG_PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextmanager
def _locked():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(os.path.join(CONFIG_DIR, ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def update(**changes) -> dict:
    """Поменять несколько ключей, не затирая чужие: прочитать с диска, поправить, записать —
    под блокировкой, чтобы два процесса не потеряли изменения друг друга."""
    with _locked():
        cfg = load()
        cfg.update(changes)
        save(cfg)
        return cfg


def mtime() -> float:
    try:
        return os.path.getmtime(CONFIG_PATH)
    except OSError:
        return 0.0


# ── маленький TOML-сериализатор

def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        out = []
        for ch in v:
            if ch == "\\":
                out.append("\\\\")
            elif ch == '"':
                out.append('\\"')
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\t":
                out.append("\\t")
            elif ord(ch) < 0x20 or ord(ch) == 0x7f:
                out.append(f"\\u{ord(ch):04x}")   # \r из Windows и прочие управляющие
            else:
                out.append(ch)
        return '"' + "".join(out) + '"'
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v if x is not None) + "]"
    if isinstance(v, dict):
        # null из JSON-параметров в TOML не записать — такой ключ просто пропускаем
        return "{" + ", ".join(f"{_key(k)} = {_value(x)}" for k, x in v.items() if x is not None) + "}"
    raise TypeError(f"не умею писать {type(v).__name__} в TOML")


def _key(k: str) -> str:
    return k if k.replace("_", "").replace("-", "").isalnum() and k.isascii() else _value(k)


def dumps(data: dict) -> str:
    lines, tables = [], []
    for k, v in data.items():
        if isinstance(v, dict) and v and all(isinstance(x, dict) for x in v.values()):
            tables.append((k, v))
        else:
            lines.append(f"{_key(k)} = {_value(v)}")
    out = "\n".join(lines) + ("\n" if lines else "")
    for k, sub in tables:
        for name, table in sub.items():
            out += f"\n[{_key(k)}.{_key(name)}]\n"
            out += "".join(f"{_key(kk)} = {_value(vv)}\n" for kk, vv in table.items())
    return out


# ── ключи API

def _secret_tool() -> bool:
    return bool(shutil.which("secret-tool"))


def get_key(profile: str) -> str:
    if _secret_tool():
        r = subprocess.run(["secret-tool", "lookup", "app", APP_ID, "profile", profile],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout:
            return r.stdout.strip()
    try:
        with open(SECRETS_PATH, "rb") as f:
            return tomllib.load(f).get(profile, "")
    except (OSError, tomllib.TOMLDecodeError):
        return ""


def set_key(profile: str, key: str) -> None:
    if _secret_tool():
        if key:
            r = subprocess.run(["secret-tool", "store", "--label", f"{identity.APP_NAME}: {profile}",
                                "app", APP_ID, "profile", profile], input=key, text=True)
        else:
            r = subprocess.run(["secret-tool", "clear", "app", APP_ID, "profile", profile])
        if r.returncode == 0:
            _file_key(profile, "")   # не держать копию в файле
            return
    _file_key(profile, key)


def _file_key(profile: str, key: str) -> None:
    try:
        with open(SECRETS_PATH, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        data = {}
    if key:
        data[profile] = key
    elif profile in data:
        del data[profile]
    else:
        return
    os.makedirs(CONFIG_DIR, exist_ok=True)
    fd = os.open(SECRETS_PATH + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(dumps(data))
    os.replace(SECRETS_PATH + ".tmp", SECRETS_PATH)


# ── словарь замен: [replace] "гитхаб" = "GitHub"

def _load_dictionary_file(path: str | None = None, strict: bool = False) -> dict:
    """Нет файла — пусто. Не читается или битый — пусто с сообщением,
    а со strict — исключение (запись должна знать, что файл есть, но не прочитан)."""
    path = path or DICTIONARY_PATH
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as e:
        if strict:
            raise
        print(f"[словарь] не прочитал {path}: {e}", flush=True)
        return {}


def load_dictionary() -> dict:
    """Замены «всегда»: делаются без Мозга, по целым словам."""
    return dict(_load_dictionary_file().get("replace", {}))


def load_context_dictionary() -> dict:
    """Замены «по смыслу»: сами не делаются, только подсказываются Мозгу —
    он видит фразу целиком и решает, «питон» тут язык или змея."""
    return dict(_load_dictionary_file().get("context", {}))


def _dictionary_size(path: str | None = None) -> int | None:
    """Сколько записей в словаре; нет файла — 0; есть, но не читается или битый — None."""
    try:
        d = _load_dictionary_file(path, strict=True)
    except Exception:  # noqa: BLE001
        return None
    return sum(len(v) for v in d.values() if isinstance(v, dict))


def save_dictionary(pairs: dict, context: dict | None = None, allow_empty: bool = False) -> None:
    """Записать словарь. Пустой поверх непустого — только с allow_empty («Очистить словарь»):
    иначе это почти наверняка ошибка, и словарь пользователя не должен пропасть молча.
    Если записей становится меньше, прежний файл сохраняется в dictionary.toml.bak — но
    .bak с бо́льшим числом записей не затирается: иначе серия урезаний съела бы и копию.
    Битый (не читается) прежний файл перед записью всегда копируется в
    dictionary.toml.broken-<время>: в нём могли быть записи, которые человек поправит руками."""
    import time
    old = _dictionary_size() if os.path.exists(DICTIONARY_PATH) else 0
    new = len(pairs) + len(context or {})
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if old is None:
        broken = DICTIONARY_PATH + ".broken-" + time.strftime("%Y%m%d-%H%M%S")
        n = 1
        while os.path.exists(broken):
            broken = f"{DICTIONARY_PATH}.broken-{time.strftime('%Y%m%d-%H%M%S')}-{n}"
            n += 1
        shutil.copy2(DICTIONARY_PATH, broken)   # не вышло — исключение, файл не тронут
        print(f"[словарь] {DICTIONARY_PATH} не читается, копия — {broken}", flush=True)
        old = 0
    if old and not new and not allow_empty:
        raise ValueError("пустой словарь не записан поверх непустого — чтобы очистить, "
                         "нажмите «Очистить словарь»")
    if old > new:
        bak = DICTIONARY_PATH + ".bak"
        in_bak = _dictionary_size(bak) if os.path.exists(bak) else 0
        if in_bak is None or in_bak <= old:
            shutil.copy2(DICTIONARY_PATH, bak)
    tmp = DICTIONARY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# Гига Голос: словарь замен. Слева — как распознаётся, справа — как писать.\n"
                "# Регистр слева не важен, заменяются целые слова и фразы.\n"
                "# [context] — только по смыслу: подсказка Мозгу, без Мозга не заменяется.\n\n[replace]\n")
        f.writelines(f"{_value(k)} = {_value(v)}\n" for k, v in pairs.items())
        if context:
            f.write("\n[context]\n")
            f.writelines(f"{_value(k)} = {_value(v)}\n" for k, v in context.items())
    os.replace(tmp, DICTIONARY_PATH)
