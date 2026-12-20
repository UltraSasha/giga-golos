"""Окно настроек Гига Голоса на GTK3 — запасное, для систем со старой libadwaita
(Ubuntu 22.04). Те же настройки и те же файлы, что у pisar/settings_app.py.

Запуск: /usr/bin/python3 -m pisar.launch settings  (выбирает оформление сам).
Все изменения пишутся сами, с задержкой ~0,5 с, затем демону уходит reload.
Логика без виджетов — в pisar/ui_common.py, здесь только виджеты GTK3.
"""
from __future__ import annotations

import os
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from pisar import config  # noqa: E402
from pisar import identity  # noqa: E402
from pisar import ui_common as uc  # noqa: E402
from pisar.ui_common import lazy, notify_daemon  # noqa: E402

APP_ID = f"{identity.APP_ID}.Settings"
MESSAGE_SECONDS = 5

# Колонки словаря в ListStore.
D_KEY, D_VALUE, D_CTX = 0, 1, 2

CSS = b"""
.pisar-section { font-weight: bold; }
.pisar-error { color: #c01c28; }
.pisar-warning { color: #9c6e03; }
"""


# ── виджеты-помощники

def label(text="", dim=False, wrap=True, css=None, **kw):
    lb = Gtk.Label(label=text, xalign=0, wrap=wrap, **kw)
    if wrap:
        lb.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if dim:
        lb.get_style_context().add_class("dim-label")
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_scale_new(0.9))
        lb.set_attributes(attrs)
    if css:
        lb.get_style_context().add_class(css)
    return lb


def textview(min_h=90, mono=False):
    tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, monospace=mono,
                      top_margin=8, bottom_margin=8, left_margin=10, right_margin=10)
    sw = Gtk.ScrolledWindow(min_content_height=min_h, shadow_type=Gtk.ShadowType.IN)
    sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sw.add(tv)
    return tv, sw


def tv_text(tv):
    b = tv.get_buffer()
    return b.get_text(b.get_start_iter(), b.get_end_iter(), False)


def _separators(row, before):
    if before and not row.get_header():
        row.set_header(Gtk.Separator())


class Page:
    """Вкладка: прокручиваемая колонка секций «заголовок + рамка со списком строк»."""

    def __init__(self):
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                           margin_top=12, margin_bottom=24, margin_start=24, margin_end=24)
        self.widget = Gtk.ScrolledWindow()
        self.widget.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.widget.add(self.box)

    def title(self, text, desc=""):
        self.box.pack_start(label(text, wrap=False, css="pisar-section", margin_top=12),
                            False, False, 0)
        if desc:
            self.box.pack_start(label(desc, dim=True), False, False, 0)

    def section(self, text="", desc=""):
        """→ (рамка, список строк)."""
        if text:
            self.title(text, desc)
        lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lb.set_header_func(_separators)
        frame = Gtk.Frame()
        frame.add(lb)
        self.box.pack_start(frame, False, False, 0)
        return frame, lb

    def add(self, widget):
        self.box.pack_start(widget, False, False, 0)
        return widget


def row(lb, title, sub="", widget=None, expand=False):
    """Строка: подпись и мелкое пояснение слева, виджет справа. → (строка, подпись-пояснение)."""
    h = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
    v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER,
                hexpand=not expand)
    if expand:   # поля ввода во всю ширину — начинаются на одной линии
        v.set_size_request(170, -1)
    v.pack_start(label(title), False, False, 0)
    sub_lb = label(sub, dim=True)
    sub_lb.set_no_show_all(not sub)
    v.pack_start(sub_lb, False, False, 0)
    h.pack_start(v, not expand, True, 0)
    if widget is not None:
        widget.set_valign(Gtk.Align.CENTER)
        if expand:
            widget.set_hexpand(True)
        h.pack_end(widget, expand, True, 0)
    r = Gtk.ListBoxRow(activatable=False)
    r.add(h)
    lb.add(r)
    return r, sub_lb


def warning_bar(text):
    """Предупреждение внутри секции (вместо Adw.Banner); показывается set_visible."""
    bar = Gtk.InfoBar(message_type=Gtk.MessageType.WARNING)
    bar.get_content_area().add(label(text))
    bar.set_no_show_all(True)
    bar.get_content_area().show_all()
    return bar


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=f"{identity.APP_NAME}: настройки")
        self.set_default_size(760, 720)
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(self.get_screen(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        # Сохраняются только отличия от прочитанного: см. ui_common.Settings.
        self.st = uc.Settings()
        self.cfg = self.st.cfg
        self.save_id = 0
        self.msg_id = 0
        self.dict_dirty = False
        self.loading = False
        self.llm = lazy("llm")
        self.lb = lazy("local_brain")
        self.autostart = lazy("autostart")

        hb = Gtk.HeaderBar(show_close_button=True, title=f"{identity.APP_NAME}: настройки")
        self.set_titlebar(hb)
        hb.show_all()
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)
        switcher = Gtk.StackSwitcher(stack=self.stack, halign=Gtk.Align.CENTER,
                                     margin_top=8, margin_bottom=4)

        # Сообщения вместо тостов: полоса сверху, прячется сама.
        self.info = Gtk.InfoBar(show_close_button=True, revealed=False)
        self.info_lbl = label()
        self.info.get_content_area().add(self.info_lbl)
        self.info.connect("response", lambda *_: self._hide_message())

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.pack_start(self.info, False, False, 0)
        outer.pack_start(switcher, False, False, 0)
        outer.pack_start(self.stack, True, True, 0)
        self.add(outer)

        self._page_dictation()
        self._page_brain()
        self._page_local()
        self._page_dictionary()
        self._page_autostart()
        self.connect("delete-event", self._on_close)
        self.connect("notify::is-active", self._on_active)
        outer.show_all()
        self._refresh_profiles()
        self._lb_refresh()

    # ── сохранение
    def changed(self, dictionary=False):
        self.dict_dirty = self.dict_dirty or dictionary
        if self.save_id:
            GLib.source_remove(self.save_id)
        self.save_id = GLib.timeout_add(500, self._flush)

    def _flush(self):
        self.save_id = 0
        try:
            self.st.flush(self._dict_pairs() if self.dict_dirty else None)
            self.dict_dirty = False
        except Exception as e:  # noqa: BLE001
            self.toast(f"Не удалось сохранить: {e}")
        notify_daemon()
        return False

    def _on_close(self, *_):
        self._commit_dict_edit()
        if self.save_id:
            GLib.source_remove(self.save_id)
            self._flush()
        return False

    def toast(self, text):
        self.info_lbl.set_text(text)
        self.info.set_revealed(True)
        if self.msg_id:
            GLib.source_remove(self.msg_id)
        self.msg_id = GLib.timeout_add_seconds(MESSAGE_SECONDS, self._hide_message)

    def _hide_message(self):
        if self.msg_id:
            GLib.source_remove(self.msg_id)
        self.msg_id = 0
        self.info.set_revealed(False)
        return False

    # ── строки-помощники (привязка к ключу cfg)
    def sw(self, lb, title, key, sub=""):
        s = Gtk.Switch(active=bool(self.cfg[key]))
        s.connect("notify::active", lambda w, _: self._set(key, w.get_active()))
        row(lb, title, sub, s)
        return s

    def spin(self, lb, title, key, lo, hi, step, sub="", digits=0):
        s = Gtk.SpinButton.new_with_range(lo, hi, step)
        s.set_digits(digits)
        s.set_value(float(self.cfg[key]))
        s.connect("value-changed", lambda w: self._set(
            key, w.get_value() if digits else int(w.get_value())))
        row(lb, title, sub, s)
        return s

    def entry(self, lb, title, key, sub="", width=30, expand=False):
        e = Gtk.Entry(text=self.cfg[key] or "", width_chars=width)
        e.connect("changed", lambda w: self._set(key, w.get_text()))
        row(lb, title, sub, e, expand=expand)
        return e

    def combo(self, lb, title, items, active, sub=""):
        c = Gtk.ComboBoxText()
        for it in items:
            c.append_text(it)
        c.set_active(active)
        row(lb, title, sub, c)
        return c

    def _set(self, key, value):
        self.cfg[key] = value
        self.changed()

    def _add_page(self, page, name, title):
        self.stack.add_titled(page.widget, name, title)

    # ── Диктовка
    def _page_dictation(self):
        p = Page()
        _, lb = p.section("Клавиша")
        b = Gtk.Button(label="Сменить клавишу…")
        b.connect("clicked", self._rebind)
        backend = uc.hotkey_backend(uc.ask({"cmd": "status"}, timeout=0.5))
        self.key_row, self.key_sub = row(lb, "Клавиша диктовки", uc.key_row_subtitle(backend), b)
        self.key_lbl = Gtk.Label(label="", selectable=True)
        self.key_lbl.get_style_context().add_class("pisar-section")
        self.key_row.get_child().pack_end(self.key_lbl, False, False, 0)
        if backend == "gnome":
            # Своё сочетание GNOME: отпускания нет, удерживать нечего.
            row(lb, uc.MODE_TITLE, uc.MODE_GNOME)
        else:
            mode = Gtk.Switch(active=self.cfg["hotkey_mode"] == "toggle")
            mode.connect("notify::active", lambda w, _: self._set(
                "hotkey_mode", "toggle" if w.get_active() else "auto"))
            row(lb, uc.MODE_TITLE, uc.MODE_SUB, mode)

        _, lb = p.section("Вставка и текст")
        c = self.combo(lb, "Как вставлять текст", ["Через буфер обмена", "Печатать клавишами"],
                       1 if self.cfg["insert_mode"] == "type" else 0,
                       "«Печатать» работает только в сеансе X11")
        c.connect("changed", lambda w: self._set(
            "insert_mode", "type" if w.get_active() == 1 else "paste"))
        self.sw(lb, "Оставлять надиктованное в буфере обмена", "keep_on_clipboard")
        self.sw(lb, "Убирать «э-э», «м-м»", "drop_hesitations")
        self.sw(lb, "Голосовые знаки препинания", "spoken_punctuation",
                "«запятая», «точка», «новая строка» — знаками, если по смыслу это команда")
        self.sw(lb, "Простой синтаксис", "simple_syntax",
                "Одно предложение — со строчной буквы и без точки")
        e = self.entry(lb, "Знак в конце диктовки (до 3 символов)", "end_mark", width=5)
        e.set_max_length(3)

        _, lb = p.section("Запись")
        self.sw(lb, "Показывать плашку", "show_overlay")
        c = self.combo(lb, "Вид плашки", ["Сбер", "Классический"],
                       1 if self.cfg.get("overlay_style") == "classic" else 0,
                       "«Сбер» — тёмная, с зелёными волнами вокруг")
        c.connect("changed", lambda w: self._set(
            "overlay_style", "classic" if w.get_active() == 1 else "sber"))
        self.sw(lb, "Возвращать плашку на место", "overlay_reset_position",
                "Перетащили — со следующей диктовки она снова внизу по центру")
        self.sw(lb, "Хранить последнюю запись", "keep_last_recording", "Файл last.wav")
        self.spin(lb, "Выгружать модель после простоя, минут", "free_model_minutes", 0, 240, 1,
                  "0 — не выгружать")
        self.sw(lb, "Дослушивать после «стоп»", "voice_tail",
                "Запись идёт, пока не замолчите, — на случай если нажали раньше, чем договорили")
        self.spin(lb, "Ждать тишины в голосе, мс", "voice_tail_ms", 300, 5000, 100,
                  "Считается от нажатия; говорите дальше — ждёт дальше")
        self.spin(lb, "Дослушивать не дольше, с", "voice_tail_max_s", 1, 30, 1)
        self.sw(lb, "Приглушать звук на время записи", "duck_volume")
        self.spin(lb, "Громкость при приглушении, %", "duck_percent", 0, 100, 5)
        self.spin(lb, "Порог тишины, дБ", "min_db", -100, 0, 1, "Тише — считается тишиной")
        self.spin(lb, "Минимальное удержание, мс", "min_hold_ms", 0, 5000, 50,
                  "Более короткие нажатия игнорируются")

        _, lb = p.section("Распознавание")
        self.sw(lb, "Использовать запущенный сервер распознавания", "use_server",
                "Быстрее: модель уже в памяти")
        self.entry(lb, "Адрес сервера", "server_url", expand=True)

        _, lb = p.section("История")
        self.sw(lb, uc.HISTORY_PERSIST_TITLE, "history_persist", uc.HISTORY_PERSIST_SUB)
        self.spin(lb, "Хранить записей", "history_max", 100, 100000, 100,
                  "Старые записи сверх этого числа удаляются")
        b = Gtk.Button(label="Очистить историю…")
        b.get_style_context().add_class("destructive-action")
        b.connect("clicked", lambda *_: self._confirm(
            "Очистить историю?", uc.HISTORY_CLEAR_BODY, "Очистить",
            lambda: self.toast(uc.clear_history())))
        row(lb, "Очистить историю", "", b)
        self._add_page(p, "dictation", "Диктовка")

    def _on_active(self, *_):
        # Название клавиши перечитывается: её могли сменить в окне GNOME или в трее.
        if self.is_active():
            GLib.idle_add(self._refresh_key)

    def _refresh_key(self):
        try:
            accel = uc.current_hotkeys().get("dictate")
        except Exception:  # noqa: BLE001
            accel = None
        self.key_lbl.set_text(uc.human(accel) if accel else "")
        return False

    def _rebind(self, *_):
        status = uc.ask({"cmd": "status"})
        if uc.rebind_in_app(status):
            from pisar.gtk3 import keydialog

            def save(values):
                self.toast(uc.save_hotkeys(values)[1])
                GLib.timeout_add_seconds(2, self._refresh_key)
            keydialog.KeyDialog(self, save, uc.hotkey_backend(status)).show_all()
            return
        reply = uc.ask({"cmd": "rebind"})
        if reply and reply.get("ok"):
            return
        if not uc.spawn(uc.rebind_fallback(), cwd=uc.REPO_DIR):
            self.toast("Не получилось открыть выбор клавиши")

    # ── Мозг
    def _profiles(self):
        return self.st.profiles()

    def _page_brain(self):
        p = Page()
        _, lb = p.section("Правка текста языковой моделью")
        self.src = Gtk.ComboBoxText()
        self.src.connect("changed", self._on_source)
        row(lb, "Источник", "", self.src)
        self.sw(lb, "Править каждую диктовку", "brain_every_take")
        self.sw(lb, "Не править короткие (меньше 12 слов)", "brain_skip_short")
        self.sw(lb, "Команды над выделенным текстом", "brain_on_selection",
                "Выделили текст и сказали, что с ним сделать")
        g = self.combo(lb, "Ваш род", ["Мужской", "Женский"],
                       1 if self.cfg.get("user_gender") == "female" else 0,
                       "Как Мозг пишет о вас самих; о других — как услышал")
        g.connect("changed", lambda w: self._set(
            "user_gender", "female" if w.get_active() == 1 else "male"))
        words = Gtk.Entry(text=uc.wake_words_text(self.cfg.get("wake_words")), hexpand=True)
        words.connect("changed", lambda w: self._set("wake_words", uc.parse_wake_words(w.get_text())))
        row(lb, uc.WAKE_WORDS_TITLE, "", words, expand=True)
        hint = Gtk.ListBoxRow(activatable=False, selectable=False)
        hint.add(label(uc.WAKE_WORDS_HINT, dim=True, margin_start=12, margin_end=12, margin_bottom=8))
        lb.add(hint)

        _, lb = p.section("Профили серверов",
                          "Любой OpenAI-совместимый сервер. Готовых шаблонов нет: "
                          "адрес, ключ и модель вводятся вручную.")
        self.prof = Gtk.ComboBoxText()
        self.prof.connect("changed", lambda *_: self.loading or self._load_profile())
        row(lb, "Профиль", "", self.prof)
        btns = Gtk.Box(spacing=6)
        for text, fn in (("Добавить", self._add_profile), ("Переименовать", self._rename_profile),
                         ("Удалить", self._delete_profile)):
            b = Gtk.Button(label=text)
            b.connect("clicked", fn)
            btns.pack_start(b, False, False, 0)
        row(lb, "Профили", "", btns)

        self.pframe, lb = p.section("Выбранный профиль")
        self.banner = warning_bar("Адрес не защищён: ключ и текст уйдут по сети открыто (http).")
        r = Gtk.ListBoxRow(activatable=False)
        r.add(self.banner)
        lb.add(r)
        self.p_url = Gtk.Entry(placeholder_text="https://…/v1")
        self.p_url.connect("changed", self._on_p_url)
        row(lb, "Адрес (URL)", "", self.p_url, expand=True)
        self.p_key = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD)
        self.p_key.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, "view-reveal-symbolic")
        self.p_key.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, "Показать ключ")
        self.p_key.connect("icon-press", lambda w, *_: w.set_visibility(not w.get_visibility()))
        self.p_key.connect("changed", self._on_p_key)
        row(lb, "Ключ API", "Хранится в связке ключей", self.p_key, expand=True)
        mbox = Gtk.Box(spacing=6)
        self.p_model = Gtk.Entry(hexpand=True)
        self.p_model.connect("changed", lambda w: self._pset("model", w.get_text()))
        self.models_btn = Gtk.Button(label="Загрузить список")
        self.models_btn.connect("clicked", self._load_models)
        mbox.pack_start(self.p_model, True, True, 0)
        mbox.pack_start(self.models_btn, False, False, 0)
        row(lb, "Модель", "", mbox, expand=True)
        self.p_timeout = Gtk.SpinButton.new_with_range(1, 600, 1)
        self.p_timeout.connect("value-changed", lambda w: self._pset("timeout", int(w.get_value())))
        row(lb, "Таймаут, секунд", "", self.p_timeout)
        self.p_reason = Gtk.Switch()
        self.p_reason.connect("notify::active",
                              lambda w, _: self._pset("reasoning_effort", w.get_active()))
        row(lb, "Слать reasoning_effort", "Отключится само после первой ошибки 400", self.p_reason)
        chk = Gtk.Box(spacing=8)
        self.probe_lbl = Gtk.Label(wrap=True, xalign=1, max_width_chars=40, selectable=True)
        self.probe_btn = Gtk.Button(label="Проверить")
        self.probe_btn.connect("clicked", self._probe)
        chk.pack_start(self.probe_lbl, False, False, 0)
        chk.pack_start(self.probe_btn, False, False, 0)
        row(lb, "Проверить соединение", "", chk)

        p.title("Дополнительно для профиля")
        self.extra_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.h_tv, h_sw = textview(70, True)
        self.h_tv.get_buffer().connect("changed", self._on_headers)
        self.extra_box.pack_start(label("Свои заголовки (по одному на строку: Имя: значение)"),
                                  False, False, 0)
        self.extra_box.pack_start(h_sw, False, False, 0)
        self.j_tv, j_sw = textview(90, True)
        self.j_tv.get_buffer().connect("changed", self._on_params)
        self.j_err = label(css="pisar-error")
        self.extra_box.pack_start(label("Свои параметры запроса (JSON, например "
                                        "{\"temperature\": 0.2})", margin_top=6), False, False, 0)
        self.extra_box.pack_start(j_sw, False, False, 0)
        self.extra_box.pack_start(self.j_err, False, False, 0)
        p.add(self.extra_box)

        for key, title in (("prompt_cleanup", "Промпт правки диктовки"),
                           ("prompt_command", "Промпт команды «Голос, …»"),
                           ("prompt_selection", "Промпт команд над выделенным")):
            self._prompt_group(p, key, title)
        self._add_page(p, "brain", "Мозг")

    def _prompt_group(self, p, key, title):
        p.title(title)
        tv, sw = textview(110)
        tv.get_buffer().set_text(self.cfg[key] or "")
        ph = label("пусто — встроенный", dim=True, wrap=False, margin_top=9, margin_start=12,
                   halign=Gtk.Align.START, valign=Gtk.Align.START)
        ov = Gtk.Overlay()
        ov.add(sw)
        ov.add_overlay(ph)
        ov.set_overlay_pass_through(ph, True)
        ph.set_no_show_all(True)
        ph.set_visible(not self.cfg[key])

        def on_change(buf):
            ph.set_visible(buf.get_char_count() == 0)
            self._set(key, tv_text(tv))
        tv.get_buffer().connect("changed", on_change)
        reset = Gtk.Button(label="Сбросить")
        reset.connect("clicked", lambda *_: tv.get_buffer().set_text(""))
        # Встроенный промпт целиком — чтобы поправить его, а не писать с нуля.
        builtin = Gtk.Button(label="Взять встроенный за основу")
        builtin.connect("clicked", lambda *_: tv.get_buffer().set_text(uc.builtin_prompt(key)))
        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        buttons.pack_start(builtin, False, False, 0)
        buttons.pack_start(reset, False, False, 0)
        p.add(ov)
        p.add(buttons)

    def _refresh_profiles(self, select=None):
        """Перестроить списки профилей и источника после добавления/удаления."""
        self.loading = True
        names = list(self._profiles())
        self.prof.remove_all()
        for n in names:
            self.prof.append_text(n)
        if select in names:
            self.prof.set_active(names.index(select))
        elif self.cfg.get("brain_profile") in names:
            self.prof.set_active(names.index(self.cfg["brain_profile"]))
        elif names:
            self.prof.set_active(0)
        self.src.remove_all()
        for n in ["Выключен", "На этом компьютере"] + names:
            self.src.append_text(n)
        self.src.set_active(self.st.source_index())
        self.loading = False
        self._load_profile()

    def _on_source(self, *_):
        if self.loading or self.src.get_active() < 0:
            return
        self.st.set_source(self.src.get_active())
        self.changed()

    def _cur(self):
        names = list(self._profiles())
        i = self.prof.get_active()
        return names[i] if 0 <= i < len(names) else None

    def _pset(self, key, value):
        if self.loading:
            return
        name = self._cur()
        if name:
            self._profiles()[name][key] = value
            self.changed()

    def _load_profile(self):
        name = self._cur()
        for w in (self.pframe, self.extra_box):
            w.set_sensitive(name is not None)
        was_loading, self.loading = self.loading, True
        pr = self.st.profile(name)
        self.p_url.set_text(pr["url"])
        self.p_model.set_text(pr["model"])
        self.p_timeout.set_value(pr["timeout"])
        self.p_reason.set_active(bool(pr["reasoning_effort"]))
        self.p_key.set_text(config.get_key(name) if name else "")
        self.h_tv.get_buffer().set_text(uc.headers_text(pr["headers"]))
        self.j_tv.get_buffer().set_text(uc.params_text(pr["params"]))
        self.j_err.set_text("")
        self.probe_lbl.set_text("")
        self.banner.set_visible(self._insecure(pr["url"]))
        self.loading = was_loading

    def _insecure(self, url):
        try:
            return bool(self.llm and url and self.llm.is_insecure_remote(url))
        except Exception:  # noqa: BLE001
            return False

    def _on_p_url(self, w):
        self.banner.set_visible(self._insecure(w.get_text()))
        self._pset("url", w.get_text().strip())

    def _on_p_key(self, w):
        name = self._cur()
        if name and not self.loading:
            self.st.pending_key = (name, w.get_text().strip())
            self.changed()

    def _on_headers(self, buf):
        if self.loading:
            return
        self._pset("headers", uc.parse_headers(tv_text(self.h_tv)))

    def _on_params(self, buf):
        if self.loading:
            return
        val, err = uc.parse_params(tv_text(self.j_tv))
        self.j_err.set_text(err)  # плохой JSON не сохраняем
        if val is not None:
            self._pset("params", val)

    def _ask_name(self, title, initial, ok):
        d = Gtk.Dialog(title=title, transient_for=self, modal=True, use_header_bar=False)
        d.add_button("Отмена", Gtk.ResponseType.CANCEL)
        okb = d.add_button("Готово", Gtk.ResponseType.OK)
        okb.get_style_context().add_class("suggested-action")
        d.set_default_response(Gtk.ResponseType.OK)
        area = d.get_content_area()
        area.set_spacing(8)
        area.set_border_width(12)
        area.add(label(title, css="pisar-section"))
        e = Gtk.Entry(text=initial, activates_default=True, width_chars=32)
        area.add(e)

        def resp(_d, r):
            text = e.get_text().strip()
            d.destroy()
            if r == Gtk.ResponseType.OK:
                ok(text)
        d.connect("response", resp)
        d.show_all()

    def _add_profile(self, *_):
        def ok(name):
            err = self.st.add_profile(name)
            if err:
                return self.toast(err)
            self.changed()
            self._refresh_profiles(select=name)
        self._ask_name("Название нового профиля", "", ok)

    def _rename_profile(self, *_):
        old = self._cur()
        if not old:
            return

        def ok(new):
            err = self.st.rename_profile(old, new)
            if err:
                return self.toast(err)
            self.changed()
            self._refresh_profiles(select=new)
        self._ask_name("Новое название профиля", old, ok)

    def _confirm(self, heading, body, action, on_yes):
        """Подтверждение опасного действия; «Отмена» — по умолчанию."""
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.NONE, text=heading)
        d.format_secondary_text(body)
        d.add_button("Отмена", Gtk.ResponseType.CANCEL)
        b = d.add_button(action, Gtk.ResponseType.ACCEPT)
        b.get_style_context().add_class("destructive-action")
        d.set_default_response(Gtk.ResponseType.CANCEL)

        def resp(_d, r):
            d.destroy()
            if r == Gtk.ResponseType.ACCEPT:
                on_yes()
        d.connect("response", resp)
        d.show_all()
        return d

    def _delete_profile(self, *_):
        name = self._cur()
        if not name:
            return

        def yes():
            self.st.delete_profile(name)
            self.changed()
            self._refresh_profiles()
        self._confirm(f"Удалить профиль «{name}»?", "Ключ API тоже будет удалён.", "Удалить", yes)

    def _prof_snapshot(self):
        name = self._cur()
        return name, dict(self._profiles().get(name) or {}), self.p_key.get_text().strip()

    def _need_llm(self):
        if not self.llm:
            self.toast("Модуль pisar.llm недоступен")
        return self.llm

    def _load_models(self, *_):
        if not self._need_llm():
            return
        name, prof, key = self._prof_snapshot()
        self.models_btn.set_sensitive(False)

        def work():
            try:
                res, err = list(self.llm.list_models(prof, key)), None
            except Exception as e:  # noqa: BLE001
                res, err = [], str(e)
            GLib.idle_add(self._models_done, res, err)
        threading.Thread(target=work, daemon=True).start()

    def _models_done(self, models, err):
        self.models_btn.set_sensitive(True)
        if err or not models:
            self.toast(err or "Сервер не вернул ни одной модели")
            return False
        pop = Gtk.Popover(relative_to=self.models_btn)
        lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        for m in models:
            r = Gtk.ListBoxRow()
            r.add(Gtk.Label(label=m, xalign=0, margin_top=6, margin_bottom=6,
                            margin_start=10, margin_end=10))
            lb.add(r)

        def pick(_lb, r):
            self.p_model.set_text(r.get_child().get_label())
            pop.popdown()
        lb.connect("row-activated", pick)
        sw = Gtk.ScrolledWindow(min_content_height=min(300, 36 * len(models)),
                                max_content_height=300, propagate_natural_width=True)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.add(lb)
        pop.add(sw)
        pop.connect("closed", lambda p: GLib.idle_add(p.destroy))
        sw.show_all()
        pop.popup()
        return False

    def _probe(self, *_):
        if not self._need_llm():
            return
        name, prof, key = self._prof_snapshot()
        self.probe_btn.set_sensitive(False)
        self.probe_lbl.set_text("Проверяю…")

        def work():
            try:
                self.llm.probe(prof, key)
                msg = "✓ работает"
            except Exception as e:  # noqa: BLE001  (LLMError и любые сетевые)
                msg = f"✗ {e}"
            GLib.idle_add(self._probe_done, msg)
        threading.Thread(target=work, daemon=True).start()

    def _probe_done(self, msg):
        self.probe_btn.set_sensitive(True)
        self.probe_lbl.set_text(msg)
        return False

    # ── Локальный мозг
    def _page_local(self):
        p = Page()
        _, lb = p.section("Модель на этом компьютере",
                          "Правит текст без интернета. Размер около 2 ГБ.")
        self.lb_state = Gtk.Label(selectable=True)
        row(lb, "Модель", "", self.lb_state)
        self.lb_ram = Gtk.Label(selectable=True)
        row(lb, "Память", "", self.lb_ram)
        self.lb_warn = warning_bar("Памяти маловато: модель может работать медленно "
                                   "или не поместиться.")
        p.add(self.lb_warn)
        self.lb_prog = Gtk.ProgressBar(show_text=True, margin_top=6, margin_bottom=6)
        self.lb_prog.set_no_show_all(True)
        p.add(self.lb_prog)
        box = Gtk.Box(spacing=8, halign=Gtk.Align.END, margin_top=6)
        self.lb_dl = Gtk.Button(label="Скачать")
        self.lb_dl.get_style_context().add_class("suggested-action")
        self.lb_cancel = Gtk.Button(label="Отмена")
        self.lb_cancel.set_no_show_all(True)
        self.lb_rm = Gtk.Button(label="Удалить")
        self.lb_rm.get_style_context().add_class("destructive-action")
        self.lb_dl.connect("clicked", self._lb_download)
        self.lb_cancel.connect("clicked", lambda *_: self.lb_event and self.lb_event.set())
        self.lb_rm.connect("clicked", self._lb_remove)
        for b in (self.lb_dl, self.lb_cancel, self.lb_rm):
            box.pack_start(b, False, False, 0)
        p.add(box)
        self.lb_event = None
        self._add_page(p, "local", "Локальный мозг")

    def _lb_refresh(self):
        lb = self.lb
        if not lb:
            self.lb_state.set_text("модуль недоступен")
            self.lb_ram.set_text("—")
            self.lb_warn.set_visible(False)
            self.lb_dl.set_sensitive(False)
            self.lb_rm.set_sensitive(False)
            return
        try:
            have = bool(lb.downloaded())
        except Exception:  # noqa: BLE001
            have = False
        busy = self.lb_event is not None
        self.lb_state.set_text("скачана" if have else "не скачана")
        try:
            total, avail = lb.memory()
            self.lb_ram.set_text(f"всего {total / 2**30:.1f} ГБ, свободно {avail / 2**30:.1f} ГБ")
            self.lb_warn.set_visible(total < getattr(lb, "RECOMMENDED_RAM", 0))
        except Exception:  # noqa: BLE001
            self.lb_ram.set_text("неизвестно")
        self.lb_dl.set_sensitive(not have and not busy)
        self.lb_rm.set_sensitive(have and not busy)
        self.lb_cancel.set_visible(busy)
        self.lb_prog.set_visible(busy)

    def _lb_download(self, *_):
        self.lb_event = threading.Event()
        ev = self.lb_event
        self.lb_prog.set_fraction(0)
        self.lb_prog.set_text("Начинаю…")
        self._lb_refresh()

        def progress(stage, done, total):
            GLib.idle_add(self._lb_progress, stage, done, total)

        def work():
            err = None
            try:
                self.lb.download(progress, ev)
            except Exception as e:  # noqa: BLE001
                err = None if ev.is_set() else str(e)
            GLib.idle_add(self._lb_finished, err)
        threading.Thread(target=work, daemon=True).start()

    def _lb_progress(self, stage, done, total):
        if total:
            self.lb_prog.set_fraction(min(1.0, done / total))
            self.lb_prog.set_text(f"{stage}: {done / 2**20:.0f} из {total / 2**20:.0f} МБ")
        else:
            self.lb_prog.pulse()
            self.lb_prog.set_text(stage)
        return False

    def _lb_finished(self, err):
        self.lb_event = None
        if err:
            self.toast(f"Не скачалось: {err}")
        self._lb_refresh()
        return False

    def _lb_remove(self, *_):
        try:
            self.lb.remove()
        except Exception as e:  # noqa: BLE001
            self.toast(f"Не удалилось: {e}")
        self._lb_refresh()

    # ── Словарь
    # Тысячи записей: TreeView на ListStore, поиск — TreeModelFilter. Пути в TreeView —
    # пути фильтра; в store их переводит _store_path.
    def _page_dictionary(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                      margin_top=12, margin_bottom=16, margin_start=24, margin_end=24)
        box.pack_start(label("Замены", wrap=False, css="pisar-section"), False, False, 0)
        box.pack_start(label(
            "Слева — как распознаётся, справа — как писать; регистр слева не важен. "
            "«По смыслу» — слово меняет только Мозг и только если так следует из фразы "
            "(«питон» → Python, но не змея).", dim=True), False, False, 0)

        add = Gtk.Button(label="Добавить")
        add.get_style_context().add_class("suggested-action")
        add.connect("clicked", self._dict_add)
        starter = Gtk.Button(label="Добавить готовый словарь",
                             tooltip_text="IT-термины, бренды, сокращения, география. "
                                          "Ваши записи не трогаются.")
        starter.connect("clicked", self._add_starter)
        rm = Gtk.Button(label="Удалить", tooltip_text="Удалить выбранные записи")
        rm.connect("clicked", self._dict_remove)
        clear = Gtk.Button(label="Очистить словарь")
        clear.get_style_context().add_class("destructive-action")
        clear.connect("clicked", self._clear_dict)
        buttons = Gtk.Box(spacing=6)
        for b in (add, starter, rm):
            buttons.pack_start(b, False, False, 0)
        buttons.pack_end(clear, False, False, 0)
        box.pack_start(buttons, False, False, 0)

        self.dquery = ""
        self.dsearch = Gtk.SearchEntry(placeholder_text="Найти в словаре")
        self.dsearch.connect("search-changed", self._filter_dict)
        box.pack_start(self.dsearch, False, False, 0)

        # Store заполняется до подключения к фильтру и TreeView — так быстрее.
        self.store = Gtk.ListStore(str, str, bool)
        cols = [D_KEY, D_VALUE, D_CTX]
        for k, v, ctx in uc.dictionary_rows():
            self.store.insert_with_valuesv(-1, cols, [k, v, ctx])
        self.dfilter = self.store.filter_new()
        self.dfilter.set_visible_func(self._dict_visible)

        self.dview = Gtk.TreeView(model=self.dfilter, enable_search=False,
                                  fixed_height_mode=True, headers_clickable=False)
        self.dview.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        self.dview.connect("key-press-event", self._dict_key)
        self.dedit = None   # (редактор, колонка, путь фильтра) — правка, ещё не записанная
        self.dcols = []
        for col, title in ((D_KEY, "Как распознаётся"), (D_VALUE, "Как писать")):
            r = Gtk.CellRendererText(editable=True, ellipsize=Pango.EllipsizeMode.END)
            r.connect("edited", self._dict_edited, col)
            r.connect("editing-started", self._dict_editing, col)
            r.connect("editing-canceled", self._dict_canceled)
            c = Gtk.TreeViewColumn(title, r, text=col)
            c.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            c.set_fixed_width(270)
            c.set_expand(True)
            c.set_resizable(True)
            self.dview.append_column(c)
            self.dcols.append(c)
        t = Gtk.CellRendererToggle(activatable=True)
        t.connect("toggled", self._dict_toggled)
        c = Gtk.TreeViewColumn("По смыслу", t, active=D_CTX)
        c.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        c.set_fixed_width(100)
        self.dview.append_column(c)

        sw = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN, vexpand=True)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.add(self.dview)
        box.pack_start(sw, True, True, 0)
        self.dcount = label(dim=True, wrap=False)
        box.pack_start(self.dcount, False, False, 0)
        self._dict_count()
        self.stack.add_titled(box, "dictionary", "Словарь")

    def _dict_visible(self, model, it, _data):
        return uc.row_matches(self.dquery, model[it][D_KEY] or "", model[it][D_VALUE] or "")

    def _filter_dict(self, *_):
        self._commit_dict_edit()
        self.dquery = self.dsearch.get_text()
        self.dfilter.refilter()
        self._dict_count()

    def _dict_count(self):
        total = len(self.store)
        shown = self.dfilter.iter_n_children(None)
        self.dcount.set_text(f"Записей: {total}" if shown == total
                             else f"Найдено: {shown} из {total}")

    def _store_path(self, path):
        if isinstance(path, str):
            path = Gtk.TreePath.new_from_string(path)
        return self.dfilter.convert_path_to_child_path(path)

    def _dict_set(self, fpath, col, text):
        spath = self._store_path(fpath)
        if spath is None:
            return
        it = self.store.get_iter(spath)
        if self.store[it][col] != text:
            self.store[it][col] = text
            self.changed(dictionary=True)

    def _dict_edited(self, _r, path, text, col):
        self.dedit = None
        self._dict_set(path, col, text)

    def _dict_editing(self, _r, editable, path, col):
        self.dedit = (editable, col, path)

    def _dict_canceled(self, _r):
        # GTK3 отменяет правку и при уходе фокуса из ячейки (щелчок мимо, другое окно) —
        # тогда текст сохраняем сами. Esc — фокус ещё в ячейке: правку не берём.
        if not self.dedit:
            return
        editable, _col, path = self.dedit
        if not editable.has_focus():
            self._commit_dict_edit()
            return
        self.dedit = None
        spath = self._store_path(path)
        if spath is not None:   # пустая строка от «Добавить», отменённая Esc, не нужна
            it = self.store.get_iter(spath)
            if not (self.store[it][D_KEY] or "").strip() and not (self.store[it][D_VALUE] or ""):
                self.store.remove(it)
                self._dict_count()

    def _commit_dict_edit(self):
        if self.dedit:
            editable, col, path = self.dedit
            self.dedit = None
            self._dict_set(path, col, editable.get_text())
        return False

    def _dict_toggled(self, _r, path):
        spath = self._store_path(path)
        if spath is not None:
            it = self.store.get_iter(spath)
            self.store[it][D_CTX] = not self.store[it][D_CTX]
            self.changed(dictionary=True)

    def _dict_add(self, *_):
        self._commit_dict_edit()
        if self.dquery or self.dsearch.get_text():
            self.dsearch.set_text("")
            self.dquery = ""
            self.dfilter.refilter()
        it = self.store.append(["", "", False])
        self._dict_count()
        fpath = self.dfilter.convert_child_path_to_path(self.store.get_path(it))
        if fpath is not None:
            self.dview.grab_focus()
            self.dview.scroll_to_cell(fpath, None, False, 0, 0)
            self.dview.set_cursor(fpath, self.dcols[0], True)

    def _dict_remove(self, *_):
        self._commit_dict_edit()
        _m, paths = self.dview.get_selection().get_selected_rows()
        spaths = [self._store_path(p) for p in paths]
        idx = sorted((p.get_indices()[0] for p in spaths if p is not None), reverse=True)
        if not idx:
            self.toast("Выберите записи, которые удалить")
            return
        for i in idx:
            self.store.remove(self.store.get_iter(Gtk.TreePath.new_from_indices([i])))
        self._dict_count()
        self.changed(dictionary=True)

    def _dict_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Delete and not self.dedit:
            self._dict_remove()
            return True
        return False

    def _clear_dict(self, *_):
        self._commit_dict_edit()
        if not len(self.store):
            self.toast("Словарь и так пуст")
            return

        def yes():
            self.store.clear()
            self._dict_count()
            self.st.clearing = True        # пустой словарь записать можно: это явное «Очистить»
            self.changed(dictionary=True)
            self.toast("Словарь очищен")
        return self._confirm(
            "Очистить словарь?",
            f"Удалятся все записи ({len(self.store)}), и ваши, и из готового словаря. "
            "Готовый словарь потом можно добавить снова.", "Очистить", yes)

    def _add_starter(self, *_):
        self._commit_dict_edit()
        try:
            rows = uc.starter_rows()
        except (OSError, ValueError) as e:
            self.toast(f"Готовый словарь не найден: {e}")
            return
        added = uc.new_rows([r[D_KEY] for r in self.store], rows)
        cols = [D_KEY, D_VALUE, D_CTX]
        for k, v, ctx in added:
            self.store.insert_with_valuesv(-1, cols, [k, v, ctx])
        self._dict_count()
        self.changed(dictionary=True)
        self.toast(f"Добавлено записей: {len(added)}" if added else "Всё из готового словаря уже есть")

    def _dict_pairs(self):
        """(всегда, по смыслу) — два словаря."""
        return uc.dict_pairs((r[D_KEY] or "", r[D_VALUE] or "", r[D_CTX]) for r in self.store)

    # ── Автозапуск
    def _page_autostart(self):
        p = Page()
        _, lb = p.section()
        s = Gtk.Switch()
        _r, sub = row(lb, f"Запускать {identity.APP_NAME} при входе в систему", "", s)
        if self.autostart:
            try:
                s.set_active(bool(self.autostart.enabled()))
            except Exception:  # noqa: BLE001
                pass
            reverting = []

            def on(w, _):
                if reverting:
                    return
                try:
                    self.autostart.set_enabled(w.get_active())
                except Exception as e:  # noqa: BLE001
                    self.toast(f"Не получилось: {e}")
                    reverting.append(1)
                    w.set_active(not w.get_active())
                    reverting.clear()
            s.connect("notify::active", on)
        else:
            s.set_sensitive(False)
            sub.set_text("модуль автозапуска недоступен")
            sub.set_no_show_all(False)
        self._add_page(p, "autostart", "Автозапуск")


class App(Gtk.Application):
    def __init__(self, application_id=APP_ID):
        # Один экземпляр: второй запуск просто поднимает уже открытое окно.
        super().__init__(application_id=application_id)
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = SettingsWindow(self)
        self.win.present()


def main() -> int:
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        sys.exit("[настройки] нет графической сессии")
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
