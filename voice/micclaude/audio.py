"""Microphone capture and utterance segmentation.

Audio arrives as fixed-size PCM frames. :class:`Segmenter` groups them into
utterances -- a run of speech frames closed by a stretch of silence -- so the
transcriber only ever sees whole phrases. It is deliberately free of any audio
library so it can be unit tested with synthetic frames.
"""

from __future__ import annotations

import array
import io
import logging
import math
import queue
import wave
from collections import deque
from dataclasses import dataclass
from typing import Iterable, Iterator

from .config import AudioConfig

log = logging.getLogger(__name__)


@dataclass
class Utterance:
    """One detected phrase of 16-bit mono PCM."""

    pcm: bytes
    sample_rate: int

    @property
    def duration_ms(self) -> float:
        return len(self.pcm) / 2 / self.sample_rate * 1000

    def to_wav(self) -> bytes:
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(self.sample_rate)
            handle.writeframes(self.pcm)
        return buffer.getvalue()


def rms(frame: bytes) -> float:
    """Root-mean-square level of an int16 frame, normalized to 0..1."""
    if not frame:
        return 0.0
    samples = array.array("h")
    samples.frombytes(frame[: len(frame) - (len(frame) % 2)])
    if not samples:
        return 0.0
    total = sum(float(s) * s for s in samples)
    return math.sqrt(total / len(samples)) / 32768.0


class SpeechDetector:
    """Per-frame speech/not-speech decision.

    Uses webrtcvad when installed and falls back to an energy threshold, which
    is cruder but keeps the app usable with no compiled dependencies.
    """

    def __init__(self, config: AudioConfig) -> None:
        self.config = config
        self._vad = None
        try:
            import webrtcvad  # type: ignore

            self._vad = webrtcvad.Vad(config.vad_aggressiveness)
            log.debug("using webrtcvad (aggressiveness %s)", config.vad_aggressiveness)
        except Exception:  # pragma: no cover - depends on the environment
            log.info("webrtcvad not available; falling back to energy threshold")

    @property
    def backend(self) -> str:
        return "webrtcvad" if self._vad is not None else "energy"

    def is_speech(self, frame: bytes) -> bool:
        if self._vad is not None:
            try:
                return self._vad.is_speech(frame, self.config.sample_rate)
            except Exception:  # pragma: no cover - malformed frame size
                pass
        return rms(frame) >= self.config.energy_threshold


class Segmenter:
    """Turns a stream of frames into utterances."""

    def __init__(self, config: AudioConfig, detector: SpeechDetector | None = None) -> None:
        self.config = config
        self.detector = detector or SpeechDetector(config)
        self._preroll: deque[bytes] = deque(maxlen=max(1, config.preroll_ms // config.frame_ms))
        self._voiced: list[bytes] = []
        self._speech_run = 0
        self._silence_run = 0
        self._triggered = False

    @property
    def frame_bytes(self) -> int:
        return int(self.config.sample_rate * self.config.frame_ms / 1000) * 2

    @property
    def is_speaking(self) -> bool:
        return self._triggered

    def reset(self) -> None:
        self._preroll.clear()
        self._voiced.clear()
        self._speech_run = self._silence_run = 0
        self._triggered = False

    def push(self, frame: bytes) -> Utterance | None:
        """Feed one frame; returns an utterance when one just completed."""
        speech = self.detector.is_speech(frame)

        if not self._triggered:
            self._preroll.append(frame)
            self._speech_run = self._speech_run + 1 if speech else 0
            if self._speech_run >= self.config.start_frames:
                self._triggered = True
                self._voiced = list(self._preroll)
                self._preroll.clear()
                self._silence_run = 0
            return None

        self._voiced.append(frame)
        self._silence_run = 0 if speech else self._silence_run + 1

        silence_frames = max(1, self.config.silence_ms // self.config.frame_ms)
        max_frames = max(1, self.config.max_utterance_ms // self.config.frame_ms)
        if self._silence_run >= silence_frames or len(self._voiced) >= max_frames:
            return self._close()
        return None

    def flush(self) -> Utterance | None:
        """Close any in-progress utterance, e.g. when the stream ends."""
        return self._close() if self._triggered else None

    def _close(self) -> Utterance | None:
        pcm = b"".join(self._voiced)
        self.reset()
        utterance = Utterance(pcm=pcm, sample_rate=self.config.sample_rate)
        if utterance.duration_ms < self.config.min_utterance_ms:
            log.debug("dropping %.0fms fragment", utterance.duration_ms)
            return None
        return utterance

    def feed(self, frames: Iterable[bytes]) -> Iterator[Utterance]:
        """Convenience wrapper over :meth:`push` for offline sources."""
        for frame in frames:
            utterance = self.push(frame)
            if utterance is not None:
                yield utterance
        tail = self.flush()
        if tail is not None:
            yield tail


class MicrophoneSource:
    """Yields utterances from the default (or configured) input device.

    ``sounddevice`` delivers frames on its own thread; they are handed to the
    segmenter through a bounded queue so a slow transcriber drops audio instead
    of growing memory without limit.
    """

    def __init__(self, config: AudioConfig, max_queued_frames: int = 400) -> None:
        self.config = config
        self.segmenter = Segmenter(config)
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=max_queued_frames)
        self._stream = None
        self._muted = False
        self._overflows = 0

    # -------------------------------------------------------------- lifecycle

    def _import_sounddevice(self):
        try:
            import sounddevice  # type: ignore
        except Exception as exc:  # pragma: no cover - depends on the environment
            raise RuntimeError(
                "sounddevice is required for microphone capture. "
                "Install it with 'pip install sounddevice' (needs PortAudio)."
            ) from exc
        return sounddevice

    def start(self) -> None:
        sd = self._import_sounddevice()
        blocksize = int(self.config.sample_rate * self.config.frame_ms / 1000)

        def callback(indata, frames, time_info, status):  # pragma: no cover - audio thread
            if status:
                log.debug("audio status: %s", status)
            if self._muted:
                return
            try:
                self._queue.put_nowait(bytes(indata))
            except queue.Full:
                self._overflows += 1

        self._stream = sd.RawInputStream(
            samplerate=self.config.sample_rate,
            blocksize=blocksize,
            device=self.config.device,
            dtype="int16",
            channels=1,
            callback=callback,
        )
        self._stream.start()
        log.info(
            "listening on %s at %d Hz (%s VAD)",
            describe_device(self.config.device),
            self.config.sample_rate,
            self.segmenter.detector.backend,
        )

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self._queue.put(None)

    def set_muted(self, muted: bool) -> None:
        """Drop incoming audio, so the app never transcribes its own replies."""
        if muted and not self._muted:
            self.segmenter.reset()
        if not muted and self._muted:
            self.drain()
        self._muted = muted

    def drain(self) -> int:
        """Discard queued frames, e.g. audio captured while Claude was talking."""
        dropped = 0
        while True:
            try:
                if self._queue.get_nowait() is None:
                    self._queue.put(None)
                    break
                dropped += 1
            except queue.Empty:
                break
        return dropped

    # ------------------------------------------------------------------ read

    def utterances(self) -> Iterator[Utterance]:
        while True:
            frame = self._queue.get()
            if frame is None:
                break
            utterance = self.segmenter.push(frame)
            if utterance is not None:
                yield utterance


def describe_device(device: int | str | None) -> str:
    return "the default input device" if device is None else f"input device {device!r}"


def list_devices() -> str:
    """Human-readable table of input devices, for ``--list-devices``."""
    try:
        import sounddevice as sd  # type: ignore
    except Exception as exc:
        return f"sounddevice is not installed ({exc})."
    lines = ["index  channels  name"]
    for index, info in enumerate(sd.query_devices()):
        if info.get("max_input_channels", 0) < 1:
            continue
        lines.append(f"{index:>5}  {info['max_input_channels']:>8}  {info['name']}")
    return "\n".join(lines)
