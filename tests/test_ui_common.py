from pisar import config, launch
from pisar import ui_common as uc


def test_dict_pairs_and_new_rows():
    rows = [("винда", "Windows", False), ("питон", "Python", True), ("  ", "x", False)]
    always, context = uc.dict_pairs(rows)
    assert always == {"винда": "Windows"} and context == {"питон": "Python"}
    added = uc.new_rows(["Винда "], [("винда", "Windows", False), ("ява", "Java", True),
                                     ("ЯВА", "Java", True)])
    assert added == [("ява", "Java", True)]


def test_starter_rows_has_both_sections():
    rows = uc.starter_rows()
    assert any(ctx for *_, ctx in rows) and any(not ctx for *_, ctx in rows)


def test_row_matches():
    assert uc.row_matches("", "a", "b")
    assert uc.row_matches("WIN", "винда", "Windows")
    assert not uc.row_matches("mac", "винда", "Windows")


def test_human_and_portal():
    assert uc.human("<Alt>Control_R") == "Alt + правый Ctrl"
    assert uc.human("<Control><Alt>space", "+") == "Ctrl+Alt+Пробел"
    assert uc.to_portal("<Control><Alt>space") == "CTRL+ALT+space"
    assert uc.is_lone_modifier("Control_R") and not uc.is_lone_modifier("<Control>Control_R".replace("Control_R", "F9"))


def test_accel_problem_lone_modifier_only_without_portal():
    assert uc.accel_problem("Control_R", "portal") == ""
    assert "F-клавишей" in uc.accel_problem("Control_R", "gnome")


def test_parse_portal_dump():
    out = ("[('dictate', {'shortcuts': <['F9']>, 'description': <'Диктовка'>}), "
           "('dictate-send', {'shortcuts': <['<Alt>F9']>, 'description': <'x'>})]")
    assert uc.parse_portal_dump(out) == {"dictate": "F9", "dictate-send": "<Alt>F9"}


def test_headers_params():
    assert uc.parse_headers("X-A: 1\nплохо\nB:2") == {"X-A": "1", "B": "2"}
    assert uc.headers_text({"A": "1"}) == "A: 1"
    assert uc.parse_params('{"temperature": 0.2}') == ({"temperature": 0.2}, "")
    val, err = uc.parse_params("[1]")
    assert val is None and err.startswith("Ошибка JSON")
    assert uc.parse_params("") == ({}, "")


def test_brain_items_and_index():
    cfg = {"profiles": {"A": {}, "B": {}}}
    items, labels = uc.brain_items(cfg, False)
    assert labels == ["Выключен", "На этом компьютере", "A", "B"]
    assert uc.brain_index(items, {"brain": "server", "profile": "B"}) == 3
    assert uc.brain_index(items, {"brain": "server", "brain_profile": "A"}) == 2
    assert uc.brain_index(items, {"brain": "local"}) == 1
    sent = []
    uc.select_brain(("server", "B"), sent.append)
    assert [r["key"] for r in sent] == ["brain_profile", "brain"]


def test_settings_flush_only_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.toml"))
    st = uc.Settings()
    other = uc.Settings()
    other.cfg["end_mark"] = "!"
    other.flush()
    st.cfg["drop_hesitations"] = not st.cfg["drop_hesitations"]
    st.flush()
    cfg = config.load()
    assert cfg["end_mark"] == "!"          # чужое изменение не затёрто
    assert cfg["drop_hesitations"] == st.cfg["drop_hesitations"]


def test_settings_profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.toml"))
    keys = {}
    monkeypatch.setattr(config, "get_key", lambda n: keys.get(n, ""))
    monkeypatch.setattr(config, "set_key", lambda n, k: keys.__setitem__(n, k))
    st = uc.Settings()
    assert st.add_profile("A") == "" and st.add_profile("A")
    keys["A"] = "secret"
    st.cfg["brain"], st.cfg["brain_profile"] = "server", "A"
    assert st.source_index() == 2
    assert st.rename_profile("A", "B") == ""
    assert st.cfg["brain_profile"] == "B" and keys["B"] == "secret" and keys["A"] == ""
    st.delete_profile("B")
    assert st.cfg["brain"] == "off" and st.source_index() == 0
    st.set_source(1)
    assert st.cfg["brain"] == "local"


def test_choose_ui():
    assert launch.choose_ui("gtk3", lambda: True) == "gtk3"
    assert launch.choose_ui(None, lambda: True) == "gtk4"
    assert launch.choose_ui(None, lambda: False) == "gtk3"


def test_wake_words_saved_as_list(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.toml"))
    assert config.load()["wake_words"] == ["голос", "гига голос"]
    st = uc.Settings()
    assert uc.wake_words_text(st.cfg["wake_words"]) == "голос, гига голос"
    st.cfg["wake_words"] = uc.parse_wake_words(" Секретарь ,эй  помощник,, ой")
    st.flush()
    assert config.load()["wake_words"] == ["секретарь", "эй помощник"]
    assert 'wake_words = ["секретарь", "эй помощник"]' in (tmp_path / "config.toml").read_text("utf-8")
    st.cfg["wake_words"] = uc.parse_wake_words("")
    st.flush()
    assert config.load()["wake_words"] == []      # пусто — команд по обращению нет
