import json
import logging
import os
import stat
import tempfile
import unittest
from pathlib import Path

from micclaude.claude_client import (
    ClaudeClient,
    ClaudeNotFound,
    format_prompt,
    parse_cli_output,
)
from micclaude.config import ClaudeConfig


def write_fake_claude(directory: Path, body: str) -> Path:
    """Create a stub 'claude' executable that mimics --output-format json."""
    path = directory / "claude"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class ParseTests(unittest.TestCase):
    def test_single_result_object(self):
        reply = parse_cli_output(
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "result": " hello ",
                    "session_id": "abc",
                    "duration_ms": 1200,
                    "total_cost_usd": 0.004,
                }
            )
        )
        self.assertEqual(reply.text, "hello")
        self.assertEqual(reply.session_id, "abc")
        self.assertEqual(reply.duration_ms, 1200)
        self.assertFalse(reply.is_error)

    def test_list_of_events_uses_last_result(self):
        payload = [
            {"type": "system"},
            {"type": "result", "subtype": "success", "result": "first"},
            {"type": "result", "subtype": "success", "result": "second", "session_id": "s"},
        ]
        self.assertEqual(parse_cli_output(json.dumps(payload)).text, "second")

    def test_stream_json_lines(self):
        stdout = '{"type":"system"}\n{"type":"result","subtype":"success","result":"streamed"}\n'
        self.assertEqual(parse_cli_output(stdout).text, "streamed")

    def test_error_subtype_is_flagged(self):
        reply = parse_cli_output(
            json.dumps({"type": "result", "subtype": "error_during_execution", "result": "boom"})
        )
        self.assertTrue(reply.is_error)

    def test_non_json_returns_none(self):
        self.assertIsNone(parse_cli_output("command not found"))
        self.assertIsNone(parse_cli_output(""))


class ArgvTests(unittest.TestCase):
    def test_defaults(self):
        argv = ClaudeClient(ClaudeConfig(append_system_prompt="")).build_argv("hi")
        self.assertEqual(argv, ["claude", "-p", "hi", "--output-format", "json"])

    def test_options_are_passed_through(self):
        config = ClaudeConfig(
            append_system_prompt="",
            model="claude-sonnet-5",
            permission_mode="acceptEdits",
            allowed_tools=["Read", "Grep"],
            disallowed_tools=["Bash"],
            extra_args=["--add-dir", "/tmp"],
        )
        argv = ClaudeClient(config).build_argv("hi")
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-5")
        self.assertEqual(argv[argv.index("--allowedTools") + 1 : argv.index("--allowedTools") + 3], ["Read", "Grep"])
        self.assertEqual(argv[-2:], ["--add-dir", "/tmp"])

    def test_resume_only_after_a_session_exists(self):
        client = ClaudeClient(ClaudeConfig(append_system_prompt=""))
        self.assertNotIn("--resume", client.build_argv("hi"))
        client.session_id = "sess-1"
        self.assertEqual(client.build_argv("hi")[-2:], ["--resume", "sess-1"])

    def test_continue_session_disabled(self):
        client = ClaudeClient(ClaudeConfig(append_system_prompt="", continue_session=False))
        client.session_id = "sess-1"
        self.assertNotIn("--resume", client.build_argv("hi"))


class AskTests(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = Path(self.tmp.name)
        self._path = os.environ["PATH"]
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{self._path}"
        self.addCleanup(lambda: os.environ.__setitem__("PATH", self._path))

    def test_missing_binary(self):
        client = ClaudeClient(ClaudeConfig(binary="definitely-not-installed-xyz"))
        with self.assertRaises(ClaudeNotFound):
            client.ask("hi")

    def test_reply_and_session_capture(self):
        write_fake_claude(
            self.bin,
            'echo \'{"type":"result","subtype":"success","result":"forty two",'
            '"session_id":"sess-9"}\'\n',
        )
        client = ClaudeClient(ClaudeConfig())
        reply = client.ask("what is 6 times 7")
        self.assertEqual(reply.text, "forty two")
        self.assertEqual(client.session_id, "sess-9")

    def test_prompt_reaches_the_cli(self):
        write_fake_claude(
            self.bin,
            'printf \'{"type":"result","subtype":"success","result":"%s"}\' "$2"\n',
        )
        client = ClaudeClient(ClaudeConfig(append_system_prompt=""))
        self.assertEqual(client.ask("echo me").text, "echo me")

    def test_non_json_output_becomes_an_error(self):
        write_fake_claude(self.bin, 'echo "kaboom" >&2\nexit 1\n')
        reply = ClaudeClient(ClaudeConfig()).ask("hi")
        self.assertTrue(reply.is_error)
        self.assertIn("kaboom", reply.text)

    def test_timeout_is_reported_not_raised(self):
        write_fake_claude(self.bin, "sleep 5\n")
        reply = ClaudeClient(ClaudeConfig(timeout=0.3)).ask("hi")
        self.assertTrue(reply.is_error)
        self.assertIn("did not answer", reply.text)

    def test_stale_session_is_retried_fresh(self):
        write_fake_claude(
            self.bin,
            'case "$*" in\n'
            '  *--resume*) echo "No conversation found with session ID: gone" >&2; exit 1;;\n'
            '  *) echo \'{"type":"result","subtype":"success","result":"fresh","session_id":"s2"}\';;\n'
            "esac\n",
        )
        client = ClaudeClient(ClaudeConfig())
        client.session_id = "gone"
        reply = client.ask("hi")
        self.assertEqual(reply.text, "fresh")
        self.assertEqual(client.session_id, "s2")

    def test_reset_forgets_the_session(self):
        client = ClaudeClient(ClaudeConfig())
        client.session_id = "s"
        client.reset()
        self.assertIsNone(client.session_id)


class FormatPromptTests(unittest.TestCase):
    def test_without_context_is_verbatim(self):
        self.assertEqual(format_prompt("  what is this?  "), "what is this?")

    def test_with_context_includes_lines_and_question(self):
        prompt = format_prompt("summarize that", ["[10:00:00] a", "[10:00:05] b"])
        self.assertIn("[10:00:00] a", prompt)
        self.assertTrue(prompt.rstrip().endswith("summarize that"))


if __name__ == "__main__":
    unittest.main()
