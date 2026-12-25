"""Команда над выделенным или обычная диктовка."""
import types

import pytest

from pisar import brain, daemon


@pytest.mark.parametrize("text,expected", [
    ("Голос, переведи на английский", True),
    ("Сделай короче.", False),
    ("Я сегодня посмотрел отчёт", False),
])
def test_has_address(text, expected):
    assert brain.has_address(text) is expected


def make(monkeypatch, boards):
    monkeypatch.setattr(daemon, "daemon", types.SimpleNamespace(
        backend=types.SimpleNamespace(grab=lambda s: boards[s])))
    s = object.__new__(daemon.Selection)
    s.changed_at, s.seen, s.ours = 0.0, None, b""
    return s


def test_same_content_is_not_fresh_again(monkeypatch):
    s = make(monkeypatch, {})
    s._note(("text/plain", b"abc"))
    assert s.changed_at > 0
    s.changed_at = 0.0
    s._note(("text/plain", b"abc"))      # сигнал без нового выделения
    assert s.changed_at == 0.0
    s._note(("text/plain", b"new"))
    assert s.changed_at > 0


def test_take_marks_copied(monkeypatch):
    boards = {"primary": ("text/plain", b"abc"), "clipboard": ("text/plain", b"abc")}
    s = make(monkeypatch, boards)
    s._note(boards["primary"])
    assert s.take() == "abc" and s.take().copied
    boards["clipboard"] = ("text/plain", b"other")
    assert not s.take().copied


def test_selection_is_forgotten_after_insert(monkeypatch):
    s = make(monkeypatch, {"primary": ("text/plain", b"abc"), "clipboard": ("text/plain", b"x")})
    s._note(("text/plain", b"abc"))
    assert s.take() == "abc"
    s.forget()
    s._note(("text/plain", b"abc"))      # повторный сигнал о том же тексте
    assert s.take() is None
