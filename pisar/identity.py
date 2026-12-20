"""Имя продукта и все производные от него идентификаторы — в одном месте.

Гига Голос вырос из Гига Писаря (github.com/moznoazachem/giga-pisar-cli, MIT).
Старые имена нужны только для переноса данных прежней установки (pisar/rename.py).
Модуль без зависимостей: его читают и демон в venv, и окна на системном python3.
"""
APP_NAME = "Гига Голос"
APP_NAME_EN = "Giga Golos"
APP_ID = "io.github.ultrasasha.GigaGolos"   # портал, ярлыки, systemd-юнит, связка ключей
SLUG = "giga-golos"                          # папки, сокет, пакет, команды

OLD_APP_NAME = "Гига Писарь"
OLD_APP_ID = "io.github.moznoazachem.GigaPisar"
OLD_SLUG = "giga-pisar"
