"""Speaking replies out loud, using whatever the OS already provides."""

from __future__ import annotations

import logging
import platform
import shutil
import subprocess
import threading

from .config import SpeechConfig

log = logging.getLogger(__name__)


class Speaker:
    """Best-effort text to speech.

    Falls back to silence (printing only) when no engine is available, since a
    missing ``espeak`` should never stop the assistant from working.
    """

    def __init__(self, config: SpeechConfig | None = None) -> None:
        self.config = config or SpeechConfig()
        self._command = self.config.command or detect_command(self.config)
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return self.config.enabled and self._command is not None

    @property
    def engine(self) -> str:
        return self._command[0] if self._command else "none"

    def say(self, text: str) -> None:
        """Speak ``text``, blocking until done. Interrupts anything in flight."""
        if not self.available:
            return
        spoken = text.strip()
        if not spoken:
            return
        if len(spoken) > self.config.max_chars:
            spoken = spoken[: self.config.max_chars].rsplit(" ", 1)[0] + "..."
        argv = [part.replace("{text}", spoken) for part in self._command]  # type: ignore[union-attr]
        self.stop()
        try:
            with self._lock:
                self._process = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            self._process.wait()
        except Exception as exc:  # pragma: no cover - depends on the environment
            log.warning("text to speech failed (%s); continuing silently", exc)
        finally:
            with self._lock:
                self._process = None

    def stop(self) -> None:
        with self._lock:
            process, self._process = self._process, None
        if process is not None and process.poll() is None:
            process.terminate()


def detect_command(config: SpeechConfig) -> list[str] | None:
    """Pick a TTS command line for this platform, with ``{text}`` as the slot."""
    system = platform.system()
    if system == "Darwin" and shutil.which("say"):
        argv = ["say"]
        if config.voice:
            argv += ["-v", config.voice]
        if config.rate:
            argv += ["-r", str(config.rate)]
        return argv + ["{text}"]
    if system == "Windows":  # pragma: no cover - platform specific
        return [
            "powershell",
            "-NoProfile",
            "-Command",
            "Add-Type -AssemblyName System.Speech; "
            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{text}')",
        ]
    for binary in ("espeak-ng", "espeak"):
        if shutil.which(binary):
            argv = [binary]
            if config.voice:
                argv += ["-v", config.voice]
            if config.rate:
                argv += ["-s", str(config.rate)]
            return argv + ["{text}"]
    if shutil.which("spd-say"):
        argv = ["spd-say", "--wait"]
        if config.rate:
            argv += ["-r", str(config.rate)]
        return argv + ["{text}"]
    log.info("no text-to-speech engine found; replies will be printed only")
    return None
