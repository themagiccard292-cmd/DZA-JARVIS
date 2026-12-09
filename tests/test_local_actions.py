import asyncio
import os
import sys
from pathlib import Path

import pytest

from jarvis import platform_ops as P
from jarvis.actions import Ctx, Registry, ValidationError
from jarvis.actions import local
from jarvis.actions.procs import ProcessRegistry
from jarvis.monitor import Monitor
from jarvis.security import DESTRUCTIVE, SAFE, SENSITIVE


class FakeCore:
    def __init__(self, cfg):
        self.cfg, self.procs, self.monitor = cfg, ProcessRegistry(), Monitor()


@pytest.fixture
def env(cfg):
    reg = Registry()
    local.register(reg, cfg)
    core = FakeCore(cfg)

    async def run(name, params):
        spec = reg.get(name)
        return await spec.handler(Ctx(core, {"id": "t"}, "desktop"), spec.clean(params))
    return reg, core, run


# ---------- platform command builders (the Windows path is verified here only as argv, not on Windows)
def test_windows_shell_and_open_have_no_injection_surface():
    argv = P.shell_argv("powershell", "Get-Process", windows=True)
    assert argv[0] == "powershell.exe" and argv[-1] == "Get-Process"
    argv, env = P.open_app('notepad.exe"; Remove-Item C:\\ #', windows=True)
    assert "Remove-Item" not in " ".join(argv)                         # payload only in env, never in the command
    assert env["JARVIS_TARGET"].startswith("notepad.exe")
    assert P.close_app("chrome", windows=True) == ["taskkill", "/IM", "chrome.exe"]
    assert P.close_app("chrome", True, windows=True)[-1] == "/F"
    assert P.install_argv("Mozilla.Firefox", windows=True)[:3] == ["winget", "install", "--id"]
    assert P.install_argv("htop", windows=False)[:5] == ["sudo", "-n", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get"]
    tts, env = P.tts_argv("hello; calc", windows=True)
    assert "calc" not in " ".join(tts) and env["JARVIS_SAY"] == "hello; calc"


@pytest.mark.parametrize("bad", ["x; rm -rf /", "a b", "../x", "", "a" * 90, "$(id)"])
def test_package_name_validation(bad):
    with pytest.raises(ValueError):
        P.install_argv(bad)


def test_close_app_name_validation():
    with pytest.raises(ValueError):
        P.close_app("a; calc", windows=True)


@pytest.mark.parametrize("cmd,risk", [
    ("Get-Process", "sensitive"), ("ls -la", "sensitive"), ("rm -rf /tmp/x", "destructive"),
    ("Remove-Item C:\\x -Recurse -Force", "destructive"), ("shutdown /s", "destructive"),
    ("sudo rm foo", "destructive"), ("format C:", "destructive"), ("dd if=/dev/zero of=/dev/sda", "destructive"),
])
def test_shell_classification(cmd, risk):
    assert P.classify_shell(cmd) == risk


def test_risk_levels_registered(env, cfg):
    reg, *_ = env
    assert reg.get("app.open").risk_for({"target": "notepad"}) == SAFE if P.IS_WINDOWS else True
    assert reg.get("app.open").risk_for({"target": "firefox"}) == SAFE
    assert reg.get("app.open").risk_for({"target": "/tmp/evil.sh"}) == SENSITIVE
    assert reg.get("app.open").risk_for({"target": "https://example.com"}) == SAFE
    assert reg.get("app.close").risk_for({"name": "firefox", "force": True}) == SENSITIVE
    assert reg.get("file.delete").risk_for({"path": "x"}) == DESTRUCTIVE
    assert reg.get("file.write").risk_for({"path": "x", "content": "", "overwrite": True}) == DESTRUCTIVE
    assert reg.get("shell.run").risk_for({"command": "rm -rf x"}) == DESTRUCTIVE


def test_param_validation(env):
    reg, *_ = env
    with pytest.raises(ValidationError):
        reg.get("file.read").clean({})
    with pytest.raises(ValidationError):
        reg.get("file.read").clean({"path": "a", "evil": 1})
    with pytest.raises(ValidationError):
        reg.get("shell.run").clean({"command": "x", "timeout": 99999})
    with pytest.raises(ValidationError):
        reg.get("input.click").clean({"button": "laser"})
    assert reg.get("shell.run").clean({"command": "x"})["timeout"] == 60
    with pytest.raises(ValidationError):
        reg.get("nope.nothing")


# ---------- files
async def test_file_roundtrip_and_trash(env, cfg):
    reg, core, run = env
    r = await run("file.write", {"path": "notes/a.txt", "content": "hello"})
    assert r.ok
    assert (await run("file.read", {"path": "notes/a.txt"})).data["text"] == "hello"
    assert not (await run("file.write", {"path": "notes/a.txt", "content": "x"})).ok          # no silent overwrite
    assert (await run("file.write", {"path": "notes/a.txt", "content": "!", "append": True})).ok
    assert (await run("file.read", {"path": "notes/a.txt"})).data["text"] == "hello!"
    listing = await run("file.list", {"path": "notes"})
    assert [i["name"] for i in listing.data["items"]] == ["a.txt"]
    assert (await run("file.move", {"src": "notes/a.txt", "dst": "notes/b.txt"})).ok
    d = await run("file.delete", {"path": "notes/b.txt"})
    assert d.ok and Path(d.data["trashed_to"]).read_text() == "hello!"                    # recoverable
    assert not (cfg.files_dir / "notes" / "b.txt").exists()


async def test_files_outside_roots_and_symlinks_are_refused(env, cfg, tmp_path):
    reg, core, run = env
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")
    with pytest.raises(PermissionError):
        await run("file.read", {"path": str(secret)})
    with pytest.raises(PermissionError):
        await run("file.read", {"path": "../../secret.txt"})
    (cfg.files_dir / "link").symlink_to(secret)
    with pytest.raises(PermissionError):
        await run("file.read", {"path": "link"})                                          # symlink escape
    with pytest.raises(PermissionError):
        await run("file.read", {"path": "/etc/passwd"})


async def test_cannot_delete_authorized_root(env, cfg):
    reg, core, run = env
    r = await run("file.delete", {"path": str(cfg.files_dir)})
    assert not r.ok and cfg.files_dir.exists()


async def test_binary_files_refused(env, cfg):
    reg, core, run = env
    (cfg.files_dir / "b.bin").write_bytes(b"\x00\x01\x02")
    assert not (await run("file.read", {"path": "b.bin"})).ok


# ---------- shell + processes
@pytest.mark.skipif(sys.platform.startswith("win"), reason="posix shell test")
async def test_shell_runs_and_reports(env):
    reg, core, run = env
    r = await run("shell.run", {"command": "echo hi && echo err 1>&2; exit 3"})
    assert not r.ok and r.data["rc"] == 3 and "hi" in r.data["stdout"] and "err" in r.data["stderr"]
    ok = await run("shell.run", {"command": "echo fine"})
    assert ok.ok and ok.data["first_line"] == "fine"


@pytest.mark.skipif(sys.platform.startswith("win"), reason="posix shell test")
async def test_shell_timeout_kills_child(env):
    reg, core, run = env
    r = await run("shell.run", {"command": "sleep 30", "timeout": 1})
    assert not r.ok and "timed out" in r.summary
    assert core.procs.running() == 0


@pytest.mark.skipif(sys.platform.startswith("win"), reason="posix")
async def test_kill_all_stops_running_commands(env):
    reg, core, run = env
    t = asyncio.create_task(run("shell.run", {"command": "sleep 30; echo done", "timeout": 60}))
    await asyncio.sleep(0.5)
    assert core.procs.running() == 1
    core.procs.kill_all()                                                                   # what the e-stop calls
    r = await asyncio.wait_for(t, 5)
    assert r.data.get("rc") != 0


# ---------- monitor / system actions
async def test_system_status_and_diagnose(env):
    reg, core, run = env
    s = await run("system.status", {})
    d = s.data
    assert 0 <= d["cpu"]["percent"] <= 100 and d["ram"]["total"] > 0 and d["disks"]
    assert "net" in d and "up_bps" in d["net"]
    assert d["temps"] is not None or d["temps_note"]                                        # honest when unavailable
    dg = await run("system.diagnose", {})
    assert dg.ok and dg.data["findings"]


def test_diagnose_rules():
    snap = {"cpu": {"percent": 97}, "ram": {"percent": 95}, "swap": {"percent": 70},
            "disks": [{"mount": "C:", "percent": 97}], "temps": [{"label": "cpu", "current": 93}],
            "net": {"errors": 5, "drops": 0}, "battery": {"percent": 5, "plugged": False},
            "top": [{"name": "miner.exe"}]}
    f = Monitor.diagnose(snap)
    areas = {(x["area"], x["severity"]) for x in f}
    assert {("cpu", "critical"), ("memory", "critical"), ("storage", "critical"), ("temperature", "critical"),
            ("network", "info"), ("power", "warn")} <= areas
    assert any("miner.exe" in x["suggestion"] for x in f)
    ok = Monitor.diagnose({"cpu": {"percent": 5}, "ram": {"percent": 30}, "swap": {"percent": 0}, "disks": [],
                           "temps": None, "net": {"errors": 0, "drops": 0}, "battery": None, "top": []})
    assert ok[0]["severity"] == "info"


async def test_app_open_close_alias_flow(env, cfg):
    reg, core, run = env
    r = await run("app.open", {"target": "definitely-not-installed-app"})
    assert not r.ok and "isn't installed" in r.summary
    r = await run("app.close", {"name": "definitely-not-running"})
    assert not r.ok


@pytest.mark.skipif(sys.platform.startswith("win"), reason="posix")
async def test_open_then_close_real_process(env, cfg, tmp_path):
    reg, core, run = env
    exe = tmp_path / "jarvis-test-app"
    exe.write_text("#!/bin/sh\nsleep 60\n"); exe.chmod(0o755)
    cfg.app_aliases["testapp"] = str(exe)
    r = await run("app.open", {"target": "testapp"})
    assert r.ok
    await asyncio.sleep(0.5)
    c = await run("app.close", {"name": "jarvis-test-app", "force": True})
    assert c.ok
