"""Task queue: IDs, short numbers, priorities, statuses, dedupe, approvals' target state."""
from __future__ import annotations

import json
import time
from typing import Any

from .db import Database
from .util import Clock, canonical, new_id

PENDING, AWAITING, RUNNING, COMPLETED, FAILED, CANCELLED = (
    "pending", "awaiting_approval", "running", "completed", "failed", "cancelled")
ACTIVE = (PENDING, AWAITING, RUNNING)
TERMINAL = (COMPLETED, FAILED, CANCELLED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  num INTEGER NOT NULL UNIQUE,
  action TEXT NOT NULL,
  params TEXT NOT NULL,
  origin TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 3,
  status TEXT NOT NULL,
  risk TEXT,
  dedupe_key TEXT NOT NULL,
  summary TEXT,
  result TEXT,
  error TEXT,
  detail TEXT,
  preapproved INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  updated REAL NOT NULL,
  started REAL,
  finished REAL
);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status, priority, created);
"""


def dedupe_key(action: str, params: dict) -> str:
    return action + "|" + canonical(params)


def _row(r: dict | None) -> dict | None:
    if r is None:
        return None
    r = dict(r)
    r["params"] = json.loads(r["params"])
    r["result"] = json.loads(r["result"]) if r["result"] else None
    r["preapproved"] = bool(r["preapproved"])
    return r


class TaskQueue:
    def __init__(self, db: Database, clock: Clock = time.time):
        self.db, self.clock = db, clock
        db.script(SCHEMA)

    def submit(self, action: str, params: dict, origin: str, *, priority: int = 3, status: str = PENDING,
               risk: str | None = None, summary: str | None = None, preapproved: bool = False,
               error: str | None = None, dedupe: bool = True) -> tuple[dict, bool]:
        """Returns (task, created). If an identical task is still active, returns that one."""
        priority = max(1, min(5, int(priority)))
        key = dedupe_key(action, params)
        with self.db.transaction():
            if dedupe:
                dup = self.db.one(
                    "SELECT * FROM tasks WHERE dedupe_key=? AND status IN ('pending','awaiting_approval','running') "
                    "ORDER BY num LIMIT 1", (key,))
                if dup:
                    return _row(dup), False
            n = (self.db.one("SELECT COALESCE(MAX(num),0)+1 n FROM tasks") or {"n": 1})["n"]
            tid, ts = new_id(), self.clock()
            finished = ts if status in TERMINAL else None
            self.db.execute(
                "INSERT INTO tasks(id,num,action,params,origin,priority,status,risk,dedupe_key,summary,error,"
                "preapproved,created,updated,finished) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, n, action, canonical(params), origin, priority, status, risk, key, summary, error,
                 int(preapproved), ts, ts, finished))
            return self.get(tid), True

    def get(self, ref: str | int) -> dict | None:
        if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
            return _row(self.db.one("SELECT * FROM tasks WHERE num=?", (int(ref),)))
        return _row(self.db.one("SELECT * FROM tasks WHERE id=?", (ref,)))

    def list(self, status: str | list[str] | None = None, limit: int = 100) -> list[dict]:
        if status is None:
            rows = self.db.query("SELECT * FROM tasks ORDER BY num DESC LIMIT ?", (limit,))
        else:
            sts = [status] if isinstance(status, str) else list(status)
            q = ",".join("?" * len(sts))
            rows = self.db.query(f"SELECT * FROM tasks WHERE status IN ({q}) ORDER BY num DESC LIMIT ?", (*sts, limit))
        return [_row(r) for r in rows]

    def last(self, origin: str | None = None) -> dict | None:
        if origin:
            return _row(self.db.one("SELECT * FROM tasks WHERE origin=? ORDER BY num DESC LIMIT 1", (origin,)))
        return _row(self.db.one("SELECT * FROM tasks ORDER BY num DESC LIMIT 1"))

    def set_status(self, task_id: str, status: str, *, result: Any = None, error: str | None = None,
                   detail: str | None = None) -> dict:
        ts = self.clock()
        sets = ["status=?", "updated=?"]
        vals: list[Any] = [status, ts]
        if status == RUNNING:
            sets.append("started=?"); vals.append(ts)
        if status in TERMINAL:
            sets.append("finished=?"); vals.append(ts)
        if result is not None:
            sets.append("result=?"); vals.append(canonical(result))
        if error is not None:
            sets.append("error=?"); vals.append(error[:2000])
        if detail is not None:
            sets.append("detail=?"); vals.append(detail[:500])
        self.db.execute(f"UPDATE tasks SET {','.join(sets)} WHERE id=? AND status NOT IN ('completed','failed','cancelled')",
                        (*vals, task_id))
        return self.get(task_id)

    def touch(self, task_id: str, *, detail: str | None = None, result=None) -> None:
        sets, vals = ["updated=?"], [self.clock()]
        if detail is not None:
            sets.append("detail=?"); vals.append(detail[:500])
        if result is not None:
            sets.append("result=?"); vals.append(canonical(result))
        self.db.execute(f"UPDATE tasks SET {','.join(sets)} WHERE id=?", (*vals, task_id))

    def runnable(self, limit: int = 20) -> list[dict]:
        rows = self.db.query("SELECT * FROM tasks WHERE status='pending' ORDER BY priority, created LIMIT ?", (limit,))
        return [_row(r) for r in rows]

    def counts(self) -> dict[str, int]:
        return {r["status"]: r["c"] for r in self.db.query("SELECT status, COUNT(*) c FROM tasks GROUP BY status")}

    def cancel_active(self, reason: str) -> int:
        ts = self.clock()
        cur = self.db.execute(
            "UPDATE tasks SET status='cancelled', error=?, updated=?, finished=? "
            "WHERE status IN ('pending','awaiting_approval','running')", (reason, ts, ts))
        return cur.rowcount


class LockTable:
    """Named resource locks with expiry (persisted)."""

    def __init__(self, db: Database, clock: Clock = time.time, table: str = "locks"):
        self.db, self.clock, self.table = db, clock, table
        db.script(f"CREATE TABLE IF NOT EXISTS {table}(resource TEXT PRIMARY KEY, holder TEXT NOT NULL, "
                  f"acquired REAL NOT NULL, expires REAL NOT NULL);")

    def acquire(self, resource: str, holder: str, ttl: float) -> bool:
        with self.db.transaction():
            now = self.clock()
            self.db.execute(f"DELETE FROM {self.table} WHERE expires<=?", (now,))
            cur = self.db.one(f"SELECT holder FROM {self.table} WHERE resource=?", (resource,))
            if cur and cur["holder"] != holder:
                return False
            self.db.execute(
                f"INSERT INTO {self.table}(resource,holder,acquired,expires) VALUES(?,?,?,?) "
                f"ON CONFLICT(resource) DO UPDATE SET expires=excluded.expires", (resource, holder, now, now + ttl))
            return True

    def release(self, resource: str, holder: str) -> None:
        self.db.execute(f"DELETE FROM {self.table} WHERE resource=? AND holder=?", (resource, holder))

    def release_all(self, holder: str) -> None:
        self.db.execute(f"DELETE FROM {self.table} WHERE holder=?", (holder,))

    def holder(self, resource: str) -> str | None:
        self.db.execute(f"DELETE FROM {self.table} WHERE expires<=?", (self.clock(),))
        r = self.db.one(f"SELECT holder FROM {self.table} WHERE resource=?", (resource,))
        return r["holder"] if r else None

    def all(self) -> list[dict]:
        self.db.execute(f"DELETE FROM {self.table} WHERE expires<=?", (self.clock(),))
        return self.db.query(f"SELECT * FROM {self.table} ORDER BY resource")
