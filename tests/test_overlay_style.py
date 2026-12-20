"""Плашка: вид «Сбер» и «Классический».

Сама плашка строится в отдельном процессе системного Python (GTK3) с чистым
окружением и временной папкой настроек. Окно плашки на экран не выходит:
её содержимое переносится в Gtk.OffscreenWindow, время подменяется, кадры
продвигаются ручными вызовами _on_tick. Без графической сессии или GTK3 —
пропуск.
"""
import os
import subprocess
import sys
import textwrap

import pytest

from pisar import config
from pisar import ui_common as uc

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_default_style_is_sber():
    assert config.DEFAULTS["overlay_style"] == "sber"


SCRIPT = textwrap.dedent(r'''
    import os, sys, types
    sys.path.insert(0, sys.argv[1])
    from pisar import config, identity
    d = os.path.join(os.environ["XDG_CONFIG_HOME"], identity.SLUG)
    os.makedirs(d, exist_ok=True)
    from pisar import overlay as ov
    from gi.repository import Gtk

    class Clock:
        now = 1000.0
    ov.time = types.SimpleNamespace(monotonic=lambda: Clock.now, time=lambda: 1.7e9 + Clock.now)

    def tick(win, s):
        for _ in range(int(s * 60)):
            Clock.now += 1 / 60
            if win._on_tick(win, None) is False:
                return

    def make():
        win = ov.Overlay()
        for name in ("show", "show_all", "present", "map"):
            setattr(win, name, lambda *a: None)
        win.remove(win.root)
        off = Gtk.OffscreenWindow()
        off.add(win.root)
        off.show()
        return win

    # градиент Сбера: края — салатовый и голубой
    assert ov.sber_at(0) == (0xE4, 0xF2, 0x3C) and ov.sber_at(1) == (0x00, 0x9F, 0xDF)

    # по умолчанию — «Сбер», запас окна под волны
    win = make()
    assert win.style == "sber" and win.mx == ov.S_MX
    win.handle({"show": "listening", "level": -60})
    tick(win, 0.6)
    assert win.alpha == 1.0
    assert all(h == ov.S_BAR_MIN for h in win.bar_h), win.bar_h          # тишина — кружки
    quiet = max(op or 0 for op in win.wave_op)
    for _ in range(40):
        win.handle({"level": -18})
        tick(win, 1 / 30)
    assert max(win.bar_h) > ov.S_BAR_MIN + 8, win.bar_h
    loud = max(op or 0 for op in win.wave_op)
    assert loud > quiet, (quiet, loud)                                 # громче — ярче волны
    assert any(w.get_visible() for w in win.waves)
    # волны не выходят за окно
    ww = round(win.cw) + 2 * win.mx
    wh = round(win.ch) + 2 * win.my + ov.SLIDE
    for x, y, w, h in filter(None, win.wave_geom):
        assert x >= 0 and y >= 0 and x + w <= ww and y + h <= wh, (x, y, w, h, ww, wh)

    # нажатие по запасу под волны не начинает перетаскивание, по таблетке — начинает
    class Ev:
        button, x_root, y_root = 1, 0, 0
    e = Ev(); e.x, e.y = 3, 3
    win._press(win, e); assert win._drag is None
    e.x, e.y = win.mx + 10, win.my + 10
    win._press(win, e); assert win._drag; win._drag = None

    # без удержания: таймер и ✕ внутри таблетки
    win.handle({"locked": True, "since": 1.7e9 + Clock.now - 65})
    tick(win, 0.5)
    assert win.timer.get_text() == "1:05" and win.close_rect
    win.handle({"locked": False})

    # Распознаю → скрытие = «Готово», потом плашка уезжает за край
    win.handle({"show": "recognizing"})
    tick(win, 0.5)
    win.handle({"hide": True})
    assert win.mode == "done" and win.done_at is not None
    tick(win, 0.3)
    win._hint_done()
    tick(win, 1.0)
    assert not win.shown and win.mode is None and win.done_at is None

    # классический вид — из настроек, со следующего показа
    config.update(overlay_style="classic")
    win.handle({"show": "listening"})
    tick(win, 0.4)
    assert win.style == "classic" and win.mx == ov.MARGIN
    assert not any(w.get_visible() for w in win.waves)
    assert not any(b.get_visible() for b in win.sbars) and win.bars[0].get_visible()
    win.handle({"hide": True})
    tick(win, 1.0)
    assert not win.shown
    print("OK")
''')


def test_overlay_styles_offscreen(tmp_path):
    if not os.environ.get("DISPLAY"):
        pytest.skip("нет X-дисплея (плашка живёт через XWayland)")
    py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    env = uc.clean_env()
    env["XDG_CONFIG_HOME"] = str(tmp_path)
    env["GDK_BACKEND"] = "x11"
    probe = subprocess.run([py, "-c", "import gi; gi.require_version('Gtk', '3.0'); "
                            "from gi.repository import Gtk; assert Gtk.init_check()[0]"],
                           env=env, capture_output=True, timeout=30)
    if probe.returncode != 0:
        pytest.skip("GTK3 недоступен")
    script = tmp_path / "run.py"
    script.write_text(SCRIPT, encoding="utf-8")
    r = subprocess.run([py, str(script), REPO], env=env, capture_output=True, text=True,
                       timeout=60, cwd=str(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OK" in r.stdout
