from __future__ import annotations

import asyncio
import re

from .. import platform_ops as P
from .session import VoiceSession
from .stt import SttEngine, pick_engine
from .tts import TTS


class VoiceService:
    """Glue between speech recognition, the JARVIS core and text-to-speech."""

    def __init__(self, core, *, engine: SttEngine | None = None, tts: TTS | None = None):
        self.core = core
        self.tts = tts or TTS(enabled=True)
        self.engine, self.stt_status = (engine, f"{getattr(engine, 'name', 'custom')}") if engine else (None, "not loaded")
        self.speak_replies = True
        core.extra_estop_hooks.append(self.tts.stop)
        self.sessions: set[VoiceSession] = set()
        self._loaded = engine is not None

    def load(self) -> str:
        if not self._loaded:
            aliases = sorted(P.aliases(P.IS_WINDOWS, self.core.cfg.app_aliases))
            self.engine, self.stt_status = pick_engine(self.core.cfg, aliases)
            self._loaded = True
        return self.stt_status

    def status(self) -> dict:
        tts_ok, tts_why = self.tts.available()
        return {"stt": self.stt_status, "stt_available": self.engine is not None, "tts_available": tts_ok,
                "tts": tts_why, "speaking": self.tts.speaking, "wake_word_enabled": self.core.cfg.wake_word_enabled,
                "speak_replies": self.speak_replies}

    def new_session(self, emit=None) -> VoiceSession:
        emit = emit or self.core.events.publish
        s = VoiceSession(self.engine, self.tts, self.on_transcript, emit, wake_enabled=self.core.cfg.wake_word_enabled)
        self.sessions.add(s)
        return s

    def interrupt(self) -> bool:
        stopped = self.tts.stop()
        for s in self.sessions:
            s.set_state("idle")
        self.core.events.publish("voice_interrupt", {})
        return stopped

    async def on_transcript(self, text: str, source: str) -> None:
        if self.core.estop.engaged and not re.search(r"\bemergency stop\b|\bstatus\b", text.lower()):
            self.core.mem.add_voice(source, text, None, handled=False)
            self.core.events.publish("voice_reply", {"text": "The emergency stop is engaged.", "heard": text})
            return
        res = await self.core.command(text, "voice", channel="voice", wait=8)
        self.core.mem.add_voice(source, text, res.task_nums[-1] if res.task_nums else None)
        self.core.events.publish("voice_reply", {"text": res.reply, "heard": text, "tasks": res.task_nums})
        if self.speak_replies and res.reply:
            for s in self.sessions:
                s.set_state("speaking")
            await self.tts.speak(res.reply)
            asyncio.get_running_loop().create_task(self._idle_when_done())

    async def _idle_when_done(self) -> None:
        p = self.tts._proc
        if p is not None:
            await p.wait()
        for s in self.sessions:
            if s.state == "speaking":
                s.set_state("idle")
