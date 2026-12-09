# J.A.R.V.I.S.

A personal assistant for Dean that runs on his own **Linux** desktop. It controls the computer, talks to Aiden's Server Manager, listens by microphone and by Amazon Alexa, and keeps a tamper-evident log of everything it does.

- **No paid AI key, no local language model.** Understanding comes from a built-in command parser that works offline. For anything it doesn't recognise, JARVIS can ask the **Codex CLI signed in with Dean's ChatGPT account**. Codex only *proposes* a plan. JARVIS checks every step against its own allow-list and risk rules before anything runs. JARVIS never reads, copies or stores Codex's login.
- **Server Manager does the server work.** JARVIS queues requests and shows their status. It never SSHes into Aiden's servers to do what Server Manager is responsible for.
- **Nothing is faked.** If Server Manager hasn't checked in, the UI says "not linked". If Codex isn't signed in, it says so. The Settings page lists what works and what is waiting.

## Quick start (Linux)

Full steps: [docs/INSTALL.md](docs/INSTALL.md). In short:

```bash
bash scripts/install.sh
jarvis doctor
jarvis run
```

Then, optionally, sign in to Codex (`codex login`, choose ChatGPT), set up [Alexa](docs/ALEXA-SETUP.md), and give Aiden's Server Manager a token ([docs/SERVER-MANAGER-BRIDGE.md](docs/SERVER-MANAGER-BRIDGE.md)).

Aiden / Server Manager side: [docs/INSTALL-AIDEN.md](docs/INSTALL-AIDEN.md). Security model: [docs/SECURITY.md](docs/SECURITY.md). Windows is experimental only: [docs/WINDOWS.md](docs/WINDOWS.md).

## What it can do

| Area | Capability |
|---|---|
| Computer | system status and diagnosis, open/close programs (native, Flatpak and Snap), screenshots, list/read/write/move/delete files in authorised folders (delete goes to a trash folder), shell commands, mouse and keyboard (X11 sessions), install/update software (apt, dnf, pacman, zypper) |
| Remote Ubuntu | read-only status, and commands on computers you authorised by SSH key and fingerprint (production machines are read-only) |
| Server Manager | queue, task numbers, priorities, statuses, locks, duplicate prevention, shared infrastructure facts, activity log, availability, manual hand-off |
| Automations | `every 30m`, `daily 08:00`, `weekly mon 09:00`, `once 2026-12-31 23:00`, run through the same safety rules |
| Voice | push-to-talk, "Hey JARVIS" wake word, spoken replies, interrupt, history, all processed locally |
| Alexa | custom skill "Jarvis", follow-ups, task status, long tasks answered immediately then checked later, spoken code for sensitive actions |
| Desktop | dark console window (Wayland and X11): conversation, voice orb, live stats, tasks, computers, Server Manager, automations, logs, settings, always-visible **Emergency stop** |

## How it fits together

```
 Alexa ──HTTPS──▶  free tunnel  ──▶  PUBLIC gateway :8766   (only /alexa, /bridge/v1/*, /healthz)
 Server Manager ─▶  (Tailscale Funnel)        │ signature-verified / token-authenticated
                                              ▼
 Desktop UI ──▶ ADMIN app 127.0.0.1:8765 ──▶ JARVIS core ──▶ policy ──▶ task queue ──▶ actions
 (loopback only, admin token)                    │             │
                                                 │             └─▶ approvals (desktop click or one-time spoken code)
                                                 └─▶ memory (separate databases) · audit log (hash-chained)
```

Memory is kept in three separate SQLite files so Dean's private data never mixes with shared infrastructure facts: `profile_dean.db` (conversations, tasks, devices, automations), `shared.db` (infrastructure facts and the bridge queue, no personal data), `system.db` (audit log, tokens, approvals).

## Status: what has and hasn't been verified

Everything was built and tested in a Linux container. "Verified" means an automated test exercised it. **Things that need a real desktop session, Dean's accounts or his hardware could not be run here** and are listed as such. The full list is in [docs/STATUS.md](docs/STATUS.md).

| Verified by automated tests (252) | Not verified yet (needs a real desktop, accounts or hardware) |
|---|---|
| security policy, approvals, one-time code lockout, emergency stop, audit chain, tokens | a real Wayland or X11 desktop session (screenshot tools and `pkexec` dialog are tested with stand-ins) |
| task queue, locks, dedupe, scheduler | a real `codex login` and Codex plans (sign-in detection is tested with a stub CLI) |
| Linux app launch/close (long names, desktop launchers, self-protection), software installs (sudo / pkexec / refusal paths) | the systemd user service (`systemd-analyze` needs a user session) |
| Server Manager bridge protocol, hand-off packets | a real Server Manager agent connected to the bridge |
| Alexa signature, certificate and timestamp checks (against Amazon's real certificate chain), skill responses | a real Alexa device, the Developer Console skill, Tailscale Funnel |
| SSH device flow (key-only, fingerprint pinning) | SSH to a real Ubuntu machine |
| browser UI end to end in Chromium, including a synthetic microphone → speech recognition → command; installer run from scratch | a physical microphone and speakers; Vosk (free-form speech, optional); snap-packaged Chromium |

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[voice,control,dev]"
python -m pytest
```

The browser test also needs `node` with the `playwright` package; it skips itself otherwise.
