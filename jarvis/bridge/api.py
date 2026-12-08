"""HTTP surface of the bridge (mounted on the PUBLIC app). Bearer token with scope bridge.agent."""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from .service import SERVER_ACTIONS, BridgeError, BridgeService


class HeartbeatBody(BaseModel):
    info: dict = Field(default_factory=dict)


class ResultBody(BaseModel):
    status: str
    verified: bool = False
    evidence: str = Field("", max_length=2000)
    error: str = Field("", max_length=2000)
    result: dict | None = None


class FactBody(BaseModel):
    value: object


def make_router(core, rate_per_minute: int = 120) -> APIRouter:
    router = APIRouter(prefix="/bridge/v1", tags=["bridge"])
    hits: dict[str, deque] = defaultdict(deque)
    bridge: BridgeService = core.bridge

    def agent(authorization: str | None = Header(None)) -> str:
        raw = authorization[7:] if authorization and authorization.lower().startswith("bearer ") else None
        tok = core.tokens.verify(raw, "bridge.agent")
        if not tok:
            core.audit.record("remote", "bridge.auth", "denied", detail="bad or missing agent token")
            raise HTTPException(401, "invalid or missing agent token", headers={"WWW-Authenticate": "Bearer"})
        now = time.time()
        q = hits[tok.name]
        while q and q[0] < now - 60:
            q.popleft()
        if len(q) >= rate_per_minute:
            raise HTTPException(429, "rate limit")
        q.append(now)
        return tok.name

    def wrap(fn):
        try:
            return fn()
        except BridgeError as e:
            raise HTTPException(e.status, str(e))

    @router.get("/info")
    def info(name: str = Depends(agent)):
        return {"protocol": "jarvis-bridge/1", "you": name, "estop": core.estop.engaged,
                "actions": {k: {"resource": v["resource"], "mutating": v["mutating"], "description": v["desc"]}
                            for k, v in SERVER_ACTIONS.items()},
                "flow": ["POST /heartbeat", "GET /requests?status=pending", "POST /requests/{id}/claim",
                         "perform + verify", "POST /requests/{id}/result"]}

    @router.post("/heartbeat")
    def heartbeat(body: HeartbeatBody, name: str = Depends(agent)):
        return wrap(lambda: bridge.heartbeat(name, body.info))

    @router.get("/requests")
    def list_requests(response: Response, status: str = "pending", limit: int = 20, name: str = Depends(agent)):
        bridge.heartbeat(name)
        if core.estop.engaged:                      # nothing is handed out while the emergency stop is engaged
            response.headers["X-Jarvis-Estop"] = "engaged"
            return {"requests": []}
        if status == "pending":
            return {"requests": bridge.pending_for_agent(min(limit, 100))}
        return {"requests": [bridge.public_view(r) for r in bridge.list(status, min(limit, 100))]}

    @router.get("/requests/{ref}")
    def get_request(ref: str, name: str = Depends(agent)):
        r = bridge.get(ref)
        if not r:
            raise HTTPException(404, "no such request")
        return bridge.public_view(r)

    @router.post("/requests/{ref}/claim")
    def claim(ref: str, name: str = Depends(agent)):
        if core.estop.engaged:
            raise HTTPException(423, "emergency stop engaged: JARVIS is not issuing work")
        return wrap(lambda: bridge.public_view(bridge.claim(ref, name)))

    @router.post("/requests/{ref}/result")
    def result(ref: str, body: ResultBody, name: str = Depends(agent)):
        return wrap(lambda: bridge.public_view(bridge.report(
            ref, name, status=body.status, verified=body.verified, evidence=body.evidence,
            error=body.error, result=body.result)))

    @router.get("/infra")
    def infra(name: str = Depends(agent)):
        return {"facts": {f["key"]: {"value": f["value"], "source": f["source"], "updated": f["updated"]}
                          for f in bridge.facts()}}

    @router.put("/infra/{key}")
    def put_fact(key: str, body: FactBody, name: str = Depends(agent)):
        wrap(lambda: bridge.set_fact(key, body.value, f"agent:{name}"))
        return {"ok": True}

    return router
