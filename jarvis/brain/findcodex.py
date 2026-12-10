"""Find the Codex CLI even when it isn't on JARVIS's PATH.

A systemd user service (how JARVIS autostarts) gets a minimal PATH, so a `codex` installed with npm/nvm/pnpm, into ~/.local/bin,
or by a distribution package is often invisible to it although it works fine in a terminal. We check PATH first, then the usual
install locations, then the files of any installed package with "codex" in its name.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path


def _is_exe(p: Path) -> bool:
    return p.is_file() and os.access(p, os.X_OK)


def _extra_dirs(home: Path) -> list[Path]:
    fixed = [home / ".local/bin", home / ".codex/bin", home / ".npm-global/bin", home / ".yarn/bin", home / ".bun/bin", home / ".volta/bin",
             home / ".cargo/bin", home / ".local/share/pnpm", Path("/usr/local/bin"), Path("/usr/bin"), Path("/snap/bin"), Path("/opt/codex/bin"), Path("/opt/Codex")]
    globbed: list[str] = []
    for pat in (".nvm/versions/node/*/bin", ".local/share/fnm/node-versions/*/installation/bin", ".asdf/installs/nodejs/*/bin", ".nodenv/versions/*/bin"):
        globbed += sorted(glob.glob(str(home / pat)), reverse=True)   # newest Node first
    return fixed + [Path(g) for g in globbed]


def _package_files() -> list[str]:
    """Files installed by dpkg packages whose name contains "codex" (empty on systems without dpkg)."""
    if not shutil.which("dpkg-query"):
        return []
    try:
        names = subprocess.run(["dpkg-query", "-W", "-f", "${Package}\\n", "*codex*"], capture_output=True, text=True, timeout=10).stdout.split()
        files: list[str] = []
        for n in names[:5]:
            files += subprocess.run(["dpkg-query", "-L", n], capture_output=True, text=True, timeout=10).stdout.splitlines()
        return files
    except (OSError, subprocess.TimeoutExpired):
        return []


def _npm_bin() -> Path | None:
    npm = shutil.which("npm")
    if not npm:
        return None
    try:
        prefix = subprocess.run([npm, "config", "get", "prefix"], capture_output=True, text=True, timeout=8).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(prefix) / "bin" if prefix else None


def find_codex(command: str = "codex", home: Path | None = None) -> str | None:
    if os.sep in command:                               # an explicit path from Settings
        return command if _is_exe(Path(command)) else None
    hit = shutil.which(command)
    if hit:
        return hit
    for d in _extra_dirs(home or Path.home()):
        p = d / command
        if _is_exe(p):
            return str(p)
    for f in _package_files():
        p = Path(f)
        if p.name == command and _is_exe(p):
            return str(p)
    nb = _npm_bin()
    if nb and _is_exe(nb / command):
        return str(nb / command)
    return None
