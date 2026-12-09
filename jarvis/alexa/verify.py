"""Verification of requests from the Alexa service, per Amazon's security requirements:

  1. SignatureCertChainUrl: https, host s3.amazonaws.com, path under /echo.api/, port 443 (or none)
  2. the chain is valid for 'echo-api.amazon.com' and chains to a trusted root, at request time
  3. Signature-256 (RSA/SHA-256) over the exact request body verifies with the leaf's public key
  4. request.timestamp is within 150 seconds of now (replay protection)
  5. the applicationId matches OUR skill (checked by the skill handler, but enforced here too)

Everything fails closed: no configured skill ID => every request is refused.
"""
from __future__ import annotations

import base64
import json
import posixpath
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable
from urllib.parse import unquote, urlparse

import certifi
import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

CERT_HOST = "s3.amazonaws.com"
CERT_PATH_PREFIX = "/echo.api/"
CERT_SAN = "echo-api.amazon.com"
TOLERANCE_S = 150
MAX_CERT_BYTES = 64 * 1024


class AlexaVerificationError(Exception):
    def __init__(self, reason: str, status: int = 400):
        super().__init__(reason)
        self.reason, self.status = reason, status


def validate_cert_url(url: str) -> str:
    if not url:
        raise AlexaVerificationError("missing SignatureCertChainUrl")
    u = urlparse(url)
    if u.scheme.lower() != "https":
        raise AlexaVerificationError("certificate URL must use https")
    if (u.hostname or "").lower() != CERT_HOST:
        raise AlexaVerificationError("certificate URL host is not s3.amazonaws.com")
    if u.port not in (None, 443):
        raise AlexaVerificationError("certificate URL port must be 443")
    if u.username or u.password:
        raise AlexaVerificationError("certificate URL must not carry credentials")
    path = posixpath.normpath(unquote(u.path))
    if not path.startswith(CERT_PATH_PREFIX) or ".." in u.path or ".." in unquote(u.path):
        raise AlexaVerificationError("certificate URL path must start with /echo.api/")
    return url


def load_system_roots() -> list[x509.Certificate]:
    with open(certifi.where(), "rb") as f:
        return x509.load_pem_x509_certificates(f.read())


async def default_fetcher(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as c:
        r = await c.get(url)
        r.raise_for_status()
        if len(r.content) > MAX_CERT_BYTES:
            raise AlexaVerificationError("certificate file too large")
        return r.content


def verify_chain(pem: bytes, roots: list[x509.Certificate], at: datetime) -> x509.Certificate:
    try:
        chain = x509.load_pem_x509_certificates(pem)
    except ValueError:
        raise AlexaVerificationError("certificate chain is not valid PEM")
    if not chain:
        raise AlexaVerificationError("empty certificate chain")
    leaf, inter = chain[0], chain[1:]
    try:
        verifier = (PolicyBuilder().store(Store(roots)).time(at)
                    .build_server_verifier(x509.DNSName(CERT_SAN)))
        verifier.verify(leaf, inter)
    except VerificationError as e:
        raise AlexaVerificationError(f"certificate chain rejected: {e}")
    except Exception as e:  # malformed extensions etc.
        raise AlexaVerificationError(f"certificate chain could not be verified: {e}")
    return leaf


def verify_signature(leaf: x509.Certificate, signature_b64: str, body: bytes) -> None:
    try:
        sig = base64.b64decode(signature_b64, validate=True)
    except Exception:
        raise AlexaVerificationError("Signature-256 is not valid base64")
    try:
        leaf.public_key().verify(sig, body, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise AlexaVerificationError("request signature does not match the body", 400)
    except Exception:
        raise AlexaVerificationError("request signature could not be checked", 400)


def check_timestamp(env: dict, now: float) -> None:
    ts = (env.get("request") or {}).get("timestamp")
    if not ts:
        raise AlexaVerificationError("request has no timestamp")
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
    except ValueError:
        raise AlexaVerificationError("request timestamp is malformed")
    if abs(now - t.timestamp()) > TOLERANCE_S:
        raise AlexaVerificationError(f"request timestamp is outside the {TOLERANCE_S}s tolerance")


class AlexaVerifier:
    def __init__(self, skill_ids: Callable[[], list[str]] | list[str], *,
                 fetcher: Callable[[str], Awaitable[bytes]] = default_fetcher,
                 roots: list[x509.Certificate] | None = None, clock: Callable[[], float] = time.time):
        self._ids = skill_ids if callable(skill_ids) else (lambda: skill_ids)
        self.fetcher, self.clock = fetcher, clock
        self._roots = roots
        self._cache: dict[str, tuple[x509.Certificate, float]] = {}

    @property
    def roots(self) -> list[x509.Certificate]:
        if self._roots is None:
            self._roots = load_system_roots()
        return self._roots

    async def _leaf(self, url: str, now: float) -> x509.Certificate:
        hit = self._cache.get(url)
        if hit and now < hit[1]:
            return hit[0]
        try:
            pem = await self.fetcher(url)
        except AlexaVerificationError:
            raise
        except Exception as e:     # network down, 404, timeout... must count as a failed request, never a 500
            raise AlexaVerificationError(f"could not fetch the signing certificate ({type(e).__name__})", 400) from e
        leaf = verify_chain(pem, self.roots, datetime.fromtimestamp(now, timezone.utc))
        self._cache[url] = (leaf, min(leaf.not_valid_after_utc.timestamp(), now + 3600))
        return leaf

    async def verify(self, headers, body: bytes) -> dict:
        ids = [i for i in self._ids() if i]
        if not ids:
            raise AlexaVerificationError("no Alexa skill ID is configured, so every request is refused", 403)
        url = validate_cert_url(headers.get("signaturecertchainurl", ""))
        sig = headers.get("signature-256")
        if not sig:
            raise AlexaVerificationError("missing Signature-256 header")
        now = self.clock()
        leaf = await self._leaf(url, now)
        verify_signature(leaf, sig, body)
        try:
            env = json.loads(body)
        except ValueError:
            raise AlexaVerificationError("body is not JSON")
        if not isinstance(env, dict) or not isinstance(env.get("request"), dict):
            raise AlexaVerificationError("body is not an Alexa request")
        check_timestamp(env, now)
        app_id = ((env.get("session") or {}).get("application") or {}).get("applicationId") \
            or (((env.get("context") or {}).get("System") or {}).get("application") or {}).get("applicationId")
        if app_id not in ids:
            raise AlexaVerificationError("request is for a different skill", 403)
        return env
