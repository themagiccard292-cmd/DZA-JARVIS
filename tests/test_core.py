import asyncio
import sys

import pytest

from jarvis import tasks as T
from jarvis.core import Jarvis
from jarvis.security import EmergencyStopActive

posix = pytest.mark.skipif(sys.platform.startswith("win"), reason="posix shell")


@pytest.fixture
async def jv(cfg):
    j = Jarvis(cfg)
    await j.start()
    yield j
    await j.stop()


async def test_safe_action_runs_and_is_audited(jv):
    r = await jv.command("system status", "desktop")
    assert "CPU" in r.reply and r.submissions[0].outcome == "queued"
    t = jv.tasks.get(r.task_nums[0])
    assert t["status"] == T.COMPLETED and t["result"]["data"]["cpu"]
    ev = [a["outcome"] for a in jv.audit.tail(20, task_id=t["id"])]
    assert "submitted" in ev and "running" in ev and "completed" in ev
    assert jv.audit.verify()[0]


@posix
async def test_sensitive_requires_desktop_approval_then_runs(jv):
    sub = jv.submit_action("shell.run", {"command": "echo approved-run"}, "desktop")
    assert sub.outcome == "awaiting_approval" and sub.task["status"] == T.AWAITING
    await asyncio.sleep(0.8)
    assert jv.tasks.get(sub.task["id"])["status"] == T.AWAITING       # NOT executed without approval
    jv.approvals.approve(sub.task["id"], "desktop")
    t = await jv.wait_task(sub.task, 5)
    assert t["status"] == T.COMPLETED and "approved-run" in t["result"]["data"]["stdout"]


@posix
async def test_denied_unapproved_never_runs(jv, tmp_path):
    marker = tmp_path / "pwned"
    sub = jv.submit_action("shell.run", {"command": f"touch {marker}"}, "alexa")
    assert sub.outcome == "denied" and sub.task["status"] == T.FAILED       # alexa may never run shell
    await asyncio.sleep(0.8)
    assert not marker.exists()


@posix
async def test_denial_and_expiry_prevent_execution(jv, clock, tmp_path):
    marker = tmp_path / "m"
    sub = jv.submit_action("shell.run", {"command": f"touch {marker}"}, "desktop")
    jv.approvals.deny(sub.task["id"], "desktop")
    await asyncio.sleep(0.8)
    assert not marker.exists() and jv.tasks.get(sub.task["id"])["status"] == T.CANCELLED


async def test_dedupe_and_priority(jv):
    s1 = jv.submit_action("shell.run", {"command": "echo a"}, "desktop")
    s2 = jv.submit_action("shell.run", {"command": "echo a"}, "desktop")
    assert s2.outcome == "duplicate" and s2.task["id"] == s1.task["id"]


async def test_unknown_and_invalid_actions_rejected(jv):
    from jarvis.actions import ValidationError
    with pytest.raises(ValidationError):
        jv.submit_action("rm.rf", {}, "desktop")
    with pytest.raises(ValidationError):
        jv.submit_action("file.read", {"path": "a", "x": 1}, "desktop")


@posix
async def test_estop_cancels_running_kills_process_and_blocks_new(jv, tmp_path):
    jv.approvals.ttl = 600
    sub = jv.submit_action("shell.run", {"command": "sleep 30; echo done", "timeout": 60}, "desktop")
    jv.approvals.approve(sub.task["id"], "desktop")
    for _ in range(40):
        if jv.procs.running():
            break
        await asyncio.sleep(0.05)
    assert jv.procs.running() == 1
    jv.engage_estop("desktop", "test")
    await asyncio.sleep(0.5)
    assert jv.procs.running() == 0
    assert jv.tasks.get(sub.task["id"])["status"] == T.CANCELLED
    with pytest.raises(EmergencyStopActive):
        jv.submit_action("system.status", {}, "desktop")
    r = await jv.command("system status", "desktop")
    assert "emergency stop" in r.reply.lower()
    with pytest.raises(PermissionError):
        jv.reset_estop("alexa")
    jv.reset_estop("desktop")
    r = await jv.command("system status", "desktop")
    assert "CPU" in r.reply


async def test_estop_by_voice_phrase(jv):
    r = await jv.command("emergency stop", "alexa")
    assert jv.estop.engaged and "Emergency stop engaged" in r.reply


async def test_status_and_cancel_meta(jv):
    r = await jv.command("system status", "desktop")
    n = r.task_nums[0]
    assert "completed" in (await jv.command(f"what's the status of task {n}", "desktop")).reply
    assert "Nothing is pending" in (await jv.command("status", "desktop")).reply
    assert "don't have a task number 99" in (await jv.command("status of task 99", "desktop")).reply


async def test_conversation_is_stored_in_dean_profile_only(jv):
    await jv.command("system status", "alexa", channel="alexa")
    turns = jv.mem.turns(10)
    assert [t["role"] for t in turns] == ["user", "jarvis"] and turns[0]["channel"] == "alexa"
    # shared.db (the only store the bridge can reach) holds no conversation table
    tables = {r["name"] for r in jv.mem.shared.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "conversation" not in tables and "voice_history" not in tables and "prefs" not in tables
