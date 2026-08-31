"""The assistant loop: listen, transcribe, and answer when addressed."""

from __future__ import annotations

import json
import logging
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .audio import MicrophoneSource, Utterance
from .claude_client import ClaudeClient, ClaudeReply, format_prompt
from .config import Config
from .transcribe import Transcriber, TranscriptionError, build_transcriber
from .trigger import TriggerKind, TriggerMatcher
from .tts import Speaker

log = logging.getLogger(__name__)


@dataclass
class TranscriptEntry:
    timestamp: float
    text: str

    def format(self) -> str:
        clock = time.strftime("%H:%M:%S", time.localtime(self.timestamp))
        return f"[{clock}] {self.text}"


class VoiceAssistant:
    """Wires transcription, wake-word detection, Claude and speech together.

    Everything downstream of the microphone goes through :meth:`handle_text`,
    which is what ``--text`` mode and the tests drive directly.
    """

    def __init__(
        self,
        config: Config,
        *,
        transcriber: Transcriber | None = None,
        claude: ClaudeClient | None = None,
        speaker: Speaker | None = None,
        output: Callable[[str], None] | None = None,
        dry_run: bool = False,
    ) -> None:
        self.config = config
        self.transcriber = transcriber or build_transcriber(config.transcribe)
        self.claude = claude or ClaudeClient(config.claude)
        self.speaker = speaker or Speaker(config.speech)
        self.matcher = TriggerMatcher(config.trigger)
        self.output = output or (lambda line: print(line, flush=True))
        self.dry_run = dry_run

        self.transcript: deque[TranscriptEntry] = deque(maxlen=200)
        self._armed = False
        self._source: MicrophoneSource | None = None
        self._transcript_file = (
            Path(config.transcript_file).expanduser() if config.transcript_file else None
        )
        if self._transcript_file is not None:
            self._transcript_file.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- transcript

    def record(self, text: str) -> TranscriptEntry:
        entry = TranscriptEntry(timestamp=time.time(), text=text)
        self.transcript.append(entry)
        if self._transcript_file is not None:
            line = json.dumps({"time": entry.timestamp, "text": entry.text})
            with self._transcript_file.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        return entry

    def context_lines(self, exclude_last: int = 1) -> list[str]:
        count = self.config.claude.include_context_lines
        if count <= 0:
            return []
        entries = list(self.transcript)
        if exclude_last:
            entries = entries[:-exclude_last] or []
        return [entry.format() for entry in entries[-count:]]

    # ---------------------------------------------------------------- pipeline

    def handle_text(self, text: str) -> ClaudeReply | None:
        """Process one recognized utterance. Returns Claude's reply, if any."""
        text = (text or "").strip()
        if not text:
            return None
        self.record(text)
        if self.config.print_transcript:
            self.output(f"  · {text}")

        if self._armed:
            self._armed = False
            if self.matcher.is_cancel(text):
                self.output("  (cancelled)")
                return None
            return self.ask(text)

        result = self.matcher.match(text)
        if result.kind is TriggerKind.ASK:
            return self.ask(result.prompt)
        if result.kind is TriggerKind.ARM:
            self._armed = True
            self.output("  → listening, go ahead")
            return None
        if result.kind is TriggerKind.CANCEL:
            self.output("  (nothing pending)")
        return None

    def ask(self, question: str) -> ClaudeReply | None:
        """Send a question to Claude, then print and speak the answer."""
        question = question.strip()
        if not question:
            return None
        prompt = format_prompt(question, self.context_lines())
        self.output(f"\n▸ asking Claude: {question}")
        if self.dry_run:
            self.output("  (dry run: no request sent)\n")
            return None

        muted = self._mute(True)
        started = time.monotonic()
        try:
            reply = self.claude.ask(prompt)
        finally:
            if muted:
                self._mute(False)

        elapsed = time.monotonic() - started
        if reply.is_error:
            self.output(f"✗ Claude error after {elapsed:.1f}s: {reply.text}\n")
            return reply

        self.output(f"◂ {reply.text}\n")
        if self.speaker.available:
            self._mute(True)
            try:
                self.speaker.say(reply.text)
            finally:
                self._mute(False)
        return reply

    def _mute(self, muted: bool) -> bool:
        if self._source is None or not self.config.suppress_capture_while_busy:
            return False
        self._source.set_muted(muted)
        return True

    # ------------------------------------------------------------------- modes

    def run_text_mode(self, lines: Iterable[str]) -> None:
        """Read utterances from an iterable of strings instead of a microphone."""
        self.output(
            f"Text mode: type what you would say. Say '{self.config.trigger.wake_words[0]} ...' "
            "to address Claude. Ctrl-D to quit.\n"
        )
        for line in lines:
            self.handle_text(line)

    def run(self) -> int:
        """Listen on the microphone until interrupted."""
        self._warm_up()
        source = MicrophoneSource(self.config.audio)
        self._source = source
        source.start()
        wake = self.config.trigger.wake_words[0]
        self.output(f"Listening. Say '{wake}, <your question>' to ask. Ctrl-C to stop.\n")
        try:
            for utterance in source.utterances():
                self._handle_utterance(utterance)
        except KeyboardInterrupt:
            self.output("\nStopped.")
        finally:
            source.stop()
            self.speaker.stop()
            self._source = None
        return 0

    def _handle_utterance(self, utterance: Utterance) -> None:
        try:
            text = self.transcriber.transcribe(utterance)
        except TranscriptionError as exc:
            self.output(f"✗ transcription failed: {exc}")
            return
        except Exception as exc:  # pragma: no cover - backend specific
            log.exception("transcription crashed")
            self.output(f"✗ transcription crashed: {exc}")
            return
        if text:
            self.handle_text(text)

    def _warm_up(self) -> None:
        """Load the model and check for the CLI before the user starts talking."""
        loader = getattr(self.transcriber, "load", None)
        if callable(loader):
            loader()
        if not self.dry_run:
            self.claude.resolve_binary()


def read_lines(stream=None) -> Iterable[str]:
    """Yield stripped lines from stdin, stopping at EOF."""
    stream = stream or sys.stdin
    for line in stream:
        yield line.rstrip("\n")
