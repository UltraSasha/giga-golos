"""Главное окно Гига Голоса (GTK4 + libadwaita), отдельный процесс.

Запуск: /usr/bin/python3 -m pisar.main_window  (из папки установки).
Окно только показывает состояние и шлёт команды демону через Unix-сокет
config.SOCKET_PATH (одна JSON-строка запроса — одна строка ответа, соединение
на каждый запрос). Демон — отдельный процесс, поэтому закрытие окна диктовку
не останавливает.
"""
import os
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from pisar import config  # noqa: E402
from pisar import identity  # noqa: E402
from pisar import ui_common as uc  # noqa: E402
from pisar.ui_common import ask, lazy, spawn  # noqa: E402

APP_ID = f"{identity.APP_ID}.Window"
DAEMON_ID = uc.DAEMON_ID
REPO_DIR = uc.REPO_DIR
POLL_MS = 500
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
.status-card { padding: 20px 16px; }
.status-badge {
  min-width: 96px; min-height: 96px; border-radius: 999px;
  background-color: alpha(currentColor, 0.12);
}
/* цвета состояний: красный — запись, синий — распознавание, фиолетовый — Мозг */
.state-idle .status-badge { color: @accent_color; }
.state-off .status-badge { color: alpha(@window_fg_color, 0.45); }
.state-listening .status-badge { color: #e01b24; }
.state-recognizing .status-badge { color: #3584e4; }
.state-thinking .status-badge { color: #9141ac; }
/* GTK4 умеет @keyframes, пульсируем только прозрачностью — дёшево */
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


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=identity.APP_NAME,
                         default_width=460, default_height=640)
        self.key_name = uc.hotkey_name()
        self.key_read_at = time.monotonic()
        self.syncing = False       # не слать set в демон, пока сами выставляем виджеты
        self.alive = None          # демон отвечает?
        self.polling = False
        self.history_sig = None
        self.history_rows = []
        self.last_text = ""
        self.profiles_sig = None
        self.brain_items = []      # [(brain, profile)] в порядке строк комбо
        self.hist_empty = None

        css = Gtk.CssProvider()
        css.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        view.add_top_bar(header)
        self.copy_last_btn = Gtk.Button(icon_name="edit-copy-symbolic",
                                        tooltip_text="Скопировать последнюю диктовку",
                                        sensitive=False)
        self.copy_last_btn.connect("clicked", lambda *_: self._copy(self.last_text))
        header.pack_start(self.copy_last_btn)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      margin_top=12, margin_bottom=24, margin_start=12, margin_end=12)
        box.append(self._build_status())
        box.append(self._build_brain())
        box.append(self._build_history())
        box.append(self._build_actions())
        clamp = Adw.Clamp(maximum_size=520, child=box)
        view.set_content(Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp))
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        self._refresh_profiles(config.load())
        self._apply_status(None)
        self._poll()
        GLib.timeout_add(POLL_MS, self._poll)

    # ── статус
    def _build_status(self):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                       halign=Gtk.Align.FILL)
        card.add_css_class("card")
        card.add_css_class("status-card")
        self.status_card = card
        self.status_icon = Gtk.Image(pixel_size=48, halign=Gtk.Align.CENTER,
                                     valign=Gtk.Align.CENTER)
        badge = Gtk.Box(halign=Gtk.Align.CENTER, margin_bottom=6)
        badge.add_css_class("status-badge")
        badge.append(self.status_icon)
        self.status_icon.set_hexpand(True)
        card.append(badge)
        self.status_title = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.status_title.add_css_class("title-2")
        card.append(self.status_title)
        self.status_sub = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.status_sub.add_css_class("dim-label")
        card.append(self.status_sub)
        self.start_btn = Gtk.Button(label="Запустить", halign=Gtk.Align.CENTER, margin_top=6)
        self.start_btn.add_css_class("suggested-action")
        self.start_btn.add_css_class("pill")
        self.start_btn.connect("clicked", self._start_daemon)
        card.append(self.start_btn)
        return card

    def _set_state_class(self, cls):
        for c in STATE_CLASSES:
            self.status_card.remove_css_class(c)
        self.status_card.add_css_class(cls)

    def _apply_status(self, st):
        """st=None — демон недоступен."""
        if st is None:
            self.status_icon.set_from_icon_name("microphone-disabled-symbolic")
            self._set_state_class("state-off")
            self.status_title.set_text("Диктовка не запущена")
            self.status_sub.set_text("Запустите её, чтобы диктовать голосом")
            self.start_btn.set_visible(True)
            self.start_btn.set_sensitive(True)
            self.brain_group.set_sensitive(False)
            self.copy_last_btn.set_sensitive(False)
            return
        icon, cls, title = STATES.get(st.get("state"), STATES["idle"])
        # Клавишу могли сменить (у нас или в GNOME) — перечитываем раз в 3 с.
        if not title and time.monotonic() - self.key_read_at > 3:
            self.key_name = uc.hotkey_name(uc.hotkey_backend(st))
            self.key_read_at = time.monotonic()
        self.status_icon.set_from_icon_name(icon)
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
        g = Adw.PreferencesGroup(title="Мозг")
        self.brain_group = g
        self.src = Adw.ComboRow(title="Источник",
                                subtitle="Чем править надиктованный текст")
        self.src.connect("notify::selected", self._on_source)
        g.add(self.src)
        self.every = Adw.SwitchRow(title="Править каждую диктовку")
        self.every.connect("notify::active", lambda w, _: self._set("brain_every_take", w.get_active()))
        g.add(self.every)
        self.sel = Adw.SwitchRow(title="Команды над выделенным текстом",
                                 subtitle="Выделили текст и сказали, что с ним сделать")
        self.sel.connect("notify::active", lambda w, _: self._set("brain_on_selection", w.get_active()))
        g.add(self.sel)
        self.hint = Adw.ActionRow(title="Добавьте сервер в настройках",
                                  subtitle="Пока нет ни сервера, ни локальной модели, править нечем")
        b = Gtk.Button(label="Настройки", valign=Gtk.Align.CENTER)
        b.connect("clicked", self._open_settings)
        self.hint.add_suffix(b)
        g.add(self.hint)
        return g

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
        self.src.set_model(Gtk.StringList.new(labels))
        self.hint.set_visible(not names and not has_local)
        self.syncing = False

    def _sync_brain(self, st):
        self._refresh_profiles(config.load())
        self.syncing = True
        idx = uc.brain_index(self.brain_items, st)
        if self.src.get_selected() != idx:
            self.src.set_selected(idx)
        for row, key in ((self.every, "every_take"), (self.sel, "on_selection")):
            if row.get_active() != bool(st.get(key)):
                row.set_active(bool(st.get(key)))
        self.syncing = False

    def _on_source(self, *_):
        i = self.src.get_selected()
        if self.syncing or i >= len(self.brain_items):
            return
        item = self.brain_items[i]
        threading.Thread(target=uc.select_brain, args=(item,), daemon=True).start()

    def _set(self, key, value):
        if not self.syncing:
            ask_async({"cmd": "set", "key": key, "value": value})

    # ── история
    def _build_history(self):
        g = Adw.PreferencesGroup(title="История")
        self.hist_group = g
        self.hist_all = Adw.ActionRow(title="Вся история", activatable=True,
                                      subtitle="Все диктовки, поиск по ним")
        self.hist_all.add_prefix(Gtk.Image.new_from_icon_name("document-open-recent-symbolic"))
        self.hist_all.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        self.hist_all.connect("activated", self._open_history)
        g.add(self.hist_all)
        return g

    def _open_history(self, *_):
        if not spawn(uc.history_cmd(), cwd=REPO_DIR):
            self.toasts.add_toast(Adw.Toast(title="Не удалось открыть историю"))

    def _update_history(self, history):
        history = history if isinstance(history, list) else []
        sig = tuple((h.get("time"), h.get("text")) for h in history
                    if isinstance(h, dict))[:RECENT_ROWS]
        if sig == self.history_sig:  # без изменений не трогаем строки — иначе они моргают
            return
        self.history_sig = sig
        for r in self.history_rows:
            self.hist_group.remove(r)
        self.history_rows = []
        # «Вся история» — всегда последней строкой: убираем и добавляем снова.
        self.hist_group.remove(self.hist_all)
        if not sig:
            row = Adw.ActionRow(title="Здесь появятся последние диктовки", activatable=False)
            row.add_css_class("dim-label")
            self.hist_group.add(row)
            self.history_rows.append(row)
            self.hist_group.add(self.hist_all)
            return
        for t, text in sig:
            text = text or ""
            # В превью — одной строкой: переносы строк съели бы место у других записей.
            preview = " ".join(text.split())
            row = Adw.ActionRow(title=GLib.markup_escape_text(preview), subtitle=t or "",
                                title_lines=2, subtitle_lines=1, tooltip_text=text)
            row.set_use_markup(True)
            # заголовок крупнее времени: время — мелкая подпись
            btn = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER,
                             tooltip_text="Скопировать")
            btn.add_css_class("flat")
            btn.connect("clicked", lambda _b, tx=text: self._copy(tx))
            row.add_suffix(btn)
            self.hist_group.add(row)
            self.history_rows.append(row)
        self.hist_group.add(self.hist_all)

    def _copy(self, text):
        if not text:
            return

        def done(reply):
            if reply is None:  # демон не отвечает — кладём в буфер сами
                Gdk.Display.get_default().get_clipboard().set(text)
            self.toasts.add_toast(Adw.Toast(title="Скопировано", timeout=2))
            return False
        # Wayland-буфер живёт, пока жив владелец, а окно может закрыться — поэтому через демон.
        ask_async({"cmd": "copy", "text": text}, done)

    # ── нижние действия
    def _build_actions(self):
        g = Adw.PreferencesGroup()
        r = Adw.ActionRow(title="Настройки", activatable=True)
        r.add_prefix(Gtk.Image.new_from_icon_name("emblem-system-symbolic"))
        r.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        r.connect("activated", self._open_settings)
        g.add(r)

        r = Adw.ActionRow(title="Сменить клавишу", activatable=True,
                          subtitle=uc.key_row_subtitle(uc.hotkey_backend(ask({"cmd": "status"}, 0.5))))
        r.add_prefix(Gtk.Image.new_from_icon_name("input-keyboard-symbolic"))
        r.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        r.connect("activated", self._rebind)
        g.add(r)

        # Автозапуск — модуль может не загрузиться; тогда строку просто прячем.
        self.autostart = lazy("autostart")
        if self.autostart:
            try:
                state = bool(self.autostart.enabled())
                row = Adw.SwitchRow(title="Запускать при входе", active=state)
                row.connect("notify::active", self._on_autostart)
                g.add(row)
            except Exception as e:  # noqa: BLE001
                print(f"[окно] автозапуск недоступен: {e}", file=sys.stderr, flush=True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(g)
        quit_btn = Gtk.Button(label="Выключить диктовку", halign=Gtk.Align.CENTER)
        quit_btn.add_css_class("pill")
        quit_btn.add_css_class("destructive-action")
        quit_btn.connect("clicked", self._confirm_quit)
        box.append(quit_btn)
        return box

    def _open_settings(self, *_):
        if not spawn(uc.settings_cmd(), cwd=REPO_DIR):
            self.toasts.add_toast(Adw.Toast(title="Не удалось открыть настройки"))

    def _rebind(self, *_):
        status = ask({"cmd": "status"})
        if uc.rebind_in_app(status):
            from pisar import keycapture

            def save(values):
                ok, msg = uc.save_hotkeys(values)
                self.toasts.add_toast(Adw.Toast(title=msg, timeout=6))
            keycapture.KeyDialog(save, uc.hotkey_backend(status)).present(self)
            return
        # Другие окружения: системное окно портала, если оно там есть.
        reply = ask({"cmd": "rebind"})
        if reply and reply.get("ok"):
            return
        if not spawn(uc.rebind_fallback(), cwd=REPO_DIR):
            self.toasts.add_toast(Adw.Toast(title="Не получилось открыть выбор клавиши"))

    def _on_autostart(self, row, _p):
        if getattr(self, "_autostart_reverting", False):
            return
        try:
            self.autostart.set_enabled(row.get_active())
        except Exception as e:  # noqa: BLE001
            self.toasts.add_toast(Adw.Toast(title=f"Не получилось: {e}", timeout=6))
            # Переключатель показывает правду, а не желание.
            self._autostart_reverting = True
            row.set_active(not row.get_active())
            self._autostart_reverting = False

    def _confirm_quit(self, *_):
        dlg = Adw.AlertDialog(heading="Выключить диктовку?",
                              body="Горячая клавиша перестанет работать, пока вы не запустите "
                                   "диктовку снова.")
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("quit", "Выключить")
        dlg.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, resp: resp == "quit" and ask_async({"cmd": "quit"}))
        dlg.present(self)


class App(Adw.Application):
    def __init__(self):
        # Один экземпляр: второй запуск просто поднимает уже открытое окно.
        super().__init__(application_id=APP_ID)
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = MainWindow(self)
        self.win.present()


def main():
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        sys.exit("[окно] нет графической сессии")
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
