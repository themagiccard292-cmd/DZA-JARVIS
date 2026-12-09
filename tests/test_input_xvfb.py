"""Real mouse/keyboard + screenshot against a virtual X display (skipped where xvfb is missing)."""
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("xvfb-run") or sys.platform.startswith("win"), reason="needs xvfb")

SCRIPT = textwrap.dedent('''
    import sys, types, asyncio, json
    from unittest.mock import MagicMock
    for m in ("tkinter", "tkinter.ttk", "tkinter.messagebox", "tkinter.font"):
        sys.modules.setdefault(m, MagicMock())
    sys.modules["tkinter"].TkVersion = 8.6   # pyautogui's optional MouseInfo dep, absent on this box
    from pathlib import Path
    from jarvis.config import Config
    from jarvis.actions import Registry, Ctx, local
    from jarvis.actions.procs import ProcessRegistry
    cfg = Config(home=Path(sys.argv[1])); cfg.ensure_dirs()
    reg = Registry(); local.register(reg, cfg)
    class C: pass
    core = C(); core.cfg = cfg; core.procs = ProcessRegistry()
    async def run(n, p):
        s = reg.get(n); return await s.handler(Ctx(core, {"id": "t"}, "desktop"), s.clean(p))
    async def main():
        out = {}
        out["shot"] = (await run("system.screenshot", {})).data
        mv = await run("input.move", {"x": 321, "y": 123})
        out["move"], out["move_msg"] = mv.ok, mv.summary
        pos = await run("input.position", {})
        out["pos"] = [pos.data["x"], pos.data["y"]] if pos.ok else pos.summary
        out["click"] = (await run("input.click", {"x": 50, "y": 60})).ok
        out["type"] = (await run("input.type", {"text": "hello"})).ok
        out["hotkey"] = (await run("input.hotkey", {"keys": ["ctrl", "a"]})).ok
        out["offscreen"] = (await run("input.move", {"x": 9000, "y": 5})).ok
        print("RESULT" + json.dumps(out))
    asyncio.run(main())
''')


def test_mouse_keyboard_screenshot_on_virtual_display(tmp_path):
    root = Path(__file__).resolve().parents[1]
    clean_env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE")}   # test the X11 path even on a Wayland desktop
    r = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x800x24", sys.executable, "-c", SCRIPT, str(tmp_path)], env=clean_env,
                       capture_output=True, text=True, timeout=60, cwd=root)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stdout + r.stderr
    import json
    out = json.loads(line[0][6:])
    assert Path(out["shot"]["path"]).stat().st_size > 1000
    assert out["move"], out["move_msg"]
    assert out["pos"] == [321, 123]
    assert out["click"] and out["type"] and out["hotkey"]
    assert out["offscreen"] is False                      # bounds check refuses off-screen coordinates
