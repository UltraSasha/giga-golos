"""Мозг на этом компьютере: llama.cpp `llama-server` и модель Qwen3 4B.

В сеть уходит только разовая загрузка движка (~16 МБ) и модели (~2 ГБ), обе
проверяются по SHA-256. Сервер стартует по первой команде, слушает случайный
порт на 127.0.0.1 со случайным ключом и гасится после 15 минут простоя:
держит ~2,5 ГБ памяти. Если Гига Голос умер, ядро убивает и сервер.

Движок можно подменить: переменная PISAR_LLAMA_SERVER (путь к бинарнику или
скрипту), иначе скачанный, иначе `llama-server` из PATH.
"""
from __future__ import annotations

import atexit
import ctypes
import hashlib
import http.client
import os
import queue
import secrets
import shutil
import signal
import socket
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
from typing import Callable

from pisar import config

ENGINE_TAG = "b10701"
ENGINE_FILE = "llama-b10701-bin-ubuntu-x64.tar.gz"
ENGINE_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{ENGINE_TAG}/{ENGINE_FILE}"
ENGINE_SHA256 = "234b90b329c2b2b6932bf0bf3d737e461bdadee6babb47a14386535776287f9d"
ENGINE_BYTES = 16_423_425

MODEL_TITLE = "Qwen3 4B"
MODEL_FILE = "Qwen3-4B-Instruct-2507-Q3_K_M.gguf"
# Сначала наше зеркало на GitHub (быстро из России, где Hugging Face тормозит или закрыт), потом оригинал.
MODEL_URLS = [
    "https://github.com/moznoazachem/giga-pisar-win/releases/download/brain-models/Qwen3-4B-Instruct-2507-Q3_K_M.gguf",
    "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q3_K_M.gguf",
]
MODEL_SHA256 = "9c6e0763577125a994a9bea0bbd7a737ac4498b8a6a4e0f788727553af1806c9"
MODEL_BYTES = 2_075_618_400

# Меньше этого ОЗУ Мозг вытеснит всё остальное: предупреждаем до загрузки.
RECOMMENDED_RAM = 8 << 30
CONTEXT_TOKENS = 2048
IDLE_STOP = 15 * 60       # секунд
START_TIMEOUT = 90.0
DOWNLOAD_IDLE_TIMEOUT = 60.0

_PR_SET_PDEATHSIG = 1


class LocalBrainError(Exception):
    """Сообщение — причина по-русски."""


class Cancelled(LocalBrainError):
    def __init__(self):
        super().__init__("отменено")


# ── пути

def brain_dir() -> str:
    return os.path.join(config.DATA_DIR, "brain")


def model_path() -> str:
    return os.path.join(brain_dir(), MODEL_FILE)


def log_path() -> str:
    return os.path.join(config.DATA_DIR, "brain.log")


def _engine_dir() -> str:
    return os.path.join(brain_dir(), "engine-" + ENGINE_TAG)


def _find_in_engine_dir() -> str | None:
    # В архиве бинарь лежит внутри папки llama-bNNNN/, ищем где бы он ни был
    for root, _dirs, files in os.walk(_engine_dir()):
        if "llama-server" in files:
            p = os.path.join(root, "llama-server")
            if os.access(p, os.X_OK):
                return p
    return None


def engine_path() -> str | None:
    env = os.environ.get("PISAR_LLAMA_SERVER")
    if env:
        return env if os.path.isfile(env) else None
    return _find_in_engine_dir() or shutil.which("llama-server")


def downloaded() -> bool:
    try:
        return engine_path() is not None and os.path.getsize(model_path()) == MODEL_BYTES
    except OSError:
        return False


def remove() -> None:
    stop()
    shutil.rmtree(brain_dir(), ignore_errors=True)


def memory() -> tuple[int, int]:
    """(всего, доступно) байт из /proc/meminfo; (0, 0), если не прочиталось."""
    total = avail = 0
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                name, _, rest = line.partition(":")
                if name == "MemTotal":
                    total = int(rest.split()[0]) * 1024
                elif name == "MemAvailable":
                    avail = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return 0, 0
    return total, avail


# ── загрузка

def _fetch(url: str, path: str, expected: int, stage: str,
           progress: Callable[[str, int, int], None], cancel: threading.Event) -> None:
    """Качает url в path, продолжая с того места, где остановились (Range)."""
    have = os.path.getsize(path) if os.path.exists(path) else 0
    if have > expected:
        os.remove(path)
        have = 0
    req = urllib.request.Request(url, headers={"User-Agent": "GigaGolos"})
    if have:
        req.add_header("Range", f"bytes={have}-")
    try:
        # таймаут сокета — это и есть «60 секунд тишины»: он действует на каждое чтение
        resp = urllib.request.urlopen(req, timeout=DOWNLOAD_IDLE_TIMEOUT)
    except urllib.error.HTTPError as e:
        if e.code == 416 and have == expected:
            return   # уже докачано
        if e.code == 416:
            os.remove(path)
        raise
    with resp:
        if have and resp.status != 206:
            have = 0   # сервер проигнорировал Range: начинаем сначала
        length = resp.headers.get("Content-Length")
        total = have + int(length) if length is not None else expected
        if total > expected:
            raise LocalBrainError(f"файл {os.path.basename(path)} больше ожидаемого: {total} байт")
        received = have
        last = 0.0
        with open(path, "ab" if have else "wb") as out:
            while True:
                if cancel.is_set():
                    raise Cancelled()
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                out.write(chunk)
                received += len(chunk)
                if received > expected:
                    raise LocalBrainError("скачалось больше ожидаемого")
                now = time.monotonic()
                if now - last > 0.1:
                    last = now
                    progress(stage, received, total)
    if received != total:
        raise LocalBrainError(f"загрузка оборвалась: {received} из {total} байт")
    progress(stage, received, total)


def _verify(path: str, sha256: str, what: str) -> None:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    if h.hexdigest() != sha256:
        raise LocalBrainError(f"контрольная сумма не совпала ({what}), файл повреждён")


# filter= у extractall есть с Python 3.11.4; в Debian 12 и Ubuntu 22.04 его нет.
TAR_FILTER = hasattr(tarfile, "data_filter")


def _unpack_engine(archive: str) -> None:
    tmp = _engine_dir() + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    with tarfile.open(archive) as t:
        if TAR_FILTER:
            t.extractall(tmp, filter="data")   # data: не даёт выйти за пределы папки
        else:
            # Python до 3.11.4 (Debian 12, Ubuntu 22.04): filter нет — проверяем пути сами.
            root = os.path.realpath(tmp)
            for m in t.getmembers():
                dest = os.path.realpath(os.path.join(tmp, m.name))
                if os.path.isabs(m.name) or not (dest == root or dest.startswith(root + os.sep)) \
                        or m.isdev() or ((m.issym() or m.islnk()) and (
                            os.path.isabs(m.linkname) or ".." in m.linkname.split("/"))):
                    raise LocalBrainError(f"архив движка опасен: «{m.name}»")
            t.extractall(tmp)
    shutil.rmtree(_engine_dir(), ignore_errors=True)
    os.replace(tmp, _engine_dir())
    for root, _dirs, files in os.walk(_engine_dir()):
        if "llama-server" in files:
            p = os.path.join(root, "llama-server")
            os.chmod(p, os.stat(p).st_mode | 0o755)
            return
    shutil.rmtree(_engine_dir(), ignore_errors=True)
    raise LocalBrainError("в архиве движка нет llama-server")


def _fetch_verified(urls: list[str], part: str, expected: int, sha256: str, what: str,
                    stage: str, progress, cancel) -> None:
    for i, url in enumerate(urls):
        try:
            _fetch(url, part, expected, stage, progress, cancel)
            progress("verify", 0, 0)
            try:
                _verify(part, sha256, what)
            except LocalBrainError:
                os.remove(part)   # битый файл докачивать нельзя
                raise
            return
        except Cancelled:
            raise
        except (OSError, LocalBrainError, http.client.HTTPException) as e:
            if i + 1 == len(urls):
                raise
            # Байты везде одни (проверяем SHA-256), так что следующий источник продолжит тот же .part
            print(f"[мозг] источник {i} не сработал ({what}): {e}; пробую следующий", flush=True)


def download(progress: Callable[[str, int, int], None], cancel: threading.Event) -> None:
    """Скачивает движок (если нет) и модель. progress(этап, скачано, всего):
    этапы engine, model, verify, unpack, done. Ошибки — LocalBrainError."""
    try:
        os.makedirs(brain_dir(), exist_ok=True)
        need = MODEL_BYTES + (200 << 20)
        part = model_path() + ".part"
        if os.path.exists(part):
            need -= os.path.getsize(part)
        free = shutil.disk_usage(brain_dir()).free
        if free < need and not downloaded():
            raise LocalBrainError(f"мало места на диске: свободно {free >> 20} МБ, нужно {need >> 20} МБ")

        if engine_path() is None:
            arch = os.path.join(brain_dir(), ENGINE_FILE + ".part")
            _fetch_verified([ENGINE_URL], arch, ENGINE_BYTES, ENGINE_SHA256, "движок", "engine",
                            progress, cancel)
            progress("unpack", 0, 0)
            _unpack_engine(arch)
            os.remove(arch)

        try:
            have_model = os.path.getsize(model_path()) == MODEL_BYTES
        except OSError:
            have_model = False
        if not have_model:
            _fetch_verified(MODEL_URLS, part, MODEL_BYTES, MODEL_SHA256, "модель", "model",
                            progress, cancel)
            os.replace(part, model_path())   # атомарно: недокачанного .gguf не бывает
        progress("done", 1, 1)
    except LocalBrainError:
        raise
    except OSError as e:
        if getattr(e, "errno", None) == 28:
            raise LocalBrainError("кончилось место на диске") from e
        raise LocalBrainError(f"не удалось скачать: нет связи с сервером или ошибка диска ({e})") from e
    except http.client.HTTPException as e:
        raise LocalBrainError(f"не удалось скачать: {e}") from e


# ── сервер

_lock = threading.RLock()
_proc: subprocess.Popen | None = None
_port = 0
_key = ""
_timer: threading.Timer | None = None
_log = None

# PDEATHSIG привязан к потоку, который запустил процесс: умрёт поток — убьют сервер.
# Диктовка зовёт нас из временных потоков, поэтому запускаем всегда из одного долгоживущего.
_spawn_q: queue.Queue = queue.Queue()
_spawner: threading.Thread | None = None


def _spawn_loop():
    while True:
        fn, box, done = _spawn_q.get()
        try:
            box["r"] = fn()
        except BaseException as e:   # noqa: BLE001
            box["e"] = e
        done.set()


def _spawn(fn):
    global _spawner
    with _lock:
        if _spawner is None or not _spawner.is_alive():
            _spawner = threading.Thread(target=_spawn_loop, daemon=True, name="llama-spawner")
            _spawner.start()
    box: dict = {}
    done = threading.Event()
    _spawn_q.put((fn, box, done))
    done.wait()
    if "e" in box:
        raise box["e"]
    return box["r"]


def _physical_cores() -> int:
    try:
        cores = set()
        phys = core = None
        with open("/proc/cpuinfo") as f:
            for line in f:
                k, _, v = line.partition(":")
                k = k.strip()
                if k == "physical id":
                    phys = v.strip()
                elif k == "core id":
                    core = v.strip()
                elif not k and core is not None:
                    cores.add((phys, core))
                    phys = core = None
        if core is not None:
            cores.add((phys, core))
        if cores:
            return len(cores)
    except OSError:
        pass
    return max(1, (os.cpu_count() or 2) // 2)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _close_log():
    global _log
    log, _log = _log, None
    if log is not None:
        try:
            log.close()
        except OSError:
            pass


def _start_process() -> subprocess.Popen:
    global _proc, _port, _key, _log
    stop()
    exe = engine_path()
    if exe is None:
        raise LocalBrainError("движок нейронки не найден: скачайте его в настройках Мозга")
    if not os.path.isfile(model_path()):
        raise LocalBrainError("модель Мозга не скачана")
    _port = _free_port()
    _key = secrets.token_hex(16)
    args = [exe, "-m", model_path(), "--host", "127.0.0.1", "--port", str(_port), "--api-key", _key,
            "-c", str(CONTEXT_TOKENS), "-t", str(_physical_cores()), "--no-webui"]
    env = dict(os.environ)
    # на случай, если бинарь не нашёл свои .so рядом с собой
    env["LD_LIBRARY_PATH"] = os.path.dirname(os.path.abspath(exe)) + (
        ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    libc = ctypes.CDLL(None, use_errno=True)

    def die_with_parent():
        libc.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)

    os.makedirs(config.DATA_DIR, exist_ok=True)
    _log = open(log_path(), "wb")
    try:
        _proc = _spawn(lambda: subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=_log, stderr=subprocess.STDOUT, env=env,
            cwd=os.path.dirname(os.path.abspath(exe)), preexec_fn=die_with_parent))
    except OSError as e:
        _close_log()
        raise LocalBrainError(f"не удалось запустить нейронку: {e}") from e
    _arm_idle()
    return _proc


def running() -> bool:
    with _lock:
        return _proc is not None and _proc.poll() is None


def _healthy(port: int) -> bool:
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            c.request("GET", "/health")
            r = c.getresponse()
            return r.status == 200 and b"ok" in r.read()
        finally:
            c.close()
    except (OSError, http.client.HTTPException):
        return False


def ensure_started(progress_sec: Callable[[int], None], cancel: threading.Event) -> None:
    """Запускает сервер, если не запущен, и ждёт /health. Пока ждёт, раз в секунду зовёт progress_sec(сек)."""
    with _lock:
        # Жив не значит готов: грузящийся сервер тоже ждёт проверки ниже
        proc = _proc if _proc is not None and _proc.poll() is None else _start_process()
        port = _port
    t0 = time.monotonic()
    last = 0
    while True:
        if cancel.is_set():
            raise Cancelled()
        if proc.poll() is not None:
            raise LocalBrainError(f"нейронка упала при запуске, подробности в {log_path()}")
        if _healthy(port):
            break
        elapsed = time.monotonic() - t0
        if elapsed > START_TIMEOUT:
            stop()
            raise LocalBrainError("нейронка не поднялась за полторы минуты")
        sec = int(elapsed)
        if sec >= 1 and sec != last:
            last = sec
            progress_sec(sec)
        time.sleep(0.2)
    touch()


def endpoint() -> str:
    return f"http://127.0.0.1:{_port}/v1"


def api_key() -> str:
    return _key


def _arm_idle() -> None:
    global _timer
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(IDLE_STOP, stop)
        _timer.daemon = True
        _timer.start()


def touch() -> None:
    """Отметить использование: простой считается заново."""
    if running():
        _arm_idle()


def stop() -> None:
    global _proc, _timer
    with _lock:
        if _timer is not None:
            _timer.cancel()
            _timer = None
        p, _proc = _proc, None
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        _close_log()


atexit.register(stop)
