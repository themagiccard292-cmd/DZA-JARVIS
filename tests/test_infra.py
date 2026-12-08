import pytest

from jarvis import tasks as T
from jarvis.approvals import ApprovalError, Approvals
from jarvis.audit import AuditLog
from jarvis.db import Database
from jarvis.security import (DESTRUCTIVE, KV, SAFE, SENSITIVE, EmergencyStop, EmergencyStopActive, Policy, TokenStore)
from jarvis.util import redact


@pytest.fixture
def stack(tmp_path, clock):
    db = Database(tmp_path / "s.db")
    audit = AuditLog(db, clock)
    kv = KV(db)
    q = T.TaskQueue(Database(tmp_path / "t.db"), clock)
    ap = Approvals(db, q, audit, kv, ttl=120, max_failures=3, lockout=300, clock=clock)
    return db, audit, kv, q, ap


def test_audit_chain_detects_tampering(stack):
    db, audit, *_ = stack
    for i in range(5):
        audit.record("desktop", "x.y", "ok", params={"i": i, "password": "hunter2"})
    ok, bad = audit.verify()
    assert ok and bad is None
    assert audit.tail(1)[0]["params"]["password"] == "***"          # secrets are never written
    db.execute("UPDATE audit SET outcome='ok-but-forged' WHERE id=3")
    ok, bad = audit.verify()
    assert not ok and bad == 3


def test_audit_detects_deleted_row(stack):
    db, audit, *_ = stack
    for i in range(4):
        audit.record("desktop", "a", "ok")
    db.execute("DELETE FROM audit WHERE id=2")
    assert audit.verify()[0] is False


def test_tokens_hashed_scoped_revocable(tmp_path):
    ts = TokenStore(Database(tmp_path / "s.db"))
    raw = ts.create("ui", ["admin"])
    assert ts.verify(raw, "admin")
    assert ts.verify(raw, "bridge.agent") is None
    assert ts.verify("jv_wrong") is None and ts.verify(None) is None
    rows = ts.db.query("SELECT hash FROM tokens")
    assert raw not in rows[0]["hash"]                                   # stored hashed only
    ts.revoke(ts.list()[0]["id"])
    assert ts.verify(raw) is None
    with pytest.raises(ValueError):
        ts.create("x", ["root"])


def test_estop_persists_blocks_and_only_desktop_resets(tmp_path, clock):
    db = Database(tmp_path / "s.db")
    audit, kv = AuditLog(db, clock), KV(db)
    es = EmergencyStop(kv, audit, clock)
    hit = []
    es.add_hook(lambda: hit.append(1))
    es.guard()
    es.engage("alexa", "test")
    assert hit == [1]
    with pytest.raises(EmergencyStopActive):
        es.guard()
    es2 = EmergencyStop(kv, audit, clock)                                 # survives restart
    assert es2.engaged
    with pytest.raises(PermissionError):
        es2.reset("alexa")
    es2.reset("desktop")
    es2.guard()


@pytest.mark.parametrize("principal,risk,alexa_mode,verdict", [
    ("desktop", SAFE, "never", "allow"),
    ("desktop", SENSITIVE, "never", "approve"),
    ("desktop", DESTRUCTIVE, "never", "approve"),
    ("alexa", SAFE, "direct", "allow"),
    ("alexa", SAFE, "never", "deny"),
    ("alexa", SENSITIVE, "approval", "approve"),
    ("alexa", DESTRUCTIVE, "approval", "deny"),
    ("scheduler", SENSITIVE, "never", "approve"),
    ("scheduler", SAFE, "never", "allow"),
    ("remote", SAFE, "never", "deny"),
    ("desktop", "blocked", "never", "deny"),
])
def test_policy_matrix(principal, risk, alexa_mode, verdict):
    assert Policy().evaluate(principal, risk, alexa_mode=alexa_mode).verdict == verdict


def test_policy_flags():
    p = Policy()
    assert p.evaluate("desktop", DESTRUCTIVE).desktop_only
    assert p.evaluate("alexa", SENSITIVE, alexa_mode="approval").otp_allowed
    assert not p.evaluate("voice", DESTRUCTIVE).otp_allowed
    assert p.evaluate("scheduler", SENSITIVE, preapproved=True).verdict == "allow"
    assert p.evaluate("scheduler", DESTRUCTIVE, preapproved=True).verdict == "approve"


def mk(q, action="a", params=None, status=T.AWAITING):
    return q.submit(action, params or {}, "alexa", status=status)[0]


def test_task_numbers_priorities_and_dedupe(stack):
    *_, q, _ = stack
    t1, c1 = q.submit("x", {"a": 1}, "desktop", priority=5)
    t2, c2 = q.submit("x", {"a": 1}, "desktop")
    assert c1 and not c2 and t1["id"] == t2["id"] and t1["num"] == 1
    t3, _ = q.submit("y", {}, "desktop", priority=1)
    assert t3["num"] == 2
    assert [t["action"] for t in q.runnable()] == ["y", "x"]             # urgent first
    q.set_status(t1["id"], T.COMPLETED, result={"ok": 1})
    t4, c4 = q.submit("x", {"a": 1}, "desktop")                           # allowed again once finished
    assert c4 and t4["num"] == 3
    assert q.get(1)["result"] == {"ok": 1} and q.get(t1["id"])["num"] == 1


def test_terminal_status_is_final(stack):
    *_, q, _ = stack
    t = q.submit("x", {}, "desktop")[0]
    q.set_status(t["id"], T.COMPLETED)
    q.set_status(t["id"], T.FAILED, error="late")
    assert q.get(t["id"])["status"] == T.COMPLETED


def test_approval_desktop_click(stack):
    *_, q, ap = stack
    t = mk(q)
    ap.request(t, desktop_only=False, otp_allowed=True)
    with pytest.raises(ApprovalError):
        ap.approve(t["id"], "alexa")                                       # voice can't "click"
    out = ap.approve(t["id"], "desktop")
    assert out["status"] == T.PENDING
    with pytest.raises(ApprovalError):
        ap.approve(t["id"], "desktop")                                     # single use


def test_otp_single_use_bound_to_task_and_expires(stack, clock):
    *_, q, ap = stack
    t1, t2 = mk(q, "a"), mk(q, "b")
    a1 = ap.request(t1, desktop_only=False, otp_allowed=True)
    a2 = ap.request(t2, desktop_only=False, otp_allowed=True)
    assert a1["code"] != a2["code"] and len(a1["code"]) == 4
    out = ap.confirm_code(" ".join(a1["code"]), "alexa")                   # "4 8 1 9" spoken as digits
    assert out["id"] == t1["id"] and out["status"] == T.PENDING
    assert q.get(t2["id"])["status"] == T.AWAITING                         # other task untouched
    with pytest.raises(ApprovalError):
        ap.confirm_code(a1["code"], "alexa")                               # replay fails
    clock.advance(121)
    with pytest.raises(ApprovalError):
        ap.confirm_code(a2["code"], "alexa")                               # expired
    assert q.get(t2["id"])["status"] == T.FAILED


def test_otp_lockout_after_failures(stack, clock):
    db, audit, kv, q, _ = stack
    ap = Approvals(db, q, audit, kv, ttl=1000, max_failures=3, lockout=300, clock=clock)
    t = mk(q)
    a = ap.request(t, desktop_only=False, otp_allowed=True)
    bad = "0000" if a["code"] != "0000" else "1111"
    for _ in range(3):
        with pytest.raises(ApprovalError):
            ap.confirm_code(bad, "alexa")
    with pytest.raises(ApprovalError, match="locked"):
        ap.confirm_code(a["code"], "alexa")                                # even the right code is refused
    clock.advance(301)
    assert ap.confirm_code(a["code"], "alexa")["status"] == T.PENDING


def test_desktop_only_has_no_code(stack):
    *_, q, ap = stack
    t = mk(q)
    a = ap.request(t, desktop_only=True, otp_allowed=True)
    assert a["code"] is None
    with pytest.raises(ApprovalError):
        ap.confirm_code("0000", "alexa")


def test_locks(tmp_path, clock):
    lt = T.LockTable(Database(tmp_path / "l.db"), clock)
    assert lt.acquire("minecraft", "r1", 60)
    assert not lt.acquire("minecraft", "r2", 60)
    assert lt.acquire("minecraft", "r1", 60)                               # re-entrant for holder
    clock.advance(61)
    assert lt.acquire("minecraft", "r2", 60)                               # expired lock is reclaimed
    lt.release("minecraft", "r2")
    assert lt.holder("minecraft") is None


def test_redact_nested():
    out = redact({"a": {"api_key": "x", "n": 1}, "list": [{"Authorization": "Bearer z"}], "long": "y" * 3000})
    assert out["a"]["api_key"] == "***" and out["list"][0]["Authorization"] == "***"
    assert len(out["long"]) < 1100
