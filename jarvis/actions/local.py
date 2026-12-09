"""Actions that run on the machine JARVIS lives on. Linux is the primary platform; the Windows code paths are untested."""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
from pathlib import Path

import psutil

from .. import linuxenv as L
from .. import platform_ops as P
from ..config import Config
from ..security import DESTRUCTIVE, SAFE, SENSITIVE
from .registry import ActionResult, ActionSpec, Ctx, Param, Registry

MAX_READ = 200_000


# ------------------------------------------------------------------ path safety
def resolve_in_roots(cfg: Config, raw: str) -> Path:
    roots = cfg.effective_roots()
    try:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = roots[0] / p
        resolved = p.resolve()                   # follows symlinks => no escape through links
    except (ValueError, RuntimeError, OSError):  # NUL bytes, "~nosuchuser", symlink loops
        raise PermissionError(f"'{raw[:80]}' is not a usable path") from None
    _refuse_own_data(cfg, resolved, raw)
    rn = os.path.normcase(str(resolved))
    for r in roots:
        root_n = os.path.normcase(str(r))
        if rn == root_n or rn.startswith(root_n.rstrip(os.sep) + os.sep):
            return resolved
    raise PermissionError(f"'{raw}' is outside the authorized folders ({', '.join(map(str, roots))})")


def _refuse_own_data(cfg: Config, resolved: Path, raw: str) -> None:
    """JARVIS's home holds the admin token, SSH keys and databases. An authorized folder that happens to contain it
    (say the whole home directory) must not turn file actions into a way to read or rewrite them."""
    home = cfg.home.expanduser().resolve()
    if resolved != home and home not in resolved.parents:
        return
    usable = [cfg.files_dir, cfg.screenshots_dir, home / "trash"]
    if any(resolved == u.resolve() or u.resolve() in resolved.parents for u in usable):
        return
    raise PermissionError(f"'{raw}' is JARVIS's own data folder; files there are off limits")


def _fail(msg: str, **data) -> ActionResult:
    return ActionResult(False, msg, data)


# ------------------------------------------------------------------ system
async def system_status(ctx: Ctx, p: dict) -> ActionResult:
    snap = await asyncio.to_thread(ctx.core.monitor.snapshot)
    return ActionResult(True, ctx.core.monitor.speak_summary(snap), snap)


async def system_diagnose(ctx: Ctx, p: dict) -> ActionResult:
    snap = await asyncio.to_thread(ctx.core.monitor.snapshot)
    findings = ctx.core.monitor.diagnose(snap)
    worst = {"critical": 2, "warn": 1, "info": 0}
    top = max(findings, key=lambda f: worst[f["severity"]])
    n = sum(1 for f in findings if f["severity"] != "info")
    summary = top["message"] if n <= 1 else f"{n} issues found. Most serious: {top['message']}"
    return ActionResult(True, summary, {"findings": findings, "snapshot": snap})


async def system_screenshot(ctx: Ctx, p: dict) -> ActionResult:
    ctx.cfg.screenshots_dir.mkdir(parents=True, exist_ok=True)
    path = ctx.cfg.screenshots_dir / time.strftime("shot-%Y%m%d-%H%M%S.png")
    kind = "windows" if P.IS_WINDOWS else L.session()["kind"]

    def grab_mss() -> bool:
        import mss
        from PIL import Image
        with mss.mss() as sct:
            mon = sct.monitors[0 if p.get("all_monitors") else 1]
            img = sct.grab(mon)
            Image.frombytes("RGB", img.size, img.bgra, "raw", "BGRX").save(path)
        return True

    errors: list[str] = []
    if kind in ("x11", "windows"):                      # mss is correct here; on Wayland it returns a black image
        try:
            await asyncio.to_thread(grab_mss)
            return ActionResult(True, "Screenshot saved.", {"path": str(path)})
        except Exception as e:
            errors.append(str(e))
    for argv in (L.screenshot_commands(kind, str(path)) if kind != "windows" else []):
        r = await ctx.procs.run(argv, timeout=20)
        if r.rc == 0 and path.exists() and path.stat().st_size > 0:
            return ActionResult(True, "Screenshot saved.", {"path": str(path), "tool": argv[0]})
        errors.append(f"{argv[0]}: {(r.err or r.out).strip()[:120] or 'no image produced'}")
    hint = L.screenshot_hint(kind) if kind != "windows" else ""
    return _fail(f"Screenshot failed. {hint} {'; '.join(errors)}".strip(), session=kind)


# ------------------------------------------------------------------ apps
def _alias_map(cfg: Config) -> dict[str, str]:
    return P.aliases(P.IS_WINDOWS, cfg.app_aliases)


async def app_open(ctx: Ctx, p: dict) -> ActionResult:
    target = p["target"].strip()
    exe = _alias_map(ctx.cfg).get(target.lower(), target)
    argv: list[str]
    if P.IS_WINDOWS or P.URL_RE.match(exe):
        argv, env = P.open_app(exe)
    else:
        found = P.resolve_app(exe)
        if found:
            argv, env = P.open_app(found)
        else:                                            # Flatpak / Snap / native apps that have a launcher but no command
            entry = L.find_desktop_entry(target) or L.find_desktop_entry(exe.split("|")[0])
            if entry and shutil.which("gtk-launch"):
                argv, env = ["gtk-launch", entry], {}
            else:
                return _fail(f"'{target}' isn't installed, or isn't on the PATH. "
                             "You can map a name to a launcher in Settings under app aliases.")
    try:
        subprocess.Popen(argv, env={**os.environ, **env}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        return _fail(f"Couldn't open {target}: {e}")
    return ActionResult(True, f"Opening {target}.", {"target": argv[0] if len(argv) == 1 else " ".join(argv)})


def _proc_names(pr: psutil.Process) -> set[str]:
    """Every name a program may go by: kernel name, executable file name, and argv[0] (a launcher may differ from all three)."""
    out = {(pr.info.get("name") or "").lower()}
    for getter in (pr.exe, lambda: (pr.cmdline() or [""])[0]):
        try:
            v = getter()
        except (psutil.Error, OSError):
            continue
        if v:
            out.add(Path(v).name.lower())
    return {n.removesuffix(".exe") for n in out if n}


def _protected_pids() -> set[int]:
    """Never close JARVIS itself or the programs it was started from, however the request is worded."""
    pids = {os.getpid()}
    try:
        pids |= {a.pid for a in psutil.Process().parents()}
    except psutil.Error:
        pass
    return pids


async def app_close(ctx: Ctx, p: dict) -> ActionResult:
    name = p["name"].strip()
    raw = _alias_map(ctx.cfg).get(name.lower(), name)
    exe = (P.resolve_app(raw) or raw.split("|")[0]) if not P.IS_WINDOWS else raw
    base = Path(exe).name
    argv = P.close_app(base, p.get("force", False))
    if argv:  # Windows
        r = await ctx.procs.run(argv, timeout=20)
        ok = r.rc == 0
        return ActionResult(ok, f"Closed {name}." if ok else f"Couldn't close {name}: {(r.err or r.out).strip()[:200]}")
    wants = {base.lower().removesuffix(".exe")} | {c.lower() for c in raw.split("|")} | {name.lower()}
    protected = _protected_pids()
    hit = []
    for pr in psutil.process_iter(["name", "pid"]):
        if pr.pid in protected:
            continue
        if _proc_names(pr) & wants or any(len(w) > 15 and (pr.info.get("name") or "").lower() == w[:15] for w in wants):
            hit.append(pr)
    if not hit:
        return _fail(f"{name} isn't running.")
    for pr in hit:
        try:
            pr.kill() if p.get("force") else pr.terminate()
        except psutil.Error:
            pass
    await asyncio.sleep(0.3)
    gone, alive = psutil.wait_procs(hit, timeout=3)
    if alive and p.get("force"):
        for pr in alive:
            try:
                pr.kill()
            except psutil.Error:
                pass
    if alive and not p.get("force"):
        return ActionResult(True, f"Asked {name} to close; it is still shutting down. Say force close {name} if it hangs.",
                            {"closed": len(gone), "still_running": len(alive)})
    return ActionResult(True, f"Closed {name}.", {"closed": len(hit)})


async def app_list(ctx: Ctx, p: dict) -> ActionResult:
    agg: dict[str, dict] = {}
    for pr in psutil.process_iter(["name", "memory_percent"]):
        n = pr.info["name"] or "?"
        a = agg.setdefault(n, {"name": n, "count": 0, "mem": 0.0})
        a["count"] += 1
        a["mem"] += pr.info["memory_percent"] or 0
    rows = sorted(agg.values(), key=lambda a: a["mem"], reverse=True)[:30]
    return ActionResult(True, f"{len(agg)} programs are running.", {"apps": rows})


# ------------------------------------------------------------------ input
def _pag():
    if not P.IS_WINDOWS:
        ok, why = L.input_support(L.session()["kind"])
        if not ok:
            raise RuntimeError(why)
    try:
        import pyautogui
    except (Exception, SystemExit) as e:   # pyautogui calls sys.exit() when tkinter is missing on Linux
        raise RuntimeError(f"mouse/keyboard control is unavailable here: {e}. "
                           "On Ubuntu install python3-tk (sudo apt install python3-tk).")
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.05
    return pyautogui


async def _input(fn):
    try:
        return await asyncio.to_thread(fn)
    except Exception as e:
        return _fail(str(e))


async def input_position(ctx: Ctx, p: dict) -> ActionResult:
    def f():
        g = _pag(); x, y = g.position(); w, h = g.size()
        return ActionResult(True, f"Mouse at {x}, {y} on a {w} by {h} screen.", {"x": x, "y": y, "width": w, "height": h})
    return await _input(f)


def _in_bounds(g, x, y):
    w, h = g.size()
    if not (0 <= x < w and 0 <= y < h):
        raise ValueError(f"({x},{y}) is off screen ({w}x{h})")


async def input_move(ctx: Ctx, p: dict) -> ActionResult:
    def f():
        g = _pag(); _in_bounds(g, p["x"], p["y"]); g.moveTo(p["x"], p["y"], duration=0.15)
        return ActionResult(True, f"Moved mouse to {p['x']}, {p['y']}.")
    return await _input(f)


async def input_click(ctx: Ctx, p: dict) -> ActionResult:
    def f():
        g = _pag()
        if "x" in p and "y" in p:
            _in_bounds(g, p["x"], p["y"]); g.moveTo(p["x"], p["y"], duration=0.1)
        g.click(button=p.get("button", "left"), clicks=p.get("clicks", 1))
        return ActionResult(True, "Clicked.")
    return await _input(f)


async def input_type(ctx: Ctx, p: dict) -> ActionResult:
    def f():
        g = _pag(); g.write(p["text"], interval=0.01)
        return ActionResult(True, f"Typed {len(p['text'])} characters.")
    return await _input(f)


async def input_hotkey(ctx: Ctx, p: dict) -> ActionResult:
    def f():
        g = _pag(); g.hotkey(*p["keys"])
        return ActionResult(True, "Pressed " + "+".join(p["keys"]) + ".")
    return await _input(f)


async def input_scroll(ctx: Ctx, p: dict) -> ActionResult:
    def f():
        g = _pag(); g.scroll(p["amount"])
        return ActionResult(True, "Scrolled.")
    return await _input(f)


# ------------------------------------------------------------------ files
async def file_list(ctx: Ctx, p: dict) -> ActionResult:
    d = resolve_in_roots(ctx.cfg, p.get("path", "."))
    if not d.is_dir():
        return _fail(f"{d} is not a folder.")
    items = []
    for e in sorted(d.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:200]:
        try:
            st = e.stat()
            items.append({"name": e.name, "dir": e.is_dir(), "size": st.st_size, "modified": st.st_mtime})
        except OSError:
            continue
    return ActionResult(True, f"{len(items)} items in {d.name or d}.", {"path": str(d), "items": items})


async def file_read(ctx: Ctx, p: dict) -> ActionResult:
    f = resolve_in_roots(ctx.cfg, p["path"])
    if not f.is_file():
        return _fail(f"{f} is not a file.")
    raw = f.read_bytes()[:MAX_READ + 1]
    if b"\x00" in raw[:4096]:
        return _fail("That looks like a binary file; I only read text.")
    text = raw[:MAX_READ].decode("utf-8", "replace")
    return ActionResult(True, f"Read {f.name}.", {"path": str(f), "text": text, "truncated": len(raw) > MAX_READ})


async def file_write(ctx: Ctx, p: dict) -> ActionResult:
    f = resolve_in_roots(ctx.cfg, p["path"])
    if f.exists() and not (p.get("append") or p.get("overwrite")):
        return _fail(f"{f.name} already exists. Ask me to overwrite or append.")
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "a" if p.get("append") else "w", encoding="utf-8") as fh:
        fh.write(p["content"])
    return ActionResult(True, f"Wrote {f.name}.", {"path": str(f)})


async def file_move(ctx: Ctx, p: dict) -> ActionResult:
    src, dst = resolve_in_roots(ctx.cfg, p["src"]), resolve_in_roots(ctx.cfg, p["dst"])
    if not src.exists():
        return _fail(f"{src.name} doesn't exist.")
    if dst.exists():
        return _fail(f"{dst.name} already exists.")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return ActionResult(True, f"Moved {src.name}.", {"src": str(src), "dst": str(dst)})


async def file_delete(ctx: Ctx, p: dict) -> ActionResult:
    """Recoverable: moves into <home>/trash instead of unlinking."""
    f = resolve_in_roots(ctx.cfg, p["path"])
    if not f.exists():
        return _fail(f"{f.name} doesn't exist.")
    if any(f == r for r in ctx.cfg.effective_roots()):
        return _fail("I won't delete an entire authorized folder.")
    trash = ctx.cfg.home / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    dest = trash / f"{int(time.time())}-{f.name}"
    n = 1
    while dest.exists() or dest.is_symlink():    # never overwrite something deleted earlier
        n += 1
        dest = trash / f"{int(time.time())}-{n}-{f.name}"
    shutil.move(str(f), str(dest))
    return ActionResult(True, f"Moved {f.name} to the JARVIS trash.", {"trashed_to": str(dest)})


# ------------------------------------------------------------------ shell + software
async def shell_run(ctx: Ctx, p: dict) -> ActionResult:
    try:
        argv = P.shell_argv(p.get("shell", ""), p["command"])
    except ValueError as e:
        return _fail(str(e))
    cwd = str(resolve_in_roots(ctx.cfg, p["cwd"])) if p.get("cwd") else str(ctx.cfg.files_dir)
    r = await ctx.procs.run(argv, timeout=p.get("timeout", 60), cwd=cwd)
    if r.killed:
        return _fail("Command was killed.")
    if r.timed_out:
        return _fail(f"Command timed out after {p.get('timeout', 60)} seconds.", stderr=r.err)
    ok = r.rc == 0
    first = (r.out.strip().splitlines() or [""])[0][:120]
    return ActionResult(ok, "Command finished." if ok else f"Command failed with exit code {r.rc}.",
                        {"rc": r.rc, "stdout": r.out, "stderr": r.err, "first_line": first})


async def _run_pkg(ctx: Ctx, cmds: list[list[str]], what: str) -> ActionResult:
    tail, rc = "", 0
    for argv in cmds:
        if not shutil.which(argv[0]):
            return _fail(f"{argv[0]} isn't available on this machine.")
        r = await ctx.procs.run(argv, timeout=1800)
        rc, tail = r.rc, (r.err or r.out).strip()[-300:]
        if rc != 0:
            break
    ok = rc == 0
    return ActionResult(ok, f"{what} finished." if ok else f"{what} failed: {tail}", {"rc": rc, "tail": tail})


async def _linux_pkg(ctx: Ctx, package: str | None, update: bool, what: str) -> ActionResult:
    mgr = L.pkg_manager()
    if mgr is None:
        return _fail(L.package_help(None, False, False))
    nopass = (await ctx.procs.run(["sudo", "-n", "true"], timeout=5)).rc == 0 if shutil.which("sudo") else False
    esc = L.escalation(nopass, L.session()["kind"] != "headless")
    if esc is None:
        return _fail(L.package_help(mgr, bool(shutil.which("sudo")), bool(shutil.which("pkexec"))))
    return await _run_pkg(ctx, [esc + c for c in L.pkg_argv(mgr, package, update=update)], what)


async def software_install(ctx: Ctx, p: dict) -> ActionResult:
    if P.IS_WINDOWS:
        return await _run_pkg(ctx, [P.install_argv(p["package"])], f"Installing {p['package']}")
    if not P.PKG_RE.match(p["package"]):
        return _fail("That isn't a valid package name.")
    return await _linux_pkg(ctx, p["package"], False, f"Installing {p['package']}")


async def software_update(ctx: Ctx, p: dict) -> ActionResult:
    if P.IS_WINDOWS:
        return await _run_pkg(ctx, [P.install_argv(p["package"], update=True)], f"Updating {p['package']}")
    if not P.PKG_RE.match(p["package"]):
        return _fail("That isn't a valid package name.")
    return await _linux_pkg(ctx, p["package"], True, f"Updating {p['package']}")


async def software_update_all(ctx: Ctx, p: dict) -> ActionResult:
    if P.IS_WINDOWS:
        return await _run_pkg(ctx, P.update_all_argv(), "Updating all software")
    return await _linux_pkg(ctx, None, True, "Updating all software")


# ------------------------------------------------------------------ registration
def register(reg: Registry, cfg: Config) -> None:
    S = Param
    aliases = lambda: _alias_map(cfg)  # noqa: E731 (re-read so config edits apply)

    def open_risk(p: dict) -> str:
        t = str(p.get("target", "")).strip()
        return SAFE if (t.lower() in aliases() or P.URL_RE.match(t)) else SENSITIVE

    def close_risk(p: dict) -> str:
        return SAFE if (str(p.get("name", "")).strip().lower() in aliases() and not p.get("force")) else SENSITIVE

    R = reg.register
    R(ActionSpec("system.status", "CPU, RAM, storage, temperature and network usage", system_status, SAFE, alexa="direct", timeout=20))
    R(ActionSpec("system.diagnose", "Diagnose slowness / resource problems on this computer", system_diagnose, SAFE, alexa="direct", timeout=30))
    R(ActionSpec("system.screenshot", "Take a screenshot (saved locally)", system_screenshot, SAFE,
                 {"all_monitors": S("bool", False, False)}, timeout=30))
    R(ActionSpec("app.open", "Open an application, known alias or URL", app_open, open_risk,
                 {"target": S("str", max_len=300)}, alexa="direct", timeout=20))
    R(ActionSpec("app.close", "Close an application (graceful unless force)", app_close, close_risk,
                 {"name": S("str", max_len=64), "force": S("bool", False, False)}, alexa="direct", timeout=30))
    R(ActionSpec("app.list", "List running programs", app_list, SAFE, timeout=20))
    R(ActionSpec("input.position", "Mouse position and screen size", input_position, SAFE))
    R(ActionSpec("input.move", "Move the mouse", input_move, SENSITIVE,
                 {"x": S("int", minimum=0, maximum=20000), "y": S("int", minimum=0, maximum=20000)}))
    R(ActionSpec("input.click", "Click the mouse", input_click, SENSITIVE,
                 {"x": S("int", False, minimum=0, maximum=20000), "y": S("int", False, minimum=0, maximum=20000),
                  "button": S("str", False, "left", choices=("left", "right", "middle")),
                  "clicks": S("int", False, 1, minimum=1, maximum=3)}))
    R(ActionSpec("input.type", "Type text with the keyboard", input_type, SENSITIVE, {"text": S("str", max_len=2000)}))
    R(ActionSpec("input.hotkey", "Press a key combination", input_hotkey, SENSITIVE, {"keys": S("list")}))
    R(ActionSpec("input.scroll", "Scroll the mouse wheel", input_scroll, SENSITIVE,
                 {"amount": S("int", minimum=-5000, maximum=5000)}))
    R(ActionSpec("file.list", "List a folder in an authorized location", file_list, SAFE,
                 {"path": S("str", False, ".", max_len=500)}))
    R(ActionSpec("file.read", "Read a text file in an authorized location", file_read, SAFE, {"path": S("str", max_len=500)}))
    R(ActionSpec("file.write", "Create or modify a text file", file_write,
                 lambda p: DESTRUCTIVE if p.get("overwrite") else SENSITIVE,
                 {"path": S("str", max_len=500), "content": S("str", max_len=200_000),
                  "append": S("bool", False, False), "overwrite": S("bool", False, False)}))
    R(ActionSpec("file.move", "Move or rename a file", file_move, SENSITIVE,
                 {"src": S("str", max_len=500), "dst": S("str", max_len=500)}))
    R(ActionSpec("file.delete", "Delete a file (moved to the JARVIS trash)", file_delete, DESTRUCTIVE,
                 {"path": S("str", max_len=500)}))
    R(ActionSpec("shell.run", "Run a shell command (bash on Linux, PowerShell or cmd on Windows)", shell_run,
                 lambda p: P.classify_shell(str(p.get("command", ""))),
                 {"command": S("str", max_len=4000), "shell": S("str", False, "", max_len=12),
                  "timeout": S("int", False, 60, minimum=1, maximum=600), "cwd": S("str", False, None, max_len=500)},
                 timeout=620))
    R(ActionSpec("software.install", "Install software (apt, dnf, pacman or zypper; winget on Windows)", software_install, SENSITIVE,
                 {"package": S("str", max_len=80)}, alexa="approval", resources=lambda p: ["software"], timeout=1850))
    R(ActionSpec("software.update", "Update one package", software_update, SENSITIVE,
                 {"package": S("str", max_len=80)}, alexa="approval", resources=lambda p: ["software"], timeout=1850))
    R(ActionSpec("software.update_all", "Update all software", software_update_all, SENSITIVE,
                 alexa="approval", resources=lambda p: ["software"], timeout=1850))
