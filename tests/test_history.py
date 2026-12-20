import datetime as dt
import json
import os
import stat

import pytest

from pisar import history


@pytest.fixture
def h(tmp_path, monkeypatch):
    """История во временной папке: runtime/ вместо XDG_RUNTIME_DIR, state/ — постоянная."""
    rt, st = tmp_path / "runtime", tmp_path / "state" / "giga-golos"
    rt.mkdir()
    monkeypatch.setattr(history, "RUNTIME_DIR", str(rt))
    monkeypatch.setattr(history, "STATE_DIR", str(st))
    monkeypatch.setattr(history, "_recent_cache", (None, []))
    return tmp_path


def cfg(persist=False, limit=5000):
    return {"history_persist": persist, "history_max": limit}


def test_append_load_newest_first(h):
    c = cfg()
    history.append("первая", when="2026-12-13T10:00:00", cfg=c)
    history.append("вторая", when="2026-12-13T11:00:00", cfg=c)
    history.append("   ", cfg=c)
    items = history.load(cfg=c)
    assert [e["text"] for e in items] == ["вторая", "первая"]
    assert history.load(limit=1, cfg=c)[0]["text"] == "вторая"
    assert history.path(c) == str(h / "runtime" / "giga-golos-history.jsonl")


def test_multiline_and_quotes_survive(h):
    c = cfg()
    text = 'строка 1\nстрока 2 «кавычки» "и" \\ слеш\n\nконец'
    history.append(text, cfg=c)
    assert history.load(cfg=c)[0]["text"] == text
    with open(history.path(c), encoding="utf-8") as f:
        assert len(f.readlines()) == 1


def test_search_words_case_and_yo(h):
    c = cfg()
    history.append("Ёлка в лесу", when="2026-12-13T10:00:00", cfg=c)
    history.append("Новая строка кода", when="2026-12-13T10:01:00", cfg=c)
    assert [e["text"] for e in history.search("елка", cfg=c)] == ["Ёлка в лесу"]
    assert [e["text"] for e in history.search("КОДА новая", cfg=c)] == ["Новая строка кода"]
    assert len(history.search("  ", cfg=c)) == 2
    assert history.search("нет такого", cfg=c) == []


def test_delete_one(h):
    c = cfg()
    history.append("одна", when="2026-12-13T10:00:00", cfg=c)
    history.append("две", when="2026-12-13T10:00:00", cfg=c)
    assert history.delete("2026-12-13T10:00:00", "одна", cfg=c)
    assert not history.delete("2026-12-13T10:00:00", "одна", cfg=c)
    assert [e["text"] for e in history.load(cfg=c)] == ["две"]


def test_clear_is_atomic_and_complete(h):
    c = cfg()
    history.append("x", cfg=c)
    history.clear(cfg=c)
    assert history.load(cfg=c) == []
    assert not [p for p in (h / "runtime").iterdir() if p.name.endswith(".tmp")]


def test_trim_to_max(h):
    c = cfg(limit=3)
    for i in range(5):
        history.append(f"т{i}", when=f"2026-12-13T10:00:0{i}", cfg=c)
    assert [e["text"] for e in history.load(cfg=c)] == ["т4", "т3", "т2"]
    history.apply_settings(cfg(limit=2))
    assert [e["text"] for e in history.load(cfg=c)] == ["т4", "т3"]


def test_persist_moves_entries_and_back(h):
    history.append("до перезагрузки", when="2026-12-13T09:00:00", cfg=cfg())
    history.append("постоянная", when="2026-12-13T10:00:00", cfg=cfg(persist=True))
    rt = h / "runtime" / "giga-golos-history.jsonl"
    st = h / "state" / "giga-golos" / "history.jsonl"
    assert not rt.exists() and st.exists()
    assert [e["text"] for e in history.load(cfg=cfg(persist=True))] == ["постоянная", "до перезагрузки"]
    # Выключили — всё снова во временном файле, постоянного нет.
    history.apply_settings(cfg())
    assert rt.exists() and not st.exists()
    assert len(history.load(cfg=cfg())) == 2


def test_permissions(h):
    history.append("секрет", cfg=cfg(persist=True))
    st = h / "state" / "giga-golos"
    assert stat.S_IMODE(os.stat(st / "history.jsonl").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(st).st_mode) == 0o700
    history.delete(history.load(cfg=cfg(True))[0]["t"], "секрет", cfg=cfg(True))
    assert stat.S_IMODE(os.stat(st / "history.jsonl").st_mode) == 0o600
    history.append("во временном", cfg=cfg())
    assert stat.S_IMODE(os.stat(history.runtime_path()).st_mode) == 0o600


def test_legacy_log_imported_once(h):
    rt = h / "runtime"
    (rt / "pisar-history.log.1").write_text("2026-12-12 09:00:00  самая старая\n", encoding="utf-8")
    (rt / "pisar-history.log").write_text(
        "2026-12-13 10:00:00  первая\n"
        "2026-12-13 10:05:00  многострочная\nвторая строка\n"
        "2026-12-13 10:06:00  последняя\n", encoding="utf-8")
    items = history.load(cfg=cfg())
    assert [e["text"] for e in items] == ["последняя", "многострочная\nвторая строка",
                                          "первая", "самая старая"]
    assert items[0]["t"] == "2026-12-13T10:06:00"
    history.clear(cfg=cfg())
    assert history.load(cfg=cfg()) == []     # после очистки старый журнал не возвращается


def test_broken_lines_skipped(h):
    p = h / "runtime" / "giga-golos-history.jsonl"
    p.write_text('{"t": "2026-12-13T10:00:00", "text": "ок"}\nмусор\n{"t": 1}\n', encoding="utf-8")
    assert [e["text"] for e in history.load(cfg=cfg())] == ["ок"]


def test_recent_cache_sees_changes(h):
    c = cfg()
    history.append("a", when="2026-12-13T10:00:00", cfg=c)
    assert [e["text"] for e in history.recent(30, cfg=c)] == ["a"]
    history.append("b", when="2026-12-13T10:00:01", cfg=c)
    assert [e["text"] for e in history.recent(30, cfg=c)] == ["b", "a"]
    history.clear(cfg=c)
    assert history.recent(30, cfg=c) == []


def test_labels():
    today = dt.date(2026, 12, 13)
    assert history.day_label("2026-12-13T08:00:00", today) == "Сегодня"
    assert history.day_label("2026-12-12T08:00:00", today) == "Вчера"
    assert history.day_label("2026-11-02T08:00:00", today) == "2 ноября"
    assert history.day_label("2025-11-02T08:00:00", today) == "2 ноября 2025"
    assert history.time_label("2026-12-13T08:05:09") == "08:05"
    assert history.short_label("2026-12-12T08:05:00", today) == "вчера, 08:05"
    assert history.count_label(1) == "1 запись"
    assert history.count_label(22) == "22 записи"
    assert history.count_label(5000) == "5000 записей"
    assert history.count_label(3, 10) == "Найдено: 3 из 10"
    rows = history.with_headers([{"t": "2026-12-13T09:00:00", "text": "a"},
                                 {"t": "2026-12-13T08:00:00", "text": "b"},
                                 {"t": "2026-12-12T08:00:00", "text": "c"}], today)
    assert [r[2] for r in rows] == ["Сегодня", "", "Вчера"]


def test_daemon_remember_and_status(h, monkeypatch):
    """Демон пишет в тот же файл, из которого отдаёт status["history"]."""
    from pisar import config, daemon
    monkeypatch.setattr(config, "load", lambda: dict(config.DEFAULTS))
    d = daemon.Daemon.__new__(daemon.Daemon)
    d.remember("раз\nдва")
    d.remember("три")
    items = d.recent_history()
    assert [e["text"] for e in items] == ["три", "раз\nдва"]
    assert items[0]["time"] and items[0]["t"]
    lines = open(history.runtime_path(), encoding="utf-8").read().splitlines()
    assert [json.loads(x)["text"] for x in lines] == ["раз\nдва", "три"]


def apply_ops(cur, new):
    out = list(cur)
    for i1, i2, j1, j2 in reversed(history.diff_ops(cur, new)):
        out[i1:i2] = new[j1:j2]
    return out


def test_diff_ops_small_changes_stay_small():
    cur = [(str(i), "x") for i in range(5000)]
    top = [("new", "y")] + cur[:4999]          # новая диктовка + обрезка самой старой
    assert history.diff_ops(cur, top) == [(0, 0, 0, 1), (4999, 5000, 5000, 5000)]
    assert history.diff_ops(cur, cur) == []
    gone = cur[:10] + cur[11:]
    assert history.diff_ops(cur, gone) == [(10, 11, 10, 10)]
    narrow = cur[::3]                             # поиск — замена целиком
    assert history.diff_ops(cur, narrow) == [(0, 5000, 0, len(narrow))]
    for new in (top, gone, narrow, [], cur[:5]):
        assert apply_ops(cur, new) == new
    assert apply_ops([], cur[:3]) == cur[:3]


def test_settings_flush_moves_history(h, monkeypatch):
    """Переключатель в окне настроек переносит записи сразу, без новой диктовки."""
    from pisar import config
    from pisar import ui_common as uc
    monkeypatch.setattr(config, "CONFIG_DIR", str(h / "cfg"))
    monkeypatch.setattr(config, "CONFIG_PATH", str(h / "cfg" / "config.toml"))
    history.append("до", cfg=cfg())
    st = uc.Settings()
    st.cfg["history_persist"] = True
    st.flush()
    assert config.load()["history_persist"] is True
    assert (h / "state" / "giga-golos" / "history.jsonl").exists()
    assert not (h / "runtime" / "giga-golos-history.jsonl").exists()
    assert [e["text"] for e in history.load()] == ["до"]
    assert uc.clear_history() == "История очищена"
    assert history.load() == []


def test_history_window_registered():
    from pisar import launch
    from pisar import ui_common as uc
    assert launch.MODULES[("gtk4", "history")] == "pisar.history_window"
    assert launch.MODULES[("gtk3", "history")] == "pisar.gtk3.history_window"
    assert uc.history_cmd()[-1] == "history" and "history" in launch.WINDOWS
