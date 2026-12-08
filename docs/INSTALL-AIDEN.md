# Aiden: Ubuntu and Server Manager

JARVIS runs on Dean's PC. Aiden's side has two small jobs: **let Dean's JARVIS use an Ubuntu machine** (optional), and **connect Server Manager to the bridge** (the main one). JARVIS never takes over Server Manager's responsibilities, and it does not touch production infrastructure unless you authorise it.

## A. Connect Server Manager (recommended path)

Follow [SERVER-MANAGER-BRIDGE.md](SERVER-MANAGER-BRIDGE.md). Server Manager polls JARVIS (or Dean pastes hand-off packets), performs requests with its own tools, verifies the result and reports back. No inbound access to your servers is needed.

## B. Let JARVIS run commands on an Ubuntu machine (optional)

1. On Dean's PC, open JARVIS → **Computers** → copy **JARVIS's SSH public key**.
2. On the Ubuntu machine, as the account JARVIS should use (prefer a non-root user):

   ```bash
   mkdir -p ~/.ssh && chmod 700 ~/.ssh
   echo "PASTE-THE-PUBLIC-KEY-HERE" >> ~/.ssh/authorized_keys
   chmod 600 ~/.ssh/authorized_keys
   ```

3. Get the machine's host key fingerprint so Dean can compare it:

   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```

4. In JARVIS → Computers, add the machine (use its Tailscale name if you have Tailscale), press **Fetch fingerprint**, compare it with step 3, and only then press **They match, trust it**.

JARVIS uses SSH keys only (no passwords), pins the host key, and refuses to connect if it ever changes. Tick **Production** when adding anything that matters: JARVIS can then run read-only status checks but refuses `remote.run`.

Revoke anytime with **Revoke** in JARVIS, and remove the key from `authorized_keys`.

## C. Running JARVIS itself on Ubuntu (development or a headless host)

```bash
bash scripts/install-ubuntu.sh        # venv in ~/.local/share/jarvis-env, jarvis init
~/.local/share/jarvis-env/bin/jarvis doctor
~/.local/share/jarvis-env/bin/jarvis run --no-ui
```

The script installs `espeak-ng` and `python3-tk` with `sudo apt` only if you answer yes. To keep it running, copy `scripts/jarvis.service` to `~/.config/systemd/user/` and run `systemctl --user enable --now jarvis`.
