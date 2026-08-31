"""Configuration objects and loading for micclaude.

Config comes from three layers, later ones winning:

1. dataclass defaults below
2. a TOML file (``--config``, or ``./micclaude.toml`` / ``~/.micclaude.toml``)
3. command line flags
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any


@dataclass
class AudioConfig:
    """Microphone capture and utterance segmentation."""

    device: int | str | None = None
    """Input device index or (sub)name. ``None`` uses the system default."""

    sample_rate: int = 16000
    frame_ms: int = 30
    """Frame size fed to the voice activity detector. webrtcvad allows 10/20/30."""

    vad_aggressiveness: int = 2
    """0-3, higher filters out more non-speech. Only used with webrtcvad."""

    energy_threshold: float = 0.015
    """RMS (0..1) speech threshold for the fallback detector when webrtcvad is absent."""

    start_frames: int = 3
    """Consecutive speech frames needed to open an utterance."""

    silence_ms: int = 700
    """Trailing silence that closes an utterance."""

    preroll_ms: int = 300
    """Audio kept from before the trigger so the first syllable is not clipped."""

    min_utterance_ms: int = 350
    """Shorter segments are discarded as coughs/clicks."""

    max_utterance_ms: int = 30000
    """Hard cap; a long monologue is cut here and transcribed."""


@dataclass
class TranscribeConfig:
    """Speech to text backend."""

    backend: str = "faster-whisper"
    """``faster-whisper`` (local, default), ``openai`` (HTTP API), or ``null`` (tests)."""

    model: str = "base.en"
    device: str = "auto"
    compute_type: str = "int8"
    language: str | None = "en"
    beam_size: int = 1
    initial_prompt: str | None = None
    """Biasing text; naming the wake word here helps Whisper spell it right."""

    api_base: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"
    api_model: str = "whisper-1"
    api_timeout: float = 60.0


@dataclass
class TriggerConfig:
    """What counts as "explicitly asking" Claude."""

    wake_words: list[str] = field(default_factory=lambda: ["claude"])

    aliases: list[str] = field(default_factory=lambda: ["cloud", "claud", "clawed", "clod"])
    """Extra spellings that count as the wake word: speech-to-text rarely gets
    a name right the first time. Fuzzy matching widens each of these further."""

    prefixes: list[str] = field(
        default_factory=lambda: ["hey", "ok", "okay", "hi", "hello", "yo", "hé", "oi"]
    )
    require_prefix: bool = False
    """When true only "hey claude ..." triggers, not a bare "claude ..."."""

    fuzzy: bool = True
    max_wake_distance: int = 1
    """Levenshtein budget for a fuzzy wake-word hit."""

    scan_window_words: int = 4
    """The wake word must appear within the first N words of an utterance."""

    cancel_phrases: list[str] = field(
        default_factory=lambda: ["never mind", "nevermind", "cancel that", "forget it"]
    )
    """Spoken while armed or mid-answer, these drop the pending request."""

    min_prompt_chars: int = 2


@dataclass
class ClaudeConfig:
    """How to shell out to the Claude Code CLI."""

    binary: str = "claude"
    working_dir: str | None = None
    """Directory Claude runs in; defaults to the process cwd."""

    model: str | None = None
    permission_mode: str | None = None
    """e.g. ``acceptEdits``. Left unset, Claude's own default applies."""

    allowed_tools: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    extra_args: list[str] = field(default_factory=list)
    timeout: float = 180.0

    continue_session: bool = True
    """Resume the same Claude session across questions so follow-ups have context."""

    append_system_prompt: str = (
        "You are answering over a live voice link. The user's words reached you through "
        "speech-to-text, so expect homophones and missing punctuation, and ask for a "
        "repeat when a request is genuinely ambiguous. Reply in at most a few sentences "
        "of plain spoken prose: no markdown, no bullet lists, no code blocks unless the "
        "user explicitly asks to hear code."
    )

    include_context_lines: int = 6
    """Recent transcript lines sent along as context. 0 sends only the question."""


@dataclass
class SpeechConfig:
    """Speaking the reply back."""

    enabled: bool = True
    command: list[str] | None = None
    """Explicit TTS argv, ``{text}`` substituted. Auto-detected when unset."""

    rate: int | None = None
    voice: str | None = None
    max_chars: int = 700
    """Longer replies are truncated before being spoken (still printed in full)."""


@dataclass
class Config:
    audio: AudioConfig = field(default_factory=AudioConfig)
    transcribe: TranscribeConfig = field(default_factory=TranscribeConfig)
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    claude: ClaudeConfig = field(default_factory=ClaudeConfig)
    speech: SpeechConfig = field(default_factory=SpeechConfig)

    transcript_file: str | None = None
    """Append every recognized utterance here as JSON lines."""

    print_transcript: bool = True
    suppress_capture_while_busy: bool = True
    """Ignore the mic while Claude is thinking or speaking, so it never hears itself."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_CONFIG_NAMES = ("micclaude.toml", ".micclaude.toml")


class ConfigError(ValueError):
    """Raised for unknown keys or wrong value types in a config file."""


def find_config_file(explicit: str | None = None) -> Path | None:
    """Locate the config file: explicit path, then cwd, then home."""
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise ConfigError(f"config file not found: {path}")
        return path
    for directory in (Path.cwd(), Path.home()):
        for name in DEFAULT_CONFIG_NAMES:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """Build a :class:`Config`, overlaying ``path`` (if any) onto the defaults."""
    config = Config()
    if path is None:
        return config
    with open(path, "rb") as handle:
        data = tomllib.load(handle)
    _apply(config, data, path=str(path))
    return config


def _apply(target: Any, data: dict[str, Any], *, path: str, prefix: str = "") -> None:
    known = {f.name: f for f in fields(target)}
    for key, value in data.items():
        if key not in known:
            location = f"{prefix}{key}"
            raise ConfigError(f"{path}: unknown setting '{location}'")
        current = getattr(target, key)
        if is_dataclass(current) and not isinstance(current, type):
            if not isinstance(value, dict):
                raise ConfigError(f"{path}: '{prefix}{key}' must be a table")
            _apply(current, value, path=path, prefix=f"{prefix}{key}.")
            continue
        setattr(target, key, _coerce(known[key], value, path, f"{prefix}{key}"))


def _coerce(field_def: Any, value: Any, path: str, location: str) -> Any:
    """Light validation: lists stay lists, numbers stay numbers."""
    annotation = str(field_def.type)
    if "list[str]" in annotation:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{path}: '{location}' must be a list of strings")
        return list(value)
    if annotation.startswith("bool") and not isinstance(value, bool):
        raise ConfigError(f"{path}: '{location}' must be true or false")
    if annotation.startswith("int") and not isinstance(value, bool) and isinstance(value, float):
        raise ConfigError(f"{path}: '{location}' must be an integer")
    if annotation.startswith("float") and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value
