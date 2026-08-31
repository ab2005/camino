import unittest

from micclaude.config import TriggerConfig
from micclaude.trigger import TriggerKind, TriggerMatcher, levenshtein, normalize


class NormalizeTests(unittest.TestCase):
    def test_strips_punctuation_case_and_accents(self):
        self.assertEqual(normalize("  Hey, Claudé!  What's up? "), "hey claude what's up")

    def test_empty(self):
        self.assertEqual(normalize("   ...  "), "")


class LevenshteinTests(unittest.TestCase):
    def test_distances(self):
        self.assertEqual(levenshtein("claude", "claude"), 0)
        self.assertEqual(levenshtein("claud", "claude"), 1)
        self.assertEqual(levenshtein("cloud", "claude"), 2)

    def test_early_exit_returns_over_budget(self):
        self.assertGreater(levenshtein("something", "claude", max_distance=1), 1)


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.matcher = TriggerMatcher()

    def test_wake_word_with_question_is_an_ask(self):
        result = self.matcher.match("Hey Claude, why is the build red?")
        self.assertIs(result.kind, TriggerKind.ASK)
        self.assertEqual(result.prompt, "why is the build red?")

    def test_prompt_keeps_original_casing(self):
        result = self.matcher.match("claude open the README file")
        self.assertEqual(result.prompt, "open the README file")

    def test_bare_wake_word_arms(self):
        self.assertIs(self.matcher.match("Claude?").kind, TriggerKind.ARM)

    def test_untriggered_speech_is_ignored(self):
        for text in ["the tests are failing", "I told my coworker about it yesterday", ""]:
            self.assertIs(self.matcher.match(text).kind, TriggerKind.NONE, text)

    def test_wake_word_late_in_sentence_is_ignored(self):
        result = self.matcher.match("so I asked claude about it and it worked")
        self.assertIs(result.kind, TriggerKind.NONE)

    def test_greeting_before_wake_word_still_counts(self):
        result = self.matcher.match("ok hey there claude what time is it")
        self.assertIs(result.kind, TriggerKind.ASK)
        self.assertEqual(result.prompt, "what time is it")

    def test_known_mishearings_trigger(self):
        for text in ["hey cloud what is this", "clawed what is this", "hey claud what is this"]:
            self.assertIs(self.matcher.match(text).kind, TriggerKind.ASK, text)

    def test_similar_words_do_not_trigger(self):
        for text in ["loud noises outside", "claudia sent the patch", "clouds today"]:
            self.assertIs(self.matcher.match(text).kind, TriggerKind.NONE, text)

    def test_cancel_phrases(self):
        self.assertIs(self.matcher.match("never mind").kind, TriggerKind.CANCEL)
        self.assertTrue(self.matcher.is_cancel("Cancel that, please."))

    def test_require_prefix(self):
        matcher = TriggerMatcher(TriggerConfig(require_prefix=True))
        self.assertIs(matcher.match("claude do the thing").kind, TriggerKind.NONE)
        self.assertIs(matcher.match("hey claude do the thing").kind, TriggerKind.ASK)

    def test_custom_wake_word(self):
        matcher = TriggerMatcher(TriggerConfig(wake_words=["computer"], aliases=[]))
        self.assertIs(matcher.match("computer, status report").kind, TriggerKind.ASK)
        self.assertIs(matcher.match("claude, status report").kind, TriggerKind.NONE)

    def test_fuzzy_can_be_disabled(self):
        matcher = TriggerMatcher(TriggerConfig(fuzzy=False, aliases=[]))
        self.assertIs(matcher.match("hey claud what is this").kind, TriggerKind.NONE)

    def test_empty_wake_words_rejected(self):
        with self.assertRaises(ValueError):
            TriggerMatcher(TriggerConfig(wake_words=[" "]))

    def test_leading_filler_is_dropped_from_prompt(self):
        result = self.matcher.match("claude, please summarize this")
        self.assertEqual(result.prompt, "summarize this")


if __name__ == "__main__":
    unittest.main()
