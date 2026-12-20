# Design

## Context

- Сейчас ставит только `install.sh`. Он кладёт код в `/opt/giga-pisar`, обёртки в `/usr/local/bin`, пункты меню и юнит в `~/.local`. venv и модель он ставит при установке через `pip` и `curl`.
- Демон (`pisar/daemon.py`) выбирает способ клавиши так: `XDG_SESSION_TYPE != x11` → `backends.Wayland`, то есть портал через `portal_helper.py`; иначе `backends.X11`.
- Портала GlobalShortcuts в GNOME нет до версии 48. На Ubuntu 22.04 (GNOME 42) и 24.04 (GNOME 46) Wayland-ветка сейчас просто не получает клавиш.
- Окна (`main_window.py` 520 строк, `settings_app.py` 880, `keycapture.py` 140) написаны на GTK4 + libadwaita. Самые новые виджеты в них из libadwaita 1.5: `Adw.Dialog`, `Adw.AlertDialog`. На 24.04 libadwaita 1.5, и всё работает. На 22.04 libadwaita 1.1, и окна не откроются.
- Плашка (`overlay.py`) и трей (`tray.py`) уже на GTK3 и работают на 22.04.
- Системный Python: 3.10 на 22.04, 3.12 на 24.04, 3.14 на 26.04. `config.py` уже умеет брать tomli вместо tomllib.
- На машине разработки контейнеров нет (docker и podman не стоят), а виртуальных машин с 22.04 и 24.04 тоже нет.

## Goals / Non-Goals

**Goals:**
- Один .deb (Architecture: all) для Ubuntu 22.04+, x86_64 и arm64.
- Горячая клавиша под Wayland на GNOME 42–47 без прав администратора и без чтения клавиатуры.
- Окна на 22.04 с теми же возможностями, что на GTK4.
- Один код для `install.sh` и пакета: пакет не форк.

**Non-Goals:**
- Удержание клавиши на GNOME без портала: GNOME не сообщает об отпускании.
- Своё apt-хранилище или PPA. Пакет собирается файлом и раздаётся вручную или через GitHub Releases. Публикация — только по слову пользователя.
- Flatpak и Snap.
- Ubuntu 20.04.
- Горячая клавиша на других средах без портала (Xfce, MATE под Wayland и т. п.): там понятное сообщение, как сейчас.

## Decisions

### 1. Клавиша без портала: своё сочетание клавиш GNOME
Демон создаёт пользовательские сочетания GNOME (gsettings `org.gnome.settings-daemon.plugins.media-keys`, список `custom-keybindings`) с путями `…/custom-keybindings/giga-pisar-dictate/` и `…/giga-pisar-send/`. Их команда — `giga-pisar-ctl toggle [--send] --source gnome-key`. Это маленький скрипт на системном `python3 -I`, который пишет в сокет демона команду `toggle`. Если демон не запущен, скрипт запускает его через `gtk-launch`.

Демон по `toggle` делает то же, что при «нажал — нажал»: начинает запись или заканчивает её. Команду с `--source gnome-key` он принимает только когда сам работает в запасном режиме. Так в сеансе Xorg на той же машине, где gsettings общие, одно нажатие не сработает дважды.

Почему так:
- работает на любом GNOME 3.x–50, в Wayland и X11;
- не нужен root;
- клавиатура не читается;
- сочетание видно и меняется в «Настройки → Клавиатура → Свои сочетания».

Отвергнутые варианты:
- *Чтение `/dev/input` (группа `input` или uaccess на клавиатуры)* дало бы удержание и одиночный правый Ctrl. Но процесс видел бы все нажатия, включая пароли. От этого решено отказаться.
- *Расширение GNOME Shell* тоже не получает отпускание надёжно. Вдобавок нужны две версии кода (до 45 и ESM после), а включение требует перелогина.
- *Сочетание через `ydotool`* не подходит: падало и тоже не даёт отпускания.

### 2. Как узнать, что портала нет
`portal_helper.py` до `CreateSession` читает свойство `version` интерфейса `org.freedesktop.portal.GlobalShortcuts`. Ошибка `UnknownInterface`/`UnknownProperty` или ответ «нет такого метода» на `CreateSession` → помощник печатает `no-portal` и выходит. Тогда демон на GNOME (`XDG_CURRENT_DESKTOP` содержит GNOME) включает запасной режим, а на других средах сообщает, что делать.

Отказ пользователя в окне «Разрешить» не считается отсутствием портала: тогда запасной режим не включается.

Когда портал есть, демон удаляет свои пути `giga-pisar-*` из `custom-keybindings`, если они там остались, и только их.

### 3. Клавиши без портала в окне «Горячие клавиши»
`keycapture.py` получает режим `gnome-keybinding`:
- одиночный модификатор отвергается с подсказкой;
- проверяется занятость: `org.gnome.desktop.wm.keybindings`, `org.gnome.shell.keybindings`, `org.gnome.mutter.keybindings`, `media-keys` и чужие custom-keybindings;
- сохранение идёт командой сокета `set_hotkeys` с тем же форматом. Демон пишет gsettings и обновляет `hotkey.conf`; перезапуск ему не нужен.

Клавиши по умолчанию: `<Control><Alt>space` и `<Control><Alt>Return`. На Ubuntu 22.04 и 24.04 они ничем не заняты; это подтверждает задача проверки.

Главное окно берёт название клавиши из той же функции, что знает оба способа: dconf портала или gsettings запасного сочетания.

### 4. Устройство пакета
| Путь | Что |
|---|---|
| `/usr/lib/giga-pisar/` | `pisar/`, `giga_core.py`, `pisar.py`, `hotkey.py`, `portal_helper.py`, `uinput.py`, `assets/`, `requirements.txt` с закреплёнными версиями и маркерами Python, `model.sha256` |
| `/usr/bin/giga-pisar`, `pisar-hotkey`, `giga-pisar-ctl`, `pisar` | обёртки; при отсутствии среды запускают окно первого запуска |
| `/usr/share/applications/io.github.moznoazachem.GigaPisar*.desktop` | те же три пункта, что ставит install.sh |
| `/usr/share/icons/hicolor/scalable/apps/` | значки |
| `/usr/lib/systemd/user/app-io.github.moznoazachem.GigaPisar@.service` | шаблон автозапуска; `autostart.py` его находит и не пишет свой |
| `/usr/lib/udev/rules.d/70-giga-pisar-uinput.rules`, `/usr/lib/modules-load.d/giga-pisar.conf` | uinput с `TAG+="uaccess"` |

`postinst`:
- `modprobe uinput`;
- `udevadm control --reload` и `udevadm trigger` для uinput;
- обновление кэша значков.

Сети в `postinst` нет.

`prerm`/`postrm` ничего не делают с домашними папками: dpkg не должен трогать данные пользователей.

Байткод не пишется в `/usr/lib` (`PYTHONPYCACHEPREFIX=~/.cache/giga-pisar/pycache`).

Сборка: `scripts/build-deb.sh` на `dpkg-deb --root-owner-group --build`, без debhelper, чтобы собиралось на любой Ubuntu без лишних пакетов. Версия берётся из `pisar/__init__.py:__version__`. Если есть `lintian`, сборка прогоняет его.

`Depends`:
- `python3 (>= 3.10)`, `python3-venv`, `python3-gi`, `gir1.2-gtk-3.0`;
- `wl-clipboard`, `xclip`, `pulseaudio-utils | pipewire-bin`;
- `python3-tomli | python3 (>= 3.11)`.

`Recommends`:
- `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `gir1.2-ayatanaappindicator3-0.1`;
- `gnome-shell-extension-appindicator`.

Почему не debhelper/dh-python: модель и onnxruntime всё равно не из apt, а простой `dpkg-deb` собирается за секунду и легко читается.

### 5. Первый запуск: `pisar/runtime.py`
Среда лежит в `~/.local/share/giga-pisar/`:
- `venv/`;
- `model/`;
- `ready.json` с версией requirements и суммами.

Готовность проверяется по `ready.json` и совпадению версии.

Окно первого запуска на GTK3 работает везде. Шаги:
1. `python3 -m venv`;
2. `pip install -r requirements.txt` (вывод pip идёт в прогресс);
3. скачивание модели через urllib с докачкой во временный файл, сверка SHA-256 и атомарный `rename`;
4. то же для детектора голоса;
5. запись `ready.json`.

Если у пользователя есть модель от install.sh (`/opt/giga-pisar/model` с верной суммой), она берётся оттуда без загрузки.

Модель та же, что `install.sh` ставит по умолчанию. Список URL и сумм — один файл, общий для install.sh и пакета.

Перед стартом окно предупреждает о размере. Модель занимает около 160–230 МБ в зависимости от версии, onnxruntime с numpy — около 40 МБ. Точные числа подставляются при сборке.

Почему среда у каждого пользователя: не нужен root во время работы, а установка не ходит в сеть. Отвергнуто:
- *общая среда в `/var/lib` из postinst* — сеть в dpkg, падения установки без интернета;
- *толстый пакет с wheels* — нужен отдельный пакет на каждую архитектуру и версию Python, около 250 МБ.

### 6. Окна GTK3: общая логика + свои виджеты
Из `main_window.py` и `settings_app.py` в `pisar/ui_common.py` выносится всё без виджетов:
- `ask()` в сокет;
- чтение и сохранение изменённых ключей (`config.update`);
- профили Мозга, «Проверить», список моделей;
- словарь (`_dict_pairs`, слияние с готовым, очистка);
- название клавиши, автозапуск.

Окна GTK4 начинают пользоваться этим же модулем, поведение не меняется.

`pisar/gtk3/main_window.py`, `pisar/gtk3/settings.py`, `pisar/gtk3/keydialog.py` устроены так:
- `Gtk.ApplicationWindow` с `Gtk.HeaderBar`;
- вкладки `Gtk.Notebook` вместо `Adw.PreferencesPage`;
- `Gtk.ListBox` со строками вместо `Adw.ActionRow`/`SwitchRow`;
- `Gtk.InfoBar` вместо тостов.

Словарь — `Gtk.TreeView` на `Gtk.ListStore` с редактируемыми ячейками, флажком «по смыслу» и `Gtk.TreeModelFilter` для поиска. Он держит тысячи строк без задержки, в отличие от ListBox с виджетом на строку.

Выбор оформления делается в обёртках `giga-pisar` и «Настройки». Попытка `gi.require_version("Adw","1")` с проверкой `Adw.get_minor_version() >= 5` → GTK4, иначе GTK3. `PISAR_UI=gtk3` включает GTK3 принудительно, чтобы проверять на машине разработки.

Отвергнуто:
- *Только GTK3 везде* — откат оформления на новых системах;
- *GTK4 без libadwaita* — на 22.04 GTK 4.6, многое пришлось бы писать вручную и так же переписывать окна.

### 7. Пути вместо `/usr/local/bin`
`autostart.py` и пункты меню ищут обёртку по порядку:
1. `PISAR_LAUNCHER`;
2. `/usr/bin/pisar-hotkey`;
3. `/usr/local/bin/pisar-hotkey`.

`install.sh` продолжает ставить в `/usr/local/bin`. Пакет при первом запуске убирает пользовательские `~/.local/share/applications/io.github.moznoazachem.GigaPisar*.desktop` и `~/.config/systemd/user/app-io.github.moznoazachem.GigaPisar@.service`, только если их `Exec` указывает на `/usr/local/bin` или `/opt/giga-pisar`. Если автозапуск был включён, он включается заново на системном шаблоне.

## Risks / Trade-offs

- **Нет машин с 22.04 и 24.04 для проверки.** Безголовые проверки пройдут в контейнерах `ubuntu:22.04` и `ubuntu:24.04`: установка, зависимости, первый запуск, pytest на Python 3.10/3.12, сборка окон offscreen. Для этого нужен podman, который ставится через `sudo apt install podman`, только с согласия пользователя. Клавишу и вставку под Wayland на GNOME 42/46 проверит пользователь в виртуальной машине или live-сеансе: это задача для него, а не для меня.
- **В коде может встретиться синтаксис новее Python 3.10.** Проверка — pytest и компиляция всех модулей на 3.10 в контейнере.
- **Сочетание GNOME запускает процесс на каждое нажатие (≈50–100 мс).** Это приемлемо для «нажал — нажал». `giga-pisar-ctl` на `python3 -I` без тяжёлых импортов.
- **Пока у окна есть захват клавиатуры** (виртуальная машина, игра, экран блокировки), сочетания GNOME не срабатывают. Так ведут себя все сочетания GNOME; пишется в README.
- **На GNOME 46 может стоять чужой бэкенд портала** (например, xdg-desktop-portal-kde), и тогда интерфейс GlobalShortcuts есть, но не работает. Любая ошибка `CreateSession`/`BindShortcuts`, кроме отказа пользователя, тоже включает запасной режим.
- **Колёса pip для 3.10 и 3.14 требуют разных версий numpy и onnxruntime.** Поэтому в `requirements.txt` маркеры `python_version`. Проверка — установка в контейнерах 22.04 и 24.04 и на машине разработки 26.04.
- **Окна GTK3 удваивают код интерфейса.** Это снижается выносом логики в `ui_common.py` и тестами на него. Разница между окнами остаётся только в виджетах.
- **Удаление пакета не убирает запасное сочетание из gsettings пользователя:** dpkg не трогает домашние папки. Оно будет запускать несуществующую команду, то есть ничего не делать. «Выключить и удалить» в главном окне убирает его явно.

## Migration Plan

1. Архивировать `baseline-specs`, чтобы появились основные спецификации.
2. Сделать изменение в ветке `full`; `install.sh` продолжает работать, проверяется на машине разработки.
3. Собрать .deb, проверить в контейнерах и у пользователя.
4. Откат: `sudo apt remove giga-pisar`. Данные пользователя остаются, и можно снова поставить через `install.sh`.

Ветка `wayland` и PR автору не меняются.
