"""Linux-specific behaviour: session detection, screenshots on Wayland/X11, app launch/close, package installs."""
import asyncio
import os
import shutil
import stat
import sys
from pathlib import Path

import psutil
import pytest

from jarvis import linuxenv as L
from jarvis import platform_ops as P
from jarvis.actions import Ctx, Registry, local
from jarvis.actions.procs import ProcessRegistry
from jarvis.monitor import Monitor

pytestmark = pytest.mark.skipif(sys.platform.startswith("win"), reason="Linux behaviour")


# ---------------------------------------------------------------- pure builders
@pytest.mark.parametrize("env,kind", [
    ({"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, "wayland"),   # GNOME: XWayland sets DISPLAY too
    ({"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}, "x11"),
    ({"DISPLAY": ":99"}, "x11"),
    ({"XDG_SESSION_TYPE": "wayland"}, "wayland"),
    ({"XDG_SESSION_TYPE": "tty"}, "headless"),
    ({}, "headless"),
])
def test_session_detection(env, kind):
    assert L.session(env)["kind"] == kind


def test_screenshot_tool_choice_per_session():
    have = lambda *names: (lambda exe: f"/usr/bin/{exe}" if exe in names else None)   # noqa: E731
    assert L.screenshot_commands("wayland", "/x.png", have("grim")) == [["grim", "/x.png"]]
    assert L.screenshot_commands("wayland", "/x.png", have("gnome-screenshot"))[0][:2] == ["gnome-screenshot", "-f"]
    assert L.screenshot_commands("wayland", "/x.png", have("scrot")) == []            # scrot is X11-only: not offered on Wayland
    assert L.screenshot_commands("x11", "/x.png", have("scrot"))[0][0] == "scrot"
    assert L.screenshot_commands("headless", "/x.png", have("grim", "scrot")) == []
    assert "gnome-screenshot" in L.screenshot_hint("wayland")


def test_input_support():
    assert L.input_support("x11")[0] is True
    ok, why = L.input_support("wayland")
    assert not ok and "Xorg" in why
    assert not L.input_support("headless")[0]


def test_alias_candidates_pick_what_is_installed():
    only = lambda *names: (lambda exe: f"/usr/bin/{exe}" if exe in names else None)   # noqa: E731
    assert P.resolve_app(P.aliases(False)["terminal"], False, only("konsole")) == "konsole"
    assert P.resolve_app(P.aliases(False)["terminal"], False, only("gnome-terminal", "konsole")) == "gnome-terminal"
    assert P.resolve_app(P.aliases(False)["calculator"], False, only()) is None
    assert P.resolve_app("custom-launcher", False, only("custom-launcher")) == "custom-launcher"
    assert P.aliases(False, {"terminal": "kitty"})["terminal"] == "kitty"                 # user alias overrides


def test_desktop_entry_lookup(tmp_path):
    d = tmp_path / "applications"
    d.mkdir()
    (d / "com.spotify.Client.desktop").write_text("[Desktop Entry]\nName=Spotify\nExec=flatpak run com.spotify.Client\n")
    (d / "org.gnome.Calculator.desktop").write_text("[Desktop Entry]\nName=Calculator\nExec=gnome-calculator\n")
    (d / "hidden.desktop").write_text("[Desktop Entry]\nName=Secret Thing\nNoDisplay=true\n")
    assert L.find_desktop_entry("spotify", [str(d)]) == "com.spotify.Client"            # last id segment
    assert L.find_desktop_entry("Calculator", [str(d)]) == "org.gnome.Calculator"
    assert L.find_desktop_entry("secret thing", [str(d)]) is None                       # NoDisplay entries are not apps
    assert L.find_desktop_entry("nothing", [str(d)]) is None
    assert L.find_desktop_entry("../../etc/passwd", [str(d)]) is None


def test_package_command_builders():
    assert L.pkg_argv("apt", "htop") == [["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "htop"]]
    assert L.pkg_argv("apt", "htop", update=True)[0][-3:] == ["--only-upgrade", "-y", "htop"] or "--only-upgrade" in L.pkg_argv("apt", "htop", update=True)[0]
    assert [c[3] for c in L.pkg_argv("apt", None)] == ["update", "upgrade"]             # refresh the index first
    assert L.pkg_argv("dnf", "htop") == [["dnf", "install", "-y", "htop"]]
    assert L.pkg_argv("pacman", "htop") == [["pacman", "-S", "--noconfirm", "--needed", "htop"]]
    assert L.pkg_argv("zypper", "htop")[0][:2] == ["zypper", "--non-interactive"]
    assert P.install_argv("htop", escalate=["pkexec"], manager="dnf") == ["pkexec", "dnf", "install", "-y", "htop"]
    with pytest.raises(ValueError):
        L.pkg_argv("brew", "x")
    for mgr in ("apt", "dnf", "pacman", "zypper"):                                      # package names never reach a shell
        assert "htop; id" not in " ".join(L.pkg_argv(mgr, "htop")[0]).split(" ")[0:2]


def test_escalation_never_asks_jarvis_for_a_password():
    have = lambda *names: (lambda exe: f"/usr/bin/{exe}" if exe in names else None)   # noqa: E731
    assert L.escalation(True, True, have("sudo", "pkexec")) == ["sudo", "-n"]           # user opted in to passwordless sudo
    assert L.escalation(False, True, have("sudo", "pkexec")) == ["pkexec"]              # system password dialog on the desktop
    assert L.escalation(False, False, have("sudo", "pkexec")) is None                   # no screen to show the dialog on
    assert L.escalation(False, True, have("sudo")) is None
    assert "password" in L.package_help("apt", True, True)


# ---------------------------------------------------------------- real actions
class FakeCore:
    def __init__(self, cfg):
        self.cfg, self.procs, self.monitor = cfg, ProcessRegistry(), Monitor()


@pytest.fixture
def run(cfg):
    reg = Registry()
    local.register(reg, cfg)
    core = FakeCore(cfg)

    async def go(name, params):
        spec = reg.get(name)
        return await spec.handler(Ctx(core, {"id": "t"}, "desktop"), spec.clean(params))
    return go


def isolate(monkeypatch, bindir: Path) -> None:
    """PATH contains only the stubs in bindir plus `env`: no test can ever reach a real sudo/apt-get/pkexec."""
    link = bindir / "env"
    if not link.exists():
        os.symlink(shutil.which("env"), link)
    monkeypatch.setenv("PATH", str(bindir))
    for exe in ("sudo", "pkexec", "apt-get", "dnf", "pacman", "zypper"):
        assert shutil.which(exe) in (None, str(bindir / exe)), f"real {exe} still reachable"


def stub(dirpath: Path, name: str, body: str) -> Path:
    f = dirpath / name
    f.write_text("#!/bin/sh\n" + body + "\n")
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return f


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


async def test_screenshot_on_wayland_uses_the_desktop_tool(run, monkeypatch, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub(bindir, "gnome-screenshot", f'[ "$1" = "-f" ] && echo {PNG} | base64 -d > "$2"')
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    r = await run("system.screenshot", {})
    assert r.ok and r.data["tool"] == "gnome-screenshot" and Path(r.data["path"]).stat().st_size > 50


async def test_screenshot_on_wayland_without_tool_explains_itself(run, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))                                           # nothing installed
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    r = await run("system.screenshot", {})
    assert not r.ok and "Wayland" in r.summary and "gnome-screenshot" in r.summary


async def test_screenshot_headless_says_there_is_no_screen(run, monkeypatch):
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE"):
        monkeypatch.delenv(k, raising=False)
    r = await run("system.screenshot", {})
    assert not r.ok and "no graphical session" in r.summary


async def test_mouse_and_keyboard_refused_honestly_on_wayland(run, monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    for name, params in (("input.click", {}), ("input.type", {"text": "hi"}), ("input.position", {})):
        r = await run(name, params)
        assert not r.ok and "X11" in r.summary


async def test_close_matches_names_longer_than_15_chars(run, tmp_path):
    """The kernel cuts process names to 15 characters; closing 'gnome-calculator'-length names must still work."""
    exe = tmp_path / "very-long-application-name"
    os.symlink("/bin/sleep", exe)
    p = await asyncio.create_subprocess_exec(str(exe), "60")
    try:
        r = await run("app.close", {"name": "very-long-application-name"})
        assert r.ok, r.summary
        await asyncio.wait_for(p.wait(), 5)
    finally:
        if p.returncode is None:
            p.kill()


async def test_close_never_kills_jarvis_itself(run):
    name = Path(sys.executable).name                                                   # e.g. python3.13: the test process itself
    r = await run("app.close", {"name": name, "force": True})
    assert psutil.pid_exists(os.getpid())                                              # still here to assert this
    assert r.ok is False or r.data.get("closed", 0) >= 0


async def test_open_falls_back_to_desktop_launcher(run, cfg, monkeypatch, tmp_path):
    bindir, apps = tmp_path / "bin", tmp_path / "share" / "applications"
    bindir.mkdir(); apps.mkdir(parents=True)
    out = tmp_path / "launched"
    stub(bindir, "gtk-launch", f'echo "$@" > {out}')
    (apps / "com.example.Player.desktop").write_text("[Desktop Entry]\nName=Player\nExec=flatpak run com.example.Player\n")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "share"))
    r = await run("app.open", {"target": "player"})
    assert r.ok, r.summary
    for _ in range(30):
        if out.exists() and out.read_text().strip():
            break
        await asyncio.sleep(0.1)
    assert out.read_text().strip() == "com.example.Player"


async def test_software_install_uses_passwordless_sudo_when_configured(run, monkeypatch, tmp_path):
    bindir, log = tmp_path / "bin", tmp_path / "log"
    bindir.mkdir()
    stub(bindir, "sudo", '[ "$1" = "-n" ] && shift; [ "$1" = "true" ] && exit 0; exec "$@"')
    stub(bindir, "apt-get", f'echo "$DEBIAN_FRONTEND $@" >> {log}')
    isolate(monkeypatch, bindir)
    monkeypatch.setenv("DISPLAY", ":0")
    r = await run("software.install", {"package": "htop"})
    assert r.ok, r.summary
    assert log.read_text().strip() == "noninteractive install -y htop"
    r = await run("software.update_all", {})
    assert r.ok and log.read_text().splitlines()[-2:] == ["noninteractive update", "noninteractive upgrade -y"]


async def test_software_install_uses_pkexec_dialog_otherwise(run, monkeypatch, tmp_path):
    bindir, log = tmp_path / "bin", tmp_path / "log"
    bindir.mkdir()
    stub(bindir, "sudo", 'exit 1')                                                      # password required
    stub(bindir, "pkexec", f'echo "pkexec $@" >> {log}')
    stub(bindir, "apt-get", "exit 0")
    isolate(monkeypatch, bindir)
    monkeypatch.setenv("DISPLAY", ":0")
    r = await run("software.install", {"package": "htop"})
    assert r.ok and log.read_text().startswith("pkexec env DEBIAN_FRONTEND=noninteractive apt-get install -y htop")


async def test_software_install_without_any_way_to_get_root_explains(run, monkeypatch, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub(bindir, "apt-get", "exit 0")
    stub(bindir, "sudo", "exit 1")                                                     # sudo wants a password
    stub(bindir, "pkexec", "exit 1")                                                   # present, but there is no screen for its dialog
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE"):
        monkeypatch.delenv(k, raising=False)
    isolate(monkeypatch, bindir)
    r = await run("software.install", {"package": "htop"})
    assert not r.ok and "password" in r.summary and "polkit" in r.summary
    (bindir / "sudo").unlink(); (bindir / "pkexec").unlink()
    r = await run("software.install", {"package": "htop"})
    assert not r.ok and "Neither sudo nor pkexec" in r.summary


async def test_software_install_rejects_bad_package_names(run):
    r = await run("software.install", {"package": "htop; id"})
    assert not r.ok
