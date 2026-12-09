"""Regression tests for bugs found in the bug hunt. Each one failed before its fix."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from jarvis import tasks as T
from jarvis.approvals import ApprovalError
from jarvis.api.public import create_public_app
from jarvis.brain import rules
from jarvis.core import Jarvis

from test_infra import mk, stack  # noqa: F401  (fixture reuse)

# Characters that str.isdigit() accepts but int() / hmac.compare_digest() choke on.
WEIRD = ["²", "٣", "①", "9" * 5000, "99999999999999999999"]


@pytest.mark.parametrize("code", ["١٢٣٤", "²³⁴⁵", "①②③④"])
def test_spoken_code_with_non_ascii_digits_is_a_clean_refusal(stack, code):
    *_, q, ap = stack
    ap.request(mk(q), desktop_only=False, otp_allowed=True)
    with pytest.raises(ApprovalError):          # used to escape as TypeError (an HTTP 500 / Alexa error)
        ap.confirm_code(code, "alexa")


@pytest.mark.parametrize("ref", WEIRD)
def test_task_lookup_by_odd_reference_is_none_not_a_crash(stack, ref):
    *_, q, _ = stack
    assert q.get(ref) is None


@pytest.mark.parametrize("ref", WEIRD)
def test_bridge_lookup_by_odd_reference_is_none(tmp_path, cfg, clock, ref):
    jv = Jarvis(cfg, clock=clock)
    assert jv.bridge.get(ref) is None


@pytest.mark.parametrize("text", ["cancel task ²", "cancel task 99999999999999999999", "cancel task " + "9" * 5000])
def test_rules_do_not_crash_on_odd_task_numbers(text):
    p = rules.parse(text)
    assert p is not None and p.meta == "cancel" and p.meta_args["num"] is None


async def test_public_gateway_survives_odd_content_length(cfg, clock):
    """A raw 0xB2 byte ("²" in latin-1) in Content-Length passes str.isdigit() but int() rejects it."""
    jv = Jarvis(cfg, clock=clock)
    app = create_public_app(jv)
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
             "path": "/healthz", "raw_path": b"/healthz", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"b"), (b"content-length", b"\xb2")], "client": ("127.0.0.1", 1),
             "server": ("b", 80)}
    await app(scope, receive, send)
    assert sent[0]["status"] < 500


# ------------------------------------------------------------------ Alexa verification
import httpx  # noqa: E402

from jarvis.alexa.verify import AlexaVerificationError, AlexaVerifier  # noqa: E402

CERT_URL = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"


@pytest.mark.parametrize("exc", [httpx.ConnectError("down"), httpx.ReadTimeout("slow"),
                                 httpx.HTTPStatusError("404", request=httpx.Request("GET", CERT_URL),
                                                       response=httpx.Response(404))])
async def test_unfetchable_certificate_is_a_verification_failure_not_a_500(exc):
    async def fetcher(url):
        raise exc

    v = AlexaVerifier(["amzn1.ask.skill.x"], fetcher=fetcher, roots=[])
    with pytest.raises(AlexaVerificationError):
        await v.verify({"signaturecertchainurl": CERT_URL, "signature-256": "AAAA"}, b"{}")


# ------------------------------------------------------------------ bridge limits
def test_bridge_list_limit_is_clamped(cfg, clock):
    jv = Jarvis(cfg, clock=clock)
    # direct inserts keep this independent of the submit() signature
    for i in range(3):
        jv.bridge.db.execute(
            "INSERT INTO bridge_requests(id,num,action,params,priority,status,dedupe_key,resource,mutating,requested_by,summary,"
            "created,updated,expires) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"id{i}", i + 1, "minecraft.status", "{}", 3, "pending", f"k{i}", "minecraft", 0, "desktop", "s",
             clock(), clock(), clock() + 999))
    assert len(jv.bridge.list("pending", limit=-1)) == 1                  # -1 meant "no limit" to SQLite
    assert len(jv.bridge.pending_for_agent(-1)) == 1


# ------------------------------------------------------------------ file actions
import time as _time  # noqa: E402

from jarvis.actions import local  # noqa: E402
from jarvis.actions.registry import Ctx  # noqa: E402


def test_jarvis_own_secrets_are_never_reachable_through_file_actions(cfg, tmp_path):
    cfg.allowed_roots = [str(tmp_path)]                   # an authorized folder that happens to contain JARVIS's home
    for secret in ("admin.token", "profile_dean.db", "keys/id_ed25519", "config.json"):
        with pytest.raises(PermissionError):
            local.resolve_in_roots(cfg, str(cfg.home / secret))
    with pytest.raises(PermissionError):
        local.resolve_in_roots(cfg, str(cfg.home))        # nor the folder itself
    assert local.resolve_in_roots(cfg, str(cfg.files_dir / "notes.txt"))          # its working folders stay usable
    assert local.resolve_in_roots(cfg, str(cfg.screenshots_dir / "shot.png"))
    assert local.resolve_in_roots(cfg, str(tmp_path / "elsewhere.txt"))


@pytest.mark.parametrize("raw", ["a\x00b", "~no_such_user_zz/x"])
def test_unresolvable_paths_are_a_clean_refusal(cfg, raw):
    with pytest.raises(PermissionError):
        local.resolve_in_roots(cfg, raw)


async def test_trash_never_overwrites_an_earlier_deletion(cfg, clock, monkeypatch):
    jv = Jarvis(cfg, clock=clock)
    monkeypatch.setattr(local.time, "time", lambda: 1_800_000_000.0)             # both deletions in the same second
    ctx = Ctx(jv, {"id": "t"}, "desktop")
    a, b = cfg.files_dir / "a" / "x.txt", cfg.files_dir / "b" / "x.txt"
    for f, text in ((a, "first"), (b, "second")):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        assert (await local.file_delete(ctx, {"path": str(f)})).ok
    kept = sorted(p.read_text() for p in (cfg.home / "trash").iterdir())
    assert kept == ["first", "second"]


# ------------------------------------------------------------------ runner
async def test_one_unknown_queued_action_cannot_block_the_whole_queue(cfg, clock):
    """e.g. a task stored by an older version whose action no longer exists."""
    jv = Jarvis(cfg, clock=clock)
    bad, _ = jv.tasks.submit("removed.in.this.version", {}, "desktop", dedupe=False)
    good = jv.submit_action("system.status", {}, "desktop").task
    await jv.tick()
    for _ in range(50):
        if jv.tasks.get(good["id"])["status"] == T.COMPLETED:
            break
        await asyncio.sleep(0.05)
        await jv.tick()
    assert jv.tasks.get(good["id"])["status"] == T.COMPLETED
    b = jv.tasks.get(bad["id"])
    assert b["status"] == T.FAILED and "removed.in.this.version" in b["error"]


# ------------------------------------------------------------------ schedules
from jarvis.scheduler import ScheduleError, parse_schedule  # noqa: E402


@pytest.mark.parametrize("text", ["every " + "9" * 5000 + "s", "every 99999999999999999d", "every ٥m", "daily ٠٨:٣٠"])
def test_absurd_or_non_ascii_schedules_are_schedule_errors(text):
    with pytest.raises(ScheduleError):
        parse_schedule(text)
