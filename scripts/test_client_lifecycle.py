# SPDX-License-Identifier: AGPL-3.0-or-later
"""The client lifecycle is one ordered list of folders, steps, and actions."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import client_lifecycle


class LifecycleTests(unittest.TestCase):
	def test_every_step_names_its_folder_and_its_action(self) -> None:
		self.assertEqual(
			["setup", "questionnaire", "engagement", "drafts", "signings"],
			[step["id"] for step in client_lifecycle.LIFECYCLE],
		)
		self.assertEqual(
			[
				"0 - Setup",
				"1 - Questionnaire",
				"2 - Engagement",
				"3 - Drafts",
				"4 - Signings",
			],
			list(client_lifecycle.STAGE_DIRS),
		)
		self.assertEqual(
			["organize", "questionnaire", "engagement", "draft", "signings"],
			[step["action"] for step in client_lifecycle.LIFECYCLE],
		)
		for step in client_lifecycle.LIFECYCLE:
			self.assertTrue(step["purpose"].strip())

	def test_the_step_helpers_resolve_inside_the_client(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Client"
			self.assertEqual(client / "0 - Setup", client_lifecycle.step_dir(client, "setup"))
			self.assertEqual(
				client / "1 - Questionnaire" / "Questionnaire.pdf",
				client_lifecycle.questionnaire_file(client, "Questionnaire.pdf"),
			)

	def test_an_old_name_is_still_a_stage_name(self) -> None:
		for name in (
			"0 - Source Files",
			"0 - Information",
			"1 - Drafts",
			"1 - Engagement",
			"2 - Drafts",
			"2 - Executed Docs",
			"3 - Signed",
		):
			self.assertTrue(client_lifecycle.is_stage_name(name), name)
		self.assertFalse(client_lifecycle.is_stage_name("Client.lily"))
