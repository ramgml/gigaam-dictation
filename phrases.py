"""Phrase tracking for dictation undo.

Pure Python: no model, no audio backend. The caller feeds int16 sample
chunks and the text accumulated by the streaming decoder so far.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence


@dataclass
class Phrase:
    index: int
    start: int
    end: int
    text: str = ""
    deleted: bool = False


class PhraseTracker:
    def __init__(
        self,
        sample_rate: int = 16000,
        pause_ms: int = 800,
        rms_threshold: int = 300,
    ) -> None:
        self.sample_rate = sample_rate
        self.pause_ms = pause_ms
        self.rms_threshold = rms_threshold
        self.pause_samples = max(1, round(sample_rate * pause_ms / 1000))
        self.reset()

    def reset(self) -> None:
        self.position = 0
        self.active: Phrase | None = None
        self.completed: list[Phrase] = []
        self._next_index = 1
        self._silence = 0
        self._active_text_start = 0

    @staticmethod
    def _rms(samples: Sequence[int]) -> float:
        total = 0
        for value in samples:
            number = int(value)
            total += number * number
        return math.sqrt(total / len(samples))

    def observe(self, samples: Sequence[int], text_before: str) -> list[Phrase]:
        """Observe a chunk, returning phrases completed on this chunk.

        ``text_before`` is the full streaming text known before decoding
        this chunk. An empty chunk changes nothing.
        """
        length = len(samples)
        if length == 0:
            return []

        speech = self._rms(samples) >= self.rms_threshold
        finished: list[Phrase] = []

        if speech:
            if self.active is None:
                self.active = Phrase(
                    index=self._next_index,
                    start=self.position,
                    end=self.position + length,
                )
                self._next_index += 1
                self._active_text_start = len(text_before)
            else:
                self.active.end = self.position + length
            self._silence = 0
        elif self.active is not None:
            self._silence += length
            if self._silence >= self.pause_samples:
                self._complete_active(text_before, finished)

        self.position += length
        return finished

    def _complete_active(self, text: str, finished: list[Phrase]) -> None:
        if self.active is None:
            return
        self.active.text = text[self._active_text_start:].strip()
        finished.append(self.active)
        self.completed.append(self.active)
        self.active = None
        self._silence = 0
        self._active_text_start = 0

    def finish(self, text: str) -> Phrase | None:
        """Finish the active phrase at the current position."""
        if self.active is None:
            return None
        self.active.end = self.position
        self.active.text = text[self._active_text_start:].strip()
        phrase = self.active
        self.completed.append(phrase)
        self.active = None
        self._silence = 0
        self._active_text_start = 0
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
            tail = full_text[self._active_text_start:].strip()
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
