#!/usr/bin/env python
"""Гига Писарь для Linux — диктовка по горячей клавише. X11 и Wayland.

X11: держите правый Ctrl, говорите, отпустите — текст вставится в активное
окно. С Shift (правый Ctrl + Shift) после вставки ещё нажмётся Enter:
наговорил и сразу отправил в чат.

Wayland: клавишу назначает сама система через портал GlobalShortcuts — при
первом запуске она покажет окно «Разрешить». Сочетаний два: «диктовка»
и «диктовка с Enter». Если система присылает отпускание клавиши (GNOME и KDE
присылают для обычных клавиш вроде F8), работает так же, как в X11: держите
и говорите. Короткое нажатие — запись идёт сама, остановить тем же
сочетанием. Для клавиши-модификатора (правый Ctrl) GNOME отпускание не
присылает, поэтому там всегда так: нажал — пишет, нажал ещё раз — вставил.

Текст вставляется через буфер обмена, а через PISAR_CLIPBOARD_MS миллисекунд
(по умолчанию 300) в буфер возвращается то, что там было. 0 — не возвращать.

История диктовок пишется в $XDG_RUNTIME_DIR/pisar-history.log. Эта папка
живёт в памяти и пропадает при выключении. Ротация по размеру: два файла
по 256 КБ. Без XDG_RUNTIME_DIR истории нет.

Настройки через переменные среды (их можно дописать в Exec автозапуска,
например `env PISAR_MIN_DB=-40 python hotkey.py`):

  PISAR_KEY           X11: клавиша, имя из pynput.keyboard.Key: f9, ctrl_r, alt_r, ... (f9)
  PISAR_WAYLAND_KEY   Wayland: пожелание для «диктовки» при первой привязке (F9)
  PISAR_WAYLAND_SEND  Wayland: пожелание для «диктовки с Enter» (ALT+F9)
                      Это только пожелания: привязку хранит система. Поменять
                      её — giga-golos-daemon --rebind (см. ниже)
  PISAR_MODE          Wayland: auto — держать, где система присылает отпускание,
                      toggle — всегда «нажал — пишет, нажал ещё раз — вставил» (auto)
  PISAR_CLIPBOARD_MS  через сколько вернуть старый буфер, 0 - не возвращать (300)
  PISAR_MIN_HOLD_MS   короче - случайное нажатие, не диктовка (400)
  PISAR_MIN_DB        тише - тишина, не распознаём: v4 на тишине и шуме
                      выдумывает "Okay." и подобное (-35). Громкость каждой
                      записи демон печатает в свой вывод, по ней и подбирать:
                      порог должен быть выше фона и ниже голоса.
                      -100 - проверку выключить.

Те же PISAR_WAYLAND_KEY, PISAR_WAYLAND_SEND и PISAR_MODE можно записать
в ~/.config/giga-pisar/hotkey.conf строками ИМЯ=значение; переменные среды
важнее файла.

Смена клавиши под Wayland:

  giga-golos-daemon --show             что привязано сейчас
  giga-golos-daemon --rebind           открыть Настройки GNOME → Приложения → Гига
                                  Писарь: там можно нажать любое сочетание
  giga-golos-daemon --rebind KEY       новая клавиша (любое имя клавиши: F8, Pause,
                                  Menu, Scroll_Lock, CTRL+ALT+d ...) — система
                                  ещё раз покажет окно «Разрешить»
  giga-golos-daemon --rebind-send KEY  то же для «диктовки с Enter»
  giga-golos-daemon --reset            забыть привязку, спросить заново
  giga-golos-daemon --mode toggle      всегда «нажал — пишет, нажал ещё раз — вставил»
  giga-golos-daemon --mode auto        держать, где можно (обычные клавиши)

Папка с моделью ищется так же, как у pisar: PISAR_MODEL_DIR, потом model рядом.
"""
import glob
import logging.handlers
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# Имя приложения для портала. Совпадает с именем .desktop, который ставит
# install.sh: по нему система показывает, кто просит сочетание.
APP_ID = "io.github.moznoazachem.GigaPisar"

if os.environ.get("XDG_SESSION_TYPE") == "x11":
    SESSION = "x11"
elif os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
    SESSION = "wayland"
else:
    sys.exit("hotkey.py работает в графическом сеансе X11 или Wayland, а здесь "
             f"{os.environ.get('XDG_SESSION_TYPE') or 'неизвестно что'}")


CONF = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                    "giga-pisar", "hotkey.conf")
DCONF_DIR = f"/org/gnome/settings-daemon/global-shortcuts/{APP_ID}/"


def read_conf() -> dict:
    conf = {}
    try:
        with open(CONF, encoding="utf-8") as f:
            for line in f:
                name, sep, value = line.strip().partition("=")
                if sep and not name.startswith("#"):
                    conf[name.strip()] = value.strip()
    except OSError:
        pass
    return conf


def setting(name: str, default: str) -> str:
    return os.environ.get(name) or read_conf().get(name) or default


def write_conf(name: str, value: str) -> None:
    conf = read_conf()
    conf[name] = value
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# Гига Писарь: пожелания для горячих клавиш, см. giga-golos-daemon --help\n")
        f.writelines(f"{k}={v}\n" for k, v in conf.items())
    os.replace(tmp, CONF)


def restart_daemon() -> None:
    """Остановить запущенный демон и поднять заново из меню (gtk-launch кладёт
    его в правильный scope), чтобы он попросил сочетание у системы ещё раз."""
    # pkill -f задел бы и нас самих: в нашей командной строке тот же путь.
    found = subprocess.run(["pgrep", "-f", os.path.join(HERE, "hotkey.py")],
                           capture_output=True, text=True).stdout.split()
    # Полная версия — демон pisar.daemon под службой systemd: её и перезапускаем.
    unit = f"app-{APP_ID}@autostart.service"
    if subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit]).returncode == 0:
        subprocess.run(["systemctl", "--user", "restart", unit])
        print("перезапущен: система покажет окно «Разрешить»")
        return
    found += subprocess.run(["pgrep", "-f", "pisar.daemon"], capture_output=True, text=True).stdout.split()
    for pid in found:
        if int(pid) != os.getpid():
            try:
                os.kill(int(pid), 15)
            except OSError:
                pass
    time.sleep(0.5)
    if shutil.which("gtk-launch") and subprocess.run(
            ["gtk-launch", APP_ID], stderr=subprocess.DEVNULL).returncode == 0:
        print("перезапущен: система покажет окно «Разрешить»")
    else:
        print("запустите Гига Писаря заново из меню приложений")


def command_line() -> None:
    """--show / --rebind / --reset: управление привязкой и выход."""
    args = sys.argv[1:]
    if not args:
        return
    if args[0] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0)
    if SESSION != "wayland":
        sys.exit("под X11 клавиша задаётся переменной PISAR_KEY, см. --help")
    if not shutil.which("dconf"):
        sys.exit("нет dconf: смена клавиши этими командами работает только в GNOME;"
                 " в KDE — Параметры системы → Комбинации клавиш")
    cmd = args[0]
    if cmd == "--show":
        out = subprocess.run(["dconf", "read", DCONF_DIR + "shortcuts"],
                             capture_output=True, text=True).stdout.strip()
        print("в системе:", out or "ничего (привязка будет при первом запуске)")
        print("пожелания:", setting("PISAR_WAYLAND_KEY", "F9"), "/",
              setting("PISAR_WAYLAND_SEND", "ALT+F9"),
              "· режим:", setting("PISAR_MODE", "auto"))
    elif cmd == "--rebind" and len(args) == 1:
        # Там же, где GNOME хранит разрешения приложений, есть и его сочетания:
        # щёлкнуть по сочетанию и нажать новое — любое.
        subprocess.Popen(["gnome-control-center", "applications", APP_ID])
        print("Настройки → Приложения → Гига Писарь → глобальные сочетания: "
              "щёлкните по сочетанию и нажмите новое")
    elif cmd in ("--rebind", "--rebind-send") and len(args) == 2:
        write_conf("PISAR_WAYLAND_KEY" if cmd == "--rebind" else "PISAR_WAYLAND_SEND", args[1])
        subprocess.run(["dconf", "reset", "-f", DCONF_DIR])
        restart_daemon()
    elif cmd == "--reset":
        subprocess.run(["dconf", "reset", "-f", DCONF_DIR])
        restart_daemon()
    elif cmd == "--mode" and len(args) == 2 and args[1] in ("auto", "toggle"):
        write_conf("PISAR_MODE", args[1])
        restart_daemon()
    else:
        sys.exit(f"не понял: {' '.join(args)} (см. --help)")
    sys.exit(0)


command_line()


def in_own_scope() -> bool:
    """Портал узнаёт приложение по systemd-scope или службе, в которой оно
    живёт: app-<id>-….scope или app-…-<id>@….service. Запуск из меню
    и автозапуск кладут нас туда сами, а из терминала мы оказались бы
    в scope терминала."""
    try:
        with open("/proc/self/cgroup") as f:
            return APP_ID in f.read()
    except OSError:
        return False


if SESSION == "wayland" and not in_own_scope() and shutil.which("systemd-run") \
        and not os.environ.get("PISAR_NO_SCOPE"):
    # Перезапускаемся в своём scope: без него портал отвечает
    # «An app id is required». PISAR_NO_SCOPE не даёт уйти в цикл,
    # если systemd почему-то положит нас не туда.
    os.environ["PISAR_NO_SCOPE"] = "1"
    os.execvp("systemd-run", ["systemd-run", "--user", "--scope", "--quiet",
                              f"--unit=app-{APP_ID}-{os.getpid()}.scope",
                              sys.executable, *sys.argv])

import giga_core
import numpy as np

MIN_HOLD = max(10.0, float(os.environ.get("PISAR_MIN_HOLD_MS", "400"))) / 1000
MIN_DB = float(os.environ.get("PISAR_MIN_DB", "-35"))
CLIPBOARD_DELAY = max(0.0, float(os.environ.get("PISAR_CLIPBOARD_MS", "300"))) / 1000
SOUNDS = "/usr/share/sounds/freedesktop/stereo/"
SOUND_START = SOUNDS + "audio-volume-change.oga"
SOUND_DONE = SOUNDS + "message.oga"

# В памяти (tmpfs): запись и история не переживают выключения. Без
# XDG_RUNTIME_DIR записи идут в системную временную папку через mkstemp
# (права 0600, имя случайное), а историю не ведём: класть её в общий /tmp
# под известным именем нельзя.
RUNTIME = os.environ.get("XDG_RUNTIME_DIR")

history = logging.getLogger("history")
history.setLevel(logging.INFO)
history.propagate = False
if RUNTIME:
    _h = logging.handlers.RotatingFileHandler(
        os.path.join(RUNTIME, "pisar-history.log"),
        maxBytes=256 * 1024, backupCount=1, encoding="utf-8",
    )
    _h.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
    history.addHandler(_h)
else:
    history.addHandler(logging.NullHandler())


def scratch(suffix: str) -> str:
    fd, path = tempfile.mkstemp(prefix="pisar-", suffix=suffix, dir=RUNTIME)
    os.close(fd)
    return path


# Записи, оставшиеся от прошлого запуска (выключили посреди очереди,
# не запустился parec), подчищаем при старте. Только давно не менявшиеся:
# свежие могут быть у второго запущенного экземпляра.
_tmp = RUNTIME or tempfile.gettempdir()
for _old in glob.glob(os.path.join(_tmp, "pisar-*.raw")) + glob.glob(os.path.join(_tmp, "pisar-*.wav")):
    try:
        if time.time() - os.path.getmtime(_old) > 60:
            os.remove(_old)
    except OSError:
        pass


# paplay из pulseaudio-utils; где его нет, играет pw-play из PipeWire.
PLAYER = shutil.which("paplay") or shutil.which("pw-play")


def beep(path: str) -> None:
    if PLAYER and os.path.exists(path):
        subprocess.Popen([PLAYER, path], stderr=subprocess.DEVNULL)


EMPTY = ("text/plain;charset=utf-8", b"")
# Служебные цели X11: это не содержимое буфера.
SKIP_TARGETS = ("TARGETS", "TIMESTAMP", "MULTIPLE", "SAVE_TARGETS")


# ─────────────────────────── X11 ───────────────────────────
#
# Слушаем клавиатуру через pynput, буфер — xclip, Shift+Insert — pynput.

class X11:
    def __init__(self):
        from pynput import keyboard
        from Xlib import X, display
        self.keyboard = keyboard
        self.X = X
        self.kbd = keyboard.Controller()
        self.key = getattr(keyboard.Key, os.environ.get("PISAR_KEY", "f9"))
        self.shifts = (keyboard.Key.shift, keyboard.Key.shift_r)
        # Отпускание Shift отслеживать нельзя: при grp:ctrl_shift_toggle X присылает
        # его как ISO_Next_Group, и флаг залипал. Спрашиваем у X текущее состояние.
        self.xroot = display.Display().screen().root
        self.other_key = False  # Ctrl нажат вместе с другой клавишей: это сочетание, а не диктовка
        self.send = False       # во время записи был нажат Shift: после вставки жмём Enter
        # Слушатель видит и наши собственные Shift+Insert и Enter (флаг injected
        # в X11 ненадёжен). Если в это время держат Ctrl для следующей диктовки,
        # чужой Shift превращал её в отправку. Пока вставляем, прочие клавиши глушим.
        self.quiet_until = 0.0

    def hush(self) -> None:
        self.quiet_until = time.monotonic() + 0.2

    def shift_held(self) -> bool:
        return bool(self.xroot.query_pointer().mask & self.X.ShiftMask)

    @staticmethod
    def _xclip_out(sel: str, target: str):
        try:
            return subprocess.run(["xclip", "-o", "-selection", sel, "-t", target],
                                  capture_output=True, timeout=1)
        except subprocess.TimeoutExpired:
            return None

    def grab(self, sel: str):
        """Что лежит в буфере: (формат, данные). Текст берём как текст, иначе
        первый настоящий формат, чтобы вернуть и картинку. Один формат: xclip
        больше не умеет. None, если прочитать не вышло: тогда буфер не трогаем."""
        r = self._xclip_out(sel, "TARGETS")
        if r is None:
            return None
        if r.returncode != 0:
            # У буфера нет владельца, то есть он пуст. Прочие ошибки — не знаем.
            return ("UTF8_STRING", b"") if b"not available" in r.stderr else None
        targets = [t for t in r.stdout.decode(errors="ignore").split() if t not in SKIP_TARGETS]
        if not targets:
            return ("UTF8_STRING", b"")
        target = "UTF8_STRING" if "UTF8_STRING" in targets else targets[0]
        r = self._xclip_out(sel, target)
        return (target, r.stdout) if r is not None and r.returncode == 0 else None

    @staticmethod
    def put(sel: str, data: bytes, target: str = "") -> None:
        cmd = ["xclip", "-selection", sel] + (["-t", target] if target else [])
        subprocess.run(cmd, input=data, check=True)

    def press_paste(self) -> None:
        self.hush()
        with self.kbd.pressed(self.keyboard.Key.shift):
            self.kbd.tap(self.keyboard.Key.insert)

    def press_enter(self) -> None:
        self.hush()
        self.kbd.tap(self.keyboard.Key.enter)

    def run(self, down, up) -> None:
        def on_press(key):
            if key != self.key and time.monotonic() < self.quiet_until:
                return
            if key in self.shifts:
                self.send = True
                return
            if key != self.key:
                self.other_key = True
                return
            if not recording():
                self.other_key = False
                self.send = self.shift_held()
                down()

        def on_release(key):
            if key != self.key or not recording():
                return
            up(0.0 if self.other_key else None, self.send)

        print("готов, держите", self.key, flush=True)
        with self.keyboard.Listener(on_press=on_press, on_release=on_release) as l:
            l.join()


# ─────────────────────────── Wayland ───────────────────────────
#
# Клавиши — через портал (portal_helper.py на системном python3), буфер —
# wl-clipboard, Shift+Insert — своя виртуальная клавиатура на /dev/uinput.

class Wayland:
    # Короче этого — «нажал и отпустил»: запись идёт сама до следующего нажатия.
    TAP = 0.35

    def __init__(self):
        import uinput
        for tool in ("wl-copy", "wl-paste"):
            if not shutil.which(tool):
                sys.exit(f"нет {tool}: sudo apt install wl-clipboard")
        try:
            self.vk = uinput.Keyboard()
        except OSError as e:
            sys.exit(f"нет доступа к /dev/uinput ({e.strerror}): без него не вставить текст. "
                     "Его даёт правило udev из install.sh --hotkey, запустите установку ещё раз")
        self.latched = False   # запись идёт сама, без удержания
        self.pressed_at = 0.0
        # Сочетания из одного модификатора (правый Ctrl и т. п.): GNOME не
        # присылает их отпускания, только нажатие. Для них нажал — пишет,
        # нажал ещё раз — вставил. Узнаём из того, что система привязала.
        self.toggle_only = set()
        self.always_toggle = setting("PISAR_MODE", "auto") == "toggle"

    MODIFIERS = ("Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R",
                 "Super_L", "Super_R", "Meta_L", "Meta_R", "ISO_Level3_Shift")

    def learn(self, bound: str) -> None:
        """bound: «dictate=Press Control_R dictate-send=Press <Alt>Control_R»."""
        self.toggle_only = {"dictate", "dictate-send"} if self.always_toggle else set()
        sid = None
        for token in bound.split():
            if "=" in token:
                sid = token.split("=", 1)[0]
                token = token.split("=", 1)[1]
            key = token.rsplit(">", 1)[-1]
            if sid and key in self.MODIFIERS:
                self.toggle_only.add(sid)

    @staticmethod
    def _sel(sel: str) -> list:
        return ["--primary"] if sel == "primary" else []

    def grab(self, sel: str):
        """Как у X11: (формат, данные), текст — как текст, иначе первый формат."""
        try:
            r = subprocess.run(["wl-paste", "--list-types", *self._sel(sel)],
                               capture_output=True, timeout=1)
        except subprocess.TimeoutExpired:
            return None
        if r.returncode != 0:
            # wl-paste пишет «Nothing is copied» или «No selection», когда буфер пуст.
            return EMPTY if b"othing" in r.stderr or b"selection" in r.stderr else None
        types = [t for t in r.stdout.decode(errors="ignore").split("\n")
                 if t and t not in SKIP_TARGETS]
        if not types:
            return EMPTY
        texts = [t for t in types if t.startswith("text/plain")]
        target = texts[0] if texts else types[0]
        try:
            r = subprocess.run(["wl-paste", "--no-newline", "--type", target, *self._sel(sel)],
                               capture_output=True, timeout=1)
        except subprocess.TimeoutExpired:
            return None
        return (target, r.stdout) if r.returncode == 0 else None

    def put(self, sel: str, data: bytes, target: str = "") -> None:
        if not data:
            subprocess.run(["wl-copy", "--clear", *self._sel(sel)])
            return
        cmd = ["wl-copy", *self._sel(sel)] + (["--type", target] if target else [])
        # wl-copy уходит в фон и держит буфер, пока его не заменят; вывод
        # не забираем, иначе run ждал бы фонового процесса.
        subprocess.run(cmd, input=data, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def press_paste(self) -> None:
        self.vk.shift_insert()

    def press_enter(self) -> None:
        self.vk.enter()

    def run(self, down, up) -> None:
        import json
        key = setting("PISAR_WAYLAND_KEY", "F9")
        send_key = setting("PISAR_WAYLAND_SEND", "ALT+F9")
        wanted = {"dictate": ["Диктовка", key], "dictate-send": ["Диктовка и Enter", send_key]}
        helper = subprocess.Popen(
            ["/usr/bin/python3", "-I", os.path.join(HERE, "portal_helper.py"), json.dumps(wanted)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def relay_stderr():
            for line in helper.stderr:
                line = line.strip()
                if line.startswith("bound"):
                    self.learn(line[len("bound "):])
                    print("готов:", line[len("bound "):], flush=True)
                elif "app id" in line:
                    print(f"портал: {line}. Запускайте из меню или через giga-golos-daemon,"
                          " а в .desktop должна быть существующая программа", flush=True)
                elif "No module named 'gi'" in line:
                    print("нет python3-gi: sudo apt install python3-gi", flush=True)
                elif line:
                    print("портал:", line, flush=True)

        threading.Thread(target=relay_stderr, daemon=True).start()

        held = set()  # сочетания, которые сейчас зажаты (для отсечки автоповтора)
        for line in helper.stdout:
            kind, _, sid = line.strip().partition(" ")
            send = sid == "dictate-send"
            now = time.monotonic()
            if kind == "press":
                # Пока обычная клавиша зажата, GNOME повторяет Activated каждые
                # 30 мс (автоповтор), а Deactivated шлёт один раз в конце.
                if sid in held:
                    continue
                if sid not in self.toggle_only:
                    held.add(sid)
                if recording():
                    # Второе нажатие: запись без удержания или клавиша, у которой
                    # система не присылает отпускания, — заканчиваем.
                    self.latched = False
                    up(None, send or current_send())
                else:
                    self.pressed_at = now
                    self.latched = sid in self.toggle_only
                    down(send)
            elif kind == "release":
                held.discard(sid)
                if recording() and not self.latched:
                    if now - self.pressed_at < self.TAP:
                        self.latched = True   # нажал и отпустил: пусть пишет сама
                    else:
                        up(None, send or current_send())
        code = helper.wait()
        sys.exit(f"помощник портала завершился (код {code}), горячей клавиши нет")


backend = X11() if SESSION == "x11" else Wayland()
engine = giga_core.Engine()
rec = None   # (parec, файл записи), пока идёт запись
jobs = queue.Queue()  # распознаём по одной и по порядку
started = 0.0
want_send = False


def recording() -> bool:
    return rec is not None


def current_send() -> bool:
    return want_send


def paste(text: str) -> dict:
    """Вставляет текст и возвращает прежнее содержимое буферов для restore()."""
    old = {sel: backend.grab(sel) for sel in ("clipboard", "primary")} if CLIPBOARD_DELAY else {}
    # Кладём в оба буфера и жмём Shift+Insert: так вставляют и терминалы
    # (берут PRIMARY), и Qt/GTK/браузеры (берут CLIPBOARD).
    for sel in ("clipboard", "primary"):
        backend.put(sel, text.encode())
    backend.press_paste()
    return old


def restore(old: dict) -> None:
    if not old:
        return
    # Окно забирает буфер не сразу: вернём прежний чуть погодя.
    time.sleep(CLIPBOARD_DELAY)
    # CLIPBOARD последним: если менеджер буфера синхронизирует его
    # с PRIMARY, пусть победит то, что вставят по Ctrl+V.
    for sel in ("primary", "clipboard"):
        if old[sel] is not None:
            target, data = old[sel]
            backend.put(sel, data, target)


def finish(proc, raw: str, held: float, enter: bool) -> None:
    proc.wait()
    wav = None
    try:
        if held >= MIN_HOLD:
            wav = scratch(".wav")
            transcribe(raw, wav, held, enter)
    finally:
        for path in (raw, wav):
            if path and os.path.exists(path):
                os.remove(path)


def worker() -> None:
    # Упавшая диктовка не должна останавливать очередь: иначе все
    # следующие молча копились бы в ней.
    while True:
        try:
            finish(*jobs.get())
        except Exception:
            traceback.print_exc()


def loudness(pcm: bytes):
    """Громкость самых громких 100 мс записи, дБ от полной шкалы, от -100.
    None, если мерить нечего.

    Окно в 100 мс, а не пик: короткий щелчок размазывается по окну и
    слабеет, а слог речи длиннее окна и громкость держит. Хвост короче
    окна меряется как есть."""
    a = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768
    if not len(a):
        return None
    windows = [a[i:i + 1600] for i in range(0, len(a), 1600)]
    rms = max(np.sqrt((w ** 2).mean()) for w in windows)
    return max(-100.0, float(20 * np.log10(rms + 1e-10)))


def transcribe(raw: str, wav: str, held: float, enter: bool) -> None:
    with open(raw, "rb") as f:
        pcm = f.read()
    # Первые 0,3 с не меряем: туда попадает стартовый звук из динамиков,
    # в микрофоне он громче фона (замерено -36 дБ при фоне -44, звук
    # укладывается в 300 мс). Запись короче - распознаём без проверки,
    # как до неё.
    db = loudness(pcm[int(0.3 * 16000) * 2:])
    level = "коротко, без проверки" if db is None else f"{db:.1f} дБ"
    if db is not None and db < MIN_DB:
        print(f"{held:.1f}s, {level}, тишина (порог {MIN_DB:.1f})", flush=True)
        return
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(pcm)
    text = engine.transcribe(wav)
    print(f"{held:.1f}s, {level}, {len(text)} симв.", flush=True)
    if not text:
        return
    history.info(text)
    if enter:
        old = paste(text)
        time.sleep(0.05)  # дать вставке дойти до окна раньше Enter
        backend.press_enter()
    else:
        old = paste(text + " ")
    beep(SOUND_DONE)
    restore(old)


def down(send: bool = False) -> None:
    """Начать запись."""
    global rec, started, want_send
    want_send = send
    beep(SOUND_START)
    started = time.monotonic()
    # Микрофон открываем только на время записи: между диктовками
    # он закрыт. pw-record раскачивался около секунды, parec с малой
    # задержкой — нет. Остаётся пробуждение звуковой карты, ~0,2 с;
    # его убирает install.sh --no-mic-sleep.
    raw = scratch(".raw")
    with open(raw, "wb") as f:
        rec = subprocess.Popen(RECORDER, stdout=f), raw


def up(held, send: bool) -> None:
    """Закончить запись и поставить её в очередь. held=None — посчитать
    по часам, 0.0 — не диктовка (Ctrl был частью сочетания)."""
    global rec
    if rec is None:
        return
    (proc, raw), rec = rec, None
    proc.terminate()  # здесь, а не в очереди: иначе запись шла бы, пока ждёт
    if held is None:
        held = time.monotonic() - started
    jobs.put((proc, raw, held, send))


# parec с малой задержкой отдаёт звук быстрее всех. Если его нет (на
# свежей Ubuntu с PipeWire pulseaudio-utils не стоит), пишем через
# pw-record: он есть везде, где есть PipeWire.
if shutil.which("parec"):
    RECORDER = ["parec", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=50"]
elif shutil.which("pw-record"):
    RECORDER = ["pw-record", "--rate=16000", "--channels=1", "--format=s16",
                "--latency=50ms", "--raw", "-"]
else:
    sys.exit("нет ни parec, ни pw-record: sudo apt install pulseaudio-utils")

# После загрузки микрофон спит, пока его не откроют, и правило
# --no-mic-sleep начинает действовать только с этого момента. Будим сразу.
subprocess.run(["timeout", "0.3", *RECORDER], stdout=subprocess.DEVNULL)

threading.Thread(target=worker, daemon=True).start()
backend.run(down, up)
