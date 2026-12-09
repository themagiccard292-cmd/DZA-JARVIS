"""Fast, offline command parser. Handles the common commands without any AI call."""
from __future__ import annotations

import re

from ..util import parse_num
from .plan import Plan, Step

_FILLER_PREFIX = re.compile(r"^(?:hey |ok |okay )?(?:jarvis[, ]+)?(?:please |kindly )?(?:can you |could you |would you |will you |i want you to |i need you to |i'd like you to )?(?:please )?", re.I)
_FILLER_SUFFIX = re.compile(r"[ ,]*(?:please|for me|now|thanks|thank you)$", re.I)
_NUM = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
        "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}


def normalize(text: str) -> str:
    t = text.strip().lower()
    t = t.replace("pi hole", "pi-hole").replace("pihole", "pi-hole").replace("uptime-kuma", "uptime kuma")
    t = re.sub(r"[?!.]+$", "", t)
    for _ in range(2):
        t = _FILLER_PREFIX.sub("", t).strip()
        t = _FILLER_SUFFIX.sub("", t).strip()
    return re.sub(r"\s+", " ", t)


def _num(s: str | None) -> int | None:
    if not s:
        return None
    s = s.strip()
    n = parse_num(s)
    return n if n is not None else _NUM.get(s)


def _strip_article(s: str) -> str:
    s = re.sub(r"^(?:the|my|an?)\s+", "", s.strip())
    s = re.sub(r"\s+(?:app|application|program)$", "", s)
    return s.strip()


def _one(action: str, **params) -> Plan:
    return Plan(steps=[Step(action, params)], source="rules")


def parse(text: str) -> Plan | None:
    t = normalize(text)
    if not t:
        return None

    # ---- meta
    m = re.match(r"^(?:confirm|authorize|authorise|approve)(?: code)?\s+((?:\d[\s,\-]*){4})$", t)
    if m:
        return Plan(meta="confirm", meta_args={"code": re.sub(r"\D", "", m.group(1))}, source="rules")
    if re.search(r"\b(emergency stop|stop everything|kill switch|abort everything|halt everything)\b", t):
        return Plan(meta="estop", source="rules")
    m = re.search(r"\b(?:cancel|abort)\s+(?:task|request)?\s*(?:number\s+)?(\w+)?$", t)
    if re.match(r"^(?:cancel|abort)\b", t):
        n = _num(m.group(1)) if m else None
        return Plan(meta="cancel", meta_args={"num": n}, source="rules")
    if re.search(r"\b(status|progress|update|result)\b.*\b(task|request)\b|\b(task|request)\b.*\b(status|progress|done|finished)\b", t) \
            or re.match(r"^(?:what(?:'s| is)|any) (?:the )?(?:status|updates?|news|pending|running|queued)\b", t) \
            or re.match(r"^(?:is it|did it|has it) (?:done|finished|work|worked|complete|completed)\b", t) \
            or re.match(r"^(?:what(?:'s| is)) (?:pending|queued|running)\b", t) \
            or t in ("status", "task status", "any updates", "how did it go"):
        n = None
        for w in re.findall(r"\b(\d+|" + "|".join(_NUM) + r")\b", t):
            n = _num(w)
            break
        if t == "status":
            return Plan(meta="status", meta_args={"num": None}, source="rules")
        return Plan(meta="status", meta_args={"num": n}, source="rules")
    if t in ("help", "what can you do", "what can i say"):
        return Plan(meta="help", source="rules")

    # ---- Server Manager (never executed locally)
    if re.search(r"\b(restart|reboot|reload|bounce)\b.*\b(minecraft|mc|paper|geyser)\b", t):
        return _one("server.minecraft.restart")
    if re.search(r"\b(start|boot up|turn on|bring up)\b.*\bminecraft\b", t):
        return _one("server.minecraft.start")
    if re.search(r"\b(stop|shut down|shutdown|turn off|take down)\b.*\bminecraft\b", t):
        return _one("server.minecraft.stop")
    if re.search(r"\bminecraft\b.*\b(status|up|online|running|down|players)\b|\b(is|how is|how's)\b.*\bminecraft\b|who(?:'s| is) on minecraft", t):
        return _one("server.minecraft.status")
    if "pi-hole" in t:
        return _one("server.pihole.status")
    if "uptime kuma" in t or re.search(r"\b(anything|any services?|what(?:'s| is)) down\b|monitoring status", t):
        return _one("server.uptimekuma.status")
    if re.search(r"\b(diagnose|troubleshoot|check)\b.*\b(servers?|infrastructure)\b.*\b(errors?|problems?|issues?)?|\bwhy is (?:the )?(?:server|minecraft)\b|\bserver (?:errors?|problems?)\b", t) and re.search(r"server|infrastructure", t) and re.search(r"diagnos|troubleshoot|why|error|problem", t):
        return _one("server.diagnose")
    if re.search(r"\b(servers?|infrastructure)\b.*\b(status|health)\b|how (?:are|is) (?:the )?servers?( doing)?|\b(status|health) of (?:the )?(?:servers?|infrastructure)\b", t):
        return _one("server.status")
    m = re.match(r"^(?:ask|tell) server manager (?:to )?(.+)$", t)
    if m:
        return _one("server.custom", request=m.group(1).strip())

    # ---- remote computers
    if re.search(r"^(?:list|show) (?:my |the )?(?:remote )?(?:computers|devices|machines)$", t):
        return _one("remote.list")
    m = re.match(r"^(?:check|status of|how is) (?:the )?(?:remote )?(?:computer|machine|device) ([a-z0-9_\-]+)(?: status)?$", t)
    if m:
        return _one("remote.status", device=m.group(1))
    m = re.match(r"^(?:on|run on) (?:computer|machine|device) ([a-z0-9_\-]+),? (?:run|execute) (.+)$", t)
    if m:
        return _one("remote.run", device=m.group(1), command=m.group(2))

    # ---- this computer
    if re.search(r"\b(screenshot|screen shot|capture (?:the )?screen)\b", t):
        return _one("system.screenshot")
    if re.search(r"\b(diagnose|troubleshoot)\b.*\b(computer|pc|system|machine|laptop)\b|\bwhy is (?:my|the) (?:computer|pc|laptop|system) (?:slow|lagging|freezing|hot)\b|"
                 r"\bwhat(?:'s| is) wrong with (?:my|the) (?:computer|pc|laptop|system)\b|^diagnose$|^troubleshoot$", t):
        return _one("system.diagnose")
    if re.search(r"\b(system|computer|pc) (?:status|stats|statistics|health|usage)\b|\bhow(?:'s| is) (?:my|the) (?:computer|pc|system|machine|laptop)\b|"
                 r"\b(cpu|processor|ram|memory|disk|storage|hard drive|network) (?:usage|load|space|speed|status|stats)\b|\bhow hot\b|\btemperatures?\b|^system status$", t):
        return _one("system.status")
    if re.match(r"^(?:list|show) (?:running )?(?:apps|programs|processes|applications)$", t):
        return _one("app.list")

    # ---- software
    m = re.match(r"^update (?:all|everything)(?: software| apps| programs)?$", t)
    if m:
        return _one("software.update_all")
    m = re.match(r"^install (.+)$", t)
    if m:
        return _one("software.install", package=_strip_article(m.group(1)).replace(" ", "-"))
    m = re.match(r"^update (.+)$", t)
    if m:
        return _one("software.update", package=_strip_article(m.group(1)).replace(" ", "-"))

    # ---- files / shell / input
    m = re.match(r"^(?:list|show) (?:the )?files(?: in (.+))?$", t)
    if m:
        return _one("file.list", **({"path": m.group(1)} if m.group(1) else {}))
    m = re.match(r"^(?:read|show|open) (?:the )?file (.+)$", t)
    if m:
        return _one("file.read", path=m.group(1))
    m = re.match(r"^(?:run|execute) (?:the )?(?:command|script)[: ]+(.+)$", text.strip(), re.I)
    if m:
        return _one("shell.run", command=m.group(1).strip())
    m = re.match(r"^(?:powershell|bash|terminal)[: ]+(.+)$", text.strip(), re.I)
    if m:
        return _one("shell.run", command=m.group(1).strip())
    m = re.match(r"^type (.+)$", text.strip(), re.I)
    if m:
        return _one("input.type", text=m.group(1))
    m = re.match(r"^press (.+)$", t)
    if m:
        keys = [k for k in re.split(r"\s*(?:\+|plus|and|then|\s)\s*", m.group(1)) if k]
        keys = [{"control": "ctrl", "windows": "win", "escape": "esc", "return": "enter"}.get(k, k) for k in keys]
        return _one("input.hotkey", keys=keys)
    m = re.match(r"^move (?:the )?mouse to (\d+)[ ,]+(?:and )?(\d+)$", t)
    if m:
        return _one("input.move", x=int(m.group(1)), y=int(m.group(2)))
    m = re.match(r"^click(?: at (\d+)[ ,]+(\d+))?$", t)
    if m:
        return _one("input.click", **({"x": int(m.group(1)), "y": int(m.group(2))} if m.group(1) else {}))

    # ---- apps (last: very generic)
    m = re.match(r"^force (?:close|quit|kill) (.+)$", t)
    if m:
        return _one("app.close", name=_strip_article(m.group(1)), force=True)
    m = re.match(r"^(?:close|quit|exit|shut|shut down) (.+)$", t)
    if m:
        return _one("app.close", name=_strip_article(m.group(1)))
    m = re.match(r"^(?:open|launch|start|run|load) (.+)$", t)
    if m:
        return _one("app.open", target=_strip_article(m.group(1)))
    return None
