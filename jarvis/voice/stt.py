"""Local speech recognition. Two free offline engines; no cloud, no API key.

  * Vosk          — free-form dictation. Needs a model folder (vosk-model-small-en-us, ~40 MB) downloaded once.
  * PocketSphinx  — installs from pip with its model bundled. Recognises the wake phrase and a fixed list of
                    commands (a grammar built from JARVIS's own command phrases + your app names). It is not
                    a dictation engine: unknown phrases decode to nothing rather than to wrong words.

All audio is 16 kHz, 16-bit, mono, little-endian PCM.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Protocol


from ..config import Config

WAKE_PHRASE = "hey jarvis"
SAMPLE_RATE = 16000

# Pronunciations CMUdict lacks (ARPAbet).
EXTRA_PRON = {
    "jarvis": "JH AA R V AH S", "minecraft": "M AY N K R AE F T", "spotify": "S P AA T AH F AY",
    "pi-hole": "P AY HH OW L", "pihole": "P AY HH OW L", "kuma": "K UW M AH", "chrome": "K R OW M",
    "firefox": "F AY ER F AA K S", "notepad": "N OW T P AE D", "screenshot": "S K R IY N SH AA T",
    "powershell": "P AW ER SH EH L", "vscode": "V IY EH S K OW D", "discord": "D IH S K AO R D",
}

COMMAND_PHRASES = [
    "system status", "how is my computer", "diagnose my computer", "take a screenshot", "restart minecraft",
    "minecraft status", "server status", "how are the servers", "emergency stop", "what is the status", "any updates",
    "pi-hole status", "uptime kuma status", "list running programs", "help", "yes", "no", "cancel that",
]
APP_ACTIONS = ("open", "close")
DIGIT_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


class SttEngine(Protocol):
    name: str
    def detect_wake(self, pcm: bytes) -> bool: ...
    def transcribe(self, pcm: bytes) -> str: ...


def _load_dict_words(path: Path) -> set[str]:
    words = set()
    for line in path.read_text(encoding="utf8", errors="ignore").splitlines():
        w = line.split(" ", 1)[0]
        words.add(re.sub(r"\(\d+\)$", "", w))
    return words


class PocketSphinxEngine:
    name = "pocketsphinx"

    def __init__(self, cfg: Config, aliases: list[str] | None = None):
        from pocketsphinx import Decoder, get_model_path   # noqa: F401  (import error => engine unavailable)
        self._Decoder = Decoder
        model = Path(get_model_path()) / "en-us"
        src = model / "cmudict-en-us.dict"
        work = cfg.home / "voice"
        work.mkdir(parents=True, exist_ok=True)
        known = _load_dict_words(src) | set(EXTRA_PRON)
        merged = work / "jarvis.dict"
        merged.write_text(src.read_text(encoding="utf8", errors="ignore") + "\n" +
                          "\n".join(f"{w} {p}" for w, p in EXTRA_PRON.items()) + "\n", encoding="utf8")
        self.dict_path = str(merged)
        phrases = [p for p in COMMAND_PHRASES if all(w in known for w in p.split())]
        apps = [a for a in (aliases or []) if all(w in known for w in a.lower().split())]
        rules = [f"( {p} )" for p in phrases]
        if apps:
            rules.append("( ( open | close ) ( " + " | ".join(apps) + " ) )")
        digits = " | ".join(DIGIT_WORDS)
        rules.append(f"( ( status of task | cancel task ) ( {digits} ) )")
        rules.append(f"( confirm ( {digits} ) ( {digits} ) ( {digits} ) ( {digits} ) )")
        digit = "(?:" + "|".join(DIGIT_WORDS) + ")"
        alts = [re.escape(p) for p in phrases]
        if apps:
            alts.append(r"(?:open|close) (?:" + "|".join(re.escape(a) for a in apps) + ")")
        alts += [rf"(?:status of task|cancel task) {digit}", rf"confirm {digit} {digit} {digit} {digit}"]
        # A grammar decoder returns its best *partial* path for speech it doesn't know ("tell me a joke" -> "how").
        # Only complete phrases are accepted; everything else decodes to nothing.
        self._complete = re.compile("^(?:" + "|".join(alts) + ")$")
        self.grammar = "#JSGF V1.0;\ngrammar jarvis;\npublic <cmd> = " + " | ".join(rules) + " ;\n"
        (work / "commands.gram").write_text(self.grammar)
        (work / "wake.gram").write_text(f"#JSGF V1.0;\ngrammar wake;\npublic <w> = {WAKE_PHRASE} ;\n")
        # We always decode complete, VAD-segmented utterances, so "batch" cepstral-mean normalisation (computed over the
        # whole segment) is the right mode; the default "live" mode mis-decodes the first utterance after start-up.
        self._cmd = Decoder(loglevel="FATAL", jsgf=str(work / "commands.gram"), dict=self.dict_path, cmn="batch")
        self._wake = Decoder(loglevel="FATAL", jsgf=str(work / "wake.gram"), dict=self.dict_path, cmn="batch")
        self._calls: dict[int, int] = {}

    def _decode(self, dec, pcm: bytes) -> str:
        dec.start_utt()
        for i in range(0, len(pcm), 4096):
            dec.process_raw(pcm[i:i + 4096], False, False)
        dec.end_utt()
        h = dec.hyp()
        text = (h.hypstr if h else "").strip()
        if dec is self._wake:
            return text
        return text if self._complete.match(text) else ""

    def _settled(self, dec, pcm: bytes) -> str:
        """PocketSphinx's adaptive front-end needs a few utterances before results stabilise: on a fresh decoder
        the first utterances come out empty or as a wrong short word ("system status" -> "yes"). For the first few
        segments we therefore decode repeatedly and only accept a result the decoder gives twice. After that, one
        pass. (Measured with synthetic speech in tests/test_voice.py; Vosk does not have this quirk.)"""
        n = self._calls.get(id(dec), 0)
        self._calls[id(dec)] = n + 1
        if n >= 3:
            return self._decode(dec, pcm)
        seen: list[str] = []
        for _ in range(6):
            t = self._decode(dec, pcm)
            seen.append(t)
            if t and seen.count(t) >= 2:
                return t
        return ""

    def detect_wake(self, pcm: bytes) -> bool:
        return self._settled(self._wake, pcm) == WAKE_PHRASE

    def transcribe(self, pcm: bytes) -> str:
        text = self._settled(self._cmd, pcm)
        # spoken digits -> "confirm 4 8 1 9" style the rule parser understands
        return " ".join(str(DIGIT_WORDS.index(w)) if w in DIGIT_WORDS and text.startswith(("confirm", "status of task", "cancel task")) else w
                        for w in text.split())


class VoskEngine:
    name = "vosk"

    def __init__(self, model_path: str):
        import vosk
        vosk.SetLogLevel(-1)
        if not Path(model_path).is_dir():
            raise FileNotFoundError(f"Vosk model folder not found: {model_path}")
        self._vosk = vosk
        self.model = vosk.Model(model_path)

    def transcribe(self, pcm: bytes) -> str:
        rec = self._vosk.KaldiRecognizer(self.model, SAMPLE_RATE)
        rec.AcceptWaveform(pcm)
        return json.loads(rec.FinalResult()).get("text", "").strip()

    def detect_wake(self, pcm: bytes) -> bool:
        t = self.transcribe(pcm)
        return bool(re.search(r"\b(hey )?jarvis\b|\bjar vis\b|\bservice\b$", t)) and len(t.split()) <= 3


VOSK_MODEL_NAME = "vosk-model-small-en-us-0.15"
VOSK_MODEL_URL = f"https://alphacephei.com/vosk/models/{VOSK_MODEL_NAME}.zip"


def find_vosk_model(cfg: Config) -> str:
    """The configured Vosk model folder, else one that `jarvis voice-setup` downloaded into <home>/voice."""
    if cfg.vosk_model_path:
        return cfg.vosk_model_path
    found = sorted(p for p in (cfg.home / "voice").glob("vosk-model*") if (p / "am").is_dir() or (p / "conf").is_dir())
    return str(found[0]) if found else ""


def pick_engine(cfg: Config, aliases: list[str] | None = None) -> tuple[SttEngine | None, str]:
    """Choose an engine per config; returns (engine, human-readable status)."""
    want = cfg.stt_engine
    errors = []
    model = find_vosk_model(cfg)
    if want in ("auto", "vosk") and model:
        try:
            e = VoskEngine(model)
            return e, f"vosk ({Path(model).name})"
        except Exception as ex:
            errors.append(f"vosk: {ex}")
    if want in ("auto", "pocketsphinx"):
        try:
            return PocketSphinxEngine(cfg, aliases), "pocketsphinx (fixed command grammar; may mishear ordinary speech - run `jarvis voice-setup` for the better Vosk engine)"
        except Exception as ex:
            errors.append(f"pocketsphinx: {ex}")
    if want == "none":
        return None, "speech recognition disabled"
    return None, "no speech recognizer available: " + ("; ".join(errors) or "install pocketsphinx or vosk")
