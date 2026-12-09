import os
import subprocess
import sys

from jarvis.config import Config


def run(home, *args):
    return subprocess.run([sys.executable, "-m", "jarvis", "--home", str(home), *args], capture_output=True, text=True,
                          env={**os.environ, "JARVIS_HOME": str(home)}, timeout=60)


def test_init_creates_private_token_and_key(tmp_path):
    home = tmp_path / "h"
    r = run(home, "init")
    assert r.returncode == 0, r.stderr
    tok = home / "admin.token"
    assert tok.exists() and (tok.stat().st_mode & 0o077 == 0 or os.name == "nt")
    assert "ssh-ed25519" in r.stdout
    assert "Warning" not in r.stderr
    # the raw token is not stored in the database
    import sqlite3
    raw = tok.read_text().strip()
    for db in home.rglob("*.db"):
        assert raw.encode() not in db.read_bytes()
    # second init keeps the same token (idempotent)
    run(home, "init")
    assert tok.read_text().strip() == raw


def test_doctor_reports_without_crashing(tmp_path):
    home = tmp_path / "h"
    run(home, "init")
    r = run(home, "doctor")
    assert "Python" in r.stdout and "Codex CLI" in r.stdout and "Alexa skill ID" in r.stdout
    assert r.returncode == 0


def test_token_cli_creates_scoped_token(tmp_path):
    home = tmp_path / "h"
    run(home, "init")
    r = run(home, "token", "create", "--name", "sm", "--scope", "bridge.agent")
    assert r.returncode == 0 and r.stdout.strip().startswith("jv_")
    assert run(home, "token", "create", "--name", "x", "--scope", "root").returncode != 0


def test_doctor_reports_linux_desktop_session_and_how_installs_would_work(tmp_path):
    home = tmp_path / "h"
    run(home, "init")
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")}
    r = subprocess.run([sys.executable, "-m", "jarvis", "--home", str(home), "doctor"], capture_output=True, text=True,
                       env={**env, "JARVIS_HOME": str(home)}, timeout=60)
    assert "Desktop session: headless" in r.stdout and "no DISPLAY" in r.stdout
    assert "Mouse and keyboard control" in r.stdout and "Installing software" in r.stdout
    env["WAYLAND_DISPLAY"] = "wayland-0"
    r = subprocess.run([sys.executable, "-m", "jarvis", "--home", str(home), "doctor"], capture_output=True, text=True,
                       env={**env, "JARVIS_HOME": str(home)}, timeout=60)
    assert "Desktop session: wayland" in r.stdout
    assert "Xorg" in r.stdout                                  # tells you how to get mouse/keyboard control back
