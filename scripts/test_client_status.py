# SPDX-License-Identifier: AGPL-3.0-or-later
"""The read-only client library status report, against synthetic libraries."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))

import client_lifecycle
import client_status
import dropbox_sync
import engagement_agent
import questionnaire_agent

REPO_ROOT = Path(__file__).resolve().parent.parent
ANSWERS = {
	"client": "Alice Example",
	"values": {"a.client.first_name": "Alice"},
	"checks": {},
	"review": [],
}
OK_VALIDATION = {
	"ok": True,
	"page_count": 13,
	"mismatches": [],
	"missing_fields": [],
	"extra_values": [],
}
WILL = {
	"id": "doc-will",
	"template_rel_path": "Will Template.docx",
	"proposed_filename": "Will - Alice Example.docx",
	"draft_ready": True,
}
HIPAA = {
	"id": "doc-hipaa",
	"template_rel_path": "HIPAA Template.docx",
	"proposed_filename": "HIPAA - Alice Example.docx",
	"draft_ready": True,
}
BLOCKED = {
	"id": "doc-blocked",
	"template_rel_path": "Trust Template.docx",
	"proposed_filename": "Trust - Alice Example.docx",
	"draft_ready": False,
	"notes": "The trust needs a named trustee.",
}
STAGES = client_lifecycle.STAGE_DIRS


def write_answers(client: Path, review: list | None = None) -> Path:
	path = client_lifecycle.questionnaire_file(client, questionnaire_agent.ANSWERS_FILE)
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps({**ANSWERS, "review": review or []}) + "\n")
	return path


def write_validated_questionnaire(client: Path, review: list | None = None) -> Path:
	"""The answers, the built PDF, and a receipt the gate accepts."""
	answers = write_answers(client, review)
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
	return pdf


def write_engagement(client: Path, **fields) -> Path:
	directory = client / client_lifecycle.ENGAGEMENT_DIR
	directory.mkdir(parents=True, exist_ok=True)
	record = {
		"schema_version": 1,
		"signed_engagement": True,
		"payment_received": True,
		"signing_date": "2026-12-02",
		"sources": {},
		"review": [],
		"source_files": [],
	}
	record.update(fields)
	path = directory / engagement_agent.ENGAGEMENT_JSON
	path.write_text(json.dumps(record) + "\n")
	return path


def record_importer(requirements: list):
	"""A stand-in for lily_cli.import_questionnaire_record."""

	def importer(client_dir: Path, output_dir: Path) -> Path:
		output_dir = Path(output_dir)
		output_dir.mkdir(parents=True, exist_ok=True)
		path = output_dir / "client-record.lily"
		path.write_text(
			json.dumps({"lily_type": "client", "required_documents": requirements})
		)
		return path

	return importer


def snapshot(root: Path) -> dict:
	"""Every entry's mode, size, and modification time, for a mutation check."""
	return {
		str(path.relative_to(root)): (
			path.lstat().st_mode,
			path.lstat().st_size,
			path.lstat().st_mtime_ns,
		)
		for path in sorted(root.rglob("*"))
	}


class StatusTestCase(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.root = Path(self.temporary.name)
		self.library = self.root / "Library"
		self.library.mkdir()
		self.work = self.root / "work"
		self.outside = self.root / "No Dropbox"

	def tearDown(self) -> None:
		self.temporary.cleanup()

	def matter(self, relative: str, stages: tuple = STAGES) -> Path:
		path = self.library / relative
		path.mkdir(parents=True, exist_ok=True)
		for stage in stages:
			(path / stage).mkdir(exist_ok=True)
		return path

	def scan(
		self,
		*,
		check_sync: bool = False,
		sync_root=None,
		sync_cli=None,
		importer=None,
		library=None,
	) -> dict:
		with patch.object(
			client_status,
			"import_questionnaire_record",
			side_effect=importer or record_importer([]),
		):
			return client_status.scan_library(
				library or self.library,
				check_sync=check_sync,
				sync_root=sync_root or self.outside,
				sync_cli=sync_cli,
				run_root=self.work,
			)

	def only_matter(self, report: dict) -> dict:
		self.assertEqual(1, len(report["matters"]), report)
		return report["matters"][0]


# ── The bounded walk ────────────────────────────────────────────────────────


class BoundedScanTests(StatusTestCase):
	def test_open_direct_matters_are_found(self) -> None:
		first = self.matter("Estate Planning Open/Flanagan, Timothy and Jessie")
		second = self.matter("Estate Planning Open/Bicudo, Courtney")

		report = self.scan()

		self.assertEqual(
			sorted([str(first), str(second)]),
			[matter["path"] for matter in report["matters"]],
		)
		self.assertEqual(
			"Flanagan, Timothy and Jessie",
			next(matter["name"] for matter in report["matters"] if matter["path"] == str(first)),
		)

	def test_closed_letter_buckets_are_walked_and_other_buckets_are_not(self) -> None:
		matter = self.matter("Estate Planning Closed/A/Ables, Pamela and Samuel")
		self.matter("Estate Planning Closed/2010-2015 clients/Old, Person")
		self.matter("Estate Planning Closed/B/Bloemker")

		report = self.scan(library=self.library / "Estate Planning Closed")

		self.assertEqual(
			[str(matter), str(self.library / "Estate Planning Closed/B/Bloemker")],
			[sorted_matter["path"] for sorted_matter in sorted(report["matters"], key=lambda item: item["path"])],
		)
		self.assertNotIn(
			"Estate Planning Closed/2010-2015 clients/Old, Person",
			[matter["path"] for matter in report["matters"]],
		)

	def test_a_library_root_walks_open_matters_and_closed_letter_buckets(self) -> None:
		self.matter("Estate Planning Open/Flanagan, Timothy and Jessie")
		self.matter("Estate Planning Closed/A/Ables, Pamela and Samuel")
		self.matter("Estate Planning Closed/2010-2015 clients/Old, Person")

		report = self.scan()

		self.assertEqual(
			{
				"Estate Planning Open/Flanagan, Timothy and Jessie",
				"Estate Planning Closed/A/Ables, Pamela and Samuel",
			},
			{
				matter["path"].replace(str(self.library) + "/", "")
				for matter in report["matters"]
			},
		)
		self.assertGreaterEqual(report["skipped_non_matters"], 1)

	def test_generic_root_recognizes_markers_and_person_names(self) -> None:
		self.matter("Clients/Marked Matter", stages=(client_lifecycle.SOURCE_DIR,))
		self.matter("Clients/Adams, Geraldine and Schrandt, Donald", stages=())
		legacy = self.matter("Clients/Legacy Matter", stages=())
		(legacy / "Client.lily").write_text("{}")
		with_pdf = self.matter("Clients/Only Questionnaire", stages=())
		pdf = client_lifecycle.questionnaire_file(with_pdf, questionnaire_agent.OUTPUT_PDF)
		pdf.parent.mkdir(parents=True)
		pdf.write_bytes(b"%PDF-1.4 blank")
		self.matter("Clients/Notes", stages=())

		report = self.scan()

		self.assertEqual(
			{
				"Marked Matter",
				"Adams, Geraldine and Schrandt, Donald",
				"Legacy Matter",
				"Only Questionnaire",
			},
			{matter["name"] for matter in report["matters"]},
		)
		by_name = {matter["name"]: matter for matter in report["matters"]}
		self.assertEqual("legacy", by_name["Legacy Matter"]["organization"])
		self.assertEqual("canonical", by_name["Marked Matter"]["organization"])

	def test_a_plain_folder_without_markers_or_a_name_is_skipped(self) -> None:
		self.matter("Clients/Notes", stages=())
		report = self.scan()
		self.assertEqual([], report["matters"])
		self.assertEqual(1, report["skipped_non_matters"])

	def test_the_walk_stops_two_levels_below_the_root(self) -> None:
		top = self.matter("Bucket/One")
		self.matter("Bucket/Two/Three/Four")

		report = self.scan()

		self.assertIn(str(top), [matter["path"] for matter in report["matters"]])
		self.assertEqual(1, len(report["matters"]))
		self.assertNotIn(
			"Four", [matter["name"] for matter in report["matters"]]
		)

	def test_dotfolders_the_inbox_and_symlinks_are_never_entered(self) -> None:
		real = self.matter("Clients/Real, Matter")
		(self.library / ".hidden").mkdir()
		(self.library / "_Inbox from Parker").mkdir()
		link = self.library / "Clients/Linked, Matter"
		link.symlink_to(real)

		report = self.scan()

		self.assertEqual([str(real)], [matter["path"] for matter in report["matters"]])
		self.assertGreaterEqual(report["skipped_non_matters"], 3)

	def test_a_lily_name_marks_a_matter_and_is_never_read(self) -> None:
		matter = self.matter("Closed Client", stages=())
		lily = matter / "Client.lily"
		lily.write_bytes(b"this is not json at all")
		lily.chmod(0o000)
		try:
			report = self.scan()
		finally:
			lily.chmod(0o600)

		self.assertEqual("Closed Client", self.only_matter(report)["name"])
		self.assertEqual("legacy", self.only_matter(report)["organization"])

	def test_the_report_counts_scanned_directories_and_skipped_matters(self) -> None:
		self.matter("Clients/Real, Matter", stages=())
		self.matter("Clients/Not A Matter", stages=())
		self.matter("Estate Planning Open/Flanagan, Timothy and Jessie")
		(self.library / ".hidden").mkdir()
		(self.library / "_Inbox from Parker").mkdir()
		(self.library / questionnaire_agent.OUTPUT_PDF).write_bytes(b"%PDF-1.4 loose")

		report = self.scan()

		# Root, the Clients bucket, the matter in it, the open archive, and the
		# open matter; the other non-matter folders are counted, never entered.
		self.assertEqual(5, report["scanned_directories"])
		self.assertEqual(3, report["skipped_non_matters"])
		self.assertEqual(str(self.library.resolve()), report["root"])


# ── Dropbox sync ────────────────────────────────────────────────────────────


class SyncBatchTests(StatusTestCase):
	def recorder(self, statuses=None, *, returncode: int = 0, stderr: str = "", stdout: str | None = None):
		calls = []

		def run(cli, folders):
			calls.append((cli, [str(folder) for folder in folders]))
			if stdout is not None:
				output = stdout
			else:
				output = "\n".join(
					f"{folder}: {(statuses or {}).get(folder.name, 'up to date')}"
					for folder in folders
				)
			return subprocess.CompletedProcess(
				[cli, "filestatus", *[str(folder) for folder in folders]],
				returncode,
				output + "\n",
				stderr,
			)

		return calls, run

	def inside_matters(self) -> list[Path]:
		return [
			self.matter("Estate Planning Open/Flanagan, Timothy and Jessie"),
			self.matter("Estate Planning Open/Bicudo, Courtney"),
		]

	def test_every_inside_matter_is_checked_in_one_subprocess(self) -> None:
		matters = self.inside_matters()
		calls, run = self.recorder()

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		self.assertEqual(1, len(calls))
		self.assertEqual(sorted(str(matter) for matter in matters), calls[0][1])
		self.assertEqual(["ready", "ready"], [matter["sync"]["state"] for matter in report["matters"]])
		self.assertEqual(
			["up to date", "up to date"],
			[matter["sync"]["status"] for matter in report["matters"]],
		)

	def test_only_up_to_date_is_ready(self) -> None:
		self.inside_matters()
		statuses = {
			"Flanagan, Timothy and Jessie": "syncing",
			"Bicudo, Courtney": "up to date",
		}
		calls, run = self.recorder(statuses)

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		by_name = {matter["name"]: matter for matter in report["matters"]}
		self.assertEqual("not_ready", by_name["Flanagan, Timothy and Jessie"]["sync"]["state"])
		self.assertEqual("syncing", by_name["Flanagan, Timothy and Jessie"]["sync"]["status"])
		self.assertIn("up to date", by_name["Flanagan, Timothy and Jessie"]["message"])
		self.assertEqual("wait_for_sync", by_name["Flanagan, Timothy and Jessie"]["next_step"])
		self.assertEqual("ready", by_name["Bicudo, Courtney"]["sync"]["state"])

	def test_a_path_with_a_colon_keeps_its_own_status_in_a_batch(self) -> None:
		self.matter("Estate Planning Open/Smith, A: B")
		self.matter("Estate Planning Open/Jones, C")
		calls, run = self.recorder(
			{"Smith, A: B": "paused", "Jones, C": "up to date"}
		)

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		self.assertEqual(1, len(calls))
		by_name = {matter["name"]: matter for matter in report["matters"]}
		self.assertEqual("not_ready", by_name["Smith, A: B"]["sync"]["state"])
		self.assertEqual("paused", by_name["Smith, A: B"]["sync"]["status"])
		self.assertEqual("ready", by_name["Jones, C"]["sync"]["state"])

	def test_a_batch_failure_holds_every_inside_matter_with_the_same_answer(self) -> None:
		self.inside_matters()
		calls, run = self.recorder(returncode=1, stderr="Dropbox is not running")

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		self.assertEqual(1, len(calls))
		messages = {matter["sync"]["message"] for matter in report["matters"]}
		self.assertEqual(1, len(messages))
		self.assertIn("Dropbox is not running", messages.pop())
		for matter in report["matters"]:
			self.assertEqual("not_ready", matter["sync"]["state"])
			self.assertIsNone(matter["sync"]["status"])
			self.assertEqual("wait_for_sync", matter["next_step"])

	def test_unreadable_output_holds_each_folder(self) -> None:
		self.inside_matters()
		calls, run = self.recorder(stdout="Dropbox is not running")

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		self.assertEqual(1, len(calls))
		for matter in report["matters"]:
			self.assertEqual("not_ready", matter["sync"]["state"])
			self.assertIn("no readable status", matter["sync"]["message"])

	def test_an_unexpected_path_never_lends_its_status_to_a_folder(self) -> None:
		# Two readable lines and two folders: pairing them by output order would
		# hand both folders an "up to date" that belongs to neither of them.
		self.inside_matters()
		calls, run = self.recorder(
			stdout="/elsewhere/One: up to date\n/elsewhere/Two: up to date"
		)

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		self.assertEqual(1, len(calls))
		for matter in report["matters"]:
			self.assertEqual("not_ready", matter["sync"]["state"])
			self.assertIsNone(matter["sync"]["status"])
			self.assertIn("no readable status", matter["sync"]["message"])
			self.assertEqual("wait_for_sync", matter["next_step"])

	def test_a_missing_line_holds_that_folder_instead_of_borrowing_another(self) -> None:
		matters = sorted(self.inside_matters(), key=lambda path: path.name)
		calls, run = self.recorder(stdout=f"{matters[0]}: up to date")

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		self.assertEqual(1, len(calls))
		by_name = {matter["name"]: matter for matter in report["matters"]}
		self.assertEqual("ready", by_name[matters[0].name]["sync"]["state"])
		held = by_name[matters[1].name]["sync"]
		self.assertEqual("not_ready", held["state"])
		self.assertIsNone(held["status"])
		self.assertIn("no readable status", held["message"])
		self.assertEqual("wait_for_sync", by_name[matters[1].name]["next_step"])

	def test_a_path_printed_twice_is_ambiguous_and_held(self) -> None:
		matters = sorted(self.inside_matters(), key=lambda path: path.name)
		line = f"{matters[0]}: up to date"
		calls, run = self.recorder(stdout=f"{line}\n{line}")

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			report = self.scan(check_sync=True, sync_root=self.library, sync_cli="fake-dropbox")

		self.assertEqual(1, len(calls))
		for matter in report["matters"]:
			self.assertEqual("not_ready", matter["sync"]["state"])
			self.assertIsNone(matter["sync"]["status"])

	def test_a_folder_outside_the_root_is_not_applicable_and_runs_no_command(self) -> None:
		self.inside_matters()

		with patch.object(
			dropbox_sync,
			"_run_filestatus",
			side_effect=AssertionError("a folder outside Dropbox must not run the CLI"),
		):
			report = self.scan(check_sync=True, sync_root=self.outside, sync_cli="fake-dropbox")

		for matter in report["matters"]:
			self.assertEqual("not_applicable", matter["sync"]["state"])
			self.assertIsNone(matter["sync"]["status"])
			self.assertIn("outside the Dropbox root", matter["sync"]["message"])

	def test_no_sync_skips_every_check(self) -> None:
		self.inside_matters()

		with patch.object(
			client_status.dropbox_sync,
			"check_many",
			side_effect=AssertionError("--no-sync must not check Dropbox"),
		):
			report = self.scan(check_sync=False, sync_root=self.library)

		for matter in report["matters"]:
			self.assertEqual("not_checked", matter["sync"]["state"])
			self.assertIsNone(matter["sync"]["status"])
			self.assertIn("--no-sync", matter["sync"]["message"])

	def test_a_missing_folder_inside_the_root_is_held_without_a_command(self) -> None:
		missing = self.library / "Not Created"
		with patch.object(
			dropbox_sync,
			"_run_filestatus",
			side_effect=AssertionError("a missing folder must not run the CLI"),
		):
			readings = dropbox_sync.check_many([missing], root=self.library, cli="fake-dropbox")

		reading = readings[str(missing)]
		self.assertFalse(reading["ready"])
		self.assertIn("does not exist", reading["message"])

	def test_the_single_check_reads_the_same_answer(self) -> None:
		matter = self.matter("Estate Planning Open/Flanagan, Timothy and Jessie")
		_, run = self.recorder({"Flanagan, Timothy and Jessie": "syncing"})

		with patch.object(dropbox_sync, "_run_filestatus", side_effect=run):
			reading = dropbox_sync.check(matter, root=self.library, cli="fake-dropbox")

		self.assertTrue(reading["applies"])
		self.assertFalse(reading["ready"])
		self.assertEqual("syncing", reading["status"])


class FilestatusParsingTests(unittest.TestCase):
	def test_a_bare_status_is_read_only_for_one_folder(self) -> None:
		one = [Path("/library/One")]
		self.assertEqual(
			{"/library/One": "up to date"},
			dropbox_sync.parse_filestatuses("up to date", one),
		)
		two = [Path("/library/One"), Path("/library/Two")]
		self.assertEqual(
			{"/library/One": None, "/library/Two": None},
			dropbox_sync.parse_filestatuses("up to date", two),
		)

	def test_a_batch_line_is_matched_by_its_path_not_its_position(self) -> None:
		folders = [Path("/library/One"), Path("/library/Two")]
		self.assertEqual(
			{"/library/One": "up to date", "/library/Two": "syncing"},
			dropbox_sync.parse_filestatuses(
				"/library/Two: syncing\n/library/One: up to date\n", folders
			),
		)

	def test_one_folder_keeps_the_single_check_reading(self) -> None:
		# The single check has always read the one answer whatever path the
		# command echoes; that is the one place a bare or prefixed status fits.
		self.assertEqual(
			{"/library/One": "up to date"},
			dropbox_sync.parse_filestatuses("/somewhere else: up to date", [Path("/library/One")]),
		)


# ── Questionnaire, engagement, documents ────────────────────────────────────


class QuestionnaireTests(StatusTestCase):
	def questionnaire(self, client: Path) -> dict:
		report = self.scan(library=client.parent)
		matter = next(item for item in report["matters"] if item["path"] == str(client))
		return matter["questionnaire"]

	def test_missing(self) -> None:
		client = self.matter("Clients/Missing")
		state = self.questionnaire(client)
		self.assertEqual("missing", state["state"])
		self.assertFalse(state["present"])
		self.assertIn("No questionnaire", state["problem"])

	def test_a_pdf_without_answers_or_a_receipt_is_a_valid_legacy_questionnaire(self) -> None:
		client = self.matter("Clients/Legacy")
		pdf = client_lifecycle.questionnaire_file(client, questionnaire_agent.OUTPUT_PDF)
		pdf.parent.mkdir(parents=True, exist_ok=True)
		pdf.write_bytes(b"%PDF-1.4 legacy")
		state = self.questionnaire(client)
		self.assertEqual("ready", state["state"])
		self.assertTrue(state["present"])
		self.assertIsNone(state["problem"])

	def test_answers_without_a_receipt_are_unvalidated(self) -> None:
		client = self.matter("Clients/Unvalidated")
		pdf = client_lifecycle.questionnaire_file(client, questionnaire_agent.OUTPUT_PDF)
		pdf.parent.mkdir(parents=True, exist_ok=True)
		pdf.write_bytes(b"%PDF-1.4 built")
		write_answers(client)
		state = self.questionnaire(client)
		self.assertEqual("unvalidated", state["state"])
		self.assertIn("No Questionnaire Validation.json", state["problem"])

	def test_pending_review_items_are_counted(self) -> None:
		client = self.matter("Clients/Review")
		write_validated_questionnaire(
			client,
			review=[
				{"field": "a.client.dob", "note": "The date is illegible."},
				{"field": "b.client.name", "note": "The name is ambiguous."},
			],
		)
		state = self.questionnaire(client)
		self.assertEqual("review", state["state"])
		self.assertEqual(2, state["review_count"])
		self.assertIn("a.client.dob", state["problem"])

	def test_unreadable_answers_never_abort_the_scan(self) -> None:
		broken = self.matter("Clients/Broken")
		pdf = client_lifecycle.questionnaire_file(broken, questionnaire_agent.OUTPUT_PDF)
		pdf.parent.mkdir(parents=True, exist_ok=True)
		pdf.write_bytes(b"%PDF-1.4 built")
		answers = client_lifecycle.questionnaire_file(broken, questionnaire_agent.ANSWERS_FILE)
		answers.write_text("not json")
		questionnaire_agent.write_validation_receipt(
			broken,
			ok=True,
			status="converted",
			message="Built.",
			page_count=1,
			answers=answers,
			questionnaire=pdf,
		)
		fine = self.matter("Clients/Fine")

		report = self.scan(library=self.library / "Clients")

		by_name = {matter["name"]: matter for matter in report["matters"]}
		self.assertEqual("unvalidated", by_name["Broken"]["questionnaire"]["state"])
		self.assertIn("not valid JSON", by_name["Broken"]["questionnaire"]["problem"])
		self.assertEqual("missing", by_name["Fine"]["questionnaire"]["state"])

	def test_a_stale_receipt_is_unvalidated(self) -> None:
		client = self.matter("Clients/Stale")
		write_validated_questionnaire(client)
		answers = client_lifecycle.questionnaire_file(client, questionnaire_agent.ANSWERS_FILE)
		answers.write_text(answers.read_text().replace('"Alice"', '"Alicia"'))
		state = self.questionnaire(client)
		self.assertEqual("unvalidated", state["state"])
		self.assertIn("changed since", state["problem"])


class EngagementTests(StatusTestCase):
	def engagement(self, client: Path) -> dict:
		report = self.scan()
		matter = next(item for item in report["matters"] if item["path"] == str(client))
		return matter["engagement"]

	def test_missing(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		state = self.engagement(client)
		self.assertEqual("missing", state["state"])
		self.assertFalse(state["present"])
		self.assertIsNone(state["signing_date"])

	def test_unreadable(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		directory = client / client_lifecycle.ENGAGEMENT_DIR
		directory.mkdir(parents=True, exist_ok=True)
		(directory / engagement_agent.ENGAGEMENT_JSON).write_text("not json")
		state = self.engagement(client)
		self.assertEqual("unreadable", state["state"])
		self.assertTrue(state["present"])
		self.assertIn("not a readable engagement record", state["reasons"][0])

	def test_review_names_what_is_missing(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		write_engagement(client, payment_received=False)
		state = self.engagement(client)
		self.assertEqual("review", state["state"])
		self.assertEqual("2026-12-02", state["signing_date"])
		self.assertTrue(any("Payment" in reason for reason in state["reasons"]))

	def test_ready_carries_the_signing_date(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		write_engagement(client)
		state = self.engagement(client)
		self.assertEqual("ready", state["state"])
		self.assertEqual("2026-12-02", state["signing_date"])
		self.assertEqual([], state["reasons"])


class DocumentsTests(StatusTestCase):
	def matter_with_pdf(self, relative: str) -> Path:
		client = self.matter(relative)
		pdf = client_lifecycle.questionnaire_file(client, questionnaire_agent.OUTPUT_PDF)
		pdf.parent.mkdir(parents=True, exist_ok=True)
		pdf.write_bytes(b"%PDF-1.4 built")
		return client

	def test_counts_come_from_the_plan(self) -> None:
		client = self.matter_with_pdf("Flanagan, Timothy and Jessie")
		drafts = client / client_lifecycle.DRAFTS_DIR
		drafts.mkdir(parents=True, exist_ok=True)
		(drafts / "HIPAA - Alice Example (draft).docx").write_bytes(b"filed")
		report = self.scan(importer=record_importer([WILL, HIPAA, BLOCKED]))
		documents = self.only_matter(report)["documents"]
		self.assertEqual(3, documents["required"])
		self.assertEqual(1, documents["ready"])
		self.assertEqual(1, documents["filed"])
		self.assertEqual(1, documents["blocked"])
		self.assertIsNone(documents["error"])

	def test_the_import_is_staged_under_the_run_root_and_not_in_the_client(self) -> None:
		client = self.matter_with_pdf("Flanagan, Timothy and Jessie")
		inputs: list[Path] = []
		importer = record_importer([WILL])

		def recording(client_dir, output_dir):
			inputs.append(Path(output_dir).resolve())
			return importer(client_dir, output_dir)

		self.scan(importer=recording)

		self.assertEqual(1, len(inputs))
		self.assertTrue(inputs[0].is_relative_to(self.work.resolve()), str(inputs[0]))
		self.assertEqual(
			[],
			[path for path in client.rglob("*") if "client-status" in str(path)],
		)

	def test_no_questionnaire_means_no_import(self) -> None:
		self.matter("Flanagan, Timothy and Jessie")

		def importer(*args):
			raise AssertionError("a folder without Questionnaire.pdf must not import")

		report = self.scan(importer=importer)
		documents = self.only_matter(report)["documents"]
		self.assertEqual(0, documents["required"])
		self.assertIsNone(documents["error"])

	def test_one_bad_questionnaire_does_not_hide_the_other_matters(self) -> None:
		bad = self.matter_with_pdf("Smith, Bad")
		good = self.matter_with_pdf("Smith, Good")
		write_engagement(bad)
		write_engagement(good)
		fine_importer = record_importer([WILL])

		def importer(client_dir, output_dir):
			if Path(client_dir) == bad:
				print(json.dumps({"error": "PDF has no AcroForm"}), file=sys.stderr)
				raise SystemExit(1)
			return fine_importer(client_dir, output_dir)

		report = self.scan(library=self.library, importer=importer)

		by_name = {matter["name"]: matter for matter in report["matters"]}
		self.assertEqual("unreadable_intake", by_name["Smith, Bad"]["documents"]["error"]["kind"])
		self.assertEqual("preparation", by_name["Smith, Bad"]["next_step"])
		self.assertEqual(1, by_name["Smith, Good"]["documents"]["required"])
		self.assertEqual("ready", by_name["Smith, Good"]["questionnaire"]["state"])

	def test_a_missing_renderer_is_this_matter_s_error(self) -> None:
		bad = self.matter_with_pdf("Smith, Bad")
		fine = self.matter_with_pdf("Smith, Good")
		write_engagement(bad)
		write_engagement(fine)
		fine_importer = record_importer([WILL])

		def importer(client_dir, output_dir):
			if Path(client_dir) != fine:
				print(
					json.dumps({"error": "lily-render not found: /repo/target/debug/lily-render"}),
					file=sys.stderr,
				)
				raise SystemExit(1)
			return fine_importer(client_dir, output_dir)

		report = self.scan(importer=importer)

		by_name = {matter["name"]: matter for matter in report["matters"]}
		self.assertEqual("missing_renderer", by_name["Smith, Bad"]["documents"]["error"]["kind"])
		self.assertEqual("ready", by_name["Smith, Bad"]["questionnaire"]["state"])
		self.assertEqual("review", by_name["Smith, Bad"]["next_step"])
		self.assertEqual(1, by_name["Smith, Good"]["documents"]["required"])

	def test_an_unreadable_intake_marks_the_questionnaire_unreadable(self) -> None:
		client = self.matter_with_pdf("Smith, Scanned")
		write_engagement(client)

		def importer(*args):
			print(json.dumps({"error": "PDF has no AcroForm"}), file=sys.stderr)
			raise SystemExit(1)

		matter = self.only_matter(self.scan(importer=importer))

		self.assertEqual("unreadable", matter["questionnaire"]["state"])
		self.assertEqual("PDF has no AcroForm", matter["questionnaire"]["problem"])
		self.assertEqual("unreadable_intake", matter["documents"]["error"]["kind"])
		self.assertEqual("preparation", matter["next_step"])
		self.assertIn("Convert or transcribe", matter["message"])

	def test_a_fillable_legacy_pdf_stays_ready_and_plans_documents(self) -> None:
		client = self.matter_with_pdf("Smith, Fillable")
		write_engagement(client)

		matter = self.only_matter(self.scan(importer=record_importer([WILL])))

		self.assertEqual("ready", matter["questionnaire"]["state"])
		self.assertIsNone(matter["questionnaire"]["problem"])
		self.assertEqual(1, matter["documents"]["required"])
		self.assertIsNone(matter["documents"]["error"])
		self.assertEqual("draft", matter["next_step"])


class SignedCountTests(StatusTestCase):
	def test_signed_documents_are_counted_and_notes_are_not(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		signed = client / client_lifecycle.SIGNED_DIR
		signed.mkdir(parents=True, exist_ok=True)
		(signed / "Will - Alice Example.pdf").write_bytes(b"%PDF")
		(signed / "HIPAA - Alice Example.docx").write_bytes(b"docx")
		(signed / "Review Notes.md").write_text("# Review Notes\n")
		(signed / "Signing Date.md").write_text("# Signing Date\n")
		(signed / "Engagement Notes.docx").write_bytes(b"docx")
		(signed / ".hidden.pdf").write_bytes(b"%PDF")
		(signed / "Old").mkdir()
		(signed / "Old" / "Deed - Alice Example.pdf").write_bytes(b"%PDF")
		(signed / "Client.lily").write_text("{}")
		client.joinpath("2 - Executed Docs").mkdir()
		(client / "2 - Executed Docs" / "Old - Alice Example.pdf").write_bytes(b"%PDF")

		matter = self.only_matter(self.scan())

		self.assertEqual(3, matter["signed_count"])
		self.assertEqual("signed", matter["next_step"])

	def test_a_folder_is_never_a_signed_document(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		signed = client / client_lifecycle.SIGNED_DIR
		signed.mkdir(parents=True, exist_ok=True)
		(signed / "Will.pdf").mkdir()
		self.assertEqual(0, self.only_matter(self.scan())["signed_count"])


class OrganizationTests(StatusTestCase):
	def organization(self, stages=(), files=()) -> str:
		path = self.matter("Flanagan, Timothy and Jessie", stages=())
		for stage in stages:
			(path / stage).mkdir(exist_ok=True)
		for name in files:
			(path / name).write_text("{}")
		return self.only_matter(self.scan())["organization"]

	def test_canonical(self) -> None:
		self.assertEqual("canonical", self.organization(STAGES))

	def test_legacy_when_only_old_stage_names_exist(self) -> None:
		self.assertEqual(
			"legacy", self.organization(("0 - Source Files", "1 - Drafts", "2 - Executed Docs"))
		)

	def test_legacy_when_no_stage_folder_exists(self) -> None:
		self.assertEqual("legacy", self.organization((), ("Client.lily",)))

	def test_legacy_when_questionnaire_files_stay_at_the_root(self) -> None:
		self.assertEqual(
			"legacy",
			self.organization((client_lifecycle.SOURCE_DIR,), ("Questionnaire.pdf",)),
		)

	def test_conflict_when_the_questionnaire_files_exist_in_both_places(self) -> None:
		self.assertEqual(
			"conflict",
			self.organization(
				(client_lifecycle.SOURCE_DIR, client_lifecycle.PREPARATION_DIR),
				("Questionnaire.pdf",),
			),
		)

	def test_conflict_when_both_names_of_one_stage_exist(self) -> None:
		self.assertEqual(
			"conflict",
			self.organization(("0 - Setup", client_lifecycle.SOURCE_DIR)),
		)


# ── The lifecycle ───────────────────────────────────────────────────────────


class LifecycleTests(StatusTestCase):
	def lifecycle(self, client: Path) -> list[dict]:
		report = self.scan()
		matter = next(item for item in report["matters"] if item["path"] == str(client))
		return matter["lifecycle"]

	def test_a_fresh_matter_names_each_step_and_its_action(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		steps = {step["id"]: step for step in self.lifecycle(client)}
		self.assertEqual("ready", steps["source"]["state"])
		self.assertEqual("organize", steps["source"]["action"])
		self.assertEqual("missing", steps["preparation"]["state"])
		self.assertEqual("prepare", steps["preparation"]["action"])
		self.assertEqual("missing", steps["engagement"]["state"])
		self.assertEqual("engagement", steps["engagement"]["action"])
		self.assertEqual("waiting", steps["drafts"]["state"])
		self.assertEqual("draft", steps["drafts"]["action"])
		self.assertEqual("waiting", steps["finals"]["state"])
		self.assertEqual("finalize", steps["finals"]["action"])
		self.assertEqual("waiting", steps["signed"]["state"])
		self.assertEqual("signed", steps["signed"]["action"])

	def test_a_folder_missing_a_step_is_organized_first(self) -> None:
		client = self.matter(
			"Flanagan, Timothy and Jessie", stages=(client_lifecycle.SOURCE_DIR,)
		)
		steps = {step["id"]: step for step in self.lifecycle(client)}
		self.assertEqual("review", steps["source"]["state"])
		self.assertIn("1 - Preparation", steps["source"]["detail"])

	def test_a_complete_matter_marks_each_step(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		write_validated_questionnaire(client)
		(
			client
			/ client_lifecycle.PREPARATION_DIR
			/ "Engagement Letter - Alice Example (draft).docx"
		).write_bytes(b"letter")
		write_engagement(client)
		drafts = client / client_lifecycle.DRAFTS_DIR
		(drafts / "Will - Alice Example (draft).docx").write_bytes(b"review")
		finals = client / client_lifecycle.FINALS_DIR
		(finals / "Will - Alice Example (ready).pdf").write_bytes(b"%PDF")
		signed = client / client_lifecycle.SIGNED_DIR
		(signed / "Will - Alice Example (signed).pdf").write_bytes(b"%PDF")
		report = self.scan(importer=record_importer([WILL]))
		matter = next(
			item for item in report["matters"] if item["path"] == str(client)
		)
		steps = {step["id"]: step for step in matter["lifecycle"]}
		self.assertEqual("ready", steps["source"]["state"])
		self.assertEqual("complete", steps["preparation"]["state"])
		self.assertEqual("ready", steps["engagement"]["state"])
		self.assertEqual("complete", steps["drafts"]["state"])
		self.assertEqual("complete", steps["finals"]["state"])
		self.assertEqual("complete", steps["signed"]["state"])
		self.assertEqual(1, matter["finals_count"])
		self.assertEqual(1, matter["drafts_present"])

	def test_one_client_can_be_read_without_a_library_scan(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		matter = client_status.inspect_client(client, check_sync=False)
		self.assertEqual(str(client), matter["path"])
		self.assertEqual(6, len(matter["lifecycle"]))
		self.assertEqual("source", matter["lifecycle"][0]["id"])


# ── Next-step precedence ────────────────────────────────────────────────────


def complete_matter(**overrides) -> dict:
	"""A matter whose every gate passes, so one override proves one rule."""
	matter = {
		"path": "/library/Flanagan, Timothy and Jessie",
		"name": "Flanagan, Timothy and Jessie",
		"organization": "canonical",
		"sync": {"state": "ready", "status": "up to date", "message": ""},
		"questionnaire": {"state": "ready", "present": True, "review_count": 0, "problem": None},
		"engagement_letter": {
			"state": "present",
			"filename": "Engagement Letter - Client.docx",
		},
		"engagement": {"state": "ready", "present": True, "signing_date": "2026-12-02", "reasons": []},
		"documents": {"required": 2, "ready": 0, "filed": 2, "blocked": 0, "error": None},
		"signed_count": 0,
		"finals_count": 2,
		"drafts_present": 2,
	}
	matter.update(overrides)
	return matter


class NamingTests(StatusTestCase):
	def naming_matter(self) -> Path:
		client = self.matter("Clients/Flanagan, Jessie and Timothy")
		(
			client
			/ client_lifecycle.PREPARATION_DIR
			/ "Questionnaire - Jessie and Timothy Flanagan.pdf"
		).write_bytes(b"%PDF")
		(
			client
			/ client_lifecycle.PREPARATION_DIR
			/ "Engagement Letter - Jessie and Timothy Flanagan (draft).docx"
		).write_bytes(b"letter")
		(
			client
			/ client_lifecycle.PREPARATION_DIR
			/ "Engagement Letter - Jessie and Timothy Flanagan (ready).pdf"
		).write_bytes(b"%PDF")
		return client

	def matter_report(self) -> dict:
		return self.only_matter(self.scan())

	def steps(self, matter: dict) -> dict:
		return {step["id"]: step for step in matter["lifecycle"]}

	def test_a_folder_in_the_convention_has_no_naming_issues(self) -> None:
		client = self.naming_matter()
		(
			client
			/ client_lifecycle.DRAFTS_DIR
			/ "Last Will - Jessie Flanagan (draft).docx"
		).write_bytes(b"draft")
		(
			client
			/ client_lifecycle.FINALS_DIR
			/ "Last Will - Jessie Flanagan (ready).pdf"
		).write_bytes(b"%PDF")
		(
			client
			/ client_lifecycle.SIGNED_DIR
			/ "Last Will - Jessie Flanagan (signed).pdf"
		).write_bytes(b"%PDF")

		matter = self.matter_report()
		self.assertEqual("ready", matter["naming"]["state"])
		self.assertEqual([], matter["naming"]["structural"])
		self.assertEqual([], matter["naming"]["advisory"])
		self.assertEqual("ready", self.steps(matter)["source"]["state"])

	def test_a_ready_pdf_in_drafts_is_structural_and_holds_source(self) -> None:
		client = self.naming_matter()
		(
			client
			/ client_lifecycle.DRAFTS_DIR
			/ "Last Will - Jessie Flanagan (ready).pdf"
		).write_bytes(b"%PDF")

		matter = self.matter_report()
		self.assertEqual("review", matter["naming"]["state"])
		self.assertEqual("misplaced", matter["naming"]["structural"][0]["kind"])
		self.assertEqual("review", self.steps(matter)["source"]["state"])
		self.assertIn("Organize", self.steps(matter)["source"]["detail"])

	def test_the_retired_review_marker_is_structural(self) -> None:
		client = self.naming_matter()
		(
			client
			/ client_lifecycle.DRAFTS_DIR
			/ "Last Will - Jessie Flanagan (review).docx"
		).write_bytes(b"draft")

		matter = self.matter_report()
		self.assertEqual("review", matter["naming"]["state"])
		self.assertEqual("legacy-review", matter["naming"]["structural"][0]["kind"])

	def test_a_fixed_questionnaire_name_is_advisory_not_blocking(self) -> None:
		client = self.matter("Clients/Flanagan, Jessie and Timothy")
		(
			client / client_lifecycle.PREPARATION_DIR / "Questionnaire.pdf"
		).write_bytes(b"%PDF")

		matter = self.matter_report()
		self.assertEqual("advisory", matter["naming"]["state"])
		self.assertEqual("client-name", matter["naming"]["advisory"][0]["kind"])
		self.assertEqual("ready", self.steps(matter)["source"]["state"])

	def test_a_manual_document_without_the_client_name_is_advisory(self) -> None:
		client = self.naming_matter()
		(
			client
			/ client_lifecycle.DRAFTS_DIR
			/ "Special Warranty Deed Arizona (draft).docx"
		).write_bytes(b"deed")

		matter = self.matter_report()
		self.assertEqual("advisory", matter["naming"]["state"])
		self.assertTrue(
			any(
				issue["kind"] == "client-name"
				for issue in matter["naming"]["advisory"]
			)
		)
		self.assertEqual("ready", self.steps(matter)["source"]["state"])


class NextStepPrecedenceTests(unittest.TestCase):
	def step(self, matter: dict) -> str:
		step, message = client_status._next_step(matter)
		self.assertTrue(message, step)
		return step

	def test_sync_holds_before_everything_else(self) -> None:
		matter = complete_matter(
			sync={"state": "not_ready", "status": "syncing", "message": "Wait for Dropbox."},
			signed_count=3,
			organization="conflict",
		)
		self.assertEqual("wait_for_sync", self.step(matter))

	def test_not_applicable_sync_does_not_hold(self) -> None:
		matter = complete_matter(
			sync={"state": "not_applicable", "status": None, "message": "Outside Dropbox."}
		)
		self.assertEqual("signing", self.step(matter))

	def test_signed_documents_come_next(self) -> None:
		self.assertEqual("signed", self.step(complete_matter(signed_count=1)))

	def test_organization_comes_before_the_questionnaire(self) -> None:
		self.assertEqual(
			"organize",
			self.step(
				complete_matter(
					organization="conflict",
					questionnaire={"state": "missing", "present": False, "review_count": 0, "problem": "Missing."},
				)
			),
		)
		self.assertEqual("organize", self.step(complete_matter(organization="legacy")))

	def test_missing_questionnaire(self) -> None:
		self.assertEqual(
			"preparation",
			self.step(
				complete_matter(
					questionnaire={
						"state": "missing",
						"present": False,
						"review_count": 0,
						"problem": "No questionnaire.",
					}
				)
			),
		)

	def test_questionnaire_review_before_the_engagement(self) -> None:
		self.assertEqual(
			"preparation_review",
			self.step(
				complete_matter(
					questionnaire={"state": "unvalidated", "present": True, "review_count": 0, "problem": "Stale receipt."},
					engagement={"state": "missing", "present": False, "signing_date": None, "reasons": []},
				)
			),
		)
		self.assertEqual(
			"preparation_review",
			self.step(
				complete_matter(
					questionnaire={"state": "review", "present": True, "review_count": 2, "problem": "Two items."}
				)
			),
		)

	def test_a_ready_questionnaire_waits_for_the_unsigned_letter(self) -> None:
		self.assertEqual(
			"prepare",
			self.step(
				complete_matter(
					engagement_letter={"state": "missing", "filename": None},
					engagement={"state": "missing", "present": False, "signing_date": None, "reasons": []},
				)
			),
		)

	def test_missing_engagement(self) -> None:
		self.assertEqual(
			"engagement",
			self.step(
				complete_matter(
					engagement={"state": "missing", "present": False, "signing_date": None, "reasons": []}
				)
			),
		)

	def test_engagement_review(self) -> None:
		for state in ("unreadable", "review"):
			with self.subTest(state=state):
				self.assertEqual(
					"engagement_review",
					self.step(
						complete_matter(
							engagement={
								"state": state,
								"present": True,
								"signing_date": None,
								"reasons": ["Payment is not recorded."],
							}
						)
					),
				)

	def test_an_unreadable_intake_sends_the_work_to_preparation(self) -> None:
		self.assertEqual(
			"preparation",
			self.step(
				complete_matter(
					documents={
						"required": 0,
						"ready": 0,
						"filed": 0,
						"blocked": 0,
						"error": {"kind": "unreadable_intake", "message": "PDF has no AcroForm."},
					}
				)
			),
		)

	def test_a_renderer_or_record_error_is_review(self) -> None:
		for kind in ("missing_renderer", "record"):
			with self.subTest(kind=kind):
				self.assertEqual(
					"review",
					self.step(
						complete_matter(
							documents={
								"required": 0,
								"ready": 0,
								"filed": 0,
								"blocked": 0,
								"error": {"kind": kind, "message": "Fix it."},
							}
						)
					),
				)

	def test_blocked_requirements_need_roles_before_drafting(self) -> None:
		self.assertEqual(
			"needs_roles",
			self.step(complete_matter(documents={"required": 3, "ready": 0, "filed": 1, "blocked": 2, "error": None})),
		)

	def test_ready_requirements_are_drafted_even_beside_blocked_ones(self) -> None:
		self.assertEqual(
			"draft",
			self.step(complete_matter(documents={"required": 3, "ready": 1, "filed": 1, "blocked": 1, "error": None})),
		)

	def test_every_required_document_filed_waits_for_finals(self) -> None:
		self.assertEqual("signing", self.step(complete_matter()))
		self.assertEqual(
			"finalize",
			self.step(complete_matter(finals_count=0)),
		)
		self.assertEqual(
			"drafted",
			self.step(
				complete_matter(
					documents={"required": 0, "ready": 0, "filed": 0, "blocked": 0, "error": None},
					finals_count=0,
				)
			),
		)

	def test_an_incomplete_plan_is_review(self) -> None:
		self.assertEqual(
			"review",
			self.step(complete_matter(documents={"required": 3, "ready": 0, "filed": 1, "blocked": 0, "error": None})),
		)


# ── The whole report, the CLI, and the read-only promise ────────────────────


class ReportShapeTests(StatusTestCase):
	def test_a_matter_carries_the_whole_contract(self) -> None:
		self.matter("Flanagan, Timothy and Jessie")
		matter = self.only_matter(self.scan())
		self.assertEqual(
			[
				"path",
				"name",
				"organization",
				"sync",
				"questionnaire",
				"engagement_letter",
				"engagement",
				"documents",
				"signed_count",
				"finals_count",
				"drafts_present",
				"naming",
				"lifecycle",
				"next_step",
				"message",
			],
			list(matter),
		)
		self.assertEqual(
			["id", "folder", "label", "action", "purpose", "state", "detail"],
			list(matter["lifecycle"][0]),
		)
		self.assertEqual(
			[
				client_lifecycle.SOURCE_DIR,
				client_lifecycle.PREPARATION_DIR,
				client_lifecycle.ENGAGEMENT_DIR,
				client_lifecycle.DRAFTS_DIR,
				client_lifecycle.FINALS_DIR,
				client_lifecycle.SIGNED_DIR,
			],
			[step["folder"] for step in matter["lifecycle"]],
		)
		self.assertEqual(["state", "status", "message"], list(matter["sync"]))
		self.assertEqual(
			["state", "present", "filename", "review_count", "problem"],
			list(matter["questionnaire"]),
		)
		self.assertEqual(
			["state", "present", "signing_date", "reasons"],
			list(matter["engagement"]),
		)
		self.assertEqual(
			["state", "filename", "status"],
			list(matter["engagement_letter"]),
		)
		self.assertEqual(
			["required", "ready", "filed", "blocked", "error"],
			list(matter["documents"]),
		)
		self.assertEqual(
			["root", "scanned_directories", "skipped_non_matters", "matters"],
			list(self.scan()),
		)


class ReadOnlyTests(StatusTestCase):
	def test_a_scan_never_changes_the_library(self) -> None:
		client = self.matter("Flanagan, Timothy and Jessie")
		write_validated_questionnaire(client)
		write_engagement(client)
		signed = client / client_lifecycle.SIGNED_DIR
		signed.mkdir(parents=True, exist_ok=True)
		(signed / "Will - Alice Example.pdf").write_bytes(b"%PDF")
		client_lifecycle.questionnaire_file(
			client, questionnaire_agent.ANSWERS_FILE
		).chmod(0o640)
		before = snapshot(self.library)

		report = self.scan(importer=record_importer([WILL]))
		after = snapshot(self.library)

		self.assertEqual(before, after)
		self.assertEqual("signed", self.only_matter(report)["next_step"])
		self.assertEqual(1, self.only_matter(report)["documents"]["required"])

	def test_the_scratch_folder_is_the_repository_tmp_by_default(self) -> None:
		default = client_status.default_run_root()
		self.assertEqual(REPO_ROOT / ".tmp" / "client-status", default)
		self.assertIn(".tmp", default.parts)


class CliTests(StatusTestCase):
	def run_cli(self, *arguments: str) -> subprocess.CompletedProcess:
		return subprocess.run(
			[str(REPO_ROOT / "scripts" / "lily"), *arguments],
			capture_output=True,
			text=True,
			timeout=120,
		)

	def test_status_prints_one_report_and_exits_zero_with_blockers(self) -> None:
		self.matter("Estate Planning Open/Flanagan, Timothy and Jessie")
		self.matter("Estate Planning Open/Bicudo, Courtney")

		completed = self.run_cli("client", "status", str(self.library), "--no-sync")

		self.assertEqual(0, completed.returncode, completed.stderr)
		report = json.loads(completed.stdout)
		self.assertEqual(2, len(report["matters"]))
		for matter in report["matters"]:
			self.assertEqual("not_checked", matter["sync"]["state"])
			self.assertEqual("preparation", matter["next_step"])

	def test_status_without_no_sync_treats_a_library_outside_dropbox_as_not_applicable(self) -> None:
		self.matter("Estate Planning Open/Flanagan, Timothy and Jessie")

		completed = self.run_cli("client", "status", str(self.library))

		self.assertEqual(0, completed.returncode, completed.stderr)
		matter = json.loads(completed.stdout)["matters"][0]
		self.assertEqual("not_applicable", matter["sync"]["state"])

	def test_lifecycle_prints_one_matter(self) -> None:
		client = self.matter("Estate Planning Open/Flanagan, Timothy and Jessie")

		completed = self.run_cli("client", "lifecycle", str(client), "--no-sync")

		self.assertEqual(0, completed.returncode, completed.stderr)
		matter = json.loads(completed.stdout)
		self.assertEqual(str(client), matter["path"])
		self.assertEqual(6, len(matter["lifecycle"]))
		self.assertEqual("not_checked", matter["sync"]["state"])

	def test_a_missing_client_folder_is_an_error(self) -> None:
		completed = self.run_cli(
			"client", "lifecycle", str(self.root / "Missing"), "--no-sync"
		)

		self.assertEqual(1, completed.returncode)
		self.assertIn("Client folder not found", completed.stderr)
		self.assertEqual("", completed.stdout.strip())

	def test_a_missing_library_root_is_an_error(self) -> None:
		completed = self.run_cli("client", "status", str(self.root / "Missing"), "--no-sync")

		self.assertEqual(1, completed.returncode)
		self.assertIn("Library root not found", completed.stderr)
		self.assertEqual("", completed.stdout.strip())


if __name__ == "__main__":
	unittest.main()
