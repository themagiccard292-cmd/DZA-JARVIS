# J.A.R.V.I.S. — Design

Date: 2026-12-08 · Status: approved by Dean/Aiden in conversation (approaches A + Codex CLI brain + build order)

## 1. Intent

Dean wants a personal assistant ("JARVIS") that controls his authorized
computers, coordinates with Aiden's existing *Server Manager* (a ChatGPT Dot
that owns shared infrastructure), and can be driven from the desktop, by
microphone, and from an Alexa device — **without a paid AI API key and without
a locally hosted language model.**

## 2. Goals / non-goals / anti-goals

**Goals**
- Working, tested core: task queue, permissions, audit log, emergency stop, memory.
- Computer execution service (Windows primary, Ubuntu supported) + remote Ubuntu via SSH.
- Server Manager bridge (queues, IDs, priorities, statuses, locks, dedupe, heartbeat, auth).
- Desktop app, local voice (wake word, STT, TTS, push-to-talk, interrupt).
- Alexa custom skill ("jarvis") with follow-ups, task status, queued long tasks, extra auth for sensitive actions.
- Honest labelling of what is verified here vs. awaiting real hardware/accounts.

**Non-goals**
- Calling ChatGPT through private APIs, scraped sessions, or extracted tokens.
- Taking over Server Manager's responsibilities (restart Minecraft, Pi-hole, etc.).
- A cloud-hosted JARVIS. Everything runs on Dean's PC.

**Anti-goals (failure even if it "works")**
- Any unauthenticated endpoint that can run commands.
- Simulated success of Server Manager / Alexa / Codex.
- Mutating Aiden's production infrastructure from JARVIS directly.
- Mixing Dean's private data with Aiden's.

## 3. Approaches considered

*AI brain*
1. OpenAI API key — ruled out (paid, user said no).
2. ChatGPT custom connector/MCP (ChatGPT calls JARVIS) — official but beta, plan-gated, ChatGPT is the UI not JARVIS's brain.
3. **Codex CLI signed in with Dean's ChatGPT account, invoked as `codex exec` (chosen).** Official, no key, no local model. Codex is used *only to plan* (read-only sandbox, JSON-schema output); JARVIS validates and executes through its own gate.

*Alexa transport* (chosen: **A**)
- **A. Backend on Dean's PC, only the Alexa+bridge routes exposed through a free tunnel (Tailscale Funnel / Cloudflare Tunnel).** Chosen.
- B. Alexa-hosted relay with outbound polling — more moving parts, free-tier terms unverified.
- C. Cloud VM — costs money.

*Desktop shell*: local web UI served by the backend and opened in a chromeless Edge/Chrome `--app` window. No build step, no Electron download, works on Windows and Ubuntu. (Electron/Tauri packaging is a later option.)

## 4. Architecture

```
Alexa device ──HTTPS──► tunnel ──► PUBLIC app (127.0.0.1:8766)
Server Manager ─HTTPS─► tunnel ──►   /alexa  /bridge/v1/*   (only these routes)

Desktop window / voice ─► ADMIN app (127.0.0.1:8765)  UI + full API (bearer token, Host check)

            ┌──────────────────────── core (one process) ────────────────────────┐
            │ TaskQueue ─ Policy/Approvals ─ Executor ─ Audit(hash chain) ─ EStop │
            │ Brain(rules → Codex plan) · Memory(Dean|shared) · Scheduler · Voice │
            │ Bridge(requests, locks, heartbeat) · Remote(SSH) · Monitor          │
            └─────────────────────────────────────────────────────────────────────┘
```

Two ASGI apps in one process share the core. The tunnel points at the **public
app only**; the admin app (UI, shell, files, approvals, settings) is bound to
loopback and never tunnelled.

### 4.1 Security model
- **Principals:** `desktop` (local admin token), `voice`, `alexa`, `scheduler`, `bridge-agent`, `remote`.
- **Tokens:** random 256-bit, stored hashed, scoped (`admin`, `bridge.agent`, `bridge.jarvis`). Public app accepts only bridge-scoped tokens and signed Alexa requests.
- **Alexa auth:** certificate-chain + signature (SHA-256) + timestamp (≤150 s) + application ID + allow-listed Alexa user ID(s).
- **Risk levels per action:** `safe` · `sensitive` · `destructive` · `blocked`. Sensitive/destructive need approval. Approval = desktop click, or a **single-use, task-bound, 2-minute one-time code** shown on the desktop and spoken to Alexa ("confirm 4 8 1 9"). Alexa can never approve destructive actions or run arbitrary shell.
- **Production guard:** devices/targets flagged `production` refuse direct mutation; changes go through the bridge to Server Manager.
- **Emergency stop:** persistent flag; kills tracked child processes; executor, scheduler, Alexa and bridge refuse new work. Reset only from the desktop admin API.
- **Audit:** append-only SQLite table, each row stores `sha256(prev_hash + row)`; `verify()` detects tampering. Every executed *and* refused action is logged.
- **Transport:** loopback for admin; Tailscale (WireGuard) or Funnel/Cloudflare (TLS) for remote; optional direct TLS cert in config.
- **Paths:** file actions limited to configured authorized roots, symlink-safe.

### 4.2 Tasks
`pending → awaiting_approval → running → completed | failed | cancelled`, priorities 1 (urgent) – 5, UUID task IDs, short human numbers (#1, #2…) for voice. Dedupe key = `(action, canonical params)` while a non-terminal task exists. Resource locks with TTL (`minecraft`, `host:<name>`…) held while running.

### 4.3 Brain
`rules` parser handles known commands instantly (offline). Anything else → `CodexBrain.plan()` → `codex exec --sandbox read-only --output-schema … -o …`, result validated against the action registry (unknown actions dropped). Adapter fails visibly if Codex isn't installed/logged in. JARVIS never reads Codex's credential file.

### 4.4 Server Manager bridge
JARVIS ↔ Server Manager via request/response queues over HTTP (token-auth), a manual **handoff packet** mode (checksummed text blocks Dean/Aiden paste into the Dot; the Dot's answer is entered back through the authenticated desktop UI, since a Dot cannot compute signatures), shared-infrastructure facts, activity log, heartbeat-based availability (`unknown` until a real heartbeat; `offline` after TTL). Results carry `verified` + evidence; JARVIS reports "completed, verified" vs "completed, unverified" vs "waiting — Server Manager offline". Nothing is auto-completed.

### 4.5 Memory
Separate SQLite files: `dean.db` (preferences, conversations, voice history, tasks, devices, automations) and `shared.db` (infrastructure facts, bridge history, locks). Aiden's private data has no table here; the bridge serializer allow-lists fields so no Dean conversation text can leave.

### 4.6 Voice
TTS: Windows SAPI (PowerShell) / espeak-ng / spd-say — interruptible child process. STT + wake word: Vosk offline (optional install, small English model), push-to-talk via UI/hotkey. Browser Web Speech STT offered as a clearly-labelled cloud fallback.

### 4.7 Alexa skill
Invocation `jarvis` (may need a two-word fallback such as `my jarvis` — single-word names can fail certification, dev-stage is fine). Intents: `CommandIntent` (SearchQuery), `StatusIntent`, `ConfirmIntent` (code), `YesIntent/NoIntent`, built-ins. Every command answers < 8 s with a task number; long work continues in the queue; "what's the status" reads it back. Session attributes carry last task for follow-ups.

## 5. Verification policy
Verified here (Linux container, automated tests): queue, policy, audit, estop, bridge, Alexa signature/handler, memory separation, scheduler, file/shell/monitor actions, SSH (in-process asyncssh server), Codex adapter (stub binary), UI (Playwright).
**Not verifiable here → labelled "implemented, unverified on real target":** Windows backends (PowerShell, SAPI, winget), real mouse/keyboard on Windows, real Codex login, real Alexa device, real Server Manager Dot, Tailscale Funnel, real microphone.

## 6. Left to the builder
Module layout, UI styling details, exact phrase lists for the rule parser, config file format.
