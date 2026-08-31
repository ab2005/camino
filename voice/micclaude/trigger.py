"""Deciding when the speaker is actually addressing Claude.

The microphone hears everything, but Claude should only answer when explicitly
asked. A request is recognized when a wake word appears near the start of an
utterance:

    "hey claude, what does this stack trace mean"   -> ask, prompt is the rest
    "claude"                                        -> armed, next utterance is the prompt
    "so I told claude about it yesterday"           -> ignored (wake word too late)

Speech-to-text mangles names, so the match is fuzzy by default: "cloud",
"clod" and "claud" all count as "claude".
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

from .config import TriggerConfig

_PUNCT = re.compile(r"[^\w\s']", re.UNICODE)
_SPACE = re.compile(r"\s+")
_LEADING_FILLER = ("please", "um", "uh", "so", "well", "hey", "okay", "ok")


class TriggerKind(str, Enum):
    NONE = "none"
    """Not addressed to Claude; transcribe and move on."""

    ASK = "ask"
    """A complete request: send ``prompt`` to Claude."""

    ARM = "arm"
    """Wake word with nothing after it: the next utterance is the prompt."""

    CANCEL = "cancel"
    """Drop whatever is pending."""


@dataclass(frozen=True)
class TriggerResult:
    kind: TriggerKind
    prompt: str = ""
    matched_word: str = ""

    def __bool__(self) -> bool:  # pragma: no cover - convenience only
        return self.kind is not TriggerKind.NONE


def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _SPACE.sub(" ", _PUNCT.sub(" ", stripped.lower())).strip()


def levenshtein(a: str, b: str, *, max_distance: int | None = None) -> int:
    """Edit distance, with early exit once ``max_distance`` is exceeded."""
    if a == b:
        return 0
    if max_distance is not None and abs(len(a) - len(b)) > max_distance:
        return max_distance + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (ca != cb),
                )
            )
        if max_distance is not None and min(current) > max_distance:
            return max_distance + 1
        previous = current
    return previous[-1]


class TriggerMatcher:
    """Classifies utterances against the configured wake words."""

    def __init__(self, config: TriggerConfig | None = None) -> None:
        self.config = config or TriggerConfig()
        self._wake = [normalize(w) for w in self.config.wake_words if w.strip()]
        if not self._wake:
            raise ValueError("at least one wake word is required")
        self._aliases = [normalize(w) for w in self.config.aliases if w.strip()]
        self._prefixes = {normalize(p) for p in self.config.prefixes}
        self._cancels = [normalize(p) for p in self.config.cancel_phrases if p.strip()]

    def is_cancel(self, text: str) -> bool:
        normalized = normalize(text)
        return any(normalized == phrase or normalized.startswith(phrase) for phrase in self._cancels)

    def match(self, text: str) -> TriggerResult:
        """Classify a single utterance."""
        if self.is_cancel(text):
            return TriggerResult(TriggerKind.CANCEL)

        words = normalize(text).split()
        if not words:
            return TriggerResult(TriggerKind.NONE)

        window = min(len(words), max(1, self.config.scan_window_words))
        for index in range(window):
            matched = self._wake_hit(words[index])
            if matched is None:
                continue
            if self.config.require_prefix and not self._has_prefix(words, index):
                continue
            if index > 0 and not self._is_addressing(words, index):
                continue
            prompt = self._clean_prompt(_original_tail(text, words, index))
            if len(prompt) < self.config.min_prompt_chars:
                return TriggerResult(TriggerKind.ARM, matched_word=matched)
            return TriggerResult(TriggerKind.ASK, prompt=prompt, matched_word=matched)
        return TriggerResult(TriggerKind.NONE)

    def _wake_hit(self, word: str) -> str | None:
        """Return the wake word ``word`` stands for, or ``None``.

        Configured aliases must match exactly. Only the canonical wake words are
        widened by edit distance, so "cloud" (a listed alias) triggers while the
        merely similar "loud" does not.
        """
        for wake in self._wake:
            if word == wake:
                return wake
        if word in self._aliases:
            return self._wake[0]
        if self.config.fuzzy:
            budget = self.config.max_wake_distance
            for wake in self._wake:
                if len(wake) < 4:
                    continue
                if levenshtein(word, wake, max_distance=budget) <= budget:
                    return wake
        return None

    def _has_prefix(self, words: list[str], index: int) -> bool:
        return index > 0 and words[index - 1] in self._prefixes

    def _is_addressing(self, words: list[str], index: int) -> bool:
        """A late wake word only counts if everything before it is a greeting.

        This keeps "I asked claude about it" from being treated as a request
        while still allowing "hey there claude".
        """
        return all(word in self._prefixes or word in ("there", "yo") for word in words[:index])

    def _clean_prompt(self, tail: str) -> str:
        cleaned = tail.strip().lstrip(",.:;!?- ").strip()
        while True:
            lowered = cleaned.lower()
            for filler in _LEADING_FILLER:
                if lowered.startswith(filler + " "):
                    cleaned = cleaned[len(filler) + 1 :].lstrip(",.:;!?- ").strip()
                    break
            else:
                return cleaned


def _original_tail(text: str, words: list[str], index: int) -> str:
    """Return the part of the *original* text following word ``index``.

    Normalization is only used for matching; the prompt keeps the original
    casing and punctuation so Claude sees what the transcriber produced.
    """
    remaining = len(words) - index - 1
    if remaining <= 0:
        return ""
    tokens = re.findall(r"\S+", text)
    if len(tokens) >= remaining:
        return " ".join(tokens[len(tokens) - remaining :])
    return " ".join(words[index + 1 :])
