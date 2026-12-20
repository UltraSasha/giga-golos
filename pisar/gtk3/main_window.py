"""Главное окно Гига Голоса на GTK3 — запасное, для систем без libadwaita 1.5.

Повторяет pisar/main_window.py (GTK4): показывает состояние и шлёт команды демону
через сокет. Вся логика без виджетов — в pisar/ui_common.py.
Запуск: /usr/bin/python3 -m pisar.launch main  (с PISAR_UI=gtk3 — принудительно).
"""
from __future__ import annotations

import os
import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from pisar import config  # noqa: E402
from pisar import identity  # noqa: E402
from pisar import ui_common as uc  # noqa: E402
from pisar.ui_common import ask, lazy, spawn  # noqa: E402

APP_ID = f"{identity.APP_ID}.Window"
REPO_DIR = uc.REPO_DIR
POLL_MS = 500
TOAST_SEC = 3
RECENT_ROWS = 6     # столько последних диктовок в главном окне; остальное — в окне «История»

# Состояние -> (значок, css-класс цвета, заголовок). Заголовок «idle» дополняется клавишей.
STATES = {
    "idle": ("audio-input-microphone-symbolic", "state-idle", None),
    "listening": ("media-record-symbolic", "state-listening", "Слушаю…"),
    "recognizing": ("content-loading-symbolic", "state-recognizing", "Распознаю…"),
    "thinking": ("applications-science-symbolic", "state-thinking", "Мозг думает…"),
}
STATE_CLASSES = [v[1] for v in STATES.values()] + ["state-off"]

CSS = """
.status-card {
  padding: 20px 16px; border-radius: 8px;
  border: 1px solid @borders; background-color: @theme_base_color;
}
.status-badge {
  min-width: 96px; min-height: 96px; border-radius: 48px;
  background-color: alpha(currentColor, 0.12);
}
.status-title { font-size: 1.4em; font-weight: bold; }
.section-title { font-weight: bold; }
/* цвета состояний: красный — запись, синий — распознавание, фиолетовый — Мозг */
.state-idle .status-badge { color: @theme_selected_bg_color; }
.state-off .status-badge { color: alpha(@theme_fg_color, 0.45); }
.state-listening .status-badge { color: #e01b24; }
.state-recognizing .status-badge { color: #3584e4; }
.state-thinking .status-badge { color: #9141ac; }
@keyframes pulse { from { opacity: 1; } to { opacity: 0.35; } }
.state-listening .status-badge { animation: pulse 0.9s ease-in-out infinite alternate; }
.state-thinking .status-badge, .state-recognizing .status-badge {
  animation: pulse 1.4s ease-in-out infinite alternate;
}
"""


def ask_async(req: dict, callback=None):
    """Запрос в потоке, чтобы окно не подвисало, если демон занят; ответ — в главном потоке."""
    def work():
        reply = ask(req)
        if callback:
            GLib.idle_add(callback, reply)
    threading.Thread(target=work, daemon=True).start()


def css_class(widget, *names):
    ctx = widget.get_style_context()
    for n in names:
        ctx.add_class(n)
    return widget


def row(title, subtitle="", suffix=None, prefix_icon=None, activatable=False):
    """Строка списка: значок, подписи слева, виджет справа. → (ListBoxRow, подпись)."""
    box = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
    if prefix_icon:
        box.pack_start(Gtk.Image.new_from_icon_name(prefix_icon, Gtk.IconSize.BUTTON),
                       False, False, 0)
    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True,
                    valign=Gtk.Align.CENTER)
    t = Gtk.Label(label=title, xalign=0, wrap=True, max_width_chars=30)
    texts.pack_start(t, False, False, 0)
    sub = Gtk.Label(label=subtitle, xalign=0, wrap=True, max_width_chars=30,
                    no_show_all=not subtitle)
    css_class(sub, "dim-label")
    texts.pack_start(sub, False, False, 0)
    box.pack_start(texts, True, True, 0)
    if suffix is not None:
        suffix.set_valign(Gtk.Align.CENTER)
        box.pack_end(suffix, False, False, 0)
    r = Gtk.ListBoxRow(activatable=activatable)
    r.add(box)
    return r, sub


def section(title=None):
    """Заголовок + рамка со списком. → (контейнер, ListBox)."""
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    if title:
        outer.pack_start(css_class(Gtk.Label(label=title, xalign=0), "section-title"),
                         False, False, 0)
    lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    lb.set_header_func(_separator, None)
    frame = Gtk.Frame()
    frame.add(lb)
    outer.pack_start(frame, False, False, 0)
    return outer, lb


def _separator(r, before, _data):
    if before is not None and r.get_header() is None:
        r.set_header(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=identity.APP_NAME)
        self.set_default_size(460, 640)
        self.key_name = uc.hotkey_name()
        self.key_read_at = time.monotonic()
        self.syncing = False       # не слать set в демон, пока сами выставляем виджеты
        self.alive = None          # демон отвечает?
        self.polling = False
        self.history_sig = None
        self.last_text = ""
        self.profiles_sig = None
        self.brain_items = []      # [(brain, profile)] в порядке пунктов комбо
        self.toast_timer = 0
        self._autostart_reverting = False

        css = Gtk.CssProvider()
        try:
            css.load_from_data(CSS.encode())
        except GLib.Error as e:  # старая тема/GTK не поняли часть CSS — окно важнее
            print(f"[окно] CSS: {e}", file=sys.stderr, flush=True)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        header = Gtk.HeaderBar(title=identity.APP_NAME, show_close_button=True)
        self.copy_last_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic",
                                                           Gtk.IconSize.BUTTON)
        self.copy_last_btn.set_tooltip_text("Скопировать последнюю диктовку")
        self.copy_last_btn.set_sensitive(False)
        self.copy_last_btn.connect("clicked", lambda *_: self._copy(self.last_text))
        header.pack_start(self.copy_last_btn)
        self.set_titlebar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.pack_start(self._build_toast(), False, False, 0)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      margin_top=12, margin_bottom=24, margin_start=12, margin_end=12)
        box.pack_start(self._build_status(), False, False, 0)
        box.pack_start(self._build_brain(), False, False, 0)
        box.pack_start(self._build_history(), False, False, 0)
        box.pack_start(self._build_actions(), False, False, 0)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scroll.add(box)
        root.pack_start(scroll, True, True, 0)
        self.add(root)
        self.show_all()

        self._refresh_profiles(config.load())
        self._apply_status(None)
        self._poll()
        GLib.timeout_add(POLL_MS, self._poll)

    # ── сообщения вместо тостов
    def _build_toast(self):
        self.toast_bar = Gtk.InfoBar(message_type=Gtk.MessageType.INFO, show_close_button=True)
        self.toast_label = Gtk.Label(xalign=0, wrap=True)
        self.toast_bar.get_content_area().add(self.toast_label)
        self.toast_bar.connect("response", lambda *_: self.toast_rev.set_reveal_child(False))
        self.toast_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.toast_rev.add(self.toast_bar)
        return self.toast_rev

    def toast(self, text, seconds=TOAST_SEC):
        self.toast_label.set_text(text)
        self.toast_rev.set_reveal_child(True)
        if self.toast_timer:
            GLib.source_remove(self.toast_timer)

        def hide():
            self.toast_timer = 0
            self.toast_rev.set_reveal_child(False)
            return False
        self.toast_timer = GLib.timeout_add_seconds(seconds, hide)

    # ── статус
    def _build_status(self):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        css_class(card, "status-card")
        self.status_card = card
        self.status_icon = Gtk.Image(pixel_size=48, halign=Gtk.Align.CENTER,
                                     valign=Gtk.Align.CENTER, hexpand=True, vexpand=True)
        badge = css_class(Gtk.Box(halign=Gtk.Align.CENTER, margin_bottom=6), "status-badge")
        badge.pack_start(self.status_icon, True, True, 0)
        card.pack_start(badge, False, False, 0)
        self.status_title = css_class(
            Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=30),
            "status-title")
        card.pack_start(self.status_title, False, False, 0)
        self.status_sub = css_class(
            Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=40),
            "dim-label")
        card.pack_start(self.status_sub, False, False, 0)
        self.start_btn = css_class(
            Gtk.Button(label="Запустить", halign=Gtk.Align.CENTER, margin_top=6,
                       no_show_all=True),
            "suggested-action")
        self.start_btn.connect("clicked", self._start_daemon)
        card.pack_start(self.start_btn, False, False, 0)
        return card

    def _set_state_class(self, cls):
        ctx = self.status_card.get_style_context()
        for c in STATE_CLASSES:
            ctx.remove_class(c)
        ctx.add_class(cls)

    def _apply_status(self, st):
        """st=None — демон недоступен."""
        if st is None:
            self.status_icon.set_from_icon_name("microphone-disabled-symbolic",
                                                Gtk.IconSize.DIALOG)
            self._set_state_class("state-off")
            self.status_title.set_text("Диктовка не запущена")
            self.status_sub.set_text("Запустите её, чтобы диктовать голосом")
            self.start_btn.set_visible(True)
            self.brain_group.set_sensitive(False)
            self.copy_last_btn.set_sensitive(False)
            return
        icon, cls, title = STATES.get(st.get("state"), STATES["idle"])
        # Клавишу могли сменить (у нас или в GNOME) — перечитываем раз в 3 с.
        if not title and time.monotonic() - self.key_read_at > 3:
            self.key_name = uc.hotkey_name(uc.hotkey_backend(st))
            self.key_read_at = time.monotonic()
        self.status_icon.set_from_icon_name(icon, Gtk.IconSize.DIALOG)
        self._set_state_class(cls)
        self.status_title.set_text(title or f"Готов — нажмите {self.key_name}")
        self.status_sub.set_text(uc.brain_label(st))
        self.start_btn.set_visible(False)
        self.brain_group.set_sensitive(True)
        self.last_text = st.get("last") or ""
        self.copy_last_btn.set_sensitive(bool(self.last_text))
        self._sync_brain(st)

    def _poll(self):
        if not self.polling:
            self.polling = True
            ask_async({"cmd": "status"}, self._on_status)
        return True

    def _on_status(self, st):
        self.polling = False
        self.alive = st is not None
        self._apply_status(st)
        # Диктовка выключена — история та же, читаем её из файла сами.
        self._update_history(st.get("history") if st is not None else uc.recent_history())
        return False

    def _start_daemon(self, btn):
        btn.set_sensitive(False)

        def work():
            uc.start_daemon()
            GLib.idle_add(btn.set_sensitive, True)
        threading.Thread(target=work, daemon=True).start()

    # ── Мозг
    def _build_brain(self):
        outer, lb = section("Мозг")
        self.brain_group = outer
        self.src = Gtk.ComboBoxText()
        self.src.connect("changed", self._on_source)
        lb.add(row("Источник", "Чем править надиктованный текст", self.src)[0])
        self.every = Gtk.Switch()
        self.every.connect("notify::active",
                           lambda w, _: self._set("brain_every_take", w.get_active()))
        lb.add(row("Править каждую диктовку", suffix=self.every)[0])
        self.sel = Gtk.Switch()
        self.sel.connect("notify::active",
                         lambda w, _: self._set("brain_on_selection", w.get_active()))
        lb.add(row("Команды над выделенным текстом",
                   "Выделили текст и сказали, что с ним сделать", self.sel)[0])
        b = Gtk.Button(label="Настройки")
        b.connect("clicked", self._open_settings)
        self.hint, _ = row("Добавьте сервер в настройках",
                           "Пока нет ни сервера, ни локальной модели, править нечем", b)
        self.hint.set_no_show_all(True)
        self.hint.get_child().show_all()
        lb.add(self.hint)
        return outer

    def _refresh_profiles(self, cfg):
        """Пересобрать список источников, только если поменялись профили."""
        names = tuple(cfg.get("profiles", {}))
        has_local = uc.has_local_brain()
        sig = (names, has_local)
        if sig == self.profiles_sig:
            return
        self.profiles_sig = sig
        self.syncing = True
        self.brain_items, labels = uc.brain_items(cfg, has_local)
        self.src.remove_all()
        for label in labels:
            self.src.append_text(label)
        self.src.set_active(uc.brain_index(self.brain_items, cfg))
        self.hint.set_visible(not names and not has_local)
        self.syncing = False

    def _sync_brain(self, st):
        self._refresh_profiles(config.load())
        self.syncing = True
        idx = uc.brain_index(self.brain_items, st)
        if self.src.get_active() != idx:
            self.src.set_active(idx)
        for sw, key in ((self.every, "every_take"), (self.sel, "on_selection")):
            if sw.get_active() != bool(st.get(key)):
                sw.set_active(bool(st.get(key)))
        self.syncing = False

    def _on_source(self, *_):
        i = self.src.get_active()
        if self.syncing or not 0 <= i < len(self.brain_items):
            return
        item = self.brain_items[i]
        threading.Thread(target=uc.select_brain, args=(item,), daemon=True).start()

    def _set(self, key, value):
        if not self.syncing:
            ask_async({"cmd": "set", "key": key, "value": value})

    # ── история
    def _build_history(self):
        outer, self.hist_list = section("История")
        ph = css_class(Gtk.Label(label="Здесь появятся последние диктовки", xalign=0,
                                 margin_top=12, margin_bottom=12, margin_start=12),
                       "dim-label")
        ph.show()
        self.hist_list.set_placeholder(ph)
        # «Вся история» — отдельным списком под последними диктовками.
        _o, lb = section()
        r, _ = row("Вся история", "Все диктовки, поиск по ним",
                   prefix_icon="document-open-recent-symbolic", activatable=True,
                   suffix=Gtk.Image.new_from_icon_name("go-next-symbolic", Gtk.IconSize.BUTTON))
        lb.add(r)
        lb.connect("row-activated", self._open_history)
        outer.pack_start(_o, False, False, 0)
        return outer

    def _open_history(self, *_):
        if not spawn(uc.history_cmd(), cwd=REPO_DIR):
            self.toast("Не удалось открыть историю")

    def _update_history(self, history):
        history = history if isinstance(history, list) else []
        sig = tuple((h.get("time"), h.get("text")) for h in history
                    if isinstance(h, dict))[:RECENT_ROWS]
        if sig == self.history_sig:  # без изменений не трогаем строки — иначе они моргают
            return
        self.history_sig = sig
        for r in self.hist_list.get_children():
            self.hist_list.remove(r)
        for t, text in sig:
            text = text or ""
            btn = css_class(Gtk.Button.new_from_icon_name("edit-copy-symbolic",
                                                          Gtk.IconSize.BUTTON), "flat")
            btn.set_tooltip_text("Скопировать")
            btn.connect("clicked", lambda _b, tx=text: self._copy(tx))
            # В превью — одной строкой: переносы строк съели бы место у других записей.
            r, _ = row(" ".join(text.split()), t or "", btn)
            label = r.get_child().get_children()[0].get_children()[0]
            label.set_lines(2)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            r.set_tooltip_text(text)
            self.hist_list.add(r)
        self.hist_list.show_all()

    def _copy(self, text):
        if not text:
            return

        def done(reply):
            if reply is None:  # демон не отвечает — кладём в буфер сами
                Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
            self.toast("Скопировано", 2)
            return False
        # Wayland-буфер живёт, пока жив владелец, а окно может закрыться — поэтому через демон.
        ask_async({"cmd": "copy", "text": text}, done)

    # ── нижние действия
    def _build_actions(self):
        outer, lb = section()
        go = "go-next-symbolic"
        r, _ = row("Настройки", prefix_icon="emblem-system-symbolic", activatable=True,
                   suffix=Gtk.Image.new_from_icon_name(go, Gtk.IconSize.BUTTON))
        lb.add(r)
        r, _ = row("Сменить клавишу", uc.key_row_subtitle(uc.hotkey_backend(uc.ask({"cmd": "status"}, 0.5))),
                   prefix_icon="input-keyboard-symbolic", activatable=True,
                   suffix=Gtk.Image.new_from_icon_name(go, Gtk.IconSize.BUTTON))
        lb.add(r)
        actions = {0: self._open_settings, 1: self._rebind}
        lb.connect("row-activated", lambda _lb, r: r.get_index() in actions
                   and actions[r.get_index()]())

        # Автозапуск — модуль может не загрузиться; тогда строку просто прячем.
        self.autostart = lazy("autostart")
        if self.autostart:
            try:
                sw = Gtk.Switch(active=bool(self.autostart.enabled()))
                sw.connect("notify::active", self._on_autostart)
                lb.add(row("Запускать при входе", suffix=sw)[0])
            except Exception as e:  # noqa: BLE001
                print(f"[окно] автозапуск недоступен: {e}", file=sys.stderr, flush=True)

        quit_btn = css_class(Gtk.Button(label="Выключить диктовку", halign=Gtk.Align.CENTER),
                             "destructive-action")
        quit_btn.connect("clicked", self._confirm_quit)
        outer.set_spacing(12)
        outer.pack_start(quit_btn, False, False, 0)
        return outer

    def _open_settings(self, *_):
        if not spawn(uc.settings_cmd(), cwd=REPO_DIR):
            self.toast("Не удалось открыть настройки")

    def _rebind(self, *_):
        status = ask({"cmd": "status"})
        if uc.rebind_in_app(status):
            from pisar.gtk3.keydialog import KeyDialog

            def save(values):
                _ok, msg = uc.save_hotkeys(values)
                self.key_read_at = 0  # перечитать название клавиши при следующем опросе
                self.toast(msg, 6)
            KeyDialog(self, save, uc.hotkey_backend(status)).present()
            return
        # Другие окружения: системное окно портала, если оно там есть.
        reply = ask({"cmd": "rebind"})
        if reply and reply.get("ok"):
            return
        if not spawn(uc.rebind_fallback(), cwd=REPO_DIR):
            self.toast("Не получилось открыть выбор клавиши")

    def _on_autostart(self, sw, _p):
        if self._autostart_reverting:
            return
        try:
            self.autostart.set_enabled(sw.get_active())
        except Exception as e:  # noqa: BLE001
            self.toast(f"Не получилось: {e}", 6)
            # Переключатель показывает правду, а не желание.
            self._autostart_reverting = True
            sw.set_active(not sw.get_active())
            self._autostart_reverting = False

    def _confirm_quit(self, *_):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.NONE, text="Выключить диктовку?")
        dlg.format_secondary_text("Горячая клавиша перестанет работать, пока вы не запустите "
                                  "диктовку снова.")
        dlg.add_button("Отмена", Gtk.ResponseType.CANCEL)
        css_class(dlg.add_button("Выключить", Gtk.ResponseType.OK), "destructive-action")
        dlg.set_default_response(Gtk.ResponseType.CANCEL)

        def on_response(d, resp):
            d.destroy()
            if resp == Gtk.ResponseType.OK:
                ask_async({"cmd": "quit"})
        dlg.connect("response", on_response)
        dlg.present()


class App(Gtk.Application):
    def __init__(self, app_id=APP_ID):
        # Один экземпляр: второй запуск просто поднимает уже открытое окно.
        super().__init__(application_id=app_id)
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = MainWindow(self)
        self.win.present()


def main() -> int:
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        sys.exit("[окно] нет графической сессии")
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
