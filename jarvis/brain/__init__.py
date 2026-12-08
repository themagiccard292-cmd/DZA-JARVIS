from __future__ import annotations

from ..actions.registry import Registry
from ..config import Config
from . import rules
from .codex import BrainUnavailable, CodexBrain
from .plan import Plan, Step  # noqa: F401


class Brain:
    """Rules first (instant, offline); Codex CLI planning for everything else."""

    def __init__(self, cfg: Config, registry: Registry, codex: CodexBrain | None = None):
        self.cfg = cfg
        self.codex = codex or CodexBrain(cfg, registry)

    async def interpret(self, text: str, principal: str, history: list[dict] | None = None) -> Plan:
        plan = rules.parse(text)
        if plan is not None:
            return plan
        try:
            return await self.codex.plan(text, history or [], principal)
        except BrainUnavailable as e:
            return Plan(reply=("I didn't recognise that as one of my built-in commands, and my ChatGPT brain isn't available: "
                               f"{e}."), source="none", note=str(e))
