"""Manual hand-off: copy/paste packets for when Server Manager can't poll the API.

Outbound packets are plain text a human pastes into the Server Manager Dot. The Dot's reply (RESULT
blocks) is pasted back into the JARVIS desktop UI, which is authenticated, and applied with
actor "manual:<who>". A Dot cannot compute signatures, so integrity is a plain checksum only to
catch truncated copy/paste; trust comes from the human at the desktop.
"""
from __future__ import annotations

import hashlib
import json
import re
import time

from .service import BridgeError, BridgeService

HEADER = "=== JARVIS -> SERVER MANAGER HANDOFF (jarvis-handoff/1) ==="
FOOTER = "=== END HANDOFF ==="


def export_packet(bridge: BridgeService, nums: list[int] | None = None) -> str:
    reqs = [r for r in bridge.list(status="pending", limit=200) if (nums is None or r["num"] in nums)]
    reqs.sort(key=lambda r: (r["priority"], r["num"]))
    if not reqs:
        raise BridgeError("there are no pending requests to hand off")
    blocks = []
    for r in reqs:
        v = bridge.public_view(r)
        blocks.append(f"--- REQUEST {r['num']} ---\n" + json.dumps(
            {k: v[k] for k in ("num", "action", "params", "priority", "summary", "mutating", "resource")}, indent=2))
    body = "\n".join(blocks)
    checksum = hashlib.sha256(body.encode()).hexdigest()[:12]
    stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(bridge.clock()))
    return (f"{HEADER}\nIssued: {stamp}\nRequests: {len(reqs)}\n\n"
            "Server Manager: for each request below, perform it with your normal authorized tools, VERIFY the outcome,\n"
            "then reply with one RESULT block per request exactly like this:\n\n"
            "RESULT <num>\nstatus: completed | failed\nverified: yes | no\nevidence: <one line proving it>\nerror: <only if failed>\n\n"
            "Do not act on anything that is not listed. Do not invent results.\n\n"
            f"{body}\n\nchecksum: {checksum}\n{FOOTER}\n")


def verify_checksum(packet: str) -> bool:
    m = re.search(r"checksum:\s*([0-9a-f]{12})", packet)
    if not m:
        return False
    start = packet.find("--- REQUEST")
    end = packet.rfind("\n\nchecksum:")
    return start >= 0 and end > start and hashlib.sha256(packet[start:end].encode()).hexdigest()[:12] == m.group(1)


_RESULT = re.compile(r"RESULT\s+#?(\d+)\s*\n(.*?)(?=\n\s*RESULT\s+#?\d+\s*\n|\Z)", re.S | re.I)


def parse_results(text: str) -> list[dict]:
    out = []
    for m in _RESULT.finditer(text):
        fields = {}
        for line in m.group(2).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                fields[k.strip().lower()] = v.strip()
        status = fields.get("status", "").lower()
        if status not in ("completed", "failed"):
            raise BridgeError(f"RESULT {m.group(1)}: status must be completed or failed (got '{status}')")
        out.append({"num": int(m.group(1)), "status": status,
                    "verified": fields.get("verified", "no").lower() in ("yes", "true", "y", "1"),
                    "evidence": fields.get("evidence", ""), "error": fields.get("error", "")})
    if not out:
        raise BridgeError("no RESULT blocks found")
    return out


def apply_results(bridge: BridgeService, text: str, who: str) -> list[dict]:
    applied = []
    for r in parse_results(text):
        req = bridge.get(r["num"])
        if not req:
            raise BridgeError(f"request #{r['num']} does not exist")
        if req["status"] == "pending":                     # manual path: claim implicitly on the human's behalf
            bridge.claim(req["id"], f"manual:{who}")
        applied.append(bridge.report(req["id"], f"manual:{who}", status=r["status"], verified=r["verified"],
                                     evidence=r["evidence"], error=r["error"], manual=True))
    return applied
