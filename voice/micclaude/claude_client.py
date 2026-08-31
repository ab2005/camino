"""Thin wrapper around the Claude Code CLI in headless (``-p``) mode."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Sequence

from .config import ClaudeConfig

log = logging.getLogger(__name__)


class ClaudeNotFound(RuntimeError):
    """The ``claude`` executable is not on PATH."""


@dataclass
class ClaudeReply:
    text: str
    session_id: str | None = None
    is_error: bool = False
    duration_ms: int | None = None
    cost_usd: float | None = None
    raw: dict[str, Any] | None = field(default=None, repr=False)


class ClaudeClient:
    """Sends a prompt to Claude Code and returns its answer as text.

    Each question reuses the previous session id (``--resume``) so spoken
    follow-ups such as "and what about the other one?" keep their context.
    """

    def __init__(self, config: ClaudeConfig | None = None) -> None:
        self.config = config or ClaudeConfig()
        self.session_id: str | None = None

    # ------------------------------------------------------------------ setup

    def resolve_binary(self) -> str:
        path = shutil.which(self.config.binary)
        if path is None:
            raise ClaudeNotFound(
                f"could not find '{self.config.binary}' on PATH. "
                "Install Claude Code (https://claude.com/claude-code) or set claude.binary."
            )
        return path

    def build_argv(self, prompt: str) -> list[str]:
        cfg = self.config
        argv = [cfg.binary, "-p", prompt, "--output-format", "json"]
        if cfg.model:
            argv += ["--model", cfg.model]
        if cfg.permission_mode:
            argv += ["--permission-mode", cfg.permission_mode]
        if cfg.append_system_prompt:
            argv += ["--append-system-prompt", cfg.append_system_prompt]
        if cfg.allowed_tools:
            argv += ["--allowedTools", *cfg.allowed_tools]
        if cfg.disallowed_tools:
            argv += ["--disallowedTools", *cfg.disallowed_tools]
        if cfg.continue_session and self.session_id:
            argv += ["--resume", self.session_id]
        argv += list(cfg.extra_args)
        return argv

    # ------------------------------------------------------------------- call

    def ask(self, prompt: str) -> ClaudeReply:
        """Run one headless turn. Never raises for a failed turn; check ``is_error``."""
        self.resolve_binary()
        argv = self.build_argv(prompt)
        log.debug("running %s", " ".join(argv[:4] + ["..."]))
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=self.config.timeout,
                cwd=self.config.working_dir or os.getcwd(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ClaudeReply(
                text=f"Claude did not answer within {self.config.timeout:.0f} seconds.",
                is_error=True,
            )

        reply = parse_cli_output(completed.stdout)
        if reply is None:
            detail = (completed.stderr or completed.stdout or "").strip()
            if self.config.continue_session and self.session_id and _is_missing_session(detail):
                log.warning("session %s is gone; starting a fresh one", self.session_id)
                self.session_id = None
                return self.ask(prompt)
            return ClaudeReply(
                text=detail.splitlines()[-1] if detail else "Claude returned nothing.",
                is_error=True,
            )

        if reply.session_id and self.config.continue_session:
            self.session_id = reply.session_id
        if completed.returncode != 0 and not reply.is_error:
            reply.is_error = True
        return reply

    def reset(self) -> None:
        """Forget the conversation; the next question starts a new session."""
        self.session_id = None


def _is_missing_session(stderr: str) -> bool:
    lowered = stderr.lower()
    return "no conversation found" in lowered or ("session" in lowered and "not found" in lowered)


def parse_cli_output(stdout: str) -> ClaudeReply | None:
    """Parse ``claude -p --output-format json`` output.

    Accepts either a single result object or a list of stream events, and falls
    back to ``None`` when the output is not JSON at all.
    """
    stdout = (stdout or "").strip()
    if not stdout:
        return None
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        event = _last_json_line(stdout)
        if event is None:
            return None
        payload = event

    if isinstance(payload, list):
        results = [item for item in payload if isinstance(item, dict) and item.get("type") == "result"]
        if not results:
            return None
        payload = results[-1]
    if not isinstance(payload, dict):
        return None

    text = payload.get("result")
    if not isinstance(text, str):
        text = payload.get("error") or payload.get("message") or ""
        if not isinstance(text, str):
            text = json.dumps(text)
    is_error = bool(payload.get("is_error")) or payload.get("subtype") not in (None, "success")
    return ClaudeReply(
        text=text.strip(),
        session_id=payload.get("session_id"),
        is_error=is_error,
        duration_ms=payload.get("duration_ms"),
        cost_usd=payload.get("total_cost_usd"),
        raw=payload,
    )


def _last_json_line(stdout: str) -> dict[str, Any] | None:
    """Recover a result object from stream-json style output."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            return event
    return None


def format_prompt(question: str, context: Sequence[str] = ()) -> str:
    """Wrap a spoken question with recent transcript lines for context."""
    question = question.strip()
    if not context:
        return question
    lines = "\n".join(context)
    return (
        "You are listening to a live microphone transcript. Here are the most recent lines "
        "for context (they were not necessarily addressed to you):\n"
        f"{lines}\n\n"
        "The user has now addressed you directly and asked:\n"
        f"{question}"
    )
