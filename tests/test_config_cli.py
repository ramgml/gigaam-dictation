#!/usr/bin/env python3
"""End-to-end tests for ``dictate config`` and daemon config errors."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent


class ConfigCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gigaam-cli-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = self.tmp / "gigaam-dictation" / "config.toml"
        self.env = dict(os.environ, XDG_CONFIG_HOME=str(self.tmp))

    def run_config(self, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(PROJECT / "dictate"), "config", *args],
            capture_output=True,
            text=True,
            input=input_text,
            env=self.env,
            timeout=20,
        )

    def write_config(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text, encoding="utf-8")

    def read_toml(self) -> dict:
        return tomllib.loads(self.path.read_text(encoding="utf-8"))

    def test_path_points_into_temp_config_home(self):
        result = self.run_config("path")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), str(self.path))
        self.assertTrue(result.stdout.strip().startswith(str(self.tmp)))

    def test_show_json_returns_path_effective_and_user(self):
        result = self.run_config("show", "--json")
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["path"], str(self.path))
        self.assertEqual(payload["user"], {})
        effective = payload["effective"]
        self.assertEqual(effective["model"]["name"], "v4_rnnt")
        self.assertEqual(effective["audio"]["max_seconds"], 180)
        self.assertEqual(effective["insert"]["clipboard_delay"], 0.35)
        self.assertIs(effective["feedback"]["notifications"], True)

    def test_check_without_file_is_ok(self):
        result = self.run_config("check")
        self.assertEqual(result.returncode, 0)
        self.assertIn("ok", result.stdout)

    def test_check_reports_unknown_key(self):
        self.write_config("[audio]\nfoo = 1\n")
        result = self.run_config("check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("audio.foo", result.stderr)

    def test_set_keeps_other_keys(self):
        self.write_config('[insert]\nmode = "clipboard"\n')
        result = self.run_config("set", "audio.max_seconds", "30")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = self.read_toml()
        self.assertEqual(data["audio"]["max_seconds"], 30)
        self.assertEqual(data["insert"]["mode"], "clipboard")

    def test_set_invalid_mode_does_not_touch_file(self):
        original = '[audio]\nmax_seconds = 30\n'
        self.write_config(original)
        result = self.run_config("set", "insert.mode", "typing")
        self.assertEqual(result.returncode, 1)
        self.assertIn("insert.mode", result.stderr)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_write_json_saves_only_given_keys(self):
        result = self.run_config(
            "write", "--json", input_text='{"insert": {"mode": "type"}}'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = self.read_toml()
        self.assertEqual(list(data), ["insert"])
        self.assertEqual(data["insert"], {"mode": "type"})

    def test_write_json_invalid_value_does_not_touch_file(self):
        original = "[audio]\nmax_seconds = 30\n"
        self.write_config(original)
        result = self.run_config(
            "write", "--json", input_text='{"audio": {"max_seconds": 4}}'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("audio.max_seconds", result.stderr)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_write_json_integer_float_is_saved_as_float(self):
        result = self.run_config(
            "write", "--json", input_text='{"insert": {"clipboard_delay": 1}}'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("clipboard_delay = 1.0", self.path.read_text(encoding="utf-8"))
        self.assertEqual(self.read_toml()["insert"]["clipboard_delay"], 1.0)

    def test_set_nan_is_rejected(self):
        original = "[audio]\nmax_seconds = 30\n"
        self.write_config(original)
        result = self.run_config("set", "insert.clipboard_delay", "nan")
        self.assertEqual(result.returncode, 1)
        self.assertIn("finite", result.stderr)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_write_json_nan_is_rejected(self):
        original = "[audio]\nmax_seconds = 30\n"
        self.write_config(original)
        result = self.run_config(
            "write", "--json", input_text='{"insert": {"clipboard_delay": NaN}}'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("finite", result.stderr)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_empty_xdg_config_home_uses_home(self):
        home = self.tmp / "home"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME="")
        result = subprocess.run(
            [sys.executable, str(PROJECT / "dictate"), "config", "path"],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            str(home / ".config" / "gigaam-dictation" / "config.toml"),
        )


class DaemonConfigErrorTest(unittest.TestCase):
    def test_invalid_config_exits_before_creating_socket(self):
        tmp = Path(tempfile.mkdtemp(prefix="gigaam-daemon-test-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        config_dir = tmp / "gigaam-dictation"
        config_dir.mkdir()
        (config_dir / "config.toml").write_text("[audio]\nfoo = 1\n", encoding="utf-8")
        runtime = tmp / "runtime"
        runtime.mkdir()
        env = dict(
            os.environ,
            XDG_CONFIG_HOME=str(tmp),
            XDG_RUNTIME_DIR=str(runtime),
        )
        result = subprocess.run(
            [sys.executable, str(PROJECT / "daemon.py")],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("audio.foo", result.stderr)
        self.assertFalse((runtime / "gigaam-dictation" / "daemon.sock").exists())


class UndoCliTest(unittest.TestCase):
    def test_undo_without_daemon_does_not_start_it(self):
        tmp = Path(tempfile.mkdtemp(prefix="gigaam-undo-cli-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        runtime = tmp / "runtime"
        runtime.mkdir()
        env = dict(
            os.environ,
            XDG_CONFIG_HOME=str(tmp),
            XDG_RUNTIME_DIR=str(runtime),
        )
        result = subprocess.run(
            [sys.executable, str(PROJECT / "dictate"), "undo"],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip(), "not running")
        self.assertFalse((runtime / "gigaam-dictation" / "daemon.sock").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
