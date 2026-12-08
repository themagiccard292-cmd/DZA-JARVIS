# Server Manager bridge

JARVIS and Server Manager talk through a small request/result queue. JARVIS **queues**; Server Manager **does and verifies**. JARVIS never runs server commands itself.

## What JARVIS can ask for

`minecraft.status`, `minecraft.start`, `minecraft.stop`, `minecraft.restart`, `pihole.status`, `uptimekuma.status`, `server.status`, `server.diagnose`, `server.custom` (free text). Status requests are safe. Start/stop/restart/custom are sensitive: Dean must approve them (on Alexa with a spoken code). Each request has a number and a priority (1 to 5).

Statuses: `pending` (queued) → `running` (claimed by Server Manager) → `completed`, `failed` or `cancelled`. Dean can cancel only requests nobody has claimed yet.

Rules enforced by JARVIS:

- An identical open request is not queued twice; the second ask is attached to the first.
- Start/stop/restart/custom requests are exclusive per resource. A second change to `minecraft` is refused while another is `pending` or `running`, and a claim is refused (HTTP 409) if the resource is locked.
- An unclaimed request expires after 1 hour; a claimed one must report within 15 minutes. Both end as `failed` with the reason ("Server Manager never picked this up", "claimed but never reported a result"), never as success.

## Connecting (two options)

### Option 1: Server Manager polls (live)

1. Dean: JARVIS → **Server Manager** → *Access tokens* → name `server-manager`, scope `bridge.agent` → **Create token**. It is shown once.
2. Dean makes the public gateway reachable (see [ALEXA-SETUP.md](ALEXA-SETUP.md) step 2) or uses Tailscale between the two machines. The gateway serves only `/bridge/v1/*`, `/alexa` and `/healthz`.
3. Server Manager calls, with `Authorization: Bearer <token>`:

| Call | Meaning |
|---|---|
| `POST /bridge/v1/heartbeat` `{"info": {...}}` | "I'm alive." JARVIS shows **online** for 5 minutes after each call |
| `GET /bridge/v1/requests?status=pending` | work waiting. Empty with header `X-Jarvis-Estop: engaged` while the emergency stop is on |
| `POST /bridge/v1/requests/{num}/claim` | take it. Refused with 409 if it is no longer pending or the resource is locked, 423 while stopped |
| `POST /bridge/v1/requests/{num}/result` `{"status":"completed\|failed","verified":true,"evidence":"…"}` | report. `verified` must be true only if Server Manager actually checked the outcome |
| `GET/PUT /bridge/v1/infra[/{key}]` | shared infrastructure facts (ports, versions). No personal data |

A ready-made client does all of this:

```bash
export JARVIS_BRIDGE_URL=https://dean-pc.tailnet.ts.net  JARVIS_BRIDGE_TOKEN=jv_...
python -m jarvis.bridge_client heartbeat
python -m jarvis.bridge_client list
python -m jarvis.bridge_client claim 12
python -m jarvis.bridge_client report 12 --status completed --verified --evidence "port 25565 answers, 3 players"
python -m jarvis.bridge_client watch --every 60     # heartbeat + print new requests
```

Everything is audited on JARVIS's side. Tokens are stored hashed; revoke one in the UI at any time.

### Option 2: manual hand-off (no connection)

JARVIS → Server Manager → **Export pending requests**. Paste the text into a Server Manager chat. It replies with `RESULT` blocks; paste them into the same box and press **Import results**. These count as *manual* and never make Server Manager look "online".

## How results are spoken and shown

JARVIS only says "completed and verified" when Server Manager said `verified: true`. A result without verification is shown and spoken as "completed but did not verify". A request nobody claims stays `pending` and is described as waiting, never as done.

## Ports and safety

Only the public gateway (default `:8766`) is meant to be reachable from outside. The admin interface (`:8765`) listens on loopback only and must never be tunnelled.
