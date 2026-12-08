"""Drives the real UI in Chromium against a real running JARVIS (both servers, real sqlite, real PocketSphinx)."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node + playwright needed for the UI test")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def speech_wav(path: Path) -> bool:
    """silence, 'hey jarvis', gap, 'system status', silence -> 16 kHz mono wav the fake microphone loops."""
    if not shutil.which("espeak-ng"):
        return False
    import tempfile

    def say(t):
        f = tempfile.mktemp(suffix=".wav")
        subprocess.run(["espeak-ng", "-s", "140", "-w", f, t], check=True)
        w = wave.open(f)
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        n = int(len(a) * 16000 / w.getframerate())
        return np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.int16)

    z = lambda s: np.zeros(int(16000 * s), dtype=np.int16)
    pcm = np.concatenate([z(1.0), say("hey jarvis"), z(1.2), say("system status"), z(3.5)])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm.tobytes())
    return True


def test_ui_end_to_end(tmp_path):
    check = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True, cwd=ROOT)
    if check.returncode:
        pytest.skip("node playwright module not installed")
    home, out = tmp_path / "home", tmp_path / "shots"
    home.mkdir(); out.mkdir()
    ap, pp = free_port(), free_port()
    (home / "config.json").write_text(json.dumps({"admin_port": ap, "public_port": pp}))
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "JARVIS_HOME": str(home)}
    srv = subprocess.Popen([sys.executable, "-m", "jarvis", "--home", str(home), "run", "--no-ui"], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        base = f"http://127.0.0.1:{ap}"
        for _ in range(100):
            try:
                if httpx.get(base + "/", timeout=1).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)
        else:
            pytest.fail("JARVIS did not start:\n" + (srv.stdout.read() if srv.poll() is not None else ""))
        token = (home / "admin.token").read_text().strip()
        assert oct((home / "admin.token").stat().st_mode & 0o777) == "0o600" or os.name == "nt"
        wav = tmp_path / "mic.wav"
        mic = str(wav) if speech_wav(wav) else "none"
        r = subprocess.run(["node", str(ROOT / "tests/e2e/ui.js"), base, token, str(out), mic], cwd=ROOT,
                           capture_output=True, text=True, timeout=240)
        print(r.stdout, r.stderr)
        shots = Path(os.environ.get("JARVIS_SHOTS", ROOT / ".shots"))
        shots.mkdir(exist_ok=True)
        for f in out.glob("*.png"):
            shutil.copy(f, shots / f.name)
        assert r.returncode == 0, r.stdout + r.stderr
        # the public gateway never serves the UI or admin API
        pub = f"http://127.0.0.1:{pp}"
        assert httpx.get(pub + "/").status_code == 404
        assert httpx.get(pub + "/api/state").status_code == 404
        assert httpx.get(pub + "/healthz").status_code == 200
    finally:
        srv.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
