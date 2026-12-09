"""Agent-to-agent bridge between JARVIS and Aiden's Server Manager.

JARVIS never performs server work itself. It writes *requests* to a queue; Server Manager (through an
authorized integration: scheduled polling of the HTTP API, or a manual hand-off) claims them, does
the work, verifies it and reports a result. Nothing is ever auto-completed here.
"""
from __future__ import annotations

import json
import re
import time
from typing import Callable

from ..audit import AuditLog
from ..config import Config
from ..db import Database
from ..memory import Memory
from ..tasks import LockTable
from ..util import Clock, canonical, new_id, parse_num

SCHEMA = """
CREATE TABLE IF NOT EXISTS bridge_requests (
  id TEXT PRIMARY KEY,
  num INTEGER NOT NULL UNIQUE,
  action TEXT NOT NULL,
  params TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 3,
  status TEXT NOT NULL,
  dedupe_key TEXT NOT NULL,
  resource TEXT,
  mutating INTEGER NOT NULL DEFAULT 0,
  requested_by TEXT NOT NULL,
  summary TEXT,
  created REAL NOT NULL,
  updated REAL NOT NULL,
  expires REAL NOT NULL,
  claimed_by TEXT,
  claimed_at REAL,
  lease_until REAL,
  completed_at REAL,
  verified INTEGER,
  evidence TEXT,
  result TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS br_status ON bridge_requests(status, priority, created);
CREATE TABLE IF NOT EXISTS bridge_request_tasks (request_id TEXT NOT NULL, task_id TEXT NOT NULL, PRIMARY KEY(request_id, task_id));
CREATE TABLE IF NOT EXISTS bridge_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL,
  request_id TEXT, num INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS bridge_agents (name TEXT PRIMARY KEY, last_heartbeat REAL NOT NULL, info TEXT);
"""

# What JARVIS may ask Server Manager to do. `mutating` requests take an exclusive resource lock.
SERVER_ACTIONS: dict[str, dict] = {
    "minecraft.status":  {"resource": "minecraft", "mutating": False, "desc": "Is the Minecraft Paper server up? players, TPS"},
    "minecraft.restart": {"resource": "minecraft", "mutating": True,  "desc": "Restart the Minecraft Paper server (Geyser/Floodgate included)"},
    "minecraft.start":   {"resource": "minecraft", "mutating": True,  "desc": "Start the Minecraft server"},
    "minecraft.stop":    {"resource": "minecraft", "mutating": True,  "desc": "Stop the Minecraft server"},
    "pihole.status":     {"resource": "pihole", "mutating": False, "desc": "Pi-hole status and blocking state"},
    "uptimekuma.status": {"resource": "uptimekuma", "mutating": False, "desc": "Uptime Kuma monitor summary"},
    "server.status":     {"resource": "infrastructure", "mutating": False, "desc": "Overall infrastructure health"},
    "server.diagnose":   {"resource": "infrastructure", "mutating": False, "desc": "Diagnose errors in server logs and services"},
    "server.custom":     {"resource": "infrastructure", "mutating": True, "desc": "Free-text request for Server Manager (params.request)"},
}
FACT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,63}$")
AGENT_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,40}$")
TERMINAL = ("completed", "failed", "cancelled")


class BridgeError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


class BridgeConflict(BridgeError):
    def __init__(self, msg: str):
        super().__init__(msg, 409)


def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    r = dict(r)
    r["params"] = json.loads(r["params"])
    r["result"] = json.loads(r["result"]) if r["result"] else None
    r["mutating"] = bool(r["mutating"])
    r["verified"] = None if r["verified"] is None else bool(r["verified"])
    return r


class BridgeService:
    def __init__(self, cfg: Config, memory: Memory, audit: AuditLog, clock: Clock = time.time):
        self.cfg, self.mem, self.audit, self.clock = cfg, memory, audit, clock
        self.db: Database = memory.shared
        self.db.script(SCHEMA)
        self.locks = LockTable(self.db, clock, table="bridge_locks")
        self.on_finish: Callable[[dict, list[str]], None] | None = None   # (request, linked task ids)
        self.on_event: Callable[[str, dict], None] | None = None

    # ------------------------------------------------------------------ helpers
    def _log(self, actor: str, event: str, req: dict | None = None, detail: str = "") -> None:
        self.db.execute("INSERT INTO bridge_log(ts,actor,event,request_id,num,detail) VALUES(?,?,?,?,?,?)",
                        (self.clock(), actor, event, req["id"] if req else None, req["num"] if req else None, detail[:500]))
        if self.on_event:
            self.on_event("bridge", {"event": event, "num": req["num"] if req else None, "actor": actor})

    def get(self, ref: str | int) -> dict | None:
        n = parse_num(ref)
        if n is not None:
            return _row(self.db.one("SELECT * FROM bridge_requests WHERE num=?", (n,)))
        return _row(self.db.one("SELECT * FROM bridge_requests WHERE id=?", (ref,)))

    def task_ids(self, request_id: str) -> list[str]:
        return [r["task_id"] for r in self.db.query("SELECT task_id FROM bridge_request_tasks WHERE request_id=?", (request_id,))]

    # ------------------------------------------------------------------ JARVIS side
    def submit(self, action: str, params: dict, *, requested_by: str, priority: int = 3,
               task_id: str | None = None, summary: str | None = None) -> tuple[dict, bool]:
        spec = SERVER_ACTIONS.get(action)
        if not spec:
            raise BridgeError(f"'{action}' is not a Server Manager action")
        if action == "server.custom" and not str(params.get("request", "")).strip():
            raise BridgeError("server.custom needs a request")
        key = action + "|" + canonical(params)
        with self.db.transaction():
            self.expire_due()
            dup = self.db.one("SELECT * FROM bridge_requests WHERE dedupe_key=? AND status IN ('pending','running') "
                              "ORDER BY num LIMIT 1", (key,))
            if dup:
                if task_id:
                    self.db.execute("INSERT OR IGNORE INTO bridge_request_tasks VALUES(?,?)", (dup["id"], task_id))
                self._log("jarvis", "duplicate-suppressed", _row(dup), "identical request already open")
                return _row(dup), False
            if spec["mutating"]:
                clash = self.db.one(
                    "SELECT * FROM bridge_requests WHERE resource=? AND mutating=1 AND status IN ('pending','running') LIMIT 1",
                    (spec["resource"],))
                if clash:
                    raise BridgeConflict(f"conflicts with request #{clash['num']} ({clash['action']}, {clash['status']}) "
                                         f"on {spec['resource']}")
            ts = self.clock()
            num = self.db.one("SELECT COALESCE(MAX(num),0)+1 n FROM bridge_requests")["n"]
            rid = new_id()
            self.db.execute(
                "INSERT INTO bridge_requests(id,num,action,params,priority,status,dedupe_key,resource,mutating,requested_by,"
                "summary,created,updated,expires) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, num, action, canonical(params), max(1, min(5, priority)), "pending", key, spec["resource"],
                 int(spec["mutating"]), requested_by, summary or spec["desc"], ts, ts, ts + self.cfg.bridge_request_ttl))
            if task_id:
                self.db.execute("INSERT INTO bridge_request_tasks VALUES(?,?)", (rid, task_id))
            req = self.get(rid)
        self._log("jarvis", "submitted", req, f"{action} p{req['priority']} by {requested_by}")
        self.audit.record("system", f"bridge.submit:{action}", "queued", params=params, task_id=task_id,
                          detail=f"request #{req['num']}")
        return req, True

    def link_task(self, request_id: str, task_id: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO bridge_request_tasks VALUES(?,?)", (request_id, task_id))

    def cancel(self, ref, actor: str = "jarvis") -> dict:
        req = self.get(ref)
        if not req:
            raise BridgeError("no such request", 404)
        if req["status"] != "pending":
            raise BridgeError(f"request #{req['num']} is {req['status']}; only unclaimed requests can be cancelled", 409)
        self.db.execute("UPDATE bridge_requests SET status='cancelled', updated=?, completed_at=?, error=? WHERE id=?",
                        (self.clock(), self.clock(), f"cancelled by {actor}", req["id"]))
        req = self.get(req["id"])
        self._log(actor, "cancelled", req)
        self._finish(req)
        return req

    def list(self, status: str | None = None, limit: int = 100) -> list[dict]:
        self.expire_due()
        limit = max(1, min(int(limit), 500))      # SQLite treats a negative LIMIT as "no limit"
        if status:
            rows = self.db.query("SELECT * FROM bridge_requests WHERE status=? ORDER BY num DESC LIMIT ?", (status, limit))
        else:
            rows = self.db.query("SELECT * FROM bridge_requests ORDER BY num DESC LIMIT ?", (limit,))
        return [_row(r) for r in rows]

    def activity(self, limit: int = 100) -> list[dict]:
        return self.db.query("SELECT * FROM bridge_log ORDER BY id DESC LIMIT ?", (limit,))

    # ------------------------------------------------------------------ availability
    def agents(self) -> list[dict]:
        now = self.clock()
        out = []
        for a in self.db.query("SELECT * FROM bridge_agents ORDER BY last_heartbeat DESC"):
            age = now - a["last_heartbeat"]
            out.append({"name": a["name"], "last_heartbeat": a["last_heartbeat"], "age_s": age,
                        "state": "online" if age <= self.cfg.agent_online_seconds else "offline",
                        "info": json.loads(a["info"]) if a["info"] else {}})
        return out

    def availability(self) -> dict:
        """unknown = Server Manager has never checked in (we do NOT assume it exists)."""
        ags = self.agents()
        if not ags:
            return {"state": "unknown", "detail": "Server Manager has never checked in. Use scheduled polling or a manual hand-off.",
                    "agents": []}
        best = ags[0]
        return {"state": best["state"], "detail": f"{best['name']} last checked in {int(best['age_s'])}s ago",
                "last_heartbeat": best["last_heartbeat"], "agents": ags}

    def heartbeat(self, agent: str, info: dict | None = None) -> dict:
        if not AGENT_RE.match(agent):
            raise BridgeError("invalid agent name")
        info_json = canonical(info or {})[:2000]
        self.db.execute("INSERT INTO bridge_agents(name,last_heartbeat,info) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE "
                        "SET last_heartbeat=excluded.last_heartbeat, info=excluded.info", (agent, self.clock(), info_json))
        self._log(agent, "heartbeat")
        return {"ok": True, "server_time": self.clock()}

    # ------------------------------------------------------------------ agent side
    def pending_for_agent(self, limit: int = 20) -> list[dict]:
        self.expire_due()
        limit = max(1, min(int(limit), 100))
        rows = self.db.query("SELECT * FROM bridge_requests WHERE status='pending' ORDER BY priority, created LIMIT ?", (limit,))
        return [self.public_view(_row(r)) for r in rows]

    @staticmethod
    def public_view(r: dict) -> dict:
        """Only what Server Manager needs. No task IDs, no conversations, no principal details."""
        return {k: r[k] for k in ("id", "num", "action", "params", "priority", "status", "summary", "created", "expires",
                                  "claimed_by", "lease_until", "verified", "evidence", "error", "resource", "mutating")}

    def claim(self, ref, agent: str) -> dict:
        if not agent.startswith("manual:"):     # a human pasting results is not an online agent
            self.heartbeat(agent)
        with self.db.transaction():
            self.expire_due()
            req = self.get(ref)
            if not req:
                raise BridgeError("no such request", 404)
            if req["status"] != "pending":
                raise BridgeConflict(f"request #{req['num']} is already {req['status']}")
            lease = self.cfg.bridge_lease_seconds
            if req["mutating"] and not self.locks.acquire(req["resource"], req["id"], lease):
                raise BridgeConflict(f"resource '{req['resource']}' is locked by another request")
            ts = self.clock()
            self.db.execute("UPDATE bridge_requests SET status='running', claimed_by=?, claimed_at=?, lease_until=?, updated=? "
                            "WHERE id=?", (agent, ts, ts + lease, ts, req["id"]))
            req = self.get(req["id"])
        self._log(agent, "claimed", req)
        self.audit.record("system", f"bridge.claim:{req['action']}", "running", detail=f"#{req['num']} by {agent}")
        return req

    def report(self, ref, agent: str, *, status: str, verified: bool = False, evidence: str = "",
               result: dict | None = None, error: str = "", manual: bool = False) -> dict:
        if status not in ("completed", "failed"):
            raise BridgeError("status must be 'completed' or 'failed'")
        if not manual:
            self.heartbeat(agent)
        with self.db.transaction():
            req = self.get(ref)
            if not req:
                raise BridgeError("no such request", 404)
            if req["status"] in TERMINAL:
                raise BridgeConflict(f"request #{req['num']} is already {req['status']}")
            if not manual:
                if req["status"] != "running" or req["claimed_by"] != agent:
                    raise BridgeConflict(f"request #{req['num']} must be claimed by {agent} before reporting")
            ts = self.clock()
            self.db.execute(
                "UPDATE bridge_requests SET status=?, verified=?, evidence=?, result=?, error=?, completed_at=?, updated=?, "
                "claimed_by=COALESCE(claimed_by, ?) WHERE id=?",
                (status, int(bool(verified)) if status == "completed" else 0, evidence[:2000],
                 canonical(result) if result is not None else None, error[:2000] or None, ts, ts, agent, req["id"]))
            self.locks.release(req["resource"], req["id"])
            req = self.get(req["id"])
        self._log(agent, f"result:{status}", req, f"verified={req['verified']} {evidence[:120]}")
        self.audit.record("system", f"bridge.result:{req['action']}", status, task_id=None,
                          detail=f"#{req['num']} by {agent} verified={req['verified']}")
        self._finish(req)
        return req

    def expire_due(self) -> list[dict]:
        now = self.clock()
        done = []
        for r in self.db.query("SELECT * FROM bridge_requests WHERE (status='pending' AND expires<=?) OR "
                               "(status='running' AND lease_until<=?)", (now, now)):
            why = ("expired: Server Manager never picked this up" if r["status"] == "pending"
                   else f"lease expired: {r['claimed_by']} claimed it but never reported a result")
            self.db.execute("UPDATE bridge_requests SET status='failed', error=?, completed_at=?, updated=?, verified=0 WHERE id=?",
                            (why, now, now, r["id"]))
            self.locks.release(r["resource"], r["id"])
            req = self.get(r["id"])
            self._log("system", "expired", req, why)
            self._finish(req)
            done.append(req)
        return done

    def _finish(self, req: dict) -> None:
        if self.on_finish:
            self.on_finish(req, self.task_ids(req["id"]))

    # ------------------------------------------------------------------ infra facts
    def set_fact(self, key: str, value, source: str) -> None:
        if not FACT_KEY_RE.match(key):
            raise BridgeError("invalid fact key")
        if len(canonical(value)) > 4096:
            raise BridgeError("fact too large")
        self.mem.set_fact(key, value, source)
        self._log(source, "infra-fact", None, key)

    def facts(self) -> list[dict]:
        return self.mem.facts()

    # ------------------------------------------------------------------ human-readable status
    def describe(self, req: dict) -> str:
        n, act = req["num"], req["action"].replace(".", " ")
        s = req["status"]
        if s == "pending":
            av = self.availability()
            if av["state"] == "online":
                return f"Request {n}, {act}, is waiting for Server Manager to pick it up."
            if av["state"] == "offline":
                return f"Request {n}, {act}, is queued, but Server Manager hasn't checked in recently."
            return f"Request {n}, {act}, is queued. Server Manager has never checked in, so it needs a manual hand-off."
        if s == "running":
            return f"Server Manager is working on request {n}, {act}."
        if s == "completed":
            ev = f" {req['evidence']}" if req.get("evidence") else ""
            if req["verified"]:
                return f"Server Manager reports {act} completed and verified.{ev}"
            return f"Server Manager reports {act} completed, but it did not verify the result.{ev}"
        if s == "failed":
            return f"Request {n}, {act}, failed: {req.get('error') or 'Server Manager reported a failure'}."
        return f"Request {n}, {act}, was cancelled."
