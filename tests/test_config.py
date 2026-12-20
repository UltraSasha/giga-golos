try:
    import tomllib
except ModuleNotFoundError:   # Python 3.10
    import tomli as tomllib

from pisar import config


def test_dumps_escapes_control_chars_and_skips_null():
    text = config.dumps({"p": "a\r\nb\x01\"\\", "params": {"t": None, "n": 1}, "l": [1, None]})
    assert tomllib.loads(text) == {"p": "a\r\nb\x01\"\\", "params": {"n": 1}, "l": [1]}


def test_update_keeps_other_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.toml"))
    config.update(brain="local")
    config.update(overlay_x=10, overlay_y=20)
    cfg = config.load()
    assert cfg["brain"] == "local" and cfg["overlay_x"] == 10 and cfg["overlay_y"] == 20
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_dictionary_sections(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "DICTIONARY_PATH", str(tmp_path / "dictionary.toml"))
    config.save_dictionary({"гитхаб": "GitHub"}, {"питон": "Python"})
    assert config.load_dictionary() == {"гитхаб": "GitHub"}
    assert config.load_context_dictionary() == {"питон": "Python"}


def test_starter_dictionary_is_valid():
    import os
    import re
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "dictionary-starter.toml")
    data = tomllib.load(open(path, "rb"))
    assert len(data["replace"]) > 500 and data["context"]
    assert not set(data["replace"]) & set(data["context"])
    for k in list(data["replace"]) + list(data["context"]):
        assert re.fullmatch(r"[а-яё]+(?:[ -][а-яё]+)*", k), k
    # слова с обычным русским смыслом — только «по смыслу»
    for k in ("питон", "ява", "хром", "опера", "по моему", "как то"):
        assert k in data["context"] and k not in data["replace"]


def test_dictionary_not_emptied_silently(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "DICTIONARY_PATH", str(tmp_path / "dictionary.toml"))
    config.save_dictionary({"гитхаб": "GitHub", "винда": "Windows"})
    with pytest.raises(ValueError):
        config.save_dictionary({})                       # пустой поверх непустого — нельзя
    assert config.load_dictionary() == {"гитхаб": "GitHub", "винда": "Windows"}
    config.save_dictionary({"гитхаб": "GitHub"})         # стало меньше — копия в .bak
    assert "винда" in (tmp_path / "dictionary.toml.bak").read_text(encoding="utf-8")
    config.save_dictionary({}, allow_empty=True)         # «Очистить словарь»
    assert config.load_dictionary() == {}


def test_broken_dictionary_is_copied_before_overwrite(tmp_path, monkeypatch):
    """Битый dictionary.toml читается как пустой; запись поверх — только с копией."""
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "DICTIONARY_PATH", str(tmp_path / "dictionary.toml"))
    broken = '[replace]\n"гитхаб" = "GitHub"\n"винда = "Windows"\n'   # пропущена кавычка
    (tmp_path / "dictionary.toml").write_text(broken, encoding="utf-8")
    assert config.load_dictionary() == {}
    config.save_dictionary({"питон": "Python"})
    assert config.load_dictionary() == {"питон": "Python"}
    copies = [p for p in tmp_path.iterdir() if p.name.startswith("dictionary.toml.broken-")]
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == broken
    (tmp_path / "dictionary.toml").write_text(broken, encoding="utf-8")
    config.save_dictionary({"питон": "Python"})                 # второй раз в ту же секунду
    assert len([p for p in tmp_path.iterdir() if ".broken-" in p.name]) == 2


def test_bak_not_overwritten_by_series_of_cuts(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "DICTIONARY_PATH", str(tmp_path / "dictionary.toml"))
    full = {f"слово{i}": f"W{i}" for i in range(10)}
    config.save_dictionary(full)
    config.save_dictionary(dict(list(full.items())[:5]))       # урезали: в .bak все 10
    bak = tmp_path / "dictionary.toml.bak"
    assert config._dictionary_size(str(bak)) == 10
    config.save_dictionary(dict(list(full.items())[:2]))       # ещё урезали: .bak — прежние 10
    assert config._dictionary_size(str(bak)) == 10
    config.save_dictionary({f"новое{i}": "N" for i in range(20)})
    config.save_dictionary({"одно": "1"})                      # в файле 20 > 10 в .bak — обновить
    assert config._dictionary_size(str(bak)) == 20
