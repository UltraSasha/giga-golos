"""Виртуальная клавиатура через /dev/uinput — без ydotool и без зависимостей.

Под Wayland чужому окну нельзя прислать нажатие так, как в X11. Ядро же
даёт завести своё устройство ввода: композитор видит его как ещё одну
клавиатуру. Служба ydotoold для этого не нужна, а с ней бывает так, что
она не стартует (нет прав на uinput), и вставка молча ломается.

Жмём только Shift+Insert, Enter и BackSpace: эти клавиши от раскладки не
зависят. Печатать сам текст так нельзя — какая буква на какой клавише,
знает только раскладка, — поэтому текст идёт через буфер обмена.

Доступ к /dev/uinput у пользователя за компьютером даёт правило udev
с TAG+="uaccess" (его ставит install.sh, если доступа нет).
"""
import fcntl
import os
import struct
import time

# linux/input-event-codes.h
EV_SYN, EV_KEY = 0x00, 0x01
SYN_REPORT = 0
KEY_BACKSPACE = 14
KEY_ENTER = 28
KEY_LEFTCTRL = 29
KEY_LEFTSHIFT = 42
KEY_V = 47
KEY_INSERT = 110

# linux/uinput.h: _IOW('U', n, int) и _IOW('U', 3, struct uinput_setup)
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_DEV_SETUP = 0x405C5503
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
BUS_VIRTUAL = 0x06

KEYS = (KEY_BACKSPACE, KEY_ENTER, KEY_LEFTCTRL, KEY_LEFTSHIFT, KEY_V, KEY_INSERT)
# struct input_event: timeval (два long) + type, code (u16) + value (s32).
EVENT = struct.Struct("llHHi")


class Keyboard:
    def __init__(self, name: str = "Giga Pisar virtual keyboard"):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            for key in KEYS:
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, key)
            # struct uinput_setup: input_id (4 × u16), name[80], ff_effects_max (u32)
            setup = struct.pack("HHHH80sI", BUS_VIRTUAL, 0x1209, 0x7070, 1,
                                name.encode()[:79], 0)
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise
        # Композитору нужно время, чтобы заметить новое устройство:
        # нажатия в первые миллисекунды пропадают.
        time.sleep(0.3)

    def _emit(self, type_: int, code: int, value: int) -> None:
        os.write(self.fd, EVENT.pack(0, 0, type_, code, value))

    def _key(self, code: int, down: bool) -> None:
        self._emit(EV_KEY, code, 1 if down else 0)
        self._emit(EV_SYN, SYN_REPORT, 0)

    def combo(self, *codes: int) -> None:
        """Нажать по порядку, отпустить в обратном."""
        for c in codes:
            self._key(c, True)
            time.sleep(0.01)
        for c in reversed(codes):
            self._key(c, False)
            time.sleep(0.01)

    def shift_insert(self) -> None:
        self.combo(KEY_LEFTSHIFT, KEY_INSERT)

    def enter(self) -> None:
        self.combo(KEY_ENTER)

    def backspace(self, times: int) -> None:
        for _ in range(times):
            self.combo(KEY_BACKSPACE)

    def close(self) -> None:
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        finally:
            os.close(self.fd)
