"""Окно настроек Гига Голоса (GTK4 + libadwaita), отдельный процесс.

Запуск: /usr/bin/python3 -m pisar.settings_app  (из папки установки).
Все изменения пишутся сами, с задержкой ~0,5 с, затем демону уходит reload.
"""
import os
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from pisar import config  # noqa: E402
from pisar import identity  # noqa: E402
from pisar import ui_common as uc  # noqa: E402
from pisar.ui_common import lazy, notify_daemon  # noqa: E402

APP_ID = f"{identity.APP_ID}.Settings"


def textview(min_h=90, mono=False):
    tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, monospace=mono,
                      top_margin=8, bottom_margin=8, left_margin=10, right_margin=10)
    sw = Gtk.ScrolledWindow(min_content_height=min_h, child=tv)
    sw.add_css_class("card")
    return tv, sw


def tv_text(tv):
    b = tv.get_buffer()
    return b.get_text(b.get_start_iter(), b.get_end_iter(), False)


class SettingsWindow(Adw.PreferencesWindow):
    def __init__(self, app):
        super().__init__(application=app, title=f"{identity.APP_NAME}: настройки",
                         default_width=760, default_height=720)
        # Сохраняются только отличия от прочитанного: см. ui_common.Settings.
        self.st = uc.Settings()
        self.cfg = self.st.cfg
        self.save_id = 0
        self.dict_dirty = False
        self.loading = False
        self.llm = lazy("llm")
        self.lb = lazy("local_brain")
        self.autostart = lazy("autostart")
        self._page_dictation()
        self._page_brain()
        self._page_local()
        self._page_dictionary()
        self._page_autostart()
        self.connect("close-request", self._on_close)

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
            self.add_toast(Adw.Toast(title=f"Не удалось сохранить: {e}"))
        notify_daemon()
        return False

    def _on_close(self, *_):
        if self.save_id:
            GLib.source_remove(self.save_id)
            self._flush()
        return False

    def toast(self, text):
        self.add_toast(Adw.Toast(title=text))

    # ── строки-помощники (привязка к ключу cfg)
    def sw(self, group, title, key, sub=""):
        r = Adw.SwitchRow(title=title, subtitle=sub, active=bool(self.cfg[key]))
        r.connect("notify::active", lambda w, _: self._set(key, w.get_active()))
        group.add(r)
        return r

    def spin(self, group, title, key, lo, hi, step, sub="", digits=0):
        r = Adw.SpinRow.new_with_range(lo, hi, step)
        r.set_title(title)
        r.set_subtitle(sub)
        r.set_digits(digits)
        r.set_value(float(self.cfg[key]))
        r.connect("notify::value", lambda w, _: self._set(
            key, w.get_value() if digits else int(w.get_value())))
        group.add(r)
        return r

    def entry(self, group, title, key):
        r = Adw.EntryRow(title=title, text=self.cfg[key] or "")
        r.connect("changed", lambda w: self._set(key, w.get_text()))
        group.add(r)
        return r

    def _set(self, key, value):
        self.cfg[key] = value
        self.changed()

    # ── Диктовка
    def _page_dictation(self):
        p = Adw.PreferencesPage(title="Диктовка", icon_name="audio-input-microphone-symbolic")
        g = Adw.PreferencesGroup(title="Клавиша")
        backend = uc.hotkey_backend(uc.ask({"cmd": "status"}, timeout=0.5))
        row = Adw.ActionRow(title="Клавиша диктовки", subtitle=uc.key_row_subtitle(backend))
        b = Gtk.Button(label="Сменить клавишу…", valign=Gtk.Align.CENTER)
        b.connect("clicked", self._rebind)
        row.add_suffix(b)
        g.add(row)
        if backend == "gnome":
            # Своё сочетание GNOME: отпускания нет, удерживать нечего.
            g.add(Adw.ActionRow(title=uc.MODE_TITLE, subtitle=uc.MODE_GNOME))
        else:
            mode = Adw.SwitchRow(title=uc.MODE_TITLE, subtitle=uc.MODE_SUB,
                                 active=self.cfg["hotkey_mode"] == "toggle")
            mode.connect("notify::active", lambda w, _: self._set(
                "hotkey_mode", "toggle" if w.get_active() else "auto"))
            g.add(mode)
        p.add(g)

        g = Adw.PreferencesGroup(title="Вставка и текст")
        combo = Adw.ComboRow(title="Как вставлять текст",
                             subtitle="«Печатать» работает только в сеансе X11",
                             model=Gtk.StringList.new(["Через буфер обмена", "Печатать клавишами"]))
        combo.set_selected(1 if self.cfg["insert_mode"] == "type" else 0)
        combo.connect("notify::selected", lambda w, _: self._set(
            "insert_mode", "type" if w.get_selected() == 1 else "paste"))
        g.add(combo)
        self.sw(g, "Оставлять надиктованное в буфере обмена", "keep_on_clipboard")
        self.sw(g, "Убирать «э-э», «м-м»", "drop_hesitations")
        self.sw(g, "Голосовые знаки препинания", "spoken_punctuation",
                "«запятая», «точка», «новая строка» — знаками, если по смыслу это команда")
        self.sw(g, "Простой синтаксис", "simple_syntax",
                "Одно предложение — со строчной буквы и без точки")
        e = self.entry(g, "Знак в конце диктовки (до 3 символов)", "end_mark")
        e.connect("changed", lambda w: w.get_text()[3:] and w.set_text(w.get_text()[:3]))
        p.add(g)

        g = Adw.PreferencesGroup(title="Запись")
        self.sw(g, "Показывать плашку", "show_overlay")
        style = Adw.ComboRow(title="Вид плашки",
                             subtitle="«Сбер» — тёмная, с зелёными волнами вокруг",
                             model=Gtk.StringList.new(["Сбер", "Классический"]))
        style.set_selected(1 if self.cfg.get("overlay_style") == "classic" else 0)
        style.connect("notify::selected", lambda w, _: self._set(
            "overlay_style", "classic" if w.get_selected() == 1 else "sber"))
        g.add(style)
        self.sw(g, "Возвращать плашку на место", "overlay_reset_position",
                "Перетащили — со следующей диктовки она снова внизу по центру")
        self.sw(g, "Хранить последнюю запись", "keep_last_recording", "Файл last.wav")
        self.spin(g, "Выгружать модель после простоя, минут", "free_model_minutes", 0, 240, 1,
                  "0 — не выгружать")
        self.sw(g, "Дослушивать после «стоп»", "voice_tail",
                "Запись идёт, пока не замолчите, — на случай если нажали раньше, чем договорили")
        self.spin(g, "Ждать тишины в голосе, мс", "voice_tail_ms", 300, 5000, 100,
                  "Считается от нажатия; говорите дальше — ждёт дальше")
        self.spin(g, "Дослушивать не дольше, с", "voice_tail_max_s", 1, 30, 1)
        self.sw(g, "Приглушать звук на время записи", "duck_volume")
        self.spin(g, "Громкость при приглушении, %", "duck_percent", 0, 100, 5)
        self.spin(g, "Порог тишины, дБ", "min_db", -100, 0, 1, "Тише — считается тишиной")
        self.spin(g, "Минимальное удержание, мс", "min_hold_ms", 0, 5000, 50,
                  "Более короткие нажатия игнорируются")
        p.add(g)

        g = Adw.PreferencesGroup(title="Распознавание")
        self.sw(g, "Использовать запущенный сервер распознавания", "use_server",
                "Быстрее: модель уже в памяти")
        self.entry(g, "Адрес сервера", "server_url")
        p.add(g)

        g = Adw.PreferencesGroup(title="История")
        self.sw(g, uc.HISTORY_PERSIST_TITLE, "history_persist", uc.HISTORY_PERSIST_SUB)
        self.spin(g, "Хранить записей", "history_max", 100, 100000, 100,
                  "Старые записи сверх этого числа удаляются")
        r = Adw.ActionRow(title="Очистить историю")
        b = Gtk.Button(label="Очистить историю…", valign=Gtk.Align.CENTER)
        b.add_css_class("destructive-action")
        b.connect("clicked", self._clear_history)
        r.add_suffix(b)
        g.add(r)
        p.add(g)
        self.add(p)

    def _clear_history(self, *_):
        dlg = Adw.AlertDialog(heading="Очистить историю?", body=uc.HISTORY_CLEAR_BODY)
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("clear", "Очистить")
        dlg.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, resp: resp == "clear" and self.toast(uc.clear_history()))
        dlg.present(self)

    def _rebind(self, *_):
        status = uc.ask({"cmd": "status"})
        if uc.rebind_in_app(status):
            from pisar import keycapture

            def save(values):
                self.toast(uc.save_hotkeys(values)[1])
            keycapture.KeyDialog(save, uc.hotkey_backend(status)).present(self)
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
        p = Adw.PreferencesPage(title="Мозг", icon_name="applications-science-symbolic")
        g = Adw.PreferencesGroup(title="Правка текста языковой моделью")
        self.src = Adw.ComboRow(title="Источник")
        self.src.connect("notify::selected", self._on_source)
        g.add(self.src)
        self.sw(g, "Править каждую диктовку", "brain_every_take")
        self.sw(g, "Не править короткие (меньше 12 слов)", "brain_skip_short")
        self.sw(g, "Команды над выделенным текстом", "brain_on_selection",
                "Выделили текст и сказали, что с ним сделать")
        gender = Adw.ComboRow(title="Ваш род",
                              subtitle="Как Мозг пишет о вас самих; о других — как услышал",
                              model=Gtk.StringList.new(["Мужской", "Женский"]))
        gender.set_selected(1 if self.cfg.get("user_gender") == "female" else 0)
        gender.connect("notify::selected", lambda w, _: self._set(
            "user_gender", "female" if w.get_selected() == 1 else "male"))
        g.add(gender)
        words = Adw.EntryRow(title=uc.WAKE_WORDS_TITLE,
                             text=uc.wake_words_text(self.cfg.get("wake_words")))
        words.set_tooltip_text(uc.WAKE_WORDS_HINT)
        words.connect("changed", lambda w: self._set("wake_words", uc.parse_wake_words(w.get_text())))
        g.add(words)
        hint = Gtk.Label(label=uc.WAKE_WORDS_HINT, xalign=0, wrap=True, margin_top=6)
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        g.add(hint)
        p.add(g)

        g = Adw.PreferencesGroup(title="Профили серверов",
                                 description="Любой OpenAI-совместимый сервер. Готовых шаблонов нет: "
                                             "адрес, ключ и модель вводятся вручную.")
        self.prof = Adw.ComboRow(title="Профиль")
        self.prof.connect("notify::selected", lambda *_: self._load_profile())
        g.add(self.prof)
        btns = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        for label, fn in (("Добавить", self._add_profile), ("Переименовать", self._rename_profile),
                          ("Удалить", self._delete_profile)):
            b = Gtk.Button(label=label)
            b.connect("clicked", fn)
            btns.append(b)
        r = Adw.ActionRow(title="Профили")
        r.add_suffix(btns)
        g.add(r)
        p.add(g)

        self.pgroup = Adw.PreferencesGroup(title="Выбранный профиль")
        self.banner = Adw.Banner(title="Адрес не защищён: ключ и текст уйдут по сети открыто (http).")
        self.pgroup.add(self.banner)
        self.p_url = Adw.EntryRow(title="Адрес (URL)")
        self.p_url.connect("changed", self._on_p_url)
        self.pgroup.add(self.p_url)
        self.p_key = Adw.PasswordEntryRow(title="Ключ API (хранится в связке ключей)")
        self.p_key.connect("changed", self._on_p_key)
        self.pgroup.add(self.p_key)
        self.p_model = Adw.EntryRow(title="Модель")
        self.p_model.connect("changed", lambda w: self._pset("model", w.get_text()))
        self.models_btn = Gtk.Button(label="Загрузить список", valign=Gtk.Align.CENTER)
        self.models_btn.connect("clicked", self._load_models)
        self.p_model.add_suffix(self.models_btn)
        self.pgroup.add(self.p_model)
        self.p_timeout = Adw.SpinRow.new_with_range(1, 600, 1)
        self.p_timeout.set_title("Таймаут, секунд")
        self.p_timeout.connect("notify::value", lambda w, _: self._pset("timeout", int(w.get_value())))
        self.pgroup.add(self.p_timeout)
        self.p_reason = Adw.SwitchRow(title="Слать reasoning_effort",
                                      subtitle="Отключится само после первой ошибки 400")
        self.p_reason.connect("notify::active", lambda w, _: self._pset("reasoning_effort", w.get_active()))
        self.pgroup.add(self.p_reason)
        chk = Adw.ActionRow(title="Проверить соединение")
        self.probe_lbl = Gtk.Label(wrap=True, xalign=1, max_width_chars=40, selectable=True)
        self.probe_btn = Gtk.Button(label="Проверить", valign=Gtk.Align.CENTER)
        self.probe_btn.connect("clicked", self._probe)
        chk.add_suffix(self.probe_lbl)
        chk.add_suffix(self.probe_btn)
        self.pgroup.add(chk)
        p.add(self.pgroup)

        g = Adw.PreferencesGroup(title="Дополнительно для профиля")
        self.h_tv, h_sw = textview(70, True)
        self.h_tv.get_buffer().connect("changed", self._on_headers)
        g.add(Gtk.Label(label="Свои заголовки (по одному на строку: Имя: значение)", xalign=0))
        g.add(h_sw)
        self.j_tv, j_sw = textview(90, True)
        self.j_tv.get_buffer().connect("changed", self._on_params)
        self.j_err = Gtk.Label(xalign=0, wrap=True)
        self.j_err.add_css_class("error")
        g.add(Gtk.Label(label="Свои параметры запроса (JSON, например {\"temperature\": 0.2})",
                        xalign=0, margin_top=12))
        g.add(j_sw)
        g.add(self.j_err)
        self.extra_group = g
        p.add(g)

        for key, title in (("prompt_cleanup", "Промпт правки диктовки"),
                           ("prompt_command", "Промпт команды «Голос, …»"),
                           ("prompt_selection", "Промпт команд над выделенным")):
            p.add(self._prompt_group(key, title))
        self.add(p)
        self._refresh_profiles()

    def _prompt_group(self, key, title):
        g = Adw.PreferencesGroup(title=title)
        tv, sw = textview(110)
        tv.get_buffer().set_text(self.cfg[key] or "")
        ph = Gtk.Label(label="пусто — встроенный", xalign=0, yalign=0, margin_top=8, margin_start=10,
                       can_target=False, halign=Gtk.Align.START, valign=Gtk.Align.START)
        ph.add_css_class("dim-label")
        ov = Gtk.Overlay(child=sw)
        ov.add_overlay(ph)

        def on_change(buf):
            ph.set_visible(buf.get_char_count() == 0)
            self._set(key, tv_text(tv))
        tv.get_buffer().connect("changed", on_change)
        ph.set_visible(not self.cfg[key])
        reset = Gtk.Button(label="Сбросить")
        reset.connect("clicked", lambda *_: tv.get_buffer().set_text(""))
        # Встроенный промпт целиком — чтобы поправить его, а не писать с нуля.
        builtin = Gtk.Button(label="Взять встроенный за основу")

        def fill(*_):
            tv.get_buffer().set_text(uc.builtin_prompt(key))
        builtin.connect("clicked", fill)
        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END, margin_top=6)
        buttons.append(builtin)
        buttons.append(reset)
        g.add(ov)
        g.add(buttons)
        return g

    def _refresh_profiles(self, select=None):
        """Перестроить списки профилей и источника после добавления/удаления."""
        self.loading = True
        names = list(self._profiles())
        self.prof.set_model(Gtk.StringList.new(names))
        if select in names:
            self.prof.set_selected(names.index(select))
        elif self.cfg.get("brain_profile") in names:
            self.prof.set_selected(names.index(self.cfg["brain_profile"]))
        self.src.set_model(Gtk.StringList.new(["Выключен", "На этом компьютере"] + names))
        self.src.set_selected(self.st.source_index())
        self.loading = False
        self._load_profile()

    def _on_source(self, *_):
        if self.loading:
            return
        self.st.set_source(self.src.get_selected())
        self.changed()

    def _cur(self):
        names = list(self._profiles())
        i = self.prof.get_selected()
        return names[i] if names and i < len(names) else None

    def _pset(self, key, value):
        if self.loading:
            return
        name = self._cur()
        if name:
            self._profiles()[name][key] = value
            self.changed()

    def _load_profile(self):
        name = self._cur()
        for w in (self.pgroup, self.extra_group):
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
        self.banner.set_revealed(self._insecure(pr["url"]))
        self.loading = was_loading

    def _insecure(self, url):
        try:
            return bool(self.llm and url and self.llm.is_insecure_remote(url))
        except Exception:  # noqa: BLE001
            return False

    def _on_p_url(self, w):
        self.banner.set_revealed(self._insecure(w.get_text()))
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
        d = Adw.AlertDialog(heading=title)
        e = Gtk.Entry(text=initial, activates_default=True)
        d.set_extra_child(e)
        d.add_response("cancel", "Отмена")
        d.add_response("ok", "Готово")
        d.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        d.set_default_response("ok")
        d.connect("response", lambda _d, r: r == "ok" and ok(e.get_text().strip()))
        d.present(self)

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

    def _delete_profile(self, *_):
        name = self._cur()
        if not name:
            return
        d = Adw.AlertDialog(heading=f"Удалить профиль «{name}»?", body="Ключ API тоже будет удалён.")
        d.add_response("cancel", "Отмена")
        d.add_response("del", "Удалить")
        d.set_response_appearance("del", Adw.ResponseAppearance.DESTRUCTIVE)

        def resp(_d, r):
            if r != "del":
                return
            self.st.delete_profile(name)
            self.changed()
            self._refresh_profiles()
        d.connect("response", resp)
        d.present(self)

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
        pop = Gtk.Popover()
        lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lb.add_css_class("boxed-list")
        for m in models:
            lb.append(Gtk.Label(label=m, xalign=0, margin_top=6, margin_bottom=6,
                                margin_start=10, margin_end=10))

        def pick(_lb, row):
            self.p_model.set_text(row.get_child().get_label())
            pop.popdown()
        lb.connect("row-activated", pick)
        pop.set_child(Gtk.ScrolledWindow(child=lb, min_content_height=min(300, 36 * len(models)),
                                         max_content_height=300, propagate_natural_width=True))
        pop.set_parent(self.models_btn)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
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
        p = Adw.PreferencesPage(title="Локальный мозг", icon_name="computer-symbolic")
        g = Adw.PreferencesGroup(title="Модель на этом компьютере",
                                 description="Правит текст без интернета. Размер около 2 ГБ.")
        self.lb_state = Adw.ActionRow(title="Модель")
        g.add(self.lb_state)
        self.lb_ram = Adw.ActionRow(title="Память")
        g.add(self.lb_ram)
        self.lb_warn = Adw.Banner(title="Памяти маловато: модель может работать медленно "
                                        "или не поместиться.")
        g.add(self.lb_warn)
        self.lb_prog = Gtk.ProgressBar(show_text=True, visible=False, margin_top=6, margin_bottom=6)
        g.add(self.lb_prog)
        box = Gtk.Box(spacing=8, halign=Gtk.Align.END, margin_top=6)
        self.lb_dl = Gtk.Button(label="Скачать")
        self.lb_dl.add_css_class("suggested-action")
        self.lb_cancel = Gtk.Button(label="Отмена", visible=False)
        self.lb_rm = Gtk.Button(label="Удалить")
        self.lb_rm.add_css_class("destructive-action")
        self.lb_dl.connect("clicked", self._lb_download)
        self.lb_cancel.connect("clicked", lambda *_: self.lb_event and self.lb_event.set())
        self.lb_rm.connect("clicked", self._lb_remove)
        for b in (self.lb_dl, self.lb_cancel, self.lb_rm):
            box.append(b)
        g.add(box)
        p.add(g)
        self.lb_event = None
        self.add(p)
        self._lb_refresh()

    def _lb_refresh(self):
        lb = self.lb
        if not lb:
            self.lb_state.set_subtitle("модуль недоступен")
            self.lb_ram.set_subtitle("—")
            self.lb_warn.set_revealed(False)
            self.lb_dl.set_sensitive(False)
            self.lb_rm.set_sensitive(False)
            return
        try:
            have = bool(lb.downloaded())
        except Exception:  # noqa: BLE001
            have = False
        busy = self.lb_event is not None
        self.lb_state.set_subtitle("скачана" if have else "не скачана")
        try:
            total, avail = lb.memory()
            self.lb_ram.set_subtitle(f"всего {total / 2**30:.1f} ГБ, свободно {avail / 2**30:.1f} ГБ")
            self.lb_warn.set_revealed(total < getattr(lb, "RECOMMENDED_RAM", 0))
        except Exception:  # noqa: BLE001
            self.lb_ram.set_subtitle("неизвестно")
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
    # Записи — данные (self.ddata: [ключ, значение, по смыслу]); строки на экране рисуются
    # порциями по DICT_CHUNK (≈ два экрана) и дорисовываются при прокрутке к концу:
    # тысячи Gtk.Entry разом открывались долго и вешали окно.
    DICT_CHUNK = 40

    def _page_dictionary(self):
        p = Adw.PreferencesPage(title="Словарь", icon_name="accessories-dictionary-symbolic")
        self.dgroup = Adw.PreferencesGroup(
            title="Замены",
            description="Слева — как распознаётся, справа — как писать; регистр слева не важен. "
                        "«По смыслу» — слово меняет только Мозг и только если так следует из фразы "
                        "(«питон» → Python, но не змея).")
        add = Gtk.Button(label="Добавить")
        add.add_css_class("suggested-action")
        add.connect("clicked", self._dict_add)
        starter = Gtk.Button(label="Добавить готовый словарь",
                             tooltip_text="IT-термины, бренды, сокращения, география. "
                                          "Ваши записи не трогаются.")
        starter.connect("clicked", self._add_starter)
        clear = Gtk.Button(label="Очистить словарь")
        clear.add_css_class("destructive-action")
        clear.connect("clicked", self._clear_dict)
        # Кнопки — отдельной строкой: в заголовке группы они сжимали описание в столбик.
        buttons = Gtk.Box(spacing=6, margin_bottom=6)
        buttons.append(add)
        buttons.append(starter)
        buttons.append(Gtk.Box(hexpand=True))
        buttons.append(clear)
        self.dgroup.add(buttons)
        self.dsearch = Gtk.SearchEntry(placeholder_text="Найти в словаре", margin_bottom=6)
        self.dsearch.connect("changed", self._filter_dict)
        self.dgroup.add(self.dsearch)
        self.dcount = Gtk.Label(xalign=0, margin_bottom=6)
        self.dcount.add_css_class("dim-label")
        self.dgroup.add(self.dcount)
        self.dlist = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.dgroup.add(self.dlist)
        p.add(self.dgroup)
        self.ddata = [[k, v, ctx] for k, v, ctx in uc.dictionary_rows()]
        self.drows = []            # видимые строки: (запись, box)
        self.dquery = None         # запрос, по которому построены видимые строки
        self.dfilter_id = 0
        self.dmatch = self.ddata  # записи под запрос (без запроса — все)
        self.dmore_id = 0
        self._render_dict()
        self.add(p)
        sw = p.get_first_child()
        while sw is not None and not isinstance(sw, Gtk.ScrolledWindow):
            sw = sw.get_first_child()
        self.dadj = sw.get_vadjustment() if sw else None
        if self.dadj:
            self.dadj.connect("value-changed", self._dict_scrolled)
            self.dadj.connect("changed", self._dict_scrolled)

    def _dict_scrolled(self, *_):
        adj = self.dadj
        near_end = adj.get_value() + 2 * adj.get_page_size() >= adj.get_upper()
        if near_end and len(self.drows) < len(self.dmatch) and not self.dmore_id:
            # не из обработчика прокрутки: добавление строк само меняет adjustment
            self.dmore_id = GLib.idle_add(self._dict_more)

    def _dict_more(self):
        self.dmore_id = 0
        n = len(self.drows)
        for rec in self.dmatch[n:n + self.DICT_CHUNK]:
            self._dict_row(rec)
        return False

    def _render_dict(self):
        """Пересоздать видимые строки по запросу поиска — разом, не по одной."""
        if self.dfilter_id:
            GLib.source_remove(self.dfilter_id)
            self.dfilter_id = 0
        q = self.dsearch.get_text().strip().lower()
        self.dquery = q
        for _rec, box in self.drows:
            self.dlist.remove(box)
        self.drows = []
        self.dmatch = [r for r in self.ddata if uc.row_matches(q, r[0], r[1])] if q else self.ddata
        self._dict_more()
        self._dict_count()
        if getattr(self, "dadj", None):
            self.dadj.set_value(0)
        return False

    def _dict_count(self):
        n = len(self.dmatch)
        self.dcount.set_label(f"Найдено: {n}" if self.dquery else f"Записей: {n}")

    def _filter_dict(self, *_):
        # Строки пересоздаются через ~200 мс после ввода, а не на каждую букву.
        if self.dfilter_id:
            GLib.source_remove(self.dfilter_id)
            self.dfilter_id = 0
        if self.dsearch.get_text().strip().lower() != self.dquery:
            self.dfilter_id = GLib.timeout_add(200, self._render_dict)

    def _dict_add(self, *_):
        self.ddata.insert(0, ["", "", False])
        self.dsearch.set_text("")      # новая запись должна быть видна
        self._render_dict()
        self.changed(dictionary=True)
        if self.drows:
            self.drows[0][1].get_first_child().grab_focus()

    def _clear_dict(self, *_):
        if not self.ddata:
            self.toast("Словарь и так пуст")
            return
        dlg = Adw.AlertDialog(heading="Очистить словарь?",
                              body=f"Удалятся все записи ({len(self.ddata)}), и ваши, и из готового словаря. "
                                   "Готовый словарь потом можно добавить снова.")
        dlg.add_response("cancel", "Отмена")
        dlg.add_response("clear", "Очистить")
        dlg.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, resp: resp == "clear" and self._do_clear_dict())
        dlg.present(self)

    def _do_clear_dict(self):
        self.ddata.clear()
        self._render_dict()
        self.st.clearing = True        # пустой словарь записать можно: это явное «Очистить»
        self.changed(dictionary=True)
        self.toast("Словарь очищен")

    def _add_starter(self, *_):
        try:
            rows = uc.starter_rows()
        except (OSError, ValueError) as e:
            self.toast(f"Готовый словарь не найден: {e}")
            return
        added = uc.new_rows([r[0] for r in self.ddata], rows)
        self.ddata.extend([k, v, ctx] for k, v, ctx in added)
        self._render_dict()
        self.changed(dictionary=True)
        self.toast(f"Добавлено записей: {len(added)}" if added else "Всё из готового словаря уже есть")

    def _dict_row(self, rec):
        k, v, ctx = rec
        box = Gtk.Box(spacing=8, margin_top=3, margin_bottom=3)
        a, b = Gtk.Entry(text=k, hexpand=True), Gtk.Entry(text=v, hexpand=True)
        c = Gtk.CheckButton(label="по смыслу", active=ctx,
                            tooltip_text="Менять только Мозгом и только если так следует из фразы. "
                                         "Без Мозга слово остаётся как есть.")
        rm = Gtk.Button(icon_name="user-trash-symbolic")
        rm.add_css_class("flat")
        box.append(a)
        box.append(Gtk.Label(label="→"))
        box.append(b)
        box.append(c)
        box.append(rm)
        row = (rec, box)
        self.drows.append(row)
        self.dlist.append(box)

        def edit(i, value):
            rec[i] = value
            self.changed(dictionary=True)
        a.connect("changed", lambda w: edit(0, w.get_text()))
        b.connect("changed", lambda w: edit(1, w.get_text()))
        c.connect("toggled", lambda w: edit(2, w.get_active()))

        def remove(*_):
            # по тождеству: одинаковые записи (например, две пустые) — разные объекты
            self.ddata[:] = [r for r in self.ddata if r is not rec]
            if self.dmatch is not self.ddata:
                self.dmatch[:] = [r for r in self.dmatch if r is not rec]
            self.drows.remove(row)
            self.dlist.remove(box)
            self._dict_count()
            self.changed(dictionary=True)
        rm.connect("clicked", remove)

    def _dict_pairs(self):
        """(всегда, по смыслу) — два словаря."""
        return uc.dict_pairs((k, v, ctx) for k, v, ctx in self.ddata)

    # ── Автозапуск
    def _page_autostart(self):
        p = Adw.PreferencesPage(title="Автозапуск", icon_name="system-run-symbolic")
        g = Adw.PreferencesGroup()
        r = Adw.SwitchRow(title=f"Запускать {identity.APP_NAME} при входе в систему")
        if self.autostart:
            try:
                r.set_active(bool(self.autostart.enabled()))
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
            r.connect("notify::active", on)
        else:
            r.set_sensitive(False)
            r.set_subtitle("модуль автозапуска недоступен")
        g.add(r)
        p.add(g)
        self.add(p)


class App(Adw.Application):
    def __init__(self):
        # Один экземпляр: второй запуск просто поднимает уже открытое окно.
        super().__init__(application_id=APP_ID)
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = SettingsWindow(self)
        self.win.present()


def main():
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        sys.exit("[настройки] нет графической сессии")
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
