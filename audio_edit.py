"""Cut deleted phrase ranges out of a mono 16-bit PCM WAV."""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Iterable

SAMPLE_WIDTH = 2


def _normalize_ranges(ranges: Iterable[tuple[int, int]], total: int) -> list[tuple[int, int]]:
    clipped: list[tuple[int, int]] = []
    for start, end in ranges:
        start = max(0, int(start))
        end = min(total, int(end))
        if start < end:
            clipped.append((start, end))
    clipped.sort()
    merged: list[tuple[int, int]] = []
    for start, end in clipped:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def build_kept_wav(
    source: Path,
    dest: Path,
    ranges: Iterable[tuple[int, int]],
    sample_rate: int = 16000,
    gap_ms: int = 200,
) -> float:
    """Write kept samples to *dest*, dropping *ranges* and adding silence gaps.

    Sample ranges are ``[start, end)``. The source is never modified.
    Returns the duration of the resulting WAV in seconds.
    """
    source = Path(source)
    dest = Path(dest)
    with wave.open(str(source), "rb") as src:
        if src.getnchannels() != 1 or src.getsampwidth() != SAMPLE_WIDTH:
            raise ValueError("expected mono 16-bit PCM WAV")
        frames = src.readframes(src.getnframes())

    total = len(frames) // SAMPLE_WIDTH
    merged = _normalize_ranges(ranges, total)

    kept: list[tuple[int, int]] = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            kept.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < total:
        kept.append((cursor, total))

    gap_frames = max(0, round(sample_rate * gap_ms / 1000))
    silence = b"\x00\x00" * gap_frames
    chunks: list[bytes] = []
    for index, (start, end) in enumerate(kept):
        if index:
            chunks.append(silence)
        chunks.append(frames[start * SAMPLE_WIDTH:end * SAMPLE_WIDTH])
    payload = b"".join(chunks)

    with wave.open(str(dest), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(SAMPLE_WIDTH)
        out.setframerate(sample_rate)
        out.writeframes(payload)

    return (len(payload) // SAMPLE_WIDTH) / sample_rate
