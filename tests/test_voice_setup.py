import sys
import types
import zipfile

import pytest

from jarvis.voice import setup as VS
from jarvis.voice import stt as STT


def _fake_model_zip(path, *, evil=False):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"{STT.VOSK_MODEL_NAME}/am/final.mdl", "x")
        z.writestr(f"{STT.VOSK_MODEL_NAME}/conf/model.conf", "x")
        if evil:
            z.writestr("../escape.txt", "boom")


@pytest.fixture
def fake_vosk(monkeypatch):
    m = types.ModuleType("vosk")
    m.SetLogLevel = lambda n: None
    m.Model = lambda p: ("model", p)
    monkeypatch.setitem(sys.modules, "vosk", m)


def test_setup_downloads_the_model_once_and_stores_its_path(cfg, fake_vosk):
    calls = []
    model = VS.setup_vosk(cfg, download=lambda url, dest: (calls.append(url), _fake_model_zip(dest)), install_vosk=lambda: pytest.fail("vosk is already importable"), say=lambda s: None)
    assert calls == [STT.VOSK_MODEL_URL] and model.is_dir() and (model / "am" / "final.mdl").exists()
    assert cfg.vosk_model_path == str(model)
    # the setting is persisted, and a second run reuses the model instead of downloading again
    assert type(cfg).load(cfg.home).vosk_model_path == str(model)
    VS.setup_vosk(cfg, download=lambda *a: pytest.fail("must not download twice"), say=lambda s: None)


def test_setup_installs_vosk_when_missing(cfg, monkeypatch):
    monkeypatch.setitem(sys.modules, "vosk", None)          # makes `import vosk` raise ImportError
    ran = []
    VS.setup_vosk(cfg, download=lambda url, dest: _fake_model_zip(dest), install_vosk=lambda: ran.append(1), say=lambda s: None)
    assert ran == [1]


def test_setup_refuses_an_archive_that_escapes_the_folder(cfg, fake_vosk):
    with pytest.raises(ValueError, match="unsafe path"):
        VS.setup_vosk(cfg, download=lambda url, dest: _fake_model_zip(dest, evil=True), say=lambda s: None)
    assert not (cfg.home.parent / "escape.txt").exists() and cfg.vosk_model_path == ""


def test_a_downloaded_model_is_picked_up_automatically_and_preferred_over_pocketsphinx(cfg, fake_vosk):
    assert STT.find_vosk_model(cfg) == ""
    VS.setup_vosk(cfg, download=lambda url, dest: _fake_model_zip(dest), say=lambda s: None)
    cfg.vosk_model_path = ""                                # as if the setting was never stored: the folder alone is enough
    eng, status = STT.pick_engine(cfg, [])
    assert eng is not None and eng.name == "vosk" and "vosk-model" in status


def test_pocketsphinx_status_points_to_the_better_engine(cfg):
    pytest.importorskip("pocketsphinx")
    eng, status = STT.pick_engine(cfg, [])
    assert eng is not None and "voice-setup" in status
