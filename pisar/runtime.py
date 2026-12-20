"""Первый запуск пакета: своя среда у каждого пользователя.

В пакете .deb нет ни модели, ни onnxruntime: они ставятся при первом запуске
в ~/.local/share/giga-golos/ (venv/, model/, ready.json), без прав
администратора. Что и откуда качать, записано в assets/runtime.json — этот же
файл читает install.sh. Библиотеки — requirements-runtime.txt.

Модуль работает на системном /usr/bin/python3 (3.10 и новее) без внешних
пакетов; GTK3 нужен только окну первого запуска.

    python3 -m pisar.runtime check        код 0, если среда готова
    python3 -m pisar.runtime setup        окно первого запуска
    python3 -m pisar.runtime setup --text то же в терминале
    python3 -m pisar.runtime env          переменные для обёрток, KEY=VALUE
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
from pisar import identity  # noqa: E402

APP_ID = identity.APP_ID
# Модель от install.sh: если она на месте и суммы сходятся, не качаем заново.
LEGACY_MODEL_DIRS: tuple[str, ...] = ("/opt/giga-golos/model", "/opt/giga-pisar/model")
# Сколько раз докачивать после обрыва, прежде чем сдаться, и пауза между ними.
RETRIES = 3
RETRY_PAUSE = 2.0
TIMEOUT = 30
CHUNK = 256 * 1024
MB = 1024 * 1024

Progress = Callable[[str, int, int], None]


class RuntimeSetupError(Exception):
    """Ошибка первого запуска; текст показывается человеку как есть."""


class SetupCancelled(RuntimeSetupError):
    def __init__(self, text: str = "Отменено"):
        super().__init__(text)


class _NetError(Exception):
    """Обрыв связи: можно попробовать докачать."""


# ── пути

def runtime_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return Path(base) / identity.SLUG


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / identity.SLUG


def venv_dir() -> Path:
    return runtime_dir() / "venv"


def venv_python() -> Path:
    return venv_dir() / "bin" / "python"


def model_dir() -> Path:
    return runtime_dir() / "model"


def ready_file() -> Path:
    return runtime_dir() / "ready.json"


def manifest_path() -> Path:
    return ROOT / "assets" / "runtime.json"


def requirements_path() -> Path:
    return ROOT / "requirements-runtime.txt"


# ── манифест и состояние

def load_manifest() -> dict:
    with open(manifest_path(), encoding="utf-8") as f:
        return json.load(f)


def sha256_file(path: Path, cancel: Optional[threading.Event] = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if cancel is not None and cancel.is_set():
                raise SetupCancelled()
            block = f.read(1024 * 1024)
            if not block:
                return h.hexdigest()
            h.update(block)


def requirements_hash() -> str:
    return sha256_file(requirements_path())


def _python_tag() -> str:
    return f"{sys.version_info[0]}.{sys.version_info[1]}"


def _model_key(m: dict) -> str:
    """Чем опознаётся модель: сумма архива, а без неё — адрес."""
    model = m["model"]
    return model.get("sha256") or model["url"]


def read_state() -> dict:
    try:
        with open(ready_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _save_state(state: dict) -> None:
    _write_json_atomic(ready_file(), state)


# ── проверки по частям

def _venv_ok(state: dict) -> bool:
    return (venv_python().exists() and state.get("python") == _python_tag())


def _pip_ok(state: dict) -> bool:
    try:
        return _venv_ok(state) and state.get("requirements") == requirements_hash()
    except OSError:
        return False


def _model_files_ok(folder: Path, model: dict, deep: bool = False,
                    cancel: Optional[threading.Event] = None) -> bool:
    """Все файлы модели на месте. deep — ещё и суммы (долго: сотни МБ)."""
    files = model.get("files") or {}
    if not files:
        return False
    for name, info in files.items():
        p = folder / name
        try:
            if not p.is_file():
                return False
            if info.get("size") is not None and p.stat().st_size != info["size"]:
                return False
            if deep and info.get("sha256") and sha256_file(p, cancel) != info["sha256"]:
                return False
        except OSError:
            return False
    return True


def _model_ok(state: dict, m: dict) -> bool:
    return state.get("model") == _model_key(m) and _model_files_ok(model_dir(), m["model"])


def _vad_ok(state: dict, m: dict) -> bool:
    return state.get("vad") == m["vad"]["sha256"] and (model_dir() / m["vad"]["file"]).is_file()


def ready() -> bool:
    """Среда целиком на месте и собрана под нынешний пакет."""
    try:
        m = load_manifest()
        state = read_state()
        return (state.get("version") == m["version"] and _pip_ok(state)
                and _model_ok(state, m) and _vad_ok(state, m))
    except (OSError, ValueError, KeyError, TypeError):
        return False


# ── план

@dataclass
class Plan:
    venv: bool                     # создать venv заново
    pip: bool                      # поставить библиотеки
    model: bool                    # модель нужно добыть
    model_from: Optional[Path]     # ... и она есть готовая здесь (без закачки)
    vad: bool
    vad_from: Optional[Path]
    download_bytes: int
    disk_bytes: int                # сколько места нужно на время установки

    @property
    def download_mb(self) -> int:
        return (self.download_bytes + MB - 1) // MB

    @property
    def nothing(self) -> bool:
        return not (self.venv or self.pip or self.model or self.vad)

    def describe(self) -> str:
        what = []
        if self.model and self.model_from is None:
            what.append("модель распознавания")
        if self.pip:
            what.append("библиотеки")
        if self.vad and self.vad_from is None and not what:
            what.append("детектор голоса")
        if not what or self.download_mb == 0:
            return "Нужно подготовить среду: это займёт немного времени. Это один раз."
        return f"Нужно скачать около {self.download_mb} МБ: {' и '.join(what)}. Это один раз."


def _model_candidates() -> list[Path]:
    return [model_dir()] + [Path(p) for p in LEGACY_MODEL_DIRS]


def _vad_matches(path: Path, vad: dict) -> bool:
    try:
        return path.is_file() and path.stat().st_size == vad.get("size", path.stat().st_size) \
            and sha256_file(path) == vad["sha256"]
    except OSError:
        return False


def plan() -> Plan:
    m = load_manifest()
    state = read_state()
    venv = not _venv_ok(state)
    pip = venv or not _pip_ok(state)

    model = not _model_ok(state, m)
    model_from = None
    if model:
        # Быстрая проверка по размерам; суммы сверит setup.
        model_from = next((d for d in _model_candidates() if _model_files_ok(d, m["model"])), None)

    vad = not _vad_ok(state, m)
    vad_from = None
    if vad:
        name = m["vad"]["file"]
        vad_from = next((d / name for d in _model_candidates() if _vad_matches(d / name, m["vad"])), None)

    download = 0
    disk = 0
    if model and model_from is None:
        download += m["model"]["size"]
        disk += m["model"]["size"] * 25 // 10      # архив + распакованная модель
    if vad and vad_from is None:
        download += m["vad"]["size"]
        disk += m["vad"]["size"]
    if pip:
        download += m.get("pip_mb", 45) * MB
        disk += 250 * MB
    return Plan(venv, pip, model, model_from, vad, vad_from, download, disk)


def _check_disk(need: int) -> None:
    folder = runtime_dir()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    if need and free < need:
        raise RuntimeSetupError(f"Не хватает места на диске: нужно около {need // MB} МБ, "
                                f"свободно {free // MB} МБ.")


# ── закачка

def _fetch(url: str, part: Path, size: Optional[int], progress: Progress,
           cancel: threading.Event, stage: str) -> None:
    """Одна попытка: докачивает part с места обрыва (Range)."""
    have = part.stat().st_size if part.exists() else 0
    if size is not None and have > size:
        part.unlink()
        have = 0
    if size is not None and have == size:
        return
    req = urllib.request.Request(url, headers={"User-Agent": identity.SLUG})
    if have:
        req.add_header("Range", f"bytes={have}-")
    try:
        resp = urllib.request.urlopen(req, timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        if e.code == 416 and have:
            # Сервер говорит, что докачивать нечего: кусок неверный, начнём заново.
            part.unlink()
            raise _NetError("416") from e
        if e.code >= 500:
            raise _NetError(str(e)) from e
        raise RuntimeSetupError(f"Не удалось скачать: сервер ответил {e.code}.") from e
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise _NetError(str(e)) from e

    with resp:
        status = getattr(resp, "status", 200)
        if status == 206:
            if not have or not resp.headers.get("Content-Range", "").startswith(f"bytes {have}-"):
                # Прислали не тот кусок: недокачанное выбрасываем и начинаем заново.
                part.unlink(missing_ok=True)
                raise _NetError("неожиданный кусок")
            mode = "ab"
        else:
            have, mode = 0, "wb"         # докачка не поддерживается — сначала
        length = resp.headers.get("Content-Length")
        expect = have + int(length) if length and length.isdigit() else None
        total = size or expect or 0
        try:
            out = open(part, mode)
        except OSError as e:
            raise _disk_error(e) from e
        with out:
            while True:
                if cancel.is_set():
                    raise SetupCancelled()
                try:
                    block = resp.read(CHUNK)
                except (OSError, http.client.HTTPException) as e:
                    raise _NetError(str(e)) from e
                if not block:
                    break
                try:
                    out.write(block)
                except OSError as e:
                    raise _disk_error(e) from e
                have += len(block)
                progress(stage, have, total)
    if expect is not None and have < expect:
        raise _NetError("соединение закрылось раньше времени")


def _disk_error(e: OSError) -> RuntimeSetupError:
    if e.errno == errno.ENOSPC:
        return RuntimeSetupError("Не хватает места на диске.")
    return RuntimeSetupError(f"Не удалось записать файл: {e.strerror or e}.")


def download(url: str, dest: Path, sha256: Optional[str] = None, size: Optional[int] = None,
             progress: Optional[Progress] = None, cancel: Optional[threading.Event] = None,
             stage: str = "Скачиваю") -> Path:
    """Качает url в dest через dest.part: докачка, сверка размера и суммы, rename.

    Недокачанный файл остаётся .part и готовым не считается никогда.
    """
    progress = progress or (lambda *a: None)
    cancel = cancel or threading.Event()
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    for attempt in range(RETRIES + 1):
        try:
            _fetch(url, part, size, progress, cancel, stage)
            break
        except _NetError:
            if attempt == RETRIES:
                raise RuntimeSetupError("Не удалось скачать: нет связи.") from None
            if cancel.wait(RETRY_PAUSE):
                raise SetupCancelled() from None
    got = part.stat().st_size if part.exists() else 0
    if size is not None and got != size:
        part.unlink(missing_ok=True)
        raise RuntimeSetupError("Файл повреждён: размер не сходится.")
    if sha256:
        progress("Проверяю загрузку", 0, 0)
        if sha256_file(part, cancel) != sha256:
            part.unlink(missing_ok=True)
            raise RuntimeSetupError("Файл повреждён: сумма не сходится.")
    os.replace(part, dest)
    return dest


# ── распаковка

def extract_tar(archive: Path, dest: Path, top: Optional[str] = None,
                progress: Optional[Progress] = None,
                cancel: Optional[threading.Event] = None) -> list[str]:
    """Распаковывает tar.gz в dest, убирая верхнюю папку top.

    Принимаются только обычные файлы и папки внутри top; абсолютные пути, «..»,
    ссылки и устройства — отказ. Сначала всё пишется во временную папку, и
    только целиком распакованное переносится в dest.
    """
    progress = progress or (lambda *a: None)
    cancel = cancel or threading.Event()
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = archive.stat().st_size
    tmp = Path(tempfile.mkdtemp(prefix=".unpack-", dir=dest.parent))
    names: list[str] = []
    try:
        try:
            with open(archive, "rb") as raw, tarfile.open(fileobj=raw, mode="r|gz") as tf:
                for member in tf:
                    if cancel.is_set():
                        raise SetupCancelled()
                    rel = _safe_member(member, top)
                    if rel is None:
                        continue
                    target = tmp.joinpath(*rel)
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is None:
                        raise RuntimeSetupError("Архив модели повреждён.")
                    try:
                        with src, open(target, "wb") as out:
                            shutil.copyfileobj(src, out, CHUNK)
                    except OSError as e:
                        raise _disk_error(e) from e
                    names.append("/".join(rel))
                    progress("Распаковываю модель", raw.tell(), total)
        except (tarfile.TarError, EOFError, zlib.error) as e:
            raise RuntimeSetupError("Архив модели повреждён.") from e
        if not names:
            raise RuntimeSetupError("Архив модели пуст.")
        dest.mkdir(parents=True, exist_ok=True)
        for name in names:
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            # os.replace заменяет и ссылку на модель install.sh, не трогая её саму.
            os.replace(tmp / name, target)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return names


def _safe_member(member: tarfile.TarInfo, top: Optional[str]) -> Optional[tuple[str, ...]]:
    """Путь члена архива без верхней папки или None, если его пропустить."""
    name = member.name
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or "\0" in name:
        raise RuntimeSetupError(f"Архив модели опасен: путь «{name}» выходит за папку модели.")
    parts = path.parts
    if not parts:
        return None
    if top:
        if parts[0] != top:
            raise RuntimeSetupError(f"Архив модели повреждён: лишний файл «{name}».")
        parts = parts[1:]
    if not parts:
        return None
    if member.isdir():
        return parts
    if not member.isfile():
        raise RuntimeSetupError(f"Архив модели опасен: «{name}» — ссылка или особый файл.")
    if parts[-1].startswith("._"):      # мусор macOS
        return None
    return parts


# ── шаги

def _noop_progress(stage: str, done: int, total: int) -> None:
    pass


def step_venv(progress: Progress, cancel: threading.Event) -> None:
    progress("Создаю окружение Python", 0, 0)
    if venv_dir().exists():
        shutil.rmtree(venv_dir())
    r = subprocess.run([sys.executable, "-m", "venv", str(venv_dir())],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if r.returncode != 0 or not venv_python().exists():
        shutil.rmtree(venv_dir(), ignore_errors=True)
        raise RuntimeSetupError("Не удалось создать окружение Python. "
                                "Поставьте пакет python3-venv: sudo apt install python3-venv")


_NET_WORDS = ("Temporary failure in name resolution", "Failed to establish a new connection",
              "NewConnectionError", "Network is unreachable", "ConnectionResetError",
              "Read timed out", "ConnectTimeoutError", "No matching distribution",
              "Could not fetch URL")


def step_pip(progress: Progress, cancel: threading.Event) -> None:
    stage = "Ставлю библиотеки"
    progress(stage, 0, 0)
    cmd = [str(venv_python()), "-m", "pip", "install", "--no-deps", "--disable-pip-version-check",
           "--no-input", "--progress-bar", "off", "-r", str(requirements_path())]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
    except OSError as e:
        raise RuntimeSetupError(f"Не удалось запустить pip: {e}.") from e

    def watch():
        # pip может долго молчать, качая большой пакет: отмену ловим отдельно.
        while not cancel.wait(0.3):
            if proc.poll() is not None:
                return
        if proc.poll() is None:
            proc.terminate()
    threading.Thread(target=watch, daemon=True).start()

    tail: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        tail = (tail + [line])[-30:]
        progress(f"{stage}: {line[:90]}", 0, 0)
    rc = proc.wait()
    if cancel.is_set():
        raise SetupCancelled()
    if rc != 0:
        text = "\n".join(tail)
        if any(w in text for w in _NET_WORDS):
            raise RuntimeSetupError("Не удалось установить библиотеки: нет связи.")
        last = next((t for t in reversed(tail) if t.startswith("ERROR")), tail[-1] if tail else "")
        raise RuntimeSetupError(f"Не удалось установить библиотеки (pip, код {rc}). {last}".strip())


def _link_into(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    os.symlink(src, dst)


def step_model(m: dict, progress: Progress, cancel: threading.Event) -> None:
    model = m["model"]
    target = model_dir()
    for cand in _model_candidates():
        if not _model_files_ok(cand, model):
            continue
        progress("Проверяю модель", 0, 0)
        if not _model_files_ok(cand, model, deep=True, cancel=cancel):
            continue
        if cand.resolve() != target.resolve():
            # Модель от install.sh: ссылки на её файлы, без закачки и без копии.
            for name in model["files"]:
                _link_into((cand / name).resolve(), target / name)
        return

    if model.get("format", "tar.gz") != "tar.gz":
        raise RuntimeSetupError(f"Не знаю формата модели: {model.get('format')}.")
    archive = runtime_dir() / f"{model.get('dir') or 'model'}.tar.gz"
    sha = model.get("sha256")
    # Архив целиком скачан в прошлый раз, но распаковать не успели.
    if archive.exists() and not (sha and sha256_file(archive, cancel) == sha):
        archive.unlink()
    if not archive.exists():
        download(model["url"], archive, sha, model.get("size"), progress, cancel,
                 "Скачиваю модель распознавания")
    extract_tar(archive, target, model.get("dir"), progress, cancel)
    if not _model_files_ok(target, model):
        raise RuntimeSetupError("Архив модели повреждён: в нём не все файлы.")
    archive.unlink(missing_ok=True)


def step_vad(m: dict, progress: Progress, cancel: threading.Event) -> None:
    vad = m["vad"]
    target = model_dir() / vad["file"]
    if target.exists() and _vad_matches(target, vad):
        return
    for cand in _model_candidates()[1:]:
        if _vad_matches(cand / vad["file"], vad):
            _link_into((cand / vad["file"]).resolve(), target)
            return
    if target.is_symlink():
        target.unlink()
    download(vad["url"], target, vad["sha256"], vad.get("size"), progress, cancel,
             "Скачиваю детектор голоса")


class _Lock:
    def __init__(self):
        self.f = None

    def __enter__(self):
        import fcntl
        runtime_dir().mkdir(parents=True, exist_ok=True)
        self.f = open(runtime_dir() / ".setup.lock", "w")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise RuntimeSetupError("Первый запуск уже идёт в другом окне.") from None
        return self

    def __exit__(self, *exc):
        self.f.close()


def setup(progress: Optional[Progress] = None, cancel: Optional[threading.Event] = None) -> None:
    """Доставляет недостающее и пишет ready.json. Ошибка — RuntimeSetupError."""
    progress = progress or _noop_progress
    cancel = cancel or threading.Event()
    m = load_manifest()
    with _Lock():
        p = plan()
        _check_disk(p.disk_bytes)
        state = read_state()
        state.pop("version", None)      # без версии среда не готова, пока не закончим
        _save_state(state)

        if p.venv:
            state.pop("requirements", None)
            state.pop("python", None)
            _save_state(state)
            step_venv(progress, cancel)
            state["python"] = _python_tag()
            _save_state(state)
        if cancel.is_set():
            raise SetupCancelled()
        if p.pip:
            step_pip(progress, cancel)
            state["python"] = _python_tag()
            state["requirements"] = requirements_hash()
            _save_state(state)
        if cancel.is_set():
            raise SetupCancelled()
        if p.model:
            state.pop("model", None)
            _save_state(state)
            step_model(m, progress, cancel)
            state["model"] = _model_key(m)
            _save_state(state)
        if cancel.is_set():
            raise SetupCancelled()
        if p.vad:
            state.pop("vad", None)
            _save_state(state)
            step_vad(m, progress, cancel)
            state["vad"] = m["vad"]["sha256"]
            _save_state(state)

        state["version"] = m["version"]
        _save_state(state)
    if not ready():
        state.pop("version", None)
        _save_state(state)
        raise RuntimeSetupError("Среда собрана не полностью. Попробуйте ещё раз.")
    progress("Готово", 1, 1)


def env_for_daemon() -> dict[str, str]:
    return {
        "PISAR_MODEL_DIR": str(model_dir()),
        "PISAR_PYTHON": str(venv_python()),
        "PISAR_VENV_PYTHON": str(venv_python()),   # так его ждут обёртки пакета
        "PYTHONPYCACHEPREFIX": str(cache_dir() / "pycache"),
    }


# ── терминал

def _run_text() -> int:
    if ready():
        print("Среда уже готова.")
        return 0
    try:
        p = plan()
    except (OSError, ValueError, KeyError) as e:
        print(f"Не прочитать список загрузок: {e}", file=sys.stderr)
        return 1
    print(p.describe())
    last = {"stage": None, "t": 0.0}

    def progress(stage: str, done: int, total: int) -> None:
        now = time.monotonic()
        if stage == last["stage"] and now - last["t"] < 0.3 and done != total:
            return
        if stage != last["stage"] and last["stage"] is not None:
            sys.stderr.write("\n")
        last.update(stage=stage, t=now)
        if total:
            sys.stderr.write(f"\r{stage}: {done // MB} из {total // MB} МБ   ")
        else:
            sys.stderr.write(f"\r{stage[:100]:<100}")
        sys.stderr.flush()

    cancel = threading.Event()
    try:
        setup(progress, cancel)
    except KeyboardInterrupt:
        cancel.set()
        print("\nОтменено.", file=sys.stderr)
        return 1
    except SetupCancelled:
        print("\nОтменено.", file=sys.stderr)
        return 1
    except RuntimeSetupError as e:
        print(f"\n{e}", file=sys.stderr)
        return 1
    print("\nГотово.", file=sys.stderr)
    return 0


# ── окно

def _run_window() -> int:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    if ready():
        return 0
    if not Gtk.init_check(sys.argv)[0]:
        # Нет графического сеанса (ssh, консоль): окно не открыть.
        if sys.stderr.isatty():
            print("Нет графического сеанса — первый запуск в терминале.", file=sys.stderr)
            return _run_text()
        print("Гига Голос: среда не готова, а окна первого запуска не открыть (нет графического "
              f"сеанса). В терминале: cd {shlex.quote(str(ROOT))} && python3 -m pisar.runtime setup --text",
              file=sys.stderr)
        return 1
    win = SetupWindow(Gtk, GLib)
    win.show_all()
    win.after_show()
    Gtk.main()
    return win.code


class SetupWindow:
    """Окно первого запуска на GTK3. Работа идёт в потоке, UI — через главный цикл."""

    def __init__(self, Gtk, GLib):
        from gi.repository import Pango
        self.Gtk, self.GLib = Gtk, GLib
        self.code = 1
        self.cancel = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.state: Optional[tuple[str, int, int]] = None
        self.result: Optional[BaseException] = None
        self.finished = False

        w = self.window = Gtk.Window(title="Гига Голос: первый запуск")
        w.set_icon_name(APP_ID)
        w.set_default_size(460, -1)
        w.set_resizable(False)
        w.set_position(Gtk.WindowPosition.CENTER)
        w.connect("delete-event", self._on_delete)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(20)
        w.add(box)

        self.title = Gtk.Label(xalign=0)
        self.title.set_markup("<b><big>Гига Голос</big></b>")
        box.pack_start(self.title, False, False, 0)

        self.label = Gtk.Label(xalign=0)
        self.label.set_line_wrap(True)
        self.label.set_max_width_chars(52)
        self.label.set_selectable(False)
        box.pack_start(self.label, False, False, 0)

        self.bar = Gtk.ProgressBar(show_text=True)
        self.bar.set_no_show_all(True)
        self.bar.set_ellipsize(Pango.EllipsizeMode.END)
        box.pack_start(self.bar, False, False, 0)

        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.cancel_btn = Gtk.Button(label="Отмена")
        self.cancel_btn.connect("clicked", self._on_cancel)
        self.go_btn = Gtk.Button(label="Скачать")
        self.go_btn.get_style_context().add_class("suggested-action")
        self.go_btn.connect("clicked", self._on_go)
        buttons.pack_start(self.cancel_btn, False, False, 0)
        buttons.pack_start(self.go_btn, False, False, 0)
        box.pack_end(buttons, False, False, 0)

        try:
            self.label.set_text(plan().describe())
        except (OSError, ValueError, KeyError) as e:
            self.label.set_text(f"Не прочитать список загрузок: {e}")
            self.go_btn.set_sensitive(False)

    def show_all(self):
        self.window.show_all()

    def after_show(self):
        self.go_btn.grab_focus()

    # Работа

    def _on_go(self, *_):
        self.cancel.clear()
        self.result = None
        self.finished = False
        self.state = ("Начинаю", 0, 0)
        self.go_btn.hide()
        self.cancel_btn.set_sensitive(True)
        self.bar.show()
        self.bar.set_fraction(0)
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()
        self.GLib.timeout_add(100, self._tick)

    def _work(self):
        try:
            setup(self._progress, self.cancel)
        except BaseException as e:       # noqa: BLE001 — показать человеку
            self.result = e
        self.finished = True

    def _progress(self, stage: str, done: int, total: int) -> None:
        self.state = (stage, done, total)     # читает _tick в главном потоке

    def _tick(self) -> bool:
        if self.state:
            stage, done, total = self.state
            if total:
                self.bar.set_fraction(min(1.0, done / total))
                if total > MB:
                    self.bar.set_text(f"{stage}: {done // MB} из {total // MB} МБ")
                else:
                    self.bar.set_text(stage)
            else:
                self.bar.pulse()
                self.bar.set_text(stage)
        if not self.finished:
            return True
        self._done()
        return False

    def _done(self):
        err = self.result
        if err is None:
            self.code = 0
            self.Gtk.main_quit()
            return
        if isinstance(err, SetupCancelled) or self.cancel.is_set():
            self.code = 1
            self.Gtk.main_quit()
            return
        text = str(err) if isinstance(err, RuntimeSetupError) else f"Ошибка: {err}"
        self.show_error(text)

    def show_error(self, text: str) -> None:
        self.bar.hide()
        self.label.set_text(text)
        self.go_btn.set_label("Повторить")
        self.go_btn.show()
        self.cancel_btn.set_sensitive(True)

    def _on_cancel(self, *_):
        if self.thread is not None and self.thread.is_alive():
            self.cancel.set()
            self.cancel_btn.set_sensitive(False)
            self.bar.set_text("Отменяю…")
            return
        self.code = 1
        self.Gtk.main_quit()

    def _on_delete(self, *_):
        self._on_cancel()
        return True


def main(argv: Optional[list[str]] = None) -> int:
    try:
        from pisar import rename
        rename.migrate()      # окружение и модель прежней установки переезжают, а не качаются заново
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(prog="python3 -m pisar.runtime",
                                 description="Среда Гига Голоса: проверка и первый запуск.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="код 0, если среда готова")
    s = sub.add_parser("setup", help="окно первого запуска")
    s.add_argument("--text", action="store_true", help="в терминале, без окна")
    sub.add_parser("env", help="переменные для обёрток, KEY=VALUE")
    args = ap.parse_args(argv)

    if args.cmd == "check":
        return 0 if ready() else 1
    if args.cmd == "env":
        for k, v in env_for_daemon().items():
            print(f"{k}={v}")
        return 0
    if args.text:
        return _run_text()
    return _run_window()


if __name__ == "__main__":
    sys.exit(main())
