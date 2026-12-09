"""Approvals: desktop click, or a single-use spoken one-time code bound to one task."""
from __future__ import annotations

import hmac
import time

from . import tasks as T
from .audit import AuditLog
from .db import Database
from .security import KV
from .util import Clock, digits_code, new_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  status TEXT NOT NULL,
  code TEXT,
  desktop_only INTEGER NOT NULL,
  otp_allowed INTEGER NOT NULL,
  reason TEXT,
  created REAL NOT NULL,
  expires REAL NOT NULL,
  decided_by TEXT,
  decided_at REAL
);
CREATE INDEX IF NOT EXISTS approvals_task ON approvals(task_id, status);
"""


class ApprovalError(Exception):
    pass


class Approvals:
    def __init__(self, db: Database, tasks: T.TaskQueue, audit: AuditLog, kv: KV, *, ttl: int = 120,
                 max_failures: int = 5, lockout: int = 300, clock: Clock = time.time):
        self.db, self.tasks, self.audit, self.kv = db, tasks, audit, kv
        self.ttl, self.max_failures, self.lockout, self.clock = ttl, max_failures, lockout, clock
        db.script(SCHEMA)

    def request(self, task: dict, *, desktop_only: bool, otp_allowed: bool, reason: str = "") -> dict:
        existing = self.db.one("SELECT * FROM approvals WHERE task_id=? AND status='pending'", (task["id"],))
        if existing:
            return existing
        code = digits_code(4) if (otp_allowed and not desktop_only) else None
        if code:  # codes must be unambiguous across live approvals
            live = {r["code"] for r in self.db.query("SELECT code FROM approvals WHERE status='pending'")}
            while code in live:
                code = digits_code(4)
        ts = self.clock()
        aid = new_id()
        self.db.execute(
            "INSERT INTO approvals(id,task_id,status,code,desktop_only,otp_allowed,reason,created,expires) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (aid, task["id"], "pending", code, int(desktop_only), int(otp_allowed and not desktop_only), reason,
             ts, ts + self.ttl))
        self.audit.record("system", "approval.request", "pending", task_id=task["id"],
                          detail=f"{task['action']} ({'desktop only' if desktop_only else 'desktop or spoken code'})")
        return self.db.one("SELECT * FROM approvals WHERE id=?", (aid,))

    def pending(self) -> list[dict]:
        self.expire_due()
        rows = self.db.query("SELECT * FROM approvals WHERE status='pending' ORDER BY created")
        for r in rows:
            t = self.tasks.get(r["task_id"])
            r["task"] = t
        return rows

    def _decide(self, approval: dict, status: str, who: str) -> None:
        self.db.execute("UPDATE approvals SET status=?, decided_by=?, decided_at=? WHERE id=?",
                        (status, who, self.clock(), approval["id"]))

    def approve(self, task_ref: str | int, principal: str) -> dict:
        """Desktop approval (click)."""
        if principal != "desktop":
            raise ApprovalError("only the desktop can approve with a click")
        task = self.tasks.get(task_ref)
        a = self._pending_for(task)
        if self.clock() > a["expires"]:
            self.expire_due()
            raise ApprovalError("approval expired")
        self._decide(a, "approved", "desktop")
        self.tasks.set_status(task["id"], T.PENDING, detail="approved on desktop")
        self.audit.record("desktop", "approval.approve", "ok", task_id=task["id"], detail=task["action"])
        return self.tasks.get(task["id"])

    def deny(self, task_ref: str | int, principal: str) -> dict:
        task = self.tasks.get(task_ref)
        a = self._pending_for(task)
        self._decide(a, "denied", principal)
        self.tasks.set_status(task["id"], T.CANCELLED, error="approval denied")
        self.audit.record(principal, "approval.deny", "ok", task_id=task["id"], detail=task["action"])
        return self.tasks.get(task["id"])

    def confirm_code(self, code: str, principal: str) -> dict:
        """Spoken one-time code (Alexa / voice). Single use, task-bound, rate limited."""
        now = self.clock()
        locked_until = float(self.kv.get("otp_locked_until", "0") or 0)
        if now < locked_until:
            self.audit.record(principal, "approval.code", "denied", detail="locked out")
            raise ApprovalError("too many wrong codes; confirmations are locked for a few minutes")
        self.expire_due()
        code = "".join(ch for ch in str(code) if ch in "0123456789")
        match = None
        for r in self.db.query("SELECT * FROM approvals WHERE status='pending' AND otp_allowed=1 AND code IS NOT NULL"):
            if hmac.compare_digest(r["code"], code):
                match = r
        if not match:
            fails = int(self.kv.get("otp_failures", "0") or 0) + 1
            self.kv.set("otp_failures", str(fails))
            if fails >= self.max_failures:
                self.kv.set("otp_locked_until", str(now + self.lockout))
                self.kv.set("otp_failures", "0")
            self.audit.record(principal, "approval.code", "denied", detail="wrong or expired code")
            raise ApprovalError("that code is not valid")
        self.kv.set("otp_failures", "0")
        self._decide(match, "approved", f"code:{principal}")
        task = self.tasks.get(match["task_id"])
        self.tasks.set_status(task["id"], T.PENDING, detail=f"approved by spoken code ({principal})")
        self.audit.record(principal, "approval.code", "ok", task_id=task["id"], detail=task["action"])
        return self.tasks.get(task["id"])

    def _pending_for(self, task: dict | None) -> dict:
        if not task:
            raise ApprovalError("no such task")
        a = self.db.one("SELECT * FROM approvals WHERE task_id=? AND status='pending'", (task["id"],))
        if not a:
            raise ApprovalError("that task is not waiting for approval")
        return a

    def expire_due(self) -> list[str]:
        now = self.clock()
        out = []
        for a in self.db.query("SELECT * FROM approvals WHERE status='pending' AND expires<=?", (now,)):
            self._decide(a, "expired", "system")
            self.tasks.set_status(a["task_id"], T.FAILED, error="approval expired (nobody confirmed in time)")
            self.audit.record("system", "approval.expire", "expired", task_id=a["task_id"])
            out.append(a["task_id"])
        return out
