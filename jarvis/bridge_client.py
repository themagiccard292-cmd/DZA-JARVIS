"""Tiny client for Server Manager's side of the bridge (also used by the tests).

It only moves messages. It never executes anything: performing and verifying the work is Server
Manager's job through its own authorized tools.

  python -m jarvis.bridge_client --url https://HOST --token jv_... heartbeat
  python -m jarvis.bridge_client ... list
  python -m jarvis.bridge_client ... claim 12
  python -m jarvis.bridge_client ... report 12 --status completed --verified --evidence "server answers on :25565"
  python -m jarvis.bridge_client ... infra
  python -m jarvis.bridge_client ... watch --every 60      # heartbeat + print new pending requests
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import httpx


class BridgeClient:
    def __init__(self, url: str, token: str, *, client: httpx.Client | None = None, name: str = "server-manager"):
        self.http = client or httpx.Client(base_url=url.rstrip("/"), timeout=20)
        self.http.headers["Authorization"] = f"Bearer {token}"
        self.name = name

    def _check(self, r: httpx.Response):
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code}: {r.text}")
        return r.json()

    def info(self): return self._check(self.http.get("/bridge/v1/info"))
    def heartbeat(self, info=None): return self._check(self.http.post("/bridge/v1/heartbeat", json={"info": info or {}}))
    def pending(self, limit=20): return self._check(self.http.get("/bridge/v1/requests", params={"status": "pending", "limit": limit}))["requests"]
    def get(self, ref): return self._check(self.http.get(f"/bridge/v1/requests/{ref}"))
    def claim(self, ref): return self._check(self.http.post(f"/bridge/v1/requests/{ref}/claim"))
    def report(self, ref, status, verified=False, evidence="", error="", result=None):
        return self._check(self.http.post(f"/bridge/v1/requests/{ref}/result", json={
            "status": status, "verified": verified, "evidence": evidence, "error": error, "result": result}))
    def infra(self): return self._check(self.http.get("/bridge/v1/infra"))["facts"]
    def put_fact(self, key, value): return self._check(self.http.put(f"/bridge/v1/infra/{key}", json={"value": value}))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="jarvis.bridge_client")
    ap.add_argument("--url", default=os.environ.get("JARVIS_BRIDGE_URL"))
    ap.add_argument("--token", default=os.environ.get("JARVIS_BRIDGE_TOKEN"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info"); sub.add_parser("heartbeat"); sub.add_parser("list"); sub.add_parser("infra")
    c = sub.add_parser("claim"); c.add_argument("ref")
    r = sub.add_parser("report"); r.add_argument("ref"); r.add_argument("--status", required=True, choices=["completed", "failed"])
    r.add_argument("--verified", action="store_true"); r.add_argument("--evidence", default=""); r.add_argument("--error", default="")
    f = sub.add_parser("fact"); f.add_argument("key"); f.add_argument("value", help="JSON value")
    w = sub.add_parser("watch"); w.add_argument("--every", type=int, default=60)
    a = ap.parse_args(argv)
    if not a.url or not a.token:
        print("need --url and --token (or JARVIS_BRIDGE_URL / JARVIS_BRIDGE_TOKEN)", file=sys.stderr)
        return 2
    cl = BridgeClient(a.url, a.token)
    try:
        if a.cmd == "info": out = cl.info()
        elif a.cmd == "heartbeat": out = cl.heartbeat()
        elif a.cmd == "list": out = cl.pending()
        elif a.cmd == "infra": out = cl.infra()
        elif a.cmd == "claim": out = cl.claim(a.ref)
        elif a.cmd == "report": out = cl.report(a.ref, a.status, a.verified, a.evidence, a.error)
        elif a.cmd == "fact": out = cl.put_fact(a.key, json.loads(a.value))
        else:
            seen = set()
            while True:
                for q in cl.pending():
                    if q["id"] not in seen:
                        seen.add(q["id"]); print(json.dumps(q), flush=True)
                time.sleep(a.every)
        print(json.dumps(out, indent=2))
        return 0
    except RuntimeError as e:
        print(f"error {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
