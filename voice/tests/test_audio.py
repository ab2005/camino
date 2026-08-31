import array
import math
import unittest
import wave
import io

from micclaude.audio import Segmenter, SpeechDetector, Utterance, rms
from micclaude.config import AudioConfig


def frame(config: AudioConfig, amplitude: float) -> bytes:
    count = int(config.sample_rate * config.frame_ms / 1000)
    samples = array.array(
        "h",
        [
            int(amplitude * 32000 * math.sin(2 * math.pi * 220 * i / config.sample_rate))
            for i in range(count)
        ],
    )
    return samples.tobytes()


class EnergyDetector(SpeechDetector):
    """SpeechDetector with webrtcvad forced off, so tests are deterministic."""

    def __init__(self, config):
        self.config = config
        self._vad = None


class RmsTests(unittest.TestCase):
    def test_levels(self):
        config = AudioConfig()
        self.assertEqual(rms(b""), 0.0)
        self.assertAlmostEqual(rms(frame(config, 0.0)), 0.0, places=3)
        self.assertGreater(rms(frame(config, 0.5)), 0.3)

    def test_odd_length_buffer_is_tolerated(self):
        self.assertGreaterEqual(rms(b"\x00\x01\x02"), 0.0)


class SegmenterTests(unittest.TestCase):
    def setUp(self):
        self.config = AudioConfig(
            frame_ms=30,
            silence_ms=300,
            preroll_ms=90,
            min_utterance_ms=200,
            max_utterance_ms=5000,
            start_frames=2,
        )
        self.silence = frame(self.config, 0.0)
        self.speech = frame(self.config, 0.5)

    def segmenter(self, **overrides):
        config = self.config
        for key, value in overrides.items():
            setattr(config, key, value)
        return Segmenter(config, EnergyDetector(config))

    def test_splits_two_phrases(self):
        segmenter = self.segmenter()
        frames = [self.silence] * 5 + [self.speech] * 10 + [self.silence] * 12
        frames += [self.speech] * 10 + [self.silence] * 12
        utterances = list(segmenter.feed(frames))
        self.assertEqual(len(utterances), 2)
        for utterance in utterances:
            self.assertGreater(utterance.duration_ms, 300)

    def test_preroll_is_included(self):
        segmenter = self.segmenter()
        frames = [self.silence] * 5 + [self.speech] * 10 + [self.silence] * 12
        utterance = next(iter(segmenter.feed(frames)))
        # 3 frames of preroll (one of them still silence), 8 remaining speech
        # frames, and the 10 frames of silence that closed the utterance.
        self.assertEqual(utterance.duration_ms, 21 * 30)
        self.assertTrue(utterance.pcm.startswith(self.silence))

    def test_short_blip_is_dropped(self):
        segmenter = self.segmenter(min_utterance_ms=2000)
        frames = [self.speech] * 4 + [self.silence] * 12
        self.assertEqual(list(segmenter.feed(frames)), [])

    def test_long_monologue_is_cut_at_the_cap(self):
        segmenter = self.segmenter(max_utterance_ms=600)
        utterances = list(segmenter.feed([self.speech] * 60))
        self.assertGreaterEqual(len(utterances), 2)
        self.assertLessEqual(utterances[0].duration_ms, 600)

    def test_silence_only_produces_nothing(self):
        segmenter = self.segmenter()
        self.assertEqual(list(segmenter.feed([self.silence] * 40)), [])

    def test_flush_closes_open_utterance(self):
        segmenter = self.segmenter()
        for _ in range(10):
            segmenter.push(self.speech)
        self.assertTrue(segmenter.is_speaking)
        self.assertIsNotNone(segmenter.flush())
        self.assertFalse(segmenter.is_speaking)

    def test_reset_discards_audio(self):
        segmenter = self.segmenter()
        for _ in range(10):
            segmenter.push(self.speech)
        segmenter.reset()
        self.assertIsNone(segmenter.flush())


class UtteranceTests(unittest.TestCase):
    def test_wav_round_trip(self):
        pcm = frame(AudioConfig(), 0.4)
        utterance = Utterance(pcm=pcm, sample_rate=16000)
        with wave.open(io.BytesIO(utterance.to_wav())) as handle:
            self.assertEqual(handle.getnchannels(), 1)
            self.assertEqual(handle.getsampwidth(), 2)
            self.assertEqual(handle.getframerate(), 16000)
            self.assertEqual(handle.readframes(handle.getnframes()), pcm)

    def test_duration(self):
        self.assertAlmostEqual(Utterance(b"\x00" * 3200, 16000).duration_ms, 100.0)


if __name__ == "__main__":
    unittest.main()
