import asyncio
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import wave

import numpy as np
import pytest

from jarvis import tasks as T
from jarvis.core import Jarvis
from jarvis.voice.service import VoiceService
from jarvis.voice.session import FRAME_BYTES, VoiceSession
from jarvis.voice.stt import PocketSphinxEngine, pick_engine
from jarvis.voice.tts import TTS

needs_espeak = pytest.mark.skipif(not shutil.which("espeak-ng"), reason="espeak-ng needed to synthesise test speech")
pytest.importorskip("pocketsphinx")


def speech(text, speed=140, lead=0.3, tail=0.6) -> bytes:
    f = tempfile.mktemp(suffix=".wav")
    subprocess.run(["espeak-ng", "-s", str(speed), "-w", f, text], check=True)
    w = wave.open(f)
    a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    n = int(len(a) * 16000 / w.getframerate())
    x = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.int16)
    os.remove(f)
    z = lambda s: np.zeros(int(16000 * s), dtype=np.int16)   # noqa: E731
    return np.concatenate([z(lead), x, z(tail)]).tobytes()


def silence(sec):
    return np.zeros(int(16000 * sec), dtype=np.int16).tobytes()


async def stream(sess, pcm):
    for i in range(0, len(pcm), FRAME_BYTES):
        await sess.feed(pcm[i:i + FRAME_BYTES])


@pytest.fixture
def engine(cfg):
    return PocketSphinxEngine(cfg, ["notepad", "spotify", "chrome"])


@pytest.fixture
def stub_tts(tmp_path):
    """A fake speech engine that logs what it was asked to say and 'speaks' for 30 s unless killed."""
    log = tmp_path / "said.log"
    exe = tmp_path / "espeak-ng"
    exe.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$2\" >> {log}\nexec sleep 30\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return TTS(which=lambda n: str(exe) if n == "espeak-ng" else None, windows=False), log


# ------------------------------------------------------------------ TTS
async def test_tts_speaks_and_can_be_interrupted(stub_tts):
    tts, log = stub_tts
    assert tts.available()[0]
    assert await tts.speak("hello Dean, the server is back")
    await asyncio.sleep(0.3)
    assert tts.speaking and "hello Dean" in log.read_text()
    assert tts.stop() is True
    await asyncio.sleep(0.2)
    assert not tts.speaking
    assert tts.stop() is False                                    # nothing left to stop


async def test_new_speech_replaces_old(stub_tts):
    tts, log = stub_tts
    await tts.speak("first")
    first = tts._proc
    await asyncio.sleep(0.2)
    await tts.speak("second")
    await asyncio.sleep(0.2)
    assert first.returncode is not None and tts.speaking
    tts.stop()


async def test_tts_reports_missing_engine():
    tts = TTS(which=lambda n: None, windows=False)
    ok, why = tts.available()
    assert not ok and "espeak-ng" in why
    assert await tts.speak("x") is False


# ------------------------------------------------------------------ STT engine
@needs_espeak
def test_first_utterance_on_a_fresh_engine_is_decoded_correctly(cfg):
    e = PocketSphinxEngine(cfg, ["notepad"])
    assert e.transcribe(speech("system status")) == "system status"        # regression guard for the warm-up quirk


@needs_espeak
@pytest.mark.parametrize("phrase,expected", [
    ("open notepad", "open notepad"), ("close spotify", "close spotify"), ("restart minecraft", "restart minecraft"),
    ("take a screenshot", "take a screenshot"), ("emergency stop", "emergency stop"),
    ("confirm four eight one nine", "confirm 4 8 1 9"), ("status of task three", "status of task 3"),
    ("how is my computer", "how is my computer"),
])
def test_command_grammar(engine, phrase, expected):
    assert engine.transcribe(speech(phrase)) == expected


@needs_espeak
def test_unknown_speech_decodes_to_nothing_not_to_wrong_words(engine):
    assert engine.transcribe(speech("tell me a joke about penguins")) == ""


@needs_espeak
def test_wake_word(engine):
    assert engine.detect_wake(speech("hey jarvis"))
    assert not engine.detect_wake(speech("open notepad"))
    assert not engine.detect_wake(silence(1.0))


def test_engine_selection_and_honest_fallback(cfg):
    cfg.vosk_model_path = "/definitely/not/a/model"
    e, status = pick_engine(cfg, [])
    assert e.name == "pocketsphinx" and "pocketsphinx" in status             # vosk unavailable -> falls back, says so
    cfg.stt_engine = "none"
    assert pick_engine(cfg, [])[0] is None


# ------------------------------------------------------------------ session: wake word, PTT, barge-in
@needs_espeak
async def test_hey_jarvis_then_command(engine):
    got, events = [], []

    async def on_t(text, src):
        got.append((text, src))
    s = VoiceSession(engine, None, on_t, lambda t, d: events.append(t), wake_enabled=True)
    await stream(s, silence(1.0) + speech("open notepad") + silence(1.0))        # not addressed to JARVIS: ignored
    assert got == [] and "wake" not in events
    await stream(s, speech("hey jarvis") + silence(0.8) + speech("system status") + silence(1.2))
    assert got == [("system status", "wake-word")] and "wake" in events
    await stream(s, speech("emergency stop") + silence(1.0))                      # wake window is over again: ignored
    assert len(got) == 1


@needs_espeak
async def test_push_to_talk(engine):
    got = []

    async def on_t(text, src):
        got.append((text, src))
    s = VoiceSession(engine, None, on_t, wake_enabled=False)
    s.ptt_start()
    assert s.state == "listening"
    await stream(s, speech("take a screenshot"))
    assert await s.ptt_stop() == "take a screenshot"
    assert got == [("take a screenshot", "push-to-talk")]
    s.ptt_start()
    await stream(s, silence(1))
    assert await s.ptt_stop() is None and s.state == "idle"                          # nothing heard: no fake transcript


@needs_espeak
async def test_ptt_and_barge_in_interrupt_speech(engine, stub_tts):
    tts, log = stub_tts
    events = []
    s = VoiceSession(engine, tts, lambda t, src: asyncio.sleep(0), lambda t, d: events.append(t), wake_enabled=True)
    await tts.speak("a very long reply that Dean wants to cut off")
    await asyncio.sleep(0.2)
    assert tts.speaking
    s.ptt_start()                                                                    # pressing push-to-talk interrupts
    await asyncio.sleep(0.2)
    assert not tts.speaking and "voice_interrupt" in events
    await s.ptt_stop()
    await tts.speak("another long reply")
    await asyncio.sleep(0.2)
    loud = (np.random.default_rng(3).normal(0, 3000, 16000 // 2)).astype(np.int16).tobytes()
    await stream(s, silence(0.2) + loud)                                             # talking over it (barge-in)
    await asyncio.sleep(0.2)
    assert not tts.speaking


# ------------------------------------------------------------------ service: transcript -> core -> reply + history
@needs_espeak
async def test_voice_service_runs_commands_speaks_and_records_history(cfg, engine, stub_tts):
    tts, log = stub_tts
    jv = Jarvis(cfg)
    await jv.start()
    try:
        vs = VoiceService(jv, engine=engine, tts=tts)
        s = vs.new_session()
        s.ptt_start()
        await stream(s, speech("how is my computer"))
        assert await s.ptt_stop() == "how is my computer"
        await asyncio.sleep(0.4)
        assert "CPU" in log.read_text()                                              # the answer was spoken
        h = jv.mem.voice_history(5)
        assert h[0]["transcript"] == "how is my computer" and h[0]["source"] == "push-to-talk" and h[0]["task_num"] == 1
        assert vs.interrupt() is True and not tts.speaking                           # "stop talking" button
        st = vs.status()
        assert st["stt_available"] and st["tts_available"]
    finally:
        await jv.stop()


@needs_espeak
async def test_voice_confirmation_code_and_estop(cfg, engine, stub_tts):
    tts, log = stub_tts
    jv = Jarvis(cfg)
    await jv.start()
    try:
        vs = VoiceService(jv, engine=engine, tts=tts)
        await vs.on_transcript("restart minecraft", "push-to-talk")
        await asyncio.sleep(0.4)
        t = jv.tasks.get(1)
        assert t["status"] == T.AWAITING
        code = jv.approvals.pending()[0]["code"]
        assert code and "four digit code" in log.read_text()
        words = " ".join("zero one two three four five six seven eight nine".split()[int(c)] for c in code)
        spoken = engine.transcribe(speech("confirm " + words))
        assert spoken == "confirm " + " ".join(code)
        await vs.on_transcript(spoken, "push-to-talk")
        assert jv.tasks.get(1)["status"] == T.RUNNING and len(jv.bridge.list()) == 1
        await tts.speak("long speech")
        old = tts._proc
        await vs.on_transcript("emergency stop", "push-to-talk")
        await asyncio.sleep(0.4)
        assert jv.estop.engaged and old.returncode is not None                       # e-stop cut off what was being said
        assert "Emergency stop engaged" in log.read_text()                           # ...then announced itself
        tts.stop()
    finally:
        await jv.stop()


def test_vosk_engine_reports_missing_model_clearly():
    from jarvis.voice.stt import VoskEngine
    with pytest.raises(FileNotFoundError, match="model folder not found"):
        VoskEngine("/no/such/model")
