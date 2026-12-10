"""`jarvis voice-setup`: install Vosk and download its small English model (once), so speech is recognised as ordinary words
instead of being forced into one of PocketSphinx's fixed commands."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from ..config import Config
from .stt import VOSK_MODEL_NAME, VOSK_MODEL_URL, find_vosk_model


def _download(url: str, dest: Path) -> None:
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:   # noqa: S310 - fixed https URL
        shutil.copyfileobj(r, f)


def _pip_install_vosk() -> None:
    subprocess.run([sys.executable, "-m", "pip", "install", "vosk"], check=True)


def setup_vosk(cfg: Config, *, download: Callable[[str, Path], None] = _download, install_vosk: Callable[[], None] = _pip_install_vosk,
               say: Callable[[str], None] = print) -> Path:
    """Returns the model folder (also stored as cfg.vosk_model_path). Safe to run again: an existing model is reused."""
    existing = find_vosk_model(cfg)
    voice = cfg.home / "voice"
    voice.mkdir(parents=True, exist_ok=True)
    try:
        import vosk  # noqa: F401
    except ImportError:
        say("Installing the Vosk speech engine (pip install vosk)...")
        install_vosk()
    if existing and Path(existing).is_dir():
        say(f"Model already present: {existing}")
        model = Path(existing)
    else:
        say(f"Downloading the small English speech model (~40 MB) from {VOSK_MODEL_URL} ...")
        with tempfile.TemporaryDirectory() as tmp:
            z = Path(tmp) / "model.zip"
            download(VOSK_MODEL_URL, z)
            with zipfile.ZipFile(z) as zf:
                root = Path(tmp) / "x"
                for m in zf.infolist():                       # refuse paths that would escape the folder
                    if Path(m.filename).is_absolute() or ".." in Path(m.filename).parts:
                        raise ValueError(f"unsafe path in model archive: {m.filename}")
                zf.extractall(root)
            inner = next((p for p in root.iterdir() if p.is_dir()), None)
            if inner is None:
                raise ValueError("the model archive was empty")
            model = voice / VOSK_MODEL_NAME
            if model.exists():
                shutil.rmtree(model)
            shutil.move(str(inner), str(model))
    cfg.vosk_model_path = str(model)
    cfg.stt_engine = "auto"
    cfg.save()
    say(f"Done. Vosk model: {model}\nRestart JARVIS (`jarvis run`) to use it.")
    return model
