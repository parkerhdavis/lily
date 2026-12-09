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
			["source", "preparation", "engagement", "drafts", "finals", "signed"],
			[step["id"] for step in client_lifecycle.LIFECYCLE],
		)
		self.assertEqual(
			[
				"0 - Source",
				"1 - Preparation",
				"2 - Engagement",
				"3 - Drafts",
				"4 - Finals",
				"5 - Signed",
			],
			list(client_lifecycle.STAGE_DIRS),
		)
		self.assertEqual(
			["organize", "prepare", "engagement", "draft", "finalize", "signed"],
			[step["action"] for step in client_lifecycle.LIFECYCLE],
		)
		for step in client_lifecycle.LIFECYCLE:
			self.assertTrue(step["purpose"].strip())

	def test_the_step_helpers_resolve_inside_the_client(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Client"
			self.assertEqual(client / "0 - Source", client_lifecycle.step_dir(client, "source"))
			self.assertEqual(
				client / "1 - Preparation" / "Questionnaire.pdf",
				client_lifecycle.questionnaire_file(client, "Questionnaire.pdf"),
			)

	def test_the_engagement_letter_is_a_preparation_document(self) -> None:
		self.assertEqual(
			client_lifecycle.PREPARATION_STAGE,
			client_lifecycle.requirement_stage({"stage": "preparation"}),
		)
		self.assertEqual(
			client_lifecycle.DRAFTS_STAGE,
			client_lifecycle.requirement_stage({}),
		)
		self.assertEqual(
			client_lifecycle.DRAFTS_STAGE,
			client_lifecycle.requirement_stage({"stage": "unknown"}),
		)

	def test_an_old_name_is_still_a_stage_name(self) -> None:
		for name in (
			"0 - Setup",
			"0 - Source Files",
			"0 - Information",
			"1 - Questionnaire",
			"1 - Drafts",
			"1 - Engagement",
			"2 - Drafts",
			"2 - Executed Docs",
			"3 - Signed",
			"4 - Signings",
		):
			self.assertTrue(client_lifecycle.is_stage_name(name), name)
		self.assertFalse(client_lifecycle.is_stage_name("Client.lily"))


class ClientFolderPathTests(unittest.TestCase):
	def test_a_questionnaire_anywhere_inside_the_client_finds_the_client(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			client = root / "Example, Client"
			source = client / "0 - Source" / "Correspondence and Notes" / "Old Questionnaire.pdf"
			source.parent.mkdir(parents=True)
			source.write_bytes(b"%PDF-1.4 old")
			self.assertEqual(client.resolve(), client_lifecycle.client_dir_for_path(source))
			root_form = client / "Questionnaire.pdf"
			root_form.write_bytes(b"%PDF-1.4 current")
			self.assertEqual(client.resolve(), client_lifecycle.client_dir_for_path(root_form))
			preparation = client / "1 - Preparation"
			preparation.mkdir()
			prepared = preparation / "Questionnaire - Example.pdf"
			prepared.write_bytes(b"%PDF-1.4 prepared")
			self.assertEqual(client.resolve(), client_lifecycle.client_dir_for_path(prepared))

	def test_a_client_with_only_a_legacy_stage_folder_is_still_found(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Example, Client"
			source = client / "0 - Setup" / "Old Questionnaire.pdf"
			source.parent.mkdir(parents=True)
			source.write_bytes(b"%PDF-1.4 old")
			self.assertEqual(client.resolve(), client_lifecycle.client_dir_for_path(source))

	def test_a_client_record_is_a_marker(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Example, Client"
			client.mkdir()
			(client / "Example, Client.lily").write_text("{}")
			answers = client / "Questionnaire Answers.json"
			answers.write_text("{}")
			self.assertEqual(client.resolve(), client_lifecycle.client_dir_for_path(answers))

	def test_a_loose_questionnaire_has_no_client_folder(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			loose = Path(temporary) / "Old Questionnaire.pdf"
			loose.write_bytes(b"%PDF-1.4 old")
			self.assertIsNone(client_lifecycle.client_dir_for_path(loose))

	def test_a_stage_folder_is_not_itself_a_client_folder(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			stage = Path(temporary) / "0 - Source"
			stage.mkdir()
			self.assertFalse(client_lifecycle.looks_like_client_dir(stage))


class CurrentFileTests(unittest.TestCase):
	def test_the_fixed_questionnaire_is_current(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Client"
			preparation = client / client_lifecycle.PREPARATION_DIR
			preparation.mkdir(parents=True)
			(preparation / "Questionnaire.pdf").write_bytes(b"%PDF")
			current = client_lifecycle.current_questionnaire(client)
			self.assertIsNone(current.problem)
			self.assertEqual(
				preparation / "Questionnaire.pdf", current.path
			)

	def test_a_client_qualified_questionnaire_is_current(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Flanagan, Jessie and Timothy"
			preparation = client / client_lifecycle.PREPARATION_DIR
			preparation.mkdir(parents=True)
			(
				preparation / "Questionnaire - Jessie and Timothy Flanagan.pdf"
			).write_bytes(b"%PDF")
			current = client_lifecycle.current_questionnaire(client)
			self.assertIsNone(current.problem)
			self.assertEqual(
				"Questionnaire - Jessie and Timothy Flanagan.pdf",
				current.path.name,
			)

	def test_two_questionnaires_are_a_conflict(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Client"
			preparation = client / client_lifecycle.PREPARATION_DIR
			preparation.mkdir(parents=True)
			(preparation / "Questionnaire.pdf").write_bytes(b"%PDF")
			(preparation / "Questionnaire - Flanagan.pdf").write_bytes(b"%PDF")
			current = client_lifecycle.current_questionnaire(client)
			self.assertIsNone(current.path)
			self.assertIn("More than one", current.problem)

	def test_the_report_is_found_the_same_way(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			client = Path(temporary) / "Flanagan, Jessie and Timothy"
			preparation = client / client_lifecycle.PREPARATION_DIR
			preparation.mkdir(parents=True)
			(
				preparation / "Conversion Report - Jessie and Timothy Flanagan.md"
			).write_text("# report")
			current = client_lifecycle.current_report(client)
			self.assertIsNone(current.problem)
			self.assertEqual(
				"Conversion Report - Jessie and Timothy Flanagan.md",
				current.path.name,
			)

	def test_a_status_and_stage_are_mapped_for_each_document(self) -> None:
		self.assertEqual(
			(client_lifecycle.DRAFTS_DIR, " (draft)"),
			client_lifecycle.target_stage_and_status(
				client_lifecycle.DRAFTS_DIR, "Will - Client (review).docx"
			),
		)
		self.assertEqual(
			(client_lifecycle.FINALS_DIR, " (ready)"),
			client_lifecycle.target_stage_and_status(
				client_lifecycle.DRAFTS_DIR, "Will - Client (ready).pdf"
			),
		)
		self.assertEqual(
			(client_lifecycle.PREPARATION_DIR, " (ready)"),
			client_lifecycle.target_stage_and_status(
				client_lifecycle.PREPARATION_DIR,
				"Engagement Letter - Client (ready).pdf",
			),
		)
		self.assertEqual(
			(client_lifecycle.ENGAGEMENT_DIR, " (signed)"),
			client_lifecycle.target_stage_and_status(
				client_lifecycle.ENGAGEMENT_DIR,
				"Engagement Letter - Client.pdf",
			),
		)
		self.assertIsNone(
			client_lifecycle.target_stage_and_status(
				client_lifecycle.ENGAGEMENT_DIR, "Payment receipt.pdf"
			)
		)

	def test_the_preparation_working_set_is_one_name_check(self) -> None:
		self.assertTrue(
			client_lifecycle.is_preparation_file(
				"Questionnaire - Jessie and Timothy Flanagan.pdf"
			)
		)
		self.assertTrue(
			client_lifecycle.is_preparation_file(
				"Conversion Report - Flanagan.md"
			)
		)
		self.assertTrue(
			client_lifecycle.is_preparation_file("Questionnaire Answers.json")
		)
		self.assertFalse(client_lifecycle.is_preparation_file("Flanagan Deed.pdf"))


if __name__ == "__main__":
	unittest.main()
