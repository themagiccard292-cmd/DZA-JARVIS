"""Append-only, hash-chained audit log. Every executed AND refused action lands here."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from .db import Database
from .util import Clock, canonical, redact

GENESIS = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  principal TEXT NOT NULL,
  action TEXT NOT NULL,
  outcome TEXT NOT NULL,
  risk TEXT,
  task_id TEXT,
  params TEXT,
  detail TEXT,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_task ON audit(task_id);
"""


def _digest(prev: str, ts: float, principal: str, action: str, outcome: str, risk: str | None,
            task_id: str | None, params: str, detail: str | None) -> str:
    payload = json.dumps([prev, repr(ts), principal, action, outcome, risk, task_id, params, detail],
                         ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, db: Database, clock: Clock = time.time):
        self.db = db
        self.clock = clock
        db.script(SCHEMA)

    def record(self, principal: str, action: str, outcome: str, *, params: Any = None,
               task_id: str | None = None, detail: str | None = None, risk: str | None = None) -> int:
        params_json = canonical(redact(params if params is not None else {}))
        detail = (detail[:2000] if detail else detail)
        ts = self.clock()
        with self.db.transaction():
            last = self.db.one("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")
            prev = last["hash"] if last else GENESIS
            h = _digest(prev, ts, principal, action, outcome, risk, task_id, params_json, detail)
            cur = self.db.execute(
                "INSERT INTO audit(ts,principal,action,outcome,risk,task_id,params,detail,prev_hash,hash) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ts, principal, action, outcome, risk, task_id, params_json, detail, prev, h))
            return int(cur.lastrowid)

    def verify(self) -> tuple[bool, int | None]:
        """Recompute the chain. Returns (ok, first_bad_id)."""
        prev = GENESIS
        for r in self.db.query("SELECT * FROM audit ORDER BY id"):
            expect = _digest(prev, r["ts"], r["principal"], r["action"], r["outcome"], r["risk"],
                             r["task_id"], r["params"], r["detail"])
            if r["prev_hash"] != prev or r["hash"] != expect:
                return False, r["id"]
            prev = r["hash"]
        return True, None

    def tail(self, n: int = 100, task_id: str | None = None) -> list[dict]:
        if task_id:
            rows = self.db.query("SELECT * FROM audit WHERE task_id=? ORDER BY id DESC LIMIT ?", (task_id, n))
        else:
            rows = self.db.query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (n,))
        for r in rows:
            r["params"] = json.loads(r["params"]) if r["params"] else {}
        return rows

    def count(self) -> int:
        return self.db.one("SELECT COUNT(*) c FROM audit")["c"]
