"""ADMIN app: the desktop UI and full control API. Bound to loopback ONLY and never tunnelled.

Every /api route needs the admin bearer token; the Host header must be loopback (DNS-rebinding guard) and
any Origin must be this app itself (CSRF guard). The static UI files themselves hold no secrets.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..actions import ValidationError
from ..approvals import ApprovalError
from ..bridge import BridgeError, SERVER_ACTIONS
from ..bridge import handoff
from ..remote import RemoteError
from ..scheduler import ScheduleError
from ..security import EmergencyStopActive
from ..util import parse_num

UI_DIR = Path(__file__).resolve().parent.parent / "ui"

EDITABLE_SETTINGS: dict[str, type] = {
    "allowed_roots": list, "app_aliases": dict, "alexa_skill_ids": list, "alexa_user_ids": list,
    "codex_enabled": bool, "codex_command": str, "wake_word_enabled": bool, "stt_engine": str,
    "vosk_model_path": str, "approval_ttl": int, "agent_online_seconds": int,
}


class CommandBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class TaskBody(BaseModel):
    action: str
    params: dict = Field(default_factory=dict)
    priority: int = 3


class DeviceBody(BaseModel):
    name: str
    host: str
    user: str
    port: int = 22
    production: bool = False
    notes: str = ""


class AuthorizeBody(BaseModel):
    host_key: str
    fingerprint: str


class TokenBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    scopes: list[str]


class AutomationBody(BaseModel):
    name: str
    schedule: str
    action: str
    params: dict = Field(default_factory=dict)
    preapproved: bool = False
    priority: int = 3


class HandoffImport(BaseModel):
    text: str = Field(..., max_length=20000)
    who: str = "dean"


class FactBody(BaseModel):
    value: Any


def _ref(ref: str):
    """A task reference from the URL: its number if it is one, else its id."""
    n = parse_num(ref)
    return n if n is not None else ref


def create_admin_app(core, voice, *, port: int = 8765, skill=None) -> FastAPI:
    app = FastAPI(title="JARVIS admin", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost", f"[::1]:{port}", "testserver"}
    origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}", "http://testserver"}

    def guard_headers(host: str | None, origin: str | None, mutating: bool) -> None:
        if (host or "").lower() not in hosts:
            raise HTTPException(421, "unexpected Host header")
        if origin and origin not in origins:
            if mutating:
                raise HTTPException(403, "cross-origin request refused")

    def admin(request: Request) -> str:
        guard_headers(request.headers.get("host"), request.headers.get("origin"), request.method != "GET")
        auth = request.headers.get("authorization", "")
        tok = core.tokens.verify(auth[7:] if auth.lower().startswith("bearer ") else None, "admin")
        if not tok:
            core.audit.record("desktop", "admin.auth", "denied", detail=f"{request.method} {request.url.path}")
            raise HTTPException(401, "admin token required", headers={"WWW-Authenticate": "Bearer"})
        return "desktop"

    def fail(e: Exception, status: int = 400):
        raise HTTPException(status, str(e))

    # ------------------------------------------------------------------ state
    def state() -> dict:
        codex_ok, codex_why = core.brain.codex.available()
        cfg = core.cfg
        return {
            "version": __version__, "profile": cfg.profile, "estop": {"engaged": core.estop.engaged, "reason": core.estop.reason},
            "tasks": core.tasks.counts(), "approvals": _approvals(),
            "bridge": core.bridge.availability(),
            "voice": voice.status(),
            "brain": {"rules": True, "codex": codex_ok, "codex_detail": codex_why},
            "alexa": {"skill_configured": bool(cfg.alexa_skill_ids), "users": core.mem.alexa_users(),
                      "public_port": cfg.public_port, "invocation": cfg.alexa_invocation},
            "audit": {"count": core.audit.count()},
        }

    def _approvals() -> list[dict]:
        out = []
        for a in core.approvals.pending():
            t = a["task"] or {}
            out.append({"task": t.get("num"), "action": t.get("action"), "params": t.get("params"), "origin": t.get("origin"),
                        "risk": t.get("risk"), "code": a["code"], "desktop_only": bool(a["desktop_only"]),
                        "expires": a["expires"], "summary": t.get("summary")})
        return out

    @app.get("/api/state")
    def get_state(_: str = Depends(admin)):
        return state()

    @app.post("/api/brain/refresh")
    async def brain_refresh(_: str = Depends(admin)):
        ok, why = await asyncio.to_thread(core.brain.codex.refresh)
        return {"codex": ok, "detail": why}

    @app.get("/api/stats")
    async def stats(_: str = Depends(admin)):
        return await asyncio.to_thread(core.monitor.snapshot)

    # ------------------------------------------------------------------ conversation + tasks
    @app.post("/api/command")
    async def command(body: CommandBody, _: str = Depends(admin)):
        res = await core.command(body.text, "desktop", channel="desktop", wait=8)
        return {"reply": res.reply, "source": res.plan_source, "meta": res.meta,
                "tasks": [{"num": s.task["num"], "outcome": s.outcome, "status": core.tasks.get(s.task["id"])["status"]}
                          for s in res.submissions]}

    @app.get("/api/conversation")
    def conversation(limit: int = 60, _: str = Depends(admin)):
        return core.mem.turns(min(limit, 200))

    @app.get("/api/actions")
    def actions(_: str = Depends(admin)):
        return core.registry.catalog()

    @app.get("/api/tasks")
    def tasks(status: str | None = None, limit: int = 100, _: str = Depends(admin)):
        return core.tasks.list(status.split(",") if status else None, min(limit, 500))

    @app.get("/api/tasks/{ref}")
    def task(ref: str, _: str = Depends(admin)):
        t = core.tasks.get(ref)
        if not t:
            raise HTTPException(404, "no such task")
        t["audit"] = core.audit.tail(50, task_id=t["id"])
        return t

    @app.post("/api/tasks")
    def submit(body: TaskBody, _: str = Depends(admin)):
        try:
            sub = core.submit_action(body.action, body.params, "desktop", priority=body.priority)
        except ValidationError as e:
            fail(e)
        except EmergencyStopActive as e:
            fail(e, 423)
        return {"task": sub.task, "outcome": sub.outcome, "message": sub.message}

    @app.post("/api/tasks/{ref}/approve")
    def approve(ref: str, _: str = Depends(admin)):
        try:
            t = core.approvals.approve(_ref(ref), "desktop")
        except ApprovalError as e:
            fail(e)
        core._wake.set()
        return t

    @app.post("/api/tasks/{ref}/deny")
    def deny(ref: str, _: str = Depends(admin)):
        try:
            return core.approvals.deny(_ref(ref), "desktop")
        except ApprovalError as e:
            fail(e)

    @app.post("/api/tasks/{ref}/cancel")
    def cancel(ref: str, _: str = Depends(admin)):
        t = core.tasks.get(ref)
        if not t:
            raise HTTPException(404, "no such task")
        return {"message": core.cancel_task(t["num"], "desktop")}

    @app.get("/api/approvals")
    def approvals(_: str = Depends(admin)):
        return _approvals()

    # ------------------------------------------------------------------ emergency stop
    @app.post("/api/estop")
    def estop(_: str = Depends(admin)):
        core.engage_estop("desktop", "emergency stop button")
        return state()["estop"]

    @app.post("/api/estop/reset")
    def estop_reset(_: str = Depends(admin)):
        core.reset_estop("desktop")
        return state()["estop"]

    # ------------------------------------------------------------------ computers
    @app.get("/api/devices")
    def devices(_: str = Depends(admin)):
        return core.remote.list()

    @app.get("/api/ssh/pubkey")
    def pubkey(_: str = Depends(admin)):
        return {"public_key": core.remote.ensure_keypair()}

    @app.post("/api/devices")
    def add_device(body: DeviceBody, _: str = Depends(admin)):
        try:
            d = core.remote.add(body.name, body.host, body.user, port=body.port, production=body.production, notes=body.notes)
        except RemoteError as e:
            fail(e)
        core.audit.record("desktop", "device.add", "ok", params=body.model_dump())
        return d

    @app.post("/api/devices/{name}/fetch-key")
    async def fetch_key(name: str, _: str = Depends(admin)):
        try:
            key, fp = await core.remote.fetch_host_key(name)
        except RemoteError as e:
            fail(e)
        return {"host_key": key, "fingerprint": fp}

    @app.post("/api/devices/{name}/authorize")
    def authorize(name: str, body: AuthorizeBody, _: str = Depends(admin)):
        try:
            d = core.remote.authorize(name, body.host_key, body.fingerprint)
        except RemoteError as e:
            fail(e)
        core.audit.record("desktop", "device.authorize", "ok", detail=f"{name} {body.fingerprint}")
        return d

    @app.post("/api/devices/{name}/revoke")
    def revoke(name: str, _: str = Depends(admin)):
        core.remote.revoke(name)
        core.audit.record("desktop", "device.revoke", "ok", detail=name)
        return {"ok": True}

    @app.delete("/api/devices/{name}")
    def del_device(name: str, _: str = Depends(admin)):
        core.remote.remove(name)
        core.audit.record("desktop", "device.remove", "ok", detail=name)
        return {"ok": True}

    # ------------------------------------------------------------------ Server Manager bridge
    @app.get("/api/bridge")
    def bridge(_: str = Depends(admin)):
        b = core.bridge
        return {"availability": b.availability(), "requests": b.list(limit=60), "activity": b.activity(80),
                "facts": b.facts(), "locks": b.locks.all(), "actions": SERVER_ACTIONS, "tokens": [
                    t for t in core.tokens.list() if "bridge" in t["scopes"] and not t["revoked"]]}

    @app.post("/api/bridge/requests")
    def bridge_submit(body: TaskBody, _: str = Depends(admin)):
        if not body.action.startswith("server."):
            fail(ValueError("only server.* actions go to Server Manager"))
        return submit(body)

    @app.post("/api/bridge/requests/{num}/cancel")
    def bridge_cancel(num: int, _: str = Depends(admin)):
        try:
            return core.bridge.cancel(num, "desktop")
        except BridgeError as e:
            fail(e, e.status)

    @app.post("/api/bridge/handoff/export")
    def hand_export(nums: list[int] | None = None, _: str = Depends(admin)):
        try:
            return {"packet": handoff.export_packet(core.bridge, nums)}
        except BridgeError as e:
            fail(e)

    @app.post("/api/bridge/handoff/import")
    def hand_import(body: HandoffImport, _: str = Depends(admin)):
        try:
            done = handoff.apply_results(core.bridge, body.text, body.who[:20])
        except BridgeError as e:
            fail(e, e.status)
        return {"applied": [{"num": d["num"], "status": d["status"], "verified": d["verified"]} for d in done]}

    @app.put("/api/bridge/facts/{key}")
    def put_fact(key: str, body: FactBody, _: str = Depends(admin)):
        try:
            core.bridge.set_fact(key, body.value, "desktop")
        except BridgeError as e:
            fail(e)
        return {"ok": True}

    @app.get("/api/tokens")
    def tokens(_: str = Depends(admin)):
        return core.tokens.list()

    @app.post("/api/tokens")
    def new_token(body: TokenBody, _: str = Depends(admin)):
        try:
            raw = core.tokens.create(body.name, body.scopes)
        except ValueError as e:
            fail(e)
        core.audit.record("desktop", "token.create", "ok", params={"name": body.name, "scopes": body.scopes})
        return {"token": raw, "note": "shown once; store it in the Server Manager integration now"}

    @app.delete("/api/tokens/{tid}")
    def revoke_token(tid: int, _: str = Depends(admin)):
        core.tokens.revoke(tid)
        core.audit.record("desktop", "token.revoke", "ok", detail=str(tid))
        return {"ok": True}

    # ------------------------------------------------------------------ automations
    @app.get("/api/automations")
    def automations(_: str = Depends(admin)):
        return core.scheduler.list()

    @app.post("/api/automations")
    def add_automation(body: AutomationBody, _: str = Depends(admin)):
        try:
            return core.scheduler.create(body.name, body.schedule, body.action, body.params,
                                         preapproved=body.preapproved, priority=body.priority)
        except (ScheduleError, ValidationError) as e:
            fail(e)

    @app.patch("/api/automations/{aid}")
    def patch_automation(aid: str, body: dict, _: str = Depends(admin)):
        try:
            return core.scheduler.update(aid, **{k: v for k, v in body.items() if k in ("enabled", "preapproved")})
        except KeyError:
            raise HTTPException(404, "no such automation")

    @app.post("/api/automations/{aid}/run")
    def run_automation(aid: str, _: str = Depends(admin)):
        try:
            return core.scheduler.run_now(aid)
        except KeyError:
            raise HTTPException(404, "no such automation")

    @app.delete("/api/automations/{aid}")
    def del_automation(aid: str, _: str = Depends(admin)):
        core.scheduler.delete(aid)
        return {"ok": True}

    # ------------------------------------------------------------------ audit, memory, settings
    @app.get("/api/audit")
    def audit(n: int = 150, _: str = Depends(admin)):
        return core.audit.tail(min(n, 1000))

    @app.get("/api/audit/verify")
    def audit_verify(_: str = Depends(admin)):
        ok, bad = core.audit.verify()
        return {"ok": ok, "first_bad_id": bad, "entries": core.audit.count()}

    @app.get("/api/prefs")
    def prefs(_: str = Depends(admin)):
        return core.mem.prefs()

    @app.put("/api/prefs/{key}")
    def put_pref(key: str, body: FactBody, _: str = Depends(admin)):
        core.mem.set_pref(key[:60], body.value)
        return {"ok": True}

    @app.get("/api/settings")
    def settings(_: str = Depends(admin)):
        return {k: getattr(core.cfg, k) for k in EDITABLE_SETTINGS}

    @app.put("/api/settings")
    def put_settings(body: dict, _: str = Depends(admin)):
        changed = {}
        for k, v in body.items():
            if k not in EDITABLE_SETTINGS or not isinstance(v, EDITABLE_SETTINGS[k]):
                fail(ValueError(f"setting '{k}' is not editable or has the wrong type"))
            changed[k] = v
        for k, v in changed.items():
            setattr(core.cfg, k, v)
        core.cfg.save()
        core.audit.record("desktop", "settings.update", "ok", params=changed)
        if "wake_word_enabled" in changed:
            for s in voice.sessions:
                s.wake_enabled = changed["wake_word_enabled"]
        return {k: getattr(core.cfg, k) for k in EDITABLE_SETTINGS}

    @app.get("/api/alexa/users")
    def alexa_users(_: str = Depends(admin)):
        return core.mem.alexa_users()

    @app.post("/api/alexa/users/decide")
    def alexa_decide(body: dict, _: str = Depends(admin)):
        uid, status = body.get("user_id", ""), body.get("status", "")
        if status not in ("approved", "blocked") or not uid:
            fail(ValueError("need user_id and status approved|blocked"))
        core.mem.alexa_set_status(uid, status, "decided on desktop")
        core.audit.record("desktop", "alexa.user", status, detail=uid[-8:])
        return core.mem.alexa_users()

    @app.get("/api/tunnel")
    async def tunnel(_: str = Depends(admin)):
        exe = shutil.which("tailscale")
        if not exe:
            return {"installed": False, "hint": "Install Tailscale to get a free public HTTPS address (Funnel) for Alexa."}
        r = await core.procs.run([exe, "status", "--json"], timeout=10)
        try:
            self_ = json.loads(r.out).get("Self", {})
            dns = (self_.get("DNSName") or "").rstrip(".")
        except ValueError:
            dns = ""
        return {"installed": True, "hostname": dns, "alexa_endpoint": f"https://{dns}/alexa" if dns else None,
                "enable": f"tailscale funnel --bg {core.cfg.public_port}"}

    # ------------------------------------------------------------------ voice
    @app.get("/api/voice")
    def voice_status(_: str = Depends(admin)):
        return voice.status()

    @app.get("/api/voice/history")
    def voice_history(_: str = Depends(admin)):
        return core.mem.voice_history(60)

    @app.post("/api/voice/interrupt")
    def voice_interrupt(_: str = Depends(admin)):
        return {"stopped": voice.interrupt()}

    @app.post("/api/voice/speak")
    async def voice_speak(body: CommandBody, _: str = Depends(admin)):
        return {"spoken": await voice.tts.speak(body.text)}

    # ------------------------------------------------------------------ websockets
    async def ws_auth(ws: WebSocket) -> bool:
        origin = ws.headers.get("origin")
        if (ws.headers.get("host") or "").lower() not in hosts or (origin and origin not in origins):
            await ws.close(code=4403)
            return False
        await ws.accept()
        try:
            msg = await asyncio.wait_for(ws.receive_json(), 5)
        except Exception:
            await ws.close(code=4401)
            return False
        if msg.get("type") != "auth" or not core.tokens.verify(msg.get("token"), "admin"):
            core.audit.record("desktop", "admin.ws-auth", "denied")
            await ws.close(code=4401)
            return False
        return True

    @app.websocket("/ws/events")
    async def ws_events(ws: WebSocket):
        if not await ws_auth(ws):
            return
        q = core.events.subscribe()
        try:
            await ws.send_json({"type": "hello", "data": state()})
            await ws.send_json({"type": "stats", "data": await asyncio.to_thread(core.monitor.snapshot)})
            last_stats = last_state = time.monotonic()
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), 1.0)
                    await ws.send_json(ev)
                    if ev["type"] in ("task", "approval", "estop", "bridge", "alexa_user", "automation"):
                        await ws.send_json({"type": "state", "data": state()})
                except asyncio.TimeoutError:
                    pass
                if time.monotonic() - last_stats >= 2:
                    last_stats = time.monotonic()
                    await ws.send_json({"type": "stats", "data": await asyncio.to_thread(core.monitor.snapshot)})
                if time.monotonic() - last_state >= 5:      # picks up Server Manager check-ins, which don't raise events
                    last_state = time.monotonic()
                    await ws.send_json({"type": "state", "data": state()})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            core.events.unsubscribe(q)

    @app.websocket("/ws/voice")
    async def ws_voice(ws: WebSocket):
        if not await ws_auth(ws):
            return
        sess = voice.new_session()
        try:
            await ws.send_json({"type": "ready", "voice": voice.status()})
            while True:
                m = await ws.receive()
                if m.get("type") == "websocket.disconnect":
                    break
                if m.get("bytes"):
                    if not core.estop.engaged:
                        await sess.feed(m["bytes"])
                elif m.get("text"):
                    c = json.loads(m["text"]).get("type")
                    if core.estop.engaged and c in ("ptt_start", "ptt_stop"):
                        continue
                    if c == "ptt_start":
                        sess.ptt_start()
                    elif c == "ptt_stop":
                        await sess.ptt_stop()
                    elif c == "interrupt":
                        voice.interrupt()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            voice.sessions.discard(sess)

    if UI_DIR.exists():
        app.mount("/", StaticFiles(directory=str(UI_DIR), html=True), name="ui")
    return app
