"""Regression tests for bugs found in the bug hunt. Each one failed before its fix."""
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
