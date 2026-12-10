# Installing JARVIS on Linux

JARVIS is built for a Linux desktop. Ubuntu/Debian is the reference. The package-install commands for Fedora (dnf), Arch (pacman) and openSUSE (zypper) are built and unit-tested as command lines but have not been run on those systems. Everything is free. About 10 minutes.

You need: Python 3.11 or newer, and a Chromium-family browser (Chrome, Chromium, Edge, Brave) for the JARVIS window. Firefox works too, but opens JARVIS as a normal tab.

## 1. Install

```bash
git clone <this repository> && cd DZA-JARVIS
bash scripts/install.sh
```

The script, step by step (it asks before anything that needs `sudo`):

1. Offers the system packages JARVIS can use: `espeak-ng` (spoken replies), `python3-tk` (mouse and keyboard control), `python3-venv`, and `gnome-screenshot` if you are on Wayland with no screenshot tool.
2. Creates a Python environment in `~/.local/share/jarvis-env` and installs JARVIS with voice and input support.
3. Puts `jarvis` in `~/.local/bin`, adds a **JARVIS** entry to your applications menu, and runs `jarvis init` (creates `~/.jarvis`, your admin token, and an SSH key).
4. Asks whether to start JARVIS when you log in (a systemd *user* service, no root). Use `--autostart` or `--no-autostart` to skip the question.

Options: `--system-packages` / `--no-system-packages`, and `JARVIS_ENV=/some/path` to change where the environment goes.

## 2. Check this machine

```bash
jarvis doctor
```

Each line is `[OK]`, or `[--]` with what is missing. Only Python is required. Read these two lines carefully:

| Line | What it means |
|---|---|
| **Desktop session: wayland / x11 / headless** | decides what JARVIS can do on screen, see the table below |
| **Installing software** | whether JARVIS can install packages (step 6) |

### X11 or Wayland?

Ubuntu and Fedora log you into **Wayland** by default. Wayland deliberately stops programs from taking screenshots or moving your mouse on their own, so JARVIS handles the two cases differently:

| | X11 (Xorg) | Wayland |
|---|---|---|
| Window, status, files, shell, apps, voice, Alexa, Server Manager | works | works |
| Screenshots | built in | needs your desktop's own tool: `gnome-screenshot` (GNOME), `spectacle` (KDE), `grim` (Sway, Hyprland). GNOME may show a one-time permission prompt |
| Mouse and keyboard control | works | **not possible.** JARVIS says so instead of pretending. To use it, pick **Ubuntu on Xorg** from the gear icon on the login screen |

## 3. Start it

```bash
jarvis run
```

JARVIS opens in its own window, already signed in. The admin token lives in `~/.jarvis/admin.token` (readable only by you) and never leaves this machine. Close the window any time; run `jarvis ui` or use the menu entry to reopen it. With the autostart service, JARVIS is already running at login, and `jarvis ui` just opens the window.

Try: *"system status"*, *"open firefox"*, *"take a screenshot"*, *"how is my computer"*, then hold **Hold to talk** (or Space) and say "system status".

Service commands: `systemctl --user status jarvis`, `journalctl --user -u jarvis -f`, `systemctl --user disable --now jarvis`.

## 4. Give JARVIS a ChatGPT brain (optional, uses your ChatGPT account)

JARVIS understands everyday commands by itself. For open-ended requests it can ask OpenAI's **Codex CLI**, signed in with your ChatGPT account. No API key and no model on your machine.

1. Install Codex. Either the standalone installer (`curl -fsSL https://chatgpt.com/codex/install.sh | sh`) or npm with a user-owned prefix (`npm install -g @openai/codex`). Don't use `sudo npm`. See [OpenAI's Codex CLI page](https://developers.openai.com/codex/cli/).
2. `codex login`, choose **Sign in with ChatGPT**. On a machine without a browser use `codex login --device-auth`.
3. Check: `codex login status`, then Settings in JARVIS → **What works right now** should show *ChatGPT understanding: working*. JARVIS asks the CLI whether it is signed in; it never reads Codex's login files.

Codex only plans, read-only. JARVIS validates its plan against the action list and the risk rules; sensitive steps still ask you first. Plans that arrive from Alexa are read back and need a spoken yes.

## 5. What JARVIS may touch

- **Files:** only inside *Settings → allowed roots* (default `~/.jarvis/files`). Add folders there, one per line. Deleting moves files to `~/.jarvis/trash`.
- **Programs:** common names are built in and pick whatever is installed (*terminal* → gnome-terminal, konsole, xfce4-terminal…; *files* → nautilus, dolphin, thunar…). Flatpak and Snap apps are found through their desktop launchers, so "open spotify" works if it is installed either way. Add your own under *app aliases*, e.g. `{"notes": "obsidian"}`.
- **Sensitive actions** (closing programs, typing, installing, moving files, most shell commands) show an approval banner: one click. **Destructive actions** (deleting, `rm -rf`, `shutdown`…) can only be approved on the desktop, never by voice or Alexa.
- JARVIS never closes itself or the program that started it, however a request is worded.
- **Emergency stop** (top right, always visible) kills running work and blocks new work until you press Reset.

## 6. Installing software

"Install htop" runs your package manager (apt, dnf, pacman or zypper). That needs administrator rights, and JARVIS never sees your password. Two ways, in order of preference:

1. **A system dialog (default on a desktop).** JARVIS runs the install through `pkexec`, so your desktop shows its normal "authentication required" window. Nobody can install anything unless you type your password there. If you aren't at the machine (for example the request came from Alexa), it simply times out and nothing is installed.
2. **Passwordless sudo, only if you choose it.** If `sudo -n true` already works for you, JARVIS uses it. Be aware that passwordless `apt-get` is effectively full root access for anything that can run it. JARVIS still asks for your approval first, but you are widening what a compromised JARVIS could do, so prefer option 1.

`jarvis doctor` shows which one applies.

## 7. Voice

- **Push to talk:** hold the button, or Space, on the Console.
- **"Hey JARVIS":** *Settings → wake word on*, Save, then tick **Listen for "Hey JARVIS"** on the Console. The microphone is only open while that box is ticked. All speech processing is local.
- **Microphone:** captured by the browser window, so PulseAudio and PipeWire both work. If the browser asks for permission, allow it. If nothing is heard, pick the right input device in your desktop sound settings.
- **Speech engine:** PocketSphinx (included) can only match a fixed list of commands, so on a real microphone it may force ordinary speech or background noise into one of them (for example a random "taking a screenshot"). Run **`jarvis voice-setup`** once: it installs Vosk and downloads its small English model (~40 MB) into `~/.jarvis/voice`, and JARVIS then understands normal speech and ignores what it doesn't recognise. Restart JARVIS afterwards (`jarvis doctor` shows which engine is active). Vosk with a real model has not been tested by the developers yet.
- **Spoken replies:** `espeak-ng` (robotic but offline) or `spd-say` from speech-dispatcher. Use headphones if JARVIS interrupts itself when it hears its own voice.

## 8. Alexa, Server Manager, remote Ubuntu

- Alexa: [ALEXA-SETUP.md](ALEXA-SETUP.md)
- Server Manager (Aiden's side): [INSTALL-AIDEN.md](INSTALL-AIDEN.md), [SERVER-MANAGER-BRIDGE.md](SERVER-MANAGER-BRIDGE.md)

## Update and uninstall

Update: `git pull && bash scripts/install.sh --no-autostart`. Uninstall: `systemctl --user disable --now jarvis; rm -rf ~/.local/share/jarvis-env ~/.local/bin/jarvis ~/.config/systemd/user/jarvis.service ~/.local/share/applications/jarvis.desktop`, and `rm -rf ~/.jarvis` if you also want your data gone.
