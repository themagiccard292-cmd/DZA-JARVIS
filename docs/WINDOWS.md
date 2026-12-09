# Windows (experimental, not the target)

JARVIS is built for **Linux** ([INSTALL.md](INSTALL.md)). The code has Windows paths (PowerShell, `winget`, `taskkill`, SAPI speech, Edge window), but nothing Windows-specific has been run or tested. All of that code is only unit-tested as the command lines it would produce. Treat it as a starting point, not a supported platform.

If you still want to try it:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\install.ps1
jarvis doctor
jarvis run
```

The script installs Python 3.13 with `winget` if needed, creates `%LOCALAPPDATA%\JARVIS-env`, installs JARVIS, and puts `jarvis` on your PATH (open a new PowerShell afterwards). Data lives in `%APPDATA%\JARVIS`. For start-at-login: `scripts\windows\autostart.ps1` (remove with `-Remove`).

Known gaps: no voice or screenshot testing on Windows, Vosk untested, hardening notes in [SECURITY.md](SECURITY.md) are Linux-oriented. Windows wheels for every dependency were confirmed to exist for Python 3.12 and 3.13.
