"""Text-only undo: cut the last clause at the previous punctuation mark."""

from __future__ import annotations

PUNCTUATION = ".,;:!?…—–"


def _has_word_chars(text: str) -> bool:
    return any(char.isalnum() for char in text)


def cut_last_clause(text: str) -> str:
    """Return text with the last clause removed, keeping the previous mark.

    Two or more punctuation marks: keep everything up to the second to last
    mark. One mark inside the text: keep everything up to it. One mark at the
    end: the whole text is the last clause, so return an empty string. No
    marks, or a result without letters/digits: return an empty string.
    """
    positions = [index for index, char in enumerate(text) if char in PUNCTUATION]
    if not positions:
        return ""
    if len(positions) >= 2:
        limit = positions[-2] + 1
    elif text[positions[-1] + 1:].strip():
        limit = positions[0] + 1
    else:
        limit = 0
    result = text[:limit].rstrip()
    if not _has_word_chars(result):
        return ""
    return result
