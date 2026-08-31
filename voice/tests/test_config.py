import tempfile
import unittest
from pathlib import Path

from micclaude.cli import apply_overrides, build_parser
from micclaude.config import Config, ConfigError, find_config_file, load_config


def write(tmp: str, body: str) -> Path:
    path = Path(tmp) / "micclaude.toml"
    path.write_text(body)
    return path


class LoadTests(unittest.TestCase):
    def test_defaults_without_a_file(self):
        config = load_config(None)
        self.assertEqual(config.audio.sample_rate, 16000)
        self.assertEqual(config.trigger.wake_words, ["claude"])

    def test_overlays_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write(
                tmp,
                """
                transcript_file = "notes.jsonl"

                [audio]
                device = 3
                silence_ms = 900

                [trigger]
                wake_words = ["computer", "jarvis"]

                [claude]
                timeout = 30
                """,
            )
            config = load_config(path)
        self.assertEqual(config.transcript_file, "notes.jsonl")
        self.assertEqual(config.audio.device, 3)
        self.assertEqual(config.audio.silence_ms, 900)
        self.assertEqual(config.trigger.wake_words, ["computer", "jarvis"])
        self.assertEqual(config.claude.timeout, 30.0)

    def test_unknown_key_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write(tmp, "[audio]\nsampel_rate = 8000\n")
            with self.assertRaises(ConfigError) as ctx:
                load_config(path)
        self.assertIn("audio.sampel_rate", str(ctx.exception))

    def test_wrong_type_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write(tmp, '[trigger]\nwake_words = "claude"\n')
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_table_expected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write(tmp, "audio = 3\n")
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_missing_explicit_file_is_an_error(self):
        with self.assertRaises(ConfigError):
            find_config_file("/nonexistent/micclaude.toml")

    def test_to_dict_is_json_friendly(self):
        data = Config().to_dict()
        self.assertEqual(data["trigger"]["wake_words"], ["claude"])


class OverrideTests(unittest.TestCase):
    def parse(self, *argv):
        return apply_overrides(Config(), build_parser().parse_args(list(argv)))

    def test_device_index_is_numeric(self):
        self.assertEqual(self.parse("--device", "2").audio.device, 2)

    def test_device_name_stays_a_string(self):
        self.assertEqual(self.parse("--device", "USB Mic").audio.device, "USB Mic")

    def test_wake_words_replace_the_default(self):
        config = self.parse("--wake", "computer", "--wake", "jarvis")
        self.assertEqual(config.trigger.wake_words, ["computer", "jarvis"])

    def test_no_context_and_fresh_session(self):
        config = self.parse("--no-context", "--fresh-session")
        self.assertEqual(config.claude.include_context_lines, 0)
        self.assertFalse(config.claude.continue_session)

    def test_language_auto_means_detect(self):
        self.assertIsNone(self.parse("--language", "auto").transcribe.language)

    def test_output_flags(self):
        config = self.parse("--no-speech", "--quiet", "--transcript", "t.jsonl")
        self.assertFalse(config.speech.enabled)
        self.assertFalse(config.print_transcript)
        self.assertEqual(config.transcript_file, "t.jsonl")

    def test_claude_passthrough(self):
        config = self.parse(
            "--claude-model", "claude-sonnet-5", "--permission-mode", "acceptEdits",
            "--claude-dir", "/srv/project",
        )
        self.assertEqual(config.claude.model, "claude-sonnet-5")
        self.assertEqual(config.claude.permission_mode, "acceptEdits")
        self.assertEqual(config.claude.working_dir, "/srv/project")

    def test_defaults_are_untouched_without_flags(self):
        config = self.parse()
        self.assertEqual(config, Config())


if __name__ == "__main__":
    unittest.main()
