# Installing JARVIS on Dean's Windows PC

Windows 10 or 11. Everything is free. About 10 minutes.

## 1. Run the installer

Open PowerShell in this folder and run:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1
```

It installs Python 3.13 with `winget` if it is missing, creates a private environment in `%LOCALAPPDATA%\JARVIS-env`, installs JARVIS with voice and mouse/keyboard support, and runs `jarvis init`. It makes no change outside your user profile and does not need administrator rights.

Python 3.12 or 3.13 is required (speech recognition ships ready-made packages for those). If the installer reports a missing package, install Python 3.13 from python.org and run it again.

## 2. Check the machine

```powershell
jarvis doctor
```

Each line is OK, or `--` with what is missing. Nothing is required except Python itself. Typical results on a fresh PC:

- **Codex CLI: not found.** Optional, see step 4.
- **Speech recognition: pocketsphinx.** Included.
- **Text to speech: Windows SAPI.** Spoken replies use the voices already in Windows.
- **Tailscale: not installed.** Only needed for Alexa and a remote Server Manager.

## 3. Start it

```powershell
jarvis run
```

A JARVIS window opens (Edge or Chrome in its own window). It is signed in automatically; the admin token is in `%APPDATA%\JARVIS\admin.token` and never leaves this PC. Close the window and run `jarvis ui` to reopen it.

To start JARVIS when you sign in to Windows:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\autostart-windows.ps1
```

Remove it later with `... autostart-windows.ps1 -Remove`.

Try: *"system status"*, *"open notepad"*, *"take a screenshot"*, *"how is my computer"*, then hold the **Hold to talk** button (or Space) and say "system status".

## 4. Give JARVIS a ChatGPT brain (optional, free with your ChatGPT account)

JARVIS understands common commands by itself. For open-ended requests it can ask OpenAI's **Codex CLI**, signed in with your existing ChatGPT account. No API key and no model on your PC.

1. Install Node.js LTS (`winget install OpenJS.NodeJS.LTS`), then in a new PowerShell: `npm install -g @openai/codex`.
2. Run `codex login` and choose **Sign in with ChatGPT**.
3. Restart JARVIS. Settings → "What works right now" shows ChatGPT understanding as working.

Codex runs read-only, planning only. JARVIS validates its plan against the action list and the risk rules; sensitive steps still ask you first. Plans that arrive from Alexa are read back and need a spoken yes.

## 5. What JARVIS may touch

- **Files:** only inside the folders in *Settings → allowed roots* (default: `%APPDATA%\JARVIS\files`). Add folders there, one per line.
- **Programs:** names JARVIS knows plus anything you add under *app aliases*, e.g. `{"spotify": "spotify.exe"}`.
- **Sensitive actions** (closing programs, typing, installing, moving files, most shell commands) show an approval banner. Approve or deny with one click.
- **Destructive actions** (deleting files, risky shell commands) can only be approved on this desktop, never by voice or Alexa.
- **Emergency stop** (top right, always visible) kills running work and blocks new work until you press Reset.

## 6. Voice

- **Push to talk:** hold the button or Space while the Console is open.
- **"Hey JARVIS":** *Settings → wake word on*, Save, then tick **Listen for "Hey JARVIS"** on the Console. The microphone is open only while that box is ticked. All speech processing is local.
- **Speech engine:** PocketSphinx understands a fixed list of commands (open/close an app, system status, and so on) and is the default. For free-form dictation install Vosk: `pip install vosk`, download a small English model from the Vosk site, unzip it, and set *vosk model path* in Settings. Vosk support is implemented but could not be tested here.
- Speakers can feed back into the microphone. Use headphones or lower the volume if JARVIS keeps interrupting itself.

## 7. Remote Ubuntu computers and Server Manager

See [INSTALL-AIDEN.md](INSTALL-AIDEN.md) and [SERVER-MANAGER-BRIDGE.md](SERVER-MANAGER-BRIDGE.md). Alexa: [ALEXA-SETUP.md](ALEXA-SETUP.md).

## Updating and uninstalling

Update: `git pull`, then re-run `install-windows.ps1`. Uninstall: remove the autostart entry, delete `%LOCALAPPDATA%\JARVIS-env`, and delete `%APPDATA%\JARVIS` if you want your data gone too.
