#!/usr/bin/env bash
# Lanceur IMHuman : installe les dépendances système (apt / pacman) une seule fois,
# puis démarre l'exécutable (./dist/main/main ou ./main) s'il existe, sinon main.py dans un venv.
# Toutes les options sont transmises : ./lancer.sh --dry-run --show-window --panel --connexion
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

MARQUEUR=".deps_ok"
SUDO=""
[ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1 && SUDO="sudo"

installer_deps_systeme() {
  [ -f "$MARQUEUR" ] && return 0
  echo "[lancer] Installation des dépendances système (une seule fois)…"
  if command -v apt-get >/dev/null 2>&1; then
    $SUDO apt-get update -y
    $SUDO apt-get install -y python3 python3-venv python3-pip python3-tk
  elif command -v pacman >/dev/null 2>&1; then
    $SUDO pacman -Sy --needed --noconfirm python python-pip tk
  else
    echo "[lancer] Gestionnaire de paquets inconnu : installez manuellement Python 3 et Tk." >&2
  fi
  touch "$MARQUEUR"
}

installer_deps_systeme

if ! command -v brave-browser >/dev/null 2>&1 && ! command -v brave >/dev/null 2>&1 && ! command -v brave-browser-stable >/dev/null 2>&1   && ! command -v google-chrome >/dev/null 2>&1 && ! command -v google-chrome-stable >/dev/null 2>&1   && ! command -v chromium-browser >/dev/null 2>&1 && ! command -v chromium >/dev/null 2>&1   && ! command -v firefox >/dev/null 2>&1; then
  echo "[lancer] Aucun navigateur supporté trouvé (brave/chrome/chromium/firefox). Installez-en un puis relancez." >&2
  exit 1
fi

# 1) Exécutable PyInstaller déjà compilé
for exe in ./dist/main/main ./main; do
  if [ -x "$exe" ] && [ ! -d "$exe" ]; then
    exec "$exe" "$@"
  fi
done

# 2) Sinon : main.py dans un environnement virtuel local
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
if [ ! -f .venv/.pip_ok ]; then
  pip install --quiet --upgrade pip
  pip install --quiet playwright playwright-stealth
  touch .venv/.pip_ok
fi
exec python main.py "$@"
