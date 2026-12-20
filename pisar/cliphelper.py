"""Буфер обмена и выделение под Wayland без кражи фокуса.

GNOME (Mutter) не поддерживает протокол data-control, поэтому wl-copy и wl-paste
на каждый вызов создают своё окно и на миг забирают фокус: Shift+Insert, нажатый
сразу после, иногда уходит в никуда, а wl-paste --watch не работает вовсе.
X11-приложению через XWayland фокус для буфера не нужен, а Mutter сам переносит
буфер между X11 и Wayland. Этот помощник — такое приложение: системный python3,
GTK3, GDK_BACKEND=x11, без окон.

Протокол — JSON-строки. Запросы на stdin, ответы на stdout; в каждом запросе "id",
ответ приходит с тем же "id" (запоздавший ответ на брошенный по таймауту запрос
клиент узнаёт и выбрасывает, а не отдаёт следующему):
  {"id": 1, "op": "set", "sel": "clipboard"|"primary", "text": "…"}  → {"id": 1, "ok": true}
  {"id": 2, "op": "get", "sel": …}                           → {"id": 2, "text": "…" | null}
  {"id": 3, "op": "clear", "sel": …}                         → {"id": 3, "ok": true}
  {"id": 4, "op": "targets", "sel": …}                       → {"id": 4, "targets": ["UTF8_STRING", …]}
События (вне очереди ответов): {"event": "change", "sel": "primary"} — выделение
сменил кто-то другой.

Запуск помощника: GDK_BACKEND=x11 /usr/bin/python3 -I cliphelper.py
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time

HERE = os.path.abspath(__file__)


# ─────────────────────── клиент (в демоне) ───────────────────────

class ClipClient:
    """Связь с помощником. None из start(), если его не запустить (нет XWayland/GTK3)."""

    TIMEOUT = 1.5

    def __init__(self, proc, on_change=None):
        self.proc = proc
        self.on_change = on_change
        self.replies: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()

    @classmethod
    def start(cls, on_change=None) -> "ClipClient | None":
        if not os.environ.get("DISPLAY") or not os.path.exists("/usr/bin/python3"):
            return None
        env = dict(os.environ, GDK_BACKEND="x11")
        try:
            proc = subprocess.Popen(["/usr/bin/python3", "-I", HERE], env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError:
            return None
        client = cls(proc, on_change)
        # Помощник отвечает «ready», когда GTK поднялся; не поднялся — не пользуемся.
        try:
            first = client.replies.get(timeout=5)
        except queue.Empty:
            first = None
        if not first or not first.get("ready"):
            client.close()
            return None
        return client

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "event" in msg:
                if msg.get("event") == "change" and self.on_change:
                    self.on_change(msg.get("sel"))
            else:
                self.replies.put(msg)
        self.replies.put(None)   # помощник умер

    def alive(self) -> bool:
        return self.proc.poll() is None

    def request(self, req: dict):
        """Ответ помощника на этот запрос или None (умер, не ответил вовремя).
        Ответы с чужим id — запоздавшие на прежние запросы — выбрасываются."""
        with self.lock:
            if not self.alive():
                return None
            self.next_id += 1
            rid = self.next_id
            deadline = time.monotonic() + self.TIMEOUT
            try:
                self.proc.stdin.write(json.dumps(dict(req, id=rid), ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return None
                    reply = self.replies.get(timeout=left)
                    if reply is None:
                        self.replies.put(None)   # помощник умер: и следующим знать
                        return None
                    if isinstance(reply, dict) and reply.get("id") == rid:
                        return reply
            except (OSError, queue.Empty, ValueError):
                return None

    def set_text(self, sel: str, text: str) -> bool:
        reply = self.request({"op": "set", "sel": sel, "text": text})
        return bool(reply and reply.get("ok"))

    def get_text(self, sel: str):
        """(True, текст или None) — ответил; (False, None) — помощник не ответил."""
        reply = self.request({"op": "get", "sel": sel})
        if reply is None:
            return False, None
        return True, reply.get("text")

    def targets(self, sel: str):
        """Форматы содержимого буфера; None — помощник не ответил или ответил не то."""
        reply = self.request({"op": "targets", "sel": sel})
        targets = reply.get("targets") if reply is not None else None
        return targets if isinstance(targets, list) else None

    def clear(self, sel: str) -> bool:
        reply = self.request({"op": "clear", "sel": sel})
        return bool(reply and reply.get("ok"))

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# ─────────────────────── помощник (GTK3, X11) ───────────────────────

def main() -> int:
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    if not Gtk.init_check(sys.argv)[0]:
        return 1
    boards = {"clipboard": Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD),
              "primary": Gtk.Clipboard.get(Gdk.SELECTION_PRIMARY)}
    ours = {"clipboard": 0, "primary": 0}   # сколько своих owner-change ещё придёт
    out_lock = threading.Lock()

    def emit(msg):
        with out_lock:
            sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def changed(_cb, _ev, sel):
        if ours[sel] > 0:
            ours[sel] -= 1
            return
        emit({"event": "change", "sel": sel})

    for name, cb in boards.items():
        cb.connect("owner-change", changed, name)

    def handle(req):
        sel = req.get("sel")
        cb = boards.get(sel)
        op = req.get("op")
        rid = req.get("id")

        def reply(msg):
            emit(dict(msg, id=rid))

        if cb is None:
            reply({"ok": False, "error": "нет такого буфера"})
            return False
        if op == "set":
            ours[sel] += 1
            cb.set_text(req.get("text") or "", -1)
            reply({"ok": True})
        elif op == "clear":
            ours[sel] += 1
            cb.set_text("", -1)
            reply({"ok": True})
        elif op == "get":
            # Асинхронно: ждать в главном цикле нельзя, иначе Mutter не достучится до нас.
            cb.request_text(lambda _c, text, _d: reply({"text": text}), None)
        elif op == "targets":
            # Какие форматы предлагает владелец буфера: по ним видно пароль от менеджера паролей.
            def got(_c, atoms, *_rest):
                names = []
                for a in atoms or []:
                    try:
                        names.append(a.name())
                    except Exception:  # noqa: BLE001
                        pass
                reply({"targets": names})
            cb.request_targets(got, None)
        else:
            reply({"ok": False, "error": f"не знаю {op}"})
        return False

    def stdin_reader():
        for line in sys.stdin:
            try:
                req = json.loads(line)
            except ValueError:
                continue
            GLib.idle_add(handle, req)
        GLib.idle_add(Gtk.main_quit)

    threading.Thread(target=stdin_reader, daemon=True).start()
    emit({"ready": True})
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
