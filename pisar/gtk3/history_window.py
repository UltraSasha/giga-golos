"""Окно «История» на GTK3 — запасное, для систем без libadwaita 1.5.

Повторяет pisar/history_window.py (GTK4): все диктовки из файла истории
(pisar/history.py), новые сверху, по дням, с поиском. Список — Gtk.ListBox
с порционной догрузкой: сначала одна порция строк, следующие — по мере
прокрутки, поэтому окно открывается быстро и на 5000 записях.
Запуск: /usr/bin/python3 -m pisar.launch history  (с PISAR_UI=gtk3 — принудительно).
"""
from __future__ import annotations

import os
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from pisar import history  # noqa: E402
from pisar import identity  # noqa: E402
from pisar import ui_common as uc  # noqa: E402

APP_ID = f"{identity.APP_ID}.History"
REFRESH_MS = 2000
BATCH = 60          # строк за одну порцию
TOAST_SEC = 4

CSS = """
.hist-day { font-weight: bold; padding: 14px 12px 6px 12px; background-color: @theme_bg_color; }
.hist-time { font-size: 0.85em; }
"""


def css_class(widget, *names):
    ctx = widget.get_style_context()
    for n in names:
        ctx.add_class(n)
    return widget


class HistoryWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=f"{identity.APP_NAME}: история")
        self.set_default_size(640, 720)
        self.all = []          # все записи, новые первыми
        self.found = []        # [(время, текст)] после поиска
        self.rows = []         # строки списка — для found[:len(rows)]
        self.sig = None
        self.toast_timer = 0
        self.toast_action = None

        css = Gtk.CssProvider()
        try:
            css.load_from_data(CSS.encode())
        except GLib.Error as e:  # старая тема не поняла CSS — окно важнее
            print(f"[история] CSS: {e}", file=sys.stderr, flush=True)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.header = Gtk.HeaderBar(title="История", show_close_button=True)
        self.clear_btn = Gtk.Button(label="Очистить…", tooltip_text="Очистить историю")
        self.clear_btn.connect("clicked", self._confirm_clear)
        self.header.pack_end(self.clear_btn)
        self.set_titlebar(self.header)
        self.header.show_all()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.pack_start(self._build_toast(), False, False, 0)
        self.search = Gtk.SearchEntry(placeholder_text="Поиск по истории",
                                      margin_top=6, margin_bottom=6, margin_start=12,
                                      margin_end=12)
        self.search.connect("search-changed", lambda *_: self._apply(reset=True))
        root.pack_start(self.search, False, False, 0)
        # Печатать можно сразу, не щёлкая в поле поиска.
        self.connect("key-press-event", lambda _w, ev: not isinstance(self.get_focus(), Gtk.Entry)
                     and self.search.handle_event(ev))

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.set_header_func(self._header, None)
        self.placeholder = css_class(Gtk.Label(margin_top=48, margin_bottom=48, justify=Gtk.Justification.CENTER),
                                     "dim-label")
        self.placeholder.show()
        self.list.set_placeholder(self.placeholder)
        frame = Gtk.Frame(valign=Gtk.Align.START, margin_start=12, margin_end=12,
                          margin_bottom=12)
        frame.add(self.list)
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.scroll.add(frame)
        self.scroll.get_vadjustment().connect("value-changed", self._maybe_more)
        root.pack_start(self.scroll, True, True, 0)
        self.add(root)
        root.show_all()
        self.toast_rev.set_reveal_child(False)

        self.reload()
        GLib.timeout_add(REFRESH_MS, self._tick)

    # ── сообщения вместо тостов
    def _build_toast(self):
        self.toast_bar = Gtk.InfoBar(message_type=Gtk.MessageType.INFO, show_close_button=True)
        self.toast_label = Gtk.Label(xalign=0, wrap=True)
        self.toast_bar.get_content_area().add(self.toast_label)
        self.toast_btn = self.toast_bar.add_button("Вернуть", 1)
        self.toast_bar.connect("response", self._on_toast_response)
        self.toast_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.toast_rev.add(self.toast_bar)
        return self.toast_rev

    def toast(self, text, action=None, seconds=TOAST_SEC):
        """action — функция для кнопки «Вернуть» или None."""
        self.toast_label.set_text(text)
        self.toast_action = action
        self.toast_btn.set_visible(action is not None)
        self.toast_rev.set_reveal_child(True)
        if self.toast_timer:
            GLib.source_remove(self.toast_timer)

        def hide():
            self.toast_timer = 0
            self.toast_rev.set_reveal_child(False)
            return False
        self.toast_timer = GLib.timeout_add_seconds(seconds, hide)

    def _on_toast_response(self, _bar, resp):
        self.toast_rev.set_reveal_child(False)
        if resp == 1 and self.toast_action:
            action, self.toast_action = self.toast_action, None
            action()

    # ── строки
    def _make_row(self, t, text):
        box = Gtk.Box(spacing=6, margin_top=8, margin_bottom=8, margin_start=12, margin_end=6)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        when = css_class(Gtk.Label(label=history.time_label(t), xalign=0), "dim-label", "hist-time")
        texts.pack_start(when, False, False, 0)
        # max_width_chars задаёт только желаемую ширину; уже окна строка переносится.
        body = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True,
                         wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=70)
        texts.pack_start(body, False, False, 0)
        box.pack_start(texts, True, True, 0)
        # pack_end кладёт справа налево: «Удалить» крайняя справа, левее — «Копировать».
        for icon, tip, cb in (("edit-delete-symbolic", "Удалить запись", self._delete),
                              ("edit-copy-symbolic", "Копировать", self._copy)):
            b = css_class(Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.BUTTON), "flat")
            b.set_tooltip_text(tip)
            b.set_valign(Gtk.Align.START)
            b.connect("clicked", lambda _b, f=cb: f(t, text))
            box.pack_end(b, False, False, 0)
        row = Gtk.ListBoxRow(activatable=False)
        row.add(box)
        row.key = (t, text)
        row.day = history.day_label(t)
        row.show_all()
        return row

    def _header(self, row, before, _data):
        if before is None or before.day != row.day:
            cur = row.get_header()
            if isinstance(cur, Gtk.Label) and cur.get_text() == row.day:
                return
            label = css_class(Gtk.Label(label=row.day, xalign=0), "hist-day")
            label.show()
            row.set_header(label)
        elif not isinstance(row.get_header(), Gtk.Separator):
            sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            sep.show()
            row.set_header(sep)

    # ── данные
    def reload(self):
        """Перечитать файл и показать разницу."""
        try:
            self.all = history.load()
        except OSError as e:
            self.all = []
            self.toast(f"Историю не прочитать: {e}")
        self.sig = history.signature()
        self._apply()

    def _tick(self):
        if history.signature() != self.sig:
            self.reload()
        return True

    def _apply(self, reset=False):
        """reset — новый поиск: снова одна порция и наверх."""
        found = [(e["t"], e["text"]) for e in history.search(self.search.get_text(), self.all)]
        self.found = found
        if reset:
            self.scroll.get_vadjustment().set_value(0)
        want = found[:BATCH if reset else max(BATCH, len(self.rows))]
        cur = [r.key for r in self.rows]
        for i1, i2, j1, j2 in reversed(history.diff_ops(cur, want)):
            for r in self.rows[i1:i2]:
                self.list.remove(r)
            new = [self._make_row(*k) for k in want[j1:j2]]
            for n, r in enumerate(new):
                self.list.insert(r, i1 + n)
            self.rows[i1:i2] = new
        total = len(self.all)
        self.header.set_subtitle(history.count_label(len(found), total) if total else None)
        self.clear_btn.set_sensitive(bool(total))
        self.placeholder.set_markup(
            "<b>Ничего не найдено</b>\nПопробуйте другие слова" if total else
            "<b>Диктовок пока нет</b>\nВсё, что вы надиктуете, появится здесь")

    def _maybe_more(self, adj):
        """Догрузить порцию, когда до конца списка осталось меньше двух экранов."""
        if len(self.rows) >= len(self.found):
            return
        if adj.get_value() + adj.get_page_size() * 3 < adj.get_upper():
            return
        start = len(self.rows)
        for k in self.found[start:start + BATCH]:
            r = self._make_row(*k)
            self.list.add(r)
            self.rows.append(r)

    # ── действия
    def _copy(self, _t, text):
        def done(reply):
            if reply is None:  # диктовка выключена — кладём в буфер сами
                Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
            self.toast("Скопировано", seconds=2)
            return False

        def work():
            reply = uc.ask({"cmd": "copy", "text": text})
            GLib.idle_add(done, reply)
        # Wayland-буфер живёт, пока жив владелец, а окно закроют — поэтому через демон.
        threading.Thread(target=work, daemon=True).start()

    def _delete(self, t, text):
        try:
            history.delete(t, text)
        except OSError as e:
            self.toast(f"Не удалось удалить: {e}")
            return
        self.reload()

        def undo():
            history.append(text, when=t)
            self.reload()
        self.toast("Запись удалена", action=undo)

    def _confirm_clear(self, *_):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.NONE, text="Очистить историю?")
        dlg.format_secondary_text(f"Удалятся все записи ({len(self.all)}). Вернуть их будет нельзя.")
        dlg.add_button("Отмена", Gtk.ResponseType.CANCEL)
        css_class(dlg.add_button("Очистить", Gtk.ResponseType.OK), "destructive-action")
        dlg.set_default_response(Gtk.ResponseType.CANCEL)

        def on_response(d, resp):
            d.destroy()
            if resp != Gtk.ResponseType.OK:
                return
            try:
                history.clear()
            except OSError as e:
                self.toast(f"Не удалось очистить: {e}")
            self.reload()
        dlg.connect("response", on_response)
        dlg.present()


class App(Gtk.Application):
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
