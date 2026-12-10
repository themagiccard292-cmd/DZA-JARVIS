from __future__ import annotations

import warnings

warnings.filterwarnings("ignore", category=Warning, module=r"asyncssh.*")   # DSA deprecation notices from asyncssh's own import

import argparse
import asyncio
import shutil
import socket
import sys

from . import __version__
from .config import Config


def cmd_init(cfg: Config, a) -> int:
    from .runtime import build, ensure_admin_token
    cfg.ensure_dirs()
    if not cfg.config_path.exists():
        cfg.save()
    core, voice, skill = build(cfg)
    ensure_admin_token(cfg, core)
    pub = core.remote.ensure_keypair()
    print(f"JARVIS home: {cfg.home}\nConfig: {cfg.config_path}\nAuthorized file folder: {cfg.files_dir}")
    print(f"\nJARVIS's SSH public key (add to ~/.ssh/authorized_keys on remote Ubuntu machines you authorize):\n  {pub}")
    print("\nNext: `jarvis doctor`, then `jarvis run`.")
    return 0


def cmd_doctor(cfg: Config, a) -> int:
    from .runtime import build, find_browser
    from .voice.stt import pick_engine
    from .voice.tts import TTS
    core, voice, skill = build(cfg)
    rows = []

    def row(name, ok, detail, required=False):
        rows.append((name, ok, detail, required))
    row("Python", sys.version_info >= (3, 11), sys.version.split()[0], True)
    ok, why = core.brain.codex.refresh()
    row("Codex CLI (ChatGPT brain)", ok, why + (f" [{core.brain.codex.exe()}]" if core.brain.codex.exe() else ""))
    eng, st = pick_engine(cfg, [])
    row("Speech recognition", eng is not None, st)
    tok, tw = TTS().available()
    row("Text to speech", tok, tw)
    row("Desktop window browser (Chrome/Chromium/Edge)", bool(find_browser()), find_browser() or "none found; the UI will open as a tab in your default browser (Firefox works, as a tab)")
    if not sys.platform.startswith("win"):
        from . import linuxenv as L
        sess = L.session()
        kind = sess["kind"]
        row("Desktop session", kind != "headless", f"{kind}{' (' + sess['desktop'] + ')' if sess['desktop'] else ''}"
            + ("" if kind != "headless" else ": no DISPLAY/WAYLAND_DISPLAY, so no window, screenshots or mouse/keyboard"))
        shot = L.screenshot_commands(kind, "x.png") if kind == "wayland" else []
        if kind == "wayland":
            row("Screenshots", bool(shot), shot[0][0] if shot else L.screenshot_hint("wayland"))
        elif kind == "x11":
            row("Screenshots", True, "built-in X11 capture")
        ok_in, why_in = L.input_support(kind)
        tk = True
        try:
            import tkinter  # noqa: F401  (pyautogui needs it on Linux)
        except Exception:
            tk = False
        row("Mouse and keyboard control", ok_in and tk, why_in if not ok_in else ("X11 session" if tk else "install python3-tk (sudo apt install python3-tk)"))
        mgr = L.pkg_manager()
        sudo_ok = False
        if shutil.which("sudo"):
            import subprocess
            sudo_ok = subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0
        esc = L.escalation(sudo_ok, kind != "headless")
        row("Installing software", bool(mgr and esc),
            f"{mgr}, via {'passwordless sudo' if esc == ['sudo', '-n'] else 'a pkexec password dialog'}" if mgr and esc
            else L.package_help(mgr, bool(shutil.which("sudo")), bool(shutil.which("pkexec"))))
    row("SSH key for remote Ubuntu", core.remote.key_path.exists(), str(core.remote.key_path))
    row("Alexa skill ID configured", bool(cfg.alexa_skill_ids), ", ".join(cfg.alexa_skill_ids) or "set it in Settings after creating the skill")
    row("Tailscale (free public HTTPS for Alexa)", bool(shutil.which("tailscale")), shutil.which("tailscale") or "not installed")
    for port, label in ((cfg.admin_port, "admin"), (cfg.public_port, "public")):
        with socket.socket() as s:
            free = s.connect_ex(("127.0.0.1", port)) != 0
        row(f"Port {port} ({label})", free, "free" if free else "in use (JARVIS already running?)")
    ok_all = True
    for name, ok, detail, req in rows:
        print(f"[{'OK' if ok else ('FAIL' if req else '--')}] {name}: {detail}")
        ok_all &= ok or not req
    return 0 if ok_all else 1


def cmd_voice_setup(cfg: Config, a) -> int:
    from .voice.setup import setup_vosk
    try:
        setup_vosk(cfg)
    except Exception as e:  # noqa: BLE001 - tell the user plainly, no traceback
        print(f"Voice setup failed: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_run(cfg: Config, a) -> int:
    from .runtime import serve
    try:
        asyncio.run(serve(cfg, ui=not a.no_ui))
    except KeyboardInterrupt:
        pass
    return 0


def cmd_ui(cfg: Config, a) -> int:
    from .runtime import admin_token_path, open_ui
    p = admin_token_path(cfg)
    if not p.exists():
        print("Run `jarvis init` first.")
        return 1
    print(open_ui(cfg, p.read_text().strip()).split("#")[0])
    return 0


def cmd_token(cfg: Config, a) -> int:
    from .runtime import build
    core, *_ = build(cfg)
    if a.token_cmd == "create":
        print(core.tokens.create(a.name, a.scope))
        print("(shown once)", file=sys.stderr)
    else:
        for t in core.tokens.list():
            print(t)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="jarvis", description=f"J.A.R.V.I.S. {__version__}")
    ap.add_argument("--home", help="data folder (default: %%APPDATA%%\\JARVIS or ~/.jarvis)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create folders, admin token and SSH key")
    sub.add_parser("doctor", help="check this machine")
    r = sub.add_parser("run", help="start JARVIS")
    r.add_argument("--no-ui", action="store_true")
    sub.add_parser("ui", help="open the desktop window")
    sub.add_parser("voice-setup", help="install the Vosk speech engine + model (fixes JARVIS mishearing / random commands)")
    t = sub.add_parser("token", help="manage bridge tokens")
    ts = t.add_subparsers(dest="token_cmd", required=True)
    tc = ts.add_parser("create"); tc.add_argument("--name", required=True)
    tc.add_argument("--scope", action="append", required=True, help="e.g. bridge.agent")
    ts.add_parser("list")
    a = ap.parse_args(argv)
    cfg = Config.load(a.home)
    return {"init": cmd_init, "doctor": cmd_doctor, "run": cmd_run, "ui": cmd_ui, "token": cmd_token, "voice-setup": cmd_voice_setup}[a.cmd](cfg, a)


if __name__ == "__main__":
    sys.exit(main())
