import asyncio
import base64
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi.testclient import TestClient

from jarvis import tasks as T
from jarvis.alexa import AlexaSkill, AlexaVerifier
from jarvis.alexa import verify as V
from jarvis.alexa.skill import FIXED_INTENTS
from jarvis.api.public import create_public_app
from jarvis.bridge_client import BridgeClient
from jarvis.core import Jarvis

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "alexa-skill" / "skill-package" / "interactionModels" / "custom" / "en-US.json"
SKILL_ID = "amzn1.ask.skill.test-1234"
USER = "amzn1.ask.account.DEAN"
CERT_URL = "https://s3.amazonaws.com/echo.api/test-cert.pem"


# ---------------------------------------------------------------- a throwaway CA + Alexa-style cert
def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


class Pki:
    def __init__(self, san="echo-api.amazon.com", leaf_valid=(-10, 300)):
        self.ca_key = rsa.generate_private_key(65537, 2048)
        now = datetime.now(timezone.utc)
        self.ca = (x509.CertificateBuilder().subject_name(_name("Test Root")).issuer_name(_name("Test Root"))
                   .public_key(self.ca_key.public_key()).serial_number(1)
                   .not_valid_before(now - timedelta(days=3650)).not_valid_after(now + timedelta(days=3650))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(self.ca_key.public_key()), False)
                   .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
                   .sign(self.ca_key, hashes.SHA256()))
        self.leaf_key = rsa.generate_private_key(65537, 2048)
        self.leaf = (x509.CertificateBuilder().subject_name(_name(san)).issuer_name(self.ca.subject)
                     .public_key(self.leaf_key.public_key()).serial_number(2)
                     .not_valid_before(now + timedelta(days=leaf_valid[0])).not_valid_after(now + timedelta(days=leaf_valid[1]))
                     .add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), False)
                     .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
                     .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                     .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.ca_key.public_key()), False)
                     .add_extension(x509.SubjectKeyIdentifier.from_public_key(self.leaf_key.public_key()), False)
                     .sign(self.ca_key, hashes.SHA256()))
        self.pem = self.leaf.public_bytes(serialization.Encoding.PEM)

    def sign(self, body: bytes, key=None) -> str:
        return base64.b64encode((key or self.leaf_key).sign(body, padding.PKCS1v15(), hashes.SHA256())).decode()


def envelope(intent=None, rtype=None, slots=None, user=USER, skill=SKILL_ID, ts=None, attrs=None, rid=None, new=False):
    ts = ts or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    req = {"type": rtype or "IntentRequest", "requestId": rid or f"amzn1.echo-api.request.{time.time_ns()}", "timestamp": ts, "locale": "en-US"}
    if (rtype or "IntentRequest") == "IntentRequest":
        req["intent"] = {"name": intent, "slots": {k: {"name": k, "value": v} for k, v in (slots or {}).items()}}
    return {"version": "1.0",
            "session": {"new": new, "sessionId": "amzn1.echo-api.session.1", "application": {"applicationId": skill},
                        "attributes": attrs or {}, "user": {"userId": user}},
            "context": {"System": {"application": {"applicationId": skill}, "user": {"userId": user}}},
            "request": req}


@pytest.fixture
def pki():
    return Pki()


@pytest.fixture
async def stack(cfg, pki):
    cfg.alexa_skill_ids = [SKILL_ID]
    cfg.alexa_user_ids = [USER]
    jv = Jarvis(cfg)
    await jv.start()

    async def fetch(url):
        return pki.pem
    verifier = AlexaVerifier(lambda: cfg.alexa_skill_ids, fetcher=fetch, roots=[pki.ca])
    skill = AlexaSkill(jv, verifier, command_wait=3)
    client = TestClient(create_public_app(jv, alexa=skill))

    def post(env, *, sign=True, headers=None, body=None):
        raw = body if body is not None else json.dumps(env).encode()
        h = {"SignatureCertChainUrl": CERT_URL, "Signature-256": pki.sign(raw), "Content-Type": "application/json"}
        if not sign:
            h.pop("Signature-256")
        h.update(headers or {})
        return client.post("/alexa", content=raw, headers=h)

    async def say(env, **kw):
        r = await asyncio.to_thread(post, env, **kw)
        return r
    yield jv, post, say, pki
    await jv.stop()


def speech(r):
    return r.json()["response"]["outputSpeech"]["text"]


# ---------------------------------------------------------------- verification
def test_cert_url_validation():
    ok = ["https://s3.amazonaws.com/echo.api/echo-api-cert.pem", "https://s3.amazonaws.com:443/echo.api/x.pem",
          "HTTPS://S3.AMAZONAWS.COM/echo.api/x.pem", "https://s3.amazonaws.com/echo.api/../echo.api/x.pem"]
    bad = ["http://s3.amazonaws.com/echo.api/x.pem", "https://s3.amazonaws.com.evil.com/echo.api/x.pem",
           "https://evil.com/s3.amazonaws.com/echo.api/x.pem", "https://s3.amazonaws.com:8443/echo.api/x.pem",
           "https://s3.amazonaws.com/echo.api.evil/x.pem", "https://s3.amazonaws.com/evil/echo.api/x.pem",
           "https://s3.amazonaws.com/echo.api/../evil/x.pem", "https://user@s3.amazonaws.com/echo.api/x.pem",
           "https://s3.amazonaws.com/echo.api/%2e%2e/evil.pem", "", "ftp://s3.amazonaws.com/echo.api/x.pem"]
    for u in ok[:3]:
        V.validate_cert_url(u)
    for u in bad:
        with pytest.raises(V.AlexaVerificationError):
            V.validate_cert_url(u)


def test_chain_validation_against_REAL_amazon_certificates():
    """Genuine Amazon-issued Alexa chain (legacy cert, expired 2019): validates at a date inside its life, fails now."""
    pem = (ROOT / "tests" / "data" / "amazon-echo-api-legacy-chain.pem").read_bytes()
    roots = V.load_system_roots()
    leaf = V.verify_chain(pem, roots, datetime(2018, 12, 1, tzinfo=timezone.utc))
    assert "echo-api.amazon.com" in leaf.subject.rfc4514_string()
    with pytest.raises(V.AlexaVerificationError, match="rejected"):
        V.verify_chain(pem, roots, datetime(2026, 12, 8, tzinfo=timezone.utc))               # expired today
    with pytest.raises(V.AlexaVerificationError):
        V.verify_chain(pem, [], datetime(2018, 12, 1, tzinfo=timezone.utc))                  # not chained to our trust store


def test_chain_rejects_wrong_san_expired_and_untrusted():
    now = datetime.now(timezone.utc)
    good = Pki()
    V.verify_chain(good.pem, [good.ca], now)
    with pytest.raises(V.AlexaVerificationError):
        V.verify_chain(Pki(san="evil.example.com").pem, [Pki().ca], now)
    p = Pki(san="evil.example.com")
    with pytest.raises(V.AlexaVerificationError):
        V.verify_chain(p.pem, [p.ca], now)                                                    # right CA, wrong name
    p = Pki(leaf_valid=(-100, -1))
    with pytest.raises(V.AlexaVerificationError):
        V.verify_chain(p.pem, [p.ca], now)                                                    # expired leaf
    with pytest.raises(V.AlexaVerificationError):
        V.verify_chain(good.pem, [Pki().ca], now)                                             # untrusted CA
    with pytest.raises(V.AlexaVerificationError):
        V.verify_chain(b"not a pem", [good.ca], now)


async def test_valid_signed_request_accepted(stack):
    jv, post, say, pki = stack
    r = await say(envelope("HelpIntent".replace("Help", "AMAZON.Help")))
    assert r.status_code == 200 and "restart Minecraft" in speech(r)


async def test_tampered_body_and_wrong_key_rejected(stack):
    jv, post, say, pki = stack
    env = envelope("AMAZON.HelpIntent")
    raw = json.dumps(env).encode()
    good_sig = pki.sign(raw)
    tampered = raw.replace(b"HelpIntent", b"CancelIntent")
    r = await asyncio.to_thread(lambda: TestClient(create_public_app(jv, alexa=AlexaSkill(jv, AlexaVerifier(lambda: [SKILL_ID], fetcher=lambda u: _pem(pki), roots=[pki.ca])))).post(
        "/alexa", content=tampered, headers={"SignatureCertChainUrl": CERT_URL, "Signature-256": good_sig}))
    assert r.status_code == 400 and "signature" in r.json()["error"]
    other = Pki()
    r = await say(env, headers={"Signature-256": other.sign(raw)})                           # signed by someone else's key
    assert r.status_code == 400
    assert (await say(env, sign=False)).status_code == 400                                   # unsigned
    assert any(a["action"] == "alexa.verify" and a["outcome"] == "denied" for a in jv.audit.tail(10))


async def _pem(pki):
    return pki.pem


async def test_bad_cert_url_stale_timestamp_wrong_skill_refused(stack):
    jv, post, say, pki = stack
    r = await say(envelope("AMAZON.HelpIntent"), headers={"SignatureCertChainUrl": "https://evil.com/echo.api/c.pem"})
    assert r.status_code == 400
    old = (datetime.now(timezone.utc) - timedelta(seconds=400)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r = await say(envelope("AMAZON.HelpIntent", ts=old))
    assert r.status_code == 400 and "timestamp" in r.json()["error"]
    r = await say(envelope("AMAZON.HelpIntent", skill="amzn1.ask.skill.someone-elses"))
    assert r.status_code == 403
    r = await say(envelope("AMAZON.HelpIntent"), body=b"{not json")
    assert r.status_code == 400


async def test_fails_closed_without_configured_skill_id(cfg, pki):
    cfg.alexa_skill_ids = []
    jv = Jarvis(cfg)
    skill = AlexaSkill(jv, AlexaVerifier(lambda: cfg.alexa_skill_ids, fetcher=lambda u: _pem(pki), roots=[pki.ca]))
    c = TestClient(create_public_app(jv, alexa=skill))
    raw = json.dumps(envelope("AMAZON.HelpIntent")).encode()
    r = c.post("/alexa", content=raw, headers={"SignatureCertChainUrl": CERT_URL, "Signature-256": pki.sign(raw)})
    assert r.status_code == 403 and "no Alexa skill ID" in r.json()["error"]


async def test_failed_verification_rate_limit(stack):
    jv, post, say, pki = stack
    codes = []
    for _ in range(32):
        codes.append((await say(envelope("AMAZON.HelpIntent"), sign=False)).status_code)
    assert codes[:30] == [400] * 30 and codes[30] == 429


# ---------------------------------------------------------------- users
async def test_unknown_alexa_account_must_be_approved_on_desktop(cfg, pki):
    cfg.alexa_skill_ids = [SKILL_ID]
    cfg.alexa_user_ids = []
    jv = Jarvis(cfg)
    await jv.start()
    try:
        skill = AlexaSkill(jv, AlexaVerifier(lambda: [SKILL_ID], fetcher=lambda u: _pem(pki), roots=[pki.ca]))
        out = await skill.handle(envelope("SystemStatusIntent", user="amzn1.ask.account.STRANGER"))
        assert "isn't linked" in out["response"]["outputSpeech"]["text"] and not jv.tasks.list()
        assert jv.mem.alexa_users()[0]["status"] == "pending"
        jv.mem.alexa_set_status("amzn1.ask.account.STRANGER", "approved")
        out = await skill.handle(envelope("SystemStatusIntent", user="amzn1.ask.account.STRANGER"))
        assert "CPU" in out["response"]["outputSpeech"]["text"]
        jv.mem.alexa_set_status("amzn1.ask.account.STRANGER", "blocked")
        out = await skill.handle(envelope("SystemStatusIntent", user="amzn1.ask.account.STRANGER"))
        assert "isn't allowed" in out["response"]["outputSpeech"]["text"]
    finally:
        await jv.stop()


# ---------------------------------------------------------------- conversations
async def test_launch_and_quick_command(stack):
    jv, post, say, pki = stack
    r = await say(envelope(rtype="LaunchRequest", new=True))
    j = r.json()
    assert "JARVIS online" in speech(r) and j["response"]["shouldEndSession"] is False and "reprompt" in j["response"]
    assert "hasn't checked in" in speech(r)                                                # honest about Server Manager
    r = await say(envelope("SystemStatusIntent"))
    assert "CPU" in speech(r) and r.json()["response"]["shouldEndSession"] is True
    t = jv.tasks.get(1)
    assert t["origin"] == "alexa" and t["status"] == T.COMPLETED
    assert jv.mem.turns(5)[0]["channel"] == "alexa"


async def test_free_text_command_intent_and_screenshot_flow(stack):
    jv, post, say, pki = stack
    r = await say(envelope("CommandIntent", slots={"command": "how's my computer doing"}))
    assert "CPU" in speech(r)
    r = await say(envelope("CommandIntent", slots={"command": "tell me a joke"}))
    assert "ChatGPT brain isn't available" in speech(r) or "didn't recognise" in speech(r)       # honest, no faking


async def test_alexa_cannot_run_shell_or_read_files(stack, tmp_path):
    jv, post, say, pki = stack
    marker = tmp_path / "x"
    for text in (f"run command touch {marker}", "read file secrets.txt", "type hello", "list files"):
        r = await say(envelope("CommandIntent", slots={"command": text}))
        assert "can't do that from here" in speech(r), text
    assert not marker.exists()
    assert all(t["status"] == T.FAILED and t["error"].startswith("denied") for t in jv.tasks.list())


async def test_sensitive_restart_needs_code_then_goes_to_server_manager(stack):
    """The headline flow: Alexa -> JARVIS -> (code) -> Server Manager -> verified -> Alexa status."""
    jv, post, say, pki = stack
    sm = TestClient(create_public_app(jv), base_url="http://b")
    cl = BridgeClient("http://b", jv.tokens.create("sm", ["bridge.agent"]), client=sm)
    r = await say(envelope("RestartMinecraftIntent"))
    j = r.json()
    assert "additional authentication" in speech(r) and "four digit code" in speech(r)
    assert j["response"]["shouldEndSession"] is False                                      # follow-up expected
    assert j["sessionAttributes"]["lastTask"] == 1
    assert jv.bridge.list() == []                                                          # nothing sent to Server Manager yet
    ap = jv.approvals.pending()[0]
    assert re.fullmatch(r"\d{4}", ap["code"])
    assert ap["code"] not in speech(r)                                                     # code is shown on the desktop only
    wrong = "0000" if ap["code"] != "0000" else "1111"
    r = await say(envelope("ConfirmIntent", slots={"code": wrong}, attrs=j["sessionAttributes"]))
    assert "not valid" in speech(r) and jv.bridge.list() == []
    r = await say(envelope("ConfirmIntent", slots={"code": ap["code"]}, attrs=j["sessionAttributes"]))
    assert "Confirmed" in speech(r) and "Server Manager" in speech(r)
    assert jv.tasks.get(1)["status"] == T.RUNNING                                          # waiting, not "done"
    r = await say(envelope("StatusIntent", attrs={"lastTask": 1}))
    assert "in progress" in speech(r)
    # Server Manager does the work and verifies
    cl.heartbeat()
    req = cl.pending()[0]
    cl.claim(req["id"])
    cl.report(req["id"], "completed", verified=True, evidence="port 25565 open")
    r = await say(envelope("StatusIntent", slots={"taskNumber": "1"}))
    assert "completed" in speech(r) and "verified" in speech(r)
    # replay of the same code does nothing
    r = await say(envelope("ConfirmIntent", slots={"code": ap["code"]}))
    assert "not valid" in speech(r)


async def test_desktop_approval_also_works_for_alexa_task(stack):
    jv, post, say, pki = stack
    await say(envelope("RestartMinecraftIntent"))
    jv.approvals.approve(1, "desktop")
    t = await jv.wait_task(jv.tasks.get(1), 3)
    assert t["status"] == T.RUNNING and len(jv.bridge.list()) == 1


async def test_code_lockout_through_alexa(stack):
    jv, post, say, pki = stack
    await say(envelope("RestartMinecraftIntent"))
    code = jv.approvals.pending()[0]["code"]
    bad = "0000" if code != "0000" else "1111"
    for _ in range(jv.cfg.otp_max_failures):
        await say(envelope("ConfirmIntent", slots={"code": bad}))
    r = await say(envelope("ConfirmIntent", slots={"code": code}))
    assert "locked" in speech(r) and jv.tasks.get(1)["status"] == T.AWAITING


async def test_long_task_is_queued_not_timed_out(stack, monkeypatch):
    jv, post, say, pki = stack
    import jarvis.actions.local as L

    async def slow(ctx, p):
        await asyncio.sleep(2.2)
        from jarvis.actions import ActionResult
        return ActionResult(True, "Diagnosis finished: all healthy.")
    jv.registry.get("system.diagnose").handler = slow
    skill_wait = 0.5
    jv_skill = AlexaSkill(jv, command_wait=skill_wait)
    t0 = time.time()
    out = await jv_skill.handle(envelope("DiagnoseIntent"))
    assert time.time() - t0 < 2                                                            # answered fast, didn't wait for the task
    sp = out["response"]["outputSpeech"]["text"]
    assert "queued and still working" in sp and "status" in sp and out["response"]["shouldEndSession"] is False
    assert out["sessionAttributes"]["lastTask"] == 1
    await asyncio.sleep(2.0)
    out2 = await jv_skill.handle(envelope("StatusIntent", attrs=out["sessionAttributes"]))
    assert "completed" in out2["response"]["outputSpeech"]["text"] and "all healthy" in out2["response"]["outputSpeech"]["text"]


async def test_follow_up_status_without_number_uses_last_task(stack):
    jv, post, say, pki = stack
    r = await say(envelope("SystemStatusIntent"))
    attrs = r.json()["sessionAttributes"]
    r = await say(envelope("StatusIntent", attrs=attrs))
    assert "Task 1" in speech(r) and "completed" in speech(r)
    r = await say(envelope("StatusIntent", slots={"taskNumber": "42"}))
    assert "don't have a task number 42" in speech(r)


async def test_cancel_task_by_voice(stack):
    jv, post, say, pki = stack
    r = await say(envelope("RestartMinecraftIntent"))
    r = await say(envelope("CancelTaskIntent", slots={"taskNumber": "1"}))
    assert "Cancelled task 1" in speech(r)


async def test_emergency_stop_by_voice_then_everything_refused(stack):
    jv, post, say, pki = stack
    r = await say(envelope("EmergencyStopIntent"))
    assert "Emergency stop engaged" in speech(r) and jv.estop.engaged
    r = await say(envelope("SystemStatusIntent"))
    assert "emergency stop" in speech(r).lower()
    r = await say(envelope(rtype="LaunchRequest", new=True))
    assert "emergency stop is engaged" in speech(r).lower()
    with pytest.raises(PermissionError):
        jv.reset_estop("alexa")                                                            # Alexa cannot undo it


async def test_retry_with_same_request_id_is_idempotent(stack):
    jv, post, say, pki = stack
    env = envelope("RestartMinecraftIntent", rid="amzn1.echo-api.request.SAME")
    a = await say(env)
    b = await say(env)
    assert a.json() == b.json() and len(jv.tasks.list()) == 1


async def test_session_ended_and_unknown_types(stack):
    jv, post, say, pki = stack
    r = await say(envelope(rtype="SessionEndedRequest"))
    assert r.status_code == 200 and r.json()["response"] == {}
    r = await say(envelope("TotallyUnknownIntent"))
    assert "didn't catch" in speech(r)
    r = await say(envelope("AMAZON.StopIntent"))
    assert r.json()["response"]["shouldEndSession"] is True


# ---------------------------------------------------------------- the interaction model we ship
def test_interaction_model_is_consistent_with_the_handler():
    m = json.loads(MODEL.read_text())["interactionModel"]["languageModel"]
    assert m["invocationName"] == "jarvis" and re.fullmatch(r"[a-z' ]+", m["invocationName"])
    intents = {i["name"]: i for i in m["intents"]}
    handled = set(FIXED_INTENTS) | {"CommandIntent", "StatusIntent", "CancelTaskIntent", "ConfirmIntent", "EmergencyStopIntent",
                                    "AMAZON.YesIntent", "AMAZON.NoIntent", "AMAZON.HelpIntent", "AMAZON.StopIntent",
                                    "AMAZON.CancelIntent", "AMAZON.NavigateHomeIntent", "AMAZON.FallbackIntent"}
    assert set(intents) == handled
    seen = {}
    for name, i in intents.items():
        slots = {s["name"] for s in i.get("slots", [])}
        for s in i["samples"]:
            used = set(re.findall(r"\{(\w+)\}", s))
            assert used <= slots, (name, s)
            assert s.lower() not in seen, f"duplicate sample {s!r} in {name} and {seen[s.lower()]}"
            seen[s.lower()] = name
            assert not re.search(r"[^a-z0-9' ]", re.sub(r"\{\w+\}", "", s)), (name, s)                           # Alexa-legal sample characters
    assert {s["type"] for i in m["intents"] for s in i.get("slots", [])} <= {"AMAZON.SearchQuery", "AMAZON.NUMBER", "AMAZON.FOUR_DIGIT_NUMBER"}
    for i in m["intents"]:
        if any(s["type"] == "AMAZON.SearchQuery" for s in i.get("slots", [])):
            assert all(re.search(r"\w+ \{command\}|^to \{command\}", s) for s in i["samples"]), "SearchQuery needs a carrier phrase"
            assert len(i.get("slots", [])) == 1
    manifest = json.loads((MODEL.parents[2] / "skill.json").read_text())["manifest"]
    assert manifest["apis"]["custom"]["endpoint"]["uri"].endswith("/alexa")
    assert manifest["apis"]["custom"]["endpoint"]["sslCertificateType"] == "Trusted"
