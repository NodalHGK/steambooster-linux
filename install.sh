#!/usr/bin/env bash
# Install SteamBooster Linux host into ~/.local/share/steambooster
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/steambooster"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Нужна команда: $1" >&2
    exit 1
  }
}

need_cmd python3
need_cmd steam || echo "Предупреждение: команда steam не найдена в PATH (Flatpak/другой путь — ок, если Steam уже стоит)."

echo "==> Установка в $ROOT"
mkdir -p "$ROOT" "$BIN_DIR" "$ROOT/data/configs"

FILES=(
  host.py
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
chmod +x "$ROOT/host.py"

# Launcher
install -m 755 "$REPO_DIR/scripts/steambooster" "$BIN_DIR/steambooster"

# Python venv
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

cat <<EOF

Готово.

Запуск:
  1. Полностью закрой Steam (если был открыт без CDP).
  2. steambooster
  3. Дождись строк «CDP» / «injected» в логе:
       tail -f $ROOT/host.log
  4. В Steam должны появиться кнопки Booster (Пополнить и др.).

Остановка:
  pkill -f '$ROOT/host.py'

Документация: README.md в репозитории.
EOF
