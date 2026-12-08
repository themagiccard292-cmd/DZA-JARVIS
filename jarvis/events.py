from __future__ import annotations

import asyncio
import time
from collections import deque


class EventBus:
    """In-process pub/sub feeding the UI websocket. Publish from the event loop thread."""

    def __init__(self, keep: int = 300):
        self.buffer: deque[dict] = deque(maxlen=keep)
        self._subs: set[asyncio.Queue] = set()
        self._seq = 0

    def publish(self, type_: str, data: dict | None = None) -> dict:
        self._seq += 1
        ev = {"seq": self._seq, "ts": time.time(), "type": type_, "data": data or {}}
        self.buffer.append(ev)
        for q in list(self._subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                self._subs.discard(q)
        return ev

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)
