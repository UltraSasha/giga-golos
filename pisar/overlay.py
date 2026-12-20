"""Плавающая «таблетка» Гига Голоса: Слушаю / Распознаю / Мозг думает.

Отдельный процесс на GTK3. Команды — JSON-строки в stdin, события — JSON в stdout
(см. Overlay.handle). Запуск: /usr/bin/python3 -m pisar.overlay

Рисуем обычными виджетами + CSS, а не через Cairo: в системном python может не
быть python3-gi-cairo, и тогда draw-сигнал не получает контекст. Анимация идёт
покадрово (tick callback) только пока окно видно.

Два вида (ключ overlay_style): «sber» — тёмная таблетка, столбики в фирменном
градиенте Сбера и мягкие волны-«пилюли», расходящиеся от неё во все стороны;
«classic» — прежняя таблетка с красной точкой.
"""
import ctypes
import ctypes.util
import json
import math
import os
import sys
import time
import warnings

# Wayland не даёт клиенту ни встать на место, ни остаться поверх всех,
# поэтому живём через XWayland. Переменная должна быть выставлена до импорта Gtk.
os.environ["GDK_BACKEND"] = "x11"
warnings.filterwarnings("ignore", category=DeprecationWarning)  # set_opacity

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

try:  # без GdkX11 у окна нет get_xid(), и форму окна для мыши не задать
    gi.require_version("GdkX11", "3.0")
    from gi.repository import GdkX11  # noqa: E402,F401
except (ValueError, ImportError):
    pass

from pisar import config  # noqa: E402

CSS = b"""
window, .root { background: transparent; }
.pill { background-color: rgba(24,24,28,0.88); border-radius: 23px;
        border: 1px solid rgba(255,255,255,0.10);
        box-shadow: 0 4px 14px rgba(0,0,0,0.45), 0 1px 3px rgba(0,0,0,0.5); }
.pill label { color: #f5f5f7; font-size: 14px; }
.pill .timer { color: rgba(255,255,255,0.55); font-feature-settings: "tnum"; }
.halo { border-radius: 11px; min-width: 0; min-height: 0;
        background-image: radial-gradient(circle, rgba(255,90,95,0.9), rgba(255,90,95,0) 70%); }
.dot { border-radius: 5px; background-color: #ff5a5f; min-width: 0; min-height: 0; }
.bar { border-radius: 2px; min-width: 0; min-height: 0;
       background-image: linear-gradient(to bottom, #ffffff, #ffc7cb); }
.wdot { border-radius: 3px; min-width: 0; min-height: 0; background-color: #bfd1ff; }
.rdot { border-radius: 3px; min-width: 0; min-height: 0; }
.ring0 { background-color: rgb(106,170,255); }
.ring1 { background-color: rgb(116,164,255); }
.ring2 { background-color: rgb(126,158,255); }
.ring3 { background-color: rgb(136,152,255); }
.ring4 { background-color: rgb(146,147,255); }
.ring5 { background-color: rgb(155,141,255); }
.ring6 { background-color: rgb(165,135,255); }
.ring7 { background-color: rgb(175,130,255); }
.pill .close { border-radius: 11px; min-width: 0; min-height: 0;
               background-color: rgba(255,255,255,0.12); color: rgba(255,255,255,0.7);
               font-size: 11px; }
.pill .close.hover { background-color: rgba(255,90,95,0.9); color: #ffffff; }
"""

H = 46                 # высота таблетки
MARGIN = 16            # поле под тень
SLIDE = 10             # на сколько px таблетка «выезжает» снизу при появлении
BOTTOM_GAP = 80
MAX_W = 520
PAD = 18
MIN_W = 120

ACCENT = (1.0, 0.353, 0.373)        # #ff5a5f
BLUE = (0.416, 0.667, 1.0)          # #6aaaff
VIOLET = (0.690, 0.510, 1.0)        # #b082ff

N_BARS = 7
BAR_W, BAR_GAP = 4.0, 3.5
BAR_MIN, BAR_MAX = 4.0, 26.0
BAR_PROFILE = (0.55, 0.75, 0.9, 1.0, 0.9, 0.75, 0.55)
WAVE_W = N_BARS * BAR_W + (N_BARS - 1) * BAR_GAP

LIVE_LABEL = "Договаривайте…"   # приложение ещё пишет — выглядим «живым»
CLOSE_D = 22

# ── вид «Сбер»
# Фирменный градиент: салатовый → зелёный → бирюзовый → голубой.
SBER = ((0.0, (0xE4, 0xF2, 0x3C)), (0.36, (0x35, 0xC6, 0x50)),
        (0.68, (0x00, 0xB4, 0xA0)), (1.0, (0x00, 0x9F, 0xDF)))
S_BARS = 11
S_BAR_W, S_BAR_GAP = 4, 3
S_BAR_MIN, S_BAR_MAX = 4, 26            # в покое столбик — кружок 4×4
S_WAVE_W = S_BARS * S_BAR_W + (S_BARS - 1) * S_BAR_GAP
S_PROFILE = tuple(0.62 + 0.38 * math.sin(math.pi * (i + 0.5) / S_BARS) for i in range(S_BARS))
N_WAVES = 4
REACH_X, REACH_Y = 40, 22               # докуда волны расходятся от краёв таблетки
S_MX, S_MY = REACH_X + 8, REACH_Y + 8   # запас окна под волны (и их мягкий ореол)
DONE_S = 0.45                           # «Готово» держится, потом гаснет
S_TEXT = (0.957, 0.965, 0.973)
SH_GREEN = (0.42, 0.86, 0.50)           # «Причёсываю…»: текст зелёный → голубой
SH_BLUE = (0.28, 0.74, 0.96)
SH_GREY = (0.60, 0.64, 0.70)            # «Распознаю…»: серый с бликом


def sber_at(f):
    """Цвет градиента Сбера в точке f ∈ [0, 1], каналы 0…255."""
    f = min(1.0, max(0.0, f))
    for (a, ca), (b, cb) in zip(SBER, SBER[1:]):
        if f <= b:
            k = (f - a) / (b - a)
            return tuple(int(round(ca[c] + (cb[c] - ca[c]) * k)) for c in range(3))
    return SBER[-1][1]


def _rgba(c, a):
    return f"rgba({c[0]},{c[1]},{c[2]},{a})"


def sber_css():
    g = [c for _, c in SBER]
    grad = ", ".join(f"{_rgba(c, '{a}')} {int(p * 100)}%" for p, c in SBER)
    out = [
        ".pill.sber { border-radius: 23px; border: 1px solid rgba(255,255,255,0.16);",
        "  background-color: rgba(13,13,15,0.92);",
        "  background-image: linear-gradient(to bottom, rgba(27,29,35,0.95), rgba(13,13,15,0.95));",
        "  box-shadow: inset 0 1px rgba(255,255,255,0.06), 0 0 0 1px rgba(0,0,0,0.22),",
        "    0 3px 10px rgba(0,0,0,0.32); }",
        f".pill.sber.done {{ border-color: {_rgba(g[1], 0.95)};",
        f"  box-shadow: inset 0 0 0 1px {_rgba(g[1], 0.35)}, 0 0 0 2px {_rgba(g[1], 0.40)},",
        f"    0 0 0 5px {_rgba(g[1], 0.16)}, 0 3px 10px rgba(0,0,0,0.32); }}",
        ".pill.sber label { color: #f4f6f8; font-size: 14px; }",
        ".pill.sber .timer { color: rgba(255,255,255,0.5); }",
        ".pill.sber .close { background-color: rgba(255,255,255,0.10); color: rgba(255,255,255,0.75); }",
        ".pill.sber .close.hover { background-color: rgba(255,90,95,0.92); color: #ffffff; }",
        # Волна — «пилюля» вокруг таблетки: окантовка по сторонам в цветах градиента
        # (салатовый слева, голубой справа, зелёный и бирюза сверху и снизу) и едва
        # заметная градиентная заливка. Мягкость — тремя кольцами тени без размытия:
        # размытая тень или больше колец на каждом кадре заметно дороже.
        ".wave { min-width: 0; min-height: 0; border-radius: 999px; border-style: solid;",
        "  border-width: 1px;",
        f"  border-left-color: {_rgba(g[0], 0.80)}; border-top-color: {_rgba(g[1], 0.80)};",
        f"  border-bottom-color: {_rgba(g[2], 0.80)}; border-right-color: {_rgba(g[3], 0.80)};",
        "  background-image: linear-gradient(to right, " + grad.format(a=0.16) + ");",
        f"  box-shadow: 0 0 0 2px {_rgba(g[1], 0.14)}, 0 0 0 5px {_rgba(g[1], 0.05)},",
        f"    inset 0 0 0 3px {_rgba(g[2], 0.11)}; }}",
        ".sbar { min-width: 0; min-height: 0; border-radius: 2px; }",
    ]
    for i in range(S_BARS):
        c = sber_at(i / (S_BARS - 1))
        hi = tuple(int(v + (255 - v) * 0.4) for v in c)
        out.append(f".sbar{i} {{ background-image: linear-gradient(to bottom, {_rgba(hi, 1)}, {_rgba(c, 1)}); }}")
    out.append(f".sbar.done {{ background-image: linear-gradient(to bottom, #a6efb1, {_rgba(g[1], 1)}); }}")
    return "\n".join(out).encode()


class _XRect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                ("width", ctypes.c_ushort), ("height", ctypes.c_ushort)]


class XInputShape:
    """Мышь ловит только сама таблетка: прозрачный запас окна под волны пропускает
    щелчки программе под ним. Через X SHAPE (ctypes): input_shape_combine_region
    требует cairo.Region, а python3-gi-cairo может не быть. Не вышло — окно ловит
    мышь всей площадью, а нажатия мимо таблетки просто не начинают перетаскивание."""

    SHAPE_INPUT, SHAPE_SET = 2, 0

    def __init__(self):
        self.ok = False
        self.last = None
        try:
            self.x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            self.xext = ctypes.CDLL(ctypes.util.find_library("Xext") or "libXext.so.6")
            self.x11.XOpenDisplay.restype = ctypes.c_void_p
            self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            self.x11.XFlush.argtypes = [ctypes.c_void_p]
            self.xext.XShapeCombineRectangles.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            self.xext.XShapeCombineMask.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_ulong, ctypes.c_int]
            self.dpy = None     # соединение открываем, только когда форма понадобится
        except (OSError, AttributeError):
            return
        self.ok = True

    def set(self, gdk_window, rect):
        """rect = (x, y, w, h) в координатах окна; None — всё окно."""
        if not self.ok or gdk_window is None or rect == self.last:
            return
        get_xid = getattr(gdk_window, "get_xid", None)
        if get_xid is None:
            return
        if self.dpy is None:
            self.dpy = self.x11.XOpenDisplay(None)
            if not self.dpy:
                self.ok = False
                return
        xid = get_xid()
        self.last = rect
        if rect is None:
            self.xext.XShapeCombineMask(self.dpy, xid, self.SHAPE_INPUT, 0, 0, 0, self.SHAPE_SET)
        else:
            r = _XRect(*(int(v) for v in rect))
            self.xext.XShapeCombineRectangles(self.dpy, xid, self.SHAPE_INPUT, 0, 0,
                                              ctypes.byref(r), 1, self.SHAPE_SET, 0)
        self.x11.XFlush(self.dpy)


_style_cache = [None, "sber"]     # [mtime конфига, вид]


def load_style():
    """Вид плашки из настроек; файл перечитываем, только если он изменился."""
    try:
        m = config.mtime()
        if m != _style_cache[0]:
            _style_cache[:] = [m, "classic" if config.load().get("overlay_style") == "classic"
                               else "sber"]
    except Exception:
        pass
    return _style_cache[1]


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def ease_out(x):
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def rounded(cr, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class Overlay(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        # Окно не должно красть фокус у программы, в которую диктуют.
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        vis = self.get_screen().get_rgba_visual()
        if vis:
            self.set_visual(vis)  # без RGBA углы таблетки были бы чёрными

        prov = Gtk.CssProvider()
        prov.load_from_data(CSS + sber_css())
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.root = Gtk.Fixed()
        self.root.get_style_context().add_class("root")
        self.add(self.root)
        # Волны — под таблеткой: Gtk.Fixed рисует детей в порядке добавления.
        self.waves = []
        for _ in range(N_WAVES):
            w = Gtk.Box()
            w.get_style_context().add_class("wave")
            w.set_size_request(MIN_W, H)
            self.root.put(w, 0, 0)
            self.waves.append(w)
        self.pill = Gtk.Box()
        self.pill.get_style_context().add_class("pill")
        self.inner = Gtk.Fixed()
        self.pill.pack_start(self.inner, True, True, 0)
        self.root.put(self.pill, MARGIN, MARGIN + SLIDE)

        def mk(cls, w, h, widget=None):
            wd = widget or Gtk.Box()
            wd.get_style_context().add_class(cls)
            wd.set_size_request(w, h)
            self.inner.put(wd, 0, 0)
            return wd

        self.halo = mk("halo", 22, 22)
        self.dot = mk("dot", 9, 9)
        self.bars = [mk("bar", int(BAR_W), int(BAR_MIN)) for _ in range(N_BARS)]
        self.wave_dots = [mk("wdot", 6, 6) for _ in range(3)]
        self.ring = []
        for i in range(8):
            d = mk("rdot", 5, 5)
            d.get_style_context().add_class(f"ring{i}")
            self.ring.append(d)
        self.label = Gtk.Label(label="")
        self.label.set_xalign(0)
        self.label.set_yalign(0.5)
        self.inner.put(self.label, 0, 0)
        self.timer = Gtk.Label(label="0:00")
        self.timer.get_style_context().add_class("timer")
        self.inner.put(self.timer, 0, 0)
        self.sbars = []
        for i in range(S_BARS):
            b = mk("sbar", S_BAR_W, S_BAR_MIN)
            b.get_style_context().add_class(f"sbar{i}")
            self.sbars.append(b)
        self.close = mk("close", CLOSE_D, CLOSE_D, Gtk.Label(label="✕"))
        self.root.show_all()
        self.shimmer = None
        self.shown = False
        self.label_text = ""
        self.lay = self.label.create_pango_layout("")  # шрифт берётся из CSS метки
        self.lay.set_wrap(Pango.WrapMode.WORD_CHAR)

        # состояние содержимого
        self.mode = None            # listening | recognizing | thinking | hint
        self.live = False           # рисуем волну и красную точку
        self.text = ""
        self.locked = False
        self.since = None
        self.hint_id = 0
        # размеры (цель и текущие, сглаживаются)
        self.tw, self.th = MIN_W, H
        self.cw, self.ch = MIN_W, H
        self.text_w = 0
        self.text_h = 0
        self.timer_w = 0
        # анимация
        self.tick_id = 0
        self.last_t = None
        self.t0 = time.monotonic()
        self.alpha = 0.0
        self.fading_out = False
        self.target_level = 0.0
        self.env = 0.0
        self.text_changed_at = 0.0
        self.mode_changed_at = 0.0
        self.last_geom = None
        self.last_opacity = None
        # вид «Сбер»
        self.style = None
        self.sber = False
        self.mx = self.my = MARGIN      # запас окна вокруг таблетки
        self.heights = [0.0] * S_BARS   # высоты столбиков 0…1
        self.bar_h = [None] * S_BARS
        self.bar_op = [None] * S_BARS
        self.wave_t = 0.0               # фаза волн (растёт со скоростью, зависящей от голоса)
        self.wave_int = 0.0             # яркость волн, сглаженная
        self.wave_p = [0.0] * N_WAVES   # где сейчас каждая волна: 0 — у края, 1 — растаяла
        self.wave_born = [(0.0, 1.0)] * N_WAVES   # (яркость, дальность) на момент рождения
        self.wave_geom = [None] * N_WAVES
        self.wave_op = [None] * N_WAVES
        self.done_at = None
        self.shape = XInputShape()
        self._set_style(load_style())
        # положение
        self.saved_pos = (None, None)
        self.anchor = None          # ("left"|"center", x, bottom)
        self.close_rect = None
        self.close_hover = False
        self._drag = None

        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.connect("button-press-event", self._press)
        self.connect("motion-notify-event", self._motion)
        self.connect("button-release-event", self._release)
        self.connect("leave-notify-event", self._leave)
        self._load_pos()

    # ── вид
    def _set_style(self, style):
        if style == self.style:
            return
        self.style = style
        self.sber = style == "sber"
        self.mx, self.my = (S_MX, S_MY) if self.sber else (MARGIN, MARGIN)
        ctx = self.pill.get_style_context()
        ctx.add_class("sber") if self.sber else ctx.remove_class("sber")
        for w in self.waves:
            w.set_visible(False)        # «Сбер» сам покажет волну, когда она проявится
        self.wave_op = [None] * N_WAVES
        self.wave_geom = [None] * N_WAVES
        self.last_geom = None
        self.shape.last = False         # форму окна для мыши — заново

    # ── положение
    def _load_pos(self):
        try:
            cfg = config.load()
            self.saved_pos = (cfg.get("overlay_x"), cfg.get("overlay_y"))
        except Exception:
            pass

    def _init_anchor(self):
        # Конфиг читаем заново при каждом новом показе: настройка применяется без перезапуска.
        x, y = None, None
        try:
            cfg = config.load()
            if not cfg.get("overlay_reset_position", True):
                x, y = cfg.get("overlay_x"), cfg.get("overlay_y")
        except Exception:
            x, y = self.saved_pos
        if x is not None and y is not None:
            self.anchor = ("left", float(x), float(y) + H)
            return
        disp = Gdk.Display.get_default()
        mon = disp.get_primary_monitor() or disp.get_monitor(0)
        g = mon.get_geometry()
        self.anchor = ("center", g.x + g.width / 2.0, float(g.y + g.height - BOTTOM_GAP))

    def _apply_geometry(self, force=False):
        pw, ph = int(round(self.cw)), int(round(self.ch))
        mx, my = self.mx, self.my
        ww, wh = pw + 2 * mx, ph + 2 * my + SLIDE
        kind, ax, bottom = self.anchor
        left = ax - pw / 2.0 if kind == "center" else ax
        geom = (int(round(left)) - mx, int(round(bottom)) - ph - my, ww, wh)
        stale = self.get_visible() and self.get_size() != (ww, wh)  # GTK раздул окно по натуральной ширине
        if geom == self.last_geom and not force and not stale:
            return
        if not self.last_geom or geom[2:] != self.last_geom[2:] or stale:
            self.root.set_size_request(ww, wh)
            self.set_default_size(ww, wh)
            self.resize(ww, wh)
        self.move(geom[0], geom[1])
        self.last_geom = geom

    # ── перетаскивание мышью
    def _in_close(self, ev):
        r = self.close_rect
        return bool(r) and r[0] <= ev.x <= r[0] + r[2] and r[1] <= ev.y <= r[1] + r[3]

    def _in_pill(self, ev):
        """Нажатие по самой таблетке, а не по прозрачному запасу под волны."""
        if not self.sber:
            return True                 # классический вид: как раньше, всё окно
        x0 = self.mx
        y0 = self.my + SLIDE * (1 - ease_out(self.alpha))
        return x0 - 2 <= ev.x <= x0 + self.cw + 2 and y0 - 2 <= ev.y <= y0 + self.ch + 2

    def _press(self, _w, ev):
        if ev.button == 1 and self._in_pill(ev):
            self._drag = [ev.x_root, ev.y_root, *self.get_position(), False, self._in_close(ev)]
        return False

    def _motion(self, _w, ev):
        d = self._drag
        if d:
            sx, sy, wx, wy = d[:4]
            if not d[4] and abs(ev.x_root - sx) + abs(ev.y_root - sy) > 4:
                d[4] = True
            if d[4]:
                nx, ny = int(wx + ev.x_root - sx), int(wy + ev.y_root - sy)
                self.move(nx, ny)
                self.last_geom = (nx, ny) + self.last_geom[2:]
                self.anchor = ("left", nx + self.mx, ny + self.my + self.ch)
        else:
            hov = self._in_close(ev)
            if hov != self.close_hover:
                self._set_close_hover(hov)
        return False

    def _release(self, _w, ev):
        d, self._drag = self._drag, None
        if not d:
            return False
        if d[4]:
            _, ax, bottom = self.anchor
            x, y = int(ax), int(bottom - H)
            self.saved_pos = (x, y)
            emit({"moved": [x, y]})
        elif d[5] and self._in_close(ev):
            emit({"cancel": True})
        return False

    def _set_close_hover(self, on):
        self.close_hover = on
        ctx = self.close.get_style_context()
        ctx.add_class("hover") if on else ctx.remove_class("hover")

    def _leave(self, _w, _ev):
        if self.close_hover:
            self._set_close_hover(False)
        return False

    # ── содержимое и размеры
    def _cancel_hint(self):
        if self.hint_id:
            GLib.source_remove(self.hint_id)
            self.hint_id = 0

    def _icon_w(self):
        if self.sber:
            return 0 if self.mode in (None, "hint") else S_WAVE_W
        return {"listening": 10 + 12 + WAVE_W, "recognizing": 30, "thinking": 20}.get(self.mode, 0)

    def _remeasure(self):
        hint = self.mode == "hint"
        self.lay.set_width(int((MAX_W - 2 * 20) * Pango.SCALE) if hint else -1)
        self.lay.set_text(self.text, -1)
        tw, th = self.lay.get_pixel_size()
        self.text_w, self.text_h = tw, th
        # Переносы расставляем сами: перенос внутри GtkLabel раздувает натуральный размер окна.
        raw = self.text.encode("utf-8")
        self.label_text = "\n".join(
            raw[ln.start_index:ln.start_index + ln.length].decode("utf-8").rstrip()
            for ln in self.lay.get_lines_readonly()) if hint else self.text
        self.lay.set_text("88:88", -1)
        self.timer_w = self.lay.get_pixel_size()[0]
        self.lay.set_text(self.text, -1)
        self.label.set_size_request(tw + 2, th)
        if hint:
            w = tw + 40
            h = max(H, th + 22)
        else:
            w = PAD + self._icon_w() + 12 + tw + PAD
            if self.locked:
                w += 12 + self.timer_w + 10 + CLOSE_D - 6
            h = H
        self.tw, self.th = min(MAX_W, max(MIN_W, w)), h

    def _set_mode(self, mode, text, live=False):
        if not self.shown or self.alpha <= 0.0:
            self._set_style(load_style())   # вид из настроек — с каждым новым показом
        if mode != "done" and self.done_at is not None:
            self._set_done(False)
        changed_text = text != self.text or mode != self.mode
        if mode != self.mode:
            self.mode_changed_at = time.monotonic()
        self.mode = mode
        self.live = live
        self._cancel_hint()
        if changed_text:
            self.text_changed_at = time.monotonic()
        self.text = text
        self._remeasure()
        self._apply_mode()
        self._present()

    def _apply_mode(self):
        m = self.mode
        hint = m == "hint"
        sb = self.sber
        for w in [self.halo, self.dot, *self.bars]:
            w.set_visible(not sb and m == "listening")
        for w in self.wave_dots:
            w.set_visible(not sb and m == "recognizing")
        for w in self.ring:
            w.set_visible(not sb and m == "thinking")
        for w in self.sbars:
            w.set_visible(sb and m not in (None, "hint"))
        self.timer.set_visible(self.locked and not hint)
        self.close.set_visible(self.locked and not hint)
        # блик по тексту: (цвет начала, цвет конца, цвет блика)
        if m == "recognizing" and sb:
            self.shimmer = (SH_GREY, SH_GREY, (1.0, 1.0, 1.0))
        elif m == "thinking" and sb:
            self.shimmer = (SH_GREEN, SH_BLUE, (1.0, 1.0, 1.0))
        elif m == "recognizing":
            self.shimmer = ((0.60, 0.63, 0.72), (0.60, 0.63, 0.72), (1.0, 1.0, 1.0))
        elif m == "thinking":
            self.shimmer = (BLUE, VIOLET, (1.0, 1.0, 1.0))
        else:
            self.shimmer = None
            self.label.set_attributes(None)
        self.label.set_text(self.label_text)

    def _present(self):
        """Показать окно (если скрыто) и запустить анимацию."""
        self.fading_out = False
        if not self.shown or self.alpha <= 0.0:
            self.cw, self.ch = self.tw, self.th
            self.last_geom = None
            self.heights = [0.0] * S_BARS
            self.wave_int = 0.0
            self.wave_born = [(0.0, 1.0)] * N_WAVES
            if self.anchor is None or not self.shown:
                self._init_anchor()
            self._apply_geometry(force=True)
            if not self.shown:
                # Окно уже отображено и прозрачно (см. _park) — только переезжает на место.
                self.set_opacity(0.0)
                self.last_opacity = 0.0
                self.shown = True
        self._start_ticks()

    def _park(self):
        """Спрятать, не закрывая: прозрачное окно за краем экрана. Новое окно X-сервер
        в первом кадре рисует чёрным, пока не применится прозрачность, — поэтому окно
        отображается один раз при запуске, а дальше только переезжает."""
        self.shown = False
        self.set_opacity(0.0)
        self.last_opacity = 0.0
        self.move(-10000, -10000)
        if not self.get_visible():
            self.show()

    def _start_ticks(self):
        if not self.tick_id:
            self.last_t = None
            self.tick_id = self.add_tick_callback(self._on_tick)

    def _stop_ticks(self):
        if self.tick_id:
            self.remove_tick_callback(self.tick_id)
            self.tick_id = 0

    def set_level(self, db):
        # Нелинейно: обычная речь (−35..−15 дБ) занимает почти весь диапазон.
        x = (float(db) + 50.0) / 35.0
        self.target_level = min(1.0, max(0.0, x)) ** 0.6

    def set_locked(self, locked, since=None):
        self.locked = bool(locked)
        self.since = (float(since) if since else time.time()) if self.locked else None
        if self.mode:
            self._remeasure()
            self._apply_mode()

    def show_hint(self, text, ms):
        self._set_mode("hint", text)
        self.hint_id = GLib.timeout_add(max(500, int(ms)), self._hint_done)

    def _hint_done(self):
        self.hint_id = 0
        self._begin_hide()
        return False

    def _begin_hide(self):
        self.fading_out = True
        if self.shown:
            self._start_ticks()

    def _set_done(self, on):
        self.done_at = time.monotonic() if on else None
        for w in [self.pill, *self.sbars]:
            ctx = w.get_style_context()
            ctx.add_class("done") if on else ctx.remove_class("done")

    def show_done(self):
        """«Готово»: текст ушёл в программу — короткая зелёная вспышка, одна
        яркая волна наружу и затухание."""
        self._set_mode("done", "Готово")
        self._set_done(True)
        self.wave_t = 0.0
        self.hint_id = GLib.timeout_add(int(DONE_S * 1000), self._hint_done)

    # ── кадр
    def _on_tick(self, _w, clock):
        now = time.monotonic()
        dt = 1 / 60 if self.last_t is None else min(0.1, now - self.last_t)
        self.last_t = now

        # появление / исчезание
        step = dt / ((0.3 if self.done_at else 0.14) if self.fading_out else 0.2)
        self.alpha = max(0.0, self.alpha - step) if self.fading_out else min(1.0, self.alpha + step)
        op = ease_out(self.alpha)
        if op != self.last_opacity:
            self.set_opacity(op)
            self.last_opacity = op
        if self.fading_out and self.alpha <= 0.0:
            self.mode = None
            if self.done_at is not None:
                self._set_done(False)
            self._park()
            self.tick_id = 0
            return False  # видимости нет — кадры не гоним

        # уровень: быстрая атака, медленный спад
        target = self.target_level if self.live else 0.0
        tau = 0.08 if target > self.env else 0.3
        self.env += (target - self.env) * (1 - math.exp(-dt / tau))

        # плавная ширина/высота
        k = 1 - math.exp(-dt / 0.09)
        self.cw += (self.tw - self.cw) * k
        self.ch += (self.th - self.ch) * k
        if abs(self.tw - self.cw) < 0.3:
            self.cw = self.tw
        if abs(self.th - self.ch) < 0.3:
            self.ch = self.th
        if not (self._drag and self._drag[4]):
            self._apply_geometry()
        if self.sber:
            self._update_sber(now - self.t0, dt)
        else:
            self._update_widgets(now - self.t0)
        return True

    # ── обновление виджетов
    def _update_widgets(self, t):
        now = time.monotonic()
        pw, ph = int(round(self.cw)), int(round(self.ch))
        slide = SLIDE * (1 - ease_out(self.alpha))
        self.root.move(self.pill, MARGIN, int(round(MARGIN + slide)))
        self.pill.set_size_request(pw, ph)
        fade = min(1.0, (now - self.mode_changed_at) / 0.18)
        tfade = min(1.0, (now - self.text_changed_at) / 0.15)
        cy = ph / 2.0
        hint = self.mode == "hint"
        x = 20 if hint else PAD
        mv = self.inner.move
        listening = self.mode == "listening"

        if listening:
            pulse = 0.5 + 0.5 * math.sin(t * 2 * math.pi / 1.4)
            self.halo.set_opacity((0.25 + 0.45 * pulse) * fade)
            self.dot.set_opacity((0.75 + 0.25 * pulse) * fade)
            mv(self.halo, x + 5 - 11, int(cy - 11))
            mv(self.dot, x + 5 - 4.5, int(cy - 4.5))
            env = self.env
            for i, bar in enumerate(self.bars):
                # «дыхание» каждой полоски со своей фазой, даже при ровном уровне
                s = 0.5 + 0.5 * math.sin(t * (5.0 + 0.7 * i) + i * 1.3)
                idle = 0.10 + 0.08 * (0.5 + 0.5 * math.sin(t * 1.7 + i * 0.8))
                amp = env * BAR_PROFILE[i] * (0.55 + 0.45 * s)
                v = min(1.0, max(amp, idle * (1 - env * 0.7)))
                h = int(round(BAR_MIN + (BAR_MAX - BAR_MIN) * v))
                if h != bar.get_size_request()[1]:
                    bar.set_size_request(int(BAR_W), h)
                mv(bar, x + 22 + i * (BAR_W + BAR_GAP), int(round(cy - h / 2.0)))
                bar.set_opacity(fade)
        elif self.mode == "recognizing":
            for i, d in enumerate(self.wave_dots):
                ph_ = math.sin(t * 2 * math.pi / 1.1 - i * 0.9)
                mv(d, x + 2 + i * 10, int(round(cy - 3 - 5 * max(0.0, ph_))))
                d.set_opacity((0.4 + 0.6 * (0.5 + 0.5 * ph_)) * fade)
        elif self.mode == "thinking":
            head = (t * 9.0) % 8
            for i, d in enumerate(self.ring):
                ang = i * math.pi / 4 - math.pi / 2
                mv(d, x + 10 + 7.5 * math.cos(ang) - 2.5, int(round(cy + 7.5 * math.sin(ang) - 2.5)))
                d.set_opacity((0.15 + 0.85 * (1 - ((head - i) % 8) / 8.0) ** 1.6) * fade)
        if not hint:
            x += self._icon_w() + 12

        # текст (блик по символам — через Pango-атрибуты)
        if self.shimmer:
            self._apply_shimmer(t)
        self.label.set_opacity(tfade)
        mv(self.label, x, int(round((ph - self.text_h) / 2.0 + (1 - tfade) * 3)))
        x += self.text_w

        self.close_rect = None
        show_lock = self.locked and not hint
        if show_lock:
            s = max(0, int(time.time() - (self.since or time.time())))
            txt = f"{s // 60}:{s % 60:02d}"
            if txt != self.timer.get_text():
                self.timer.set_text(txt)
            mv(self.timer, x + 12, int((ph - self.text_h) / 2.0))
            bx = pw - 12 - CLOSE_D
            mv(self.close, bx, int(cy - CLOSE_D / 2))
            self.close_rect = (MARGIN + bx, MARGIN + slide + cy - CLOSE_D / 2, CLOSE_D, CLOSE_D)
        self.shape.set(self.get_window(), None)

    # ── вид «Сбер»
    def _update_sber(self, t, dt):
        now = time.monotonic()
        pw, ph = int(round(self.cw)), int(round(self.ch))
        mx = self.mx
        top = int(round(self.my + SLIDE * (1 - ease_out(self.alpha))))
        self.root.move(self.pill, mx, top)
        self.pill.set_size_request(pw, ph)
        tfade = min(1.0, (now - self.text_changed_at) / 0.15)
        cy = ph / 2.0
        hint = self.mode == "hint"
        x = 20 if hint else PAD
        mv = self.inner.move

        self._sber_waves(dt, pw, ph, mx, top)
        if not hint and self.mode:
            fade = min(1.0, (now - self.mode_changed_at) / 0.18)
            ops = self._sber_bars(t, dt)
            for i, b in enumerate(self.sbars):
                h = int(round(S_BAR_MIN + (S_BAR_MAX - S_BAR_MIN) * min(1.0, self.heights[i])))
                if h != self.bar_h[i]:
                    b.set_size_request(S_BAR_W, h)
                    self.bar_h[i] = h
                mv(b, x + i * (S_BAR_W + S_BAR_GAP), int(round(cy - h / 2.0)))
                op = round((0.5 + 0.5 * fade) * ops[i], 2)
                if op != self.bar_op[i]:
                    b.set_opacity(op)
                    self.bar_op[i] = op
            x += self._icon_w() + 12

        if self.shimmer:
            self._apply_shimmer(t)
        self.label.set_opacity(tfade)
        mv(self.label, x, int(round((ph - self.text_h) / 2.0 + (1 - tfade) * 3)))
        x += self.text_w

        self.close_rect = None
        if self.locked and not hint:
            s = max(0, int(time.time() - (self.since or time.time())))
            txt = f"{s // 60}:{s % 60:02d}"
            if txt != self.timer.get_text():
                self.timer.set_text(txt)
            mv(self.timer, x + 12, int((ph - self.text_h) / 2.0))
            bx = pw - 12 - CLOSE_D
            mv(self.close, bx, int(cy - CLOSE_D / 2))
            self.close_rect = (mx + bx, top + cy - CLOSE_D / 2, CLOSE_D, CLOSE_D)
        # мышь ловит только таблетка: щелчки по волнам уходят программе под ней
        self.shape.set(self.get_window(), (mx, top, pw, ph))

    def _sber_waves(self, dt, pw, ph, mx, top):
        """Мягкие «пилюли» рождаются у краёв таблетки, расходятся во все стороны
        и тают. Каждая запоминает громкость в момент рождения: громче голос — чаще,
        ярче и дальше волны. «Договаривайте…» — вполсилы; «Готово» — один всплеск."""
        m = self.mode
        if m == "done":
            speed = 1.7
        else:
            if m == "listening" and self.live:
                env = self.env
                target, speed = 0.30 + 0.70 * env, 0.40 + 0.90 * env
                if self.text == LIVE_LABEL:
                    target, speed = target * 0.45, speed * 0.7
            else:
                target, speed = 0.0, 0.5
            tau = 0.08 if target > self.wave_int else 0.4
            self.wave_int += (target - self.wave_int) * (1 - math.exp(-dt / tau))
        self.wave_t += dt * speed
        for i, w in enumerate(self.waves):
            if m == "done":
                p = self.wave_t - i * 0.14       # волны одна за другой, без повтора
                born, reach = 1.0, 1.0
                op = 0.0 if not 0.0 < p < 1.0 else (1 - p) ** 1.4 * min(1.0, p * 8)
            else:
                p = (self.wave_t + i / N_WAVES) % 1.0
                if p < self.wave_p[i]:           # волна родилась заново
                    self.wave_born[i] = (self.wave_int, 0.65 + 0.35 * self.env)
                born, reach = self.wave_born[i]
                op = born * (1 - p) ** 1.6 * min(1.0, p * 6)
            self.wave_p[i] = p
            p = min(1.0, max(0.0, p))
            d = (1 - (1 - p) ** 2) * reach
            dx, dy = int(round(d * REACH_X)), int(round(d * REACH_Y))
            geom = (mx - dx, top - dy, pw + 2 * dx, ph + 2 * dy)
            old = self.wave_geom[i]
            if geom != old:
                if old is None or geom[2:] != old[2:]:
                    w.set_size_request(geom[2], geom[3])
                self.root.move(w, geom[0], geom[1])
                self.wave_geom[i] = geom
            op = round(op, 3)
            if op != self.wave_op[i]:
                w.set_opacity(op)
                if (op > 0) != ((self.wave_op[i] or 0) > 0):
                    w.set_visible(op > 0)       # растаявшую волну и не рисуем
                self.wave_op[i] = op

    def _sber_bars(self, t, dt):
        """Высоты столбиков (0…1) и их яркость. Слушаем — за голосом: вверх рывком,
        вниз плавно, в тишине — кружки. Распознаём / причёсываем — по столбикам
        катится волна."""
        hs, m = self.heights, self.mode
        ops = [1.0] * S_BARS
        up, down = 1 - math.exp(-dt / 0.04), 1 - math.exp(-dt / 0.24)
        for i in range(S_BARS):
            if m == "listening":
                s = 0.5 + 0.5 * math.sin(t * (6.1 + 0.83 * i) + i * 1.7)
                s2 = 0.5 + 0.5 * math.sin(t * (3.7 + 0.41 * i) + i * 2.9)
                tg = (self.env if self.live else 0.0) * S_PROFILE[i] * (0.35 + 0.4 * s + 0.25 * s2)
            elif m == "recognizing":                # одна волна бежит слева направо
                pos = (t * 12.0) % (S_BARS + 7) - 3.5
                k = math.exp(-((i - pos) ** 2) / (2 * 1.5 ** 2))
                tg, ops[i] = 0.04 + 0.46 * k, 0.55 + 0.45 * k
            elif m == "thinking":                   # непрерывная бегущая синусоида
                k = 0.5 + 0.5 * math.sin(t * 7.0 - i * 0.62)
                tg, ops[i] = 0.06 + 0.40 * k * k, 0.6 + 0.4 * k
            elif m == "done":                       # ровная зелёная дуга
                tg = 0.18 + 0.32 * (S_PROFILE[i] - 0.62) / 0.38
            else:
                tg = 0.0
            hs[i] += (tg - hs[i]) * (up if tg > hs[i] else down)
        return ops

    def _apply_shimmer(self, t):
        base0, base1, hi = self.shimmer
        n = max(1, len(self.text))
        p = (t * 0.7) % 1.7 - 0.35
        attrs = Pango.AttrList()
        pos = 0
        for i, ch in enumerate(self.text):
            f = (i + 0.5) / n
            k = max(0.0, 1 - abs(f - p) / 0.22)
            k = k * k * (3 - 2 * k)
            col = [(base0[c] + (base1[c] - base0[c]) * f) * (1 - k) + hi[c] * k for c in range(3)]
            a = Pango.attr_foreground_new(*(int(v * 65535) for v in col))
            a.start_index = pos
            pos += len(ch.encode("utf-8"))
            a.end_index = pos
            attrs.insert(a)
        self.label.set_attributes(attrs)

    def handle(self, msg):
        if "hint" in msg:
            self.show_hint(str(msg["hint"]), msg.get("ms", 3000))
        if "locked" in msg:
            self.set_locked(msg["locked"], msg.get("since"))
        show = msg.get("show")
        if show == "listening":
            self._set_mode("listening", "Слушаю", live=True)
        elif show == "recognizing":
            self._set_mode("recognizing", "Распознаю…")
        elif show == "thinking":
            label = msg.get("label") or "Думаю…"
            if label == LIVE_LABEL:
                self._set_mode("listening", label, live=True)
            else:
                self._set_mode("thinking", label)
        if "level" in msg:
            self.set_level(msg["level"])
        if msg.get("hide"):
            self._cancel_hint()
            # Скрытие после «Распознаю» / «Причёсываю» — текст пошёл в программу.
            if (self.sber and self.shown and not self.fading_out and msg.get("done", True)
                    and self.mode in ("recognizing", "thinking")):
                self.show_done()
            elif self.shown:
                self._begin_hide()


# Сколько ждать после первого (прозрачного) отображения окна, прежде чем показывать
# плашку: XWayland применяет прозрачность не сразу, и окно, показанное раньше,
# на кадр выходит чёрным прямоугольником.
SETTLE_S = 0.4


def main():
    win = Overlay()
    win._park()
    buf = bytearray()
    ready_at = time.monotonic() + SETTLE_S
    early = []          # команды, пришедшие, пока окно не устоялось

    def deliver(msg):
        if early or time.monotonic() < ready_at:
            if not early:
                GLib.timeout_add(int(max(0.0, ready_at - time.monotonic()) * 1000) + 10, flush)
            early.append(msg)
        else:
            win.handle(msg)

    def flush():
        while early:
            win.handle(early.pop(0))
        return False

    def on_stdin(fd, cond):
        if cond & GLib.IOCondition.IN:
            try:
                data = os.read(fd, 65536)
            except OSError:
                data = b""
            if not data:
                Gtk.main_quit()
                return False
            buf.extend(data)
            while b"\n" in buf:
                line, _, rest = bytes(buf).partition(b"\n")
                buf[:] = rest
                try:
                    msg = json.loads(line.decode("utf-8"))
                    if isinstance(msg, dict):
                        deliver(msg)
                except (ValueError, UnicodeDecodeError):
                    pass  # мусор в потоке не должен ронять оверлей
            return True
        Gtk.main_quit()  # HUP без данных — родитель закрыл канал
        return False

    GLib.io_add_watch(sys.stdin.fileno(), GLib.PRIORITY_DEFAULT,
                      GLib.IOCondition.IN | GLib.IOCondition.HUP, on_stdin)
    Gtk.main()


if __name__ == "__main__":
    main()
