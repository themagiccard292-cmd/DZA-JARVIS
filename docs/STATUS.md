# What is verified and what is not

Built and tested in a Linux container with a fake clock, a fake Codex (a stub script), a synthetic Amazon PKI plus Amazon's real certificate chain, a loopback SSH server, and Chromium driven by Playwright.

## Verified by automated tests (197)

- Security: policy matrix, approvals, one-time code (single use, task-bound, expiry, lockout), emergency stop (kills processes, cancels tasks and bridge requests, persists), hash-chained audit with redaction, token scopes.
- Tasks: queue, priorities, dedupe, resource locks, cancellation; scheduler (interval, daily, weekly, once; missed runs not replayed; destructive never pre-approved).
- Local actions on Linux: status/diagnosis, apps, files (authorised roots, symlink escape refused, trash), shell with classification, screenshots (virtual display), mouse/keyboard (virtual display).
- SSH: key-only, trust-on-first-use with fingerprint confirmation, mismatch refused, production read-only.
- Server Manager bridge: heartbeat availability, claim/result, locks, dedupe, expiry, hand-off packets, honest wording, emergency stop behaviour.
- Alexa: certificate URL rules, chain validation (Amazon's real chain), signature, timestamp, skill ID, fail-closed, retry idempotency, unknown-account approval, every intent, follow-ups, task status, spoken code, interaction model validity.
- Voice: speech recognition of spoken commands and the wake phrase using generated speech, barge-in, push-to-talk, interrupt, emergency stop by voice.
- Brain: rules; Codex path with a stub (schema validation, refusal of unknown actions, honest failure text).
- Admin API: auth, Host/Origin guards, settings whitelist, every route family.
- UI (Chromium): sign-in, live state, commands, hostile text rendered inert, approval/deny, emergency stop and reset, computers, Server Manager panel and hand-off, automations, audit verification, honest capability list, a synthetic microphone → WebSocket → recognition → answer, narrow-window layout.

- Installation: `scripts/install-ubuntu.sh` run from scratch in a clean environment, followed by `jarvis init` and `jarvis doctor`.

## Not verified (could not be run here)

| Item | Why | What to do |
|---|---|---|
| `install-windows.ps1`, `autostart-windows.ps1` | no PowerShell/Windows here (Windows wheels for every dependency were confirmed to exist for Python 3.12 and 3.13) | run it; `jarvis doctor` reports what is missing |
| Windows command builders (PowerShell, `winget`, `taskkill`, SAPI speech, Edge window) | no Windows in the container; builders are pure functions with unit tests of their output only | `jarvis doctor`, then try each command once |
| Real Codex plans | no ChatGPT login here | `codex login`; Settings should show ChatGPT working |
| Real Alexa device and Developer Console | no Amazon account | follow ALEXA-SETUP.md |
| Tailscale Funnel | no tailnet | follow ALEXA-SETUP.md step 2 |
| Real Server Manager agent | does not exist here | create a token, run `bridge_client watch` |
| Real microphone and speakers | no audio hardware; accuracy of PocketSphinx on a human voice is unmeasured | try push-to-talk; use Vosk for free-form speech |
| Vosk | its model download was blocked in the container | implemented but untested |
| Remote Ubuntu over the network | only a loopback test server | add one machine and press Check |
