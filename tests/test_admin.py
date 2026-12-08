import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.api.admin import create_admin_app
from jarvis.core import Jarvis
from jarvis.runtime import ensure_admin_token
from jarvis.voice.service import VoiceService


class StubEngine:
    name = "stub"

    def accepts(self, *a, **k):
        return True


@pytest.fixture
async def env(cfg, clock):
    j = Jarvis(cfg, clock=clock)
    voice = VoiceService(j, engine=None)
    tok = ensure_admin_token(cfg, j)
    await j.start()
    app = create_admin_app(j, voice)
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765",
                          headers={"Authorization": f"Bearer {tok}"})
    yield j, c, tok, app
    await c.aclose()
    await j.stop()


async def test_auth_required_and_host_guard(env):
    j, c, tok, app = env
    anon = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765")
    assert (await anon.get("/api/state")).status_code == 401
    bad = await anon.get("/api/state", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    rebinding = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://evil.example:8765",
                                  headers={"Authorization": f"Bearer {tok}"})
    assert (await rebinding.get("/api/state")).status_code == 421
    xo = await c.post("/api/estop/reset", headers={"Origin": "http://evil.example"})
    assert xo.status_code == 403
    # a bridge-scoped token is not an admin token
    agent = j.tokens.create("sm", ["bridge.agent"])
    assert (await anon.get("/api/state", headers={"Authorization": f"Bearer {agent}"})).status_code == 401
    assert any(e["outcome"] == "denied" and e["action"] == "admin.auth" for e in j.audit.tail(20))
    for p in ("/docs", "/openapi.json"):
        assert (await c.get(p)).status_code in (404, 405)


async def test_state_stats_actions(env):
    j, c, *_ = env
    s = (await c.get("/api/state")).json()
    assert s["estop"]["engaged"] is False and s["profile"] == "dean" and "tasks" in s
    assert s["brain"]["rules"] is True and s["alexa"]["skill_configured"] is False
    st = (await c.get("/api/stats")).json()
    assert "cpu" in st or "cpu_percent" in st
    cat = (await c.get("/api/actions")).json()
    assert any(a["name"] == "system.status" for a in cat)


async def test_command_runs_task_and_records_conversation(env):
    j, c, *_ = env
    r = (await c.post("/api/command", json={"text": "system status"})).json()
    assert r["tasks"] and r["tasks"][0]["status"] == "completed"
    assert r["reply"]
    conv = (await c.get("/api/conversation")).json()
    assert [t["role"] for t in conv][-2:] == ["user", "jarvis"] or len(conv) >= 2
    t = (await c.get(f"/api/tasks/{r['tasks'][0]['num']}")).json()
    assert t["status"] == "completed" and t["audit"]


async def test_sensitive_action_needs_approval_from_desktop(env):
    j, c, *_ = env
    r = (await c.post("/api/tasks", json={"action": "app.close", "params": {"name": "notepad"}})).json()
    assert r["outcome"] == "awaiting_approval"
    ap = (await c.get("/api/approvals")).json()
    assert len(ap) == 1 and ap[0]["task"] == r["task"]["num"]
    deny = await c.post(f"/api/tasks/{r['task']['num']}/deny")
    assert deny.status_code == 200
    assert (await c.get("/api/approvals")).json() == []
    assert (await c.post("/api/tasks/99999/approve")).status_code == 400


async def test_unknown_action_and_bad_params_rejected(env):
    j, c, *_ = env
    assert (await c.post("/api/tasks", json={"action": "nope.nope"})).status_code == 400
    assert (await c.post("/api/tasks", json={"action": "app.open", "params": {}})).status_code == 400


async def test_estop_roundtrip_blocks_submission(env):
    j, c, *_ = env
    assert (await c.post("/api/estop")).json()["engaged"] is True
    r = await c.post("/api/tasks", json={"action": "system.status"})
    assert r.status_code == 423
    assert (await c.post("/api/estop/reset")).json()["engaged"] is False
    assert (await c.post("/api/tasks", json={"action": "system.status"})).status_code == 200


async def test_settings_whitelist_and_audit(env):
    j, c, *_ = env
    r = await c.put("/api/settings", json={"codex_enabled": False})
    assert r.status_code == 200 and j.cfg.codex_enabled is False
    assert (await c.put("/api/settings", json={"admin_port": 1})).status_code == 400
    assert (await c.put("/api/settings", json={"codex_enabled": "yes"})).status_code == 400
    assert any(e["action"] == "settings.update" for e in j.audit.tail(10))
    assert j.cfg.config_path.exists()


async def test_devices_flow_without_network(env):
    j, c, *_ = env
    assert (await c.get("/api/ssh/pubkey")).json()["public_key"].startswith("ssh-")
    d = (await c.post("/api/devices", json={"name": "home", "host": "10.0.0.5", "user": "dean"})).json()
    assert d["name"] == "home"
    assert [x["name"] for x in (await c.get("/api/devices")).json()] == ["home"]
    bad = await c.post("/api/devices/home/authorize", json={"host_key": "ssh-ed25519 AAAA", "fingerprint": "SHA256:wrong"})
    assert bad.status_code == 400
    assert (await c.delete("/api/devices/home")).status_code == 200
    assert (await c.get("/api/devices")).json() == []


async def test_bridge_panel_tokens_handoff(env):
    j, c, *_ = env
    t = (await c.post("/api/tokens", json={"name": "sm-dot", "scopes": ["bridge.agent"]})).json()
    assert t["token"]
    assert any(x["name"] == "sm-dot" for x in (await c.get("/api/tokens")).json())
    assert (await c.post("/api/tokens", json={"name": "x", "scopes": ["root"]})).status_code == 400
    assert (await c.post("/api/bridge/requests", json={"action": "system.status"})).status_code == 400
    r = (await c.post("/api/bridge/requests", json={"action": "server.status"})).json()
    assert r["outcome"] in ("queued", "awaiting_approval")
    b = (await c.get("/api/bridge")).json()
    assert b["availability"]["state"] in ("unknown", "online", "offline")
    pk = (await c.post("/api/bridge/handoff/export")).json()["packet"]
    assert "JARVIS" in pk.upper() or pk
    junk = await c.post("/api/bridge/handoff/import", json={"text": "garbage"})
    assert junk.status_code == 400
    # the raw token must never be returned again
    assert t["token"] not in (await c.get("/api/tokens")).text


async def test_automations_crud(env):
    j, c, *_ = env
    a = (await c.post("/api/automations", json={"name": "chk", "schedule": "every 5m", "action": "system.status"})).json()
    assert a["enabled"]
    assert (await c.post("/api/automations", json={"name": "b", "schedule": "whenever", "action": "system.status"})).status_code == 400
    assert (await c.patch(f"/api/automations/{a['id']}", json={"enabled": False})).json()["enabled"] in (0, False)
    assert (await c.post(f"/api/automations/{a['id']}/run")).status_code == 200
    assert (await c.delete(f"/api/automations/{a['id']}")).status_code == 200
    assert (await c.post("/api/automations/nope/run")).status_code == 404


async def test_alexa_user_decisions_and_audit_verify(env):
    j, c, *_ = env
    j.mem.alexa_seen("amzn1.ask.account.TESTUSER12345678")
    users = (await c.get("/api/alexa/users")).json()
    assert users[0]["status"] == "pending"
    r = await c.post("/api/alexa/users/decide", json={"user_id": users[0]["user_id"], "status": "approved"})
    assert r.json()[0]["status"] == "approved"
    assert (await c.post("/api/alexa/users/decide", json={"user_id": "x", "status": "root"})).status_code == 400
    v = (await c.get("/api/audit/verify")).json()
    assert v["ok"] is True and v["entries"] > 0


def test_websockets_need_auth_and_stream_state(cfg, clock):
    j = Jarvis(cfg, clock=clock)
    tok = ensure_admin_token(cfg, j)
    app = create_admin_app(j, VoiceService(j, engine=None))
    with TestClient(app, base_url="http://127.0.0.1:8765") as tc:
        with tc.websocket_connect("/ws/events") as ws:
            ws.send_json({"type": "auth", "token": "wrong"})
            with pytest.raises(Exception):
                ws.receive_json()
        with tc.websocket_connect("/ws/events") as ws:
            ws.send_json({"type": "auth", "token": tok})
            hello = ws.receive_json()
            assert hello["type"] == "hello" and hello["data"]["profile"] == "dean"
            assert ws.receive_json()["type"] == "stats"
            j.engage_estop("desktop", "test")
            seen = {ws.receive_json()["type"] for _ in range(4)}
            assert "estop" in seen or "state" in seen
        with tc.websocket_connect("/ws/voice") as ws:
            ws.send_json({"type": "auth", "token": tok})
            assert ws.receive_json()["type"] == "ready"
        with pytest.raises(Exception):
            with tc.websocket_connect("/ws/events", headers={"origin": "http://evil.example"}) as ws:
                ws.receive_json()
