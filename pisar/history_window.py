"""Окно «История» (GTK4 + libadwaita), отдельный процесс.

Запуск: /usr/bin/python3 -m pisar.launch history  (из папки установки).
Показывает все диктовки из файла истории (pisar/history.py): новые сверху,
по дням, с поиском. Список — Gtk.ListView на Gio.ListStore: строки создаются
только для видимых записей, поэтому окно открывается быстро и на 5000 записях.
Файл перечитывается раз в 2 с, если изменился; в список вносится только
разница, поэтому ничего не моргает.
"""
from __future__ import annotations

import os
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from pisar import history  # noqa: E402
from pisar import identity  # noqa: E402
from pisar import ui_common as uc  # noqa: E402

APP_ID = f"{identity.APP_ID}.History"
REFRESH_MS = 2000
# Сначала в список кладём столько записей — их хватает на экран, и окно
# появляется быстро; остальные — сразу после первого кадра.
FIRST_ROWS = 30

CSS = """
listview.hist-list { background: none; }
listview.hist-list > row { padding: 0; background: none; }
listview.hist-list > row:hover, listview.hist-list > row:selected { background: none; }
.hist-entry { padding: 10px 6px 10px 14px; }
.hist-day { margin: 18px 6px 6px 6px; }
"""


class Entry(GObject.Object):
    """Запись в модели списка: время, текст и заголовок дня (только у первой записи дня)."""
    t = GObject.Property(type=str, default="")
    text = GObject.Property(type=str, default="")
    header = GObject.Property(type=str, default="")

    def __init__(self, t, text, header):
        super().__init__(t=t, text=text, header=header)


class HistoryWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=f"{identity.APP_NAME}: история",
                         default_width=640, default_height=720)
        self.all = []          # все записи, новые первыми
        self.shown = []        # [(время, текст, заголовок)] — то, что сейчас в модели
        self.sig = None

        css = Gtk.CssProvider()
        css.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title="История")
        header.set_title_widget(self.title)
        self.clear_btn = Gtk.Button(label="Очистить…", tooltip_text="Очистить историю")
        self.clear_btn.connect("clicked", self._confirm_clear)
        header.pack_end(self.clear_btn)
        view.add_top_bar(header)

        self.search = Gtk.SearchEntry(placeholder_text="Поиск по истории", hexpand=True)
        self.search.connect("search-changed", lambda *_: self._apply())
        # Печатать можно сразу, не щёлкая в поле поиска.
        self.search.set_key_capture_widget(self)
        sbox = Gtk.Box(margin_top=6, margin_bottom=6, margin_start=12, margin_end=12)
        sbox.append(self.search)
        view.add_top_bar(Adw.Clamp(maximum_size=720, child=sbox))

        self.store = Gio.ListStore(item_type=Entry)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_row)
        factory.connect("bind", self._bind_row)
        lv = Gtk.ListView(model=Gtk.NoSelection(model=self.store), factory=factory)
        lv.add_css_class("hist-list")
        clamp = Adw.ClampScrollable(maximum_size=720, child=lv)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True,
                                    child=clamp)
        self.scroll = scroll

        self.stack = Gtk.Stack()
        self.stack.add_named(scroll, "list")
        self.stack.add_named(Adw.StatusPage(
            icon_name="document-open-recent-symbolic", title="Диктовок пока нет",
            description="Всё, что вы надиктуете, появится здесь"), "empty")
        self.stack.add_named(Adw.StatusPage(
            icon_name="edit-find-symbolic", title="Ничего не найдено",
            description="Попробуйте другие слова"), "nothing")
        view.set_content(self.stack)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        self.first = True
        self.reload()
        self.connect("realize", self._on_realize)
        GLib.timeout_add(REFRESH_MS, self._tick)

    def _on_realize(self, *_):
        clock = self.get_frame_clock()

        def after_paint(*_):
            clock.disconnect(hid)
            self.first = False
            GLib.idle_add(lambda: self._apply() and False)
        hid = clock.connect("after-paint", after_paint)

    # ── строки списка
    def _setup_row(self, _f, li):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        day = Gtk.Label(xalign=0)
        day.add_css_class("heading")
        day.add_css_class("hist-day")
        outer.append(day)
        card = Gtk.Box(spacing=6, margin_bottom=6)
        card.add_css_class("card")
        card.add_css_class("hist-entry")
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        when = Gtk.Label(xalign=0)
        when.add_css_class("caption")
        when.add_css_class("dim-label")
        texts.append(when)
        body = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                         selectable=True, hexpand=True)
        body.set_natural_wrap_mode(Gtk.NaturalWrapMode.WORD)
        texts.append(body)
        card.append(texts)
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Копировать",
                          valign=Gtk.Align.START)
        copy.add_css_class("flat")
        copy.connect("clicked", lambda *_: li.get_item() and self._copy(li.get_item().text))
        card.append(copy)
        rm = Gtk.Button(icon_name="edit-delete-symbolic", tooltip_text="Удалить запись",
                        valign=Gtk.Align.START)
        rm.add_css_class("flat")
        rm.connect("clicked", lambda *_: li.get_item() and self._delete(li.get_item()))
        card.append(rm)
        outer.append(card)
        li.set_child(outer)
        li.set_activatable(False)
        li.widgets = (day, when, body)

    def _bind_row(self, _f, li):
        e = li.get_item()
        day, when, body = li.widgets
        day.set_text(e.header)
        day.set_visible(bool(e.header))
        when.set_text(history.time_label(e.t))
        body.set_text(e.text)

    # ── данные
    def reload(self):
        """Перечитать файл и показать разницу."""
        self.sig = history.signature()
        try:
            self.all = history.load()
        except OSError as e:
            self.all = []
            self.toasts.add_toast(Adw.Toast(title=f"Историю не прочитать: {e}"))
        self.sig = history.signature()
        self._apply()

    def _tick(self):
        if history.signature() != self.sig:
            self.reload()
        return True

    def _apply(self):
        found = history.search(self.search.get_text(), self.all)
        rows = history.with_headers(found)
        if self.first:
            rows = rows[:FIRST_ROWS]
        self._update_store(self.shown, rows)
        self.shown = rows
        total = len(self.all)
        self.title.set_subtitle(history.count_label(len(found), total) if total else "")
        self.clear_btn.set_sensitive(bool(total))
        self.stack.set_visible_child_name("list" if found else "nothing" if total else "empty")

    def _update_store(self, cur, rows):
        """Внести в модель только разницу (history.diff_ops) — строки не моргают."""
        for i1, i2, j1, j2 in reversed(history.diff_ops(cur, rows)):
            self.store.splice(i1, i2 - i1, [Entry(*r) for r in rows[j1:j2]])

    # ── действия
    def _copy(self, text):
        def done(reply):
            if reply is None:  # диктовка выключена — кладём в буфер сами
                Gdk.Display.get_default().get_clipboard().set(text)
            self.toasts.add_toast(Adw.Toast(title="Скопировано", timeout=2))
            return False

        def work():
            reply = uc.ask({"cmd": "copy", "text": text})
            GLib.idle_add(done, reply)
        # Wayland-буфер живёт, пока жив владелец, а окно закроют — поэтому через демон.
        threading.Thread(target=work, daemon=True).start()

    def _delete(self, e):
        t, text = e.t, e.text
        try:
            history.delete(t, text)
        except OSError as err:
            self.toasts.add_toast(Adw.Toast(title=f"Не удалось удалить: {err}"))
            return
        self.reload()
        toast = Adw.Toast(title="Запись удалена", button_label="Вернуть", timeout=5)
        toast.connect("button-clicked", lambda *_: (history.append(text, when=t), self.reload()))
        self.toasts.add_toast(toast)

    def _confirm_clear(self, *_):
        n = len(self.all)
        dlg = Adw.AlertDialog(heading="Очистить историю?",
                              body=f"Удалятся все записи ({n}). Вернуть их будет нельзя.")
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("clear", "Очистить")
        dlg.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def on_response(_d, resp):
            if resp != "clear":
                return
            try:
                history.clear()
            except OSError as e:
                self.toasts.add_toast(Adw.Toast(title=f"Не удалось очистить: {e}"))
            self.reload()
        dlg.connect("response", on_response)
        dlg.present(self)


class App(Adw.Application):
    def __init__(self, app_id=APP_ID):
        # Один экземпляр: второй запуск просто поднимает уже открытое окно.
        super().__init__(application_id=app_id)
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = HistoryWindow(self)
        self.win.present()


def main() -> int:
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        sys.exit("[история] нет графической сессии")
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
