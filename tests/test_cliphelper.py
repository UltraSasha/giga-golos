"""Клиент X11-помощника буфера: ответы сопоставляются с запросами по id."""
import io
import json
import os
import threading
import time

from pisar.cliphelper import ClipClient


class SlowHelper:
    """Подставной помощник: отвечает по очереди, на get — с задержкой (как медленный
    владелец буфера). Ответ несёт id запроса — как настоящий помощник."""

    def __init__(self, delays):
        r, w = os.pipe()
        self.stdout = io.TextIOWrapper(io.FileIO(r, "r"), encoding="utf-8")
        self.out = io.TextIOWrapper(io.FileIO(w, "w"), encoding="utf-8", line_buffering=True)
        self.delays = delays
        self.jobs = []
        self.cv = threading.Condition()
        self.stdin = self
        threading.Thread(target=self._work, daemon=True).start()

    # stdin
    def write(self, line):
        with self.cv:
            self.jobs.append(json.loads(line))
            self.cv.notify()

    def flush(self):
        pass

    def close(self):
        with self.cv:
            self.jobs.append(None)
            self.cv.notify()

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def _work(self):
        while True:
            with self.cv:
                while not self.jobs:
                    self.cv.wait()
                req = self.jobs.pop(0)
            if req is None:
                self.out.close()
                return
            time.sleep(self.delays.get(req["op"], 0))
            if req["op"] == "get":
                msg = {"text": "hunter2"}
            elif req["op"] == "targets":
                msg = {"targets": ["UTF8_STRING", "x-kde-passwordManagerHint"]}
            else:
                msg = {"ok": True}
            self.out.write(json.dumps(dict(msg, id=req.get("id"))) + "\n")


def test_late_reply_does_not_go_to_next_request(monkeypatch):
    monkeypatch.setattr(ClipClient, "TIMEOUT", 0.2)
    helper = SlowHelper({"get": 0.35})
    client = ClipClient(helper)
    assert client.get_text("clipboard") == (False, None)       # не дождались
    # Поздний ответ на get приходит, пока ждём targets: он не должен стать ответом.
    assert client.targets("clipboard") == ["UTF8_STRING", "x-kde-passwordManagerHint"]
    assert client.set_text("clipboard", "x") is True           # очередь не съехала
    client.close()


def test_targets_unexpected_reply_is_none(monkeypatch):
    monkeypatch.setattr(ClipClient, "TIMEOUT", 0.5)
    client = ClipClient(SlowHelper({}))
    monkeypatch.setattr(client, "request", lambda req: {"ok": True})
    assert client.targets("clipboard") is None                 # не знаем — значит, секрет
    monkeypatch.setattr(client, "request", lambda req: None)
    assert client.targets("clipboard") is None
    client.close()


def test_dead_helper_answers_none_quickly(monkeypatch):
    monkeypatch.setattr(ClipClient, "TIMEOUT", 5)
    helper = SlowHelper({})
    client = ClipClient(helper)
    helper.close()                                             # помощник умер: stdout закрыт
    time.sleep(0.1)
    t = time.monotonic()
    assert client.request({"op": "get", "sel": "clipboard"}) is None
    assert client.request({"op": "get", "sel": "clipboard"}) is None
    assert time.monotonic() - t < 1
