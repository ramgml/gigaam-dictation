"""Phrase tracking for dictation undo.

Pure Python: no model, no audio backend. The caller feeds int16 sample
chunks and the text accumulated by the streaming decoder so far.

Speech is detected with two independent signals: chunk RMS above an
adaptive threshold, or a change in the streaming text. The adaptive
threshold follows the microphone background, so a loud built-in mic does
not turn every chunk into an endless phrase.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

HISTORY_MS = 3000
MIN_HISTORY_MS = 500
NOISE_PERCENTILE = 0.20
SENTENCE_END = ".!?…"
TRAILING_CHARS = " \t\n\r\"'»“”)]}"


@dataclass
class Phrase:
    index: int
    start: int
    end: int
    text: str = ""
    deleted: bool = False


def _percentile(values: Sequence[float], fraction: float) -> float:
    """Weighted lower percentile: first value whose cumulative weight reaches fraction."""
    if not values:
        return 0.0
    ordered = sorted(values)
    target = fraction * len(ordered)
    position = 0.0
    for value in ordered:
        position += 1.0
        if position >= target:
            return value
    return ordered[-1]


def level_stats(
    samples: Iterable[int],
    sample_rate: int = 16000,
    chunk_ms: int = 100,
) -> dict[str, float]:
    """RMS statistics of a recording, measured per ``chunk_ms`` window.

    Returns ``floor`` (20th percentile of chunk RMS), ``median`` (chunk RMS)
    and ``peak`` (maximum absolute sample).
    """
    values = [int(value) for value in samples]
    if not values:
        return {"floor": 0.0, "median": 0.0, "peak": 0.0}
    peak = float(max(abs(value) for value in values))
    size = max(1, round(sample_rate * chunk_ms / 1000))
    rms_values: list[float] = []
    for start in range(0, len(values), size):
        window = values[start:start + size]
        if not window:
            continue
        total = sum(value * value for value in window)
        rms_values.append(math.sqrt(total / len(window)))
    if not rms_values:
        return {"floor": 0.0, "median": 0.0, "peak": peak}
    ordered = sorted(rms_values)
    median = ordered[len(ordered) // 2]
    return {
        "floor": _percentile(rms_values, NOISE_PERCENTILE),
        "median": median,
        "peak": peak,
    }


class PhraseTracker:
    def __init__(
        self,
        sample_rate: int = 16000,
        pause_ms: int = 800,
        rms_threshold: int = 300,
        noise_ratio: float = 2.5,
        split: str = "punctuation",
        fallback_ms: int = 2500,
    ) -> None:
        self.sample_rate = sample_rate
        self.pause_ms = pause_ms
        self.rms_threshold = rms_threshold
        self.noise_ratio = max(1.0, float(noise_ratio))
        self.split = split if split in ("punctuation", "pause") else "punctuation"
        self.fallback_ms = fallback_ms
        self.pause_samples = max(1, round(sample_rate * pause_ms / 1000))
        self.fallback_samples = max(1, round(sample_rate * fallback_ms / 1000))
        self._window_samples = max(1, round(sample_rate * HISTORY_MS / 1000))
        self._min_history_samples = max(1, round(sample_rate * MIN_HISTORY_MS / 1000))
        self.reset()

    def reset(self) -> None:
        self.position = 0
        self.active: Phrase | None = None
        self.completed: list[Phrase] = []
        self._next_index = 1
        self._silence = 0
        self._text_at_start = ""
        self._last_text = ""
        self._last_speech_end = 0
        self._history: list[tuple[float, int]] = []
        self._history_samples = 0
        self.noise_floor = 0.0

    @staticmethod
    def _rms(samples: Sequence[int]) -> float:
        total = 0
        for value in samples:
            number = int(value)
            total += number * number
        return math.sqrt(total / len(samples))

    def _update_noise_floor(self) -> None:
        if self._history_samples < self._min_history_samples:
            self.noise_floor = 0.0
            return
        ordered = sorted(self._history, key=lambda item: item[0])
        target = NOISE_PERCENTILE * self._history_samples
        accumulated = 0.0
        for rms, length in ordered:
            accumulated += length
            if accumulated >= target:
                self.noise_floor = rms
                return
        self.noise_floor = ordered[-1][0] if ordered else 0.0

    def _remember(self, rms: float, length: int) -> None:
        self._history.append((rms, length))
        self._history_samples += length
        while (len(self._history) > 1
               and self._history_samples - self._history[0][1] >= self._window_samples):
            _, removed = self._history.pop(0)
            self._history_samples -= removed

    def _speech_threshold(self) -> float:
        return max(float(self.rms_threshold), self.noise_floor * self.noise_ratio)

    @staticmethod
    def _suffix_after_common_prefix(old: str, new: str) -> str:
        limit = min(len(old), len(new))
        index = 0
        while index < limit and old[index] == new[index]:
            index += 1
        return new[index:]

    def _phrase_text(self, text: str) -> str:
        return self._suffix_after_common_prefix(self._text_at_start, text).strip()

    @staticmethod
    def _ends_sentence(text: str) -> bool:
        stripped = text.rstrip(TRAILING_CHARS)
        return bool(stripped) and stripped[-1] in SENTENCE_END

    def _closing_end(self) -> int:
        return max(self.active.start + 1, self._last_speech_end)

    def observe(self, samples: Sequence[int], text_before: str) -> list[Phrase]:
        """Observe a chunk, returning phrases completed on this chunk.

        ``text_before`` is the full streaming text known before decoding
        this chunk. An empty chunk changes nothing.
        """
        length = len(samples)
        if length == 0:
            return []

        self._update_noise_floor()
        rms = self._rms(samples)
        text_changed = text_before != self._last_text
        speech = rms >= self._speech_threshold() or text_changed
        chunk_end = self.position + length

        finished: list[Phrase] = []
        if speech:
            if self.active is None:
                self.active = Phrase(
                    index=self._next_index,
                    start=self.position,
                    end=chunk_end,
                )
                self._next_index += 1
                self._text_at_start = self._last_text
            else:
                self.active.end = chunk_end
            self._last_speech_end = chunk_end
            self._silence = 0
        elif self.active is not None:
            self._silence += length

        if self.active is not None:
            if self.split == "pause":
                if not speech and self._silence >= self.pause_samples:
                    self._complete_active(text_before, finished)
            else:
                if self._ends_sentence(self._phrase_text(text_before)):
                    self._complete_active(text_before, finished)
                elif not speech and self._silence >= self.fallback_samples:
                    self._complete_active(text_before, finished)

        self._remember(rms, length)
        self._last_text = text_before
        self.position += length
        return finished

    def _complete_active(self, text: str, finished: list[Phrase]) -> None:
        if self.active is None:
            return
        self.active.end = self._closing_end()
        self.active.text = self._phrase_text(text)
        finished.append(self.active)
        self.completed.append(self.active)
        self.active = None
        self._silence = 0
        self._text_at_start = ""

    def finish(self, text: str) -> Phrase | None:
        """Finish the active phrase; punctuation mode stops at the last speech."""
        if self.active is None:
            return None
        if self.split == "pause":
            self.active.end = self.position
        else:
            self.active.end = self._closing_end()
        self.active.text = self._phrase_text(text)
        phrase = self.active
        self.completed.append(phrase)
        self.active = None
        self._silence = 0
        self._text_at_start = ""
        return phrase

    def delete_current(self, text: str) -> Phrase | None:
        """Close and delete the current unfinished sentence, if it has text."""
        if self.active is None:
            return None
        phrase_text = self._phrase_text(text)
        if not phrase_text:
            return None
        self.active.end = self._closing_end()
        self.active.text = phrase_text
        self.active.deleted = True
        phrase = self.active
        self.completed.append(phrase)
        self.active = None
        self._silence = 0
        self._text_at_start = ""
        return phrase

    def delete_last_completed(self) -> Phrase | None:
        for phrase in reversed(self.completed):
            if not phrase.deleted:
                phrase.deleted = True
                return phrase
        return None

    def visible_text(self, full_text: str) -> str:
        parts = [phrase.text for phrase in self.completed
                 if not phrase.deleted and phrase.text]
        if self.active is not None:
            tail = self._phrase_text(full_text)
            if tail:
                parts.append(tail)
        return " ".join(parts)

    def deleted_ranges(self) -> list[tuple[int, int]]:
        ranges = sorted(
            (phrase.start, phrase.end)
            for phrase in self.completed
            if phrase.deleted
        )
        merged: list[tuple[int, int]] = []
        for start, end in ranges:
            if merged and start <= merged[-1][1]:
                prev_start, prev_end = merged[-1]
                merged[-1] = (prev_start, max(prev_end, end))
            else:
                merged.append((start, end))
        return merged
