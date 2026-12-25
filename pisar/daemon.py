"""Гига Голос для Linux — демон диктовки со всем, что умеет Windows-версия.

Держите (или нажмите) клавишу, говорите — текст вставится в активное окно.
Сверху над распознаванием:

- «э-э» и «м-м» убираются, длинные тире становятся запятыми, свой словарь
  замен («гитхаб» → «GitHub»);
- «…, Голос, отмена» — ничего не вставлять;
- «…текст. Голос, переведи на английский» — команда Мозгу над текстом;
- выделили текст и сказали команду — Мозг правит выделенное;
- «Голос, ещё раз[, короче]» — переделать прошлую диктовку и заменить её;
  обращения («Голос», «Гига Голос») задаются в настройках (wake_words);
- «править каждую диктовку» — всё через Мозг (короткие — как есть);
- простой синтаксис, свой знак в конце;
- плашка «Слушаю / Распознаю / Причёсываю…», трей, окно настроек;
- если запущен pisar --serve, распознаём через него и не держим вторую
  копию модели (−500 МБ); иначе модель своя и выгружается после простоя;
- на время записи приглушаем звук, если что-то играет.

Мозг — любой OpenAI-совместимый сервер, профили задаёт пользователь,
или llama.cpp на этом компьютере. Что бы ни случилось с Мозгом, диктовка не
ломается: вставляется распознанный текст, а выделенное не трогается.

Запуск: python -m pisar.daemon (из папки установки, Python из venv).
"""
from __future__ import annotations

import io
import hashlib
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import uuid
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from . import brain, config, history, textproc  # noqa: E402

SYSTEM_PYTHON = "/usr/bin/python3"   # GTK живёт в системном python, не в venv
SOUNDS = "/usr/share/sounds/freedesktop/stereo/"
SOUND_START = SOUNDS + "audio-volume-change.oga"
SOUND_DONE = SOUNDS + "message.oga"
REDO_WINDOW = 120.0      # «<обращение>, ещё раз» — только пока прошлая вставка свежая
SELECTION_FRESH = 30.0   # выделение старше — не считаем: его давно забыли

RUNTIME = config.RUNTIME_DIR


def log(*args) -> None:
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def player() -> str | None:
    return shutil.which("paplay") or shutil.which("pw-play")


def beep(path: str) -> None:
    p = player()
    if p and os.path.exists(path):
        try:
            proc = subprocess.Popen([p, path], stderr=subprocess.DEVNULL)
        except OSError:
            return
        threading.Thread(target=proc.wait, daemon=True).start()   # без зомби


def gui_env() -> dict:
    """Окружение для GTK-процессов: только нужное, по белому списку. Если демон
    запустили из приложения-snap (VS Code и т. п.), в окружении его библиотеки
    и схемы GSettings, и системный python с GTK на них падает."""
    keep = ("HOME", "USER", "LOGNAME", "PATH", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
            "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP",
            "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "DBUS_SESSION_BUS_ADDRESS",
            "LANG", "LANGUAGE")
    env = {k: v for k, v in os.environ.items()
           if k in keep or k.startswith(("LC_", "PISAR_"))}
    env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    return env


# ─────────────────────────── плашка ───────────────────────────

def stop_proc(proc) -> None:
    """Остановить запись и подобрать процесс, чтобы не оставались зомби."""
    proc.terminate()
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


class Overlay:
    """Отдельный процесс (pisar/overlay.py, GTK3 через XWayland), команды —
    JSON-строками в stdin. Упал — молча живём без плашки."""

    def __init__(self, on_cancel):
        self.proc = None
        self.on_cancel = on_cancel
        self.lock = threading.Lock()
        self.started = 0.0
        self.dead_until = 0.0   # плашка падает сразу после запуска — не перезапускаем её 12 раз в секунду

    def send(self, **msg) -> None:
        if not daemon.cfg.get("show_overlay", True):
            return
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                now = time.monotonic()
                if self.proc is not None and now - self.started < 5:
                    log("плашка упала при запуске, попробую через 30 с")
                    self.dead_until = now + 30
                self.proc = None
                if now < self.dead_until:
                    return
                try:
                    self.proc = subprocess.Popen([SYSTEM_PYTHON, "-m", "pisar.overlay"], cwd=ROOT,
                                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                 text=True, env=gui_env())
                except OSError:
                    self.dead_until = now + 30
                    return
                self.started = now
                threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
            try:
                self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError):
                # процесс уже умер или умирает: poll() при следующей отправке его подберёт
                pass

    def _read(self, proc) -> None:
        try:
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                try:
                    if msg.get("cancel"):
                        self.on_cancel()
                    elif "moved" in msg:
                        x, y = msg["moved"]
                        config.update(overlay_x=int(x), overlay_y=int(y))
                except Exception as e:  # noqa: BLE001 — поток чтения плашки не должен умирать
                    log("плашка:", e)
        finally:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    def hint(self, text: str, ms: int = 3500) -> None:
        log("подсказка:", text)
        self.send(hint=text, ms=ms)


# ─────────────────────────── выделенный текст ───────────────────────────

class Selected(str):
    """Выделенный текст; copied — он же лежит в буфере обмена, то есть его копировали."""
    copied = False


class Selection:
    """Выделенный текст — это PRIMARY. Но PRIMARY живёт, пока не выделят
    что-то другое: выделенное час назад превращало бы любую диктовку в
    команду над ним. Поэтому запоминаем, когда PRIMARY менялся, и верим
    только свежему выделению, причём не нашей собственной вставке."""

    def __init__(self, wayland: bool):
        self.changed_at = 0.0
        self.seen = None               # отпечаток последнего выделения (сам текст не храним)
        self.changed = threading.Event()
        self.ours = b""
        self.wayland = wayland
        threading.Thread(target=self._watch, daemon=True).start()

    def _primary_changed(self, sel: str) -> None:
        if sel == "primary":
            self.changed.set()

    def _note_changes(self) -> None:
        """Сигнал о смене PRIMARY приходит и без нового выделения (например, при переходе
        между окнами). Свежим считаем, только если изменилось содержимое."""
        while True:
            self.changed.wait()
            time.sleep(0.1)            # пока тянут мышью, сигналы идут пачкой
            self.changed.clear()
            self._note(daemon.backend.grab("primary"))

    def _note(self, got) -> None:
        mark = hashlib.sha256(got[1]).digest() if got and got[1].strip() else None
        if mark is not None and mark != self.seen:
            self.seen = mark
            self.changed_at = time.monotonic()

    def _watch(self) -> None:
        clip = getattr(daemon.backend, "clip", None) if self.wayland else None
        if clip is not None:
            # Помощник XWayland сам сообщает о новом выделении (GNOME не умеет wl-paste --watch).
            self._note(daemon.backend.grab("primary"))
            self.changed_at = 0.0      # выделенное до запуска — не свежее
            daemon.backend.on_selection_change = self._primary_changed
            threading.Thread(target=self._note_changes, daemon=True).start()
            return
        if self.wayland and shutil.which("wl-paste"):
            # wl-paste --watch запускает команду при каждой смене PRIMARY.
            p = subprocess.Popen(["wl-paste", "--primary", "--watch", "echo", "x"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for _ in p.stdout:
                self.changed_at = time.monotonic()
            return
        # X11: xclip ждать смены не умеет — сверяем раз в полсекунды.
        last = None
        while True:
            r = subprocess.run(["xclip", "-o", "-selection", "primary"], capture_output=True)
            cur = r.stdout if r.returncode == 0 else b""
            if last is not None and cur != last:
                self.changed_at = time.monotonic()
            last = cur
            time.sleep(0.5)

    def forget(self) -> None:
        """После вставки прежнего выделения на экране уже нет."""
        self.changed_at = 0.0

    def take(self) -> str | None:
        if time.monotonic() - self.changed_at > SELECTION_FRESH:
            return None
        got = daemon.backend.grab("primary")
        if not got or not got[0].startswith(("text", "UTF8", "STRING")):
            return None
        data = got[1]
        if not data.strip() or data == self.ours:
            return None
        clip = daemon.backend.grab("clipboard")
        text = Selected(data.decode(errors="replace")[:20000])
        text.copied = bool(clip and clip[1].strip() == data.strip())
        return text


# ─────────────────────────── громкость ───────────────────────────

class Ducker:
    """На время записи тише: музыка из динамиков попадает в микрофон и
    мешает распознаванию. Трогаем громкость, только если что-то играет,
    и возвращаем ровно ту, что была."""

    def __init__(self):
        self.saved = None
        self.lock = threading.Lock()

    @staticmethod
    def playing() -> bool:
        try:
            nodes = json.loads(subprocess.run(["pw-dump"], capture_output=True, timeout=2).stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
        for n in nodes:
            info = n.get("info") or {}
            if info.get("state") == "running" and \
                    (info.get("props") or {}).get("media.class") == "Stream/Output/Audio":
                return True
        return False

    def duck(self, percent: int, still_recording) -> None:
        """Вызывается из таймера; still_recording() — запись ещё идёт (иначе restore уже прошёл)."""
        if not shutil.which("wpctl") or not self.playing():
            return
        with self.lock:
            if self.saved is not None or not still_recording():
                return
            r = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True)
            try:
                vol = float(r.stdout.split()[1])
            except (IndexError, ValueError):
                return
            self.saved = vol
            subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{vol * percent / 100:.3f}"])

    def restore(self) -> None:
        with self.lock:
            if self.saved is None:
                return
            subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{self.saved:.3f}"])
            self.saved = None


# ─────────────────────────── распознавание ───────────────────────────

class Recognizer:
    """Через запущенный pisar --serve, если он есть: модель там уже в памяти.
    Иначе своя модель, загружается при первой диктовке и выгружается после
    free_model_minutes простоя."""

    def __init__(self):
        self.engine = None
        self.lock = threading.Lock()
        self.used = time.monotonic()
        threading.Thread(target=self._unloader, daemon=True).start()

    def server_alive(self, url: str) -> bool:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=0.5) as r:
                return r.status == 200
        except OSError:
            return False

    def via_server(self, url: str, wav: bytes) -> str:
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"take.wav\"\r\n"
                "Content-Type: audio/wav\r\n\r\n").encode() + wav + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(url.rstrip("/") + "/v1/audio/transcriptions", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())["text"]

    def load(self):
        with self.lock:
            if self.engine is None:
                import giga_core
                log("загружаю модель распознавания…")
                self.engine = giga_core.Engine()
            self.used = time.monotonic()
            return self.engine

    def transcribe(self, wav_path: str) -> str:
        cfg = daemon.cfg
        if cfg.get("use_server", True) and self.server_alive(cfg.get("server_url", "")):
            try:
                with open(wav_path, "rb") as f:
                    return self.via_server(cfg["server_url"], f.read())
            except Exception as e:  # сервер упал посреди — считаем сами
                log(f"сервер распознавания не ответил ({e}), считаю сам")
        return self.load().transcribe(wav_path)

    def _unloader(self) -> None:
        while True:
            time.sleep(30)
            minutes = daemon.cfg.get("free_model_minutes", 0) if daemon else 0
            with self.lock:
                if self.engine is not None and minutes and time.monotonic() - self.used > minutes * 60:
                    self.engine = None
                    log("модель выгружена после простоя")


# ─────────────────────────── демон ───────────────────────────

class Daemon:
    def __init__(self):
        self.cfg = config.load()
        self.cfg_mtime = config.mtime()
        self.dictionary = config.load_dictionary()
        brain.set_wake_words(self.cfg.get("wake_words", brain.DEFAULT_WAKE_WORDS))
        wayland = os.environ.get("XDG_SESSION_TYPE") != "x11"
        from . import backends
        self.backend = backends.Wayland() if wayland else backends.X11()
        # Короткое нажатие без голоса — «нажал и отпустил», а не конец записи (см. backends).
        self.backend.heard_voice = lambda: self.voice is None or self.last_voice > self.started
        self.wayland = wayland
        self.jobs = queue.Queue()
        self.rec = None          # (процесс записи, буфер, поток чтения)
        self.started = 0.0
        self.want_send = False
        self.state = "idle"
        self.last_text = ""      # что вставили последним (для «скопировать»)
        self.last_raw = ""       # что сказали (для «ещё раз»)
        self.last_inserted = ""  # ровно то, что ушло в окно (для стирания)
        self.last_at = 0.0
        self.selection_at_press = None
        self.tail_done = None    # Event, пока дослушиваем фразу после «стоп»
        self.voice = None        # поток детектора голоса текущей записи
        self.last_voice = 0.0
        self.overlay = None
        self.selection = None
        self.ducker = Ducker()
        self.recognizer = None
        self.recorder_cmd = self._recorder()

    @staticmethod
    def _recorder() -> list:
        if shutil.which("parec"):
            return ["parec", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=50"]
        if shutil.which("pw-record"):
            return ["pw-record", "--rate=16000", "--channels=1", "--format=s16",
                    "--latency=50ms", "--raw", "-"]
        sys.exit("нет ни parec, ни pw-record: sudo apt install pulseaudio-utils")

    # ── настройки на лету
    def reload(self) -> None:
        self.cfg = config.load()
        self.cfg_mtime = config.mtime()
        self.dictionary = config.load_dictionary()
        brain.set_wake_words(self.cfg.get("wake_words", brain.DEFAULT_WAKE_WORDS))
        log("настройки перечитаны")

    def brain_usable(self) -> bool:
        b = self.cfg.get("brain", "off")
        if b == "local":
            try:
                from . import local_brain
                return local_brain.downloaded()
            except Exception:
                return False
        if b == "server":
            prof = self.cfg.get("profiles", {}).get(self.cfg.get("brain_profile", ""))
            return bool(prof and prof.get("url") and prof.get("model"))
        return False

    # ── запись
    def recording(self) -> bool:
        return self.rec is not None

    def down(self, send: bool = False) -> None:
        t0 = time.monotonic()
        if config.mtime() != self.cfg_mtime:
            self.reload()
        self.want_send = send
        beep(SOUND_START)
        self.started = time.monotonic()
        # Выделение берём в момент нажатия: к концу фразы оно уже то же,
        # но так честнее, и вставка над ним не путается с нашей.
        self.selection_at_press = self.selection.take() \
            if self.brain_usable() and self.cfg.get("brain_on_selection", True) else None
        buf = bytearray()
        self.voice = self._vad_stream()
        self.last_voice = 0.0
        proc = subprocess.Popen(self.recorder_cmd, stdout=subprocess.PIPE)
        reader = threading.Thread(target=self._read_audio, args=(proc, buf), daemon=True)
        self.rec = (proc, buf, reader)
        reader.start()
        self.state = "listening"
        t_rec = time.monotonic()
        self.overlay.send(show="listening", level=-60)
        log(f"нажатие: запись через {(t_rec - t0) * 1000:.0f} мс, плашке сказано через "
            f"{(time.monotonic() - t0) * 1000:.0f} мс")
        if self.cfg.get("duck_volume", True):
            # После стартового сигнала: иначе он сам оказался бы приглушён.
            rec = self.rec
            threading.Timer(0.25, self.ducker.duck,
                            args=(int(self.cfg.get("duck_percent", 25)), lambda: self.rec is rec)).start()
        if getattr(self.backend, "latched", False):
            self.overlay.send(locked=True, since=time.time())

    def _read_audio(self, proc, buf: bytearray) -> None:
        last = 0.0
        while True:
            chunk = proc.stdout.read(1600)   # 50 мс
            if not chunk:
                break
            buf.extend(chunk)
            now = time.monotonic()
            if self.voice is not None:
                try:
                    if any(p > 0.5 for p in self.voice.feed(chunk)):
                        self.last_voice = now
                except Exception as e:
                    log(f"детектор голоса сломался ({e}), дослушивание выключено")
                    self.voice = None
            if now - last > 0.08:
                last = now
                db = loudness(bytes(buf[-3200:]))
                if db is not None:
                    self.overlay.send(level=db)
                # Нажали коротко и отпустили: запись пошла сама — показать таймер.
                if getattr(self.backend, "latched", False) and not getattr(self, "_locked_shown", False):
                    self._locked_shown = True
                    self.overlay.send(locked=True, since=time.time())

    def _vad_stream(self):
        if not self.cfg.get("voice_tail", True):
            return None
        from . import vad
        path = vad.find_model()
        if not path:
            return None
        try:
            return vad.Stream(path)
        except Exception as e:
            log(f"детектор голоса не загрузился: {e}")
            return None

    def up(self, send: bool = False, held: float | None = None) -> None:
        if self.rec is None:
            return
        if self.tail_done is not None:
            # Ещё раз нажали, пока дослушиваем: значит, хватит ждать.
            self.tail_done.set()
            return
        if self.cfg.get("voice_tail", True) and held != 0.0:
            # Ещё говорят — дослушиваем в отдельном потоке, клавиатуру не держим.
            self.tail_done = threading.Event()
            threading.Thread(target=self._tail, args=(send, held, self.tail_done), daemon=True).start()
            return
        self._stop(send, held)

    def _tail(self, send, held, done: threading.Event) -> None:
        """Нажали «стоп» — ещё не конец: ждём, пока не будет voice_tail_ms
        тишины в голосе, считая от нажатия. Говорят дальше — ждём дальше,
        но не дольше voice_tail_max_s. Без детектора голоса — просто пауза."""
        tail = self.cfg.get("voice_tail_ms", 1200) / 1000
        pressed = time.monotonic()
        limit = pressed + float(self.cfg.get("voice_tail_max_s", 8))
        rec = self.rec
        log("дослушиваю…")
        self.overlay.send(show="thinking", label="Договаривайте…")
        while not done.is_set() and time.monotonic() < limit:
            quiet_since = max(self.last_voice, pressed) if self.voice is not None else pressed
            if time.monotonic() - quiet_since >= tail:
                break
            done.wait(0.05)
        if self.tail_done is done:
            self.tail_done = None
        if self.rec is not rec:
            return   # пока ждали, запись отменили (✕) — а может, уже идёт новая: её не трогаем
        self._stop(send, held)

    def _stop(self, send: bool, held: float | None) -> None:
        if self.rec is None:
            return
        (proc, buf, reader), self.rec = self.rec, None
        stop_proc(proc)
        reader.join(timeout=1)
        self._locked_shown = False
        self.ducker.restore()
        if held is None:
            held = time.monotonic() - self.started
        self.overlay.send(locked=False)
        self.jobs.put((bytes(buf), held, send or self.want_send, self.selection_at_press))
        self.selection_at_press = None

    def cancel(self) -> None:
        """✕ на плашке: запись выбрасывается, ничего не вставляется."""
        if self.rec is None:
            return
        (proc, _, _), self.rec = self.rec, None
        if self.tail_done is not None:
            self.tail_done.set()
            self.tail_done = None
        stop_proc(proc)
        self.ducker.restore()
        if hasattr(self.backend, "latched"):
            self.backend.latched = False
        self._locked_shown = False
        self.state = "idle"
        self.overlay.send(hide=True, done=False)   # не вставили — без «Готово»
        log("запись отменена")

    # ── обработка
    def worker(self) -> None:
        while True:
            try:
                self.process(*self.jobs.get())
            except Exception:
                traceback.print_exc()
                self.overlay.send(hide=True, done=False)   # не вставили — без «Готово»
            finally:
                self.state = "idle"

    def brain_run(self, body: str, command: str | None, selection: bool) -> tuple[str | None, str | None]:
        """(ответ, None) или (None, причина по-человечески)."""
        from . import llm
        self.state = "thinking"
        try:
            answer = llm.transform(self.cfg, body, command, selection,
                                   lambda label: self.overlay.send(show="thinking", label=label))
            return answer, None
        except Exception as e:
            log(f"Мозг не справился: {e}")
            return None, str(e)

    def process(self, pcm: bytes, held: float, send: bool, selected: str | None) -> None:
        cfg = self.cfg
        if held < cfg.get("min_hold_ms", 400) / 1000:
            self.overlay.send(hide=True, done=False)   # не вставили — без «Готово»
            return
        db = loudness(pcm[int(0.3 * 16000) * 2:])
        level = "коротко, без проверки" if db is None else f"{db:.1f} дБ"
        min_db = float(cfg.get("min_db", -35))
        if db is not None and db < min_db:
            log(f"{held:.1f}s, {level}, тишина (порог {min_db:.1f})")
            self.overlay.send(hide=True, done=False)   # не вставили — без «Готово»
            return

        self.state = "recognizing"
        self.overlay.send(show="recognizing")
        fd, wav = tempfile.mkstemp(prefix="pisar-", suffix=".wav", dir=RUNTIME or None)
        os.close(fd)
        try:
            with wave.open(wav, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(pcm)
            if cfg.get("keep_last_recording"):
                os.makedirs(config.DATA_DIR, exist_ok=True)
                shutil.copy(wav, os.path.join(config.DATA_DIR, "last.wav"))
            text = self.recognizer.transcribe(wav)
        finally:
            os.remove(wav)
        log(f"{held:.1f}s, {level}, {len(text)} симв.")
        text = brain.postprocess(text, cfg, self.dictionary)
        if not text:
            self.overlay.send(hide=True, done=False)   # не вставили — без «Готово»
            return

        kept = brain.cancelled_body(text)
        if kept is not None:
            if kept:
                self.last_text = kept
            self.overlay.hint("Отменено, ничего не вставил", 2500)
            return

        # «<обращение>, ещё раз[, команда]»: переделать прошлую диктовку и заменить её.
        redo = brain.parse_redo(text)
        if redo is not None:
            self.redo(redo)
            return

        raw = text
        edited_selection = brain_command = False
        failure = None
        if selected and getattr(selected, "copied", False) and not brain.has_address(text):
            log("этот текст скопировали, а не выделили для правки — обычная диктовка")
            selected = None
        if selected:
            log(f"Мозг над выделенным, {len(selected)} симв.")
            answer, failure = self.brain_run(selected, brain.strip_address(text), True)
            if answer is None:
                # Поверх выделенного текста пользователя сказанное не вставляем никогда, но и
                # не теряем: выделение могло быть случайным, а человек — просто диктовать.
                said = text.strip()
                # Ничего не вставили: «ещё раз» не должен стирать по фокусу прошлую диктовку.
                self.last_inserted, self.last_at = "", time.monotonic()
                where = "в буфере обмена: вставьте Ctrl+V"
                if said:
                    try:
                        self.backend.put("clipboard", said.encode())
                    except Exception as e:  # noqa: BLE001
                        log(f"сказанное не легло в буфер: {e}")
                        where = "в истории"
                    self.remember(said)
                    self.last_text = said
                self.overlay.hint(f"Мозг не справился: {failure}. Выделенное не тронуто, "
                                  f"сказанное — {where}", 7000)
                return
            if len(text.split()) > 5:
                self.remember(text.strip())   # если это всё же была диктовка — она в истории
            text, edited_selection = answer, True
        elif self.brain_usable():
            cmd = brain.parse_command(text)
            if cmd or (cfg.get("brain_every_take") and
                       not brain.too_short_to_edit(text, cfg.get("brain_skip_short", True))):
                body = cmd[0] if cmd else text
                brain_command = cmd is not None
                answer, failure = self.brain_run(body, cmd[1] if cmd else None, False)
                text = answer or body   # не справился — вставляем сказанное, без команды
                raw = body

        if not edited_selection and not brain_command:
            if cfg.get("simple_syntax"):
                text = textproc.simple_syntax(text)
            if cfg.get("end_mark"):
                text = textproc.apply_end_mark(text, cfg["end_mark"])
        if text and not edited_selection and not send and not text[-1].isspace():
            text += " "   # чтобы следующая диктовка не прилипла к этой
        if not text.strip():
            self.overlay.send(hide=True, done=False)   # не вставили — без «Готово»
            return

        self.overlay.send(hide=True)
        self.remember(text.strip())
        self.insert(text, replace_selection=edited_selection, send=send)
        self.selection.forget()
        self.last_text, self.last_raw = text.strip(), raw
        self.last_inserted = "" if edited_selection else text
        self.last_at = time.monotonic()
        if failure:
            self.overlay.hint(f"Мозг не справился: {failure}. Вставлен текст без правки.", 5000)
        elif edited_selection:
            self.overlay.hint("Готово. Вернуть как было: Ctrl+Z", 2500)

    def redo(self, command: str) -> None:
        if not self.last_inserted or time.monotonic() - self.last_at > REDO_WINDOW:
            self.overlay.hint("Переделывать нечего: прошлая диктовка не свежая или была над выделенным", 4000)
            return
        if not self.brain_usable():
            self.overlay.hint("Чтобы переделать, включите Мозг", 3500)
            return
        answer, failure = self.brain_run(self.last_raw, command or None, False)
        if answer is None:
            self.overlay.hint(f"Мозг не справился: {failure}. Ничего не менял.", 5000)
            return
        new = answer + (" " if self.last_inserted.endswith(" ") else "")
        self.overlay.send(hide=True)
        # Стираем ровно столько знаков, сколько вставили, и вставляем новый вариант.
        self.backend.backspace(len(self.last_inserted))
        time.sleep(0.05)
        self.insert(new, replace_selection=False, send=False)
        self.remember(new.strip())
        self.last_text, self.last_inserted, self.last_at = new.strip(), new, time.monotonic()

    def remember(self, text: str) -> None:
        """В историю (pisar/history.py) — тот же файл читают главное окно и окно истории."""
        try:
            history.append(text)
        except OSError as e:
            log(f"история не записалась: {e}")

    def recent_history(self) -> list:
        """Последние 30 записей из файла истории — для главного окна."""
        try:
            items = history.recent(30)
        except OSError:
            return []
        return [{"time": history.short_label(e["t"]), "t": e["t"], "text": e["text"]}
                for e in items]

    def insert(self, text: str, replace_selection: bool, send: bool) -> None:
        cfg = self.cfg
        if cfg.get("insert_mode") == "type" and not self.wayland:
            self.backend.type_text(text)
        else:
            keep = cfg.get("keep_on_clipboard", False)
            # Возвращаем прежний буфер не сразу: медленное окно забирает вставку не мгновенно,
            # и раньше ему мог достаться уже возвращённый прежний буфер (например, пароль).
            delay = 0 if keep else max(cfg.get("clipboard_restore_ms", 1500), 1000) / 1000
            sels = ("clipboard",) if replace_selection else ("clipboard", "primary")
            old = {}
            if delay:
                for s in sels:
                    # Пароль от менеджера паролей не запоминаем и обратно не кладём.
                    if not self.backend.is_secret(s):
                        old[s] = self.backend.grab(s)
            data = text.encode()
            if replace_selection:
                # Поверх выделения — Ctrl+V из CLIPBOARD: PRIMARY не трогаем,
                # иначе окно может снять выделение раньше вставки.
                self.backend.put("clipboard", data)
                self.backend.press_ctrl_v()
            else:
                for s in ("clipboard", "primary"):
                    self.backend.put(s, data)
                self.selection.ours = data
                self.backend.press_paste()
            if send:
                time.sleep(0.05)
                self.backend.press_enter()
            beep(SOUND_DONE)
            if old:
                try:
                    time.sleep(delay)
                    for s in ("primary", "clipboard"):
                        prev = old.get(s)
                        if prev is None:
                            continue
                        # Текст уже вставлен: не вернулся прежний буфер — не беда, но
                        # исключение отсюда сломало бы учёт вставленного («ещё раз»).
                        try:
                            now = self.backend.grab(s)
                            if now is None or now[1] != data:
                                continue  # буфер уже сменил кто-то другой — не затираем
                            self.backend.put(s, prev[1], prev[0])
                        except Exception as e:  # noqa: BLE001
                            log(f"прежний буфер {s} не вернулся: {e}")
                finally:
                    old.clear()           # прежнее содержимое в памяти не держим
            return
        if send:
            self.backend.press_enter()
        beep(SOUND_DONE)

    # ── управление из трея и окна настроек
    def serve_control(self) -> None:
        if not config.SOCKET_PATH:
            return
        try:
            os.unlink(config.SOCKET_PATH)
        except FileNotFoundError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(config.SOCKET_PATH)
        os.chmod(config.SOCKET_PATH, 0o600)
        srv.listen(4)
        while True:
            conn, _ = srv.accept()
            with conn:
                try:
                    line = conn.makefile("r", encoding="utf-8").readline()
                    reply = self.control(json.loads(line))
                except Exception as e:
                    reply = {"ok": False, "error": str(e)}
                try:
                    conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode())
                except OSError:
                    pass

    def control(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd == "status":
            try:
                from . import autostart
                auto = autostart.enabled()
            except Exception:
                auto = False
            state = "listening" if self.recording() else self.state
            return {"state": state, "brain": self.cfg.get("brain", "off"),
                    "profile": self.cfg.get("brain_profile", ""),
                    "every_take": self.cfg.get("brain_every_take", False),
                    "on_selection": self.cfg.get("brain_on_selection", True),
                    "last": self.last_text, "autostart": auto,
                    "hotkey_backend": getattr(self.backend, "mode", "x11"),
                    "history": self.recent_history()}
        if cmd == "set":
            key = req.get("key")
            if key not in ("brain", "brain_profile", "brain_every_take", "brain_on_selection"):
                return {"ok": False, "error": "нельзя"}
            config.update(**{key: req.get("value")})
            self.reload()
            return {"ok": True}
        if cmd == "copy_last":
            if self.last_text:
                self.backend.put("clipboard", self.last_text.encode())
            return {"ok": bool(self.last_text)}
        if cmd == "copy":
            text = str(req.get("text", ""))
            if text:
                self.backend.put("clipboard", text.encode())
            return {"ok": bool(text)}
        if cmd == "set_hotkeys":
            return self.set_hotkeys(req.get("dictate"), req.get("dictate-send"))
        if cmd == "toggle":
            # Своё сочетание GNOME (нет портала) или giga-golos-ctl из терминала.
            if req.get("source") == "gnome-key" and getattr(self.backend, "mode", "") != "gnome":
                return {"ok": False, "error": "клавиша сейчас ловится не через сочетание GNOME"}
            toggle = getattr(self.backend, "toggle", None)
            if toggle is None:
                return {"ok": False, "error": "нажал — нажал из команды есть только под Wayland"}
            threading.Thread(target=toggle, args=(bool(req.get("send")),), daemon=True).start()
            return {"ok": True}
        if cmd == "rebind":
            # Под Wayland — системное окно смены сочетаний через портал, для нашей же сессии.
            configure = getattr(self.backend, "configure_shortcuts", None)
            return {"ok": bool(configure and configure())}
        if cmd == "reload":
            self.reload()
            return {"ok": True}
        if cmd == "quit":
            threading.Timer(0.2, lambda: os._exit(0)).start()
            return {"ok": True}
        return {"ok": False, "error": f"не знаю команды {cmd}"}

    def set_hotkeys(self, key, send) -> dict:
        """Новые сочетания под Wayland: пожелание в hotkey.conf, сброс привязки GNOME
        и перезапуск — портал привяжет заново и GNOME попросит подтвердить."""
        if not self.wayland:
            return {"ok": False, "error": "смена клавиши из окна работает только под Wayland"}
        from . import ui_common
        good = re.compile(r"^(<[A-Za-z]+>)*[A-Za-z0-9_]+$")
        if getattr(self.backend, "mode", "") == "gnome":
            # Своё сочетание GNOME: пишем сразу, без перезапуска и окна подтверждения.
            from . import gnome_keys
            values = {}
            for sid, v in (("dictate", key), ("dictate-send", send)):
                if v:
                    problem = "" if good.match(str(v)) else f"непонятное сочетание: {v}"
                    problem = problem or ui_common.accel_problem(str(v), "gnome", sid)
                    if problem:
                        return {"ok": False, "error": problem}
                    values[sid] = str(v)
            if not values:
                return {"ok": False, "error": "нечего менять"}
            gnome_keys.apply(values)
            log("новые сочетания GNOME:", values)
            return {"ok": True, "message": "Готово: новая клавиша работает сразу"}
        values = {}
        for name, v in (("PISAR_WAYLAND_KEY", key), ("PISAR_WAYLAND_SEND", send)):
            if v:
                if not good.match(str(v)):
                    return {"ok": False, "error": f"непонятное сочетание: {v}"}
                values[name] = ui_common.to_portal(str(v))
        if not values:
            return {"ok": False, "error": "нечего менять"}
        from . import backends
        backends.write_settings(values)
        subprocess.run(["dconf", "reset", "-f",
                        f"/org/gnome/settings-daemon/global-shortcuts/{config.APP_ID}/"], check=False)
        log("новые клавиши:", values, "— перезапускаюсь")
        threading.Timer(0.3, self._restart).start()
        return {"ok": True}

    @staticmethod
    def _restart() -> None:
        # Тот же процесс и тот же scope (app id для портала сохраняется); сокеты и трубы
        # к плашке и помощнику портала закрываются, они завершатся сами.
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, "-m", "pisar.daemon"])

    def run(self) -> None:
        self.overlay = Overlay(self.cancel)
        # Плашку запускаем сразу: её окно должно успеть стать прозрачным до первой записи,
        # иначе первая же диктовка мелькнёт чёрным прямоугольником.
        self.overlay.send(warm=True)
        # Детектор голоса грузится ~0,8 с: заранее, а не при первом нажатии клавиши.
        threading.Thread(target=self._vad_stream, daemon=True).start()
        self.selection = Selection(self.wayland)
        self.recognizer = Recognizer()
        threading.Thread(target=self.worker, daemon=True).start()
        threading.Thread(target=self.serve_control, daemon=True).start()
        if not os.environ.get("PISAR_NO_TRAY"):
            subprocess.Popen([SYSTEM_PYTHON, "-m", "pisar.tray"], cwd=ROOT, env=gui_env())
        # Микрофон после загрузки спит; будим, чтобы первая фраза не потеряла слог.
        subprocess.run(["timeout", "0.3", *self.recorder_cmd], stdout=subprocess.DEVNULL)
        # Сервер не поднят — грузим свою модель сразу, а не на первой фразе.
        if not (self.cfg.get("use_server", True) and self.recognizer.server_alive(self.cfg.get("server_url", ""))):
            threading.Thread(target=self.recognizer.load, daemon=True).start()
        self.backend.run(self.down, self.up, self.recording)


def loudness(pcm: bytes):
    """Громкость самых громких 100 мс, дБ от полной шкалы, не ниже -100."""
    import numpy as np
    a = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
    if not len(a):
        return None
    rms = max(np.sqrt((a[i:i + 1600] ** 2).mean()) for i in range(0, len(a), 1600))
    return max(-100.0, float(20 * np.log10(rms + 1e-10)))


daemon: Daemon | None = None


def in_own_scope() -> bool:
    try:
        with open("/proc/self/cgroup") as f:
            return config.APP_ID in f.read()
    except OSError:
        return False


def main() -> None:
    global daemon
    from . import rename
    rename.migrate()          # данные прежней установки «Гига Писарь», если есть
    wayland = os.environ.get("XDG_SESSION_TYPE") != "x11"
    if wayland and not in_own_scope() and shutil.which("systemd-run") and not os.environ.get("PISAR_NO_SCOPE"):
        # Портал узнаёт приложение по scope: без своего — «An app id is required».
        os.environ["PISAR_NO_SCOPE"] = "1"
        os.execvp("systemd-run", ["systemd-run", "--user", "--scope", "--quiet",
                                  f"--unit=app-{config.APP_ID}-{os.getpid()}.scope",
                                  sys.executable, "-m", "pisar.daemon", *sys.argv[1:]])
    daemon = Daemon()
    daemon.run()


if __name__ == "__main__":
    main()
