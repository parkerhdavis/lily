# SPDX-License-Identifier: AGPL-3.0-or-later

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import draft_workflow
import lily_cli


def sample_record() -> dict:
	return {
		"lily_type": "client",
		"variables": {
			"Client First Name": "Stephan",
			"Client Last Name": "Brezina",
			"Client Full Name": "Stephan Brezina",
			"Client County": "El Paso",
		},
		"co_client": {"first_name": "Dawn", "last_name": "Martinez"},
		"client_roles": {"a": {}, "b": {}},
		"required_documents": [
			{
				"template_rel_path": "01 - Engagement and Cover Letters/Engagement Letter Template.docx",
				"proposed_filename": "Engagement Letter - Stephan Brezina and Dawn Martinez.docx",
				"draft_ready": True,
				"stage": "preparation",
			},
			{
				"template_rel_path": "03 - Will Templates/Pour Over Will Template.docx",
				"proposed_filename": "Pour Over Will - Stephan Brezina.docx",
				"client_key": "a",
				"draft_ready": True,
				"stage": "drafts",
			},
			{
				"template_rel_path": "03 - Will Templates/Pour Over Will Template.docx",
				"proposed_filename": "Pour Over Will - Dawn Martinez.docx",
				"client_key": "b",
				"draft_ready": True,
				"stage": "drafts",
			},
			{
				"template_rel_path": "02 - Power of Attorney and Medical Templates/Living Will Template.docx",
				"proposed_filename": "Living Will - Stephan Brezina.docx",
				"client_key": "a",
				"draft_ready": True,
				"stage": "drafts",
			},
			{
				"template_rel_path": "02 - Power of Attorney and Medical Templates/Living Will Template.docx",
				"proposed_filename": "Living Will - Dawn Martinez.docx",
				"client_key": "b",
				"draft_ready": True,
				"stage": "drafts",
			},
			{
				"template_rel_path": "04 - Trust Templates/Trust Agreement Template.docx",
				"proposed_filename": "Trust Agreement - Stephan Brezina and Dawn Martinez.docx",
				"draft_ready": True,
				"stage": "drafts",
			},
		],
	}


def record_importer(record: dict):
	def importer(questionnaire: Path, output_dir: Path) -> Path:
		output_dir = Path(output_dir)
		output_dir.mkdir(parents=True, exist_ok=True)
		path = output_dir / "client-record.lily"
		path.write_text(json.dumps(record) + "\n")
		return path

	return importer


def draft_runner(
	commands: list,
	*,
	fail_stem: str | None = None,
	guidance_seen: list[str] | None = None,
):
	def run(command, environment, timeout):
		commands.append(list(command))
		base = Path(command[command.index("--base") + 1])
		output = Path(command[command.index("--output-dir") + 1])
		if fail_stem and base.stem == fail_stem:
			return subprocess.CompletedProcess(command, 1, "", "the drafting agent failed")
		output.mkdir(parents=True, exist_ok=True)
		(output / "review-copy.docx").write_bytes(b"tracked review copy")
		(output / "review-copy.json").write_text("{}\n")
		(output / "summary.md").write_text("The document is complete.\n")
		(output / "flags.json").write_text(
			json.dumps([{"severity": "warning", "message": "Confirm this clause."}])
		)
		if guidance_seen is not None:
			guidance = Path(command[command.index("--guidance") + 1])
			guidance_seen.append(guidance.read_text(encoding="utf-8"))
		return subprocess.CompletedProcess(command, 0, "", "")

	return run


class DocumentNameTests(unittest.TestCase):
	def test_common_names_normalize_to_the_template_stem(self) -> None:
		self.assertEqual("last will", draft_workflow.normalize_document_name("Last Will and Testament"))
		self.assertEqual("living will", draft_workflow.normalize_document_name("Colorado Advanced Health Care Directive"))
		self.assertEqual("gpoa", draft_workflow.normalize_document_name("General Power of Attorney"))
		self.assertEqual("hpoa", draft_workflow.normalize_document_name("Durable Power of Attorney for Health Care"))
		self.assertEqual("trust agreement", draft_workflow.normalize_document_name("Revocable Trust"))
		self.assertEqual("pour over will", draft_workflow.normalize_document_name("Pour-Over Will"))

	def test_the_catalog_carries_the_document_name_and_client_key(self) -> None:
		rows = draft_workflow.catalog(sample_record())
		will = next(row for row in rows if row["document"] == "Pour Over Will")
		self.assertEqual("a", will["client_key"])
		self.assertIn("pour over will", will["names"])


class SelectionTests(unittest.TestCase):
	def test_a_per_client_document_selects_one_row_per_client(self) -> None:
		rows = draft_workflow.select_requirements(sample_record(), ["Pour Over Will"])
		self.assertEqual(["a", "b"], [row["client_key"] for row in rows])
		self.assertEqual(
			["Pour Over Will - Stephan Brezina", "Pour Over Will - Dawn Martinez"],
			[row["document"] + " - " + row["proposed_filename"].split(" - ", 1)[1].removesuffix(".docx") for row in rows],
		)

	def test_two_documents_select_both_copies_of_each(self) -> None:
		rows = draft_workflow.select_requirements(
			sample_record(), ["Pour Over Will", "Living Will"]
		)
		self.assertEqual(4, len(rows))
		self.assertEqual({"a", "b"}, {row["client_key"] for row in rows})

	def test_last_will_and_testament_matches_the_last_will_template(self) -> None:
		record = {
			"lily_type": "client",
			"required_documents": [
				{
					"template_rel_path": "03 - Will Templates/Last Will and Testament Template.docx",
					"proposed_filename": "Last Will - Alex Example.docx",
					"client_key": "a",
					"stage": "drafts",
				}
			],
		}
		rows = draft_workflow.select_requirements(record, ["Last Will and Testament"])
		self.assertEqual(1, len(rows))
		self.assertEqual("Last Will", rows[0]["document"])

	def test_a_joint_document_selects_one_row(self) -> None:
		rows = draft_workflow.select_requirements(sample_record(), ["Trust"])
		self.assertEqual(1, len(rows))
		self.assertIsNone(rows[0]["client_key"])

	def test_the_default_selection_excludes_the_engagement_letter(self) -> None:
		rows = draft_workflow.select_requirements(sample_record())
		self.assertNotIn("Engagement Letter", [row["document"] for row in rows])

	def test_the_engagement_letter_is_sent_to_its_own_stage_command(self) -> None:
		with self.assertRaises(ValueError) as context:
			draft_workflow.select_requirements(sample_record(), ["Engagement Letter"])
		self.assertIn("client draft --stage preparation", str(context.exception))

	def test_a_client_filter_keeps_only_that_client(self) -> None:
		rows = draft_workflow.select_requirements(
			sample_record(), ["Pour Over Will"], clients=["Dawn"]
		)
		self.assertEqual(1, len(rows))
		self.assertEqual("b", rows[0]["client_key"])

	def test_a_client_filter_keeps_a_joint_document(self) -> None:
		rows = draft_workflow.select_requirements(
			sample_record(), ["Trust"], clients=["Dawn"]
		)
		self.assertEqual(1, len(rows))
		self.assertIsNone(rows[0]["client_key"])

	def test_an_unknown_document_names_the_available_documents(self) -> None:
		with self.assertRaises(ValueError) as context:
			draft_workflow.select_requirements(sample_record(), ["Deed"])
		self.assertIn("Pour Over Will", str(context.exception))
		self.assertIn("Trust Agreement", str(context.exception))

	def test_an_unknown_client_names_the_available_clients(self) -> None:
		with self.assertRaises(ValueError) as context:
			draft_workflow.select_requirements(
				sample_record(), ["Pour Over Will"], clients=["Nobody"]
			)
		self.assertIn("Stephan Brezina", str(context.exception))
		self.assertIn("Dawn Martinez", str(context.exception))

	def test_a_not_ready_document_is_held_unless_forced(self) -> None:
		record = sample_record()
		will = next(
			item
			for item in record["required_documents"]
			if item.get("proposed_filename") == "Pour Over Will - Stephan Brezina.docx"
		)
		will["draft_ready"] = False
		will["notes"] = "A backup is missing."
		held = draft_workflow.select_requirements(record, ["Pour Over Will"])
		self.assertEqual("A backup is missing.", held[0]["hold"])
		forced = draft_workflow.select_requirements(record, ["Pour Over Will"], force=True)
		self.assertNotIn("hold", forced[0])


class GuidanceTests(unittest.TestCase):
	def test_client_b_guidance_points_at_the_co_client_record(self) -> None:
		record = sample_record()
		row = draft_workflow.select_requirements(record, ["Pour Over Will"], clients=["B"])[0]
		text = draft_workflow.guidance_text(record, row, "/tmp/questionnaire.pdf")
		self.assertIn("Client B", text)
		self.assertIn("co_client", text)
		self.assertIn("client_roles.b", text)
		self.assertIn("spouse", text)
		self.assertIn("variables", text)

	def test_client_a_guidance_points_at_the_client_a_record(self) -> None:
		record = sample_record()
		row = draft_workflow.select_requirements(record, ["Pour Over Will"], clients=["A"])[0]
		text = draft_workflow.guidance_text(record, row, "/tmp/questionnaire.pdf")
		self.assertIn("Client A", text)
		self.assertIn("variables", text)
		self.assertIn("client_roles.a", text)

	def test_joint_guidance_names_both_records(self) -> None:
		record = sample_record()
		row = draft_workflow.select_requirements(record, ["Trust"])[0]
		text = draft_workflow.guidance_text(record, row, "/tmp/questionnaire.pdf")
		self.assertIn("joint", text)
		self.assertIn("variables", text)
		self.assertIn("co_client", text)


class DestinationTests(unittest.TestCase):
	def test_the_draft_gets_the_client_name_and_status_marker(self) -> None:
		record = sample_record()
		row = draft_workflow.select_requirements(record, ["Pour Over Will"], clients=["B"])[0]
		self.assertEqual(
			"Pour Over Will - Dawn Martinez (draft).docx",
			draft_workflow.destination_filename(record, row),
		)


class DraftRunTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.root = Path(self.temporary.name)
		self.client = self.root / "Client, Example"
		self.preparation = self.client / "1 - Preparation"
		self.preparation.mkdir(parents=True)
		self.questionnaire = self.preparation / "Questionnaire - Example.pdf"
		self.questionnaire.write_bytes(b"%PDF-1.4 questionnaire")
		self.templates = self.root / "Templates"
		for relative in (
			"03 - Will Templates/Pour Over Will Template.docx",
			"02 - Power of Attorney and Medical Templates/Living Will Template.docx",
			"04 - Trust Templates/Trust Agreement Template.docx",
		):
			path = self.templates / relative
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_bytes(b"template")
		self.run_root = self.root / "run"

	def tearDown(self) -> None:
		self.temporary.cleanup()

	def test_the_default_output_is_the_client_drafts_folder(self) -> None:
		commands: list = []
		result = draft_workflow.draft(
			self.questionnaire,
			self.templates,
			documents=["Pour Over Will"],
			no_sync=True,
			run_root=self.run_root,
			record_importer=record_importer(sample_record()),
			runner=draft_runner(commands),
		)
		self.assertEqual("drafted", result["status"])
		self.assertEqual(str(self.client / "3 - Drafts"), result["output_dir"])
		self.assertEqual(2, len(result["documents"]))
		self.assertTrue((self.client / "3 - Drafts" / "Pour Over Will - Stephan Brezina (draft).docx").is_file())
		self.assertTrue((self.client / "3 - Drafts" / "Pour Over Will - Dawn Martinez (draft).docx").is_file())
		self.assertTrue((self.client / "3 - Drafts" / "Review Notes.md").is_file())

	def test_a_questionnaire_in_the_client_root_still_defaults_to_drafts(self) -> None:
		root_form = self.client / "Questionnaire.pdf"
		root_form.write_bytes(b"%PDF-1.4 questionnaire")
		commands: list = []
		result = draft_workflow.draft(
			root_form,
			self.templates,
			documents=["Pour Over Will"],
			no_sync=True,
			run_root=self.run_root,
			record_importer=record_importer(sample_record()),
			runner=draft_runner(commands),
		)
		self.assertEqual("drafted", result["status"])
		self.assertEqual(str(self.client / "3 - Drafts"), result["output_dir"])

	def test_the_plan_lists_the_documents_without_drafting(self) -> None:
		commands: list = []
		result = draft_workflow.draft(
			self.questionnaire,
			self.templates,
			documents=["Pour Over Will", "Living Will"],
			no_sync=True,
			plan_only=True,
			run_root=self.run_root,
			record_importer=record_importer(sample_record()),
			runner=draft_runner(commands),
		)
		self.assertEqual("ready_to_draft", result["status"])
		self.assertEqual(4, len(result["documents"]))
		self.assertEqual([], commands)
		self.assertTrue(all(row["status"] == "ready" for row in result["documents"]))
		self.assertFalse((self.client / "3 - Drafts" / "Pour Over Will - Stephan Brezina (draft).docx").exists())

	def test_the_drafting_command_carries_the_template_and_guidance(self) -> None:
		commands: list = []
		guidance_seen: list[str] = []
		result = draft_workflow.draft(
			self.questionnaire,
			self.templates,
			documents=["Living Will"],
			no_sync=True,
			run_root=self.run_root,
			record_importer=record_importer(sample_record()),
			runner=draft_runner(commands, guidance_seen=guidance_seen),
		)
		self.assertEqual("drafted", result["status"])
		self.assertEqual(2, len(commands))
		self.assertIn("Living Will Template.docx", commands[0][commands[0].index("--base") + 1])
		self.assertIn("client_roles.a", guidance_seen[0])
		self.assertIn("co_client", guidance_seen[1])
		self.assertEqual(2, len(result["documents"]))
		self.assertTrue(all(row["flags"] for row in result["documents"]))

	def test_one_failed_document_does_not_stop_the_other(self) -> None:
		result = draft_workflow.draft(
			self.questionnaire,
			self.templates,
			documents=["Pour Over Will"],
			no_sync=True,
			run_root=self.run_root,
			record_importer=record_importer(sample_record()),
			runner=draft_runner([], fail_stem="Pour Over Will Template"),
		)
		self.assertEqual("failed", result["status"])
		self.assertEqual(2, len(result["documents"]))
		self.assertTrue(all(row["status"] == "failed" for row in result["documents"]))

	def test_an_existing_draft_is_not_replaced_without_force(self) -> None:
		output = self.client / "3 - Drafts"
		output.mkdir(parents=True)
		existing = output / "Pour Over Will - Stephan Brezina (draft).docx"
		existing.write_bytes(b"already reviewed")
		commands: list = []
		result = draft_workflow.draft(
			self.questionnaire,
			self.templates,
			documents=["Pour Over Will"],
			no_sync=True,
			run_root=self.run_root,
			record_importer=record_importer(sample_record()),
			runner=draft_runner(commands),
		)
		self.assertEqual("drafted", result["status"])
		self.assertEqual(1, sum(1 for row in result["documents"] if row["status"] == "filed"))
		self.assertEqual(b"already reviewed", existing.read_bytes())
		self.assertEqual(1, len(commands))

	def test_force_replaces_an_existing_draft(self) -> None:
		output = self.client / "3 - Drafts"
		output.mkdir(parents=True)
		existing = output / "Pour Over Will - Stephan Brezina (draft).docx"
		existing.write_bytes(b"already reviewed")
		commands: list = []
		result = draft_workflow.draft(
			self.questionnaire,
			self.templates,
			documents=["Pour Over Will"],
			no_sync=True,
			force=True,
			run_root=self.run_root,
			record_importer=record_importer(sample_record()),
			runner=draft_runner(commands),
		)
		self.assertEqual("drafted", result["status"])
		self.assertEqual(2, len(commands))
		self.assertEqual(b"tracked review copy", existing.read_bytes())

	def test_a_not_ready_document_is_held(self) -> None:
		record = sample_record()
		will = next(
			item
			for item in record["required_documents"]
			if item.get("proposed_filename") == "Pour Over Will - Stephan Brezina.docx"
		)
		will["draft_ready"] = False
		will["notes"] = "A backup is missing."
		commands: list = []
		result = draft_workflow.draft(
			self.questionnaire,
			self.templates,
			documents=["Pour Over Will"],
			clients=["A"],
			no_sync=True,
			run_root=self.run_root,
			record_importer=record_importer(record),
			runner=draft_runner(commands),
		)
		self.assertEqual("needs_review", result["status"])
		self.assertEqual("not_ready", result["documents"][0]["status"])
		self.assertIn("A backup is missing.", result["documents"][0]["message"])
		self.assertEqual([], commands)


class QuestionnaireImportTests(unittest.TestCase):
	def test_the_path_importer_reads_the_exact_questionnaire(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			questionnaire = root / "Questionnaire - Example.pdf"
			questionnaire.write_bytes(b"%PDF-1.4 questionnaire")
			binary = root / "bin" / "lily-render"
			binary.parent.mkdir()
			binary.write_bytes(b"#!/bin/sh\n")
			output_dir = root / "run" / "record"
			record = {"lily_type": "client", "required_documents": []}
			with (
				patch.object(lily_cli, "resolve_render_binary", return_value=binary),
				patch.object(
					lily_cli.subprocess,
					"run",
					return_value=subprocess.CompletedProcess(
						[str(binary)], 0, json.dumps(record), ""
					),
				) as run,
			):
				path = lily_cli.import_questionnaire_path(questionnaire, output_dir)
			self.assertEqual(output_dir / "client-record.lily", path)
			self.assertEqual(record, json.loads(path.read_text(encoding="utf-8")))
			self.assertEqual(
				[str(binary), "--questionnaire", str(questionnaire.resolve())],
				run.call_args.args[0],
			)


class DraftCliTests(unittest.TestCase):
	def parse(self):
		return lily_cli.build_parser().parse_args(
			[
				"draft",
				"--questionnaire",
				"questionnaire.pdf",
				"--templates-dir",
				"templates",
				"--document",
				"Pour Over Will",
				"--document",
				"Living Will",
				"--client",
				"Dawn",
			]
		)

	def test_the_parser_targets_the_draft_command(self) -> None:
		parsed = self.parse()
		self.assertIs(lily_cli.command_draft, parsed.func)
		self.assertEqual(["Pour Over Will", "Living Will"], parsed.documents)
		self.assertEqual(["Dawn"], parsed.clients)
		self.assertEqual(1800, parsed.timeout)
		self.assertFalse(parsed.force)

	def test_the_command_prints_json_and_exits_nonzero_for_a_hold(self) -> None:
		parsed = self.parse()
		result = {"status": "needs_review", "ok": False, "message": "Dropbox is syncing"}
		stdout = io.StringIO()
		with (
			patch.object(lily_cli, "resolve_templates_dir", return_value=Path("t")),
			patch("draft_workflow.draft", return_value=result),
			contextlib.redirect_stdout(stdout),
		):
			with self.assertRaises(SystemExit) as context:
				lily_cli.command_draft(parsed)
		self.assertNotEqual(0, context.exception.code)
		self.assertEqual("needs_review", json.loads(stdout.getvalue())["status"])

	def test_drafted_is_a_successful_run(self) -> None:
		parsed = self.parse()
		result = {"status": "drafted", "ok": True, "message": "Drafted 1 document."}
		stdout = io.StringIO()
		with (
			patch.object(lily_cli, "resolve_templates_dir", return_value=Path("t")),
			patch("draft_workflow.draft", return_value=result),
			contextlib.redirect_stdout(stdout),
		):
			lily_cli.command_draft(parsed)
		self.assertEqual("drafted", json.loads(stdout.getvalue())["status"])


if __name__ == "__main__":
	unittest.main()
