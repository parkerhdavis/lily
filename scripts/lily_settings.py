#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lily's shared settings, read and written without the GUI.

The desktop app stores its settings in ``settings.json`` under the user's
configuration directory. The CLI reads the same file, so a template library,
agent model, or Ollama Cloud key the attorney saved in the app is available to
every headless command without a second configuration.

The environment still wins for the values a caller deliberately overrides:
``LILY_TEMPLATES``, ``OLLAMA_API_KEY``, and ``LILY_AGENT_MODEL``. Secrets are
never printed by ``config show``; they are reported as set or missing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SETTINGS_FILE = "settings.json"
CONFIG_DIR = "lily"


def settings_path() -> Path:
	"""The shared settings file, respecting ``LILY_SETTINGS`` and XDG."""
	override = os.environ.get("LILY_SETTINGS", "").strip()
	if override:
		return Path(override).expanduser()
	config = os.environ.get("XDG_CONFIG_HOME", "").strip()
	base = Path(config).expanduser() if config else Path.home() / ".config"
	return base / CONFIG_DIR / SETTINGS_FILE


def read_settings() -> dict:
	"""Read the settings object, raising a readable error when it is broken."""
	path = settings_path()
	if not path.is_file():
		return {}
	try:
		value = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError) as error:
		raise ValueError(f"Lily's settings file is not readable: {path}: {error}") from error
	if not isinstance(value, dict):
		raise ValueError(f"Lily's settings file is not a JSON object: {path}")
	return value


def try_read_settings() -> dict:
	"""Read settings for a default, returning an empty object on any failure."""
	try:
		return read_settings()
	except ValueError:
		return {}


def write_settings(settings: dict) -> Path:
	"""Write the settings object atomically with owner-only permissions."""
	path = settings_path()
	path.parent.mkdir(parents=True, exist_ok=True)
	temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
	temporary.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
	os.chmod(temporary, 0o600)
	os.replace(temporary, path)
	return path


def configured_templates_dir() -> Path | None:
	"""The template library the environment or the app's settings names."""
	env = os.environ.get("LILY_TEMPLATES", "").strip()
	if env:
		return Path(env).expanduser()
	value = try_read_settings().get("templates_dir")
	if isinstance(value, str) and value.strip():
		return Path(value).expanduser()
	return None


def configured_api_key() -> str | None:
	"""The Ollama Cloud key, from the environment first and the settings second."""
	env = os.environ.get("OLLAMA_API_KEY", "").strip()
	if env:
		return env
	value = try_read_settings().get("ollama_api_key")
	if isinstance(value, str) and value.strip():
		return value.strip()
	return None


def api_key_source() -> str:
	"""Where the key comes from, without exposing it."""
	if os.environ.get("OLLAMA_API_KEY", "").strip():
		return "environment"
	value = try_read_settings().get("ollama_api_key")
	if isinstance(value, str) and value.strip():
		return "settings"
	return "missing"


def configured_agent_model() -> str | None:
	"""The agent model the environment or the app's settings names."""
	env = os.environ.get("LILY_AGENT_MODEL", "").strip()
	if env:
		return env
	value = try_read_settings().get("agent_model")
	if isinstance(value, str) and value.strip():
		return value.strip()
	return None


def redacted_settings(settings: dict) -> dict:
	"""A settings object safe to print, with the key's presence but not its value."""
	value = dict(settings)
	if isinstance(value.get("ollama_api_key"), str) and value["ollama_api_key"].strip():
		value["ollama_api_key"] = "<set>"
	return value
