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


class PhraseTrackerTest(unittest.TestCase):
    def test_speech_then_long_pause_completes_phrase(self):
        tracker = PhraseTracker()
        self.assertEqual(feed(tracker, speech(1.0)), [])
        finished = feed(tracker, silence(0.8))
        self.assertEqual(len(finished), 1)
        phrase = finished[0]
        self.assertEqual((phrase.index, phrase.start, phrase.end), (1, 0, 16000))
        self.assertFalse(phrase.deleted)
        self.assertIsNone(tracker.active)
        self.assertEqual(tracker.position, 28800)

    def test_short_pause_does_not_complete_phrase(self):
        tracker = PhraseTracker()
        feed(tracker, speech(1.0))
        self.assertEqual(feed(tracker, silence(0.3)), [])
        self.assertIsNotNone(tracker.active)
        self.assertEqual(tracker.active.end, 16000)

    def test_short_pause_between_speech_keeps_one_phrase(self):
        tracker = PhraseTracker()
        feed(tracker, speech(0.5))
        self.assertEqual(feed(tracker, silence(0.3)), [])
        feed(tracker, speech(0.5))
        finished = feed(tracker, silence(0.8))
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0].start, 0)
        self.assertEqual(finished[0].end, 20800)

    def test_text_is_taken_from_text_before_at_completion(self):
        tracker = PhraseTracker()
        feed(tracker, speech(1.0), "")
        first = feed(tracker, silence(0.8), "hello world")
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].text, "hello world")

        feed(tracker, speech(1.0), "hello world")
        second = feed(tracker, silence(0.8), "hello world again")
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0].start, 28800)
        self.assertEqual(second[0].text, "again")

    def test_delete_last_completed_keeps_earlier_phrase(self):
        tracker = PhraseTracker()
        feed(tracker, speech(1.0))
        feed(tracker, silence(0.8))
        feed(tracker, speech(1.0), "one ")
        feed(tracker, silence(0.8), "one two")
        deleted = tracker.delete_last_completed()
        self.assertIsNotNone(deleted)
        self.assertEqual(deleted.index, 2)
        self.assertTrue(deleted.deleted)
        self.assertFalse(tracker.completed[0].deleted)

    def test_delete_does_not_touch_active_phrase(self):
        tracker = PhraseTracker()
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
        tracker = PhraseTracker()
        self.assertIsNone(tracker.delete_last_completed())

    def test_several_deletions_go_from_the_end(self):
        tracker = PhraseTracker()
        for index in range(1, 4):
            feed(tracker, speech(0.5), f"text{index - 1} ")
            feed(tracker, silence(0.8), f"text{index - 1} text{index}")
        self.assertEqual(tracker.delete_last_completed().index, 3)
        self.assertEqual(tracker.delete_last_completed().index, 2)
        self.assertEqual(tracker.delete_last_completed().index, 1)
        self.assertIsNone(tracker.delete_last_completed())

    def test_visible_text_keeps_active_tail_and_skips_deleted(self):
        tracker = PhraseTracker()
        feed(tracker, speech(1.0), "")
        feed(tracker, silence(0.8), "one")
        feed(tracker, speech(1.0), "one ")
        feed(tracker, silence(0.8), "one two")
        tracker.completed[0].deleted = True
        feed(tracker, speech(1.0), "one two ")
        self.assertEqual(tracker.visible_text("one two three"), "two three")

    def test_deleted_ranges_are_sorted_and_merged(self):
        tracker = PhraseTracker()
        tracker.completed = [
            Phrase(1, 0, 10, deleted=True),
            Phrase(2, 10, 20, deleted=True),
            Phrase(3, 30, 40, deleted=True),
            Phrase(4, 50, 60),
        ]
        self.assertEqual(tracker.deleted_ranges(), [(0, 20), (30, 40)])

    def test_finish_completes_active_phrase(self):
        tracker = PhraseTracker()
        feed(tracker, speech(1.0), "")
        phrase = tracker.finish("hello")
        self.assertIsNotNone(phrase)
        self.assertEqual(phrase.text, "hello")
        self.assertEqual(phrase.end, 16000)
        self.assertIsNone(tracker.active)
        self.assertEqual(tracker.completed[-1], phrase)

    def test_reset_clears_state(self):
        tracker = PhraseTracker()
        feed(tracker, speech(1.0))
        self.assertIsNotNone(tracker.active)
        tracker.reset()
        self.assertEqual(tracker.position, 0)
        self.assertIsNone(tracker.active)
        self.assertEqual(tracker.completed, [])

    def test_chunk_not_multiple_of_100_ms(self):
        tracker = PhraseTracker()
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
        tracker = PhraseTracker()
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
