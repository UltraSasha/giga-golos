"""История диктовок: один файл JSON Lines, строка — {"t": ISO-время, "text": текст}.

Пишет демон (append), читают и правят главное окно, окно «История», настройки
и трей. Модуль не импортирует gi: его проверяют тестами и подключают к окнам
любой версии GTK.

Где лежит файл:
- по умолчанию $XDG_RUNTIME_DIR/giga-golos-history.jsonl — до перезагрузки;
- при history_persist = true — ~/.local/state/giga-golos/history.jsonl
  (файл 0600, папка 0700).
При переключении настройки записи переносятся в другой файл, а прежний
удаляется. Старый журнал pisar-history.log подхватывается, пока нового файла нет.

Все изменения — под одной блокировкой fcntl (демон и окна — разные процессы),
перезапись — атомарно: mkstemp + os.replace.
"""
from __future__ import annotations

import datetime as _dt
import difflib
import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager

from pisar import config
from pisar import identity

RUNTIME_DIR = config.RUNTIME_DIR
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                         identity.SLUG)
RUNTIME_NAME = f"{identity.SLUG}-history.jsonl"
STATE_NAME = "history.jsonl"
LEGACY_NAME = "pisar-history.log"
MAX_DEFAULT = 5000

_LEGACY_LINE = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)  (.*)$")
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря")


# ── пути и настройки

def _settings(cfg: dict | None) -> tuple[bool, int]:
    cfg = config.load() if cfg is None else cfg
    try:
        limit = int(cfg.get("history_max", MAX_DEFAULT))
    except (TypeError, ValueError):
        limit = MAX_DEFAULT
    return bool(cfg.get("history_persist", False)), max(1, limit)


def runtime_path() -> str:
    """Временный файл; без XDG_RUNTIME_DIR (редкость) — тоже в STATE_DIR."""
    return os.path.join(RUNTIME_DIR, RUNTIME_NAME) if RUNTIME_DIR \
        else os.path.join(STATE_DIR, "runtime-" + STATE_NAME)


def state_path() -> str:
    return os.path.join(STATE_DIR, STATE_NAME)


def legacy_paths() -> list[str]:
    """Старый журнал демона: сначала более старая половина (.1), потом свежая."""
    if not RUNTIME_DIR:
        return []
    base = os.path.join(RUNTIME_DIR, LEGACY_NAME)
    return [base + ".1", base]


def path(cfg: dict | None = None) -> str:
    """Файл истории при текущих настройках."""
    return state_path() if _settings(cfg)[0] else runtime_path()


def _ensure_dir(p: str) -> None:
    d = os.path.dirname(p)
    if d == STATE_DIR or d.startswith(STATE_DIR + os.sep):
        os.makedirs(d, mode=0o700, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    else:
        os.makedirs(d, exist_ok=True)


@contextmanager
def _locked():
    lock = os.path.join(RUNTIME_DIR, f"{identity.SLUG}-history.lock") if RUNTIME_DIR \
        else os.path.join(STATE_DIR, "history.lock")
    _ensure_dir(lock)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# ── чтение и запись файла (без блокировки — вызывающий держит её сам)

def now_iso(when: _dt.datetime | None = None) -> str:
    return (when or _dt.datetime.now()).isoformat(timespec="seconds")


def _parse(line: str) -> dict | None:
    try:
        e = json.loads(line)
    except ValueError:
        return None
    if not isinstance(e, dict) or not isinstance(e.get("t"), str) or not isinstance(e.get("text"), str):
        return None
    return {"t": e["t"], "text": e["text"]}


def _read(p: str) -> list[dict]:
    """Записи файла в порядке файла (старые первыми); битые строки пропускаем."""
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return [e for e in map(_parse, f) if e is not None]
    except FileNotFoundError:
        return []


def _line(e: dict) -> str:
    # ensure_ascii=False: файл читаем глазами; \n внутри текста json всё равно экранирует.
    return json.dumps({"t": e["t"], "text": e["text"]}, ensure_ascii=False) + "\n"


def _write(p: str, entries: list[dict]) -> None:
    """Атомарно заменить файл: свой временный файл рядом и os.replace."""
    _ensure_dir(p)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".history.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.writelines(_line(e) for e in entries)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _sorted(entries: list[dict]) -> list[dict]:
    # ISO-время сравнивается как строка; sort устойчивый — порядок файла сохраняется.
    return sorted(entries, key=lambda e: e["t"])


def read_legacy(paths: list[str] | None = None) -> list[dict]:
    """Старый журнал «ГГГГ-ММ-ДД ЧЧ:ММ:СС  текст»: строки без отметки времени —
    продолжение многострочного текста предыдущей записи."""
    out: list[dict] = []
    for p in legacy_paths() if paths is None else paths:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        for line in lines:
            m = _LEGACY_LINE.match(line)
            if m:
                out.append({"t": f"{m.group(1)}T{m.group(2)}", "text": m.group(3)})
            elif out:
                out[-1]["text"] += "\n" + line
    return out


def _prepare(persist: bool) -> str:
    """Под блокировкой: перенести записи из «другого» файла в нужный и подхватить
    старый журнал. → путь нужного файла."""
    active = state_path() if persist else runtime_path()
    other = runtime_path() if persist else state_path()
    if os.path.exists(other):
        merged = _sorted(_read(active) + _read(other))
        _write(active, merged)
        os.unlink(other)
    elif not os.path.exists(active):
        old = read_legacy()
        if old:
            _write(active, old)
    return active


def _trim(p: str, limit: int, entries: list[dict] | None = None) -> None:
    entries = _read(p) if entries is None else entries
    if len(entries) > limit:
        _write(p, entries[-limit:])


# ── то, чем пользуются демон и окна

def append(text: str, when: _dt.datetime | str | None = None, cfg: dict | None = None) -> dict | None:
    """Добавить запись; → запись или None (пустой текст)."""
    text = (text or "").strip()
    if not text:
        return None
    persist, limit = _settings(cfg)
    entry = {"t": when if isinstance(when, str) else now_iso(when), "text": text}
    with _locked():
        p = _prepare(persist)
        _ensure_dir(p)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(_line(entry))
        # Обрезка: читать файл целиком на каждую диктовку — дёшево (5000 записей ≈ 1 МБ).
        with open(p, "rb") as f:
            count = f.read().count(b"\n")
        if count > limit:
            _trim(p, limit)
    return entry


def load(limit: int | None = None, cfg: dict | None = None) -> list[dict]:
    """Записи, новые первыми."""
    persist, _ = _settings(cfg)
    with _locked():
        p = _prepare(persist)
        entries = _read(p)
    entries = _sorted(entries)
    entries.reverse()
    return entries if limit is None else entries[:limit]


def matches(query: str, text: str) -> bool:
    """Все слова запроса есть в тексте, без учёта регистра и «ё»."""
    words = _fold(query).split()
    t = _fold(text)
    return all(w in t for w in words)


def _fold(s: str) -> str:
    return s.casefold().replace("ё", "е")


def search(query: str, entries: list[dict] | None = None, cfg: dict | None = None) -> list[dict]:
    """Записи, где есть все слова запроса (новые первыми); пустой запрос — все."""
    entries = load(cfg=cfg) if entries is None else entries
    if not query.strip():
        return list(entries)
    return [e for e in entries if matches(query, e["text"])]


def delete(t: str, text: str, cfg: dict | None = None) -> bool:
    """Удалить одну запись по времени и тексту; → True, если нашлась."""
    persist, _ = _settings(cfg)
    with _locked():
        p = _prepare(persist)
        entries = _read(p)
        for i in range(len(entries) - 1, -1, -1):
            if entries[i]["t"] == t and entries[i]["text"] == text:
                del entries[i]
                _write(p, entries)
                return True
    return False


def clear(cfg: dict | None = None) -> None:
    """Удалить все записи (и в другом файле тоже, чтобы ничего не «вернулось»)."""
    persist, _ = _settings(cfg)
    with _locked():
        active = state_path() if persist else runtime_path()
        other = runtime_path() if persist else state_path()
        _write(active, [])
        if os.path.exists(other):
            os.unlink(other)


def apply_settings(cfg: dict | None = None) -> None:
    """Перенести записи по новой настройке и обрезать по history_max — сразу,
    а не при следующей диктовке."""
    persist, limit = _settings(cfg)
    with _locked():
        p = _prepare(persist)
        if os.path.exists(p):
            _trim(p, limit)


def signature(cfg: dict | None = None) -> tuple:
    """Отметка изменения файла: окна перечитывают его, только когда она другая."""
    p = path(cfg)
    try:
        st = os.stat(p)
        return (p, st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return (p, None)


_recent_cache: tuple = (None, [])


def recent(limit: int = 30, cfg: dict | None = None) -> list[dict]:
    """Последние записи для status демона; файл перечитывается, только если менялся."""
    global _recent_cache
    sig = signature(cfg)
    if sig != _recent_cache[0] or sig[1] is None:
        try:
            items = load(cfg=cfg)
        except OSError:
            items = []
        _recent_cache = (signature(cfg), items)
    return _recent_cache[1][:limit]


# ── подписи для окон

def parse_time(t: str) -> _dt.datetime | None:
    try:
        return _dt.datetime.fromisoformat(t)
    except (TypeError, ValueError):
        return None


def day_label(t: str, today: _dt.date | None = None) -> str:
    """«Сегодня», «Вчера», «12 декабря» или «12 декабря 2025» (другой год)."""
    d = parse_time(t)
    if d is None:
        return "Без даты"
    today = today or _dt.date.today()
    day = d.date()
    if day == today:
        return "Сегодня"
    if day == today - _dt.timedelta(days=1):
        return "Вчера"
    s = f"{day.day} {MONTHS[day.month - 1]}"
    return s if day.year == today.year else f"{s} {day.year}"


def time_label(t: str) -> str:
    d = parse_time(t)
    return d.strftime("%H:%M") if d else ""


def short_label(t: str, today: _dt.date | None = None) -> str:
    """Для главного окна: «14:05» сегодня, «вчера, 14:05», «12.12, 14:05»."""
    d = parse_time(t)
    if d is None:
        return ""
    today = today or _dt.date.today()
    hm = d.strftime("%H:%M")
    if d.date() == today:
        return hm
    if d.date() == today - _dt.timedelta(days=1):
        return f"вчера, {hm}"
    return f"{d.strftime('%d.%m')}, {hm}"


def plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


def count_label(n: int, total: int | None = None) -> str:
    """«1234 записи» или «Найдено: 12 из 1234»."""
    if total is not None and n != total:
        return f"Найдено: {n} из {total}"
    return f"{n} {plural(n, 'запись', 'записи', 'записей')}"


def with_headers(entries: list[dict], today: _dt.date | None = None) -> list[tuple[str, str, str]]:
    """[(время, текст, заголовок дня или "")]: заголовок только у первой записи дня."""
    out, prev = [], None
    for e in entries:
        day = day_label(e["t"], today)
        out.append((e["t"], e["text"], day if day != prev else ""))
        prev = day
    return out


def diff_ops(cur: list, new: list, max_ops: int = 20) -> list[tuple[int, int, int, int]]:
    """Как превратить список строк окна cur в new: [(i1, i2, j1, j2)] — заменить
    cur[i1:i2] на new[j1:j2], применять с конца. Новая диктовка даёт вставку сверху
    (и удаление самой старой при обрезке), удаление — одну операцию; остальные строки
    не трогаются, поэтому окно не моргает. Сильно разные списки (поиск) — одна
    замена целиком: сравнивать их дорого и незачем."""
    if cur == new:
        return []
    sm = difflib.SequenceMatcher(None, cur, new, autojunk=False)
    if cur and new and sm.quick_ratio() > 0.9:
        ops = [op[1:] for op in sm.get_opcodes() if op[0] != "equal"]
        if len(ops) <= max_ops:
            return ops
    return [(0, len(cur), 0, len(new))]
