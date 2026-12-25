"""Окно настроек GTK4, страница «Словарь»: с готовым словарём (~5700 записей) окно
открывается быстро, «Добавить готовый словарь» не вешает его, поиск и сохранение работают.

Окно строится в отдельном процессе с чистым окружением и временной папкой настроек
(realize без show — на экране ничего не появляется); без графической сессии,
GTK4 или libadwaita тест пропускается.
"""
import os
import subprocess
import sys
import textwrap

import pytest

from pisar import ui_common as uc

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCRIPT = textwrap.dedent(r'''
    import os, sys, time
    sys.path.insert(0, sys.argv[1])
    from pisar import config, ui_common as uc
    config.SOCKET_PATH = ""          # демону ничего не шлём
    os.makedirs(os.path.dirname(config.DICTIONARY_PATH), exist_ok=True)
    starter = uc.starter_rows()
    config.save_dictionary({k: v for k, v, c in starter if not c},
                           {k: v for k, v, c in starter if c})
    from pisar import settings_app as sa
    from gi.repository import Adw, GLib

    Adw.init()
    ctx = GLib.MainContext.default()

    def pump():
        while ctx.pending():
            ctx.iteration(False)

    t = time.perf_counter()
    win = sa.SettingsWindow(None)
    win.realize()   # окно создаётся, но на экране пользователя не показывается
    pump()
    t_open = time.perf_counter() - t
    n = len(starter)
    assert len(win.ddata) == n and len(win.drows) == win.DICT_CHUNK
    assert win.dcount.get_label() == f"Записей: {n}"

    # прокрутка к концу дорисовывает следующую порцию (размеры области — вручную:
    # без show окно не размещается)
    win.dadj.configure(0, 0, 4000, 10, 100, 700)
    pump()
    assert len(win.drows) == win.DICT_CHUNK
    win.dadj.set_value(3300)
    pump()
    assert len(win.drows) == 2 * win.DICT_CHUNK

    # «Очистить», затем «Добавить готовый словарь» поверх пустого
    win._do_clear_dict()
    assert not win.ddata and not win.drows
    t = time.perf_counter()
    win._add_starter()
    pump()
    t_starter = time.perf_counter() - t
    assert len(win.ddata) == n and len(win.drows) == win.DICT_CHUNK

    # поиск — с задержкой, затем видимые строки — только совпадения
    win.dsearch.set_text("гит")
    assert win.dfilter_id
    deadline = time.time() + 3
    while win.dquery != "гит" and time.time() < deadline:
        ctx.iteration(True)
    found = [rec for rec, _box in win.drows]
    assert found and all(uc.row_matches("гит", k, v) for k, v, _c in found)
    assert win.dcount.get_label() == f"Найдено: {len(found)}"

    # правка видимой строки меняет данные
    rec, box = win.drows[0]
    key = rec[0]
    box.get_first_child().get_next_sibling().get_next_sibling().set_text("ПРАВКА")
    assert rec[1] == "ПРАВКА"
    # «Добавить» — пустая запись в начало, поиск сброшен, строка в фокусе
    win._dict_add()
    assert win.dsearch.get_text() == "" and win.ddata[0] == ["", "", False]
    assert win.drows[0][0] is win.ddata[0]
    win.drows[0][1].get_first_child().set_text("винда")
    win.drows[0][1].get_first_child().get_next_sibling().get_next_sibling().set_text("Windows")
    # удаление
    gone = win.drows[1][0]
    win.drows[1][1].get_last_child().emit("clicked")
    assert all(r is not gone for r in win.ddata)

    win._on_close()
    mine = open(config.DICTIONARY_PATH, encoding="utf-8").read()
    always = {k: v for k, v, c in starter if not c}
    context = {k: v for k, v, c in starter if c}
    (context if key in context else always)[key] = "ПРАВКА"
    always = {"винда": "Windows", **always}
    for d in (always, context):
        d.pop(gone[0], None)
    config.DICTIONARY_PATH = os.path.join(os.path.dirname(config.DICTIONARY_PATH), "ref.toml")
    config.save_dictionary(always, context)
    assert mine == open(config.DICTIONARY_PATH, encoding="utf-8").read()
    print("OK", f"open={t_open:.2f}", f"starter={t_starter:.2f}", f"n={n}", f"found={len(found)}")
    assert t_open < 2, f"окно открывалось {t_open:.2f} с"
    assert t_starter < 2, f"готовый словарь добавлялся {t_starter:.2f} с"
''')


def test_settings_dictionary_fast(tmp_path):
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        pytest.skip("нет графической сессии")
    py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    env = uc.clean_env()
    env["XDG_CONFIG_HOME"] = str(tmp_path)
    probe = subprocess.run([py, "-c", "import gi; gi.require_version('Gtk', '4.0'); "
                            "gi.require_version('Adw', '1'); "
                            "from gi.repository import Adw, Gtk; assert Gtk.init_check()"],
                           env=env, capture_output=True, timeout=30)
    if probe.returncode != 0:
        pytest.skip("GTK4/libadwaita недоступен")
    script = tmp_path / "run.py"
    script.write_text(SCRIPT, encoding="utf-8")
    r = subprocess.run([py, str(script), REPO], env=env, capture_output=True, text=True,
                       timeout=90, cwd=str(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OK" in r.stdout
    print(r.stdout)
