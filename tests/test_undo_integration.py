#!/usr/bin/env python3
"""Undo-by-text integration tests with a fake streaming decoder (no model, no mic)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
_TMP = tempfile.mkdtemp(prefix="gigaam-undo-test-")
os.environ["XDG_RUNTIME_DIR"] = _TMP
os.environ["XDG_CONFIG_HOME"] = _TMP
sys.path.insert(0, str(PROJECT))

import daemon as daemon_module  # noqa: E402
from daemon import Daemon  # noqa: E402

daemon_module.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)

CHUNK = b"\x10\x00" * 1600  # 100 ms of quiet speech


class ScriptedStream:
    """Cumulative text like GigaAMStreaming: each partial call advances it."""

    def __init__(self, texts=()):
        self.texts = list(texts)
        self.text = ""
        self.flushed = False

    def transcribe_partial(self, waveform):
        if self.texts:
            self.text = self.texts.pop(0)
        return self.text

    def current_text(self):
        return self.text

    def flush(self):
        self.flushed = True
        if self.texts:
            self.text = self.texts.pop(0)
        return self.text

    def reset_state(self):
        self.text = ""

    def set_text(self, text):
        self.text = text


class FakeProc:
    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


class FakeReader:
    def join(self, timeout=None):
        return None

    def is_alive(self):
        return False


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
        self.daemon.session = 1
        self.daemon.state = "recording"
        self.daemon._publish("recording", "", 1)
        self.created = []
        self.daemon._make_stream = self._new_stream

    def _new_stream(self):
        stream = ScriptedStream()
        self.created.append(stream)
        return stream

    def tearDown(self):
        for path in daemon_module.RUNTIME_DIR.glob("*.wav"):
            path.unlink(missing_ok=True)

    def feed(self, stream, texts, wav):
        stream.texts.extend(texts)
        for _ in texts:
            self.daemon._process_chunk(1, wav, CHUNK)

    def use_stream(self, texts=()):
        stream = ScriptedStream(texts)
        self.daemon.stream = stream
        self.created.append(stream)
        return stream

    def clear_recent(self):
        self.daemon._recent_pcm.clear()
        self.daemon._recent_bytes = 0

    def test_undo_cuts_visible_text(self):
        stream = self.use_stream()
        path, wav = new_wav("undo-cut.wav")
        try:
            self.feed(stream, ["Первое, второе"], wav)
            self.assertEqual(read_json()["text"], "Первое, второе")
            self.clear_recent()
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "Первое,")
            self.assertEqual(self.daemon.state, "recording")
        finally:
            wav.close()

    def test_undo_with_empty_text_returns_no_phrase(self):
        self.use_stream()
        self.assertEqual(self.daemon.undo_phrase(), "no_phrase")
        self.assertEqual(read_json()["text"], "")

    def test_new_text_after_undo_does_not_return_deleted_words(self):
        stream = self.use_stream()
        path, wav = new_wav("undo-new-text.wav")
        try:
            self.feed(stream, ["Первое, второе"], wav)
            self.clear_recent()
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            fresh = self.daemon.stream
            self.feed(fresh, [" третье"], wav)
            self.assertEqual(self.daemon.visible_text(), "Первое, третье")
            self.assertNotIn("второе", self.daemon.visible_text())
        finally:
            wav.close()

    def test_stop_after_undo_inserts_plaque_text_without_wav(self):
        stream = self.use_stream()
        path, wav = new_wav("undo-stop.wav")
        try:
            self.feed(stream, ["Первое, второе"], wav)
            self.clear_recent()
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            inserted = []
            self.daemon.insert_text = lambda text: inserted.append(text)
            self.daemon.transcribe_path = lambda p: self.fail("WAV must not be transcribed")
            self.daemon._finalize_session(
                1, FakeProc(), FakeReader(), path,
                undo_used=True, pending_text=self.daemon.visible_text())
            self.assertEqual(inserted, ["Первое,"])
            self.assertTrue(self.daemon.stream.flushed)
        finally:
            wav.close()

    def test_stop_without_undo_uses_wav_transcription(self):
        path, wav = new_wav("plain-stop.wav")
        wav.writeframes(CHUNK * 4)
        wav.close()
        self.daemon.stream = ScriptedStream()
        inserted = []
        calls = []
        self.daemon.insert_text = lambda text: inserted.append(text)
        self.daemon.transcribe_path = lambda p: calls.append(p) or "готово"
        self.daemon.peak = 1000
        self.daemon._finalize_session(1, FakeProc(), FakeReader(), path)
        self.assertEqual(calls, [str(path)])
        self.assertEqual(inserted, ["готово"])

    def test_cancel_after_undo_does_not_insert(self):
        stream = self.use_stream()
        path, wav = new_wav("undo-cancel.wav")
        try:
            self.feed(stream, ["Первое, второе"], wav)
            self.clear_recent()
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            inserted = []
            self.daemon.insert_text = lambda text: inserted.append(text)
            self.daemon.cancel()
            self.daemon._finalize_session(
                1, FakeProc(), FakeReader(), path,
                undo_used=True, pending_text="Первое,")
            self.assertEqual(inserted, [])
            self.assertEqual(read_json()["state"], "idle")
        finally:
            wav.close()

    def test_two_undos_shorten_twice(self):
        stream = self.use_stream()
        path, wav = new_wav("undo-twice.wav")
        try:
            self.feed(stream, ["Первое, второе, третье."], wav)
            self.clear_recent()
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "Первое, второе,")
            self.clear_recent()
            self.assertEqual(self.daemon.undo_phrase(), "deleted")
            self.assertEqual(read_json()["text"], "Первое,")
        finally:
            wav.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
