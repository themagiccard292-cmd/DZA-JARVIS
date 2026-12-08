import asyncio
import sys

import asyncssh
import pytest

from jarvis.actions import Ctx, Registry
from jarvis.db import Database
from jarvis.remote import RemoteError, RemoteManager, register
from jarvis.security import BLOCKED, DESTRUCTIVE, SAFE, SENSITIVE

pytestmark = pytest.mark.skipif(sys.platform.startswith("win"), reason="test ssh server runs posix shells")


class FakeServer(asyncssh.SSHServer):
    def __init__(self, authorized_keys):
        self.authorized_keys = authorized_keys

    def begin_auth(self, username):
        return True

    def public_key_auth_supported(self):
        return True

    def password_auth_supported(self):
        return False

    def validate_public_key(self, username, key):
        return any(key.get_fingerprint() == k.get_fingerprint() for k in self.authorized_keys)


async def handle(process):
    cmd = process.command or ""
    p = await asyncio.create_subprocess_shell(cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await p.communicate()
    process.stdout.write(out.decode())
    process.stderr.write(err.decode())
    process.exit(p.returncode)


@pytest.fixture
async def ssh_env(cfg, tmp_path):
    rm = RemoteManager(cfg, Database(tmp_path / "r.db"))
    pub = rm.ensure_keypair()
    client_pub = asyncssh.import_public_key(pub)
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    other_key = asyncssh.generate_private_key("ssh-ed25519")

    async def start(hk):
        acc = await asyncssh.listen("127.0.0.1", 0, server_factory=lambda: FakeServer([client_pub]),
                                    server_host_keys=[hk], process_factory=handle)
        return acc, acc.sockets[0].getsockname()[1]

    servers = []

    async def make(hk=host_key):
        acc, port = await start(hk)
        servers.append(acc)
        return port

    yield rm, make, host_key, other_key
    for s in servers:
        s.close()
        await s.wait_closed()


async def authorize(rm, name, port, production=False):
    rm.add(name, "127.0.0.1", "dean", port=port, production=production)
    key, fp = await rm.fetch_host_key(name)
    return rm.authorize(name, key, fp)


async def test_keypair_permissions_and_idempotent(cfg, tmp_path):
    rm = RemoteManager(cfg, Database(tmp_path / "r.db"))
    a = rm.ensure_keypair()
    assert a.startswith("ssh-ed25519 ") and oct(rm.key_path.stat().st_mode & 0o777) == "0o600"
    assert rm.ensure_keypair() == a


async def test_unauthorized_device_refused(ssh_env):
    rm, make, *_ = ssh_env
    port = await make()
    rm.add("box", "127.0.0.1", "dean", port=port)
    with pytest.raises(RemoteError, match="not authorized"):
        await rm.run("box", "echo hi")


async def test_run_and_status_over_real_ssh(ssh_env):
    rm, make, *_ = ssh_env
    port = await make()
    await authorize(rm, "box", port)
    r = await rm.run("box", "echo hello; echo oops 1>&2; exit 4")
    assert r["rc"] == 4 and r["stdout"].strip() == "hello" and r["stderr"].strip() == "oops"
    info = await rm.status("box")
    assert "uptime" in info and "mem_total_mb" in info and info["disk_root_percent"].endswith("%")
    assert rm.get("box")["last_status"] == "ok"


async def test_host_key_change_is_refused(ssh_env):
    rm, make, host_key, other_key = ssh_env
    port = await make(host_key)
    await authorize(rm, "box", port)
    assert (await rm.run("box", "echo ok"))["rc"] == 0
    # a different machine appears on the same address
    port2 = await make(other_key)
    rm.db.execute("UPDATE devices SET port=? WHERE name='box'", (port2,))
    with pytest.raises(RemoteError, match="HOST KEY MISMATCH"):
        await rm.run("box", "echo owned")


async def test_wrong_client_key_is_rejected_cleanly(ssh_env, cfg):
    rm, make, *_ = ssh_env
    port = await make()
    await authorize(rm, "box", port)
    other = asyncssh.generate_private_key("ssh-ed25519")
    __import__("os").remove(str(rm.key_path) + ".pub")
    other.write_private_key(str(rm.key_path))                # JARVIS's key no longer authorised on the server
    with pytest.raises(RemoteError, match="rejected JARVIS's key"):
        await rm.run("box", "echo hi")


async def test_timeout(ssh_env):
    rm, make, *_ = ssh_env
    port = await make()
    await authorize(rm, "box", port)
    with pytest.raises(RemoteError, match="timed out"):
        await rm.run("box", "sleep 5", timeout=1)


async def test_fingerprint_must_match_to_authorize(ssh_env):
    rm, make, host_key, other_key = ssh_env
    port = await make()
    rm.add("box", "127.0.0.1", "dean", port=port)
    key, fp = await rm.fetch_host_key("box")
    with pytest.raises(RemoteError):
        rm.authorize("box", key, other_key.get_fingerprint("sha256"))
    assert rm.get("box")["authorized"] == 0


async def test_input_validation(cfg, tmp_path):
    rm = RemoteManager(cfg, Database(tmp_path / "r.db"))
    for name, host, user in [("Bad Name", "h", "u"), ("ok", "h;rm", "u"), ("ok", "h", "root; id"), ("ok", "-oProxyCommand=x", "u")]:
        with pytest.raises(RemoteError):
            rm.add(name, host, user)
    with pytest.raises(RemoteError):
        rm.add("win", "h", "u", kind="windows")


async def test_actions_and_production_guard(ssh_env, cfg):
    rm, make, *_ = ssh_env
    port = await make()
    await authorize(rm, "lab", port)
    await authorize(rm, "prod", port, production=True)
    reg = Registry()
    register(reg, rm)

    class Core:  # minimal ctx
        pass
    ctx = Ctx(Core(), {"id": "t"}, "desktop")
    run = reg.get("remote.run")
    assert run.risk_for({"device": "lab", "command": "ls"}) == SENSITIVE
    assert run.risk_for({"device": "lab", "command": "rm -rf /srv"}) == DESTRUCTIVE
    assert run.risk_for({"device": "prod", "command": "ls"}) == BLOCKED       # production: via Server Manager only
    assert reg.get("remote.status").risk_for({"device": "prod"}) == SAFE      # read-only health check still allowed
    res = await reg.get("remote.status").handler(ctx, {"device": "prod"})
    assert res.ok and "disk" in res.summary.lower()
    res = await run.handler(ctx, run.clean({"device": "lab", "command": "echo from-lab"}))
    assert res.ok and "from-lab" in res.data["stdout"]
    res = await reg.get("remote.list").handler(ctx, {})
    assert {d["name"] for d in res.data["devices"]} == {"lab", "prod"}
