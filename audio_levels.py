"""RMS level statistics for microphone diagnostics."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

NOISE_PERCENTILE = 0.20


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
