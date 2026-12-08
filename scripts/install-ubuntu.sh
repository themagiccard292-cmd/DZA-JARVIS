#!/usr/bin/env bash
# Installs JARVIS for the current user on Ubuntu/Debian. Only the optional apt step uses sudo, and it asks first.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
env_dir="${JARVIS_ENV:-$HOME/.local/share/jarvis-env}"

command -v python3 >/dev/null || { echo "python3 is required (sudo apt install python3 python3-venv)"; exit 1; }
python3 - <<'PY' || { echo "Python 3.11 or newer is required."; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY

need=()
python3 -c "import venv, ensurepip" 2>/dev/null || need+=(python3-venv)
command -v espeak-ng >/dev/null || need+=(espeak-ng)
python3 -c "import tkinter" 2>/dev/null || need+=(python3-tk)
if ((${#need[@]})); then
  echo "Optional system packages: ${need[*]}  (venv, spoken replies, mouse/keyboard control)"
  a=n; read -r -p "Install them with sudo apt? [y/N] " a || a=n
  if [[ "$a" =~ ^[Yy]$ ]]; then sudo apt-get update && sudo apt-get install -y "${need[@]}"; fi
fi

python3 -m venv "$env_dir"
"$env_dir/bin/pip" install --upgrade pip
"$env_dir/bin/pip" install -e "$repo[voice,control]"
"$env_dir/bin/jarvis" init
echo
echo "Installed. Next:"
echo "  $env_dir/bin/jarvis doctor"
echo "  $env_dir/bin/jarvis run --no-ui      # UI: http://127.0.0.1:8765 (token in ~/.jarvis/admin.token)"
