"""Pure builders for OS commands (no execution). Unit-testable for both platforms from any OS.

User-controlled strings are NEVER interpolated into a command line: they travel in environment
variables (PowerShell) or argv entries, so there is no shell-injection surface.
"""
from __future__ import annotations

import re
import sys

IS_WINDOWS = sys.platform.startswith("win")

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+\-]{0,63}$")
PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{0,79}$")
URL_RE = re.compile(r"^https?://[^\s\"'<>`|&;]{1,500}$")

DEFAULT_ALIASES_WINDOWS = {
    "notepad": "notepad.exe", "calculator": "calc.exe", "paint": "mspaint.exe", "file explorer": "explorer.exe",
    "explorer": "explorer.exe", "chrome": "chrome.exe", "edge": "msedge.exe", "firefox": "firefox.exe",
    "task manager": "taskmgr.exe", "terminal": "wt.exe", "powershell": "powershell.exe", "vs code": "code",
    "code": "code", "spotify": "spotify.exe", "word": "winword.exe", "excel": "excel.exe",
}
from .linuxenv import LINUX_ALIASES as DEFAULT_ALIASES_LINUX  # noqa: E402  (candidates separated by '|')

DANGEROUS = re.compile(
    r"(\brm\s+(-[a-z]*r[a-z]*|-[a-z]*f[a-z]*)\b|\bmkfs\b|\bdd\s+if=|\bformat\b\s+[a-z]:|\bdel\b.*\s/[sq]\b|"
    r"remove-item.*-recurse|\bshutdown\b|\breboot\b|\bhalt\b|\bpoweroff\b|stop-computer|restart-computer|"
    r"\bdiskpart\b|\bcipher\s+/w|reg\s+delete|>\s*/dev/sd|:\(\)\s*\{|\bchmod\s+-R\s+0?777\s+/|\buserdel\b|\bsudo\s+rm\b)",
    re.I)


def aliases(platform_is_windows: bool, custom: dict[str, str] | None = None) -> dict[str, str]:
    base = dict(DEFAULT_ALIASES_WINDOWS if platform_is_windows else DEFAULT_ALIASES_LINUX)
    base.update({k.lower(): v for k, v in (custom or {}).items()})
    return base


def resolve_app(exe: str, windows: bool = IS_WINDOWS, which=None) -> str | None:
    """Linux: turn 'gnome-calculator|kcalc' into the first installed candidate. Windows: unchanged."""
    if windows:
        return exe
    import shutil
    from .linuxenv import resolve_candidate
    return resolve_candidate(exe, which or shutil.which)


def classify_shell(command: str) -> str:
    return "destructive" if DANGEROUS.search(command) else "sensitive"


def shell_argv(kind: str, command: str, windows: bool = IS_WINDOWS) -> list[str]:
    kind = (kind or ("powershell" if windows else "bash")).lower()
    if windows:
        if kind in ("powershell", "pwsh"):
            return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command]
        if kind == "cmd":
            return ["cmd.exe", "/d", "/s", "/c", command]
    else:
        if kind in ("bash", "sh"):
            return [kind, "-c", command]
        if kind in ("powershell", "pwsh"):
            return ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
    raise ValueError(f"shell '{kind}' is not available on this platform")


def open_app(target: str, windows: bool = IS_WINDOWS) -> tuple[list[str], dict[str, str]]:
    """Returns (argv, extra_env). Target is passed via env var on Windows (no quoting issues)."""
    if windows:
        return (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "Start-Process -FilePath $env:JARVIS_TARGET"], {"JARVIS_TARGET": target})
    if URL_RE.match(target):
        return (["xdg-open", target], {})
    return ([target], {})


def close_app(name: str, force: bool = False, windows: bool = IS_WINDOWS) -> list[str] | None:
    """Windows uses taskkill (graceful unless force). On Linux returns None: use psutil."""
    if not NAME_RE.match(name):
        raise ValueError("invalid application name")
    if windows:
        exe = name if name.lower().endswith(".exe") else name + ".exe"
        argv = ["taskkill", "/IM", exe]
        if force:
            argv.append("/F")
        return argv
    return None


def install_argv(package: str, update: bool = False, windows: bool = IS_WINDOWS, *, manager: str = "apt",
                 escalate: tuple[str, ...] | list[str] = ("sudo", "-n")) -> list[str]:
    """One command for installing/upgrading `package`. Linux: privilege prefix + package manager (see linuxenv)."""
    if not PKG_RE.match(package):
        raise ValueError("invalid package name")
    if windows:
        verb = "upgrade" if update else "install"
        return ["winget", verb, "--id", package, "-e", "--silent",
                "--accept-package-agreements", "--accept-source-agreements"]
    from .linuxenv import pkg_argv
    return list(escalate) + pkg_argv(manager, package, update=update)[0]


def update_all_argv(windows: bool = IS_WINDOWS, *, manager: str = "apt",
                    escalate: tuple[str, ...] | list[str] = ("sudo", "-n")) -> list[list[str]]:
    """Commands to run in order."""
    if windows:
        return [["winget", "upgrade", "--all", "--silent", "--accept-package-agreements", "--accept-source-agreements"]]
    from .linuxenv import pkg_argv
    return [list(escalate) + c for c in pkg_argv(manager, None)]


def tts_argv(text: str, windows: bool = IS_WINDOWS, which=None) -> tuple[list[str], dict[str, str]] | None:
    """Speech command; text rides in an env var / argv entry. None if no engine is available."""
    import shutil
    which = which or shutil.which
    if windows:
        script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  "$s.Speak($env:JARVIS_SAY)")
        return (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], {"JARVIS_SAY": text})
    for exe in ("espeak-ng", "espeak"):
        path = which(exe)
        if path:
            return ([path, "--", text], {})
    path = which("spd-say")
    if path:
        return ([path, "-w", "--", text], {})
    return None
