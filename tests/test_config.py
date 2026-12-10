#!/usr/bin/env python3
"""Configuration validation, serialization and atomic-write tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
_TMP_ROOT = tempfile.mkdtemp(prefix="gigaam-config-test-")
os.environ["XDG_CONFIG_HOME"] = _TMP_ROOT
sys.path.insert(0, str(PROJECT))

import config  # noqa: E402


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=_TMP_ROOT))
        self.path = self.root / "config.toml"

    def test_missing_file_returns_defaults(self):
        cfg = config.load_config(self.path)
        self.assertEqual(cfg["model"]["name"], "v4_rnnt")
        self.assertEqual(cfg["model"]["device"], "auto")
        self.assertEqual(cfg["audio"]["max_seconds"], 180)
        self.assertEqual(cfg["insert"]["clipboard_delay"], 0.35)
        self.assertIs(cfg["feedback"]["notifications"], True)
        self.assertIs(cfg["insert"]["append_space"], False)

    def test_partial_config_changes_only_that_key(self):
        write_text(self.path, "[audio]\nmax_seconds = 30\n")
        cfg = config.load_config(self.path)
        self.assertEqual(cfg["audio"]["max_seconds"], 30)
        self.assertEqual(cfg["audio"]["silence_threshold"], 50)
        self.assertEqual(cfg["model"]["name"], "v4_rnnt")

    def test_unknown_key_is_reported_with_name(self):
        write_text(self.path, "[audio]\nfoo = 1\n")
        with self.assertRaises(config.ConfigError) as caught:
            config.load_config(self.path)
        message = str(caught.exception)
        self.assertIn("audio.foo", message)
        self.assertIn(str(self.path), message)

    def test_unknown_section_is_reported(self):
        write_text(self.path, "[unknown]\nkey = 1\n")
        with self.assertRaises(config.ConfigError) as caught:
            config.load_config(self.path)
        self.assertIn("unknown", str(caught.exception).lower())

    def test_wrong_types_are_rejected(self):
        for text in (
            '[audio]\nmax_seconds = "180"\n',
            "[audio]\nmax_seconds = true\n",
            "[insert]\nappend_space = 1\n",
        ):
            with self.subTest(text=text):
                write_text(self.path, text)
                with self.assertRaises(config.ConfigError):
                    config.load_config(self.path)

    def test_invalid_insert_mode_is_rejected(self):
        write_text(self.path, '[insert]\nmode = "keyboard"\n')
        with self.assertRaises(config.ConfigError):
            config.load_config(self.path)

    def test_max_seconds_range_is_enforced(self):
        for value in ("4", "601"):
            with self.subTest(value=value):
                write_text(self.path, f"[audio]\nmax_seconds = {value}\n")
                with self.assertRaises(config.ConfigError):
                    config.load_config(self.path)

    def test_set_keeps_other_user_keys(self):
        write_text(self.path, "[audio]\nmax_seconds = 30\n")
        config.set_user_value("insert.mode", "clipboard", self.path)
        user = config.load_user_config(self.path)
        self.assertEqual(user["audio"]["max_seconds"], 30)
        self.assertEqual(user["insert"]["mode"], "clipboard")

    def test_write_json_does_not_add_defaults(self):
        config.write_user_json({"audio": {"max_seconds": 42}}, self.path)
        text = self.path.read_text(encoding="utf-8")
        self.assertNotIn("model", text)
        self.assertNotIn("sounds", text)
        self.assertEqual(config.load_user_config(self.path), {"audio": {"max_seconds": 42}})

    def test_save_is_atomic_and_leaves_no_temp_files(self):
        config.save_user_config({"audio": {"max_seconds": 15}}, self.path)
        self.assertEqual(sorted(item.name for item in self.root.iterdir()), ["config.toml"])

    def test_snapshot_json_has_path_effective_and_user(self):
        write_text(self.path, "[insert]\nappend_space = true\n")
        payload = json.loads(json.dumps(config.snapshot(self.path)))
        self.assertEqual(payload["path"], str(self.path))
        self.assertEqual(payload["user"], {"insert": {"append_space": True}})
        self.assertEqual(payload["effective"]["audio"]["max_seconds"], 180)
        self.assertIs(payload["effective"]["insert"]["append_space"], True)

    def test_invalid_config_is_not_overwritten_by_failed_set(self):
        original = "[audio]\nfoo = 1\n"
        write_text(self.path, original)
        with self.assertRaises(config.ConfigError):
            config.set_user_value("insert.mode", "clipboard", self.path)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_cli_value_parsing_and_validation(self):
        self.assertEqual(config.parse_cli_value("insert.append_space", "YES"), True)
        self.assertEqual(config.parse_cli_value("insert.clipboard_delay", "1.5"), 1.5)
        with self.assertRaises(config.ConfigError):
            config.set_user_value("insert.mode", "typing", self.path)

    def test_integer_float_is_saved_as_float(self):
        config.write_user_json({"insert": {"clipboard_delay": 1}}, self.path)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("clipboard_delay = 1.0", text)
        self.assertIsInstance(config.load_user_config(self.path)["insert"]["clipboard_delay"], float)

    def test_non_finite_float_is_rejected(self):
        for raw in ("nan", "inf", "-inf"):
            with self.subTest(raw=raw):
                with self.assertRaises(config.ConfigError):
                    config.set_user_value("insert.clipboard_delay", raw, self.path)
                self.assertFalse(self.path.exists())

    def test_phrase_noise_ratio_default_and_bounds(self):
        cfg = config.load_config(self.path)
        self.assertEqual(cfg["audio"]["phrase_noise_ratio"], 2.5)
        write_text(self.path, "[audio]\nphrase_noise_ratio = 1.2\n")
        self.assertEqual(config.load_config(self.path)["audio"]["phrase_noise_ratio"], 1.2)
        for value in ("1.1", "10.1"):
            with self.subTest(value=value):
                write_text(self.path, f"[audio]\nphrase_noise_ratio = {value}\n")
                with self.assertRaises(config.ConfigError):
                    config.load_config(self.path)
        write_text(self.path, "[audio]\nphrase_noise_ratio = nan\n")
        with self.assertRaises(config.ConfigError):
            config.load_config(self.path)

    def test_phrase_split_and_fallback_bounds(self):
        cfg = config.load_config(self.path)
        self.assertEqual(cfg["audio"]["phrase_split"], "punctuation")
        self.assertEqual(cfg["audio"]["phrase_fallback_ms"], 2500)
        write_text(self.path, '[audio]\nphrase_split = "pause"\nphrase_fallback_ms = 1000\n')
        cfg = config.load_config(self.path)
        self.assertEqual(cfg["audio"]["phrase_split"], "pause")
        self.assertEqual(cfg["audio"]["phrase_fallback_ms"], 1000)
        write_text(self.path, '[audio]\nphrase_split = "word"\n')
        with self.assertRaises(config.ConfigError):
            config.load_config(self.path)
        for value in ("999", "6001"):
            with self.subTest(value=value):
                write_text(self.path, f"[audio]\nphrase_fallback_ms = {value}\n")
                with self.assertRaises(config.ConfigError):
                    config.load_config(self.path)

    def test_lock_file_is_created_and_released(self):
        if config.fcntl is None:
            self.skipTest("fcntl is not available on this platform")
        config.set_user_value("audio.max_seconds", "30", self.path)
        lock_path = self.path.with_name(self.path.name + ".lock")
        self.assertTrue(lock_path.exists())
        handle = open(lock_path, "a+", encoding="utf-8")
        try:
            config.fcntl.flock(handle.fileno(), config.fcntl.LOCK_EX | config.fcntl.LOCK_NB)
            config.fcntl.flock(handle.fileno(), config.fcntl.LOCK_UN)
        finally:
            handle.close()

    def test_two_process_sets_keep_both_keys(self):
        script = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(PROJECT)!r})\n"
            "import config\n"
            "time.sleep(0.1)\n"
            "config.set_user_value(sys.argv[1], sys.argv[2])\n"
        )
        env = dict(os.environ, XDG_CONFIG_HOME=str(self.root))
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", script, "audio.max_seconds", "30"],
                cwd=str(PROJECT),
                env=env,
            ),
            subprocess.Popen(
                [sys.executable, "-c", script, "insert.mode", "clipboard"],
                cwd=str(PROJECT),
                env=env,
            ),
        ]
        for proc in procs:
            self.assertEqual(proc.wait(timeout=20), 0)
        user = config.load_user_config(self.root / "gigaam-dictation" / "config.toml")
        self.assertEqual(user["audio"]["max_seconds"], 30)
        self.assertEqual(user["insert"]["mode"], "clipboard")


if __name__ == "__main__":
    unittest.main(verbosity=2)
