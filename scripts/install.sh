#!/usr/bin/env bash
# Installs JARVIS for the current Linux user. Nothing here needs root except the optional system packages,
# and that step asks first.
#
#   bash scripts/install.sh [--autostart | --no-autostart] [--system-packages | --no-system-packages]
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
env_dir="${JARVIS_ENV:-$HOME/.local/share/jarvis-env}"
autostart=ask; syspkgs=ask
for a in "$@"; do
  case "$a" in
    --autostart) autostart=yes ;;            --no-autostart) autostart=no ;;
    --system-packages) syspkgs=yes ;;        --no-system-packages) syspkgs=no ;;
    -h|--help) sed -n '2,6p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

ask() {  # ask "question" -> 0 for yes; a closed stdin or empty answer means no
  local a=n; read -r -p "$1 [y/N] " a || a=n; [[ "$a" =~ ^[Yy]$ ]]
}

command -v python3 >/dev/null || { echo "python3 is required (Ubuntu: sudo apt install python3 python3-venv)"; exit 1; }
python3 - <<'PY' || { echo "Python 3.11 or newer is required."; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY

# ---- optional system packages (what the Python packages can't provide)
need=()
python3 -c "import venv, ensurepip" 2>/dev/null || need+=(python3-venv)
command -v espeak-ng >/dev/null || command -v spd-say >/dev/null || need+=(espeak-ng)       # spoken replies
python3 -c "import tkinter" 2>/dev/null || need+=(python3-tk)                                # mouse/keyboard control
command -v gcc >/dev/null || need+=(build-essential python3-dev)                             # pocketsphinx (voice) is compiled on newer Python versions
if [[ "${XDG_SESSION_TYPE:-}" == wayland ]] && ! command -v grim >/dev/null && ! command -v gnome-screenshot >/dev/null \
   && ! command -v spectacle >/dev/null; then
  need+=(gnome-screenshot)                                                                  # screenshots on Wayland (GNOME)
fi
if ((${#need[@]})); then
  echo "System packages JARVIS would like: ${need[*]}"
  if ! command -v apt-get >/dev/null; then
    echo "This isn't an apt system; install the equivalents with your package manager."
  elif [[ $syspkgs == yes ]] || { [[ $syspkgs == ask ]] && ask "Install them with sudo apt?"; }; then
    sudo apt-get update && sudo apt-get install -y "${need[@]}"
  fi
fi

# ---- Python environment
python3 -m venv "$env_dir"
"$env_dir/bin/pip" install --upgrade pip
"$env_dir/bin/pip" install -e "$repo[voice,control]"
mkdir -p "$HOME/.local/bin"
ln -sf "$env_dir/bin/jarvis" "$HOME/.local/bin/jarvis"
"$env_dir/bin/jarvis" init

# ---- application menu entry (opens the window; JARVIS itself runs in the background)
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
sed "s|%h/.local/share/jarvis-env|$env_dir|" "$repo/scripts/jarvis.desktop" > "$apps/jarvis.desktop"

# ---- start on login (systemd user service)
if [[ $autostart == yes ]] || { [[ $autostart == ask ]] && ask "Start JARVIS automatically when you log in?"; }; then
  unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
  mkdir -p "$unit_dir"
  sed "s|%h/.local/share/jarvis-env|$env_dir|" "$repo/scripts/jarvis.service" > "$unit_dir/jarvis.service"
  if systemctl --user daemon-reload 2>/dev/null && systemctl --user enable --now jarvis 2>/dev/null; then
    echo "JARVIS will now start when you log in. Logs: journalctl --user -u jarvis -f"
  else
    echo "Wrote $unit_dir/jarvis.service but could not start it (no systemd user session here)."
    echo "On your desktop run: systemctl --user daemon-reload && systemctl --user enable --now jarvis"
  fi
fi

echo
echo "Installed. Next:"
echo "  jarvis doctor      # what works on this machine (open a new terminal if 'jarvis' isn't found)"
echo "  jarvis run         # start JARVIS and open its window"
echo "  jarvis voice-setup # recommended: better speech recognition (stops mishearing / random commands)"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "  (add ~/.local/bin to your PATH, or run $env_dir/bin/jarvis)";; esac
