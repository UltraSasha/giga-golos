"""Окно «Горячие клавиши» (GTK4 + libadwaita): нажать новое сочетание и сохранить.

Сохранение — команда set_hotkeys демону с сочетаниями в записи GTK («<Alt>F9»).
С порталом демон сбрасывает привязку GNOME и привязывает заново (GNOME покажет окно
подтверждения), без портала (GNOME 42–47) — пишет своё сочетание в настройки GNOME.
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from pisar import ui_common as uc  # noqa: E402
from pisar.ui_common import MODIFIER_KEYS, SHORTCUTS, human  # noqa: E402

# Флаги GTK -> запись GTK
MASKS = ((Gdk.ModifierType.CONTROL_MASK, "<Control>"),
         (Gdk.ModifierType.ALT_MASK, "<Alt>"),
         (Gdk.ModifierType.SHIFT_MASK, "<Shift>"),
         (Gdk.ModifierType.SUPER_MASK, "<Super>"))

HINT_PORTAL = ("Нажмите «Изменить», затем нужное сочетание. Можно и одну клавишу, "
               "например правый Ctrl или F8. Esc — отмена. После сохранения GNOME "
               "попросит подтвердить новую клавишу.")
HINT_GNOME = ("Нажмите «Изменить», затем нужное сочетание, например F9 или Ctrl+Alt+Пробел. "
              "Esc — отмена. На этой версии GNOME клавишу нажимают один раз, чтобы начать "
              "запись, и второй раз, чтобы закончить.")


def current() -> dict[str, str]:
    return uc.current_hotkeys()


def _mods_prefix(state: Gdk.ModifierType) -> str:
    return "".join(gtk for mask, gtk in MASKS if state & mask)


class KeyDialog(Adw.Dialog):
    def __init__(self, on_save, backend: str = "portal"):
        super().__init__(title="Горячие клавиши", content_width=440)
        self.on_save = on_save
        self.backend = backend
        self.values = uc.current_hotkeys(backend)
        self.capturing = None   # sid, который сейчас ждёт нажатия
        self.pending = None     # нажатый модификатор: засчитаем, если отпустят его одного

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(
            description=HINT_GNOME if backend == "gnome" else HINT_PORTAL)
        self.rows = {}
        for sid, title in SHORTCUTS:
            row = Adw.ActionRow(title=title, subtitle=human(self.values.get(sid, "")))
            btn = Gtk.Button(label="Изменить", valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b, s=sid: self._start(s))
            row.add_suffix(btn)
            group.add(row)
            self.rows[sid] = row
        page.add(group)
        self.save_btn = Gtk.Button(label="Сохранить", halign=Gtk.Align.CENTER, sensitive=False,
                                   margin_bottom=18)
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.add_css_class("pill")
        self.save_btn.connect("clicked", self._save)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(page)
        box.append(self.save_btn)
        view.set_content(box)
        self.set_child(view)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._pressed)
        keys.connect("key-released", self._released)
        self.add_controller(keys)

    def _start(self, sid):
        self.capturing, self.pending = sid, None
        self.rows[sid].set_subtitle("Нажмите сочетание… (Esc — отмена)")

    def _finish(self, accel):
        sid, self.capturing, self.pending = self.capturing, None, None
        problem = uc.accel_problem(accel, self.backend, sid) if accel else ""
        if problem:
            self.rows[sid].set_subtitle(problem)
            return
        if accel:
            self.values[sid] = accel
            self.save_btn.set_sensitive(True)
        self.rows[sid].set_subtitle(human(self.values.get(sid, "")))

    def _pressed(self, _c, keyval, _code, state):
        if not self.capturing:
            return False
        name = Gdk.keyval_name(keyval) or ""
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if name == "Escape" and not mods:
            self._finish(None)
        elif name in MODIFIER_KEYS:
            self.pending = (name, _mods_prefix(mods))
        else:
            self._finish(_mods_prefix(mods) + name)
        return True

    def _released(self, _c, keyval, _code, _state):
        if self.capturing and self.pending and Gdk.keyval_name(keyval) == self.pending[0]:
            name, prefix = self.pending
            self._finish(prefix + name)

    def _save(self, *_):
        self.on_save(dict(self.values))
        self.close()
