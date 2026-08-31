"""Command line entry point: ``python -m micclaude``."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from . import __version__
from .app import VoiceAssistant, read_lines
from .audio import list_devices
from .claude_client import ClaudeNotFound
from .config import Config, ConfigError, find_config_file, load_config
from .transcribe import TranscriptionError, build_transcriber


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="micclaude",
        description=(
            "Transcribe your microphone continuously and hand what you say to Claude Code "
            "when you address it by name."
        ),
    )
    parser.add_argument("--version", action="version", version=f"micclaude {__version__}")
    parser.add_argument("-c", "--config", help="path to a TOML config file")
    parser.add_argument("--print-config", action="store_true", help="show the resolved config and exit")
    parser.add_argument("--list-devices", action="store_true", help="list input devices and exit")

    audio = parser.add_argument_group("audio")
    audio.add_argument("--device", help="input device index or name substring")
    audio.add_argument("--silence-ms", type=int, help="trailing silence that ends an utterance")
    audio.add_argument(
        "--energy-threshold", type=float, help="0..1 speech threshold when webrtcvad is absent"
    )

    stt = parser.add_argument_group("transcription")
    stt.add_argument("--backend", choices=["faster-whisper", "openai", "null"])
    stt.add_argument("--model", help="whisper model name, e.g. tiny.en, base.en, small.en, medium")
    stt.add_argument("--language", help="spoken language code, or 'auto'")

    trigger = parser.add_argument_group("trigger")
    trigger.add_argument(
        "--wake", action="append", metavar="WORD", help="wake word (repeatable); default: claude"
    )
    trigger.add_argument(
        "--require-prefix",
        action="store_true",
        help="only trigger on 'hey <wake> ...', never on a bare '<wake> ...'",
    )

    claude = parser.add_argument_group("claude")
    claude.add_argument("--claude-model", help="model passed through to Claude Code")
    claude.add_argument("--claude-dir", metavar="DIR", help="directory Claude Code runs in")
    claude.add_argument(
        "--permission-mode",
        choices=["acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"],
    )
    claude.add_argument(
        "--no-context",
        action="store_true",
        help="send only the question, without recent transcript lines",
    )
    claude.add_argument(
        "--fresh-session", action="store_true", help="do not carry context between questions"
    )

    output = parser.add_argument_group("output")
    output.add_argument("--no-speech", action="store_true", help="print replies without speaking them")
    output.add_argument("--transcript", metavar="PATH", help="append recognized speech as JSON lines")
    output.add_argument("--quiet", action="store_true", help="do not print non-triggering speech")
    output.add_argument(
        "--dry-run", action="store_true", help="show what would be asked without calling Claude"
    )
    output.add_argument(
        "--text",
        action="store_true",
        help="read typed lines from stdin instead of the microphone (handy for testing)",
    )
    output.add_argument("-v", "--verbose", action="count", default=0)
    return parser


def apply_overrides(config: Config, args: argparse.Namespace) -> Config:
    if args.device is not None:
        config.audio.device = int(args.device) if args.device.isdigit() else args.device
    if args.silence_ms is not None:
        config.audio.silence_ms = args.silence_ms
    if args.energy_threshold is not None:
        config.audio.energy_threshold = args.energy_threshold

    if args.backend:
        config.transcribe.backend = args.backend
    if args.model:
        config.transcribe.model = args.model
    if args.language:
        config.transcribe.language = None if args.language == "auto" else args.language

    if args.wake:
        config.trigger.wake_words = args.wake
    if args.require_prefix:
        config.trigger.require_prefix = True

    if args.claude_model:
        config.claude.model = args.claude_model
    if args.claude_dir:
        config.claude.working_dir = args.claude_dir
    if args.permission_mode:
        config.claude.permission_mode = args.permission_mode
    if args.no_context:
        config.claude.include_context_lines = 0
    if args.fresh_session:
        config.claude.continue_session = False

    if args.no_speech:
        config.speech.enabled = False
    if args.transcript:
        config.transcript_file = args.transcript
    if args.quiet:
        config.print_transcript = False
    return config


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=[logging.WARNING, logging.INFO, logging.DEBUG][min(args.verbose, 2)],
        format="%(levelname)s %(name)s: %(message)s",
    )

    if args.list_devices:
        print(list_devices())
        return 0

    try:
        config = apply_overrides(load_config(find_config_file(args.config)), args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.print_config:
        print(json.dumps(config.to_dict(), indent=2, default=str))
        return 0

    if args.text:
        config.transcribe.backend = "null"

    try:
        assistant = VoiceAssistant(
            config, transcriber=build_transcriber(config.transcribe), dry_run=args.dry_run
        )
        if args.text:
            assistant.run_text_mode(read_lines())
            return 0
        return assistant.run()
    except ClaudeNotFound as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except TranscriptionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # pragma: no cover - interactive
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
