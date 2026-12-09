"""The JARVIS core: wires every subsystem together and owns the task runner."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from . import tasks as T
from .actions import ActionResult, Ctx, Registry, ValidationError, local
from .actions.procs import ProcessRegistry
from .approvals import ApprovalError, Approvals
from .audit import AuditLog
from .bridge import BridgeService
from .bridge import actions as bridge_actions
from .brain import Brain
from .config import Config
from .events import EventBus
from .memory import Memory
from .monitor import Monitor
from .scheduler import Scheduler
from .remote import RemoteManager
from .remote import register as register_remote
from .security import KV, EmergencyStop, EmergencyStopActive, Policy, TokenStore
from .tasks import LockTable, TaskQueue
from .util import Clock


@dataclass
class Submission:
    task: dict
    created: bool
    outcome: str                  # queued | awaiting_approval | denied | duplicate
    message: str = ""
    approval_code: str | None = None
    desktop_only: bool = False


@dataclass
class CommandResult:
    reply: str
    submissions: list[Submission] = field(default_factory=list)
    plan_source: str = "rules"
    needs_confirmation: bool = False
    pending_steps: list[dict] = field(default_factory=list)   # LLM plan awaiting a yes/no (Alexa)
    meta: str | None = None

    @property
    def task_nums(self) -> list[int]:
        return [s.task["num"] for s in self.submissions]


class Jarvis:
    def __init__(self, cfg: Config, *, clock: Clock = time.time, brain: Brain | None = None):
        cfg.ensure_dirs()
        self.cfg, self.clock = cfg, clock
        self.mem = Memory(cfg, clock)
        self.audit = AuditLog(self.mem.system, clock)
        self.kv = KV(self.mem.system)
        self.tokens = TokenStore(self.mem.system, clock)
        self.estop = EmergencyStop(self.kv, self.audit, clock)
        self.policy = Policy()
        self.tasks = TaskQueue(self.mem.profile, clock)
        self.approvals = Approvals(self.mem.system, self.tasks, self.audit, self.kv, ttl=cfg.approval_ttl,
                                   max_failures=cfg.otp_max_failures, lockout=cfg.otp_lockout_seconds, clock=clock)
        self.locks = LockTable(self.mem.system, clock)
        self.events = EventBus()
        self.procs = ProcessRegistry()
        self.monitor = Monitor()
        self.registry = Registry()
        local.register(self.registry, cfg)
        self.remote = RemoteManager(cfg, self.mem.profile, clock)
        register_remote(self.registry, self.remote)
        self.bridge = BridgeService(cfg, self.mem, self.audit, clock)
        bridge_actions.register(self.registry, self.bridge)
        self.bridge.on_finish = self._bridge_finished
        self.bridge.on_event = lambda t, d: self.events.publish(t, d)
        self.brain = brain or Brain(cfg, self.registry)
        self.scheduler = Scheduler(self)
        self.estop.add_hook(self._on_estop)
        self._running: dict[str, asyncio.Task] = {}
        self._loop_task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self.extra_estop_hooks: list = []     # voice/tts etc. append here

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._run_forever(), name="jarvis-runner")
            asyncio.get_running_loop().run_in_executor(None, self.brain.codex.refresh)   # is Codex signed in? (non-blocking)

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None
        for t in list(self._running.values()):
            t.cancel()

    async def _run_forever(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as e:  # the runner must never die
                self.audit.record("system", "runner.error", "error", detail=repr(e))
            try:
                await asyncio.wait_for(self._wake.wait(), 0.5)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        for tid in self.approvals.expire_due():
            self.events.publish("task", {"id": tid})
        self.bridge.expire_due()
        if self.estop.engaged:
            return
        self.scheduler.tick()
        for t in self.tasks.runnable():
            if len(self._running) >= self.cfg.max_parallel_tasks:
                break
            if t["id"] in self._running:
                continue
            try:
                spec = self.registry.get(t["action"])
            except ValidationError as e:        # stored by another version: fail it rather than stall the queue
                self.tasks.set_status(t["id"], T.FAILED, error=str(e))
                self.audit.record(t["origin"], t["action"], "failed", task_id=t["id"], detail=str(e))
                continue
            held: list[str] = []
            ok = True
            for r in spec.resources(t["params"]):
                if self.locks.acquire(r, t["id"], spec.timeout + 30):
                    held.append(r)
                else:
                    ok = False
                    break
            if not ok:
                for r in held:
                    self.locks.release(r, t["id"])
                continue
            self.tasks.set_status(t["id"], T.RUNNING)
            self._running[t["id"]] = asyncio.create_task(self._execute(t, spec), name=f"task-{t['num']}")

    async def _execute(self, t: dict, spec) -> None:
        tid, origin = t["id"], t["origin"]
        self.audit.record(origin, t["action"], "running", params=t["params"], task_id=tid, risk=t["risk"])
        self.events.publish("task", {"id": tid, "num": t["num"], "status": "running"})
        try:
            self.estop.guard()
            res: ActionResult = await asyncio.wait_for(spec.handler(Ctx(self, t, origin), t["params"]), spec.timeout)
            payload = {"summary": res.summary, "data": res.data}
            if res.waiting:
                self.tasks.touch(tid, detail=res.summary, result={**payload, "waiting": True})
                self.audit.record(origin, t["action"], "waiting", task_id=tid, detail=res.summary)
            elif res.ok:
                self.tasks.set_status(tid, T.COMPLETED, result=payload, detail=res.summary)
                self.audit.record(origin, t["action"], "completed", task_id=tid, detail=res.summary)
            else:
                self.tasks.set_status(tid, T.FAILED, result=payload, error=res.summary)
                self.audit.record(origin, t["action"], "failed", task_id=tid, detail=res.summary)
        except asyncio.CancelledError:
            self.tasks.set_status(tid, T.CANCELLED, error="cancelled (emergency stop or shutdown)")
            self.audit.record(origin, t["action"], "cancelled", task_id=tid)
        except EmergencyStopActive:
            self.tasks.set_status(tid, T.CANCELLED, error="emergency stop engaged")
            self.audit.record(origin, t["action"], "cancelled", task_id=tid, detail="emergency stop")
        except asyncio.TimeoutError:
            self.tasks.set_status(tid, T.FAILED, error=f"timed out after {spec.timeout}s")
            self.audit.record(origin, t["action"], "failed", task_id=tid, detail="timeout")
        except PermissionError as e:
            self.tasks.set_status(tid, T.FAILED, error=f"denied: {e}")
            self.audit.record(origin, t["action"], "denied", task_id=tid, detail=str(e))
        except Exception as e:
            self.tasks.set_status(tid, T.FAILED, error=f"{type(e).__name__}: {e}")
            self.audit.record(origin, t["action"], "failed", task_id=tid, detail=f"{type(e).__name__}: {e}")
        finally:
            self.locks.release_all(tid)
            self._running.pop(tid, None)
            self.events.publish("task", {"id": tid, "num": t["num"], "status": self.tasks.get(tid)["status"]})
            self._wake.set()

    # ------------------------------------------------------------------ submitting work
    def submit_action(self, action: str, params: dict | None, principal: str, *, priority: int = 3,
                      summary: str | None = None, preapproved: bool = False, dedupe: bool = True) -> Submission:
        spec = self.registry.get(action)                       # raises ValidationError
        clean = spec.clean(params)
        risk = spec.risk_for(clean)
        if self.estop.engaged:
            self.audit.record(principal, action, "refused", params=clean, risk=risk, detail="emergency stop engaged")
            raise EmergencyStopActive("emergency stop is engaged")
        decision = self.policy.evaluate(principal, risk, alexa_mode=spec.alexa, preapproved=preapproved)
        summary = summary or spec.description
        if decision.verdict == "deny":
            task, _ = self.tasks.submit(action, clean, principal, priority=priority, status=T.FAILED, risk=risk,
                                        summary=summary, error=f"denied: {decision.reason}", dedupe=False)
            self.audit.record(principal, action, "denied", params=clean, task_id=task["id"], risk=risk, detail=decision.reason)
            self.events.publish("task", {"id": task["id"], "num": task["num"], "status": "failed"})
            return Submission(task, True, "denied", decision.reason)
        status = T.AWAITING if decision.verdict == "approve" else T.PENDING
        task, created = self.tasks.submit(action, clean, principal, priority=priority, status=status, risk=risk,
                                          summary=summary, preapproved=preapproved, dedupe=dedupe)
        if not created:
            self.audit.record(principal, action, "duplicate", params=clean, task_id=task["id"], risk=risk,
                              detail=f"identical to task #{task['num']} ({task['status']})")
            code = None
            if task["status"] == T.AWAITING:
                ap = self.approvals.db.one("SELECT * FROM approvals WHERE task_id=? AND status='pending'", (task["id"],))
                code = ap["code"] if ap else None
            return Submission(task, False, "duplicate", f"already queued as task {task['num']}", approval_code=code)
        if status == T.AWAITING:
            ap = self.approvals.request(task, desktop_only=decision.desktop_only, otp_allowed=decision.otp_allowed,
                                        reason=decision.reason)
            self.audit.record(principal, action, "awaiting_approval", params=clean, task_id=task["id"], risk=risk)
            self.events.publish("approval", {"task": task["num"], "action": action})
            return Submission(task, True, "awaiting_approval", decision.reason, approval_code=ap["code"],
                              desktop_only=decision.desktop_only)
        self.audit.record(principal, action, "submitted", params=clean, task_id=task["id"], risk=risk)
        self.events.publish("task", {"id": task["id"], "num": task["num"], "status": "pending"})
        self._wake.set()
        return Submission(task, True, "queued")

    async def wait_task(self, task: dict, timeout: float) -> dict:
        """Wait up to `timeout` for the task to leave pending/running (returns immediately if awaiting approval)."""
        end = time.monotonic() + timeout
        while True:
            t = self.tasks.get(task["id"])
            if t["status"] in (T.COMPLETED, T.FAILED, T.CANCELLED, T.AWAITING):
                return t
            if t["status"] == T.RUNNING and (t.get("result") or {}).get("waiting"):
                return t
            if time.monotonic() >= end:
                return t
            self._wake.set()
            await asyncio.sleep(0.05)

    # ------------------------------------------------------------------ emergency stop
    def _on_estop(self) -> None:
        n_kill = self.procs.kill_all()
        for t in list(self._running.values()):
            t.cancel()
        self.remote.close_all()
        cancelled = 0
        for r in self.bridge.list("pending", 500):          # unclaimed Server Manager work is withdrawn
            try:
                self.bridge.cancel(r["id"], actor="estop")
                cancelled += 1
            except Exception:
                pass
        running_bridge = len(self.bridge.list("running", 500))
        for a in self.approvals.pending():
            self.approvals.db.execute("UPDATE approvals SET status='denied', decided_by='estop' WHERE id=?", (a["id"],))
        n = self.tasks.cancel_active("emergency stop")
        self.audit.record("system", "estop.effects", "ok",
                          detail=f"killed {n_kill} processes, cancelled {n} tasks, withdrew {cancelled} bridge requests; "
                                 f"{running_bridge} already-claimed Server Manager request(s) cannot be recalled")
        for h in self.extra_estop_hooks:
            try:
                h()
            except Exception:
                pass
        self.events.publish("estop", {"engaged": True})

    def engage_estop(self, principal: str, reason: str = "manual") -> None:
        self.estop.engage(principal, reason)

    def reset_estop(self, principal: str) -> None:
        self.estop.reset(principal)
        self.events.publish("estop", {"engaged": False})

    # ------------------------------------------------------------------ bridge -> tasks
    def _bridge_finished(self, req: dict, task_ids: list[str]) -> None:
        text = self.bridge.describe(req)
        for tid in task_ids:
            t = self.tasks.get(tid)
            if not t or t["status"] != T.RUNNING:
                continue
            payload = {"summary": text, "data": {"request_num": req["num"], "verified": req["verified"],
                                                 "evidence": req.get("evidence")}}
            if req["status"] == "completed":
                self.tasks.set_status(tid, T.COMPLETED, result=payload, detail=text)
                self.audit.record("system", t["action"], "completed", task_id=tid, detail=text)
            else:
                self.tasks.set_status(tid, T.FAILED, result=payload, error=text)
                self.audit.record("system", t["action"], "failed" if req["status"] == "failed" else "cancelled",
                                  task_id=tid, detail=text)
            self.events.publish("task", {"id": tid, "num": t["num"], "status": self.tasks.get(tid)["status"]})

    # ------------------------------------------------------------------ conversation
    def describe_task(self, t: dict) -> str:
        n, s = t["num"], t["status"]
        what = (t.get("summary") or t["action"]).rstrip(".")
        if s == T.COMPLETED:
            r = (t.get("result") or {}).get("summary") or "done"
            return f"Task {n}, {what}, completed. {r}"
        if s == T.FAILED:
            return f"Task {n}, {what}, failed. {t.get('error') or ''}".strip()
        if s == T.CANCELLED:
            return f"Task {n}, {what}, was cancelled."
        if s == T.AWAITING:
            return f"Task {n}, {what}, is waiting for your approval."
        if s == T.RUNNING:
            d = t.get("detail")
            return f"Task {n}, {what}, is in progress." + (f" {d}" if d else "")
        return f"Task {n}, {what}, is queued."

    def status_reply(self, num: int | None, last_ref: int | None = None) -> str:
        if num is None and last_ref is not None:
            num = last_ref
        if num is not None:
            t = self.tasks.get(num)
            return self.describe_task(t) if t else f"I don't have a task number {num}."
        active = self.tasks.list([T.PENDING, T.AWAITING, T.RUNNING], 20)
        if not active:
            last = self.tasks.last()
            return "Nothing is pending. " + (self.describe_task(last) if last else "No tasks yet.")
        parts = [self.describe_task(t) for t in reversed(active[:3])]
        more = f" And {len(active) - 3} more." if len(active) > 3 else ""
        return " ".join(parts) + more

    def cancel_task(self, num: int | None, principal: str) -> str:
        t = self.tasks.get(num) if num is not None else self.tasks.last()
        if not t:
            return "I couldn't find that task."
        if t["status"] in (T.COMPLETED, T.FAILED, T.CANCELLED):
            return f"Task {t['num']} is already {t['status']}."
        if t["status"] == T.RUNNING:
            return f"Task {t['num']} is already running, so I can't cancel it. Use the emergency stop if it's urgent."
        self.tasks.set_status(t["id"], T.CANCELLED, error=f"cancelled by {principal}")
        self.audit.record(principal, "task.cancel", "ok", task_id=t["id"])
        return f"Cancelled task {t['num']}."

    async def command(self, text: str, principal: str, *, channel: str | None = None, wait: float = 6.0,
                      last_task: int | None = None) -> CommandResult:
        channel = channel or principal
        self.mem.add_turn(channel, "user", text)
        hist = self.mem.turns(6)
        plan = await self.brain.interpret(text, principal, hist)
        res = await self._execute_plan(plan, principal, wait, last_task)
        self.mem.add_turn(channel, "jarvis", res.reply)
        return res

    async def _execute_plan(self, plan, principal: str, wait: float, last_task: int | None = None) -> CommandResult:
        if plan.meta == "estop":
            self.engage_estop(principal, "voice/text command")
            return CommandResult("Emergency stop engaged. Everything has been halted. Reset it from the desktop when you're ready.",
                                 meta="estop")
        if plan.meta == "confirm":
            msg, task = self.confirm(plan.meta_args["code"], principal)
            if task:
                t = await self.wait_task(task, wait)
                tail = (t.get("result") or {}).get("summary") if t["status"] in (T.COMPLETED, T.RUNNING) else (t.get("error") or "")
                msg = f"{msg} {tail or ''}".strip()
            return CommandResult(msg, meta="confirm")
        if plan.meta == "status":
            return CommandResult(self.status_reply(plan.meta_args.get("num"), last_task), meta="status")
        if plan.meta == "cancel":
            return CommandResult(self.cancel_task(plan.meta_args.get("num") or last_task, principal), meta="cancel")
        if plan.meta == "help":
            return CommandResult("You can ask me for system status, to open or close apps, take a screenshot, diagnose your "
                                 "computer, check or restart the Minecraft server through Server Manager, or ask for the "
                                 "status of a task.", meta="help")
        if not plan.steps:
            return CommandResult(plan.reply or "I'm not sure what you want me to do.", plan_source=plan.source)
        if plan.needs_confirmation and principal == "alexa":
            names = ", ".join(s.action for s in plan.steps)
            return CommandResult((plan.reply + " " if plan.reply else "") + f"My plan is: {names}. Shall I go ahead?",
                                 plan_source=plan.source, needs_confirmation=True,
                                 pending_steps=[{"action": s.action, "params": s.params} for s in plan.steps])
        return await self.run_steps([{"action": s.action, "params": s.params, "priority": s.priority} for s in plan.steps],
                                    principal, wait, preface=plan.reply, source=plan.source)

    async def run_steps(self, steps: list[dict], principal: str, wait: float = 6.0, *, preface: str = "",
                        source: str = "rules") -> CommandResult:
        subs: list[Submission] = []
        msgs: list[str] = []
        for s in steps:
            try:
                sub = self.submit_action(s["action"], s.get("params"), principal, priority=s.get("priority", 3))
            except EmergencyStopActive:
                return CommandResult("The emergency stop is engaged, so I'm not running anything. Reset it from the desktop.",
                                     subs, source)
            except ValidationError as e:
                msgs.append(f"I couldn't use that: {e}.")
                continue
            subs.append(sub)
        for sub in subs:
            t = sub.task
            if sub.outcome == "denied":
                msgs.append(f"I can't do that from here: {sub.message}.")
            elif sub.outcome == "awaiting_approval":
                msgs.append(self._approval_phrase(sub, principal))
            elif sub.outcome == "duplicate":
                t2 = await self.wait_task(t, 0.2)
                msgs.append(f"That's already in progress as task {t['num']}. " + self.describe_task(t2))
            else:
                t2 = await self.wait_task(t, wait)
                if t2["status"] == T.COMPLETED:
                    msgs.append((t2.get("result") or {}).get("summary") or "Done.")
                elif t2["status"] == T.FAILED:
                    msgs.append(t2.get("error") or "That failed.")
                elif t2["status"] == T.RUNNING and (t2.get("result") or {}).get("waiting"):
                    msgs.append((t2.get("result") or {}).get("summary", "") + f" That's task {t2['num']}.")
                else:
                    msgs.append(f"Task {t['num']} is queued and still working. Ask me for its status.")
        reply = " ".join(m for m in ([preface] if preface else []) + msgs if m)
        return CommandResult(reply, subs, source)

    def _approval_phrase(self, sub: Submission, principal: str) -> str:
        n = sub.task["num"]
        if sub.desktop_only or not sub.approval_code:
            return f"Task {n} needs your approval on the desktop before I run it."
        if principal in ("alexa", "voice"):
            return (f"Task {n} needs additional authentication. Approve it on your desktop, or say confirm followed by "
                    "the four digit code shown there.")
        return f"Task {n} needs your confirmation. Approve it in the app."

    def confirm(self, code: str, principal: str) -> tuple[str, dict | None]:
        try:
            t = self.approvals.confirm_code(code, principal)
        except ApprovalError as e:
            return f"{e}.", None
        self._wake.set()
        return f"Confirmed. Task {t['num']} is going ahead.", t
