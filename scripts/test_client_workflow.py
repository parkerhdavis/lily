# SPDX-License-Identifier: AGPL-3.0-or-later

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import client_lifecycle
import client_workflow
import dropbox_sync
import lily_cli
import ollama_agent
import questionnaire_agent

ANSWERS = {
	"client": "Alice Example",
	"values": {"a.client.first_name": "Alice"},
	"checks": {},
	"review": [],
}

OK_VALIDATION = {
	"ok": True,
	"page_count": 13,
	"required_client_name": True,
	"mismatches": [],
	"missing_fields": [],
	"extra_values": [],
	"empty_fields": [],
}

WILL = {
	"id": "doc-will",
	"template_rel_path": "Will Template.docx",
	"proposed_filename": "Will - Alice Example.docx",
	"draft_ready": True,
}
GPOA = {
	"id": "doc-gpoa",
	"template_rel_path": "GPOA Template.docx",
	"draft_ready": True,
}
HIPAA = {
	"id": "doc-hipaa",
	"template_rel_path": "HIPAA Template.docx",
	"proposed_filename": "HIPAA - Alice Example.docx",
	"draft_ready": True,
}
LETTER = {
	"id": "doc-letter",
	"template_rel_path": "Engagement Letter Template.docx",
	"proposed_filename": "Engagement Letter - Alice Example.docx",
	"draft_ready": True,
	"stage": "preparation",
}


class FakeConverter:
	"""The questionnaire converter's build, validate, and report commands."""

	def __init__(self, validation: dict | None = None) -> None:
		self.validation = dict(validation or OK_VALIDATION)
		self.calls: list[tuple] = []

	def build(self, answers: Path, out: Path) -> dict:
		self.calls.append(("build", str(answers)))
		out.parent.mkdir(parents=True, exist_ok=True)
		out.write_bytes(b"%PDF-1.4 built")
		return {"out": str(out)}

	def validate(self, answers: Path, pdf: Path) -> dict:
		self.calls.append(("validate", str(pdf)))
		return dict(self.validation)

	def report(self, answers: Path, out: Path, pdf: Path | None = None) -> dict:
		self.calls.append(("report", str(out)))
		out.parent.mkdir(parents=True, exist_ok=True)
		out.write_text("# Conversion Report\n")
		return {"out": str(out)}


def questionnaire_result(status: str = "converted", ok: bool = True, **extra) -> dict:
	return {
		"status": status,
		"ok": ok,
		"message": "Built and validated." if ok else "The questionnaire needs review.",
		"page_count": 13,
		**extra,
	}


def write_questionnaire(client: Path, review: list | None = None) -> Path:
	"""Write the answers, the built PDF, and a receipt the gate accepts."""
	answers = client_lifecycle.questionnaire_file(client, questionnaire_agent.ANSWERS_FILE)
	answers.parent.mkdir(parents=True, exist_ok=True)
	answers.write_text(json.dumps({**ANSWERS, "review": review or []}) + "\n")
	pdf = client_lifecycle.questionnaire_file(client, questionnaire_agent.OUTPUT_PDF)
	pdf.write_bytes(b"%PDF-1.4 built")
	questionnaire_agent.write_validation_receipt(
		client,
		ok=True,
		status="converted",
		message="Built and validated.",
		page_count=13,
		answers=answers,
		questionnaire=pdf,
		validator=OK_VALIDATION,
	)
	return answers


def record_importer(requirements: list):
	"""A stand-in for lily_cli.import_questionnaire_record."""

	def importer(client_dir: Path, output_dir: Path) -> Path:
		output_dir = Path(output_dir)
		output_dir.mkdir(parents=True, exist_ok=True)
		path = output_dir / client_workflow.RECORD_FILE
		path.write_text(
			json.dumps({"lily_type": "client", "required_documents": requirements})
		)
		return path

	return importer


def draft_runner(
	commands: list,
	*,
	fail_stems: set[str] | None = None,
	summary: str = "The document is complete.",
	flags: list | None = None,
):
	"""The drafting CLI's subprocess boundary, writing a review bundle."""
	fail_stems = fail_stems or set()

	def run(command, environment, timeout):
		commands.append(list(command))
		base = Path(command[command.index("--base") + 1])
		output = Path(command[command.index("--output-dir") + 1])
		if base.stem in fail_stems:
			return subprocess.CompletedProcess(
				command, 1, "", "the drafting agent failed on this document"
			)
		output.mkdir(parents=True, exist_ok=True)
		(output / "review-copy.docx").write_bytes(b"review")
		(output / "candidate.docx").write_bytes(b"candidate")
		(output / "summary.md").write_text(summary + "\n")
		(output / "flags.json").write_text(
			json.dumps(
				flags
				if flags is not None
				else [{"severity": "warning", "message": "Confirm the guardian."}]
			)
		)
		return subprocess.CompletedProcess(command, 0, "", "")

	return run


class AdvanceTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.root = Path(self.temporary.name)
		self.client = self.root / "Flanagan Joint Estate Planning"
		self.client.mkdir()
		(self.client / client_lifecycle.PREPARATION_DIR).mkdir()
		self.templates = self.root / "Templates"
		project = self.templates / questionnaire_agent.QUESTIONNAIRE_PROJECT
		(project / "scripts").mkdir(parents=True)
		(project / "scripts" / "convert.ts").write_text("// fake converter\n")
		(project / questionnaire_agent.CURRENT_FORM).write_bytes(b"%PDF-1.4 blank form")
		for name in (
			"Will Template.docx",
			"GPOA Template.docx",
			"HIPAA Template.docx",
			"Engagement Letter Template.docx",
		):
			(self.templates / name).write_bytes(b"template")
		self.run_root = self.root / "run"
		self.outside_root = self.root / "No Dropbox"

	def tearDown(self) -> None:
		self.temporary.cleanup()

	def ready_engagement(self) -> None:
		engagement = self.client / client_lifecycle.ENGAGEMENT_DIR
		engagement.mkdir(parents=True, exist_ok=True)
		(engagement / "Engagement.json").write_text(
			json.dumps(
				{
					"schema_version": 1,
					"signed_engagement": True,
					"payment_received": True,
					"signing_date": "2026-12-02",
					"sources": {},
					"review": [],
					"source_files": [],
				}
			)
		)

	def fake_dropbox(
		self,
		output: str = "",
		*,
		name: str = "fake-dropbox",
		returncode: int = 0,
		stderr: str = "",
	) -> Path:
		script = self.root / name
		body = "#!/bin/sh\n"
		if output:
			body += f"printf '%s\\n' {json.dumps(output)}\n"
		if stderr:
			body += f"printf '%s\\n' {json.dumps(stderr)} >&2\n"
		body += f"exit {returncode}\n"
		script.write_text(body)
		script.chmod(0o755)
		return script

	def _run_workflow(self, requirements: list, *, start_drafting: bool, **kwargs) -> dict:
		kwargs.setdefault("sync_root", self.outside_root)
		commands = kwargs.pop("commands", [])
		runner = kwargs.pop("runner", draft_runner(commands))
		patches = [
			patch.object(
				client_workflow,
				"import_questionnaire_record",
				side_effect=record_importer(requirements),
			)
		]
		if runner is not None:
			patches.append(
				patch.object(client_workflow, "run_draft_command", side_effect=runner)
			)
		with contextlib.ExitStack() as stack:
			for item in patches:
				stack.enter_context(item)
			run = client_workflow.draft if start_drafting else client_workflow.advance
			return run(
				self.client, self.templates, run_root=self.run_root, **kwargs
			)

	def advance(self, requirements: list, **kwargs) -> dict:
		return self._run_workflow(requirements, start_drafting=False, **kwargs)

	def draft(self, requirements: list, **kwargs) -> dict:
		return self._run_workflow(requirements, start_drafting=True, **kwargs)

	def test_a_folder_without_answers_converts_the_old_form(self) -> None:
		self.ready_engagement()
		converted: list[dict] = []

		def fake_convert(client_dir, templates_dir, **keywords):
			converted.append(keywords)
			write_questionnaire(client_dir)
			return questionnaire_result()

		with (
			patch.object(client_workflow.questionnaire_agent, "convert", side_effect=fake_convert),
			patch.object(
				client_workflow.questionnaire_agent,
				"rebuild",
				side_effect=AssertionError("rebuild must not run when no answers exist"),
			),
			patch.object(client_workflow, "import_questionnaire_record", side_effect=record_importer([])),
		):
			result = client_workflow.advance(
				self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root, agent_model="test-model"
			)

		self.assertEqual("complete", result["status"])
		self.assertTrue(result["ok"])
		self.assertEqual(1, len(converted))
		self.assertEqual("test-model", converted[0]["agent_model"])
		self.assertEqual("converted", result["questionnaire"]["status"])
		self.assertTrue((client_lifecycle.questionnaire_file(self.client, questionnaire_agent.VALIDATION_FILE)).is_file())

	def test_a_current_questionnaire_is_not_converted_again(self) -> None:
		self.ready_engagement()
		preparation = self.client / client_lifecycle.PREPARATION_DIR
		(
			preparation / "Questionnaire - Alice Example.pdf"
		).write_bytes(b"%PDF-1.4 current form")

		with patch.object(
			client_workflow.questionnaire_agent,
			"convert",
			side_effect=AssertionError(
				"a current questionnaire must not be converted again"
			),
		):
			result = self.advance([WILL], converter=FakeConverter())

		self.assertEqual("current", result["questionnaire"]["status"])
		self.assertIn(
			"Questionnaire - Alice Example.pdf",
			result["questionnaire"]["message"],
		)
		self.assertTrue((preparation / "Questionnaire - Alice Example.pdf").is_file())

	def test_existing_answers_are_rebuilt_without_being_rewritten(self) -> None:
		self.ready_engagement()
		answers = client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)
		answers.write_text(json.dumps(ANSWERS) + "\n")
		before = answers.read_bytes()
		converter = FakeConverter()
		commands: list = []

		with (
			patch.object(
				client_workflow.questionnaire_agent,
				"convert",
				side_effect=AssertionError("convert must not run when answers exist"),
			),
			patch.object(
				client_workflow, "import_questionnaire_record", side_effect=record_importer([WILL])
			),
			patch.object(client_workflow, "run_draft_command", side_effect=draft_runner(commands)),
		):
			result = client_workflow.advance(
				self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root, converter=converter
			)

		self.assertEqual(before, answers.read_bytes())
		self.assertEqual(["build", "validate", "report"], [call[0] for call in converter.calls])
		self.assertEqual("ready_to_draft", result["status"])
		self.assertTrue(result["ok"])
		self.assertEqual("ready", result["stage"])
		self.assertTrue((client_lifecycle.questionnaire_file(self.client, "Questionnaire.pdf")).is_file())
		self.assertTrue((client_lifecycle.questionnaire_file(self.client, questionnaire_agent.VALIDATION_FILE)).is_file())
		self.assertEqual([], commands)
		self.assertEqual(["ready"], [row["status"] for row in result["documents"]])
		self.assertFalse((self.client / client_lifecycle.DRAFTS_DIR / "Will - Alice Example (draft).docx").exists())

	def test_a_validation_failure_stops_before_the_engagement(self) -> None:
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		converter = FakeConverter(
			{
				"ok": False,
				"page_count": 12,
				"mismatches": [
					{"field": "a.client.first_name", "note": 'expected "Alice", read "Alicia"'}
				],
			}
		)
		with (
			patch.object(
				client_workflow.engagement_agent,
				"run_engagement_agent",
				side_effect=AssertionError("a failed validation must stop the run"),
			),
			patch.object(client_workflow, "import_questionnaire_record", side_effect=record_importer([WILL])),
		):
			result = client_workflow.advance(
				self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root, converter=converter
			)

		self.assertEqual("needs_review", result["status"])
		self.assertFalse(result["ok"])
		self.assertEqual("questionnaire", result["stage"])
		self.assertFalse(result["questionnaire"]["ok"])
		self.assertIn("did not validate", result["message"])
		self.assertIsNone(result["engagement"])
		self.assertEqual([], result["documents"])
		self.assertEqual([], list((self.client / client_lifecycle.DRAFTS_DIR).iterdir()))

	def test_an_unresolved_review_item_stops_before_the_engagement(self) -> None:
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(
			json.dumps(
				{
					**ANSWERS,
					"review": [{"field": "a.client.dob", "note": "The date is illegible."}],
				}
			)
			+ "\n"
		)
		with (
			patch.object(
				client_workflow.engagement_agent,
				"run_engagement_agent",
				side_effect=AssertionError("a review item must stop the run"),
			),
			patch.object(client_workflow, "import_questionnaire_record", side_effect=record_importer([WILL])),
		):
			result = client_workflow.advance(
				self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root, converter=FakeConverter()
			)

		self.assertEqual("needs_review", result["status"])
		self.assertEqual("questionnaire-review", result["stage"])
		self.assertIn("a.client.dob: The date is illegible.", result["message"])
		self.assertIsNone(result["engagement"])

	def test_an_engagement_that_is_not_ready_stops_before_drafting(self) -> None:
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		with (
			patch.object(
				client_workflow,
				"run_draft_command",
				side_effect=AssertionError("a held engagement must not draft"),
			),
			patch.object(client_workflow, "import_questionnaire_record", side_effect=record_importer([WILL])),
		):
			result = client_workflow.advance(
				self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root, converter=FakeConverter()
			)

		self.assertEqual("needs_review", result["status"])
		self.assertEqual("engagement", result["stage"])
		self.assertEqual("no_evidence", result["engagement"]["status"])
		self.assertFalse(result["engagement"]["ready"])
		self.assertIn("engagement record is not ready", result["message"])
		self.assertIn("payment", result["message"])
		self.assertEqual([], result["documents"])

	def test_every_ready_unfiled_document_is_drafted_and_filed(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		drafts = self.client / client_lifecycle.DRAFTS_DIR
		drafts.mkdir()
		filed = drafts / "HIPAA - Alice Example (draft).docx"
		filed.write_bytes(b"filed earlier")
		commands: list = []

		result = self.draft([WILL, GPOA, HIPAA], commands=commands, converter=FakeConverter())

		self.assertEqual("drafted", result["status"])
		self.assertTrue(result["ok"])
		self.assertEqual(2, len(commands))
		bases = [Path(command[command.index("--base") + 1]).name for command in commands]
		self.assertEqual(["Will Template.docx", "GPOA Template.docx"], bases)
		self.assertTrue((drafts / "Will - Alice Example (draft).docx").is_file())
		self.assertTrue((drafts / "GPOA Template (draft).docx").is_file())
		self.assertEqual(b"filed earlier", filed.read_bytes())

		rows = {row["id"]: row for row in result["documents"]}
		self.assertEqual("drafted", rows["doc-will"]["status"])
		self.assertEqual("drafted", rows["doc-gpoa"]["status"])
		self.assertEqual("filed", rows["doc-hipaa"]["status"])
		self.assertTrue(rows["doc-hipaa"]["skipped"])

		# Every document was handed the same guidance, in both date forms.
		guidance_paths = {
			command[command.index("--guidance") + 1] for command in commands
		}
		self.assertEqual(1, len(guidance_paths))
		guidance = Path(guidance_paths.pop()).read_text()
		self.assertIn("ISO: 2026-12-02", guidance)
		self.assertIn("Written: December 2, 2026", guidance)
		for command in commands:
			self.assertEqual(
				ollama_agent.DEFAULT_MODEL, command[command.index("--agent-model") + 1]
			)

		notes = Path(result["review_notes"]).read_text()
		self.assertIn("## Will - Alice Example.docx", notes)
		self.assertIn("## GPOA Template.docx", notes)
		self.assertIn("Status: Drafted", notes)
		self.assertIn("The document is complete.", notes)
		self.assertIn("Confirm the guardian.", notes)
		self.assertIn("December 2, 2026 (2026-12-02)", notes)
		self.assertNotIn("HIPAA", notes)

	def test_a_failed_document_still_drafts_the_ones_after_it(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		commands: list = []

		result = self.draft(
			[WILL, GPOA],
			commands=commands,
			runner=draft_runner(commands, fail_stems={"Will Template"}),
			converter=FakeConverter(),
		)

		self.assertEqual("failed", result["status"])
		self.assertFalse(result["ok"])
		self.assertEqual(2, len(commands))
		rows = {row["id"]: row for row in result["documents"]}
		self.assertEqual("failed", rows["doc-will"]["status"])
		self.assertIn("the drafting agent failed", rows["doc-will"]["message"])
		self.assertEqual("drafted", rows["doc-gpoa"]["status"])
		self.assertTrue(
			(self.client / client_lifecycle.DRAFTS_DIR / "GPOA Template (draft).docx").is_file()
		)

		notes = Path(result["review_notes"]).read_text()
		self.assertIn("Status: Failed", notes)
		self.assertIn("the drafting agent failed on this document", notes)
		self.assertIn("Status: Drafted", notes)
		self.assertIn("1 drafted, 1 failed", notes)

	def test_advance_prepares_the_plan_and_never_drafts(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		drafts = self.client / client_lifecycle.DRAFTS_DIR
		drafts.mkdir()
		filed = drafts / "HIPAA - Alice Example (draft).docx"
		filed.write_bytes(b"filed earlier")
		commands: list = []

		with patch.object(
			client_workflow,
			"run_draft_command",
			side_effect=AssertionError("advance must never draft"),
		):
			result = self.advance(
				[WILL, GPOA, HIPAA], commands=commands, converter=FakeConverter()
			)

		self.assertEqual("ready_to_draft", result["status"])
		self.assertTrue(result["ok"])
		self.assertEqual("ready", result["stage"])
		self.assertIn("client draft", result["message"])
		rows = {row["id"]: row for row in result["documents"]}
		self.assertEqual("ready", rows["doc-will"]["status"])
		self.assertEqual("ready", rows["doc-gpoa"]["status"])
		self.assertEqual("filed", rows["doc-hipaa"]["status"])
		self.assertFalse((drafts / "Will - Alice Example (draft).docx").exists())
		self.assertFalse((drafts / "GPOA Template (draft).docx").exists())
		self.assertFalse((drafts / client_workflow.REVIEW_NOTES).exists())
		self.assertEqual(b"filed earlier", filed.read_bytes())
		self.assertEqual([], commands)
		for stage in client_workflow.STAGE_DIRS:
			self.assertTrue((self.client / stage).is_dir(), stage)

	def test_repeat_draft_is_idempotent(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		first = self.draft([WILL, GPOA], converter=FakeConverter())
		self.assertEqual("drafted", first["status"])
		answers_before = (client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).read_bytes()
		notes_before = Path(first["review_notes"]).read_bytes()

		with patch.object(
			client_workflow,
			"run_draft_command",
			side_effect=AssertionError("a filed document must not be drafted again"),
		):
			second = self.draft([WILL, GPOA], runner=None, converter=FakeConverter())

		self.assertEqual("complete", second["status"])
		self.assertTrue(second["ok"])
		self.assertEqual(
			answers_before,
			(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).read_bytes(),
		)
		self.assertEqual(notes_before, Path(first["review_notes"]).read_bytes())
		self.assertTrue(all(row["status"] == "filed" for row in second["documents"]))

	def test_a_later_draft_retries_a_failed_row_without_touching_a_filed_one(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		first_commands: list = []
		first = self.draft(
			[WILL, GPOA],
			commands=first_commands,
			runner=draft_runner(first_commands, fail_stems={"Will Template"}),
			converter=FakeConverter(),
		)
		self.assertEqual("failed", first["status"])
		filed = self.client / client_lifecycle.DRAFTS_DIR / "GPOA Template (draft).docx"
		self.assertTrue(filed.is_file())
		filed_before = filed.read_bytes()

		second_commands: list = []
		second = self.draft(
			[WILL, GPOA],
			commands=second_commands,
			runner=draft_runner(second_commands),
			converter=FakeConverter(),
		)
		self.assertEqual("drafted", second["status"])
		self.assertEqual(
			["Will Template.docx"],
			[Path(command[command.index("--base") + 1]).name for command in second_commands],
		)
		self.assertEqual(filed_before, filed.read_bytes())
		rows = {row["id"]: row for row in second["documents"]}
		self.assertEqual("drafted", rows["doc-will"]["status"])
		self.assertEqual("filed", rows["doc-gpoa"]["status"])

	def test_a_folder_outside_dropbox_never_runs_the_cli(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")

		with patch.object(
			client_workflow.dropbox_sync,
			"_run_filestatus",
			side_effect=AssertionError("a folder outside Dropbox must not run the CLI"),
		):
			check = dropbox_sync.check(self.client, root=self.root / "Elsewhere")
			self.assertFalse(check["applies"])
			self.assertTrue(check["ready"])
			result = self.advance([], converter=FakeConverter())

		self.assertEqual("complete", result["status"])
		self.assertTrue(result["ok"])

	def test_up_to_date_is_the_only_release_and_the_run_continues(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		cli = self.fake_dropbox("/client: Up-to-Date")

		check = dropbox_sync.check(self.client, root=self.root, cli=str(cli))
		self.assertTrue(check["applies"])
		self.assertTrue(check["ready"], check["message"])
		self.assertEqual("Up-to-Date", check["status"])

		result = self.advance(
			[WILL], sync_root=self.root, sync_cli=str(cli), converter=FakeConverter()
		)
		self.assertEqual("ready_to_draft", result["status"])
		self.assertTrue(result["ok"])
		self.assertEqual("ready", result["documents"][0]["status"])

	def test_every_non_ready_answer_holds_before_any_client_mutation(self) -> None:
		self.ready_engagement()
		answers = client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)
		answers.write_text(json.dumps(ANSWERS) + "\n")
		answers_before = answers.read_bytes()
		cases = [
			("syncing", "/client: syncing", "syncing"),
			("uploading", "/client: uploading", "uploading"),
			("downloading", "/client: downloading", "downloading"),
			("connecting", "/client: connecting", "connecting"),
			("paused", "/client: paused", "paused"),
			("error", "/client: error", "error"),
			("missing in Dropbox", "/client: File doesn't exist", "File doesn't exist"),
		]
		for label, output, expected in cases:
			with self.subTest(label=label):
				cli = self.fake_dropbox(output, name=f"fake-dropbox-{label.replace(' ', '-')}")
				result = self.advance(
					[WILL],
					sync_root=self.root,
					sync_cli=str(cli),
					converter=FakeConverter(),
				)
				self.assertEqual("needs_review", result["status"])
				self.assertFalse(result["ok"])
				self.assertEqual("sync", result["stage"])
				self.assertIn(expected, result["message"])
				self.assertIn("up to date", result["message"])
				self.assertEqual(answers_before, answers.read_bytes())
				for stage in ("0 - Information", "2 - Drafts", "3 - Signed"):
					self.assertFalse((self.client / stage).exists(), stage)
				self.assertEqual(
					["Engagement.json"],
					[path.name for path in (self.client / client_lifecycle.ENGAGEMENT_DIR).iterdir()],
				)
				self.assertFalse((client_lifecycle.questionnaire_file(self.client, questionnaire_agent.OUTPUT_PDF)).exists())

	def test_a_failed_or_unreadable_or_missing_cli_holds_the_folder(self) -> None:
		self.ready_engagement()
		answers = client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)
		answers.write_text(json.dumps(ANSWERS) + "\n")
		answers_before = answers.read_bytes()

		failed = self.fake_dropbox(
			name="fake-dropbox-failed",
			returncode=1,
			stderr="Dropbox is not running",
		)
		unreadable = self.fake_dropbox(
			"not a filestatus answer", name="fake-dropbox-unreadable"
		)
		missing = self.root / "no-such-dropbox"

		cases = [
			("failed", failed, "Dropbox is not running"),
			("unreadable", unreadable, "no readable status"),
			("missing", missing, "could not be run"),
		]
		for label, cli, expected in cases:
			with self.subTest(label=label):
				result = self.advance(
					[WILL],
					sync_root=self.root,
					sync_cli=str(cli),
					converter=FakeConverter(),
				)
				self.assertEqual("needs_review", result["status"])
				self.assertEqual("sync", result["stage"])
				self.assertIn(expected, result["message"])
				self.assertEqual(answers_before, answers.read_bytes())
				for stage in ("0 - Information", "2 - Drafts", "3 - Signed"):
					self.assertFalse((self.client / stage).exists(), stage)
				self.assertEqual(
					["Engagement.json"],
					[path.name for path in (self.client / client_lifecycle.ENGAGEMENT_DIR).iterdir()],
				)

		missing_folder = self.root / "Not Created"
		check = dropbox_sync.check(
			missing_folder, root=self.root, cli=str(self.fake_dropbox(": up to date"))
		)
		self.assertFalse(check["ready"])
		self.assertIn("does not exist", check["message"])

	def test_draft_is_required_and_rechecks_dropbox_before_drafting(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")
		ready_cli = self.fake_dropbox("/client: up to date", name="fake-dropbox-ready")
		commands: list = []

		prepared = self.advance(
			[WILL], sync_root=self.root, sync_cli=str(ready_cli), converter=FakeConverter()
		)
		self.assertEqual("ready_to_draft", prepared["status"])
		self.assertEqual([], commands)
		self.assertFalse((self.client / client_lifecycle.DRAFTS_DIR / "Will - Alice Example (draft).docx").exists())

		syncing_cli = self.fake_dropbox("/client: syncing", name="fake-dropbox-syncing")
		held = self.draft(
			[WILL],
			sync_root=self.root,
			sync_cli=str(syncing_cli),
			commands=commands,
			converter=FakeConverter(),
		)
		self.assertEqual("needs_review", held["status"])
		self.assertEqual("sync", held["stage"])
		self.assertIn("syncing", held["message"])
		self.assertEqual([], commands)
		self.assertFalse((self.client / client_lifecycle.DRAFTS_DIR / "Will - Alice Example (draft).docx").exists())

		drafted = self.draft(
			[WILL],
			sync_root=self.root,
			sync_cli=str(ready_cli),
			commands=commands,
			converter=FakeConverter(),
		)
		self.assertEqual("drafted", drafted["status"])
		self.assertEqual(1, len(commands))
		self.assertTrue((self.client / client_lifecycle.DRAFTS_DIR / "Will - Alice Example (draft).docx").is_file())

	def test_old_stage_names_are_renamed_in_place(self) -> None:
		(self.client / "0 - Source Files").mkdir()
		(self.client / "0 - Source Files" / "Old Notes.md").write_text("client material")
		(self.client / "1 - Drafts").mkdir()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")

		result = client_workflow.advance(
			self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root, converter=FakeConverter()
		)

		self.assertEqual("needs_review", result["status"])
		self.assertEqual("engagement", result["stage"])
		self.assertFalse((self.client / "0 - Source Files").exists())
		self.assertTrue((self.client / client_lifecycle.SOURCE_DIR / "Old Notes.md").is_file())
		self.assertFalse((self.client / "1 - Drafts").exists())
		self.assertTrue((self.client / client_lifecycle.DRAFTS_DIR).is_dir())
		self.assertTrue((self.client / client_lifecycle.ENGAGEMENT_DIR).is_dir())
		self.assertTrue((self.client / client_lifecycle.SIGNED_DIR).is_dir())

	def test_questionnaire_files_move_into_the_preparation_step(self) -> None:
		self.ready_engagement()
		root_answers = self.client / questionnaire_agent.ANSWERS_FILE
		root_answers.write_text(json.dumps(ANSWERS) + "\n")
		root_pdf = self.client / questionnaire_agent.OUTPUT_PDF
		root_pdf.write_bytes(b"%PDF-1.4 old")

		result = self.advance([WILL], converter=FakeConverter())

		self.assertIn(result["status"], {"ready_to_draft", "complete"})
		self.assertFalse(root_answers.exists())
		self.assertFalse(root_pdf.exists())
		folder = self.client / client_lifecycle.PREPARATION_DIR
		self.assertTrue((folder / questionnaire_agent.ANSWERS_FILE).is_file())
		self.assertTrue((folder / questionnaire_agent.OUTPUT_PDF).is_file())
		self.assertTrue((folder / questionnaire_agent.VALIDATION_FILE).is_file())
		self.assertTrue((folder / questionnaire_agent.REPORT_FILE).is_file())

	def test_preparation_stage_plans_only_the_engagement_letter(self) -> None:
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(
			json.dumps(ANSWERS) + "\n"
		)
		with patch.object(
			client_workflow.engagement_agent,
			"run_engagement_agent",
			side_effect=AssertionError("preparation must run before the engagement stage"),
		):
			result = self.advance(
				[LETTER, WILL],
				stage="preparation",
				converter=FakeConverter(),
			)

		self.assertEqual("ready_to_draft", result["status"])
		self.assertTrue(result["ok"])
		self.assertIsNone(result["engagement"])
		self.assertEqual(["doc-letter"], [row["id"] for row in result["documents"]])
		self.assertEqual(
			"Engagement Letter Template.docx",
			result["documents"][0]["template"],
		)

	def test_preparation_stage_drafts_the_clean_letter(self) -> None:
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(
			json.dumps(ANSWERS) + "\n"
		)
		commands: list = []
		with patch.object(
			client_workflow.engagement_agent,
			"run_engagement_agent",
			side_effect=AssertionError("the engagement letter precedes the engagement"),
		):
			result = self.draft(
				[LETTER, WILL],
				stage="preparation",
				commands=commands,
				converter=FakeConverter(),
			)

		self.assertEqual("drafted", result["status"])
		self.assertTrue(result["ok"])
		self.assertEqual(
			["Engagement Letter Template.docx"],
			[Path(command[command.index("--base") + 1]).name for command in commands],
		)
		guidance = Path(commands[0][commands[0].index("--guidance") + 1]).read_text()
		self.assertIn("# Letter Date", guidance)
		self.assertNotIn("Signing Date", guidance)

		letter = (
			self.client
			/ client_lifecycle.PREPARATION_DIR
			/ "Engagement Letter - Alice Example (draft).docx"
		)
		self.assertEqual(b"candidate", letter.read_bytes())
		self.assertFalse(
			(self.client / client_lifecycle.PREPARATION_DIR / "Engagement Letter - Alice Example.docx").exists()
		)
		notes = self.client / client_lifecycle.PREPARATION_DIR / client_workflow.PREPARATION_NOTES
		self.assertTrue(notes.is_file())
		self.assertIn("Letter date:", notes.read_text())
		self.assertFalse(
			(self.client / client_lifecycle.DRAFTS_DIR / "Will - Alice Example (draft).docx").exists()
		)

	def test_drafts_stage_excludes_the_preparation_letter(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(
			json.dumps(ANSWERS) + "\n"
		)
		commands: list = []

		result = self.draft(
			[LETTER, WILL],
			commands=commands,
			converter=FakeConverter(),
		)

		self.assertEqual("drafted", result["status"])
		self.assertEqual(
			["Will Template.docx"],
			[Path(command[command.index("--base") + 1]).name for command in commands],
		)
		self.assertFalse(
			(self.client / client_lifecycle.PREPARATION_DIR / "Engagement Letter - Alice Example.docx").exists()
		)
		self.assertTrue(
			(self.client / client_lifecycle.DRAFTS_DIR / "Will - Alice Example (draft).docx").is_file()
		)

	def test_conflicting_stage_names_stop_with_a_readable_gate(self) -> None:
		(self.client / "1 - Drafts").mkdir()
		(self.client / client_lifecycle.DRAFTS_DIR).mkdir()

		result = client_workflow.advance(
			self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root
		)

		self.assertEqual("needs_review", result["status"])
		self.assertFalse(result["ok"])
		self.assertEqual("stages", result["stage"])
		self.assertIn("1 - Drafts", result["message"])
		self.assertIn(client_lifecycle.DRAFTS_DIR, result["message"])
		self.assertIn("Merge them by hand", result["message"])
		self.assertTrue((self.client / "1 - Drafts").is_dir())
		self.assertFalse((self.client / client_lifecycle.SOURCE_DIR).exists())

	def test_a_record_that_cannot_be_imported_is_a_structured_failure(self) -> None:
		self.ready_engagement()
		(client_lifecycle.questionnaire_file(self.client, questionnaire_agent.ANSWERS_FILE)).write_text(json.dumps(ANSWERS) + "\n")

		def fail_import(client_dir: Path, output_dir: Path) -> Path:
			print(
				json.dumps({"error": "No Questionnaire.pdf in the client folder"}),
				file=sys.stderr,
			)
			raise SystemExit(1)

		with patch.object(client_workflow, "import_questionnaire_record", side_effect=fail_import):
			result = client_workflow.advance(
				self.client, self.templates, run_root=self.run_root, sync_root=self.outside_root, converter=FakeConverter()
			)

		self.assertEqual("failed", result["status"])
		self.assertEqual("record", result["stage"])
		self.assertIn("No Questionnaire.pdf in the client folder", result["message"])


class ClientAdvanceCliTests(unittest.TestCase):
	def test_the_parser_and_command_print_json_and_exit_nonzero_for_needs_review(self) -> None:
		parsed = lily_cli.build_parser().parse_args(
			["client", "advance", "--client-dir", "c", "--templates-dir", "t"]
		)
		self.assertIs(lily_cli.command_client_advance, parsed.func)
		self.assertIsNone(parsed.agent_model)
		self.assertEqual(1800, parsed.timeout)
		self.assertEqual("drafts", parsed.stage)

		result = {"status": "needs_review", "ok": False, "message": "held at the gate"}
		stdout = io.StringIO()
		with (
			patch.object(lily_cli, "resolve_templates_dir", return_value=Path("t")),
			patch.object(client_workflow, "advance", return_value=result) as advance,
			contextlib.redirect_stdout(stdout),
		):
			with self.assertRaises(SystemExit) as context:
				lily_cli.command_client_advance(parsed)
		self.assertNotEqual(0, context.exception.code)
		self.assertEqual("needs_review", json.loads(stdout.getvalue())["status"])
		advance.assert_called_once()

	def test_ready_to_draft_is_a_successful_advance(self) -> None:
		parsed = lily_cli.build_parser().parse_args(
			["client", "advance", "--client-dir", "c", "--templates-dir", "t"]
		)
		result = {"status": "ready_to_draft", "ok": True, "message": "ready"}
		stdout = io.StringIO()
		with (
			patch.object(lily_cli, "resolve_templates_dir", return_value=Path("t")),
			patch.object(client_workflow, "advance", return_value=result),
			contextlib.redirect_stdout(stdout),
		):
			lily_cli.command_client_advance(parsed)
		self.assertEqual("ready_to_draft", json.loads(stdout.getvalue())["status"])


class ClientDraftCliTests(unittest.TestCase):
	def parse(self):
		return lily_cli.build_parser().parse_args(
			["client", "draft", "--client-dir", "c", "--templates-dir", "t"]
		)

	def test_the_parser_targets_the_deliberate_draft_command(self) -> None:
		parsed = self.parse()
		self.assertIs(lily_cli.command_client_draft, parsed.func)
		self.assertIsNone(parsed.agent_model)
		self.assertEqual(1800, parsed.timeout)
		self.assertEqual("drafts", parsed.stage)
		preparation = lily_cli.build_parser().parse_args(
			[
				"client",
				"draft",
				"--client-dir",
				"c",
				"--templates-dir",
				"t",
				"--stage",
				"preparation",
			]
		)
		self.assertEqual("preparation", preparation.stage)

	def test_the_command_prints_json_and_exits_nonzero_for_a_hold(self) -> None:
		parsed = self.parse()
		result = {"status": "needs_review", "ok": False, "message": "Dropbox is syncing"}
		stdout = io.StringIO()
		with (
			patch.object(lily_cli, "resolve_templates_dir", return_value=Path("t")),
			patch.object(client_workflow, "draft", return_value=result) as draft,
			contextlib.redirect_stdout(stdout),
		):
			with self.assertRaises(SystemExit) as context:
				lily_cli.command_client_draft(parsed)
		self.assertNotEqual(0, context.exception.code)
		self.assertEqual("needs_review", json.loads(stdout.getvalue())["status"])
		draft.assert_called_once()

	def test_drafted_is_a_successful_draft(self) -> None:
		parsed = self.parse()
		result = {"status": "drafted", "ok": True, "message": "Drafted 1 document."}
		stdout = io.StringIO()
		with (
			patch.object(lily_cli, "resolve_templates_dir", return_value=Path("t")),
			patch.object(client_workflow, "draft", return_value=result),
			contextlib.redirect_stdout(stdout),
		):
			lily_cli.command_client_draft(parsed)
		self.assertEqual("drafted", json.loads(stdout.getvalue())["status"])


class RenderBinaryTests(unittest.TestCase):
	def test_a_worktree_uses_the_main_checkout_binary(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			main = Path(temporary) / "lily"
			worktree = main / ".worktrees" / "task"
			worktree.mkdir(parents=True)
			binary = main / "target" / "debug" / "lily-render"
			binary.parent.mkdir(parents=True)
			binary.write_bytes(b"")
			with (
				patch.object(lily_cli, "REPO_ROOT", worktree),
				patch.dict(os.environ, {"LILY_RENDER_BIN": ""}),
			):
				self.assertEqual(binary, lily_cli.resolve_render_binary())


class ClientPrepareCliTests(unittest.TestCase):
	def parse(self):
		return lily_cli.build_parser().parse_args(
			["client", "prepare", "--client-dir", "c"]
		)

	def test_the_parser_targets_the_prepare_command(self) -> None:
		parsed = self.parse()
		self.assertIs(lily_cli.command_client_prepare, parsed.func)
		self.assertIsNone(parsed.templates_dir)

	def test_the_summary_names_the_questionnaire_result(self) -> None:
		parsed = self.parse()
		result = {
			"status": "ready_to_draft",
			"ok": True,
			"message": "ready",
			"client_dir": "/client",
			"templates_dir": "/templates",
			"run_dir": "/run",
			"questionnaire": {
				"status": "converted",
				"ok": True,
				"message": "Built a 13 page questionnaire.",
			},
			"documents": [{"filename": "Engagement Letter - Example (draft).docx"}],
		}
		stdout = io.StringIO()
		with (
			patch.object(lily_cli, "resolve_templates_dir", return_value=Path("/templates")),
			patch.object(client_workflow, "advance", return_value=result) as advance,
			contextlib.redirect_stdout(stdout),
		):
			lily_cli.command_client_prepare(parsed)
		summary = json.loads(stdout.getvalue())
		self.assertEqual("Built a 13 page questionnaire.", summary["message"])
		self.assertEqual("converted", summary["questionnaire"]["status"])
		self.assertEqual("preparation", advance.call_args.kwargs["stage"])


class QuestionnaireRecordImportTests(unittest.TestCase):
	def test_the_importer_creates_the_output_directory_before_writing(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			client = root / "Client"
			client.mkdir()
			questionnaire = client_lifecycle.questionnaire_file(client, "Questionnaire.pdf")
			questionnaire.parent.mkdir(parents=True)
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
				path = lily_cli.import_questionnaire_record(client, output_dir)

			self.assertTrue(output_dir.is_dir())
			self.assertEqual(output_dir / "client-record.lily", path)
			self.assertTrue(path.is_file())
			self.assertEqual(record, json.loads(path.read_text(encoding="utf-8")))
			self.assertEqual(
				[str(binary), "--questionnaire", str(questionnaire)],
				run.call_args.args[0],
			)


class HelperTests(unittest.TestCase):
	def test_long_failure_text_keeps_its_tail(self) -> None:
		text = "x" * 2000 + "\nfinal line"
		kept = client_workflow.last_lines(text, 100)
		self.assertTrue(kept.endswith("final line"))
		self.assertLessEqual(len(kept), 100)
		self.assertEqual("no newline", client_workflow.last_lines("no newline", 100))


class DropboxSyncHelperTests(unittest.TestCase):
	def test_a_filestatus_line_yields_its_status(self) -> None:
		self.assertEqual("up to date", dropbox_sync.parse_filestatus("/client: up to date\n"))
		self.assertEqual(
			"syncing", dropbox_sync.parse_filestatus("/client with: colon: syncing\n")
		)
		self.assertEqual("up to date", dropbox_sync.parse_filestatus("up to date"))
		self.assertIsNone(dropbox_sync.parse_filestatus(""))
		self.assertIsNone(dropbox_sync.parse_filestatus("Dropbox is not running\n"))

	def test_only_up_to_date_counts_as_ready(self) -> None:
		for status in ("up to date", "Up To Date", "up-to-date", "UP_TO_DATE"):
			self.assertTrue(dropbox_sync.is_up_to_date(status), status)
		for status in ("syncing", "uploading", "downloading", "connecting", "paused", "error", "File doesn't exist"):
			self.assertFalse(dropbox_sync.is_up_to_date(status), status)

	def test_inside_root_requires_a_folder_at_or_below_the_root(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary) / "Estate Planning Files"
			child = root / "Flanagan"
			child.mkdir(parents=True)
			self.assertTrue(dropbox_sync.is_inside_root(child, root))
			self.assertTrue(dropbox_sync.is_inside_root(root, root))
			self.assertFalse(
				dropbox_sync.is_inside_root(root.parent / "Old" / "Flanagan", root)
			)


if __name__ == "__main__":
	unittest.main()
