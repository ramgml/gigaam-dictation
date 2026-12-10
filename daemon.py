#!/usr/bin/env python3
"""GigaAM dictation daemon: toggle recording, transcribe, paste into the focused window.

While recording, the daemon streams audio through gigaam.GigaAMStreaming and publishes
completed words into an atomically replaced JSON state file that the GNOME extension
renders as a non-modal overlay. Final text still comes from the saved WAV for quality.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

from config import ConfigError, load_config
from audio_edit import build_kept_wav
from phrases import PhraseTracker

APP = "gigaam-dictation"
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / APP
SOCK_PATH = RUNTIME_DIR / "daemon.sock"
PID_PATH = RUNTIME_DIR / "daemon.pid"
STATE_PATH = RUNTIME_DIR / "state"
STATE_JSON = RUNTIME_DIR / "state.json"

SAMPLE_RATE = 16000
STREAM_CONTEXT_MS = 160
READ_CHUNK_BYTES = SAMPLE_RATE // 10 * 2  # 100 ms of mono s16le


def recorder_command(source: str, seconds: float) -> list[str]:
    """ffmpeg command that streams mono s16le at 16 kHz to stdout."""
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-thread_queue_size", "1024",
        "-f", "pulse", "-i", source,
        "-t", str(seconds),
        "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le",
        "-f", "s16le", "pipe:1",
    ]


def notify(title: str, body: str = "", icon: str = "audio-input-microphone", timeout: int = 1500) -> None:
    try:
        subprocess.Popen(
            ["notify-send", "-a", "GigaAM", "-i", icon, "-t", str(timeout), title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        pass


log = logging.getLogger(APP)


class ShutdownRequested(BaseException):
    """Raised in the main thread on SIGTERM so cleanup runs through finally."""

TERMINAL_CLASSES = {
    "kitty", "alacritty", "gnome-terminal-server", "konsole", "xterm",
    "terminator", "tilix", "wezterm", "org.wezfurlong.wezterm", "st", "foot",
}


def active_window_class() -> str:
    try:
        out = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowclassname"],
            capture_output=True, text=True, timeout=2,
        )
        return out.stdout.strip().lower()
    except Exception:
        return ""


SOUNDS = {
    "start": "/usr/share/sounds/freedesktop/stereo/audio-volume-change.oga",
    "stop": "/usr/share/sounds/freedesktop/stereo/bell.oga",
    "error": "/usr/share/sounds/freedesktop/stereo/dialog-error.oga",
}


def play(kind: str) -> None:
    path = SOUNDS.get(kind)
    if path and Path(path).exists():
        subprocess.Popen(["paplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def peak_level(path: Path) -> int:
    """Peak amplitude of a 16-bit mono WAV; ~0 means a digitally silent capture."""
    from array import array

    try:
        with wave.open(str(path), "rb") as w:
            frames = w.readframes(w.getnframes())
    except (wave.Error, OSError):
        return 0
    frames = frames[: len(frames) // 2 * 2]
    if not frames:
        return 0
    samples = array("h")
    samples.frombytes(frames)
    return max(max(samples), -min(samples), 0)


def wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / w.getframerate()
    except (wave.Error, OSError, ZeroDivisionError):
        return 0.0


def cleanup_stale_recordings(directory: Path = RUNTIME_DIR) -> None:
    """Remove orphaned rec-*.wav left by a crashed session; never touch other files."""
    try:
        stale = list(directory.glob("rec-*.wav"))
    except OSError as exc:
        log.warning("cannot list %s for stale recordings: %s", directory, exc)
        return
    for path in stale:
        try:
            path.unlink()
        except OSError as exc:
            log.warning("cannot remove stale recording %s: %s", path, exc)


class Daemon:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.state = "idle"
        self.lock = threading.Lock()          # state transitions: toggle/cancel/transcribe-file
        self._pub_lock = threading.Lock()     # atomic state files
        self.model_lock = threading.RLock()   # serialises every model call
        self.session = 0                      # monotonically growing session generation
        self._flash_seq = 0
        self._stop = threading.Event()        # set on daemon shutdown only; reader drains to EOF
        self._shutdown_event = threading.Event()
        self.recorder: subprocess.Popen | None = None
        self.reader: threading.Thread | None = None
        self.audio_path: Path | None = None
        self.peak = 0
        self._partial_text = ""
        self.phrase_lock = threading.Lock()
        self.phrases = self._new_phrase_tracker()
        self._published_text = ""
        self.model = None

    def _new_phrase_tracker(self) -> PhraseTracker:
        return PhraseTracker(
            sample_rate=SAMPLE_RATE,
            pause_ms=int(self.cfg["audio"].get("phrase_pause_ms", 800)),
            rms_threshold=int(self.cfg["audio"].get("phrase_rms_threshold", 300)),
            noise_ratio=float(self.cfg["audio"].get("phrase_noise_ratio", 2.5)),
            split=str(self.cfg["audio"].get("phrase_split", "punctuation")),
            fallback_ms=int(self.cfg["audio"].get("phrase_fallback_ms", 2500)),
        )

    # ---------- published state ----------
    def _write_files(self, state: str, text: str, session: int) -> None:
        payload = {
            "state": state,
            "text": text,
            "session": session,
            "updated": time.time(),
        }
        try:
            tmp = STATE_JSON.with_name(STATE_JSON.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False))
            tmp.replace(STATE_JSON)
        except OSError:
            pass
        try:
            tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
            tmp.write_text(state)
            tmp.replace(STATE_PATH)
        except OSError:
            pass

    def _publish(self, state: str | None = None, text: str = "", session: int | None = None) -> None:
        with self._pub_lock:
            self._write_files(
                self.state if state is None else state,
                text,
                self.session if session is None else session,
            )

    def _publish_partial(self, session: int, text: str) -> None:
        """Publish live words only for the current, still-recording session."""
        if session != self.session or self.state != "recording":
            return
        with self._pub_lock:
            if session != self.session or self.state != "recording":
                return
            self._write_files("recording", text, session)

    def set_state(self, state: str) -> None:
        self.state = state
        self._publish(state, "")

    def _read_state(self) -> str:
        try:
            return STATE_PATH.read_text().strip()
        except OSError:
            return ""

    def flash_state(self, state: str, seconds: float = 3.0) -> None:
        """Show a transient state in the widget without touching the control state."""
        with self._pub_lock:
            self._flash_seq += 1
            seq = self._flash_seq
            self._write_files(state, "", self.session)

        def revert() -> None:
            with self._pub_lock:
                if seq != self._flash_seq or self.state != "idle":
                    return
                self._write_files("idle", "", self.session)

        threading.Timer(seconds, revert).start()

    # ---------- model ----------
    def load_model(self) -> None:
        import gigaam  # heavy import, keep it inside

        name = self.cfg["model"]["name"]
        device = self.cfg["model"]["device"]
        kwargs = {}
        if device and device != "auto":
            kwargs["device"] = device
        try:
            self.model = gigaam.load_model(name, **kwargs)
        except TypeError:
            self.model = gigaam.load_model(name)
        except RuntimeError as exc:
            if "out of memory" not in str(exc).lower():
                raise
            log.warning("CUDA OOM while loading %s, falling back to CPU", name)
            self.model = gigaam.load_model(name, device="cpu")
        # warm up CUDA kernels so the first real phrase is fast
        try:
            silence = RUNTIME_DIR / "warmup.wav"
            with wave.open(str(silence), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes(b"\x00\x00" * SAMPLE_RATE)
            self.model.transcribe(str(silence))
        except Exception:
            pass

    def _make_stream(self):
        """Wrap the already loaded model; never load a second copy."""
        if self.model is None:
            return None
        try:
            from gigaam.streaming import GigaAMStreaming

            return GigaAMStreaming(
                self.model,
                future_context_ms=STREAM_CONTEXT_MS,
                word_timestamps=True,
            )
        except Exception:
            log.exception("streaming init failed; live preview disabled")
            return None

    # ---------- recording ----------
    def _start_session(self) -> None:
        self.session += 1
        session = self.session
        self.state = "recording"
        self.peak = 0
        self._partial_text = ""
        with self.phrase_lock:
            self.phrases.reset()
            self.phrases = self._new_phrase_tracker()
            self._published_text = ""
        self.audio_path = RUNTIME_DIR / f"rec-{int(time.time() * 1000)}-{session}.wav"
        stream = self._make_stream()
        source = self.cfg["audio"]["source"]
        max_s = int(self.cfg["audio"]["max_seconds"])
        cmd = recorder_command(source, max_s)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.recorder = proc
        self.reader = threading.Thread(
            target=self._reader_loop,
            args=(session, proc, self.audio_path, stream),
            name=f"gigaam-reader-{session}",
            daemon=True,
        )
        self.reader.start()
        self._publish("recording", "", session)
        if self.cfg["feedback"]["sounds"]:
            play("start")
        if self.cfg["feedback"]["notifications"]:
            notify("Слушаю…", "Нажмите хоткей ещё раз, чтобы вставить текст", "media-record", 2000)

    def _reader_loop(self, session: int, proc: subprocess.Popen, path: Path, stream) -> None:
        try:
            if session != self.session:
                return  # cancelled before the reader started: do not create a WAV
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(SAMPLE_RATE)
                # Drain stdout until real EOF: stop/cancel kill ffmpeg first, so this
                # returns after the last buffered ~100 ms has been written to the WAV.
                while True:
                    data = proc.stdout.read(READ_CHUNK_BYTES) if proc.stdout else b""
                    if not data:
                        break
                    self._process_chunk(session, wav, data, stream)
        except Exception:
            log.exception("audio reader failed")
        finally:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            self._discard_audio(session, path)

    def _discard_audio(self, session: int, path: Path | None) -> None:
        """Remove a WAV that belongs to a cancelled generation; never a live one."""
        if path is None or session == self.session:
            return
        path.unlink(missing_ok=True)

    def _process_chunk(self, session: int, wav: wave.Wave_write, data: bytes, stream) -> None:
        """Write one PCM chunk, track its peak, feed the decoder, publish the full text."""
        import numpy as np
        import torch

        if session != self.session:
            return
        if len(data) % 2:
            data = data[:-1]
        if not data:
            return
        wav.writeframes(data)
        samples = np.frombuffer(data, dtype="<i2")
        if samples.size:
            peak = int(np.abs(samples.astype(np.int32)).max())
            if peak > self.peak:
                self.peak = peak
        if stream is None or self.state != "recording":
            return
        with self.phrase_lock:
            completed = self.phrases.observe(samples, self._partial_text)
            floor = self.phrases.noise_floor
        for phrase in completed:
            log.info(
                "phrase %d completed: start=%d end=%d rms_floor=%.0f text_len=%d text=%r",
                phrase.index, phrase.start, phrase.end, floor, len(phrase.text),
                phrase.text[:60],
            )
        waveform = torch.from_numpy(samples.astype(np.float32) / 32768.0)
        try:
            with self.model_lock:
                stream.transcribe_partial(waveform)  # advances the decoder state
                text = stream.current_text()
        except Exception:
            log.exception("streaming step failed")
            return
        if isinstance(text, dict):
            text = text.get("e2e") or next(iter(text.values()))
        text = text.rstrip("\ufffd").rstrip()
        with self.phrase_lock:
            if not text or text == self._partial_text:
                return
            if (self._partial_text and len(text) < len(self._partial_text)
                    and self._partial_text.startswith(text)):
                return  # a shorter prefix must not shrink the plaque
            self._partial_text = text
            if self.phrases.active is None and not self.phrases.completed:
                visible = text
            else:
                visible = self.phrases.visible_text(text)
            if visible == self._published_text:
                return
            self._published_text = visible
            self._publish_partial(session, visible)

    def undo_phrase(self) -> str:
        with self.phrase_lock:
            if self.state != "recording":
                log.info("undo: not_recording")
                return "not_recording"
            session = self.session
            baseline = self._published_text
            current = self.phrases.delete_current(self._partial_text)
            if current is not None:
                visible = self.phrases.visible_text(self._partial_text)
                if visible != baseline:
                    self._published_text = visible
                    self._publish_partial(session, visible)
                    log.info("undo: deleted current phrase %d (%d..%d)",
                             current.index, current.start, current.end)
                    return "deleted"
            deleted = None
            while True:
                phrase = self.phrases.delete_last_completed()
                if phrase is None:
                    break
                deleted = phrase
                visible = self.phrases.visible_text(self._partial_text)
                if visible != baseline:
                    break
                # The decoder was late: the phrase had no text. Keep deleting
                # older completed phrases until the visible text changes.
            if deleted is None and current is not None:
                # The current phrase had no visible text but was still removed.
                visible = self.phrases.visible_text(self._partial_text)
                self._published_text = visible
                self._publish_partial(session, visible)
                log.info("undo: deleted current phrase %d (%d..%d)",
                         current.index, current.start, current.end)
                return "deleted"
            if deleted is None:
                log.info("undo: no_phrase")
                return "no_phrase"
            visible = self.phrases.visible_text(self._partial_text)
            self._published_text = visible
            self._publish_partial(session, visible)
            log.info("undo: deleted phrase %d (%d..%d)",
                     deleted.index, deleted.start, deleted.end)
        return "deleted"

    def _begin_finalize(self) -> None:
        session = self.session
        self.state = "transcribing"
        with self.phrase_lock:
            deleted_ranges = self.phrases.deleted_ranges()
        self._publish("transcribing", "", session)
        if self.cfg["feedback"]["sounds"]:
            play("stop")
        thread = threading.Thread(
            target=self._finalize_session,
            args=(session, self.recorder, self.reader, self.audio_path, deleted_ranges),
            name=f"gigaam-finalize-{session}",
            daemon=True,
        )
        thread.start()

    @staticmethod
    def _stop_ffmpeg(proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            else:
                proc.wait()
        except Exception:
            pass

    def _finish(self, session: int) -> None:
        if session != self.session:
            return
        self.state = "idle"
        self._publish("idle", "", session)

    def _finalize_session(self, session: int, proc, reader, path: Path | None,
                          deleted_ranges=None) -> None:
        edited: Path | None = None
        try:
            self._stop_ffmpeg(proc)
            if reader is not None:
                reader.join(10)
            if session != self.session:
                return  # cancelled while we were stopping
            if reader is not None and reader.is_alive():
                log.error("audio reader still alive; skipping finalize for session %s", session)
                self._finish(session)
                self.flash_state("error")
                if self.cfg["feedback"]["notifications"]:
                    notify("GigaAM: ошибка", "Не удалось корректно закрыть запись", "dialog-error", 4000)
                if self.cfg["feedback"]["sounds"]:
                    play("error")
                return
            if path is None or not path.exists() or path.stat().st_size < 2000:
                self._finish(session)
                self.flash_state("empty")
                if self.cfg["feedback"]["notifications"]:
                    notify("GigaAM", "Запись пустая", "dialog-warning")
                if self.cfg["feedback"]["sounds"]:
                    play("error")
                return
            threshold = int(self.cfg["audio"].get("silence_threshold", 50))
            audio_path = path
            if deleted_ranges:
                edited = path.with_name(path.stem + "-edited.wav")
                try:
                    build_kept_wav(path, edited, deleted_ranges, SAMPLE_RATE, 200)
                except Exception:
                    log.exception("failed to build edited WAV")
                    if session != self.session:
                        return
                    self._finish(session)
                    self.flash_state("error")
                    if self.cfg["feedback"]["notifications"]:
                        notify("GigaAM: ошибка", "Не удалось собрать аудио", "dialog-error", 4000)
                    if self.cfg["feedback"]["sounds"]:
                        play("error")
                    return
                if session != self.session:
                    return  # cancelled while building the edited WAV
                if (not edited.exists() or edited.stat().st_size < 2000
                        or wav_duration(edited) < 0.1):
                    self._finish(session)
                    self.flash_state("empty")
                    if self.cfg["feedback"]["notifications"]:
                        notify("GigaAM", "Ничего не распознано", "dialog-warning")
                    if self.cfg["feedback"]["sounds"]:
                        play("error")
                    return
                if peak_level(edited) < threshold:
                    self._finish(session)
                    self.flash_state("silent")
                    if self.cfg["feedback"]["notifications"]:
                        notify(
                            "Микрофон молчит",
                            "Проверьте источник ввода: Настройки → Звук → Вход",
                            "dialog-warning",
                            4000,
                        )
                    if self.cfg["feedback"]["sounds"]:
                        play("error")
                    return
                audio_path = edited
            elif max(self.peak, peak_level(path)) < threshold:
                self._finish(session)
                self.flash_state("silent")
                if self.cfg["feedback"]["notifications"]:
                    notify(
                        "Микрофон молчит",
                        "Проверьте источник ввода: Настройки → Звук → Вход",
                        "dialog-warning",
                        4000,
                    )
                if self.cfg["feedback"]["sounds"]:
                    play("error")
                return
            try:
                text = self.transcribe_path(str(audio_path)).strip()
            except Exception:
                log.exception("transcription failed")
                if session != self.session:
                    return
                self._finish(session)
                self.flash_state("error")
                if self.cfg["feedback"]["notifications"]:
                    notify("GigaAM: ошибка", "Смотрите journalctl --user -u gigaam-dictate", "dialog-error", 4000)
                if self.cfg["feedback"]["sounds"]:
                    play("error")
                return
            if session != self.session:
                return  # cancelled during recognition
            if not text:
                self._finish(session)
                self.flash_state("empty")
                if self.cfg["feedback"]["notifications"]:
                    notify("GigaAM", "Ничего не распознано", "dialog-warning")
                if self.cfg["feedback"]["sounds"]:
                    play("error")
                return
            log.info("transcribed %r", text[:120])
            self._finish(session)
            if session == self.session:
                self.insert_text(text)
        finally:
            if session == self.session:
                self.recorder = None
                self.reader = None
                self.audio_path = None
            if path is not None:
                path.unlink(missing_ok=True)
            if edited is not None:
                edited.unlink(missing_ok=True)

    def cancel(self) -> str:
        """Stop the session, drop audio and text; never insert or touch the clipboard."""
        with self.lock:
            if self.state == "idle":
                self._publish("idle", "", self.session)
                return "idle"
            self.session += 1  # invalidates reader and finalizer for the old session
            self.state = "idle"
            proc, self.recorder = self.recorder, None
            reader, self.reader = self.reader, None
            path, self.audio_path = self.audio_path, None
            self.peak = 0
            self._publish("idle", "", self.session)
            self._stop_ffmpeg(proc)
            if reader is not None:
                reader.join(5)
            if path is not None:
                path.unlink(missing_ok=True)
            return "cancelled"

    # ---------- text insertion ----------
    def insert_text(self, text: str) -> None:
        if self.cfg["insert"]["append_space"]:
            text += " "
        mode = self.cfg["insert"]["mode"]
        if mode == "type":
            subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "0", "--", text], check=False)
            return
        # clipboard by default: fast and safe for long/unicode text
        subprocess.run(
            ["xclip", "-selection", "clipboard", "-i"],
            input=text.encode("utf-8"),
            check=False,
        )
        if mode == "clipboard":
            return
        time.sleep(self.cfg["insert"].get("clipboard_delay", 0.35))
        paste_keys = self.cfg["insert"].get("paste_keys", "auto")
        if paste_keys == "auto":
            paste_keys = "ctrl+shift+v" if active_window_class() in TERMINAL_CLASSES else "ctrl+v"
        subprocess.run(["xdotool", "key", "--clearmodifiers", paste_keys], check=False)

    # ---------- state machine ----------
    def toggle(self) -> str:
        with self.lock:
            if self.state == "idle":
                try:
                    self._start_session()
                except Exception:
                    log.exception("failed to start recording")
                    self.state = "idle"
                    self._publish("idle", "", self.session)
                    self._stop_ffmpeg(self.recorder)
                    self.recorder = None
                    self.reader = None
                    self.audio_path = None
                    self.flash_state("error")
                    if self.cfg["feedback"]["notifications"]:
                        notify("GigaAM: ошибка", "Не удалось запустить запись", "dialog-error", 4000)
                    if self.cfg["feedback"]["sounds"]:
                        play("error")
                    return "error"
                return "recording"
            if self.state == "recording":
                self._begin_finalize()
                return "transcribing"
            return self.state

    def transcribe_path(self, path: str) -> str:
        # GigaAM's short-form transcribe() rejects audio longer than ~30 s
        with self.model_lock:
            if wav_duration(Path(path)) > 29.0:
                result = self.model.transcribe_longform(path)
                if isinstance(result, dict):
                    result = result.get("e2e") or result.get("raw") or next(iter(result.values()))
                text = " ".join(seg.text for seg in result.segments)
                return " ".join(text.split())
            result = self.model.transcribe(path)
            return result["e2e"].text.strip()

    def transcribe_file(self, path: str, insert: bool = True) -> str:
        if not self.lock.acquire(blocking=False):
            return "busy"
        try:
            if self.state != "idle":
                return "busy"
            text = self.transcribe_path(path)
            log.info("file %s -> %r", path, text[:120])
            if text and insert:
                self.insert_text(text)
            return "inserted" if text and insert else ("empty" if not text else "ok")
        finally:
            self.lock.release()

    def handle(self, request: dict) -> dict:
        cmd = request.get("cmd", "status")
        if cmd == "toggle":
            return {"ok": True, "result": self.toggle()}
        if cmd == "cancel":
            return {"ok": True, "result": self.cancel()}
        if cmd == "undo_phrase":
            return {"ok": True, "result": self.undo_phrase()}
        if cmd == "transcribe":
            path = request.get("path", "")
            if not Path(path).exists():
                return {"ok": False, "error": f"no such file: {path}"}
            return {"ok": True, "result": self.transcribe_file(path, request.get("insert", True))}
        if cmd == "status":
            return {"ok": True, "state": self.state, "session": self.session}
        if cmd == "quit":
            self.request_shutdown()
            return {"ok": True, "result": "bye"}
        return {"ok": False, "error": f"unknown command: {cmd}"}

    def request_shutdown(self) -> None:
        """Signal-safe part: wake the accept loop; cleanup runs later in main()."""
        self._shutdown_event.set()
        server = getattr(self, "server", None)
        if server is not None:
            try:
                server.close()
            except OSError:
                pass

    def shutdown(self) -> None:
        """Stop recording, drop its WAV, publish idle, then leave without os._exit."""
        try:
            with self.lock:
                self.session += 1
                self.state = "idle"
                self._stop.set()
                proc, self.recorder = self.recorder, None
                reader, self.reader = self.reader, None
                path, self.audio_path = self.audio_path, None
                self._publish("idle", "", self.session)
                self._stop_ffmpeg(proc)
                if reader is not None:
                    reader.join(10)
                if path is not None:
                    path.unlink(missing_ok=True)
        except Exception:
            log.exception("shutdown cleanup failed")
        server = getattr(self, "server", None)
        if server is not None:
            try:
                server.close()
            except OSError:
                pass
        PID_PATH.unlink(missing_ok=True)
        SOCK_PATH.unlink(missing_ok=True)

    def serve(self) -> None:
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        cleanup_stale_recordings()
        self.set_state("idle")
        if SOCK_PATH.exists():
            SOCK_PATH.unlink()
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(SOCK_PATH))
        os.chmod(SOCK_PATH, 0o600)
        self.server.listen(8)
        self.server.settimeout(1.0)  # wake regularly so SIGTERM is processed on the main thread
        PID_PATH.write_text(str(os.getpid()))
        self.load_model()
        if self.cfg["feedback"]["notifications"]:
            notify("GigaAM готов", "Нажмите хоткей и говорите", "audio-input-microphone", 1500)
        while not self._shutdown_event.is_set():
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._shutdown_event.is_set():
                    break
                raise
            with conn:
                conn.settimeout(None)
                try:
                    data = conn.recv(65536).decode("utf-8", "replace").strip()
                    request = json.loads(data) if data else {}
                    response = self.handle(request)
                except Exception as exc:  # keep the daemon alive no matter what
                    response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                try:
                    conn.sendall(json.dumps(response, ensure_ascii=False).encode())
                except OSError:
                    pass


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    try:
        daemon = Daemon()
    except ConfigError as exc:
        print(f"gigaam-dictate: {exc}", file=sys.stderr)
        return 2

    def _on_sigterm(_signum, _frame):
        daemon._shutdown_event.set()
        raise ShutdownRequested()

    signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        daemon.serve()
    except (KeyboardInterrupt, ShutdownRequested):
        pass
    finally:
        daemon.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
