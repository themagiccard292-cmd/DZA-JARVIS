"""Persistent memory. Two physically separate databases:

  profile_<name>.db  — Dean's private data: preferences, conversations, voice history, tasks,
                       devices, automations. Never read by the bridge.
  shared.db          — infrastructure facts, bridge queue/logs, resource locks. Contains no
                       personal data; this is the only store Server Manager can see (through the bridge).

Aiden's private information has no table in either file; if Aiden runs his own JARVIS it uses
its own profile file on his machine.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .config import Config
from .db import Database
from .util import Clock

PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS prefs (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS conversation (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, channel TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS voice_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, source TEXT NOT NULL, transcript TEXT NOT NULL,
  task_num INTEGER, handled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS alexa_users (
  user_id TEXT PRIMARY KEY, status TEXT NOT NULL, first_seen REAL NOT NULL, last_seen REAL NOT NULL, note TEXT);
"""

SHARED_SCHEMA = """
CREATE TABLE IF NOT EXISTS infra_facts (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, source TEXT NOT NULL, updated REAL NOT NULL);
"""


class Memory:
    def __init__(self, cfg: Config, clock: Clock = time.time):
        cfg.ensure_dirs()
        self.clock = clock
        self.profile_name = cfg.profile
        self.profile = Database(cfg.home / f"profile_{cfg.profile}.db")
        self.shared = Database(cfg.home / "shared.db")
        self.system = Database(cfg.home / "system.db")      # audit, tokens, approvals, estop
        self.profile.script(PROFILE_SCHEMA)
        self.shared.script(SHARED_SCHEMA)

    # ---- preferences
    def set_pref(self, k: str, v) -> None:
        self.profile.execute("INSERT INTO prefs(k,v,updated) VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET "
                             "v=excluded.v, updated=excluded.updated", (k, json.dumps(v), self.clock()))

    def get_pref(self, k: str, default=None):
        r = self.profile.one("SELECT v FROM prefs WHERE k=?", (k,))
        return json.loads(r["v"]) if r else default

    def prefs(self) -> dict:
        return {r["k"]: json.loads(r["v"]) for r in self.profile.query("SELECT k,v FROM prefs ORDER BY k")}

    # ---- conversation (private to the profile)
    def add_turn(self, channel: str, role: str, text: str) -> None:
        self.profile.execute("INSERT INTO conversation(ts,channel,role,text) VALUES(?,?,?,?)",
                             (self.clock(), channel, role, text[:4000]))

    def turns(self, limit: int = 50) -> list[dict]:
        rows = self.profile.query("SELECT * FROM conversation ORDER BY id DESC LIMIT ?", (limit,))
        return list(reversed(rows))

    # ---- voice history
    def add_voice(self, source: str, transcript: str, task_num: int | None = None, handled: bool = True) -> None:
        self.profile.execute("INSERT INTO voice_history(ts,source,transcript,task_num,handled) VALUES(?,?,?,?,?)",
                             (self.clock(), source, transcript[:1000], task_num, int(handled)))

    def voice_history(self, limit: int = 50) -> list[dict]:
        return self.profile.query("SELECT * FROM voice_history ORDER BY id DESC LIMIT ?", (limit,))

    # ---- shared infrastructure facts (non-personal)
    def set_fact(self, key: str, value, source: str) -> None:
        self.shared.execute("INSERT INTO infra_facts(key,value,source,updated) VALUES(?,?,?,?) ON CONFLICT(key) DO "
                            "UPDATE SET value=excluded.value, source=excluded.source, updated=excluded.updated",
                            (key, json.dumps(value), source, self.clock()))

    def facts(self) -> list[dict]:
        rows = self.shared.query("SELECT * FROM infra_facts ORDER BY key")
        for r in rows:
            r["value"] = json.loads(r["value"])
        return rows

    # ---- Alexa users (enrolment)
    def alexa_seen(self, user_id: str) -> str:
        """Record a user and return its status: pending | approved | blocked."""
        now = self.clock()
        r = self.profile.one("SELECT status FROM alexa_users WHERE user_id=?", (user_id,))
        if r:
            self.profile.execute("UPDATE alexa_users SET last_seen=? WHERE user_id=?", (now, user_id))
            return r["status"]
        self.profile.execute("INSERT INTO alexa_users(user_id,status,first_seen,last_seen) VALUES(?,?,?,?)",
                             (user_id, "pending", now, now))
        return "pending"

    def alexa_set_status(self, user_id: str, status: str, note: str = "") -> None:
        assert status in ("approved", "blocked", "pending")
        self.profile.execute("UPDATE alexa_users SET status=?, note=? WHERE user_id=?", (status, note, user_id))

    def alexa_users(self) -> list[dict]:
        return self.profile.query("SELECT * FROM alexa_users ORDER BY first_seen")
