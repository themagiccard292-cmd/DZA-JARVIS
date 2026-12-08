from __future__ import annotations

import asyncio
import time
from collections import deque


class EventBus:
    """In-process pub/sub feeding the UI websocket. Safe to publish from worker threads."""

    def __init__(self, keep: int = 300):
        self.buffer: deque[dict] = deque(maxlen=keep)
        self._subs: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._seq = 0

    def publish(self, type_: str, data: dict | None = None) -> dict:
        self._seq += 1
        ev = {"seq": self._seq, "ts": time.time(), "type": type_, "data": data or {}}
        self.buffer.append(ev)
        if not self._subs:
            return ev
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if self._loop is not None and running is not self._loop:
            self._loop.call_soon_threadsafe(self._deliver, ev)
        else:
            self._deliver(ev)
        return ev

    def _deliver(self, ev: dict) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                self._subs.discard(q)

    def subscribe(self) -> asyncio.Queue:
        self._loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)
