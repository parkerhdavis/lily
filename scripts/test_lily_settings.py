# SPDX-License-Identifier: AGPL-3.0-or-later

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import lily_cli
import lily_settings


class SettingsPathTests(unittest.TestCase):
	def test_lily_settings_overrides_the_path(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			path = Path(temporary) / "custom.json"
			with patch.dict(os.environ, {"LILY_SETTINGS": str(path)}):
				self.assertEqual(path, lily_settings.settings_path())

	def test_xdg_config_home_is_respected(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			with patch.dict(
				os.environ,
				{"LILY_SETTINGS": "", "XDG_CONFIG_HOME": temporary},
			):
				self.assertEqual(
					Path(temporary) / "lily" / "settings.json",
					lily_settings.settings_path(),
				)


class SettingsReadWriteTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.root = Path(self.temporary.name)
		self.path = self.root / "settings.json"
		self.environment = patch.dict(
			os.environ,
			{"LILY_SETTINGS": str(self.path)},
		)
		self.environment.start()

	def tearDown(self) -> None:
		self.environment.stop()
		self.temporary.cleanup()

	def test_a_missing_file_reads_as_empty(self) -> None:
		self.assertEqual({}, lily_settings.read_settings())

	def test_a_broken_file_is_a_readable_error(self) -> None:
		self.path.write_text("{not json")
		with self.assertRaisesRegex(ValueError, "not readable"):
			lily_settings.read_settings()

	def test_writing_round_trips_and_is_owner_only(self) -> None:
		written = lily_settings.write_settings({"templates_dir": "/tmp/templates"})
		self.assertEqual(self.path, written)
		self.assertEqual(
			{"templates_dir": "/tmp/templates"},
			json.loads(self.path.read_text()),
		)
		self.assertEqual(0o600, self.path.stat().st_mode & 0o777)

	def test_the_key_is_redacted_but_its_presence_is_kept(self) -> None:
		self.assertEqual(
			{"ollama_api_key": "<set>", "templates_dir": "/tmp/templates"},
			lily_settings.redacted_settings(
				{"ollama_api_key": "secret", "templates_dir": "/tmp/templates"}
			),
		)
		self.assertEqual(
			{"ollama_api_key": None},
			lily_settings.redacted_settings({"ollama_api_key": None}),
		)


class ConfiguredValueTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.root = Path(self.temporary.name)
		self.path = self.root / "settings.json"
		self.environment = patch.dict(
			os.environ,
			{
				"LILY_SETTINGS": str(self.path),
				"OLLAMA_API_KEY": "",
				"LILY_TEMPLATES": "",
				"LILY_AGENT_MODEL": "",
			},
		)
		self.environment.start()

	def tearDown(self) -> None:
		self.environment.stop()
		self.temporary.cleanup()

	def test_the_environment_wins_over_settings(self) -> None:
		lily_settings.write_settings(
			{
				"ollama_api_key": "settings-key",
				"templates_dir": "/settings/templates",
				"agent_model": "settings-model",
			}
		)
		with patch.dict(
			os.environ,
			{
				"OLLAMA_API_KEY": "environment-key",
				"LILY_TEMPLATES": "/environment/templates",
				"LILY_AGENT_MODEL": "environment-model",
			},
		):
			self.assertEqual("environment-key", lily_settings.configured_api_key())
			self.assertEqual(
				Path("/environment/templates"), lily_settings.configured_templates_dir()
			)
			self.assertEqual("environment-model", lily_settings.configured_agent_model())
			self.assertEqual("environment", lily_settings.api_key_source())

	def test_the_settings_file_is_the_fallback(self) -> None:
		lily_settings.write_settings(
			{
				"ollama_api_key": "settings-key",
				"templates_dir": "/settings/templates",
				"agent_model": "settings-model",
			}
		)
		self.assertEqual("settings-key", lily_settings.configured_api_key())
		self.assertEqual(
			Path("/settings/templates"), lily_settings.configured_templates_dir()
		)
		self.assertEqual("settings-model", lily_settings.configured_agent_model())
		self.assertEqual("settings", lily_settings.api_key_source())

	def test_missing_values_are_none(self) -> None:
		self.assertIsNone(lily_settings.configured_api_key())
		self.assertIsNone(lily_settings.configured_templates_dir())
		self.assertIsNone(lily_settings.configured_agent_model())
		self.assertEqual("missing", lily_settings.api_key_source())

	def test_a_broken_settings_file_falls_back_rather_than_crashing(self) -> None:
		self.path.write_text("{not json")
		self.assertIsNone(lily_settings.configured_api_key())
		self.assertIsNone(lily_settings.configured_templates_dir())
		self.assertIsNone(lily_settings.configured_agent_model())


class ConfigCliTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.root = Path(self.temporary.name)
		self.path = self.root / "settings.json"
		self.environment = patch.dict(os.environ, {"LILY_SETTINGS": str(self.path)})
		self.environment.start()

	def tearDown(self) -> None:
		self.environment.stop()
		self.temporary.cleanup()

	def test_show_prints_the_path_and_redacts_the_key(self) -> None:
		lily_settings.write_settings(
			{"ollama_api_key": "secret", "templates_dir": "/tmp/templates"}
		)
		stdout = io.StringIO()
		with contextlib.redirect_stdout(stdout):
			lily_cli.command_config_show(argparse.Namespace())
		value = json.loads(stdout.getvalue())
		self.assertEqual(str(self.path), value["path"])
		self.assertEqual("<set>", value["settings"]["ollama_api_key"])
		self.assertNotIn("secret", stdout.getvalue())

	def test_set_writes_the_templates_key_and_model_and_keeps_other_keys(self) -> None:
		lily_settings.write_settings({"unrelated": 1})
		templates = self.root / "Templates"
		templates.mkdir()
		with contextlib.redirect_stdout(io.StringIO()):
			lily_cli.command_config_set(
				argparse.Namespace(name="templates_dir", value=str(templates))
			)
			lily_cli.command_config_set(
				argparse.Namespace(name="ollama_api_key", value="secret")
			)
			lily_cli.command_config_set(
				argparse.Namespace(name="agent_model", value="test-model")
			)
		value = json.loads(self.path.read_text())
		self.assertEqual(str(templates.resolve()), value["templates_dir"])
		self.assertEqual("secret", value["ollama_api_key"])
		self.assertEqual("test-model", value["agent_model"])
		self.assertEqual(1, value["unrelated"])

	def test_set_refuses_a_missing_template_folder(self) -> None:
		with contextlib.redirect_stderr(io.StringIO()):
			with self.assertRaises(SystemExit) as context:
				lily_cli.command_config_set(
					argparse.Namespace(
						name="templates_dir", value=str(self.root / "Missing")
					)
				)
		self.assertNotEqual(0, context.exception.code)

	def test_the_parser_targets_config_set(self) -> None:
		parsed = lily_cli.build_parser().parse_args(
			["config", "set", "ollama_api_key", "secret"]
		)
		self.assertIs(lily_cli.command_config_set, parsed.func)
		self.assertEqual("ollama_api_key", parsed.name)
		self.assertEqual("secret", parsed.value)


if __name__ == "__main__":
	unittest.main()
