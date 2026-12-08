"""Tokens, emergency stop and the permission policy."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Callable

from .audit import AuditLog
from .db import Database
from .util import Clock, canonical

SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  hash TEXT NOT NULL UNIQUE,
  scopes TEXT NOT NULL,
  created REAL NOT NULL,
  last_used REAL,
  revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""

SCOPES = {"admin", "bridge.agent", "bridge.jarvis"}

# ---------------------------------------------------------------------------
# Risk + principals
SAFE, SENSITIVE, DESTRUCTIVE, BLOCKED = "safe", "sensitive", "destructive", "blocked"
RISKS = (SAFE, SENSITIVE, DESTRUCTIVE, BLOCKED)
PRINCIPALS = {"desktop", "voice", "alexa", "scheduler", "remote", "system"}


class EmergencyStopActive(RuntimeError):
    pass


@dataclass
class Token:
    id: int
    name: str
    scopes: list[str]


class TokenStore:
    def __init__(self, db: Database, clock: Clock = time.time):
        self.db = db
        self.clock = clock
        db.script(SCHEMA)

    @staticmethod
    def _hash(raw: str) -> str:
        return hashlib.sha256(raw.encode()).hexdigest()

    def create(self, name: str, scopes: list[str]) -> str:
        bad = set(scopes) - SCOPES
        if bad or not scopes:
            raise ValueError(f"invalid scopes: {sorted(bad) or 'none given'}")
        raw = "jv_" + secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO tokens(name,hash,scopes,created) VALUES(?,?,?,?)",
                        (name, self._hash(raw), ",".join(sorted(scopes)), self.clock()))
        return raw

    def verify(self, raw: str | None, required_scope: str | None = None) -> Token | None:
        if not raw or not raw.startswith("jv_") or len(raw) > 200:
            return None
        row = self.db.one("SELECT * FROM tokens WHERE hash=? AND revoked=0", (self._hash(raw),))
        if not row:
            return None
        scopes = row["scopes"].split(",")
        if required_scope and required_scope not in scopes:
            return None
        self.db.execute("UPDATE tokens SET last_used=? WHERE id=?", (self.clock(), row["id"]))
        return Token(row["id"], row["name"], scopes)

    def revoke(self, token_id: int) -> None:
        self.db.execute("UPDATE tokens SET revoked=1 WHERE id=?", (token_id,))

    def list(self) -> list[dict]:
        return self.db.query("SELECT id,name,scopes,created,last_used,revoked FROM tokens ORDER BY id")


class KV:
    def __init__(self, db: Database):
        self.db = db
        db.script(SCHEMA)

    def get(self, k: str, default: str | None = None) -> str | None:
        r = self.db.one("SELECT v FROM kv WHERE k=?", (k,))
        return r["v"] if r else default

    def set(self, k: str, v: str) -> None:
        self.db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


class EmergencyStop:
    """Persistent kill switch. While engaged nothing executes; only the desktop can reset it."""

    def __init__(self, kv: KV, audit: AuditLog, clock: Clock = time.time):
        self.kv, self.audit, self.clock = kv, audit, clock
        self._event = threading.Event()
        self._hooks: list[Callable[[], None]] = []
        if kv.get("estop") == "1":
            self._event.set()

    @property
    def engaged(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str | None:
        return self.kv.get("estop_reason")

    def add_hook(self, fn: Callable[[], None]) -> None:
        self._hooks.append(fn)

    def engage(self, principal: str, reason: str = "manual") -> None:
        self.kv.set("estop", "1")
        self.kv.set("estop_reason", reason)
        self.kv.set("estop_at", str(self.clock()))
        already = self._event.is_set()
        self._event.set()
        self.audit.record(principal, "estop.engage", "ok", detail=reason)
        if not already:
            for h in list(self._hooks):
                try:
                    h()
                except Exception:  # hooks must never stop the stop
                    pass

    def reset(self, principal: str) -> None:
        if principal != "desktop":
            self.audit.record(principal, "estop.reset", "denied", detail="only the desktop may reset")
            raise PermissionError("emergency stop can only be reset from the desktop")
        self.kv.set("estop", "0")
        self._event.clear()
        self.audit.record(principal, "estop.reset", "ok")

    def guard(self) -> None:
        if self._event.is_set():
            raise EmergencyStopActive("emergency stop is engaged")


# ---------------------------------------------------------------------------
# Policy
@dataclass
class Decision:
    verdict: str                # allow | approve | deny
    reason: str = ""
    desktop_only: bool = False  # approval must be a desktop click (no spoken code)
    otp_allowed: bool = False   # a spoken one-time code may approve


class Policy:
    """Least-privilege matrix: (principal, risk, action's alexa mode) -> verdict."""

    def evaluate(self, principal: str, risk: str, *, alexa_mode: str = "never",
                 preapproved: bool = False) -> Decision:
        if risk == BLOCKED:
            return Decision("deny", "this action is blocked by policy")
        if principal == "desktop":
            if risk == SAFE:
                return Decision("allow")
            return Decision("approve", "needs your confirmation", desktop_only=(risk == DESTRUCTIVE))
        if principal == "voice":
            if risk == SAFE:
                return Decision("allow")
            return Decision("approve", "needs confirmation", desktop_only=(risk == DESTRUCTIVE),
                            otp_allowed=(risk == SENSITIVE))
        if principal == "alexa":
            if alexa_mode == "never":
                return Decision("deny", "that is not available through Alexa")
            if risk == DESTRUCTIVE:
                return Decision("deny", "destructive actions cannot be started from Alexa")
            if risk == SAFE:
                return Decision("allow")
            return Decision("approve", "needs additional authentication", otp_allowed=True)
        if principal == "scheduler":
            if risk == SAFE:
                return Decision("allow")
            if risk == SENSITIVE and preapproved:
                return Decision("allow", "pre-approved automation")
            return Decision("approve", "automation needs approval", desktop_only=True)
        return Decision("deny", f"principal '{principal}' may not run actions")
