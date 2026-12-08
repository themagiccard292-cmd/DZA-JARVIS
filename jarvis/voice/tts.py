"""Text-to-speech through the OS's own free engine (Windows SAPI, espeak-ng, speech-dispatcher). Interruptible."""
from __future__ import annotations

import asyncio
import shutil

from .. import platform_ops as P


class TTS:
    def __init__(self, enabled: bool = True, which=shutil.which, windows: bool = P.IS_WINDOWS):
        self.enabled, self._which, self._windows = enabled, which, windows
        self._proc: asyncio.subprocess.Process | None = None
        self._stopped = False
        self._lock = asyncio.Lock()

    def available(self) -> tuple[bool, str]:
        probe = P.tts_argv("test", self._windows, self._which)
        if probe is None:
            return False, "no speech engine found (install espeak-ng on Ubuntu; Windows has SAPI built in)"
        return True, probe[0][0]

    @property
    def speaking(self) -> bool:
        return self._proc is not None and self._proc.returncode is None and not self._stopped

    async def speak(self, text: str, *, wait: bool = False) -> bool:
        """Start speaking (interrupting anything already being said). Returns False if no engine."""
        if not self.enabled or not text.strip():
            return False
        spec = P.tts_argv(text[:1500], self._windows, self._which)
        if spec is None:
            return False
        argv, env = spec
        import os
        async with self._lock:
            self.stop()
            self._stopped = False
            self._proc = await asyncio.create_subprocess_exec(
                *argv, env={**os.environ, **env}, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            proc = self._proc
        if wait:
            await proc.wait()
        return True

    def stop(self) -> bool:
        """Interrupt the current utterance. Safe to call any time (also from the emergency stop)."""
        p = self._proc
        if p is not None and p.returncode is None and not self._stopped:
            self._stopped = True
            try:
                p.kill()
            except ProcessLookupError:
                pass
            return True
        return False
