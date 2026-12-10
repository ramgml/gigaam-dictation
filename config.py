"""Validated configuration for the GigaAM dictation daemon and CLI."""

from __future__ import annotations

import contextlib
import copy
import json
import math
import os
import tempfile
import tomllib
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Unix platforms
    fcntl = None

APP = "gigaam-dictation"
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
CONFIG_PATH = CONFIG_HOME / APP / "config.toml"


class ConfigError(Exception):
    """Invalid configuration; the message names the file and the key."""


SPECS: dict[str, dict[str, dict[str, Any]]] = {
    "model": {
        "name": {
            "type": "str",
            "default": "v4_rnnt",
            "choices": ("v4_rnnt", "v4_ctc", "multilingual_v2_rnnt"),
        },
        "device": {
            "type": "str",
            "default": "auto",
            "choices": ("auto", "cuda", "cpu"),
        },
    },
    "audio": {
        "source": {"type": "str", "default": "default", "non_empty": True},
        "max_seconds": {"type": "int", "default": 180, "min": 5, "max": 600},
        "silence_threshold": {"type": "int", "default": 50, "min": 0, "max": 32767},
        "phrase_pause_ms": {"type": "int", "default": 800, "min": 300, "max": 3000},
        "phrase_rms_threshold": {
            "type": "int",
            "default": 300,
            "min": 0,
            "max": 32767,
        },
        "phrase_noise_ratio": {
            "type": "float",
            "default": 2.5,
            "min": 1.2,
            "max": 10.0,
        },
        "phrase_split": {
            "type": "str",
            "default": "punctuation",
            "choices": ("punctuation", "pause"),
        },
        "phrase_fallback_ms": {
            "type": "int",
            "default": 2500,
            "min": 1000,
            "max": 6000,
        },
    },
    "insert": {
        "mode": {
            "type": "str",
            "default": "paste",
            "choices": ("paste", "type", "clipboard"),
        },
        "paste_keys": {
            "type": "str",
            "default": "auto",
            "choices": ("auto", "ctrl+v", "ctrl+shift+v"),
        },
        "clipboard_delay": {"type": "float", "default": 0.35, "min": 0.0, "max": 5.0},
        "append_space": {"type": "bool", "default": False},
    },
    "feedback": {
        "notifications": {"type": "bool", "default": True},
        "sounds": {"type": "bool", "default": True},
    },
}


def key_spec(key: str) -> dict[str, Any]:
    section, _, name = key.partition(".")
    if not section or not name or section not in SPECS or name not in SPECS[section]:
        raise ConfigError(f"unknown key '{key}'")
    return SPECS[section][name]


def default_config() -> dict[str, dict[str, Any]]:
    return {
        section: {key: spec["default"] for key, spec in specs.items()}
        for section, specs in SPECS.items()
    }


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "string"
    return type(value).__name__


def _check_value(path: Path, section: str, key: str, spec: dict[str, Any], value: Any) -> Any:
    full = f"{section}.{key}"
    kind = spec["type"]
    if kind == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{path}: {full} must be a boolean, got {_type_name(value)}")
    elif kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{path}: {full} must be an integer, got {_type_name(value)}")
    elif kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{path}: {full} must be a number, got {_type_name(value)}")
        value = float(value)
        if not math.isfinite(value):
            raise ConfigError(f"{path}: {full} must be a finite number, got {value!r}")
    elif kind == "str":
        if not isinstance(value, str):
            raise ConfigError(f"{path}: {full} must be a string, got {_type_name(value)}")
        if spec.get("non_empty") and not value.strip():
            raise ConfigError(f"{path}: {full} must not be empty")

    choices = spec.get("choices")
    if choices is not None and value not in choices:
        allowed = ", ".join(repr(item) for item in choices)
        raise ConfigError(f"{path}: {full} must be one of {allowed}, got {value!r}")

    if "min" in spec or "max" in spec:
        low = spec.get("min")
        high = spec.get("max")
        if (low is not None and value < low) or (high is not None and value > high):
            raise ConfigError(
                f"{path}: {full} must be between {low} and {high}, got {value!r}"
            )
    return value


def _validate_table(path: Path, raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top-level TOML value must be a table")
    user: dict[str, dict[str, Any]] = {}
    for section, table in raw.items():
        if section not in SPECS:
            raise ConfigError(f"{path}: unknown section '{section}'")
        if not isinstance(table, dict):
            raise ConfigError(f"{path}: section '{section}' must be a table")
        values: dict[str, Any] = {}
        for key, value in table.items():
            if key not in SPECS[section]:
                raise ConfigError(f"{path}: unknown key '{section}.{key}'")
            values[key] = _check_value(path, section, key, SPECS[section][key], value)
        user[section] = values
    return user


def load_user_config(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read and validate only the keys explicitly present in the user file."""
    path = Path(path) if path is not None else CONFIG_PATH
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read config: {exc}") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc
    return _validate_table(path, data)


def effective_config(user: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    merged = default_config()
    for section, values in user.items():
        merged[section].update(values)
    return merged


def load_config(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return defaults merged with the validated user file."""
    return effective_config(load_user_config(path))


def snapshot(path: Path | None = None) -> dict[str, Any]:
    path = Path(path) if path is not None else CONFIG_PATH
    user = load_user_config(path)
    return {"path": str(path), "effective": effective_config(user), "user": user}


def _format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(value, ensure_ascii=False)


def serialize_toml(user: dict[str, dict[str, Any]]) -> str:
    lines: list[str] = []
    for section, specs in SPECS.items():
        table = user.get(section)
        if not table:
            continue
        lines.append(f"[{section}]")
        for key in specs:
            if key in table:
                lines.append(f"{key} = {_format_value(table[key])}")
        lines.append("")
    return "\n".join(lines)


def save_user_config(user: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    """Validate and atomically replace the user config file."""
    path = Path(path) if path is not None else CONFIG_PATH
    validated = _validate_table(path, user)
    text = serialize_toml(validated)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def _config_lock(path: Path):
    """Serialize read-modify-write cycles across processes.

    The lock lives in ``<config>.lock`` and is intentionally kept on disk.
    On platforms without :mod:`fcntl` this degrades to a no-op.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def parse_cli_value(key: str, raw: str) -> Any:
    spec = key_spec(key)
    kind = spec["type"]
    try:
        if kind == "bool":
            lowered = raw.strip().lower()
            if lowered in ("true", "1", "yes"):
                return True
            if lowered in ("false", "0", "no"):
                return False
            raise ConfigError(
                f"{key} must be a boolean: true/false/1/0/yes/no, got {raw!r}"
            )
        if kind == "int":
            return int(raw)
        if kind == "float":
            return float(raw)
        return raw
    except ValueError as exc:
        raise ConfigError(f"{key} has an invalid {kind} value: {raw!r}") from exc


def set_user_value(key: str, raw: str, path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Set one key on top of existing user overrides, then save atomically."""
    path = Path(path) if path is not None else CONFIG_PATH
    try:
        section, _, name = key.partition(".")
        spec = key_spec(key)
        value = parse_cli_value(key, raw)
        with _config_lock(path):
            checked = _check_value(path, section, name, spec, value)
            user = load_user_config(path)
            user.setdefault(section, {})[name] = checked
            save_user_config(user, path)
    except ConfigError as exc:
        if str(path) in str(exc):
            raise
        raise ConfigError(f"{path}: {exc}") from exc
    return user


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for section, values in patch.items():
        if section not in SPECS:
            raise ConfigError(f"unknown section '{section}'")
        if not isinstance(values, dict):
            raise ConfigError(f"section '{section}' must be an object")
        target = merged.setdefault(section, {})
        for key, value in values.items():
            if key not in SPECS[section]:
                raise ConfigError(f"unknown key '{section}.{key}'")
            target[key] = value
    return merged


def write_user_json(data: dict[str, Any], path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Merge a partial JSON config over existing user keys and save only given keys."""
    if not isinstance(data, dict):
        raise ConfigError("JSON config must be an object")
    path = Path(path) if path is not None else CONFIG_PATH
    with _config_lock(path):
        user = load_user_config(path)
        try:
            merged = _deep_merge(user, data)
        except ConfigError as exc:
            if str(path) in str(exc):
                raise
            raise ConfigError(f"{path}: {exc}") from exc
        save_user_config(merged, path)
    return merged


def format_effective(effective: dict[str, dict[str, Any]]) -> str:
    lines: list[str] = []
    for section, specs in SPECS.items():
        if lines:
            lines.append("")
        lines.append(f"[{section}]")
        for key in specs:
            lines.append(f"{key} = {_format_value(effective[section][key])}")
    return "\n".join(lines)
