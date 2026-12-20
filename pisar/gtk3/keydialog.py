"""Окно «Горячие клавиши» на GTK3 (запасное, для систем без libadwaita 1.5).

Повторяет pisar/keycapture.py: нажать новое сочетание и сохранить. Сохранение —
on_save({sid: сочетание в записи GTK, например "<Control><Alt>space"}).
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from pisar import ui_common as uc  # noqa: E402
from pisar.ui_common import MODIFIER_KEYS, SHORTCUTS, human  # noqa: E402

# Флаги GTK3 -> запись GTK. MOD4 — тот же Super (X11 ставит его вместо SUPER).
MASKS = ((Gdk.ModifierType.CONTROL_MASK, "<Control>"),
         (Gdk.ModifierType.MOD1_MASK, "<Alt>"),
         (Gdk.ModifierType.SHIFT_MASK, "<Shift>"),
         (Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.MOD4_MASK, "<Super>"))

HINT_PORTAL = ("Нажмите «Изменить», затем нужное сочетание. Можно и одну клавишу, "
               "например правый Ctrl или F8. Esc — отмена. После сохранения GNOME "
               "попросит подтвердить новую клавишу.")
HINT_GNOME = ("Нажмите «Изменить», затем нужное сочетание, например F9 или Ctrl+Alt+Пробел. "
              "Esc — отмена. На этой версии GNOME клавишу нажимают один раз, чтобы начать "
              "запись, и второй раз, чтобы закончить.")


def mods_prefix(state) -> str:
    return "".join(gtk for mask, gtk in MASKS if state & mask)


def key_name(keyval: int) -> str:
    """Имя клавиши; буквы — строчные, как в записи GTK («<Control>d», а не «D»)."""
    return Gdk.keyval_name(Gdk.keyval_to_lower(keyval)) or ""


class KeyDialog(Gtk.Dialog):
    def __init__(self, parent, on_save, backend: str = "portal"):
        super().__init__(title="Горячие клавиши", transient_for=parent, modal=True,
                         use_header_bar=True, destroy_with_parent=True)
        self.set_default_size(440, -1)
        self.on_save = on_save
        self.backend = backend
        self.values = uc.current_hotkeys(backend)
        self.capturing = None   # sid, который сейчас ждёт нажатия
        self.pending = None     # нажатый модификатор: засчитаем, если отпустят его одного

        self.add_button("Отмена", Gtk.ResponseType.CANCEL)
        self.save_btn = self.add_button("Сохранить", Gtk.ResponseType.OK)
        self.save_btn.get_style_context().add_class("suggested-action")
        self.save_btn.set_sensitive(False)

        box = self.get_content_area()
        box.set_spacing(12)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(18)
        hint = Gtk.Label(label=HINT_GNOME if backend == "gnome" else HINT_PORTAL,
                         wrap=True, xalign=0, max_width_chars=50)
        hint.get_style_context().add_class("dim-label")
        box.pack_start(hint, False, False, 0)

        lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        frame = Gtk.Frame()
        frame.add(lb)
        box.pack_start(frame, False, False, 0)
        self.subs = {}
        for sid, title in SHORTCUTS:
            row = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8,
                          margin_start=12, margin_end=12)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            texts.pack_start(Gtk.Label(label=title, xalign=0), False, False, 0)
            sub = Gtk.Label(label=human(self.values.get(sid, "")), xalign=0, wrap=True,
                            max_width_chars=36)
            sub.get_style_context().add_class("dim-label")
            texts.pack_start(sub, False, False, 0)
            row.pack_start(texts, True, True, 0)
            btn = Gtk.Button(label="Изменить", valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b, s=sid: self._start(s))
            row.pack_end(btn, False, False, 0)
            lr = Gtk.ListBoxRow(activatable=False)
            lr.add(row)
            lb.add(lr)
            self.subs[sid] = sub

        # Обработчик окна идёт раньше фокуса и раньше Esc диалога — ловим всё сами.
        self.connect("key-press-event", self._pressed)
        self.connect("key-release-event", self._released)
        self.connect("response", self._on_response)
        self.show_all()

    def _start(self, sid):
        self.capturing, self.pending = sid, None
        self.subs[sid].set_text("Нажмите сочетание… (Esc — отмена)")

    def _finish(self, accel):
        sid, self.capturing, self.pending = self.capturing, None, None
        problem = uc.accel_problem(accel, self.backend, sid) if accel else ""
        if problem:
            self.subs[sid].set_text(problem)
            return
        if accel:
            self.values[sid] = accel
            self.save_btn.set_sensitive(True)
        self.subs[sid].set_text(human(self.values.get(sid, "")))

    def _pressed(self, _w, event):
        if not self.capturing:
            return False
        name = key_name(event.keyval)
        mods = event.state & Gtk.accelerator_get_default_mod_mask()
        if name == "Escape" and not mods:
            self._finish(None)
        elif name in MODIFIER_KEYS:
            self.pending = (name, mods_prefix(mods))
        else:
            self._finish(mods_prefix(mods) + name)
        return True

    def _released(self, _w, event):
        if not (self.capturing and self.pending):
            return False
        if key_name(event.keyval) == self.pending[0]:
            name, prefix = self.pending
            self._finish(prefix + name)
        return True

    def _on_response(self, _d, resp):
        if resp == Gtk.ResponseType.OK:
            self.on_save(dict(self.values))
        self.destroy()
