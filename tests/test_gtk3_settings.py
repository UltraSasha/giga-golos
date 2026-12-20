"""Окно настроек GTK3: словарь пишется так же, как из окна GTK4, и открывается быстро.

Окно строится в отдельном процессе с чистым окружением и временной папкой настроек;
без графической сессии или без GTK3 тест пропускается.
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
    from pisar import identity
    d = os.path.join(os.environ["XDG_CONFIG_HOME"], identity.SLUG)
    os.makedirs(d)
    with open(os.path.join(d, "dictionary.toml"), "w", encoding="utf-8") as f:
        f.write("[replace]\n")
        f.writelines(f'"слово{i}" = "Слово{i}"\n' for i in range(3000))
        f.write('"питон" = "Python"\n')
    from pisar import config
    config.SOCKET_PATH = ""          # демону ничего не шлём
    from pisar.gtk3 import settings as gs
    from gi.repository import Gtk

    t = time.perf_counter()
    win = gs.SettingsWindow(None)
    win.realize()   # окно создаётся, но на экране пользователя не показывается
    while Gtk.events_pending():
        Gtk.main_iteration_do(False)
    took = time.perf_counter() - t
    assert took < 2, f"окно открывалось {took:.2f} с"
    assert len(win.store) == 3001

    # «винда → Windows»
    win._dict_add()
    path = win.dview.get_cursor()[0].to_string()
    win._dict_edited(None, path, "винда", gs.D_KEY)
    win._dict_edited(None, path, "Windows", gs.D_VALUE)
    # «по смыслу» у другого слова — через поиск: путь фильтра ≠ путь store
    win.dsearch.set_text("питон")
    win._filter_dict()
    assert win.dfilter.iter_n_children(None) == 1
    win._dict_toggled(None, "0")

    # Esc в новой пустой строке убирает её
    class Ed:
        def has_focus(self):
            return True
    win._dict_add()
    n = len(win.store)
    win.dedit = (Ed(), gs.D_KEY, win.dview.get_cursor()[0].to_string())
    win._dict_canceled(None)
    assert len(win.store) == n - 1

    win._on_close()
    mine = open(config.DICTIONARY_PATH, encoding="utf-8").read()
    always = {f"слово{i}": f"Слово{i}" for i in range(3000)}
    always["винда"] = "Windows"
    config.DICTIONARY_PATH = os.path.join(d, "ref.toml")
    config.save_dictionary(always, {"питон": "Python"})
    assert mine == open(config.DICTIONARY_PATH, encoding="utf-8").read()
    print("OK", f"{took:.2f}")
''')


def _gtk3_env(tmp_path):
    env = uc.clean_env()
    env["XDG_CONFIG_HOME"] = str(tmp_path)
    return env


def test_gtk3_settings_dictionary(tmp_path):
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        pytest.skip("нет графической сессии")
    py = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    env = _gtk3_env(tmp_path)
    probe = subprocess.run([py, "-c", "import gi; gi.require_version('Gtk', '3.0'); "
                            "from gi.repository import Gtk; assert Gtk.init_check()[0]"],
                           env=env, capture_output=True, timeout=30)
    if probe.returncode != 0:
        pytest.skip("GTK3 недоступен")
    script = tmp_path / "run.py"
    script.write_text(SCRIPT, encoding="utf-8")
    r = subprocess.run([py, str(script), REPO], env=env, capture_output=True, text=True,
                       timeout=60, cwd=str(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OK" in r.stdout
