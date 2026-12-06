#!/usr/bin/env bash
# Install SteamBooster Linux host + tray + desktop icon into ~/.local/share/steambooster
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/steambooster"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Нужна команда: $1" >&2
    exit 1
  }
}

need_cmd python3
need_cmd steam || echo "Предупреждение: команда steam не найдена в PATH (Flatpak/другой путь — ок, если Steam уже стоит)."

echo "==> Установка в $ROOT"
mkdir -p "$ROOT" "$BIN_DIR" "$ROOT/data/configs" "$ROOT/icons" "$APPS_DIR"

FILES=(
  host.py
  tray.py
  booster-framework-1.0.4.js
  booster-checkout-1.0.9.js
  booster-addfunds-1.0.10.js
  booster-rateaccount-1.0.6.js
  requirements.txt
)

for f in "${FILES[@]}"; do
  if [ ! -f "$REPO_DIR/$f" ]; then
    echo "В репозитории нет файла: $f" >&2
    exit 1
  fi
  cp -f "$REPO_DIR/$f" "$ROOT/$f"
done
chmod +x "$ROOT/host.py" "$ROOT/tray.py"

# Launcher
install -m 755 "$REPO_DIR/scripts/steambooster" "$BIN_DIR/steambooster"

# Icons
if [ -d "$REPO_DIR/packaging/icons/hicolor" ]; then
  echo "==> Иконки"
  mkdir -p "$ICONS_DIR"
  cp -a "$REPO_DIR/packaging/icons/hicolor/." "$ICONS_DIR/"
fi
if [ -f "$REPO_DIR/packaging/icons/steambooster.png" ]; then
  cp -f "$REPO_DIR/packaging/icons/steambooster.png" "$ROOT/icons/steambooster.png"
fi

# Desktop entry (menu + optional Desktop folder)
if [ -f "$REPO_DIR/packaging/steambooster.desktop" ]; then
  echo "==> Ярлык приложения"
  # Absolute Icon path fallback for environments that miss hicolor theme lookup
  desk_tmp="$(mktemp)"
  sed "s|^Icon=steambooster$|Icon=$ROOT/icons/steambooster.png|" \
    "$REPO_DIR/packaging/steambooster.desktop" >"$desk_tmp"
  # Prefer themed name when hicolor installed; keep absolute as Comment-safe:
  # Actually use themed name if icon in hicolor, else absolute
  if [ -f "$ICONS_DIR/48x48/apps/steambooster.png" ]; then
    cp -f "$REPO_DIR/packaging/steambooster.desktop" "$APPS_DIR/steambooster.desktop"
  else
    cp -f "$desk_tmp" "$APPS_DIR/steambooster.desktop"
  fi
  rm -f "$desk_tmp"
  chmod 644 "$APPS_DIR/steambooster.desktop"

  for desk in "$HOME/Desktop" "$HOME/Рабочий стол"; do
    if [ -d "$desk" ]; then
      cp -f "$APPS_DIR/steambooster.desktop" "$desk/steambooster.desktop"
      chmod 755 "$desk/steambooster.desktop" 2>/dev/null || chmod 644 "$desk/steambooster.desktop"
      echo "    ярлык: $desk/steambooster.desktop"
    fi
  done
fi

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$ICONS_DIR" 2>/dev/null || true

# Python venv (host deps only; tray uses system python3 + GI)
if [ ! -x "$ROOT/.venv/bin/python" ]; then
  echo "==> Создание venv"
  python3 -m venv "$ROOT/.venv"
fi
echo "==> Зависимости Python"
"$ROOT/.venv/bin/pip" install --upgrade pip >/dev/null
"$ROOT/.venv/bin/pip" install -r "$ROOT/requirements.txt"

# CEF remote debugging markers (native Steam layout)
echo "==> Маркеры CEF remote debugging"
for d in "$HOME/.local/share/Steam" "$HOME/.steam/steam"; do
  mkdir -p "$d" 2>/dev/null || true
  touch "$d/.cef-enable-remote-debugging" 2>/dev/null || true
done

# PATH hint
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    echo
    echo "Добавь в PATH (и в shell rc):"
    echo "  export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac

# Tray dependency hint (no sudo here)
tray_ok=0
python3 - <<'PY' 2>/dev/null && tray_ok=1 || true
import gi
gi.require_version("Gtk", "3.0")
ok = False
for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
    try:
        gi.require_version(ns, "0.1")
        ok = True
        break
    except ValueError:
        pass
raise SystemExit(0 if ok else 1)
PY

cat <<EOF

Готово.

Запуск (без терминала):
  • Меню приложений → SteamBooster
  • или ярлык на рабочем столе (если был каталог Desktop)

В трее (ПКМ):
  • Перезапустить — перезапуск CDP-хоста
  • Выйти — остановить хост и убрать иконку

EOF

if [ "$tray_ok" -eq 1 ]; then
  echo "Трей: OK (AppIndicator найден)."
else
  cat <<'EOF'
Трей: библиотека AppIndicator не найдена. Хост всё равно работает.
Поставь пакеты и снова открой SteamBooster:

  Arch:          sudo pacman -S --needed python-gobject libappindicator
                 # или: libayatana-appindicator
  Debian/Ubuntu: sudo apt install python3-gi gir1.2-appindicator3-0.1
                 # или: gir1.2-ayatanaappindicator3-0.1
  Fedora:        sudo dnf install python3-gobject libappindicator-gtk3
EOF
fi

cat <<EOF

Запасной запуск из терминала:  steambooster
Лог:  tail -f $ROOT/host.log

Остановка: ПКМ по трею → Выйти
  или: pkill -f '$ROOT/host.py'; pkill -f '$ROOT/tray.py'

Документация: README.md в репозитории.
EOF
