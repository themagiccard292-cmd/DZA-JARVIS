"""Authorized remote Ubuntu computers over SSH (key auth only, pinned host keys)."""
from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path

import asyncssh

from .actions.registry import ActionResult, ActionSpec, Ctx, Param, Registry
from .config import Config
from .db import Database
from .platform_ops import classify_shell
from .security import BLOCKED, SAFE, SENSITIVE
from .util import Clock

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
  name TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT 'ubuntu',
  host TEXT NOT NULL,
  port INTEGER NOT NULL DEFAULT 22,
  user TEXT NOT NULL,
  host_key TEXT,
  authorized INTEGER NOT NULL DEFAULT 0,
  production INTEGER NOT NULL DEFAULT 0,
  notes TEXT,
  added REAL NOT NULL,
  last_seen REAL,
  last_status TEXT
);
"""
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,31}$")
HOST_RE = re.compile(r"^[A-Za-z0-9._\-:]{1,253}$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_\-]{0,31}$")

STATUS_CMD = ("echo host=$(hostname); echo uptime=$(uptime -p); echo load=$(cut -d' ' -f1-3 /proc/loadavg); "
              "free -m | awk '/Mem:/{print \"mem_total_mb=\"$2\"\\nmem_used_mb=\"$3}'; "
              "df -P / | awk 'NR==2{print \"disk_root_percent=\"$5}'; "
              "(command -v sensors >/dev/null && sensors 2>/dev/null | grep -m1 -i 'core 0' | sed 's/^/temp_hint=/') || true")


class RemoteError(Exception):
    pass


class RemoteManager:
    def __init__(self, cfg: Config, db: Database, clock: Clock = time.time):
        self.cfg, self.db, self.clock = cfg, db, clock
        db.script(SCHEMA)
        self._conns: set[asyncssh.SSHClientConnection] = set()

    # ---- keys
    @property
    def key_path(self) -> Path:
        return self.cfg.keys_dir / "id_ed25519"

    def ensure_keypair(self) -> str:
        """Create JARVIS's own SSH key if missing; returns the public key line to put in authorized_keys."""
        self.cfg.ensure_dirs()
        if not self.key_path.exists():
            key = asyncssh.generate_private_key("ssh-ed25519", comment="jarvis")
            key.write_private_key(str(self.key_path))
            os.chmod(self.key_path, 0o600)
            key.write_public_key(str(self.key_path) + ".pub")
        return Path(str(self.key_path) + ".pub").read_text().strip()

    # ---- registry
    def add(self, name: str, host: str, user: str, *, port: int = 22, kind: str = "ubuntu",
            production: bool = False, notes: str = "") -> dict:
        if not NAME_RE.match(name) or not HOST_RE.match(host) or not USER_RE.match(user) or not 1 <= port <= 65535:
            raise RemoteError("invalid device name, host, user or port")
        if kind != "ubuntu":
            raise RemoteError("only Ubuntu (SSH) devices are supported remotely")
        self.db.execute(
            "INSERT INTO devices(name,kind,host,port,user,production,notes,added,authorized) VALUES(?,?,?,?,?,?,?,?,0) "
            "ON CONFLICT(name) DO UPDATE SET host=excluded.host, port=excluded.port, user=excluded.user, "
            "production=excluded.production, notes=excluded.notes, host_key=NULL, authorized=0",
            (name, kind, host, port, user, int(production), notes, self.clock()))
        return self.get(name)

    def get(self, name: str) -> dict:
        d = self.db.one("SELECT * FROM devices WHERE name=?", (name,))
        if not d:
            raise RemoteError(f"no such device '{name}'")
        return d

    def list(self) -> list[dict]:
        return self.db.query("SELECT * FROM devices ORDER BY name")

    def is_production(self, name: str) -> bool:
        r = self.db.one("SELECT production FROM devices WHERE name=?", (name,))
        return bool(r and r["production"])

    def remove(self, name: str) -> None:
        self.db.execute("DELETE FROM devices WHERE name=?", (name,))

    async def fetch_host_key(self, name: str) -> tuple[str, str]:
        """Trust-on-first-use: returns (openssh_public_key, sha256_fingerprint) for the user to verify."""
        d = self.get(name)
        try:
            key = await asyncio.wait_for(asyncssh.get_server_host_key(d["host"], d["port"], config=None), 15)
        except Exception as e:
            raise RemoteError(f"couldn't reach {d['host']}:{d['port']}: {e}")
        return key.export_public_key("openssh").decode().strip(), key.get_fingerprint("sha256")

    def authorize(self, name: str, host_key: str, fingerprint_confirmed: str) -> dict:
        """Pin the host key after the human confirmed the fingerprint; this is what makes a device 'authorized'."""
        try:
            key = asyncssh.import_public_key(host_key)
        except Exception:
            raise RemoteError("that is not a valid SSH public host key")
        if key.get_fingerprint("sha256") != fingerprint_confirmed:
            raise RemoteError("fingerprint doesn't match the key")
        self.get(name)
        self.db.execute("UPDATE devices SET host_key=?, authorized=1 WHERE name=?", (host_key, name))
        return self.get(name)

    def revoke(self, name: str) -> None:
        self.db.execute("UPDATE devices SET authorized=0, host_key=NULL WHERE name=?", (name,))

    # ---- connect/run
    async def _connect(self, d: dict) -> asyncssh.SSHClientConnection:
        if not d["authorized"] or not d["host_key"]:
            raise RemoteError(f"{d['name']} is not authorized (no pinned host key)")
        if not self.key_path.exists():
            raise RemoteError("JARVIS has no SSH key yet; run setup to create one")
        known = asyncssh.import_known_hosts(f"[{d['host']}]:{d['port']} {d['host_key']}\n")
        try:
            conn = await asyncio.wait_for(asyncssh.connect(
                d["host"], d["port"], username=d["user"], client_keys=[str(self.key_path)], known_hosts=known,
                password=None, agent_path=None, config=None, preferred_auth="publickey",
                connect_timeout=10, keepalive_interval=15), 20)
        except asyncssh.HostKeyNotVerifiable:
            raise RemoteError(f"HOST KEY MISMATCH for {d['name']}: refusing to connect (possible impersonation)")
        except asyncssh.PermissionDenied:
            raise RemoteError(f"{d['name']} rejected JARVIS's key; add the JARVIS public key to authorized_keys")
        except (OSError, asyncio.TimeoutError, asyncssh.Error) as e:
            raise RemoteError(f"couldn't connect to {d['name']}: {e}")
        self._conns.add(conn)
        return conn

    async def run(self, name: str, command: str, timeout: int = 60) -> dict:
        d = self.get(name)
        conn = await self._connect(d)
        try:
            r = await conn.run(command, check=False, timeout=timeout)
            out = {"rc": r.exit_status, "stdout": str(r.stdout or "")[:65536], "stderr": str(r.stderr or "")[:65536]}
            self.db.execute("UPDATE devices SET last_seen=?, last_status='ok' WHERE name=?", (self.clock(), name))
            return out
        except asyncssh.TimeoutError:
            raise RemoteError(f"command timed out after {timeout}s on {name}")
        except asyncssh.Error as e:
            raise RemoteError(f"SSH error on {name}: {e}")
        finally:
            conn.close()
            self._conns.discard(conn)

    async def status(self, name: str) -> dict:
        try:
            r = await self.run(name, STATUS_CMD, timeout=20)
        except RemoteError as e:
            self.db.execute("UPDATE devices SET last_status=? WHERE name=?", (f"error: {e}"[:200], name))
            raise
        info = dict(line.split("=", 1) for line in r["stdout"].splitlines() if "=" in line)
        return info

    def close_all(self) -> None:
        for c in list(self._conns):
            c.close()
        self._conns.clear()


# ---------------------------------------------------------------- actions
def register(reg: Registry, rm: RemoteManager) -> None:
    S = Param

    async def list_(ctx: Ctx, p: dict) -> ActionResult:
        devs = [{k: d[k] for k in ("name", "host", "authorized", "production", "last_seen", "last_status")} for d in rm.list()]
        return ActionResult(True, f"{len(devs)} remote computer{'s' if len(devs) != 1 else ''} registered.", {"devices": devs})

    async def status(ctx: Ctx, p: dict) -> ActionResult:
        try:
            info = await rm.status(p["device"])
        except RemoteError as e:
            return ActionResult(False, str(e))
        sp = (f"{p['device']} is up. {info.get('uptime', '')}. Load {info.get('load', '?')}. "
              f"Disk {info.get('disk_root_percent', '?')} full.")
        return ActionResult(True, sp, info)

    async def run(ctx: Ctx, p: dict) -> ActionResult:
        try:
            r = await rm.run(p["device"], p["command"], p.get("timeout", 60))
        except RemoteError as e:
            return ActionResult(False, str(e))
        ok = r["rc"] == 0
        return ActionResult(ok, "Command finished." if ok else f"Command failed with exit code {r['rc']}.", r)

    def run_risk(p: dict) -> str:
        try:
            if rm.is_production(p.get("device", "")):
                return BLOCKED          # production changes go through Server Manager, never directly
        except Exception:
            pass
        return classify_shell(str(p.get("command", "")))

    R = reg.register
    R(ActionSpec("remote.list", "List authorized remote computers", list_, SAFE, kind="remote", timeout=10))
    R(ActionSpec("remote.status", "Read-only health check of a remote Ubuntu computer", status, SAFE,
                 {"device": S("str", max_len=32)}, alexa="direct", kind="remote", timeout=40,
                 resources=lambda p: [f"host:{p['device']}"]))
    R(ActionSpec("remote.run", "Run a shell command on a remote Ubuntu computer", run, run_risk,
                 {"device": S("str", max_len=32), "command": S("str", max_len=4000),
                  "timeout": S("int", False, 60, minimum=1, maximum=600)},
                 kind="remote", timeout=620, resources=lambda p: [f"host:{p['device']}"]))
