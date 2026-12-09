"""Alexa custom skill ("jarvis") request handler.

Alexa does the speech recognition and speaks our reply. Commands become JARVIS tasks: quick ones are
answered in the same turn; long ones are queued and read back with "what's the status". Sensitive
actions need extra authentication: approve on the desktop, or speak the single-use code shown there.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import OrderedDict, deque

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .. import tasks as T
from ..util import parse_num
from .verify import AlexaVerificationError, AlexaVerifier

MAX_SPEECH = 600
# Explicit intents map onto the same text the rule parser already understands.
FIXED_INTENTS = {
    "SystemStatusIntent": "system status",
    "DiagnoseIntent": "diagnose my computer",
    "MinecraftStatusIntent": "minecraft status",
    "RestartMinecraftIntent": "restart minecraft",
    "ServerStatusIntent": "server status",
    "ScreenshotIntent": "take a screenshot",
}


def _clean(text: str) -> str:
    text = re.sub(r"[<>&\x00-\x1f]", " ", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_SPEECH:
        cut = text[:MAX_SPEECH]
        text = cut[: max(cut.rfind(". "), 200)].rstrip(". ") + "."
    return text


def say(text: str, *, end: bool = True, attrs: dict | None = None, reprompt: str | None = None,
        card: str | None = None) -> dict:
    resp: dict = {"outputSpeech": {"type": "PlainText", "text": _clean(text)}, "shouldEndSession": end}
    if reprompt and not end:
        resp["reprompt"] = {"outputSpeech": {"type": "PlainText", "text": _clean(reprompt)}}
    if card:
        resp["card"] = {"type": "Simple", "title": "JARVIS", "content": card[:1000]}
    return {"version": "1.0", "sessionAttributes": attrs or {}, "response": resp}


def _slot(req: dict, name: str) -> str | None:
    s = ((req.get("intent") or {}).get("slots") or {}).get(name) or {}
    v = s.get("value")
    return v.strip() if isinstance(v, str) and v.strip() else None


class AlexaSkill:
    def __init__(self, core, verifier: AlexaVerifier | None = None, *, command_wait: float = 4.5):
        self.core = core
        self.verifier = verifier or AlexaVerifier(lambda: core.cfg.alexa_skill_ids, clock=core.clock)
        self.command_wait = command_wait
        self._seen: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self._fails: deque[float] = deque()

    # ------------------------------------------------------------------ HTTP
    def mount(self, app: FastAPI) -> None:
        @app.post("/alexa")
        async def alexa_endpoint(request: Request):
            now = time.time()
            while self._fails and self._fails[0] < now - 60:
                self._fails.popleft()
            if len(self._fails) >= 30:
                return JSONResponse({"error": "too many invalid requests"}, status_code=429)
            body = await request.body()
            try:
                env = await self.verifier.verify(request.headers, body)
            except AlexaVerificationError as e:
                self._fails.append(now)
                self.core.audit.record("alexa", "alexa.verify", "denied", detail=e.reason)
                return JSONResponse({"error": e.reason}, status_code=e.status)
            try:
                resp = await asyncio.wait_for(self.handle(env), 7.0)
            except asyncio.TimeoutError:
                resp = say("I'm still working on that. Ask me for the status in a moment.", end=False,
                           reprompt="Ask me for the status whenever you like.")
            return JSONResponse(resp)

    # ------------------------------------------------------------------ users
    def _user_status(self, uid: str) -> str:
        mem = self.core.mem
        status = mem.alexa_seen(uid)
        if uid in self.core.cfg.alexa_user_ids and status == "pending":
            mem.alexa_set_status(uid, "approved", "listed in config")
            status = "approved"
        return status

    # ------------------------------------------------------------------ dispatch
    async def handle(self, env: dict) -> dict:
        req = env.get("request") or {}
        rtype = req.get("type")
        rid = req.get("requestId")
        if rid and rid in self._seen:                           # Alexa retry: same answer, no duplicate work
            return self._seen[rid][1]
        if rtype == "SessionEndedRequest":
            return {"version": "1.0", "response": {}}
        session = env.get("session") or {}
        uid = ((env.get("context") or {}).get("System") or {}).get("user", {}).get("userId") \
            or (session.get("user") or {}).get("userId") or ""
        attrs = dict(session.get("attributes") or {})
        tag = hashlib.sha256(uid.encode()).hexdigest()[:8]
        if not uid:
            return say("I couldn't tell which Alexa account this is.")
        status = self._user_status(uid)
        if status != "approved":
            self.core.audit.record("alexa", "alexa.request", "refused", detail=f"user {tag} is {status}")
            self.core.events.publish("alexa_user", {"user": uid, "status": status})
            if status == "blocked":
                return say("This Alexa account isn't allowed to use JARVIS.")
            return say("This Alexa account isn't linked to JARVIS yet. Open the JARVIS app, go to Settings, "
                       "and approve it under Alexa accounts, then try again.")
        name = req.get("intent", {}).get("name") if rtype == "IntentRequest" else rtype
        self.core.audit.record("alexa", "alexa.request", "ok", detail=f"{name} user {tag}")
        resp = await self._route(rtype, req, attrs)
        if rid:
            self._seen[rid] = (time.time(), resp)
            while len(self._seen) > 200:
                self._seen.popitem(last=False)
        return resp

    async def _route(self, rtype: str, req: dict, attrs: dict) -> dict:
        core = self.core
        if rtype == "LaunchRequest":
            bits = ["JARVIS online."]
            if core.estop.engaged:
                bits.append("The emergency stop is engaged, so I'm not running anything.")
            else:
                n = len(core.approvals.pending())
                if n:
                    bits.append(f"{n} task{'s are' if n != 1 else ' is'} waiting for approval.")
                av = core.bridge.availability()["state"]
                if av in ("offline", "unknown"):
                    bits.append("Server Manager is not connected." if av == "offline" else "Server Manager hasn't checked in yet.")
            bits.append("What can I do for you?")
            return say(" ".join(bits), end=False, attrs=attrs, reprompt="What would you like me to do?")
        if rtype != "IntentRequest":
            return say("I don't support that.")
        intent = req["intent"]["name"]
        if intent in FIXED_INTENTS:
            return await self._command(FIXED_INTENTS[intent], attrs)
        if intent == "CommandIntent":
            text = _slot(req, "command")
            if not text:
                return say("What should I do?", end=False, attrs=attrs, reprompt="Tell me what to do.")
            return await self._command(text, attrs)
        if intent == "StatusIntent":
            num = _slot(req, "taskNumber")
            msg = core.status_reply(parse_num(num), attrs.get("lastTask"))
            return say(msg, end=not self._has_open(), attrs=attrs, reprompt="Anything else?")
        if intent == "CancelTaskIntent":
            num = _slot(req, "taskNumber")
            return say(core.cancel_task(n if (n := parse_num(num)) is not None else attrs.get("lastTask"), "alexa"))
        if intent == "ConfirmIntent":
            return await self._confirm(_slot(req, "code"), attrs)
        if intent == "EmergencyStopIntent":
            core.engage_estop("alexa", "Alexa emergency stop")
            return say("Emergency stop engaged. Everything has been halted. Reset it from the desktop.")
        if intent == "AMAZON.YesIntent":
            steps = attrs.pop("pendingSteps", None)
            if steps:
                res = await core.run_steps(steps, "alexa", self.command_wait, source="codex")
                return self._finish(res, attrs)
            return say("Okay.")
        if intent == "AMAZON.NoIntent":
            attrs.pop("pendingSteps", None)
            return say("Okay, I won't do that.")
        if intent == "AMAZON.HelpIntent":
            return say("Ask me things like: restart Minecraft, how's my computer, open Spotify, take a screenshot, or what's the "
                       "status of task three. Sensitive actions need a confirmation code from your desktop.",
                       end=False, attrs=attrs, reprompt="What would you like me to do?")
        if intent in ("AMAZON.StopIntent", "AMAZON.CancelIntent", "AMAZON.NavigateHomeIntent"):
            return say("Okay.")
        return say("I didn't catch a command there. Say help to hear examples.", end=False, attrs=attrs,
                   reprompt="What would you like me to do?")

    def _has_open(self) -> bool:
        return bool(self.core.tasks.list([T.AWAITING, T.RUNNING, T.PENDING], 1))

    async def _command(self, text: str, attrs: dict) -> dict:
        res = await self.core.command(text, "alexa", channel="alexa", wait=self.command_wait, last_task=attrs.get("lastTask"))
        return self._finish(res, attrs)

    def _finish(self, res, attrs: dict) -> dict:
        attrs = dict(attrs)
        attrs.pop("pendingSteps", None)
        if res.task_nums:
            attrs["lastTask"] = res.task_nums[-1]
        keep_open = res.needs_confirmation
        reprompt = "Anything else?"
        if res.needs_confirmation:
            attrs["pendingSteps"] = res.pending_steps[:5]
            reprompt = "Should I go ahead? Say yes or no."
        for s in res.submissions:
            cur = self.core.tasks.get(s.task["id"])
            if cur["status"] == T.AWAITING:
                keep_open, reprompt = True, "Say confirm followed by the four digit code, or approve it on your desktop."
            elif cur["status"] in (T.PENDING, T.RUNNING):
                keep_open = True
        return say(res.reply, end=not keep_open, attrs=attrs, reprompt=reprompt)

    async def _confirm(self, code: str | None, attrs: dict) -> dict:
        if not code:
            return say("Which code? Say confirm, then the four digits shown on your desktop.", end=False, attrs=attrs,
                       reprompt="Say confirm and the four digit code.")
        msg, task = self.core.confirm(code, "alexa")
        if not task:
            return say(msg, end=False, attrs=attrs, reprompt="Try the code again, or approve on your desktop.")
        attrs["lastTask"] = task["num"]
        t = await self.core.wait_task(task, self.command_wait)
        if t["status"] == T.COMPLETED:
            return say(f"{msg} {(t.get('result') or {}).get('summary', 'Done.')}", end=True, attrs=attrs)
        if t["status"] == T.FAILED:
            return say(f"{msg} But it failed. {t.get('error') or ''}", end=True, attrs=attrs)
        if t["status"] == T.RUNNING and (t.get("result") or {}).get("waiting"):
            return say(f"{msg} {(t.get('result') or {}).get('summary', '')}", end=False, attrs=attrs,
                       reprompt="Ask me for the status whenever you like.")
        return say(f"{msg} It's still working. Ask me for the status.", end=False, attrs=attrs,
                   reprompt="Ask me for the status whenever you like.")
