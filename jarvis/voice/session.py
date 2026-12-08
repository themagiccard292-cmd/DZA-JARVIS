"""Audio session: energy VAD segmentation, wake word, push-to-talk, barge-in. Source-agnostic (browser or mic)."""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

import numpy as np

from .stt import SAMPLE_RATE, SttEngine
from .tts import TTS

FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000 * 2
START_FRAMES = 3          # consecutive loud frames to open a segment
END_SILENCE_FRAMES = 30   # 600 ms of quiet closes it
MAX_SEGMENT_S = 12
MIN_SEGMENT_S = 0.35
LEAD_FRAMES = 8           # keep 160 ms before onset so word starts aren't clipped
WAKE_WINDOW_S = 6         # after a wake word, how long we wait for the command


class VoiceSession:
    """Feed it 16 kHz mono int16 PCM. It emits events and calls `on_transcript(text, source)`."""

    def __init__(self, engine: SttEngine | None, tts: TTS | None, on_transcript: Callable[[str, str], Awaitable[None]],
                 emit: Callable[[str, dict], None] = lambda t, d: None, *, wake_enabled: bool = False,
                 threshold: float = 350.0, clock=None):
        self.engine, self.tts, self.on_transcript, self.emit = engine, tts, on_transcript, emit
        self.wake_enabled = wake_enabled
        self.threshold = threshold
        self._buf = bytearray()
        self._lead: list[bytes] = []
        self._seg: bytearray | None = None
        self._loud = self._quiet = 0
        self._ptt = False
        self._ptt_audio = bytearray()
        self._awaiting_command_until = 0.0
        self._t = 0.0                       # stream time in seconds (driven by audio, so tests are deterministic)
        self.state = "idle"
        self._pending: list[asyncio.Task] = []

    # ---- public controls
    def set_state(self, s: str) -> None:
        if s != self.state:
            self.state = s
            self.emit("voice_state", {"state": s})

    def interrupt(self) -> None:
        if self.tts and self.tts.stop():
            self.emit("voice_interrupt", {})
        self.set_state("idle")

    def ptt_start(self) -> None:
        self.interrupt()
        self._ptt, self._ptt_audio = True, bytearray()
        self.set_state("listening")

    async def ptt_stop(self) -> str | None:
        if not self._ptt:
            return None
        self._ptt = False
        pcm = bytes(self._ptt_audio)
        self._ptt_audio = bytearray()
        return await self._recognise(pcm, "push-to-talk")

    # ---- streaming input
    async def feed(self, data: bytes) -> None:
        if self._ptt:
            self._ptt_audio += data
            if len(self._ptt_audio) > SAMPLE_RATE * 2 * 30:
                await self.ptt_stop()
            return
        if not self.wake_enabled or self.engine is None:
            return
        self._buf += data
        while len(self._buf) >= FRAME_BYTES:
            frame = bytes(self._buf[:FRAME_BYTES])
            del self._buf[:FRAME_BYTES]
            await self._frame(frame)

    async def _frame(self, frame: bytes) -> None:
        self._t += FRAME_MS / 1000
        rms = float(np.sqrt(np.mean(np.frombuffer(frame, dtype=np.int16).astype(np.float32) ** 2)))
        loud = rms >= self.threshold
        if self._seg is None:
            self._lead.append(frame)
            del self._lead[:-LEAD_FRAMES]
            self._loud = self._loud + 1 if loud else 0
            if self._loud >= START_FRAMES:
                self._seg = bytearray(b"".join(self._lead))
                self._quiet = 0
                if self.tts and self.tts.speaking:       # barge-in: you started talking over JARVIS
                    self.interrupt()
            return
        self._seg += frame
        self._quiet = 0 if loud else self._quiet + 1
        if self._quiet >= END_SILENCE_FRAMES or len(self._seg) > SAMPLE_RATE * 2 * MAX_SEGMENT_S:
            pcm, self._seg, self._loud, self._lead = bytes(self._seg), None, 0, []
            if len(pcm) >= SAMPLE_RATE * 2 * MIN_SEGMENT_S:
                await self._segment(pcm)

    async def _segment(self, pcm: bytes) -> None:
        loop = asyncio.get_running_loop()
        if self._t < self._awaiting_command_until:                    # we're mid-conversation: this is the command
            self._awaiting_command_until = 0.0
            await self._recognise(pcm, "wake-word")
            return
        woke = await loop.run_in_executor(None, self.engine.detect_wake, pcm)
        if woke:
            self.interrupt()
            self.emit("wake", {})
            self.set_state("listening")
            self._awaiting_command_until = self._t + WAKE_WINDOW_S
            return
        if self.engine.name == "vosk":                                # free-form engine: "hey jarvis open notepad" in one go
            text = await loop.run_in_executor(None, self.engine.transcribe, pcm)
            low = text.lower()
            for w in ("hey jarvis", "jarvis"):
                if low.startswith(w) and len(low) > len(w) + 2:
                    self.emit("wake", {})
                    await self._handle(low[len(w):].strip(" ,"), "wake-word")
                    return

    async def _recognise(self, pcm: bytes, source: str) -> str | None:
        if self.engine is None:
            self.emit("voice_error", {"message": "no speech recognizer is available"})
            self.set_state("idle")
            return None
        self.set_state("thinking")
        text = await asyncio.get_running_loop().run_in_executor(None, self.engine.transcribe, pcm)
        if not text:
            self.emit("voice_error", {"message": "I didn't catch that"})
            self.set_state("idle")
            return None
        await self._handle(text, source)
        return text

    async def _handle(self, text: str, source: str) -> None:
        self.emit("transcript", {"text": text, "source": source})
        await self.on_transcript(text, source)
