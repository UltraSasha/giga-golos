# Tasks

## 1. Хранение

- [x] 1.1 `pisar/history.py` (без gi): JSON Lines, `append`/`load`/`search`/`delete`/`clear`, блокировка `fcntl`, атомарная перезапись, обрезка до `history_max`, перенос между временным и постоянным файлом, чтение старого `pisar-history.log`. Ключи `history_persist` и `history_max` в `config.DEFAULTS`. Проверка: `tests/test_history.py`.
- [x] 1.2 Демон: `remember()` пишет через `history.append`, `status["history"]` — последние 30 из того же файла, журнал `pisar-history.log` больше не пишется. Проверка: pytest.

## 2. Окно «История»

- [x] 2.1 `pisar/history_window.py` (GTK4 + libadwaita): `Gtk.ListView`, группы по дням, поиск, счётчик, копировать/удалить, «Очистить историю», автообновление без мигания, пустая история. Проверка: offscreen-снимок, время открытия на 5000 записях ≤ 1 с.
- [x] 2.2 `pisar/gtk3/history_window.py` (GTK3): то же на `Gtk.ListBox` с порционной догрузкой. Проверка: снимок, время открытия на 5000 записях ≤ 1 с.
- [x] 2.3 `launch.py` (окно `history` для GTK4 и GTK3), `ui_common.history_cmd()`, `scripts/dev-run.sh history`. Проверка: pytest, `bash -n scripts/dev-run.sh`; запуск `dev-run.sh history` на экране — за пользователем.

## 3. Остальные окна

- [x] 3.1 Главные окна GTK4 и GTK3: 6 последних записей и строка «Вся история». Проверка: снимки.
- [x] 3.2 Окна настроек GTK4 и GTK3: «Хранить историю после перезагрузки», «Хранить записей», «Очистить историю…». Проверка: снимки, pytest.
- [x] 3.3 Трей: пункт «Вся история…». Проверка: модуль компилируется, pytest; меню трея — за пользователем.
