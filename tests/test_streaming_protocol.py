#!/usr/bin/env python3
"""Protocol, dedup and cancel tests with a fake streaming model (no microphone, no model load)."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parent.parent
_TMP = tempfile.mkdtemp(prefix="gigaam-test-")
os.environ["XDG_RUNTIME_DIR"] = _TMP
os.environ["XDG_CONFIG_HOME"] = _TMP
sys.path.insert(0, str(PROJECT))

import daemon as daemon_module  # noqa: E402
from daemon import Daemon  # noqa: E402

daemon_module.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)


class FakeStream:
    """Mimics GigaAMStreaming: transcribe_partial advances state, current_text is cumulative."""

    def __init__(self, texts):
        self.texts = list(texts)
        self._current = ""

    def transcribe_partial(self, waveform):
        if self.texts:
            self._current = self.texts.pop(0)
        return {"e2e": SimpleNamespace(text="", words=None)}

    def current_text(self):
        return {"e2e": self._current, "raw": self._current}


class FakeProc:
    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def send_signal(self, sig):
        pass

    def kill(self):
        pass


class FakeDrainProc(FakeProc):
    """Finished ffmpeg whose stdout still holds the tail of the pipe."""

    def __init__(self, payload):
        self.stdout = io.BytesIO(payload)


class SlowReader:
    """join() returns, but the underlying reader is still alive (timeout branch)."""

    def join(self, timeout=None):
        return None


class FakeReader:
    def join(self, timeout=None):
        return None

    def is_alive(self):
        return False


class AliveReader(FakeReader):
    def is_alive(self):
        return True


def read_json():
    return json.loads(daemon_module.STATE_JSON.read_text())


def read_plain():
    return daemon_module.STATE_PATH.read_text().strip()


def new_wav(name: str):
    path = daemon_module.RUNTIME_DIR / name
    wav = wave.open(str(path), "wb")
    wav.setnchannels(1)
    wav.setsampwidth(2)
    wav.setframerate(16000)
    return path, wav


class TestProtocol(unittest.TestCase):
    def setUp(self):
        self.daemon = Daemon()
        self.daemon.cfg["feedback"]["notifications"] = False
        self.daemon.cfg["feedback"]["sounds"] = False

    def tearDown(self):
        for path in daemon_module.RUNTIME_DIR.glob("*.wav"):
            path.unlink(missing_ok=True)

    def test_live_words_are_published_without_duplicates(self):
        d = self.daemon
        d.session = 1
        d.state = "recording"
        stream = FakeStream([
            "Ничьих",
            "Ничьих не",
            "Ничьих не",
            "Ничьих не требуя похвал,",
        ])
        d.stream = stream
        path, wav = new_wav("live.wav")
        try:
            chunks = [b"\x10\x00" * 1600] * 4
            for chunk in chunks:
                d._process_chunk(1, wav, chunk)
        finally:
            wav.close()

        payload = read_json()
        self.assertEqual(payload["state"], "recording")
        self.assertEqual(payload["text"], "Ничьих не требуя похвал,")
        self.assertEqual(payload["session"], 1)
        self.assertEqual(read_plain(), "recording")
        self.assertEqual(payload["text"].split().count("не"), 1)

    def test_trailing_word_is_published_immediately(self):
        d = self.daemon
        d.session = 1
        d.state = "recording"
        d._publish("recording", "", 1)
        stream = FakeStream(["Ничьих не", "Ничьих не требуя"])
        d.stream = stream
        path, wav = new_wav("trailing.wav")
        try:
            d._process_chunk(1, wav, b"\x10\x00" * 1600)
            self.assertEqual(read_json()["text"], "Ничьих не")
            d._process_chunk(1, wav, b"\x10\x00" * 1600)
            self.assertEqual(read_json()["text"], "Ничьих не требуя")
        finally:
            wav.close()

    def test_shorter_current_text_replaces_plaque(self):
        d = self.daemon
        d.session = 1
        d.state = "recording"
        d._publish("recording", "", 1)
        stream = FakeStream(["Ничьих не требуя", "Ничьих не"])
        d.stream = stream
        path, wav = new_wav("shrink.wav")
        try:
            d._process_chunk(1, wav, b"\x10\x00" * 1600)
            self.assertEqual(read_json()["text"], "Ничьих не требуя")
            d._process_chunk(1, wav, b"\x10\x00" * 1600)
            self.assertEqual(read_json()["text"], "Ничьих не")
        finally:
            wav.close()

    def test_stale_reader_cannot_update_state(self):
        d = self.daemon
        d.session = 2
        d.state = "recording"
        d._publish("recording", "", 2)
        d.stream = FakeStream(["старое"])
        path, wav = new_wav("stale.wav")
        try:
            d._process_chunk(1, wav, b"\x10\x00" * 1600)
        finally:
            wav.close()
        self.assertNotEqual(read_json()["text"], "старое")

    def test_cancel_clears_audio_and_text(self):
        d = self.daemon
        d.session = 5
        d.state = "recording"
        d.peak = 1000
        path, wav = new_wav("cancel.wav")
        wav.writeframes(b"\x10\x00" * 4000)
        wav.close()
        self.assertTrue(path.exists())
        d.audio_path = path
        d.recorder = FakeProc()
        d.reader = FakeReader()

        inserted = []
        d.insert_text = lambda text: inserted.append(text)
        d.transcribe_path = lambda p: inserted.append(f"transcribed {p}") or "text"

        self.assertEqual(d.cancel(), "cancelled")
        self.assertEqual(d.state, "idle")
        self.assertGreater(d.session, 5)
        self.assertFalse(path.exists())
        self.assertEqual(read_plain(), "idle")
        payload = read_json()
        self.assertEqual(payload["state"], "idle")
        self.assertEqual(payload["text"], "")
        self.assertEqual(payload["session"], d.session)
        self.assertEqual(inserted, [])

        # A late chunk from the cancelled reader must not revive the plaque.
        d.stream = FakeStream(["поздно"])
        late_path, late_wav = new_wav("late.wav")
        try:
            d._process_chunk(5, late_wav, b"\x10\x00" * 1600)
        finally:
            late_wav.close()
        self.assertEqual(read_json()["state"], "idle")
        self.assertEqual(read_json()["text"], "")
        self.assertEqual(inserted, [])

    def test_reader_drains_pipe_tail_after_stop(self):
        d = self.daemon
        d.session = 1
        d.state = "recording"
        d._publish("recording", "", 1)
        d._stop.set()  # stop/cancel flag must not cut the drain short
        payload = b"\x10\x00" * 3200
        path = daemon_module.RUNTIME_DIR / "drain.wav"
        d.stream = FakeStream(["конец"])

        d._reader_loop(1, FakeDrainProc(payload), path)

        with wave.open(str(path), "rb") as wav:
            self.assertEqual(wav.getnframes(), len(payload) // 2)
            self.assertEqual(wav.readframes(wav.getnframes()), payload)
        self.assertEqual(read_json()["text"], "конец")

    def test_cancelled_reader_does_not_create_wav(self):
        d = self.daemon
        d.session = 20
        path = daemon_module.RUNTIME_DIR / "never.wav"
        d._reader_loop(19, FakeDrainProc(b"\x00\x00" * 100), path)

        self.assertFalse(path.exists())

    def test_startup_cleanup_removes_only_stale_recordings(self):
        stale = daemon_module.RUNTIME_DIR / "rec-1796877717185-5.wav"
        stale2 = daemon_module.RUNTIME_DIR / "rec-old-1.wav"
        warmup = daemon_module.RUNTIME_DIR / "warmup.wav"
        other = daemon_module.RUNTIME_DIR / "keep.txt"
        stale.write_bytes(b"x")
        stale2.write_bytes(b"x")
        warmup.write_bytes(b"w")
        other.write_bytes(b"k")

        daemon_module.cleanup_stale_recordings(daemon_module.RUNTIME_DIR)

        self.assertFalse(stale.exists())
        self.assertFalse(stale2.exists())
        self.assertTrue(warmup.exists())
        self.assertTrue(other.exists())
        other.unlink()

    def test_cancelled_wav_is_removed_even_if_reader_is_slow(self):
        d = self.daemon
        d.session = 12
        d.state = "recording"
        d.peak = 1
        path = daemon_module.RUNTIME_DIR / "slow.wav"
        path.write_bytes(b"0" * 4000)
        d.audio_path = path
        d.recorder = FakeProc()
        d.reader = SlowReader()  # join returns as if the timeout expired

        d.cancel()
        self.assertEqual(d.state, "idle")
        self.assertFalse(path.exists())

        # A later reader finally must be idempotent...
        d._discard_audio(12, path)
        self.assertFalse(path.exists())
        # ...and must never touch audio owned by the current generation.
        live = daemon_module.RUNTIME_DIR / "live-current.wav"
        live.write_bytes(b"0" * 100)
        d._discard_audio(d.session, live)
        self.assertTrue(live.exists())

        # A late chunk from the cancelled session must not write any PCM.
        reopened = daemon_module.RUNTIME_DIR / "slow.wav"
        with wave.open(str(reopened), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            d._process_chunk(12, wav, b"\x10\x00" * 1600)
        self.assertEqual(reopened.stat().st_size, 44)  # header only

    def test_finalize_inserts_once_and_removes_wav(self):
        d = self.daemon
        d.session = 30
        d.state = "transcribing"
        d.peak = 1000
        path, wav = new_wav("finalize-ok.wav")
        wav.writeframes(b"\x10\x00" * 4000)
        wav.close()
        d.audio_path = path
        d.recorder = FakeProc()
        d.reader = FakeReader()

        inserted = []
        d.insert_text = lambda text: inserted.append(text)
        d.transcribe_path = lambda p: "готово"

        d._finalize_session(30, FakeProc(), FakeReader(), path)

        self.assertEqual(inserted, ["готово"])
        self.assertEqual(d.state, "idle")
        self.assertFalse(path.exists())
        self.assertEqual(read_json()["state"], "idle")
        self.assertEqual(read_json()["text"], "")

        # A late finalize from the old generation must not insert again.
        d.session += 1
        d._finalize_session(30, FakeProc(), FakeReader(), path)
        self.assertEqual(inserted, ["готово"])

    def test_finalize_skips_transcription_when_reader_is_alive(self):
        d = self.daemon
        d.session = 31
        d.state = "transcribing"
        d.peak = 1000
        path, wav = new_wav("finalize-alive.wav")
        wav.writeframes(b"\x10\x00" * 4000)
        wav.close()
        d.audio_path = path

        calls = []
        flashes = []
        d.transcribe_path = lambda p: calls.append("transcribe") or "text"
        d.insert_text = lambda text: calls.append("insert")
        d.flash_state = lambda state, seconds=3.0: flashes.append(state)

        d._finalize_session(31, FakeProc(), AliveReader(), path)

        self.assertEqual(calls, [])
        self.assertEqual(flashes, ["error"])
        self.assertEqual(d.state, "idle")
        self.assertEqual(read_json()["state"], "idle")
        self.assertFalse(path.exists())

    def test_late_finalize_after_cancel_does_not_insert(self):
        d = self.daemon
        d.session = 9
        d.state = "transcribing"
        d.peak = 1000
        path, wav = new_wav("finalize.wav")
        wav.writeframes(b"\x10\x00" * 4000)
        wav.close()
        d.audio_path = path
        d.recorder = FakeProc()
        d.reader = FakeReader()

        inserted = []
        d.insert_text = lambda text: inserted.append(text)

        d.cancel()
        self.assertEqual(inserted, [])

        d._finalize_session(9, FakeProc(), FakeReader(), path)
        self.assertEqual(inserted, [])
        self.assertEqual(read_json()["state"], "idle")
        self.assertEqual(read_json()["text"], "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
