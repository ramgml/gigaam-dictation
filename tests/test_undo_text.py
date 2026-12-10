#!/usr/bin/env python3
"""Tests for the text-only clause cut used by Backspace undo."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from undo_text import cut_last_clause  # noqa: E402


class CutLastClauseTest(unittest.TestCase):
    def test_two_marks_keep_text_up_to_second_to_last(self):
        self.assertEqual(cut_last_clause("Первое, второе, третье."), "Первое, второе,")

    def test_one_mark_keeps_text_up_to_it(self):
        self.assertEqual(cut_last_clause("Первое, второе"), "Первое,")

    def test_no_marks_returns_empty(self):
        self.assertEqual(cut_last_clause("Первое второе"), "")

    def test_hyphen_inside_word_is_not_a_mark(self):
        self.assertEqual(cut_last_clause("какой-то"), "")
        self.assertEqual(cut_last_clause("какой-то, текст"), "какой-то,")

    def test_dash_cuts(self):
        self.assertEqual(cut_last_clause("Первое — второе"), "Первое —")
        self.assertEqual(cut_last_clause("Первое – второе – третье"), "Первое –")

    def test_colon_and_semicolon_cut(self):
        self.assertEqual(cut_last_clause("Итог: важно; ещё"), "Итог:")

    def test_result_without_letters_or_digits_is_empty(self):
        self.assertEqual(cut_last_clause("Точка."), "")

    def test_empty_string(self):
        self.assertEqual(cut_last_clause(""), "")

    def test_internal_spaces_are_kept_trailing_removed(self):
        self.assertEqual(cut_last_clause("Первое,   второе,  третье, конец"),
                         "Первое,   второе,")
        self.assertEqual(cut_last_clause("Первое ,  второе"), "Первое ,")

    def test_question_and_exclamation(self):
        self.assertEqual(cut_last_clause("Что? Почему! Дальше"), "Что?")
        self.assertEqual(cut_last_clause("Стоп… дальше"), "Стоп…")


if __name__ == "__main__":
    unittest.main(verbosity=2)
