#!/usr/bin/env python3
"""Undo integration tests with a fake streaming decoder (no model, no microphone)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parent.parent
_TMP = tempfile.mkdtemp(prefix="gigaam-undo-test-")
os.environ["XDG_RUNTIME_DIR"] = _TMP
os.environ["XDG_CONFIG_HOME"] = _TMP
sys.path.insert(0, str(PROJECT))

import daemon as daemon_module  # noqa: E402
from daemon import Daemon  # noqa: E402
from phrases import Phrase  # noqa: E402

daemon_module.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)

SPEECH = b"\xe8\x03" * 1600  # 1600 samples of amplitude 1000
SILENCE = b"\x00\x00" * 1600
PAUSE_CHUNKS = 8


class ScriptedStream:
    def __init__(self):
        self._current = ""

    def set_text(self, text: str) -> None:
        self._current = text

    def transcribe_partial(self, waveform):
        return {"e2e": SimpleNamespace(text="", words=None)}

    def current_text(self):
        return {"e2e": self._current, "raw": self._current}


def read_json() -> dict:
    return json.loads(daemon_module.STATE_JSON.read_text())


def new_wav(name: str):
    path = daemon_module.RUNTIME_DIR / name
    wav = wave.open(str(path), "wb")
    wav.setnchannels(1)
    wav.setsampwidth(2)
    wav.setframerate(daemon_module.SAMPLE_RATE)
    return path, wav


class UndoIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.daemon = Daemon()
        self.daemon.cfg["feedback"]["notifications"] = False
        self.daemon.cfg["feedback"]["sounds"] = False
        self.daemon.cfg["audio"]["phrase_split"] = "pause"
        self.daemon.phrases = self.daemon._new_phrase_tracker()
        self.daemon.session = 1
        self.daemon.state = "recording"
        self.daemon._publish("recording", "", 1)

    def use_split(self, mode: str, fallback_ms: int = 2500) -> None:
        self.daemon.cfg["audio"]["phrase_split"] = mode
        self.daemon.cfg["audio"]["phrase_fallback_ms"] = fallback_ms
        self.daemon.phrases = self.daemon._new_phrase_tracker()

    def tearDown(self):
        for path in daemon_module.RUNTIME_DIR.glob("*.wav"):
            path.unlink(missing_ok=True)

    def feed(self, wav, stream, speech_chunks: int, silence_chunks: int,
             text: str | None = None) -> None:
        if text is not None:
            stream.set_text(text)
        for _ in range(speech_chunks):
            self.daemon._process_chunk(1, wav, SPEECH, stream)
        for _ in range(silence_chunks):
            self.daemon._process_chunk(1, wav, SILENCE, stream)

    def test_undo_removes_last_completed_phrase_from_state(self):
        stream = ScriptedStream()
        path, wav = new_wav("undo-two.wav")
        try:
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one")
            self.assertEqual(read_json()["text"], "one")
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one two")
            self.assertEqual(read_json()["text"], "one two")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "one")
        finally:
            wav.close()

    def test_undo_removes_current_phrase_before_previous(self):
        stream = ScriptedStream()
        path, wav = new_wav("undo-active.wav")
        try:
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one")
            self.feed(wav, stream, 5, 0, "one two")
            self.assertEqual(read_json()["text"], "one two")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "one")
            self.assertFalse(self.daemon.phrases.completed[0].deleted)
            self.assertTrue(self.daemon.phrases.completed[-1].deleted)
            self.assertIsNone(self.daemon.phrases.active)
        finally:
            wav.close()

    def test_undo_without_completed_phrase_returns_no_phrase(self):
        stream = ScriptedStream()
        path, wav = new_wav("undo-none.wav")
        try:
            self.feed(wav, stream, 0, 5, "")
            before = read_json()["text"]
            self.assertEqual(self.daemon.undo_phrase(), "no_phrase")
            self.assertEqual(read_json()["text"], before)
        finally:
            wav.close()

    def test_several_undos_remove_phrases_from_the_end(self):
        stream = ScriptedStream()
        path, wav = new_wav("undo-many.wav")
        try:
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one")
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one two")
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one two three")
            self.assertEqual(read_json()["text"], "one two three")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "one two")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "one")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "")
            self.assertEqual(self.daemon.undo_phrase(), "no_phrase")
        finally:
            wav.close()

    def test_undo_removes_active_tail_and_keeps_completed(self):
        stream = ScriptedStream()
        path, wav = new_wav("undo-tail.wav")
        try:
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one")
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one two")
            self.feed(wav, stream, 3, 0, "one two thr")
            self.assertEqual(read_json()["text"], "one two thr")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "one two")
            self.assertIsNone(self.daemon.phrases.active)
            self.assertFalse(self.daemon.phrases.completed[0].deleted)
            self.assertFalse(self.daemon.phrases.completed[1].deleted)
        finally:
            wav.close()

    def test_stale_session_cannot_publish_undo(self):
        self.daemon.session = 2
        self.daemon.state = "recording"
        self.daemon.phrases.reset()
        self.daemon._publish("recording", "fresh", 2)
        self.daemon._publish_partial(1, "stale")
        self.assertEqual(read_json()["text"], "fresh")
        self.assertEqual(read_json()["session"], 2)

    def test_undo_removes_second_sentence_in_punctuation_mode(self):
        self.use_split("punctuation")
        stream = ScriptedStream()
        path, wav = new_wav("undo-punct-two.wav")
        try:
            self.feed(wav, stream, 10, 0, "one.")
            self.feed(wav, stream, 10, 0, "one. two.")
            self.assertEqual(len(self.daemon.phrases.completed), 2)
            self.assertEqual(read_json()["text"], "one. two.")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "one.")
        finally:
            wav.close()

    def test_undo_removes_current_sentence_in_punctuation_mode(self):
        self.use_split("punctuation")
        stream = ScriptedStream()
        path, wav = new_wav("undo-punct-current.wav")
        try:
            self.feed(wav, stream, 5, 0, "word")
            self.assertEqual(self.daemon.phrases.completed, [])
            self.assertIsNotNone(self.daemon.phrases.active)
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "")
        finally:
            wav.close()

    def test_two_undos_delete_current_then_previous(self):
        stream = ScriptedStream()
        path, wav = new_wav("undo-current-then-previous.wav")
        try:
            self.feed(wav, stream, 10, PAUSE_CHUNKS, "one")
            self.feed(wav, stream, 5, 0, "one two")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "one")
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "")
            self.assertEqual(self.daemon.undo_phrase(), "no_phrase")
        finally:
            wav.close()

    def test_empty_current_text_deletes_completed(self):
        self.daemon.phrases.completed = [Phrase(1, 0, 100, text="one")]
        self.daemon.phrases.active = Phrase(2, 200, 300, text="")
        self.daemon.phrases._text_at_start = "one"
        self.daemon._partial_text = "one"
        self.daemon._published_text = "one"
        self.assertEqual(self.daemon.undo_phrase(), "deleted")
        self.assertTrue(self.daemon.phrases.completed[0].deleted)
        self.assertEqual(read_json()["text"], "")

    def test_undo_when_not_recording(self):
        self.daemon.state = "idle"
        self.assertEqual(self.daemon.undo_phrase(), "not_recording")

    def test_undo_skips_empty_phrase_and_removes_previous(self):
        self.daemon.phrases.completed = [
            Phrase(1, 0, 100, text="one"),
            Phrase(2, 200, 300, text=""),
        ]
        self.daemon._partial_text = "one"
        self.daemon._published_text = "one"
        self.assertEqual(self.daemon.undo_phrase(), "deleted")
        self.assertTrue(self.daemon.phrases.completed[0].deleted)
        self.assertTrue(self.daemon.phrases.completed[1].deleted)
        self.assertEqual(read_json()["text"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
