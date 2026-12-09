"""Linux desktop environment detection and the command builders that depend on it. Pure functions: testable anywhere.

Why this exists: modern Ubuntu/Fedora desktops default to Wayland, where X11-based screen capture returns a
black image and mouse/keyboard injection cannot reach real windows. JARVIS reports that honestly instead of
pretending, and uses the compositor's own screenshot tool when one is installed.
"""
from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Mapping

Which = Callable[[str], str | None]


def _which(which: Which | None) -> Which:
    """Resolved at call time (not as a default argument) so tests can substitute shutil.which."""
    return which or shutil.which


def session(env: Mapping[str, str] | None = None) -> dict:
    """{'kind': 'wayland'|'x11'|'headless', 'desktop': 'GNOME'|...}. Wayland wins when both are present (XWayland)."""
    env = os.environ if env is None else env
    stype = (env.get("XDG_SESSION_TYPE") or "").lower()
    if env.get("WAYLAND_DISPLAY") or stype == "wayland":
        kind = "wayland"
    elif env.get("DISPLAY"):
        kind = "x11"
    else:
        kind = "headless"
    return {"kind": kind, "desktop": env.get("XDG_CURRENT_DESKTOP") or ""}


def screenshot_commands(kind: str, path: str, which: Which | None = None) -> list[list[str]]:
    """Fallback commands (first success wins), after the built-in X11 grabber has been tried on X11."""
    cands: list[tuple[str, list[str]]]
    if kind == "wayland":
        cands = [("grim", ["grim", path]), ("gnome-screenshot", ["gnome-screenshot", "-f", path]),
                 ("spectacle", ["spectacle", "-b", "-n", "-f", "-o", path])]
    elif kind == "x11":
        cands = [("scrot", ["scrot", "-o", path]), ("gnome-screenshot", ["gnome-screenshot", "-f", path]),
                 ("import", ["import", "-window", "root", path])]
    else:
        return []
    w = _which(which)
    return [argv for exe, argv in cands if w(exe)]


def screenshot_hint(kind: str) -> str:
    if kind == "wayland":
        return ("You're on a Wayland desktop, so JARVIS needs the desktop's own screenshot tool. "
                "Install one: GNOME: sudo apt install gnome-screenshot, KDE: spectacle, Sway/Hyprland: grim.")
    if kind == "headless":
        return "There is no graphical session for JARVIS to capture (no DISPLAY or WAYLAND_DISPLAY)."
    return "Install scrot (sudo apt install scrot) or check that DISPLAY points at your screen."


def input_support(kind: str) -> tuple[bool, str]:
    if kind == "x11":
        return True, "X11 session: mouse and keyboard control available"
    if kind == "wayland":
        return False, ("Mouse and keyboard control needs an X11 session. Wayland doesn't allow apps to inject input. "
                       "On the login screen choose 'Ubuntu on Xorg' (gear icon), then restart JARVIS.")
    return False, "There is no graphical session, so there is no mouse or keyboard to control."


# ------------------------------------------------------------------ launching apps
LINUX_ALIASES: dict[str, str] = {   # name -> first installed candidate wins ("a|b|c")
    "firefox": "firefox", "chrome": "google-chrome|google-chrome-stable|chromium|chromium-browser",
    "browser": "firefox|google-chrome|chromium|chromium-browser",
    "terminal": "gnome-terminal|konsole|xfce4-terminal|kitty|alacritty|x-terminal-emulator",
    "calculator": "gnome-calculator|kcalc|galculator|mate-calc|xcalc",
    "text editor": "gnome-text-editor|gedit|kate|mousepad|xed",
    "files": "nautilus|dolphin|thunar|nemo|pcmanfm", "file manager": "nautilus|dolphin|thunar|nemo|pcmanfm",
    "vs code": "code|codium", "code": "code|codium", "spotify": "spotify", "settings":
    "gnome-control-center|systemsettings|xfce4-settings-manager", "system monitor": "gnome-system-monitor|ksysguard|htop",
}


def resolve_candidate(value: str, which: Which | None = None) -> str | None:
    w = _which(which)
    for cand in value.split("|"):
        if w(cand):
            return cand
    return None


def desktop_dirs(env: Mapping[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    home = env.get("HOME") or os.path.expanduser("~")
    data_home = env.get("XDG_DATA_HOME") or os.path.join(home, ".local/share")
    dirs = [data_home] + (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    dirs += ["/var/lib/flatpak/exports/share", os.path.join(home, ".local/share/flatpak/exports/share"),
             "/var/lib/snapd/desktop"]
    seen, out = set(), []
    for d in dirs:
        a = os.path.join(d, "applications")
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


def find_desktop_entry(name: str, dirs: list[str] | None = None) -> str | None:
    """Desktop-file id (without .desktop) for an installed Flatpak/Snap/native app, matched on id or Name=."""
    want = name.strip().lower()
    if not want:
        return None
    for d in dirs if dirs is not None else desktop_dirs():
        try:
            files = sorted(os.listdir(d))
        except OSError:
            continue
        for f in files:
            if not f.endswith(".desktop"):
                continue
            stem = f[:-8]
            if stem.lower() == want or stem.lower().split(".")[-1] == want:
                return stem
        for f in files:
            if not f.endswith(".desktop"):
                continue
            try:
                with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                    head = fh.read(4000)
            except OSError:
                continue
            if "NoDisplay=true" in head:
                continue
            for line in head.splitlines():
                if line.startswith("Name=") and line[5:].strip().lower() == want:
                    return f[:-8]
    return None


# ------------------------------------------------------------------ installing software
def pkg_manager(which: Which | None = None) -> str | None:
    w = _which(which)
    for m, exe in (("apt", "apt-get"), ("dnf", "dnf"), ("pacman", "pacman"), ("zypper", "zypper")):
        if w(exe):
            return m
    return None


def escalation(sudo_nopasswd: bool, graphical: bool, which: Which | None = None) -> list[str] | None:
    """How to get root for a package change without ever typing a password into JARVIS.
    Passwordless sudo if the user set it up; otherwise pkexec, which shows the system's own password dialog."""
    w = _which(which)
    if w("sudo") and sudo_nopasswd:
        return ["sudo", "-n"]
    if w("pkexec") and graphical:
        return ["pkexec"]
    return None


def pkg_argv(manager: str, package: str | None, *, update: bool = False) -> list[list[str]]:
    """Commands (without the privilege prefix), run in order. package=None means upgrade everything."""
    if manager == "apt":
        base = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get"]
        if package is None:
            return [base + ["update"], base + ["upgrade", "-y"]]
        return [base + ["install"] + (["--only-upgrade"] if update else []) + ["-y", package]]
    if manager == "dnf":
        if package is None:
            return [["dnf", "upgrade", "-y"]]
        return [["dnf", "upgrade" if update else "install", "-y", package]]
    if manager == "pacman":
        if package is None:
            return [["pacman", "-Syu", "--noconfirm"]]
        return [["pacman", "-S", "--noconfirm", "--needed", package]]
    if manager == "zypper":
        if package is None:
            return [["zypper", "--non-interactive", "update"]]
        return [["zypper", "--non-interactive", "update" if update else "install", package]]
    raise ValueError(f"unsupported package manager {manager}")


def package_help(manager: str | None, have_sudo: bool, have_pkexec: bool) -> str:
    if manager is None:
        return "No supported package manager found (apt, dnf, pacman, zypper)."
    if not have_pkexec and not have_sudo:
        return "Neither sudo nor pkexec is installed."
    return ("Installing needs administrator rights and JARVIS never handles your password. Either use a desktop session "
            "with a polkit agent (a system password dialog will appear), or allow passwordless sudo for the package "
            "manager yourself. See docs/INSTALL.md, 'Installing software'.")
