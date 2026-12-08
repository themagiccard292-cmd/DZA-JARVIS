from __future__ import annotations

from ..actions.registry import ActionResult, ActionSpec, Ctx, Param, Registry
from ..security import SAFE, SENSITIVE
from .service import SERVER_ACTIONS, BridgeConflict, BridgeError, BridgeService


def spec_name(action: str) -> str:
    return action if action.startswith("server.") else "server." + action


def register(reg: Registry, bridge: BridgeService) -> None:
    for action, meta in SERVER_ACTIONS.items():
        def make(action=action):
            async def handler(ctx: Ctx, p: dict) -> ActionResult:
                try:
                    req, created = bridge.submit(action, dict(p), requested_by=ctx.principal,
                                                 priority=ctx.task.get("priority", 3), task_id=ctx.task["id"])
                except BridgeConflict as e:
                    return ActionResult(False, f"I can't queue that: {e}.")
                except BridgeError as e:
                    return ActionResult(False, str(e))
                lead = "Sent to Server Manager" if created else "That request is already open"
                return ActionResult(True, f"{lead} as request {req['num']}. {bridge.describe(req)}",
                                    {"request_num": req["num"], "request_id": req["id"]}, waiting=True)
            return handler
        params = {"request": Param("str", max_len=1000)} if action == "server.custom" else {}
        reg.register(ActionSpec(
            spec_name(action), f"[Server Manager] {meta['desc']}", make(),
            SENSITIVE if meta["mutating"] else SAFE, params,
            alexa="approval" if meta["mutating"] else "direct", kind="bridge", timeout=30))
