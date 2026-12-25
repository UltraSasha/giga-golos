"""Вставка через буфер: что возвращается в буфер после вставки, а что нет."""
import types

from pisar import daemon


class FakeBackend:
    def __init__(self, clip, secret=False, steal_after_paste=None):
        self.boards = {"clipboard": clip, "primary": ("text/plain", b"")}
        self.secret = secret
        self.steal = steal_after_paste
        self.puts = []

    def is_secret(self, sel):
        return self.secret and sel == "clipboard"

    def grab(self, sel):
        return self.boards[sel]

    def put(self, sel, data, target=""):
        self.puts.append((sel, data))
        self.boards[sel] = (target or "text/plain", data)

    def press_paste(self):
        if self.steal:                        # кто-то другой положил своё в буфер
            self.boards["clipboard"] = ("text/plain", self.steal)

    def press_ctrl_v(self):
        self.press_paste()

    def press_enter(self):
        pass


def run_insert(backend, monkeypatch):
    monkeypatch.setattr(daemon, "beep", lambda *_: None)
    monkeypatch.setattr(daemon.time, "sleep", lambda *_: None)
    me = types.SimpleNamespace(cfg={"clipboard_restore_ms": 1500}, wayland=True, backend=backend,
                               selection=types.SimpleNamespace(ours=b""))
    daemon.Daemon.insert(me, "надиктовано", replace_selection=False, send=False)
    return backend


def test_previous_clipboard_comes_back(monkeypatch):
    b = run_insert(FakeBackend(("text/plain", "прежнее".encode())), monkeypatch)
    assert b.boards["clipboard"][1] == "прежнее".encode()


def test_password_is_not_put_back(monkeypatch):
    b = run_insert(FakeBackend(("text/plain", b"hunter2"), secret=True), monkeypatch)
    assert b.boards["clipboard"][1] == "надиктовано".encode()
    assert all(data != b"hunter2" for _sel, data in b.puts)


def test_foreign_change_not_overwritten(monkeypatch):
    b = run_insert(FakeBackend(("text/plain", b"old"), steal_after_paste=b"new"), monkeypatch)
    assert b.boards["clipboard"][1] == b"new"


class FailingRestore(FakeBackend):
    """Вставка прошла, а вернуть прежний буфер не вышло (wl-copy пропал, упал)."""

    def __init__(self, clip, exc):
        super().__init__(clip)
        self.exc = exc
        self.pasted = False

    def put(self, sel, data, target=""):
        if self.pasted:
            raise self.exc
        super().put(sel, data, target)

    def press_paste(self):
        self.pasted = True


def test_restore_failure_does_not_escape(monkeypatch):
    import subprocess
    monkeypatch.setattr(daemon, "log", lambda *_: None)
    for exc in (subprocess.CalledProcessError(1, ["wl-copy"]), FileNotFoundError("wl-copy")):
        b = run_insert(FailingRestore(("text/plain", b"old"), exc), monkeypatch)
        assert b.boards["clipboard"][1] == "надиктовано".encode()


def make_daemon(backend, monkeypatch, tmp_path, said, brain_answer=(None, "сеть недоступна")):
    """Демон без звука, модели и окон: process() с выделенным текстом."""
    monkeypatch.setattr(daemon, "RUNTIME", str(tmp_path))
    monkeypatch.setattr(daemon, "log", lambda *_: None)
    monkeypatch.setattr(daemon.brain, "postprocess", lambda text, cfg, d: text)
    hints = []
    me = types.SimpleNamespace(
        cfg={"min_hold_ms": 0, "clipboard_restore_ms": 1500}, wayland=True, backend=backend,
        selection=types.SimpleNamespace(ours=b""), dictionary={},
        recognizer=types.SimpleNamespace(transcribe=lambda wav: said),
        overlay=types.SimpleNamespace(send=lambda **kw: None, hint=lambda t, ms=0: hints.append(t)),
        state="idle", remembered=[], last_text="", last_raw="прошлое",
        last_inserted="прошлая диктовка ", last_at=daemon.time.monotonic(),
        brain_run=lambda body, cmd, sel: brain_answer, brain_usable=lambda: True)
    me.remember = me.remembered.append
    me.hints = hints
    return me


def test_brain_failure_on_selection_resets_redo(monkeypatch, tmp_path):
    """Мозг не справился над выделенным: «ещё раз» потом не должен стирать по фокусу
    прошлую диктовку — на её месте уже чужой текст."""
    b = FakeBackend(("text/plain", b"old"))
    b.backspaces = []
    b.backspace = b.backspaces.append
    me = make_daemon(b, monkeypatch, tmp_path, "переведи на английский")
    daemon.Daemon.process(me, b"\0" * 3200, 2.0, False, "выделенный текст")
    assert me.last_inserted == ""
    assert b.boards["clipboard"][1] == "переведи на английский".encode()
    assert me.remembered == ["переведи на английский"]
    me.redo = lambda command: daemon.Daemon.redo(me, command)
    daemon.Daemon.redo(me, "")
    assert b.backspaces == []


def test_brain_failure_on_selection_put_fails(monkeypatch, tmp_path):
    class NoClipboard(FakeBackend):
        def put(self, sel, data, target=""):
            raise FileNotFoundError("wl-copy")
    me = make_daemon(NoClipboard(("text/plain", b"")), monkeypatch, tmp_path, "сделай короче")
    daemon.Daemon.process(me, b"\0" * 3200, 2.0, False, "выделенный текст")
    assert me.remembered == ["сделай короче"] and me.last_inserted == ""
    assert me.hints and "в истории" in me.hints[-1]


def test_dictation_is_not_lost_to_copied_text(monkeypatch, tmp_path):
    """Скопировал текст, вставил и диктует дальше: вставиться должно сказанное."""
    said = "я сегодня посмотрел отчёт и думаю что его надо немного доработать"
    me = make_daemon(FakeBackend(("text/plain", b"copied")), monkeypatch, tmp_path, said)
    got = []
    me.brain_usable = lambda: False
    me.insert = lambda text, replace_selection, send: got.append((text.strip(), replace_selection))
    me.selection = types.SimpleNamespace(forget=lambda: None)
    copied = daemon.Selected("copied")
    copied.copied = True
    daemon.Daemon.process(me, b"\0" * 3200, 2.0, False, copied)
    assert got == [(said, False)] and me.remembered == [said]


def test_any_words_are_a_command_over_real_selection(monkeypatch, tmp_path):
    """Настоящее выделение: командой считаются любые слова, без обращения и любой длины."""
    said = "мне кажется тут стоило бы написать помягче и убрать лишние подробности из конца абзаца"
    me = make_daemon(FakeBackend(("text/plain", b"x")), monkeypatch, tmp_path, said)
    asked, got = [], []
    me.brain_run = lambda body, cmd, sel: (asked.append((body, cmd, sel)), ("готово", None))[1]
    me.insert = lambda text, replace_selection, send: got.append((text, replace_selection))
    me.selection = types.SimpleNamespace(forget=lambda: None)
    daemon.Daemon.process(me, b"\0" * 3200, 2.0, False, daemon.Selected("выделенный абзац"))
    assert asked == [("выделенный абзац", said, True)] and got == [("готово", True)]
