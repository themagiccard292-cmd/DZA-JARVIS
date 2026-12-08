# Security model

**Principle:** whoever or whatever asks (desktop, voice, Alexa, scheduler, Server Manager), the same policy decides.

## Exposure

| Surface | Where | Protection |
|---|---|---|
| Admin app (UI and full API) | `127.0.0.1:8765` only | admin bearer token (random, stored hashed, file mode 600), Host header must be loopback (stops DNS-rebinding), cross-origin writes refused, WebSockets authenticate with their first message |
| Public gateway | `:8766`, the only thing to tunnel | `/alexa`: Amazon signature + certificate chain + timestamp + skill ID + approved account; `/bridge/v1/*`: scoped bearer tokens; `/healthz`. No docs pages, 64 KB body limit, rate limits |

There is **no unauthenticated endpoint that executes anything.** Without a configured skill ID the Alexa route rejects everything.

## Risk levels

`safe` runs. `sensitive` asks first. `destructive` asks on the desktop only. `blocked` never runs.

| Who asks | safe | sensitive | destructive |
|---|---|---|---|
| Desktop | runs | click Approve | click Approve |
| Voice (microphone) | runs | desktop click or spoken code | desktop click only |
| Alexa | only whitelisted read-only actions | desktop click or spoken code | refused |
| Scheduler | runs | only if you pre-approved that automation | never pre-approved |
| Server Manager | queue only, cannot trigger actions | n/a | n/a |

Alexa has no access to shell, files, or mouse/keyboard at all.

## Other protections

- **Emergency stop:** persistent across restarts; kills running processes, cancels active tasks and pending bridge requests, stops speech, blocks new work. Only the desktop can reset it. Alexa and voice can trigger it.
- **Audit log:** every submitted, approved, denied, executed and failed action, hash-chained so edits or deletions are detectable (Logs → *Check log integrity*). Secrets and tokens are redacted.
- **Files:** only inside authorised folders, symlinks resolved, "delete" moves to a trash folder.
- **Shell:** dangerous patterns (recursive delete, disk formatting, shutdown, registry edits, piping downloads into a shell) are classified destructive.
- **SSH:** key-only, host key pinned after you confirm the fingerprint, a changed key is refused, production machines are read-only.
- **Privacy:** Dean's conversations, voice history and devices live in his profile database. The shared database holds only infrastructure facts and the bridge queue. Server Manager tokens cannot read the profile database.
- **ChatGPT/Codex:** planning only, read-only sandbox; output is schema-validated and every step re-checked by the policy. JARVIS never touches Codex's stored login.
- **Production:** JARVIS does not modify Aiden's production infrastructure by itself. Server work goes to Server Manager, and mutating requests need Dean's approval.

## Known limits

- Anyone logged in as Dean on the PC can read the admin token file.
- The spoken-code check proves someone can see the PC's screen, not who they are.
- Windows hardening (separate low-privilege user for JARVIS) is recommended but not set up by the installer.
