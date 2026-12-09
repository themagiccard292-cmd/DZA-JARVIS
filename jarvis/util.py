from __future__ import annotations

import json
import re
import secrets
import time
import uuid
from typing import Any, Callable

Clock = Callable[[], float]

_SENSITIVE = re.compile(r"(token|password|passwd|secret|passphrase|authorization|api[_-]?key|private[_-]?key|^code$|^otp$)", re.I)


def new_id() -> str:
    return uuid.uuid4().hex


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def redact(obj: Any, limit: int = 1000) -> Any:
    """Mask secret-looking keys and cap long strings; used before anything is logged."""
    if isinstance(obj, dict):
        return {k: ("***" if _SENSITIVE.search(str(k)) else redact(v, limit)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v, limit) for v in obj][:200]
    if isinstance(obj, str) and len(obj) > limit:
        return obj[:limit] + f"…[+{len(obj) - limit} chars]"
    return obj


def parse_num(value: Any) -> int | None:
    """A task/request number from untrusted text: plain ASCII digits only, bounded.

    str.isdigit() also accepts things like "²" or Arabic-Indic digits that int() rejects, and a huge digit string
    overflows SQLite, so every user-supplied number goes through here.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value < 10**9 else None
    s = str(value).strip() if value is not None else ""
    return int(s) if s.isascii() and s.isdigit() and len(s) <= 9 else None


def digits_code(n: int = 4) -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(n))


def speakable_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} seconds"
    m = seconds // 60
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''}"
    h = m // 60
    return f"{h} hour{'s' if h != 1 else ''}"


now: Clock = time.time
