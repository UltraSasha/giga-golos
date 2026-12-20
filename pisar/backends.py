"""Как ловить клавишу и вставлять текст: X11 (pynput + xclip) и Wayland
(портал GlobalShortcuts + wl-clipboard + своя клавиатура на /dev/uinput).

Те же классы, что в hotkey.py, вынесенные в модуль, чтобы ими пользовался
демон. Пожелания для клавиш — в ~/.config/giga-golos/hotkey.conf, как
у hotkey.py, режим удержания — из config.toml (hotkey_mode).
"""
import os
import shutil
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from . import config

CONF = os.path.join(config.CONFIG_DIR, "hotkey.conf")


def write_settings(values: dict[str, str]) -> None:
    """Пожелания для клавиш в hotkey.conf; остальные строки файла сохраняются."""
    lines, seen = [], set()
    try:
        with open(CONF, encoding="utf-8") as f:
            for line in f:
                k = line.strip().partition("=")[0].strip()
                if k in values:
                    lines.append(f"{k}={values[k]}\n")
                    seen.add(k)
                else:
                    lines.append(line if line.endswith("\n") else line + "\n")
    except OSError:
        lines.append("# Гига Голос: пожелания для горячих клавиш, см. giga-golos-daemon --help\n")
    lines += [f"{k}={v}\n" for k, v in values.items() if k not in seen]
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(tmp, CONF)


def setting(name: str, default: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    if name == "PISAR_MODE":
        return config.load().get("hotkey_mode", default)
    try:
        with open(CONF, encoding="utf-8") as f:
            for line in f:
                k, sep, v = line.strip().partition("=")
                if sep and k.strip() == name:
                    return v.strip()
    except OSError:
        pass
    return default


# Менеджеры паролей (KeePassXC, браузеры, KDE) помечают скопированный пароль этим форматом.
# Такое содержимое диктовка не запоминает и не возвращает в буфер после вставки.
SECRET_HINT = "x-kde-passwordManagerHint"

# Служебные цели X11: это не содержимое буфера.
EMPTY = ("text/plain;charset=utf-8", b"")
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

    def is_secret(self, sel: str) -> bool:
        """В буфере пароль от менеджера паролей? Не знаем — считаем, что да (безопаснее)."""
        r = self._xclip_out(sel, "TARGETS")
        if r is None:
            return True
        return SECRET_HINT in r.stdout.decode(errors="ignore").split()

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

    def press_ctrl_v(self) -> None:
        self.hush()
        with self.kbd.pressed(self.keyboard.Key.ctrl):
            self.kbd.tap("v")

    def backspace(self, times: int) -> None:
        self.hush()
        for _ in range(times):
            self.kbd.tap(self.keyboard.Key.backspace)

    def type_text(self, text: str) -> None:
        """Режим «печатать как клавиатура»: только X11, pynput сам подбирает раскладку."""
        self.hush()
        self.kbd.type(text)

    def run(self, down, up, is_recording) -> None:
        self.is_recording = is_recording
        def on_press(key):
            if key != self.key and time.monotonic() < self.quiet_until:
                return
            if key in self.shifts:
                self.send = True
                return
            if key != self.key:
                self.other_key = True
                return
            if not self.is_recording():
                self.other_key = False
                self.send = self.shift_held()
                down(self.send)

        def on_release(key):
            if key != self.key or not self.is_recording():
                return
            up(self.send, 0.0 if self.other_key else None)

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
    # Нажатие короче этого, за которое голоса ещё не было, — тоже «нажал и отпустил»:
    # человек нажимает F9 и только потом начинает говорить, а держат её, уже говоря.
    QUIET_TAP = 1.0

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
        # Буфер через X11-помощника: wl-copy/wl-paste в GNOME крадут фокус (см. cliphelper).
        self.mode = "portal"      # portal | gnome (своё сочетание GNOME, когда портала нет)
        self.on_selection_change = None
        self.clip = None
        if not os.environ.get("PISAR_NO_CLIPHELPER"):
            from pisar.cliphelper import ClipClient
            self.clip = ClipClient.start(self._clip_changed)
        print("буфер обмена:", "через XWayland" if self.clip else "через wl-clipboard", flush=True)

    def _clip_changed(self, sel: str) -> None:
        if self.on_selection_change:
            self.on_selection_change(sel)

    def _clip_ok(self) -> bool:
        return self.clip is not None and self.clip.alive()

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

    TEXT_TARGETS = ("text/plain", "UTF8_STRING", "STRING", "TEXT")

    def is_secret(self, sel: str) -> bool:
        """В буфере пароль от менеджера паролей? Не знаем — считаем, что да (безопаснее)."""
        if self._clip_ok():
            targets = self.clip.targets(sel)
            return targets is None or SECRET_HINT in targets
        try:
            r = subprocess.run(["wl-paste", "--list-types", *self._sel(sel)],
                               capture_output=True, timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            return True
        return r.returncode == 0 and SECRET_HINT in r.stdout.decode(errors="ignore").split()

    def grab(self, sel: str):
        """Как у X11: (формат, данные), текст — как текст, иначе первый формат."""
        if self._clip_ok():
            answered, text = self.clip.get_text(sel)
            if answered and text is not None:
                return ("text/plain;charset=utf-8", text.encode())
            # Не текст (картинка) или пусто — дальше через wl-paste.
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
        if self._clip_ok() and (not target or target.startswith(self.TEXT_TARGETS)):
            text = data.decode(errors="replace")
            if self.clip.set_text(sel, text) if text else self.clip.clear(sel):
                return
        if not data:
            subprocess.run(["wl-copy", "--clear", *self._sel(sel)])
            return
        cmd = ["wl-copy", *self._sel(sel)] + (["--type", target] if target else [])
        # wl-copy уходит в фон и держит буфер, пока его не заменят; вывод
        # не забираем, иначе run ждал бы фонового процесса.
        subprocess.run(cmd, input=data, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def press_paste(self) -> None:
        if self._clip_ok():
            time.sleep(0.05)   # Mutter замечает нового владельца буфера не мгновенно
        self.vk.shift_insert()

    def press_enter(self) -> None:
        self.vk.enter()

    def press_ctrl_v(self) -> None:
        import uinput
        if self._clip_ok():
            time.sleep(0.05)
        self.vk.combo(uinput.KEY_LEFTCTRL, uinput.KEY_V)

    def backspace(self, times: int) -> None:
        self.vk.backspace(times)

    def type_text(self, text: str) -> None:
        # Печатать кириллицу через uinput нельзя, не зная раскладки: вставляем.
        raise NotImplementedError

    def configure_shortcuts(self) -> bool:
        """Открыть системное окно смены сочетаний; False — помощника портала нет."""
        helper = getattr(self, "helper", None)
        if helper is None or helper.poll() is not None:
            return False
        try:
            helper.stdin.write("configure\n")
            helper.stdin.flush()
            return True
        except OSError:
            return False

    # Пока обычная клавиша зажата, GNOME из-за автоповтора шлёт пары
    # Deactivated + Activated каждые ~30 мс. Отпускание считаем настоящим,
    # только если за RELEASE_GRACE не пришло новое нажатие того же сочетания.
    RELEASE_GRACE = 0.15

    def _keys_init(self):
        if not hasattr(self, "held"):
            self.held = set()          # сочетания, которые сейчас зажаты
            self.pending = {}          # sid → таймер отложенного отпускания
            self.keys_lock = threading.Lock()
            self.timer = threading.Timer
            self.stopped_by = None     # сочетание, вторым нажатием которого закончили запись

    def on_press(self, sid: str, now: float) -> None:
        self._keys_init()
        with self.keys_lock:
            t = self.pending.pop(sid, None)
            if t is not None:
                t.cancel()             # автоповтор: клавишу не отпускали
                return
            if sid in self.held:
                return
            if sid not in self.toggle_only:
                self.held.add(sid)
            send = sid == "dictate-send"
            if self.is_recording():
                # Второе нажатие: запись без удержания или клавиша, у которой
                # система не присылает отпускания, — заканчиваем.
                self.latched = False
                self.stopped_by = sid
                self.up(send)
            else:
                self.stopped_by = None
                self.pressed_at = now
                self.latched = sid in self.toggle_only
                self.down(send)

    def on_release(self, sid: str, now: float) -> None:
        self._keys_init()
        with self.keys_lock:
            if sid not in self.held or sid in self.pending:
                return
            t = self.timer(self.RELEASE_GRACE, self._released, args=(sid, now))
            t.daemon = True
            self.pending[sid] = t
            t.start()

    def _released(self, sid: str, at: float) -> None:
        with self.keys_lock:
            if self.pending.pop(sid, None) is None:
                return                 # успели нажать снова — это был автоповтор
            self.held.discard(sid)
            if self.stopped_by == sid:
                # Отпустили клавишу, которой запись уже закончили. Пока демон дослушивает,
                # запись ещё идёт — второе up() оборвало бы дослушивание.
                self.stopped_by = None
                return
            if self.is_recording() and not self.latched:
                held = at - self.pressed_at
                heard = getattr(self, "heard_voice", None)
                quiet = held < self.QUIET_TAP and heard is not None and not heard()
                if held < self.TAP or quiet:
                    self.latched = True   # нажал и отпустил: пусть пишет сама
                else:
                    self.up(sid == "dictate-send")

    def toggle(self, send: bool) -> None:
        """Нажатие своего сочетания GNOME: начать запись или закончить."""
        self._keys_init()
        with self.keys_lock:
            if self.is_recording():
                self.latched = False
                self.up(send)
            else:
                self.pressed_at = time.monotonic()
                self.latched = True      # отпускания не будет: запись идёт сама
                self.down(send)

    def run_gnome_keys(self, why: str) -> None:
        """Портала нет: своё сочетание GNOME, по нажатию — giga-golos-ctl toggle."""
        from pisar import gnome_keys
        self.mode = "gnome"
        if not gnome_keys.available():
            sys.exit(f"портала глобальных сочетаний нет ({why}), а сочетания GNOME недоступны: "
                     "горячей клавиши нет. Нужен GNOME 48+ или сеанс X11")
        keys = gnome_keys.ensure()
        print(f"портала нет ({why}) — своё сочетание GNOME, режим «нажал — нажал»", flush=True)
        print("готов:", " ".join(f"{k}=Press {v}" for k, v in keys.items()) or
              "сочетание по умолчанию занято — выберите своё в «Сменить клавишу»", flush=True)
        threading.Event().wait()

    def run(self, down, up, is_recording) -> None:
        self.is_recording = is_recording
        self.down, self.up = down, up
        import json
        forced = os.environ.get("PISAR_HOTKEY_BACKEND", "")
        if forced in ("gnome", "gnome-keybinding"):
            self.run_gnome_keys("выбрано через PISAR_HOTKEY_BACKEND")
        key = setting("PISAR_WAYLAND_KEY", "F9")
        send_key = setting("PISAR_WAYLAND_SEND", "ALT+F9")
        wanted = {"dictate": ["Диктовка", key], "dictate-send": ["Диктовка и Enter", send_key]}
        helper = subprocess.Popen(
            ["/usr/bin/python3", "-I", os.path.join(ROOT, "portal_helper.py"), json.dumps(wanted)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.helper = helper

        def relay_stderr():
            for line in helper.stderr:
                line = line.strip()
                if line.startswith("bound"):
                    self.learn(line[len("bound "):])
                    print("готов:", line[len("bound "):], flush=True)
                    self._drop_gnome_keys()
                elif line.startswith("no-portal"):
                    self.no_portal = line[len("no-portal "):] or "нет интерфейса"
                    print("портал:", line, flush=True)
                elif "app id" in line:
                    print(f"портал: {line}. Запускайте из меню или через giga-golos-daemon,"
                          " а в .desktop должна быть существующая программа", flush=True)
                elif line.startswith("configure-"):
                    print("смена клавиш:", line, flush=True)
                elif "No module named 'gi'" in line:
                    print("нет python3-gi: sudo apt install python3-gi", flush=True)
                elif line:
                    print("портал:", line, flush=True)

        threading.Thread(target=relay_stderr, daemon=True).start()

        for line in helper.stdout:
            kind, _, sid = line.strip().partition(" ")
            if kind == "press":
                self.on_press(sid, time.monotonic())
            elif kind == "release":
                self.on_release(sid, time.monotonic())
        code = helper.wait()
        time.sleep(0.2)   # дочитать stderr помощника
        if getattr(self, "no_portal", None) is not None and \
                "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", ""):
            self.run_gnome_keys(self.no_portal)
        sys.exit(f"помощник портала завершился (код {code}), горячей клавиши нет")

    @staticmethod
    def _drop_gnome_keys() -> None:
        """Портал есть: своё сочетание GNOME от старой системы больше не нужно."""
        try:
            from pisar import gnome_keys
            if gnome_keys.available() and gnome_keys.remove():
                print("убрал своё сочетание GNOME: теперь клавиша через портал", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"не убрал своё сочетание GNOME: {e}", flush=True)


