from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Step:
    action: str
    params: dict = field(default_factory=dict)
    priority: int = 3


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    reply: str = ""                    # what to say when there is nothing to execute (or a preface)
    source: str = "rules"              # rules | codex | none
    meta: str | None = None            # status | cancel | estop | help | None
    meta_args: dict = field(default_factory=dict)
    note: str = ""                     # diagnostics for the UI (e.g. dropped invalid steps)
    needs_confirmation: bool = False   # spoken read-back + yes/no before queuing (used for LLM plans via Alexa)
