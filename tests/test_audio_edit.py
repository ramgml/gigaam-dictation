#!/usr/bin/env python3
"""Tests for cutting deleted phrase ranges out of a WAV."""

from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from audio_edit import build_kept_wav  # noqa: E402

SR = 16000
GAP = SR * 200 // 1000


def write_wav(path: Path, samples: list[int], sample_rate: int = SR) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(array("h", samples).tobytes())


def read_wav(path: Path) -> tuple[list[int], int]:
    with wave.open(str(path), "rb") as wav:
        samples = array("h")
        samples.frombytes(wav.readframes(wav.getnframes()))
        return list(samples), wav.getframerate()


class AudioEditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gigaam-edit-test-"))
        self.source = self.tmp / "source.wav"
        self.dest = self.tmp / "dest.wav"

    def test_middle_range_is_removed_with_gap(self):
        write_wav(self.source, [1000] * 100)
        duration = build_kept_wav(self.source, self.dest, [(30, 60)])
        samples, rate = read_wav(self.dest)
        self.assertEqual(rate, SR)
        self.assertEqual(samples[:30], [1000] * 30)
        self.assertEqual(samples[30:30 + GAP], [0] * GAP)
        self.assertEqual(samples[30 + GAP:], [1000] * 40)
        self.assertAlmostEqual(duration, len(samples) / SR)
        self.assertAlmostEqual(duration, (30 + GAP + 40) / SR)

    def test_first_range_is_removed(self):
        write_wav(self.source, [1000] * 100)
        build_kept_wav(self.source, self.dest, [(0, 30)])
        samples, _ = read_wav(self.dest)
        self.assertEqual(samples, [1000] * 70)

    def test_last_range_is_removed(self):
        write_wav(self.source, [1000] * 100)
        build_kept_wav(self.source, self.dest, [(70, 100)])
        samples, _ = read_wav(self.dest)
        self.assertEqual(samples, [1000] * 70)

    def test_two_ranges_add_gaps_between_parts(self):
        write_wav(self.source, [1000] * 100)
        build_kept_wav(self.source, self.dest, [(10, 20), (40, 50)])
        samples, _ = read_wav(self.dest)
        expected = ([1000] * 10 + [0] * GAP + [1000] * 20 + [0] * GAP + [1000] * 50)
        self.assertEqual(samples, expected)

    def test_out_of_file_ranges_are_clipped(self):
        write_wav(self.source, [1000] * 100)
        build_kept_wav(self.source, self.dest, [(-50, 10), (90, 200)])
        samples, _ = read_wav(self.dest)
        self.assertEqual(samples, [1000] * 80)

    def test_empty_result_is_valid_empty_wav(self):
        write_wav(self.source, [1000] * 100)
        duration = build_kept_wav(self.source, self.dest, [(-10, 200)])
        samples, rate = read_wav(self.dest)
        self.assertEqual(samples, [])
        self.assertEqual(rate, SR)
        self.assertEqual(duration, 0.0)

    def test_source_is_not_modified(self):
        write_wav(self.source, [1000] * 100)
        before = hashlib.sha256(self.source.read_bytes()).hexdigest()
        build_kept_wav(self.source, self.dest, [(20, 40)])
        after = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
