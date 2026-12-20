"""Значок в трее Гига Голоса (AyatanaAppIndicator3, GTK3), отдельный процесс.

Говорит с демоном через Unix-сокет config.SOCKET_PATH: одна JSON-строка
запроса — одна JSON-строка ответа, соединение на каждый запрос.
Запуск: /usr/bin/python3 -m pisar.tray
"""
import json
import os
import socket
import subprocess
import sys
import time

import gi

try:
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk
except (ValueError, ImportError) as e:
    sys.exit(f"[трей] нет GTK 3: {e}")

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    sys.exit("[трей] не установлен значок в трее. Поставьте пакет: "
             "sudo apt install gir1.2-ayatanaappindicator3-0.1 "
             "(и расширение GNOME «AppIndicator and KStatusNotifierItem Support»).")

from pisar import config  # noqa: E402
from pisar import identity  # noqa: E402

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICONS = {
    "idle": "audio-input-microphone-symbolic",
    "listening": "media-record-symbolic",
    "recognizing": "content-loading-symbolic",
    "thinking": "emblem-synchronizing",
    "loading": "content-loading-symbolic",
}
STATE_TEXT = {
    "idle": "Готов", "listening": "Слушаю", "recognizing": "Распознаю…",
    "thinking": "Думаю…", "loading": "Загружаю модель…",
}
GONE_AFTER = 5.0  # секунд без сокета — демон завершился, и нам пора


def ask(req: dict, timeout=1.5):
    """Один запрос к демону; None, если демон недоступен."""
    if not config.SOCKET_PATH:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(config.SOCKET_PATH)
            s.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        return json.loads(data.decode("utf-8")) if data.strip() else {}
    except (OSError, ValueError):
        return None


class Tray:
    def __init__(self):
        self.ind = AppIndicator.Indicator.new(
            identity.SLUG, ICONS["idle"], AppIndicator.IndicatorCategory.APPLICATION_STATUS)
        self.ind.set_title(identity.APP_NAME)
        self.ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.status = {}
        self.sig = None
        self.last_seen = time.monotonic()
        self.building = False  # не слать set в демон, пока сами выставляем галочки
        self.autostart = self._autostart_module()
        self._build()
        GLib.timeout_add(1000, self._poll)
        self._poll()

    @staticmethod
    def _autostart_module():
        # Модуль пишет другой человек; нет его — просто прячем пункт.
        try:
            from pisar import autostart
            autostart.enabled
            autostart.set_enabled
            return autostart
        except Exception:
            return None

    def _build(self):
        """Меню пересобираем только когда поменялись профили/значения — иначе оно моргает."""
        self.building = True
        st = self.status
        cfg = config.load()
        m = Gtk.Menu()

        self.status_item = Gtk.MenuItem(label=self._status_text())
        self.status_item.set_sensitive(False)
        m.append(self.status_item)
        m.append(Gtk.SeparatorMenuItem())

        brain_now = st.get("brain", "off")
        prof_now = st.get("profile", "")
        sub = Gtk.Menu()
        group = None
        entries = [("Выключен", "off", ""), ("На этом компьютере", "local", "")]
        entries += [(name, "server", name) for name in cfg.get("profiles", {})]
        for label, kind, name in entries:
            group = Gtk.RadioMenuItem.new_with_label_from_widget(group, label)
            active = (kind == brain_now == "off" or kind == brain_now == "local"
                      or (kind == "server" and brain_now == "server" and name == prof_now))
            group.set_active(bool(active))
            group.connect("toggled", self._on_brain, kind, name)
            sub.append(group)
        cur = {"off": "выключен", "local": "на этом компьютере"}.get(brain_now, prof_now or "сервер")
        brain = Gtk.MenuItem(label=f"Мозг: {cur}")
        brain.set_submenu(sub)
        m.append(brain)

        self.every = Gtk.CheckMenuItem(label="Править каждую диктовку")
        self.every.set_active(bool(st.get("every_take")))
        self.every.connect("toggled", lambda w: self._set("brain_every_take", w.get_active()))
        m.append(self.every)
        self.sel = Gtk.CheckMenuItem(label="Команды над выделенным текстом")
        self.sel.set_active(bool(st.get("on_selection")))
        self.sel.connect("toggled", lambda w: self._set("brain_on_selection", w.get_active()))
        m.append(self.sel)
        m.append(Gtk.SeparatorMenuItem())

        copy = Gtk.MenuItem(label="Скопировать последнюю диктовку")
        copy.set_sensitive(bool(st.get("last")))
        copy.connect("activate", lambda *_: ask({"cmd": "copy_last"}))
        m.append(copy)
        hist = Gtk.MenuItem(label="Вся история…")
        hist.connect("activate", lambda *_: self._open_window("history"))
        m.append(hist)

        if self.autostart:
            auto = Gtk.CheckMenuItem(label="Запускать при входе")
            try:
                auto.set_active(bool(self.autostart.enabled()))
            except Exception:
                auto.set_active(bool(st.get("autostart")))
            auto.connect("toggled", self._on_autostart)
            m.append(auto)

        sett = Gtk.MenuItem(label="Настройки…")
        sett.connect("activate", lambda *_: self._open_window("settings"))
        m.append(sett)
        m.append(Gtk.SeparatorMenuItem())
        quit_ = Gtk.MenuItem(label="Выход")
        quit_.connect("activate", self._quit)
        m.append(quit_)

        m.show_all()
        self.ind.set_menu(m)
        self.menu = m
        self.building = False

    def _status_text(self):
        return f"{identity.APP_NAME}: " + STATE_TEXT.get(self.status.get("state", "idle"), "Готов")

    def _poll(self):
        st = ask({"cmd": "status"})
        now = time.monotonic()
        if st is None:
            if now - self.last_seen > GONE_AFTER:
                Gtk.main_quit()
                return False
            return True
        self.last_seen = now
        self.status = st
        state = st.get("state", "idle")
        self.ind.set_icon_full(ICONS.get(state, ICONS["idle"]), STATE_TEXT.get(state, ""))
        if hasattr(self, "status_item"):
            self.status_item.set_label(self._status_text())
        sig = (st.get("brain"), st.get("profile"), st.get("every_take"),
               st.get("on_selection"), bool(st.get("last")), st.get("autostart"),
               tuple(config.load().get("profiles", {})))
        if sig != self.sig:
            self.sig = sig
            # Не пересобираем меню, пока оно открыто, — иначе пункт «убежит» из-под курсора.
            if not self.menu.get_visible():
                self._build()
        return True

    def _set(self, key, value):
        if not self.building:
            ask({"cmd": "set", "key": key, "value": value})

    def _on_brain(self, item, kind, name):
        if self.building or not item.get_active():
            return
        if kind == "server":
            self._set("brain_profile", name)
        self._set("brain", kind)

    def _on_autostart(self, item):
        if self.building:
            return
        try:
            self.autostart.set_enabled(item.get_active())
        except Exception as e:
            print(f"[трей] автозапуск: {e}", file=sys.stderr, flush=True)

    def _open_window(self, what):
        """what — "settings" или "history" (см. pisar/launch.py)."""
        try:
            subprocess.Popen(["/usr/bin/python3", "-m", "pisar.launch", what], cwd=REPO_DIR,
                             start_new_session=True)
        except OSError as e:
            print(f"[трей] не открыл окно {what}: {e}", file=sys.stderr, flush=True)

    def _quit(self, *_):
        ask({"cmd": "quit"})
        Gtk.main_quit()


def main():
    Tray()
    Gtk.main()


if __name__ == "__main__":
    main()
