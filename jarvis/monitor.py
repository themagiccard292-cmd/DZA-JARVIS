"""Live system statistics + rule-based diagnostics (psutil)."""
from __future__ import annotations

import platform
import shutil
import time
from dataclasses import dataclass, asdict

import psutil


@dataclass
class Finding:
    severity: str   # info | warn | critical
    area: str
    message: str
    suggestion: str = ""


READ_ONLY_FS = {"squashfs", "iso9660", "udf", "cdfs", "erofs"}


class Monitor:
    def __init__(self):
        self._last_net: tuple[float, int, int] | None = None
        psutil.cpu_percent(None)

    def snapshot(self, top: int = 5) -> dict:
        now = time.time()
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        net = psutil.net_io_counters()
        up = down = 0.0
        if net:
            if self._last_net and now > self._last_net[0]:
                dt = now - self._last_net[0]
                up = max(0.0, (net.bytes_sent - self._last_net[1]) / dt)
                down = max(0.0, (net.bytes_recv - self._last_net[2]) / dt)
            self._last_net = (now, net.bytes_sent, net.bytes_recv)
        disks = []
        seen = set()
        for p in psutil.disk_partitions(all=False):
            if p.mountpoint in seen or p.fstype in READ_ONLY_FS or "ro" in p.opts.split(","):
                continue            # squashfs/ISO/read-only images are always "100% full" and would raise false alarms
            seen.add(p.mountpoint)
            try:
                u = psutil.disk_usage(p.mountpoint)
            except (PermissionError, OSError):
                continue
            if u.total == 0:
                continue
            disks.append({"mount": p.mountpoint, "fstype": p.fstype, "total": u.total, "used": u.used,
                          "percent": u.percent})
        temps, temps_note = None, None
        if hasattr(psutil, "sensors_temperatures"):
            try:
                t = psutil.sensors_temperatures()
                flat = [{"label": f"{k}:{e.label or i}", "current": e.current} for k, v in t.items()
                        for i, e in enumerate(v)]
                temps = flat or None
                if not flat:
                    temps_note = "no temperature sensors exposed by this machine"
            except Exception as e:  # pragma: no cover
                temps_note = f"temperature read failed: {e}"
        else:
            temps_note = "temperatures are not available on this OS through the standard API"
        procs = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
            procs.append(p.info)
        procs.sort(key=lambda i: (i.get("cpu_percent") or 0) + (i.get("memory_percent") or 0), reverse=True)
        battery = None
        try:
            b = psutil.sensors_battery()
            if b:
                battery = {"percent": b.percent, "plugged": b.power_plugged}
        except Exception:
            pass
        try:
            load = list(psutil.getloadavg())
        except (AttributeError, OSError):
            load = None
        return {
            "ts": now, "host": platform.node(), "os": f"{platform.system()} {platform.release()}",
            "cpu": {"percent": psutil.cpu_percent(None), "cores": psutil.cpu_count(), "load": load},
            "ram": {"total": vm.total, "used": vm.used, "percent": vm.percent},
            "swap": {"percent": sw.percent},
            "disks": disks,
            "net": {"up_bps": up, "down_bps": down, "sent": net.bytes_sent if net else 0,
                    "recv": net.bytes_recv if net else 0,
                    "errors": (net.errin + net.errout) if net else 0, "drops": (net.dropin + net.dropout) if net else 0},
            "temps": temps, "temps_note": temps_note,
            "battery": battery, "uptime_s": now - psutil.boot_time(),
            "top": procs[:top],
        }

    @staticmethod
    def diagnose(s: dict) -> list[dict]:
        f: list[Finding] = []
        cpu, ram = s["cpu"]["percent"], s["ram"]["percent"]
        top = s.get("top") or []
        if cpu >= 90:
            who = top[0]["name"] if top else "unknown"
            f.append(Finding("critical", "cpu", f"CPU is at {cpu:.0f}%", f"Busiest process: {who}. Close it or check for runaway tasks."))
        elif cpu >= 70:
            f.append(Finding("warn", "cpu", f"CPU is elevated at {cpu:.0f}%", "Check the top processes."))
        if ram >= 92:
            f.append(Finding("critical", "memory", f"RAM is {ram:.0f}% full", "Close heavy applications or add memory."))
        elif ram >= 80:
            f.append(Finding("warn", "memory", f"RAM usage is high ({ram:.0f}%)"))
        if s["swap"]["percent"] >= 60:
            f.append(Finding("warn", "memory", f"Swap/pagefile is {s['swap']['percent']:.0f}% used", "The machine is likely thrashing."))
        for d in s["disks"]:
            if d["percent"] >= 95:
                f.append(Finding("critical", "storage", f"{d['mount']} is {d['percent']:.0f}% full", "Free space now: empty trash, clear caches, uninstall unused software."))
            elif d["percent"] >= 85:
                f.append(Finding("warn", "storage", f"{d['mount']} is {d['percent']:.0f}% full"))
        for t in s.get("temps") or []:
            if t["current"] >= 90:
                f.append(Finding("critical", "temperature", f"{t['label']} is {t['current']:.0f}°C", "Check fans, airflow and dust."))
            elif t["current"] >= 80:
                f.append(Finding("warn", "temperature", f"{t['label']} is {t['current']:.0f}°C"))
        if s["net"]["errors"] or s["net"]["drops"]:
            f.append(Finding("info", "network", f"{s['net']['errors']} errors / {s['net']['drops']} drops since boot",
                             "Occasional counts are normal; a rising number suggests a bad cable, driver or link."))
        b = s.get("battery")
        if b and not b["plugged"] and b["percent"] < 15:
            f.append(Finding("warn", "power", f"Battery at {b['percent']:.0f}% and not charging", "Plug in."))
        if not f:
            f.append(Finding("info", "overall", "No problems detected: CPU, memory, storage and network look healthy."))
        return [asdict(x) for x in f]

    @staticmethod
    def speak_summary(s: dict) -> str:
        parts = [f"CPU {s['cpu']['percent']:.0f} percent", f"memory {s['ram']['percent']:.0f} percent"]
        if s["disks"]:
            d = max(s["disks"], key=lambda d: d["percent"])
            parts.append(f"fullest disk {d['percent']:.0f} percent")
        if s.get("temps"):
            parts.append(f"hottest sensor {max(t['current'] for t in s['temps']):.0f} degrees")
        return ", ".join(parts)
