import json
import tempfile
import unittest
from pathlib import Path

from micclaude.app import VoiceAssistant
from micclaude.claude_client import ClaudeReply
from micclaude.config import Config
from micclaude.transcribe import NullTranscriber


class FakeClaude:
    def __init__(self, text="an answer", is_error=False):
        self.prompts = []
        self.session_id = None
        self._text = text
        self._is_error = is_error

    def resolve_binary(self):
        return "claude"

    def ask(self, prompt):
        self.prompts.append(prompt)
        return ClaudeReply(text=self._text, session_id="s", is_error=self._is_error)


class FakeSpeaker:
    def __init__(self, available=True):
        self.available = available
        self.spoken = []

    def say(self, text):
        self.spoken.append(text)

    def stop(self):
        pass


def build(config=None, **kwargs):
    config = config or Config()
    claude = kwargs.pop("claude", None) or FakeClaude()
    speaker = kwargs.pop("speaker", None) or FakeSpeaker()
    lines: list[str] = []
    assistant = VoiceAssistant(
        config,
        transcriber=NullTranscriber(),
        claude=claude,
        speaker=speaker,
        output=lines.append,
        **kwargs,
    )
    return assistant, lines


class PipelineTests(unittest.TestCase):
    def test_untriggered_speech_is_only_transcribed(self):
        assistant, lines = build()
        self.assertIsNone(assistant.handle_text("the deploy finished"))
        self.assertEqual(assistant.claude.prompts, [])
        self.assertIn("the deploy finished", "\n".join(lines))

    def test_direct_question_reaches_claude_and_is_spoken(self):
        assistant, lines = build()
        reply = assistant.handle_text("hey claude, what is the capital of France?")
        self.assertEqual(reply.text, "an answer")
        self.assertEqual(len(assistant.claude.prompts), 1)
        self.assertIn("what is the capital of France?", assistant.claude.prompts[0])
        self.assertEqual(assistant.speaker.spoken, ["an answer"])

    def test_bare_wake_word_then_question(self):
        assistant, _ = build()
        self.assertIsNone(assistant.handle_text("claude"))
        assistant.handle_text("run the unit tests")
        self.assertIn("run the unit tests", assistant.claude.prompts[0])

    def test_armed_state_is_cleared_by_cancel(self):
        assistant, lines = build()
        assistant.handle_text("claude")
        assistant.handle_text("never mind")
        self.assertEqual(assistant.claude.prompts, [])
        self.assertIn("cancelled", "\n".join(lines))

    def test_armed_state_does_not_persist(self):
        assistant, _ = build()
        assistant.handle_text("claude")
        assistant.handle_text("what is this")
        assistant.handle_text("just talking to myself now")
        self.assertEqual(len(assistant.claude.prompts), 1)

    def test_recent_speech_is_sent_as_context(self):
        assistant, _ = build()
        assistant.handle_text("the migration failed at step three")
        assistant.handle_text("claude, what did I just say?")
        prompt = assistant.claude.prompts[0]
        self.assertIn("the migration failed at step three", prompt)
        self.assertTrue(prompt.rstrip().endswith("what did I just say?"))

    def test_context_can_be_disabled(self):
        config = Config()
        config.claude.include_context_lines = 0
        assistant, _ = build(config)
        assistant.handle_text("some earlier remark")
        assistant.handle_text("claude, hello")
        self.assertEqual(assistant.claude.prompts[0], "hello")

    def test_context_excludes_the_question_itself(self):
        assistant, _ = build()
        assistant.handle_text("claude, first question")
        self.assertNotIn("first question\n", assistant.claude.prompts[0].split("asked:")[0])

    def test_errors_are_reported_and_not_spoken(self):
        assistant, lines = build(claude=FakeClaude(text="boom", is_error=True))
        assistant.handle_text("claude, do a thing")
        self.assertIn("Claude error", "\n".join(lines))
        self.assertEqual(assistant.speaker.spoken, [])

    def test_dry_run_does_not_call_claude(self):
        assistant, lines = build(dry_run=True)
        assistant.handle_text("claude, do a thing")
        self.assertEqual(assistant.claude.prompts, [])
        self.assertIn("dry run", "\n".join(lines))

    def test_blank_input_is_ignored(self):
        assistant, lines = build()
        self.assertIsNone(assistant.handle_text("   "))
        self.assertEqual(lines, [])

    def test_quiet_mode_hides_untriggered_speech(self):
        config = Config()
        config.print_transcript = False
        assistant, lines = build(config)
        assistant.handle_text("background chatter")
        self.assertEqual(lines, [])
        self.assertEqual(len(assistant.transcript), 1)

    def test_run_text_mode_processes_each_line(self):
        assistant, _ = build()
        assistant.run_text_mode(["hello there", "claude, hi"])
        self.assertEqual(len(assistant.claude.prompts), 1)


class TranscriptFileTests(unittest.TestCase):
    def test_lines_are_appended_as_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "logs" / "transcript.jsonl"
            config = Config(transcript_file=str(path))
            assistant, _ = build(config)
            assistant.handle_text("first line")
            assistant.handle_text("second line")
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([row["text"] for row in rows], ["first line", "second line"])
            self.assertIsInstance(rows[0]["time"], float)


if __name__ == "__main__":
    unittest.main()
