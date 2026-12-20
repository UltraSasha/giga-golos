#!/usr/bin/python3
"""Глобальные сочетания под Wayland через портал org.freedesktop.portal.GlobalShortcuts.

Под Wayland программа не видит чужих нажатий, а читать /dev/input значит
читать вообще все клавиатуры. Портал отдаёт ровно наши сочетания: GNOME
(с 48) и KDE присылают и нажатие (Activated), и отпускание (Deactivated),
так что «держу и говорю» работает.

Запускается hotkey.py дочерним процессом на системном python3: нужен
PyGObject (python3-gi), а в venv его нет и собирать его там незачем.
Дочерний процесс остаётся в том же systemd-scope, и портал узнаёт в нём
то же приложение (app id берётся из имени scope или службы).

    portal_helper.py '{"dictate": ["Диктовка", "F9"], ...}'

stdout: строки "press <id>" и "release <id>".
stderr: служебное, в том числе "bound <id>=<клавиша> ..." после привязки
и "no-portal <почему>" (код выхода 3), если портала глобальных сочетаний нет.
Выходит, закрыв сессию портала, когда у stdin конец: родитель закрылся
или умер.
"""
import json
import os
import sys

from gi.repository import Gio, GLib

SERVICE = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
IFACE = "org.freedesktop.portal.GlobalShortcuts"


def say(*args) -> None:
    print(*args, file=sys.stderr, flush=True)


def main() -> int:
    wanted = json.loads(sys.argv[1])
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    loop = GLib.MainLoop()
    # Ответ на запрос приходит сигналом на объект, путь которого
    # складывается из нашего имени на шине и выбранного нами токена.
    sender = bus.get_unique_name()[1:].replace(".", "_")
    base = f"pisar_{os.getpid()}"
    state = {"session": "", "code": 0}

    def fail(message: str) -> None:
        # Интерфейс объявлен, но не работает (чужой бэкенд портала) — тоже «нет портала».
        if any(x in message for x in ("No such interface", "UnknownMethod", "Unknown method",
                                      "not implemented", "UnknownInterface")):
            say("no-portal", message)
            state["code"] = 3
            loop.quit()
            return
        say(message)
        state["code"] = 1
        loop.quit()

    def request(method: str, token: str, params: GLib.Variant, on_response) -> None:
        path = f"{PATH}/request/{sender}/{token}"
        sub = 0

        def handler(_conn, _sender, _path, _iface, _signal, data):
            bus.signal_unsubscribe(sub)
            code, results = data.unpack()
            on_response(code, results)

        # Подписка до вызова: иначе ответ может прийти раньше неё.
        sub = bus.signal_subscribe(SERVICE, "org.freedesktop.portal.Request", "Response",
                                   path, None, Gio.DBusSignalFlags.NONE, handler)
        try:
            bus.call_sync(SERVICE, PATH, IFACE, method, params, None,
                          Gio.DBusCallFlags.NONE, -1, None)
        except GLib.Error as e:
            bus.signal_unsubscribe(sub)
            fail(f"{method}: {e.message}")

    def on_shortcut(_conn, _sender, _path, _iface, signal, data):
        session, shortcut = data.unpack()[:2]
        if session == state["session"]:
            print(("press " if signal == "Activated" else "release ") + shortcut, flush=True)

    def describe(shortcuts) -> str:
        got = [f"{sid}={info.get('trigger_description', '?')}" for sid, info in shortcuts]
        return " ".join(got) if got else "(ничего)"

    def on_changed(_conn, _sender, _path, _iface, _signal, data):
        # Сочетание поменяли в Настройках системы: сообщаем заново, чтобы
        # hotkey.py понял, держать клавишу или нажимать дважды.
        session, shortcuts = data.unpack()[:2]
        if session == state["session"]:
            say("bound", describe(shortcuts))

    def on_bound(code, results):
        if code != 0:
            # 1 — пользователь закрыл окно, 2 — что-то иное.
            fail(f"BindShortcuts: портал ответил {code}"
                 + (" (окно закрыто без «Разрешить»)" if code == 1 else ""))
            return
        say("bound", describe(results.get("shortcuts", [])))

    def on_session(code, results):
        if code != 0:
            fail(f"CreateSession: портал ответил {code}")
            return
        state["session"] = results["session_handle"]
        for signal in ("Activated", "Deactivated"):
            bus.signal_subscribe(SERVICE, IFACE, signal, PATH, None,
                                 Gio.DBusSignalFlags.NONE, on_shortcut)
        bus.signal_subscribe(SERVICE, IFACE, "ShortcutsChanged", PATH, None,
                             Gio.DBusSignalFlags.NONE, on_changed)
        shortcuts = [
            (sid, {"description": GLib.Variant("s", desc),
                   "preferred_trigger": GLib.Variant("s", trigger)})
            for sid, (desc, trigger) in wanted.items()
        ]
        request("BindShortcuts", f"{base}_bind",
                GLib.Variant("(oa(sa{sv})sa{sv})", (
                    state["session"], shortcuts, "",
                    {"handle_token": GLib.Variant("s", f"{base}_bind")})),
                on_bound)

    def configure():
        """Системное окно смены сочетаний для этой сессии (портал v2: ConfigureShortcuts)."""
        if not state.get("session"):
            say("configure-failed", "сессия портала ещё не открыта")
            return

        def done(conn, res):
            try:
                conn.call_finish(res)
                say("configure-opened")
            except GLib.Error as e:
                say("configure-failed", e.message)
        bus.call(SERVICE, PATH, IFACE, "ConfigureShortcuts",
                 GLib.Variant("(osa{sv})", (state["session"], "", {})),
                 None, Gio.DBusCallFlags.NONE, -1, None, done)

    def on_stdin(_fd, _cond):
        data = os.read(0, 1024)
        if not data:
            loop.quit()
            return False
        # Команды от родителя построчно; пока одна — «configure».
        for line in data.decode(errors="replace").splitlines():
            if line.strip() == "configure":
                configure()
        return True

    try:
        from gi.repository import GLibUnix
        fd_add = GLibUnix.fd_add_full
    except ImportError:  # GLib до 2.80
        fd_add = GLib.unix_fd_add_full
    fd_add(GLib.PRIORITY_DEFAULT, 0, GLib.IOCondition.IN | GLib.IOCondition.HUP, on_stdin)

    # Портала глобальных сочетаний нет (GNOME до 48) — говорим об этом прямо:
    # диктовка тогда заведёт своё сочетание GNOME (см. pisar/gnome_keys.py).
    try:
        bus.call_sync(SERVICE, PATH, "org.freedesktop.DBus.Properties", "Get",
                      GLib.Variant("(ss)", (IFACE, "version")), None,
                      Gio.DBusCallFlags.NONE, 5000, None)
    except GLib.Error as e:
        say("no-portal", e.message)
        return 3

    request("CreateSession", f"{base}_create",
            GLib.Variant("(a{sv})", ({
                "handle_token": GLib.Variant("s", f"{base}_create"),
                "session_handle_token": GLib.Variant("s", f"{base}_session"),
            },)),
            on_session)
    loop.run()

    if state["session"]:
        try:
            bus.call_sync(SERVICE, state["session"], "org.freedesktop.portal.Session",
                          "Close", None, None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error:
            pass
    return state["code"]


if __name__ == "__main__":
    sys.exit(main())
