from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

import psutil


@dataclass
class RunResult:
    rc: int | None
    out: str
    err: str
    timed_out: bool = False
    killed: bool = False


class ProcessRegistry:
    """Runs child processes and remembers them so the emergency stop can kill them all."""

    def __init__(self):
        self._procs: set[asyncio.subprocess.Process] = set()
        self.killed_all = False

    async def run(self, argv: list[str], *, timeout: float = 60, env: dict[str, str] | None = None,
                  cwd: str | None = None, stdin_text: str | None = None, max_out: int = 65536) -> RunResult:
        full_env = {**os.environ, **(env or {})}
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=full_env, cwd=cwd)
        self._procs.add(proc)
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(stdin_text.encode() if stdin_text is not None else None), timeout=timeout)
            return RunResult(proc.returncode, out[:max_out].decode("utf-8", "replace"),
                             err[:max_out].decode("utf-8", "replace"))
        except asyncio.TimeoutError:
            self._kill(proc)
            await proc.wait()
            return RunResult(None, "", f"timed out after {timeout:.0f}s", timed_out=True)
        except asyncio.CancelledError:
            self._kill(proc)
            raise
        finally:
            self._procs.discard(proc)

    @staticmethod
    def _kill(proc) -> None:
        try:
            parent = psutil.Process(proc.pid)
            for c in parent.children(recursive=True):
                try:
                    c.kill()
                except psutil.Error:
                    pass
            parent.kill()
        except psutil.Error:
            pass

    def kill_all(self) -> int:
        n = 0
        for p in list(self._procs):
            self._kill(p)
            n += 1
        return n

    def running(self) -> int:
        return len(self._procs)
