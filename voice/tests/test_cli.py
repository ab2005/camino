import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from micclaude.cli import main


class MainTests(unittest.TestCase):
    def run_main(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            if stdin is not None:
                import sys

                original, sys.stdin = sys.stdin, io.StringIO(stdin)
                try:
                    code = main(list(argv))
                finally:
                    sys.stdin = original
            else:
                code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_print_config_emits_json(self):
        code, out, _ = self.run_main("--print-config")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["trigger"]["wake_words"], ["claude"])

    def test_bad_config_file_exits_two(self):
        code, _, err = self.run_main("--config", "/nonexistent/micclaude.toml")
        self.assertEqual(code, 2)
        self.assertIn("not found", err)

    def test_text_mode_dry_run(self):
        code, out, _ = self.run_main(
            "--text", "--dry-run", "--no-speech", stdin="hey claude, are you there?\n"
        )
        self.assertEqual(code, 0)
        self.assertIn("are you there?", out)
        self.assertIn("dry run", out)

    def test_text_mode_calls_the_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "claude"
            fake.write_text(
                '#!/bin/sh\necho \'{"type":"result","subtype":"success",'
                '"result":"hi from the stub","session_id":"s"}\'\n'
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            path = os.environ["PATH"]
            os.environ["PATH"] = f"{tmp}{os.pathsep}{path}"
            try:
                code, out, _ = self.run_main("--text", "--no-speech", stdin="claude, hello\n")
            finally:
                os.environ["PATH"] = path
        self.assertEqual(code, 0)
        self.assertIn("hi from the stub", out)

    def test_missing_claude_binary_exits_three(self):
        with tempfile.TemporaryDirectory() as empty:
            path = os.environ["PATH"]
            os.environ["PATH"] = empty
            try:
                code, _, err = self.run_main("--text", "--no-speech", stdin="claude, hello\n")
            finally:
                os.environ["PATH"] = path
        self.assertEqual(code, 3)
        self.assertIn("could not find", err)


if __name__ == "__main__":
    unittest.main()
