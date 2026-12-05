#!/usr/bin/env bash
# One-shot: auth gh (if needed), create public repo, push main.
# Run in your own terminal:  ./scripts/publish-github.sh
set -euo pipefail

cd "$(dirname "$0")/.."
export PATH="${HOME}/.local/bin:${PATH}"

if ! command -v gh >/dev/null 2>&1; then
  echo "Ставлю gh CLI в ~/.local/bin …"
  tmp="$(mktemp -d)"
  ver="$(curl -fsSL https://api.github.com/repos/cli/cli/releases/latest | python3 -c 'import sys,json; print(json.load(sys.stdin)["tag_name"])')"
  curl -fsSL -o "$tmp/gh.tgz" "https://github.com/cli/cli/releases/download/${ver}/gh_${ver#v}_linux_amd64.tar.gz"
  tar -xzf "$tmp/gh.tgz" -C "$tmp"
  install -m 755 "$tmp"/gh_*/bin/gh "${HOME}/.local/bin/gh"
  rm -rf "$tmp"
fi

if ! gh auth status -h github.com >/dev/null 2>&1; then
  echo "Нужен вход в GitHub (откроется браузер / device code)…"
  gh auth login --hostname github.com --git-protocol ssh --web --skip-ssh-key
fi

OWNER="$(gh api user --jq .login)"
REPO="${OWNER}/steambooster-linux"
echo "Репозиторий: https://github.com/${REPO}"

if gh repo view "$REPO" >/dev/null 2>&1; then
  echo "Репозиторий уже есть — пушу main…"
else
  gh repo create steambooster-linux --public --source=. --remote=origin --description "Unofficial SteamBooster Linux CDP host"
fi

git push -u origin main
echo
echo "Готово: https://github.com/${REPO}"
echo "Установка для других:"
echo "  git clone https://github.com/${REPO}.git && cd steambooster-linux && ./install.sh"
