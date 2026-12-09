"""Automations: scheduled actions that go through exactly the same policy gate as everything else."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from .security import DESTRUCTIVE
from .util import canonical, new_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS automations (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  schedule TEXT NOT NULL,
  action TEXT NOT NULL,
  params TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  preapproved INTEGER NOT NULL DEFAULT 0,
  priority INTEGER NOT NULL DEFAULT 3,
  created REAL NOT NULL,
  next_run REAL,
  last_run REAL,
  last_task INTEGER,
  last_outcome TEXT,
  runs INTEGER NOT NULL DEFAULT 0
);
"""
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class ScheduleError(ValueError):
    pass


def parse_schedule(text: str) -> tuple[str, dict]:
    t = text.strip().lower()
    m = re.fullmatch(r"every ([0-9]{1,6})\s*([smhd])", t)
    if m:
        secs = int(m.group(1)) * UNIT[m.group(2)]
        if secs < 30:
            raise ScheduleError("the shortest interval is 30 seconds")
        if secs > 366 * 86400:
            raise ScheduleError("the longest interval is a year")
        return "every", {"seconds": secs}
    m = re.fullmatch(r"daily ([0-9]{1,2}):([0-9]{2})", t)
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return "daily", {"h": int(m.group(1)), "m": int(m.group(2))}
    m = re.fullmatch(r"weekly (mon|tue|wed|thu|fri|sat|sun) ([0-9]{1,2}):([0-9]{2})", t)
    if m and int(m.group(2)) < 24 and int(m.group(3)) < 60:
        return "weekly", {"d": DAYS.index(m.group(1)), "h": int(m.group(2)), "m": int(m.group(3))}
    m = re.fullmatch(r"once ([0-9]{4}-[0-9]{2}-[0-9]{2}) ([0-9]{1,2}):([0-9]{2})", t)
    if m:
        try:
            when = datetime.strptime(f"{m.group(1)} {m.group(2)}:{m.group(3)}", "%Y-%m-%d %H:%M")
        except ValueError:
            raise ScheduleError("that date/time doesn't exist")
        return "once", {"ts": when.timestamp()}
    raise ScheduleError("use: 'every 5m' | 'daily 08:30' | 'weekly mon 09:00' | 'once 2026-12-31 23:00' (local time)")


def next_run(kind: str, spec: dict, after: float) -> float | None:
    if kind == "every":
        return after + spec["seconds"]
    if kind == "once":
        return spec["ts"] if spec["ts"] > after else None
    base = datetime.fromtimestamp(after)
    if kind == "daily":
        cand = base.replace(hour=spec["h"], minute=spec["m"], second=0, microsecond=0)
        if cand <= base:
            cand += timedelta(days=1)
        return cand.timestamp()
    if kind == "weekly":
        cand = base.replace(hour=spec["h"], minute=spec["m"], second=0, microsecond=0)
        cand += timedelta(days=(spec["d"] - cand.weekday()) % 7)
        if cand <= base:
            cand += timedelta(days=7)
        return cand.timestamp()
    raise ScheduleError(kind)


class Scheduler:
    def __init__(self, core):
        self.core = core
        self.db = core.mem.profile
        self.db.script(SCHEMA)

    def _row(self, r: dict | None) -> dict | None:
        if r:
            r["params"] = json.loads(r["params"])
            r["enabled"], r["preapproved"] = bool(r["enabled"]), bool(r["preapproved"])
        return r

    def list(self) -> list[dict]:
        return [self._row(r) for r in self.db.query("SELECT * FROM automations ORDER BY created")]

    def get(self, aid: str) -> dict | None:
        return self._row(self.db.one("SELECT * FROM automations WHERE id=?", (aid,)))

    def create(self, name: str, schedule: str, action: str, params: dict | None = None, *,
               preapproved: bool = False, priority: int = 3, enabled: bool = True) -> dict:
        kind, spec = parse_schedule(schedule)
        a = self.core.registry.get(action)
        clean = a.clean(params)
        if a.risk_for(clean) == DESTRUCTIVE:
            preapproved = False                    # destructive automations always ask on the desktop
        now = self.core.clock()
        nxt = next_run(kind, spec, now)
        if nxt is None:
            raise ScheduleError("that time is in the past")
        aid = new_id()
        self.db.execute("INSERT INTO automations(id,name,schedule,action,params,enabled,preapproved,priority,created,next_run) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (aid, name[:80], schedule.strip().lower(), action, canonical(clean), int(enabled), int(preapproved),
                         priority, now, nxt))
        self.core.audit.record("desktop", "automation.create", "ok", params={"name": name, "schedule": schedule, "action": action,
                                                                            "preapproved": preapproved}, detail=aid)
        return self.get(aid)

    def update(self, aid: str, **fields) -> dict:
        cur = self.get(aid)
        if not cur:
            raise KeyError(aid)
        if "enabled" in fields:
            self.db.execute("UPDATE automations SET enabled=? WHERE id=?", (int(bool(fields["enabled"])), aid))
            if fields["enabled"]:
                kind, spec = parse_schedule(cur["schedule"])
                self.db.execute("UPDATE automations SET next_run=? WHERE id=?", (next_run(kind, spec, self.core.clock()), aid))
        if "preapproved" in fields:
            a = self.core.registry.get(cur["action"])
            ok = bool(fields["preapproved"]) and a.risk_for(cur["params"]) != DESTRUCTIVE
            self.db.execute("UPDATE automations SET preapproved=? WHERE id=?", (int(ok), aid))
        self.core.audit.record("desktop", "automation.update", "ok", params=fields, detail=aid)
        return self.get(aid)

    def delete(self, aid: str) -> None:
        self.db.execute("DELETE FROM automations WHERE id=?", (aid,))
        self.core.audit.record("desktop", "automation.delete", "ok", detail=aid)

    def run_now(self, aid: str) -> dict:
        a = self.get(aid)
        if not a:
            raise KeyError(aid)
        return self._fire(a, self.core.clock(), advance=False)

    def tick(self) -> int:
        """Fire everything that's due. Missed runs while JARVIS was off are skipped, never replayed in a burst."""
        now = self.core.clock()
        n = 0
        for a in self.db.query("SELECT * FROM automations WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=?", (now,)):
            self._fire(self._row(a), now)
            n += 1
        return n

    def _fire(self, a: dict, now: float, advance: bool = True) -> dict:
        outcome, num = "", None
        try:
            sub = self.core.submit_action(a["action"], a["params"], "scheduler", priority=a["priority"],
                                          summary=f"[automation] {a['name']}", preapproved=a["preapproved"])
            outcome, num = sub.outcome, sub.task["num"]
        except Exception as e:                       # e-stop, validation... never kill the scheduler
            outcome = f"skipped: {type(e).__name__}: {e}"[:200]
        if advance:
            kind, spec = parse_schedule(a["schedule"])
            nxt = next_run(kind, spec, now)
            self.db.execute("UPDATE automations SET next_run=?, enabled=? WHERE id=?",
                            (nxt, int(nxt is not None and a["enabled"]), a["id"]))
        self.db.execute("UPDATE automations SET last_run=?, last_task=?, last_outcome=?, runs=runs+1 WHERE id=?",
                        (now, num, outcome, a["id"]))
        self.core.events.publish("automation", {"id": a["id"], "name": a["name"], "outcome": outcome})
        return self.get(a["id"])
