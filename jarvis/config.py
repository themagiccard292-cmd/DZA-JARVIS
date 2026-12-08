from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def default_home() -> Path:
    env = os.environ.get("JARVIS_HOME")
    if env:
        return Path(env)
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "JARVIS"
    return Path.home() / ".jarvis"


@dataclass
class Config:
    home: Path = field(default_factory=default_home)
    profile: str = "dean"
    admin_host: str = "127.0.0.1"
    admin_port: int = 8765
    public_host: str = "127.0.0.1"
    public_port: int = 8766
    # --- file access ---
    allowed_roots: list[str] = field(default_factory=list)  # empty => only <home>/files
    # --- apps: alias -> executable (Windows exe name / Linux command) ---
    app_aliases: dict[str, str] = field(default_factory=dict)
    # --- Alexa ---
    alexa_skill_ids: list[str] = field(default_factory=list)
    alexa_user_ids: list[str] = field(default_factory=list)
    alexa_invocation: str = "jarvis"
    # --- brain ---
    codex_enabled: bool = True
    codex_command: str = "codex"
    codex_timeout: int = 120
    codex_extra_args: list[str] = field(default_factory=list)
    # --- bridge ---
    agent_online_seconds: int = 300      # heartbeat age that still counts as online
    bridge_request_ttl: int = 3600       # unclaimed request expires after this
    bridge_lease_seconds: int = 900      # claimed request must report within this
    public_tls_cert: str = ""            # optional: serve the public app over TLS directly (not needed behind a tunnel)
    public_tls_key: str = ""
    # --- security ---
    approval_ttl: int = 120
    otp_max_failures: int = 5
    otp_lockout_seconds: int = 300
    max_parallel_tasks: int = 4
    # --- voice ---
    stt_engine: str = "auto"             # auto | vosk | pocketsphinx | none
    vosk_model_path: str = ""
    tts_engine: str = "auto"
    wake_word_enabled: bool = False

    def __post_init__(self) -> None:
        self.home = Path(self.home)

    # paths
    @property
    def config_path(self) -> Path:
        return self.home / "config.json"

    @property
    def files_dir(self) -> Path:
        return self.home / "files"

    @property
    def screenshots_dir(self) -> Path:
        return self.home / "screenshots"

    @property
    def keys_dir(self) -> Path:
        return self.home / "keys"

    def effective_roots(self) -> list[Path]:
        roots = [Path(r) for r in self.allowed_roots] or [self.files_dir]
        return [r.expanduser().resolve() for r in roots]

    def ensure_dirs(self) -> None:
        for d in (self.home, self.files_dir, self.screenshots_dir, self.keys_dir, self.home / "codex-work"):
            d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.keys_dir, 0o700)
        except OSError:
            pass

    @classmethod
    def load(cls, home: str | Path | None = None) -> "Config":
        cfg = cls(home=Path(home)) if home else cls()
        p = cfg.config_path
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            names = {f.name for f in fields(cls)} - {"home"}
            for k, v in data.items():
                if k in names:
                    setattr(cfg, k, v)
        return cfg

    def save(self) -> None:
        self.ensure_dirs()
        data = asdict(self)
        data.pop("home")
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.config_path)
