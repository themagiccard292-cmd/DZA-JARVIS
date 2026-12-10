# What is verified and what is not

Built and tested in a Linux container with a fake clock, a fake Codex (a stub script), a synthetic Amazon PKI plus Amazon's real certificate chain, a loopback SSH server, and Chromium driven by Playwright.

## Verified by automated tests (252)

- Security: policy matrix, approvals, one-time code (single use, task-bound, expiry, lockout), emergency stop (kills processes, cancels tasks and bridge requests, persists), hash-chained audit with redaction, token scopes.
- Tasks: queue, priorities, dedupe, resource locks, cancellation; scheduler (interval, daily, weekly, once; missed runs not replayed; destructive never pre-approved).
- Local actions on Linux: status/diagnosis; apps (installed alias candidates, Flatpak/Snap desktop-launcher fallback, closing long program names, never closing JARVIS itself); files (authorised roots, symlink escape refused, trash); shell with classification; screenshots and mouse/keyboard on a virtual X display.
- Wayland and headless behaviour: session detection, screenshot tool selection and failure messages (with stand-in tools), mouse/keyboard refused honestly.
- Software installs: sudo-passwordless, pkexec, and "no way to get root" paths with stand-in `sudo`/`pkexec`/`apt-get` (tests cannot reach the real ones); command builders for apt, dnf, pacman, zypper; invalid package names refused.
- Codex sign-in: detected by asking `codex login status` (stub CLI); never assumed from the binary existing.
- SSH: key-only, trust-on-first-use with fingerprint confirmation, mismatch refused, production read-only.
- Server Manager bridge: heartbeat availability, claim/result, locks, dedupe, expiry, hand-off packets, honest wording, emergency stop behaviour.
- Alexa: certificate URL rules, chain validation (Amazon's real chain), signature, timestamp, skill ID, fail-closed, retry idempotency, unknown-account approval, every intent, follow-ups, task status, spoken code, interaction model validity.
- Voice: speech recognition of spoken commands and the wake phrase using generated speech, barge-in, push-to-talk, interrupt, emergency stop by voice.
- Brain: rules; Codex path with a stub (schema validation, refusal of unknown actions, honest failure text).
- Admin API: auth, Host/Origin guards, settings whitelist, every route family.
- UI (Chromium): sign-in, live state, commands, hostile text rendered inert, approval/deny, emergency stop and reset, computers, Server Manager panel and hand-off, automations, audit verification, honest capability list, a synthetic microphone → WebSocket → recognition → answer, narrow-window layout.

- Installation: `scripts/install.sh` run from scratch in a clean HOME (environment, `jarvis` symlink, menu entry, service file with rewritten paths, graceful handling of no systemd), re-run is idempotent, then `jarvis doctor`.

## Not verified (could not be run here)

| Item | Why | What to do |
|---|---|---|
| A real Wayland or X11 desktop session | the container has no desktop; Wayland tools and `pkexec` are tested with stand-ins | `jarvis doctor` on Dean's desktop, then "take a screenshot" and "install htop" once each |
| `pkexec` password dialog | no polkit agent here | try "install htop"; a system dialog should appear |
| systemd user service | `systemd-analyze` needs a user session (the file structure is standard) | `systemctl --user enable --now jarvis`, `journalctl --user -u jarvis` |
| Snap-packaged Chromium/Firefox window | no snap here; JARVIS skips `--user-data-dir` for snap browsers because their sandbox can't use a hidden profile folder | open `jarvis ui` and see if the window appears |
| Real Codex plans | no ChatGPT login here | `codex login`; Settings should show ChatGPT working |
| Real Alexa device and Developer Console | no Amazon account | follow ALEXA-SETUP.md |
| Tailscale Funnel | no tailnet | follow ALEXA-SETUP.md step 2 |
| Real Server Manager agent | does not exist here | create a token, run `bridge_client watch` |
| Real microphone and speakers | no audio hardware; PocketSphinx accuracy on a human voice is unmeasured | try push-to-talk; use Vosk for free-form speech |
| Vosk | its model download was blocked in the container; `jarvis voice-setup` (download + install) is tested with a fake model only | implemented but untested with a real model |
| Remote Ubuntu over the network | only a loopback test server | add one machine and press Check |
| dnf / pacman / zypper installs | command lines unit-tested only | try on those systems |
| Windows (all of it) | no Windows; not a target platform | see WINDOWS.md |
