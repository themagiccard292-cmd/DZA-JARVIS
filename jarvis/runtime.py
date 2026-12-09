"""Builds the whole application and serves both apps (admin on loopback, public gateway for tunnels)."""
from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

import uvicorn

from .alexa import AlexaSkill
from .api.admin import create_admin_app
from .api.public import create_public_app
from .config import Config
from .core import Jarvis
from .voice.service import VoiceService


def admin_token_path(cfg: Config) -> Path:
    return cfg.home / "admin.token"


def ensure_admin_token(cfg: Config, core: Jarvis) -> str:
    """The desktop UI's token lives in a private file; only a hash is stored in the database."""
    p = admin_token_path(cfg)
    if p.exists():
        raw = p.read_text().strip()
        if core.tokens.verify(raw, "admin"):
            return raw
    raw = core.tokens.create("desktop-ui", ["admin"])
    p.write_text(raw)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return raw


def build(cfg: Config, **kw):
    core = Jarvis(cfg, **kw)
    voice = VoiceService(core)
    skill = AlexaSkill(core)
    return core, voice, skill


def find_browser() -> str | None:
    """A Chromium-family browser, which can open JARVIS as its own chromeless window (--app). Firefox has no such mode."""
    if sys.platform.startswith("win"):
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            if base:
                for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
                    p = Path(base) / rel
                    if p.exists():
                        return str(p)
    for c in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser",
              "msedge", "chrome"):
        found = shutil.which(c)
        if found:
            return found
    return None


def is_snap(exe: str) -> bool:
    """Snap-confined browsers can't use a profile folder under a hidden directory such as ~/.jarvis."""
    try:
        return "/snap/" in os.path.realpath(exe) or exe.startswith("/snap/")
    except OSError:
        return False


def browser_argv(exe: str, url: str, profile: Path) -> list[str]:
    argv = [exe, f"--app={url}", "--window-size=1500,940", "--no-first-run", "--disable-features=Translate", "--class=JARVIS"]
    if not is_snap(exe):
        argv.insert(2, f"--user-data-dir={profile}")
    return argv


def open_ui(cfg: Config, token: str) -> str:
    """Open JARVIS in its own window. The token rides in the URL *fragment*, which browsers never send anywhere."""
    url = f"http://127.0.0.1:{cfg.admin_port}/#token={token}"
    exe = find_browser()
    if exe:
        subprocess.Popen(browser_argv(exe, url, cfg.home / "ui-profile"), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        webbrowser.open(url)           # xdg-open: Firefox etc. open it as a normal tab
    return url


async def serve(cfg: Config, *, ui: bool = True) -> None:
    core, voice, skill = build(cfg)
    token = ensure_admin_token(cfg, core)
    await core.start()
    stt = await asyncio.to_thread(voice.load)
    admin = create_admin_app(core, voice, port=cfg.admin_port, skill=skill)
    public = create_public_app(core, alexa=skill)
    ssl_kw = {}
    if cfg.public_tls_cert and cfg.public_tls_key:
        ssl_kw = {"ssl_certfile": cfg.public_tls_cert, "ssl_keyfile": cfg.public_tls_key}
    servers = [
        uvicorn.Server(uvicorn.Config(admin, host="127.0.0.1", port=cfg.admin_port, log_level="warning")),
        uvicorn.Server(uvicorn.Config(public, host=cfg.public_host, port=cfg.public_port, log_level="warning", **ssl_kw)),
    ]
    core.audit.record("system", "jarvis.start", "ok", detail=f"admin :{cfg.admin_port} public :{cfg.public_port} stt={stt}")
    print(f"JARVIS running.  Admin UI (this PC only): http://127.0.0.1:{cfg.admin_port}   Public gateway: :{cfg.public_port} (/alexa, /bridge/v1)")
    print(f"Speech recognition: {stt}")
    if ui:
        open_ui(cfg, token)
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        await core.stop()
