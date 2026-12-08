from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..security import BLOCKED, DESTRUCTIVE, RISKS, SAFE, SENSITIVE


class ValidationError(ValueError):
    pass


@dataclass
class Param:
    type: str = "str"           # str | int | float | bool | list | dict
    required: bool = True
    default: Any = None
    max_len: int = 4000
    choices: tuple | None = None
    minimum: float | None = None
    maximum: float | None = None
    description: str = ""


@dataclass
class ActionResult:
    ok: bool
    summary: str
    data: dict = field(default_factory=dict)
    waiting: bool = False        # task stays "running" until an external party reports (Server Manager)
    detail: str = ""


@dataclass
class ActionSpec:
    name: str
    description: str
    handler: Callable[["Ctx", dict], Awaitable[ActionResult]]
    risk: str | Callable[[dict], str] = SENSITIVE
    params: dict[str, Param] = field(default_factory=dict)
    alexa: str = "never"                     # never | direct | approval
    resources: Callable[[dict], list[str]] = lambda p: []
    kind: str = "local"                      # local | remote | bridge
    timeout: int = 120

    def risk_for(self, params: dict) -> str:
        r = self.risk(params) if callable(self.risk) else self.risk
        assert r in RISKS, r
        return r

    def clean(self, params: dict | None) -> dict:
        params = dict(params or {})
        unknown = set(params) - set(self.params)
        if unknown:
            raise ValidationError(f"unknown parameter(s) for {self.name}: {', '.join(sorted(unknown))}")
        out: dict[str, Any] = {}
        for k, p in self.params.items():
            if k not in params or params[k] is None:
                if p.required and p.default is None:
                    raise ValidationError(f"{self.name}: '{k}' is required")
                if p.default is not None:
                    out[k] = p.default
                continue
            v = params[k]
            try:
                if p.type == "str":
                    if not isinstance(v, str):
                        v = str(v)
                    if len(v) > p.max_len:
                        raise ValidationError(f"'{k}' is too long")
                    if "\x00" in v:
                        raise ValidationError(f"'{k}' contains a null byte")
                elif p.type == "int":
                    if isinstance(v, bool):
                        raise ValueError
                    v = int(v)
                elif p.type == "float":
                    v = float(v)
                elif p.type == "bool":
                    if isinstance(v, str):
                        v = v.lower() in ("1", "true", "yes", "on")
                    v = bool(v)
                elif p.type == "list":
                    if not isinstance(v, list) or len(v) > 50:
                        raise ValueError
                    v = [str(x)[:200] for x in v]
                elif p.type == "dict":
                    if not isinstance(v, dict):
                        raise ValueError
            except (ValueError, TypeError):
                raise ValidationError(f"{self.name}: '{k}' must be {p.type}")
            if p.choices and v not in p.choices:
                raise ValidationError(f"{self.name}: '{k}' must be one of {', '.join(map(str, p.choices))}")
            if p.minimum is not None and v < p.minimum:
                raise ValidationError(f"{self.name}: '{k}' must be >= {p.minimum}")
            if p.maximum is not None and v > p.maximum:
                raise ValidationError(f"{self.name}: '{k}' must be <= {p.maximum}")
            out[k] = v
        return out

    def catalog(self) -> dict:
        return {"name": self.name, "description": self.description,
                "params": {k: {"type": p.type, "required": p.required and p.default is None,
                               **({"choices": list(p.choices)} if p.choices else {})}
                           for k, p in self.params.items()},
                "alexa": self.alexa}


class Registry:
    def __init__(self):
        self._actions: dict[str, ActionSpec] = {}

    def register(self, spec: ActionSpec) -> ActionSpec:
        assert spec.name not in self._actions, spec.name
        self._actions[spec.name] = spec
        return spec

    def get(self, name: str) -> ActionSpec:
        try:
            return self._actions[name]
        except KeyError:
            raise ValidationError(f"unknown action '{name}'")

    def __contains__(self, name: str) -> bool:
        return name in self._actions

    def names(self) -> list[str]:
        return sorted(self._actions)

    def catalog(self) -> list[dict]:
        return [self._actions[n].catalog() for n in self.names()]


@dataclass
class Ctx:
    core: Any
    task: dict
    principal: str

    @property
    def cfg(self):
        return self.core.cfg

    @property
    def procs(self):
        return self.core.procs
