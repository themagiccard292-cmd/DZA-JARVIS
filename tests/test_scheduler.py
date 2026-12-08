import asyncio
from datetime import datetime

import pytest

from jarvis import tasks as T
from jarvis.core import Jarvis
from jarvis.scheduler import ScheduleError, next_run, parse_schedule


def ts(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi).timestamp()


def test_parse_and_next_run():
    assert parse_schedule("every 5m") == ("every", {"seconds": 300})
    assert parse_schedule("EVERY 2 h") == ("every", {"seconds": 7200})
    k, s = parse_schedule("daily 08:30")
    assert next_run(k, s, ts(2026, 12, 8, 7, 0)) == ts(2026, 12, 8, 8, 30)
    assert next_run(k, s, ts(2026, 12, 8, 9, 0)) == ts(2026, 12, 9, 8, 30)           # already passed today -> tomorrow
    k, s = parse_schedule("weekly mon 09:00")                                         # 2026-12-08 is a Tuesday
    assert next_run(k, s, ts(2026, 12, 8, 10, 0)) == ts(2026, 12, 14, 9, 0)
    k, s = parse_schedule("once 2026-12-31 23:00")
    assert next_run(k, s, ts(2026, 12, 8, 0, 0)) == ts(2026, 12, 31, 23, 0)
    assert next_run(k, s, ts(2027, 1, 1, 0, 0)) is None
    for bad in ("every 5", "every 10s", "daily 25:00", "weekly funday 10:00", "whenever", "once 2026-13-40 10:00"):
        with pytest.raises(ScheduleError):
            parse_schedule(bad)


@pytest.fixture
async def jv(cfg, clock):
    j = Jarvis(cfg, clock=clock)
    await j.start()
    yield j
    await j.stop()


async def test_interval_automation_runs_and_reschedules(jv, clock):
    a = jv.scheduler.create("Health check", "every 5m", "system.status")
    assert jv.scheduler.tick() == 0
    clock.advance(301)
    assert jv.scheduler.tick() == 1
    t = jv.tasks.get(1)
    assert t["origin"] == "scheduler" and "[automation] Health check" in t["summary"]
    await jv.wait_task(t, 3)
    assert jv.tasks.get(1)["status"] == T.COMPLETED
    got = jv.scheduler.get(a["id"])
    assert got["runs"] == 1 and got["last_task"] == 1 and got["next_run"] > clock()
    assert jv.scheduler.tick() == 0                                                     # not due again yet


async def test_missed_runs_while_off_are_not_replayed(jv, clock):
    jv.scheduler.create("x", "every 1m", "system.status")
    clock.advance(3600)                                                                 # an hour passes with JARVIS down
    assert jv.scheduler.tick() == 1 and len(jv.tasks.list()) == 1                       # exactly one catch-up run, no burst


async def test_sensitive_automation_needs_approval_unless_preapproved(jv, clock, tmp_path):
    a = jv.scheduler.create("note", "every 1m", "file.write", {"path": "auto.txt", "content": "x", "append": True})
    clock.advance(61)
    jv.scheduler.tick()
    assert jv.tasks.get(1)["status"] == T.AWAITING                                      # nobody there -> nothing happens
    assert not (jv.cfg.files_dir / "auto.txt").exists()
    jv.approvals.deny(1, "desktop")
    jv.scheduler.update(a["id"], preapproved=True)
    clock.advance(61)
    jv.scheduler.tick()
    t = await jv.wait_task(jv.tasks.get(2), 3)
    assert t["status"] == T.COMPLETED and (jv.cfg.files_dir / "auto.txt").read_text() == "x"


async def test_destructive_can_never_be_preapproved(jv, clock):
    a = jv.scheduler.create("purge", "every 1m", "file.delete", {"path": "x"}, preapproved=True)
    assert a["preapproved"] is False
    assert jv.scheduler.update(a["id"], preapproved=True)["preapproved"] is False
    clock.advance(61)
    jv.scheduler.tick()
    t = jv.tasks.get(1)
    assert t["status"] == T.AWAITING
    assert jv.approvals.db.one("SELECT * FROM approvals WHERE task_id=?", (t["id"],))["desktop_only"] == 1


async def test_validation_and_estop(jv, clock):
    with pytest.raises(Exception):
        jv.scheduler.create("bad", "every 5m", "no.such.action")
    with pytest.raises(Exception):
        jv.scheduler.create("bad", "every 5m", "file.read", {"nope": 1})
    with pytest.raises(ScheduleError):
        jv.scheduler.create("bad", "once 2001-01-01 00:00", "system.status")
    a = jv.scheduler.create("ok", "every 1m", "system.status")
    jv.engage_estop("desktop", "t")
    clock.advance(61)
    await jv.tick()
    assert jv.tasks.list() == []                                                        # e-stop: scheduler is inert
    jv.reset_estop("desktop")
    jv.scheduler.update(a["id"], enabled=False)
    clock.advance(61)
    assert jv.scheduler.tick() == 0


async def test_once_disables_itself_and_run_now(jv, clock):
    k = datetime.fromtimestamp(clock() + 120).strftime("once %Y-%m-%d %H:%M")
    a = jv.scheduler.create("one-shot", k, "system.status")
    clock.advance(300)
    assert jv.scheduler.tick() == 1
    got = jv.scheduler.get(a["id"])
    assert got["enabled"] is False and got["next_run"] is None
    jv.scheduler.run_now(a["id"])
    assert len(jv.tasks.list()) == 1                                                    # identical task deduped while active or 2nd run
