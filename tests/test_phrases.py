#!/usr/bin/env python3
"""Phrase tracker tests with synthetic int16 samples."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from phrases import Phrase, PhraseTracker  # noqa: E402

SR = 16000
CHUNK = 1600


# The classic phrase-mechanics tests use a steady synthetic tone as speech.
# With noise_ratio=1.0 the adaptive floor equals the tone itself, so a
# constant tone stays speech; adaptive-background behaviour is covered by
# the ``Adaptive*`` tests that use the default ratio.
def make_tracker(**kwargs) -> PhraseTracker:
    kwargs.setdefault("noise_ratio", 1.0)
    return PhraseTracker(**kwargs)


def speech(seconds: float, amplitude: int = 1000) -> list[int]:
    return [amplitude] * int(SR * seconds)


def silence(seconds: float) -> list[int]:
    return [0] * int(SR * seconds)


def feed(tracker: PhraseTracker, samples: list[int], text_before: str = "",
         chunk: int = CHUNK) -> list[Phrase]:
    finished: list[Phrase] = []
    for start in range(0, len(samples), chunk):
        finished.extend(tracker.observe(samples[start:start + chunk], text_before))
    return finished


def feed_with_text(tracker: PhraseTracker, samples: list[int], start_text: str,
                   end_text: str, chunk: int = CHUNK) -> list[Phrase]:
    """Feed a segment whose text grows: ``start_text`` until the last chunk."""
    finished: list[Phrase] = []
    blocks = [samples[start:start + chunk] for start in range(0, len(samples), chunk)]
    for index, block in enumerate(blocks):
        text = end_text if index == len(blocks) - 1 else start_text
        finished.extend(tracker.observe(block, text))
    return finished


class PhraseTrackerTest(unittest.TestCase):
    def test_speech_then_long_pause_completes_phrase(self):
        tracker = make_tracker()
        self.assertEqual(feed(tracker, speech(1.0)), [])
        finished = feed(tracker, silence(0.8))
        self.assertEqual(len(finished), 1)
        phrase = finished[0]
        self.assertEqual((phrase.index, phrase.start, phrase.end), (1, 0, 16000))
        self.assertFalse(phrase.deleted)
        self.assertIsNone(tracker.active)
        self.assertEqual(tracker.position, 28800)

    def test_short_pause_does_not_complete_phrase(self):
        tracker = make_tracker()
        feed(tracker, speech(1.0))
        self.assertEqual(feed(tracker, silence(0.3)), [])
        self.assertIsNotNone(tracker.active)
        self.assertEqual(tracker.active.end, 16000)

    def test_short_pause_between_speech_keeps_one_phrase(self):
        tracker = make_tracker()
        feed(tracker, speech(0.5))
        self.assertEqual(feed(tracker, silence(0.3)), [])
        feed(tracker, speech(0.5))
        finished = feed(tracker, silence(0.8))
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0].start, 0)
        self.assertEqual(finished[0].end, 20800)

    def test_text_is_taken_from_text_before_at_completion(self):
        tracker = make_tracker()
        feed_with_text(tracker, speech(1.0), "", "hello world")
        first = feed(tracker, silence(0.8), "hello world")
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].text, "hello world")

        feed_with_text(tracker, speech(1.0), "hello world", "hello world again")
        second = feed(tracker, silence(0.8), "hello world again")
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0].start, 28800)
        self.assertEqual(second[0].text, "again")

    def test_delete_last_completed_keeps_earlier_phrase(self):
        tracker = make_tracker()
        feed(tracker, speech(1.0))
        feed(tracker, silence(0.8))
        feed_with_text(tracker, speech(1.0), "one ", "one two")
        feed(tracker, silence(0.8), "one two")
        deleted = tracker.delete_last_completed()
        self.assertIsNotNone(deleted)
        self.assertEqual(deleted.index, 2)
        self.assertTrue(deleted.deleted)
        self.assertFalse(tracker.completed[0].deleted)

    def test_delete_does_not_touch_active_phrase(self):
        tracker = make_tracker()
        feed(tracker, speech(1.0))
        feed(tracker, silence(0.8))
        feed(tracker, speech(1.0), "next")
        self.assertIsNotNone(tracker.active)
        deleted = tracker.delete_last_completed()
        self.assertIsNotNone(deleted)
        self.assertEqual(deleted.index, 1)
        self.assertIsNotNone(tracker.active)
        self.assertFalse(tracker.active.deleted)

    def test_delete_without_completed_returns_none(self):
        tracker = make_tracker()
        self.assertIsNone(tracker.delete_last_completed())

    def test_several_deletions_go_from_the_end(self):
        tracker = make_tracker()
        for index in range(1, 4):
            feed_with_text(tracker, speech(0.5),
                           f"text{index - 1} ", f"text{index - 1} text{index}")
            feed(tracker, silence(0.8), f"text{index - 1} text{index}")
        self.assertEqual(tracker.delete_last_completed().index, 3)
        self.assertEqual(tracker.delete_last_completed().index, 2)
        self.assertEqual(tracker.delete_last_completed().index, 1)
        self.assertIsNone(tracker.delete_last_completed())

    def test_visible_text_keeps_active_tail_and_skips_deleted(self):
        tracker = make_tracker()
        feed_with_text(tracker, speech(1.0), "", "one")
        feed(tracker, silence(0.8), "one")
        feed_with_text(tracker, speech(1.0), "one", "one two")
        feed(tracker, silence(0.8), "one two")
        tracker.completed[0].deleted = True
        feed(tracker, speech(1.0), "one two ")
        self.assertEqual(tracker.visible_text("one two three"), "two three")

    def test_deleted_ranges_are_sorted_and_merged(self):
        tracker = make_tracker()
        tracker.completed = [
            Phrase(1, 0, 10, deleted=True),
            Phrase(2, 10, 20, deleted=True),
            Phrase(3, 30, 40, deleted=True),
            Phrase(4, 50, 60),
        ]
        self.assertEqual(tracker.deleted_ranges(), [(0, 20), (30, 40)])

    def test_finish_completes_active_phrase(self):
        tracker = make_tracker()
        feed(tracker, speech(1.0), "")
        phrase = tracker.finish("hello")
        self.assertIsNotNone(phrase)
        self.assertEqual(phrase.text, "hello")
        self.assertEqual(phrase.end, 16000)
        self.assertIsNone(tracker.active)
        self.assertEqual(tracker.completed[-1], phrase)

    def test_reset_clears_state(self):
        tracker = make_tracker()
        feed(tracker, speech(1.0))
        self.assertIsNotNone(tracker.active)
        tracker.reset()
        self.assertEqual(tracker.position, 0)
        self.assertIsNone(tracker.active)
        self.assertEqual(tracker.completed, [])

    def test_chunk_not_multiple_of_100_ms(self):
        tracker = make_tracker()
        self.assertEqual(feed(tracker, [1000] * 10000, chunk=1000), [])
        finished = feed(tracker, silence(0.8), chunk=1000)
        self.assertEqual(len(finished), 1)
        self.assertEqual((finished[0].start, finished[0].end), (0, 10000))

    def test_rms_threshold_zero_treats_silence_as_speech(self):
        tracker = PhraseTracker(rms_threshold=0)
        self.assertEqual(feed(tracker, silence(1.0)), [])
        self.assertIsNotNone(tracker.active)
        phrase = tracker.finish("text")
        self.assertEqual(phrase.text, "text")

    def test_empty_chunk_changes_nothing(self):
        tracker = make_tracker()
        feed(tracker, speech(1.0))
        position = tracker.position
        active = tracker.active
        self.assertEqual(tracker.observe([], "text"), [])
        self.assertEqual(tracker.position, position)
        self.assertIs(tracker.active, active)

    def test_threshold_is_inclusive(self):
        tracker = PhraseTracker(rms_threshold=300)
        self.assertEqual(tracker.observe([300] * CHUNK, ""), [])
        self.assertIsNotNone(tracker.active)


class AdaptivePhraseTest(unittest.TestCase):
    """Adaptive background estimates for noisy microphones."""

    def test_background_then_speech_is_detected_and_closed(self):
        tracker = PhraseTracker()
        feed(tracker, speech(3.0, amplitude=1000), "")
        self.assertAlmostEqual(tracker.noise_floor, 1000, delta=50)
        tracker.completed.clear()

        feed_with_text(tracker, speech(0.5, amplitude=4000), "", "word")
        finished = feed(tracker, speech(0.8, amplitude=1000), "word")
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0].text, "word")
        self.assertEqual(
            finished[0].end - finished[0].start, len(speech(0.5, amplitude=4000)))

    def test_constant_noise_without_text_does_not_accumulate_text(self):
        tracker = PhraseTracker()
        feed(tracker, speech(3.0, amplitude=1000), "")
        self.assertAlmostEqual(tracker.noise_floor, 1000, delta=50)
        self.assertTrue(all(phrase.text == "" for phrase in tracker.completed))

    def test_quiet_microphone_with_growing_text_is_speech(self):
        tracker = PhraseTracker()
        feed(tracker, speech(0.6, amplitude=100), "")
        self.assertEqual(tracker.rms_threshold, 300)
        self.assertAlmostEqual(tracker.noise_floor, 100, delta=10)
        feed_with_text(tracker, speech(0.5, amplitude=100), "", "quiet")
        finished = feed(tracker, speech(0.8, amplitude=100), "quiet")
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0].text, "quiet")

    def test_rewritten_text_uses_common_prefix(self):
        tracker = PhraseTracker()
        tracker._last_text = "one two"  # text from previous phrases/silence
        feed_with_text(tracker, speech(1.0, amplitude=4000), "one two", "one two three")
        finished = feed(tracker, speech(0.8, amplitude=1000), "one two three")
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0].text, "three")

    def test_empty_phrase_is_deleted_first(self):
        tracker = PhraseTracker()
        tracker.completed = [
            Phrase(1, 0, 100, text="one"),
            Phrase(2, 200, 300, text=""),
        ]
        first = tracker.delete_last_completed()
        self.assertEqual(first.index, 2)
        second = tracker.delete_last_completed()
        self.assertEqual(second.index, 1)

    def test_noise_ratio_bounds(self):
        low = PhraseTracker(noise_ratio=0.5)
        self.assertEqual(low.noise_ratio, 1.0)
        high = PhraseTracker(noise_ratio=10.0)
        self.assertEqual(high.noise_ratio, 10.0)
        high._history = [(1000.0, 16000)]
        high._history_samples = 16000
        high._update_noise_floor()
        self.assertEqual(high._speech_threshold(), 10000.0)


class LevelStatsTest(unittest.TestCase):
    def test_floor_median_and_peak(self):
        from phrases import level_stats
        samples = [100] * CHUNK + [100] * CHUNK + [300] * CHUNK
        stats = level_stats(samples)
        self.assertAlmostEqual(stats["floor"], 100.0)
        self.assertAlmostEqual(stats["median"], 100.0)
        self.assertAlmostEqual(stats["peak"], 300.0)

    def test_silence_has_zero_floor(self):
        from phrases import level_stats
        stats = level_stats([0] * CHUNK)
        self.assertEqual(stats["floor"], 0.0)
        self.assertEqual(stats["peak"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
