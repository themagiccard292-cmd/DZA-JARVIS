import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from jarvis import tasks as T
from jarvis.api.public import create_public_app
from jarvis.bridge import BridgeConflict, BridgeError
from jarvis.bridge import handoff
from jarvis.bridge_client import BridgeClient
from jarvis.core import Jarvis


@pytest.fixture
def jv(cfg, clock):
    return Jarvis(cfg, clock=clock)


@pytest.fixture
def agent_client(jv):
    app = create_public_app(jv)
    tok = jv.tokens.create("server-manager", ["bridge.agent"])
    http = TestClient(app, base_url="http://bridge.test")
    return BridgeClient("http://bridge.test", tok, client=http), http, jv


# ------------------------------------------------------------------ service level
def test_submit_dedupe_conflict_priority(jv):
    b = jv.bridge
    r1, c1 = b.submit("minecraft.restart", {}, requested_by="desktop", priority=2)
    r2, c2 = b.submit("minecraft.restart", {}, requested_by="alexa")
    assert c1 and not c2 and r1["id"] == r2["id"]                                   # duplicate prevention
    with pytest.raises(BridgeConflict, match="conflicts with request"):
        b.submit("minecraft.stop", {}, requested_by="desktop")                      # conflicting mutation on same resource
    s, _ = b.submit("minecraft.status", {}, requested_by="desktop", priority=5)     # read-only may coexist
    p, _ = b.submit("pihole.status", {}, requested_by="desktop", priority=1)
    assert [r["action"] for r in b.pending_for_agent()] == ["pihole.status", "minecraft.restart", "minecraft.status"]
    with pytest.raises(BridgeError):
        b.submit("rm.everything", {}, requested_by="x")
    with pytest.raises(BridgeError):
        b.submit("server.custom", {"request": "  "}, requested_by="x")


def test_claim_lock_report_lifecycle(jv):
    b = jv.bridge
    req, _ = b.submit("minecraft.restart", {}, requested_by="desktop")
    assert b.availability()["state"] == "unknown"                                   # never assumed online
    c = b.claim(req["id"], "sm")
    assert c["status"] == "running" and c["claimed_by"] == "sm"
    assert b.locks.holder("minecraft") == req["id"]
    with pytest.raises(BridgeConflict):
        b.claim(req["id"], "other")                                                 # no double-claim
    with pytest.raises(BridgeConflict):
        b.report(req["id"], "other", status="completed")                            # only the claimer may report
    done = b.report(req["id"], "sm", status="completed", verified=True, evidence="port 25565 open, 3 players")
    assert done["status"] == "completed" and done["verified"] is True
    assert b.locks.holder("minecraft") is None
    with pytest.raises(BridgeConflict):
        b.report(req["id"], "sm", status="failed")                                  # terminal is final
    assert "reports minecraft restart completed and verified" in b.describe(done)


def test_unverified_and_failed_are_described_honestly(jv):
    b = jv.bridge
    r, _ = b.submit("minecraft.restart", {}, requested_by="d")
    b.claim(r["id"], "sm")
    done = b.report(r["id"], "sm", status="completed", verified=False)
    assert "did not verify" in b.describe(done)
    r2, _ = b.submit("minecraft.start", {}, requested_by="d")
    b.claim(r2["id"], "sm")
    f = b.report(r2["id"], "sm", status="failed", error="java crashed")
    assert "failed: java crashed" in b.describe(f)


def test_expiry_of_unclaimed_and_abandoned(jv, clock):
    b = jv.bridge
    r, _ = b.submit("minecraft.restart", {}, requested_by="d")
    clock.advance(jv.cfg.bridge_request_ttl + 1)
    b.expire_due()
    got = b.get(r["id"])
    assert got["status"] == "failed" and "never picked this up" in got["error"]
    r2, _ = b.submit("minecraft.restart", {}, requested_by="d")
    b.claim(r2["id"], "sm")
    clock.advance(jv.cfg.bridge_lease_seconds + 1)
    b.expire_due()
    assert b.get(r2["id"])["status"] == "failed" and "never reported" in b.get(r2["id"])["error"]
    assert b.locks.holder("minecraft") is None                                      # lock freed, no deadlock


def test_cancel_only_unclaimed(jv):
    b = jv.bridge
    r, _ = b.submit("minecraft.restart", {}, requested_by="d")
    assert b.cancel(r["id"])["status"] == "cancelled"
    r2, _ = b.submit("minecraft.restart", {}, requested_by="d")
    b.claim(r2["id"], "sm")
    with pytest.raises(BridgeError, match="only unclaimed"):
        b.cancel(r2["id"])


def test_availability_states(jv, clock):
    b = jv.bridge
    assert b.availability()["state"] == "unknown"
    b.heartbeat("server-manager", {"v": 1})
    assert b.availability()["state"] == "online"
    clock.advance(jv.cfg.agent_online_seconds + 1)
    assert b.availability()["state"] == "offline"
    r, _ = b.submit("pihole.status", {}, requested_by="d")
    assert "hasn't checked in recently" in b.describe(r)


def test_public_view_leaks_no_private_data(jv):
    r, _ = jv.bridge.submit("minecraft.restart", {}, requested_by="alexa", task_id="TASKID123")
    pv = json.dumps(jv.bridge.public_view(r))
    assert "TASKID123" not in pv and "alexa" not in pv and "requested_by" not in pv


# ------------------------------------------------------------------ HTTP surface
def test_http_requires_agent_token_with_right_scope(agent_client):
    cl, http, jv = agent_client
    anon = TestClient(http.app, base_url="http://bridge.test")
    assert anon.get("/bridge/v1/requests").status_code == 401
    assert anon.get("/bridge/v1/requests", headers={"Authorization": "Bearer jv_nope"}).status_code == 401
    admin_tok = jv.tokens.create("ui", ["admin"])                                    # admin token is NOT a bridge token
    assert anon.get("/bridge/v1/requests", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 401
    assert any(a["outcome"] == "denied" and a["action"] == "bridge.auth" for a in jv.audit.tail(10))


def test_public_app_exposes_only_bridge_and_health(jv):
    app = create_public_app(jv)
    paths = set(app.openapi()["paths"])
    assert all(p.startswith("/bridge/v1") or p in ("/healthz",) for p in paths), paths
    c = TestClient(app)
    for p in ("/docs", "/openapi.json", "/api/tasks", "/api/shell", "/", "/ws/events"):
        assert c.get(p).status_code == 404, p


def test_http_full_flow_and_race_safety(agent_client):
    cl, http, jv = agent_client
    jv.bridge.submit("minecraft.restart", {}, requested_by="desktop")
    cl.heartbeat({"integration": "scheduled-task"})
    pending = cl.pending()
    assert len(pending) == 1 and pending[0]["action"] == "minecraft.restart" and "task_id" not in pending[0]
    c = cl.claim(pending[0]["id"])
    assert c["status"] == "running"
    with pytest.raises(RuntimeError, match="409"):
        cl.claim(pending[0]["id"])
    assert cl.pending() == []
    r = cl.report(pending[0]["id"], "completed", verified=True, evidence="restarted in 14s")
    assert r["status"] == "completed" and r["verified"] is True
    assert jv.bridge.availability()["state"] == "online"


def test_http_facts_roundtrip_and_validation(agent_client):
    cl, http, jv = agent_client
    cl.put_fact("minecraft.version", "1.21.4")
    assert cl.infra()["minecraft.version"]["value"] == "1.21.4"
    assert cl.infra()["minecraft.version"]["source"] == "agent:server-manager"
    with pytest.raises(RuntimeError, match="400"):
        cl.put_fact("Bad Key!", 1)
    with pytest.raises(RuntimeError, match="400"):
        cl.put_fact("big", "x" * 5000)


def test_http_estop_stops_handing_out_work(agent_client):
    cl, http, jv = agent_client
    r, _ = jv.bridge.submit("minecraft.restart", {}, requested_by="desktop")
    jv.engage_estop("desktop", "test")
    assert jv.bridge.get(r["id"])["status"] == "cancelled"                          # unclaimed work withdrawn
    resp = http.get("/bridge/v1/requests")
    assert resp.json() == {"requests": []} and resp.headers["x-jarvis-estop"] == "engaged"
    r2 = jv.bridge.get(r["id"])
    with pytest.raises(RuntimeError, match="423"):
        cl.claim(r2["id"])


def test_http_rate_limit_and_body_limit(jv):
    from jarvis.bridge.api import make_router
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(make_router(jv, rate_per_minute=3))
    tok = jv.tokens.create("sm", ["bridge.agent"])
    c = TestClient(app)
    h = {"Authorization": f"Bearer {tok}"}
    codes = [c.get("/bridge/v1/info", headers=h).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    big = TestClient(create_public_app(jv)).post("/bridge/v1/heartbeat", content=b"x" * 70000,
                                                  headers={"Authorization": f"Bearer {tok}", "content-type": "application/json"})
    assert big.status_code == 413


# ------------------------------------------------------------------ hand-off
def test_handoff_roundtrip_manual_results(jv):
    b = jv.bridge
    r1, _ = b.submit("minecraft.restart", {}, requested_by="d", priority=2)
    r2, _ = b.submit("pihole.status", {}, requested_by="d")
    pkt = handoff.export_packet(b)
    assert "REQUEST" in pkt and "minecraft.restart" in pkt and handoff.verify_checksum(pkt)
    assert not handoff.verify_checksum(pkt.replace("minecraft.restart", "minecraft.stop"))      # truncated/edited copy is detectable
    reply = f"""Sure!
RESULT {r1['num']}
status: completed
verified: yes
evidence: players reconnected, TPS 20
RESULT #{r2['num']}
Status: Failed
verified: no
error: pihole-FTL not reachable
"""
    done = handoff.apply_results(b, reply, "dean")
    assert [d["status"] for d in done] == ["completed", "failed"]
    assert b.get(r1["id"])["verified"] is True and b.get(r1["id"])["claimed_by"] == "manual:dean"
    assert b.availability()["state"] == "unknown"                                   # a human pasting is NOT an online agent


def test_handoff_rejects_garbage(jv):
    with pytest.raises(BridgeError):
        handoff.parse_results("looks good to me!")
    with pytest.raises(BridgeError):
        handoff.parse_results("RESULT 1\nstatus: maybe\n")
    with pytest.raises(BridgeError, match="does not exist"):
        handoff.apply_results(jv.bridge, "RESULT 99\nstatus: completed\nverified: yes\n", "dean")
    with pytest.raises(BridgeError, match="no pending"):
        handoff.export_packet(jv.bridge)


# ------------------------------------------------------------------ end to end through the core
async def test_end_to_end_restart_minecraft(cfg):
    """Dean asks -> JARVIS submits -> Server Manager (HTTP) processes+verifies -> JARVIS reports."""
    jv = Jarvis(cfg)
    await jv.start()
    http = TestClient(create_public_app(jv), base_url="http://bridge.test")
    cl = BridgeClient("http://bridge.test", jv.tokens.create("sm", ["bridge.agent"]), client=http)
    try:
        r = await jv.command("restart minecraft", "desktop")
        sub = r.submissions[0]
        assert sub.outcome == "awaiting_approval" and "approval" in r.reply.lower()          # mutating => confirm first
        assert jv.bridge.list() == []                                                        # nothing sent before approval
        jv.approvals.approve(sub.task["id"], "desktop")
        t = await jv.wait_task(sub.task, 5)
        assert t["status"] == T.RUNNING and t["result"]["waiting"]                           # honest: waiting, not "done"
        assert "never checked in" in t["result"]["summary"] or "Server Manager" in t["result"]["summary"]
        status_now = (await jv.command(f"status of task {t['num']}", "desktop")).reply
        assert "in progress" in status_now
        # --- Server Manager side ---
        cl.heartbeat()
        req = cl.pending()[0]
        cl.claim(req["id"])
        cl.report(req["id"], "completed", verified=True, evidence="systemd active, port open")
        done = jv.tasks.get(t["id"])
        assert done["status"] == T.COMPLETED
        reply = (await jv.command(f"status of task {t['num']}", "desktop")).reply
        assert "Server Manager reports" in reply and "verified" in reply
        assert jv.audit.verify()[0]
    finally:
        await jv.stop()


async def test_no_simulated_success_when_server_manager_silent(cfg, clock):
    jv = Jarvis(cfg, clock=clock)
    await jv.start()
    try:
        s = jv.submit_action("server.minecraft.restart", {}, "desktop")
        jv.approvals.approve(s.task["id"], "desktop")
        t = await jv.wait_task(s.task, 5)
        assert t["status"] == T.RUNNING
        clock.advance(cfg.bridge_request_ttl + 5)
        jv.bridge.expire_due()
        t = jv.tasks.get(s.task["id"])
        assert t["status"] == T.FAILED and "never picked this up" in t["error"]
    finally:
        await jv.stop()


async def test_duplicate_and_conflict_through_core(cfg):
    jv = Jarvis(cfg)
    await jv.start()
    try:
        a = jv.submit_action("server.minecraft.restart", {}, "desktop")
        b = jv.submit_action("server.minecraft.restart", {}, "alexa")
        assert b.outcome == "duplicate" and b.task["id"] == a.task["id"]
        jv.approvals.approve(a.task["id"], "desktop")
        await jv.wait_task(a.task, 3)
        c = jv.submit_action("server.minecraft.stop", {}, "desktop")
        jv.approvals.approve(c.task["id"], "desktop")
        t = await jv.wait_task(c.task, 3)
        assert t["status"] == T.FAILED and "conflicts" in t["error"]
        assert len(jv.bridge.list()) == 1
    finally:
        await jv.stop()
