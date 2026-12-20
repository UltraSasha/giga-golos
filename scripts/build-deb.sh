#!/bin/bash
# Сборка .deb Гига Голоса без debhelper, sudo и сети.
#   bash scripts/build-deb.sh        → build/giga-golos_<версия>_all.deb
# Версия берётся из pisar/__init__.py (__version__). Если есть lintian,
# пакет проверяется: замечания показываются, сборку валят только ошибки (E:).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_ID="io.github.ultrasasha.GigaGolos"
SLUG="giga-golos"
DEB="$REPO/debian"
OUT="$REPO/build"

VERSION="$(sed -n 's/^__version__ *= *["'\'']\([^"'\'']*\)["'\''].*/\1/p' "$REPO/pisar/__init__.py")"
[ -n "$VERSION" ] || { echo "нет __version__ в pisar/__init__.py" >&2; exit 1; }
NAME="${SLUG}_${VERSION}_all"
ROOT="$OUT/$NAME"

rm -rf "$ROOT" "$OUT/$NAME.deb"
mkdir -p "$ROOT"
# Пакет собирается из чистых прав: umask сборщика не должен в него попасть.
umask 022

put() {  # put ФАЙЛ КУДА [режим]
    install -D -m "${3:-0644}" "$1" "$ROOT$2"
}

LIB=/usr/lib/$SLUG
echo "── код → $LIB"
# Пакет pisar без тестов и байткода.
while IFS= read -r -d '' f; do
    put "$f" "$LIB/${f#"$REPO"/}"
done < <(find "$REPO/pisar" \( -name __pycache__ -o -name tests -o -name '*.pyc' \) -prune \
             -o -type f -name '*.py' -print0 | sort -z)
for f in giga_core.py pisar.py hotkey.py portal_helper.py uinput.py; do
    put "$REPO/$f" "$LIB/$f"
done
# Команда демону для сочетаний клавиш GNOME (/usr/bin/giga-golos-ctl).
[ -f "$REPO/giga-golos-ctl.py" ] || { echo "нет giga-golos-ctl.py" >&2; exit 1; }
put "$REPO/giga-golos-ctl.py" "$LIB/giga-golos-ctl.py"
# Значки, готовый словарь, список загрузок первого запуска (runtime.json и т. п.).
while IFS= read -r -d '' f; do
    put "$f" "$LIB/${f#"$REPO"/}"
done < <(find "$REPO/assets" -type f ! -name '*.pyc' -print0 | sort -z)
for f in requirements-runtime.txt requirements.txt model.sha256; do
    [ -f "$REPO/$f" ] && put "$REPO/$f" "$LIB/$f"
done
put "$DEB/lib/common.sh" "$LIB/common.sh"

echo "── обёртки → /usr/bin"
for f in giga-golos giga-golos-settings giga-golos-history giga-golos-daemon giga-golos-ctl \
         giga-golos-transcribe; do
    put "$DEB/bin/$f" "/usr/bin/$f" 0755
done

echo "── меню, значки, службы"
for f in "$DEB"/applications/*.desktop; do
    put "$f" "/usr/share/applications/$(basename "$f")"
done
ICONS=/usr/share/icons/hicolor/scalable/apps
put "$REPO/assets/giga-golos.svg" "$ICONS/$APP_ID.svg"
put "$REPO/assets/giga-golos-settings.svg" "$ICONS/$APP_ID.Settings.svg"
put "$DEB/app-$APP_ID@.service" "/usr/lib/systemd/user/app-$APP_ID@.service"
put "$DEB/70-giga-golos-uinput.rules" /usr/lib/udev/rules.d/70-giga-golos-uinput.rules
put "$DEB/modules-load.conf" /usr/lib/modules-load.d/giga-golos.conf

DOC=/usr/share/doc/$SLUG
put "$DEB/copyright" "$DOC/copyright"
mkdir -p "$ROOT$DOC"
# Короткий журнал изменений: dpkg его не требует, но lintian ждёт.
DATE="$(date -R -d "@${SOURCE_DATE_EPOCH:-$(git -C "$REPO" log -1 --format=%ct 2>/dev/null || date +%s)}")"
cat > "$ROOT$DOC/changelog.Debian" <<EOF
$SLUG ($VERSION) unstable; urgency=medium

  * Сборка scripts/build-deb.sh. Гига Голос основан на Гига Писаре и заменяет
    пакет giga-pisar.

 -- UltraSasha <167632608+UltraSasha@users.noreply.github.com>  $DATE
EOF
gzip -9n "$ROOT$DOC/changelog.Debian"
chmod 0644 "$ROOT$DOC/changelog.Debian.gz"

# Случайно попавший байткод и тесты — вон.
find "$ROOT" \( -name __pycache__ -o -name tests \) -type d -prune -exec rm -rf {} +
find "$ROOT" -name '*.pyc' -delete

echo "── DEBIAN"
mkdir -p "$ROOT/DEBIAN"
# Installed-Size, как считает dpkg-gencontrol: сумма размеров файлов в КиБ с округлением вверх.
SIZE="$(find "$ROOT" -path "$ROOT/DEBIAN" -prune -o \( -type f -o -type l \) -printf '%s\n' \
        | awk '{s += int(($1 + 1023) / 1024)} END {print s + 0}')"
sed -e "s/@VERSION@/$VERSION/" -e "s/@INSTALLED_SIZE@/$SIZE/" "$DEB/control.in" > "$ROOT/DEBIAN/control"
chmod 0644 "$ROOT/DEBIAN/control"
for f in postinst prerm postrm; do
    install -m 0755 "$DEB/$f" "$ROOT/DEBIAN/$f"
done
(cd "$ROOT" && find . -path ./DEBIAN -prune -o -type f -printf '%P\0' | sort -z | xargs -0 md5sum) \
    > "$ROOT/DEBIAN/md5sums"
chmod 0644 "$ROOT/DEBIAN/md5sums"

# Каталоги 0755, файлы 0644, исполняемые — только обёртки и скрипты DEBIAN.
find "$ROOT" -type d -exec chmod 0755 {} +

echo "── сборка"
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT/$NAME.deb" >/dev/null
echo "   $OUT/$NAME.deb ($(du -h "$OUT/$NAME.deb" | cut -f1))"

if command -v lintian >/dev/null 2>&1; then
    echo "── lintian"
    REPORT="$(lintian --no-tag-display-limit "$OUT/$NAME.deb" 2>&1 || true)"
    [ -n "$REPORT" ] && echo "$REPORT"
    if echo "$REPORT" | grep -q '^E:'; then
        echo "lintian нашёл ошибки (E:)" >&2
        exit 1
    fi
else
    echo "   lintian не установлен — проверка пропущена"
fi
