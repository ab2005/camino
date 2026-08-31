"""Speech-to-text backends.

``faster-whisper`` is the default: it runs entirely on the local machine, so
the audio never leaves it. An OpenAI-compatible HTTP backend is available for
people who would rather not run a model locally, and a ``null`` backend keeps
the rest of the pipeline testable without either.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
import uuid
from typing import Protocol

from .audio import Utterance
from .config import TranscribeConfig

log = logging.getLogger(__name__)


class TranscriptionError(RuntimeError):
    pass


class Transcriber(Protocol):
    name: str

    def transcribe(self, utterance: Utterance) -> str:
        """Return the recognized text, or "" when the audio held no speech."""


class NullTranscriber:
    """Returns nothing; used by ``--text`` mode and by the tests."""

    name = "null"

    def transcribe(self, utterance: Utterance) -> str:  # pragma: no cover - trivial
        return ""


class FasterWhisperTranscriber:
    """Local Whisper inference via CTranslate2."""

    name = "faster-whisper"

    def __init__(self, config: TranscribeConfig) -> None:
        self.config = config
        self._model = None

    def load(self) -> None:
        """Load the model up front so the first question is not slow."""
        if self._model is not None:
            return
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except Exception as exc:
            raise TranscriptionError(
                "faster-whisper is not installed. Run 'pip install faster-whisper', "
                "or set transcribe.backend to 'openai'."
            ) from exc
        device = self.config.device
        if device == "auto":
            device = "cuda" if _has_cuda() else "cpu"
        log.info("loading whisper model %s on %s", self.config.model, device)
        self._model = WhisperModel(
            self.config.model, device=device, compute_type=self.config.compute_type
        )

    def transcribe(self, utterance: Utterance) -> str:
        self.load()
        import numpy as np  # type: ignore

        audio = np.frombuffer(utterance.pcm, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _info = self._model.transcribe(  # type: ignore[union-attr]
            audio,
            language=self.config.language,
            beam_size=self.config.beam_size,
            initial_prompt=self.config.initial_prompt,
            vad_filter=False,
        )
        return " ".join(segment.text.strip() for segment in segments).strip()


class OpenAITranscriber:
    """Any OpenAI-compatible ``/audio/transcriptions`` endpoint."""

    name = "openai"

    def __init__(self, config: TranscribeConfig) -> None:
        self.config = config

    def _api_key(self) -> str:
        key = os.environ.get(self.config.api_key_env, "").strip()
        if not key:
            raise TranscriptionError(
                f"${self.config.api_key_env} is not set; needed by the 'openai' backend."
            )
        return key

    def transcribe(self, utterance: Utterance) -> str:
        body, content_type = _multipart(
            {"model": self.config.api_model, "response_format": "json"},
            filename="speech.wav",
            file_bytes=utterance.to_wav(),
        )
        request = urllib.request.Request(
            f"{self.config.api_base.rstrip('/')}/audio/transcriptions",
            data=body,
            headers={
                "Authorization": f"Bearer {self._api_key()}",
                "Content-Type": content_type,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.api_timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:  # pragma: no cover - network
            raise TranscriptionError(f"transcription API returned {exc.code}: {exc.reason}") from exc
        except urllib.error.URLError as exc:  # pragma: no cover - network
            raise TranscriptionError(f"transcription API unreachable: {exc.reason}") from exc
        return str(payload.get("text", "")).strip()


def _multipart(fields: dict[str, str], *, filename: str, file_bytes: bytes) -> tuple[bytes, str]:
    """Minimal multipart/form-data encoder (keeps requests out of the deps)."""
    boundary = f"----micclaude{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for key, value in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode()
        )
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        "Content-Type: audio/wav\r\n\r\n".encode()
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _has_cuda() -> bool:
    try:
        import ctranslate2  # type: ignore

        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def build_transcriber(config: TranscribeConfig) -> Transcriber:
    backend = config.backend.lower().replace("_", "-")
    if backend in ("faster-whisper", "whisper", "local"):
        return FasterWhisperTranscriber(config)
    if backend in ("openai", "api", "http"):
        return OpenAITranscriber(config)
    if backend in ("null", "none", "off"):
        return NullTranscriber()
    raise TranscriptionError(f"unknown transcription backend: {config.backend!r}")
