from pisar import backends


def test_write_settings_keeps_other_lines(tmp_path, monkeypatch):
    conf = tmp_path / "hotkey.conf"
    conf.write_text("# заметка\nPISAR_WAYLAND_KEY=Control_R\nOTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(backends, "CONF", str(conf))
    backends.write_settings({"PISAR_WAYLAND_KEY": "F8", "PISAR_WAYLAND_SEND": "ALT+F8"})
    text = conf.read_text(encoding="utf-8")
    assert "PISAR_WAYLAND_KEY=F8\n" in text and "PISAR_WAYLAND_SEND=ALT+F8\n" in text
    assert "# заметка\n" in text and "OTHER=1\n" in text and "Control_R" not in text
    monkeypatch.delenv("PISAR_WAYLAND_KEY", raising=False)
    assert backends.setting("PISAR_WAYLAND_KEY", "x") == "F8"


def test_write_settings_new_file(tmp_path, monkeypatch):
    conf = tmp_path / "sub" / "hotkey.conf"
    monkeypatch.setattr(backends, "CONF", str(conf))
    backends.write_settings({"PISAR_WAYLAND_KEY": "Pause"})
    assert "PISAR_WAYLAND_KEY=Pause\n" in conf.read_text(encoding="utf-8")


class FakeTimer:
    made = []

    def __init__(self, delay, fn, args=()):
        self.fn, self.args, self.cancelled = fn, args, False
        FakeTimer.made.append(self)

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn(*self.args)


def make_wayland(toggle_only=()):
    w = object.__new__(backends.Wayland)
    w.latched, w.pressed_at, w.toggle_only = False, 0.0, set(toggle_only)
    w._keys_init()
    w.timer = FakeTimer
    FakeTimer.made = []
    w.events, w.recording = [], False

    def down(send):
        w.events.append(("down", send))
        w.recording = True

    def up(send):
        w.events.append(("up", send))
        w.recording = False

    w.down, w.up, w.is_recording = down, up, lambda: w.recording
    return w


def fire_all():
    for t in list(FakeTimer.made):
        t.fire()


def test_hold_with_autorepeat_is_one_recording():
    """F9 зажата: GNOME шлёт пары release+press — это одна запись, конец по отпусканию."""
    w = make_wayland()
    w.on_press("dictate", 0.0)
    t = 0.5
    for _ in range(20):                 # автоповтор
        w.on_release("dictate", t)
        w.on_press("dictate", t + 0.001)
        t += 0.03
    w.on_release("dictate", 2.0)
    fire_all()
    assert w.events == [("down", False), ("up", False)]
    assert not w.latched


def test_short_tap_latches():
    w = make_wayland()
    w.on_press("dictate", 0.0)
    w.on_release("dictate", 0.1)
    fire_all()
    assert w.events == [("down", False)] and w.latched
    w.on_press("dictate", 3.0)
    assert w.events[-1] == ("up", False) and not w.latched


def test_lone_modifier_toggles():
    w = make_wayland(toggle_only={"dictate"})
    w.on_press("dictate", 0.0)
    w.on_press("dictate", 2.0)
    assert w.events == [("down", False), ("up", False)]


def test_send_variant():
    w = make_wayland()
    w.on_press("dictate-send", 0.0)
    w.on_release("dictate-send", 1.0)
    fire_all()
    assert w.events == [("down", True), ("up", True)]


def test_toggle_mode_press_press():
    w = make_wayland()
    w.toggle(False)
    assert w.events == [("down", False)] and w.latched
    w.toggle(False)
    assert w.events[-1] == ("up", False) and not w.latched


def test_press_without_voice_is_a_tap():
    """Нажал F9 на полсекунды, ещё ничего не сказав, — это «нажал и отпустил»."""
    w = make_wayland()
    w.heard_voice = lambda: False
    w.on_press("dictate", 0.0)
    w.on_release("dictate", 0.6)
    fire_all()
    assert w.events == [("down", False)] and w.latched


def test_hold_with_voice_stops():
    """Держал и говорил полсекунды — отпустил, значит, конец."""
    w = make_wayland()
    w.heard_voice = lambda: True
    w.on_press("dictate", 0.0)
    w.on_release("dictate", 0.6)
    fire_all()
    assert w.events == [("down", False), ("up", False)]


def test_long_silent_hold_still_stops():
    w = make_wayland()
    w.heard_voice = lambda: False
    w.on_press("dictate", 0.0)
    w.on_release("dictate", 1.5)
    fire_all()
    assert w.events[-1] == ("up", False)


def test_release_of_stopping_press_does_not_stop_again():
    """Короткое нажатие — запись пошла сама; второе нажатие её заканчивает, но демон ещё
    дослушивает (запись идёт). Отпускание второго нажатия не должно звать up() ещё раз:
    это оборвало бы дослушивание."""
    w = make_wayland()
    w.up = lambda send: w.events.append(("up", send))           # запись не кончается сразу
    w.on_press("dictate", 0.0)
    w.on_release("dictate", 0.1)
    fire_all()
    assert w.latched
    w.on_press("dictate", 3.0)
    w.on_release("dictate", 3.5)                                # держали дольше RELEASE_GRACE
    fire_all()
    assert w.events == [("down", False), ("up", False)] and not w.latched
    w.recording = False
    FakeTimer.made = []                                         # сработавшие таймеры — не повторять
    w.on_press("dictate", 10.0)                                 # следующая запись как обычно
    w.on_release("dictate", 12.0)
    fire_all()
    assert w.events[-2:] == [("down", False), ("up", False)]
