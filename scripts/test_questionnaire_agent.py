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
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent))

import client_lifecycle
import lily_cli
import ollama_agent
import questionnaire_agent
from questionnaire_agent import (
	Converter,
	QuestionnaireError,
	choose_questionnaire,
	convert,
	merge_transcriptions,
	persisted_checks,
	rebuild,
	review_lines,
	validate_transcription,
	validation_receipt_problem,
	write_validation_receipt,
)

VALUE_FIELDS = {
	"a.client.first_name",
	"a.client.last_name",
	"a.client.state",
	"a.client.dob",
	"people.01.name",
	"household.trust_name",
}
CHECK_FIELDS = {"about.relationship.married", "household.no_minor_children"}

OK_VALIDATION = {
	"ok": True,
	"page_count": 13,
	"required_client_name": True,
	"mismatches": [],
	"missing_fields": [],
	"extra_values": [],
	"empty_fields": [],
}


def make_project(templates: Path) -> Path:
	project = templates / questionnaire_agent.QUESTIONNAIRE_PROJECT
	(project / "scripts").mkdir(parents=True)
	(project / "scripts" / "convert.ts").write_text("// fake converter\n")
	(project / questionnaire_agent.CURRENT_FORM).write_bytes(b"%PDF-1.4 blank form")
	return project


def make_client(directory: Path, name: str = "client") -> Path:
	client = directory / name
	client.mkdir(parents=True)
	client_lifecycle.questionnaire_file(client, "placeholder").parent.mkdir()
	return client


def questionnaire_path(client: Path, name: str) -> Path:
	return client_lifecycle.questionnaire_file(client, name)


def inspection(*files: dict, recommended: str | None = None, candidates=None) -> dict:
	return {
		"source": "fake",
		"files": list(files),
		"questionnaire_candidates": list(candidates or []),
		"recommended": recommended,
	}


def pdf_entry(path: Path, kind: str) -> dict:
	return {"path": str(path), "kind": kind, "pages": 2, "form_fields": 0, "has_text": kind == "flat-text"}


def tool_turn(*calls: tuple[str, str, dict]) -> dict:
	return {
		"content": "",
		"tool_calls": [
			{
				"id": call_id,
				"type": "function",
				"function": {"name": name, "arguments": json.dumps(arguments)},
			}
			for call_id, name, arguments in calls
		],
		"finish_reason": "tool_calls",
		"model": "fake",
		"usage": {},
	}


def submission(
	values: dict | None = None,
	checks: dict | None = None,
	sources: dict | None = None,
	review: list | None = None,
	inferred: list | None = None,
	call_id: str = "submit",
) -> dict:
	return tool_turn(
		(
			call_id,
			"submit_transcription",
			{
				"values": values or {},
				"checks": checks or {},
				"sources": sources or {},
				"review": review or [],
				"inferred": inferred or [],
			},
		)
	)


def truncated_turn() -> dict:
	return {
		"content": "The pages hold a long questionnaire and the answer is not finished.",
		"tool_calls": [],
		"finish_reason": "length",
		"model": "fake",
		"usage": {},
	}


class FakeConverter:
	"""The converter's commands, with synthetic files and recorded calls."""

	def __init__(
		self,
		source_inspection: dict,
		*,
		pages: int = 1,
		validation: dict | None = None,
		fields: dict | None = None,
	) -> None:
		self.source_inspection = source_inspection
		self.pages = pages
		self.validation = validation or dict(OK_VALIDATION)
		self.fields = fields or {
			"values": {name: "" for name in VALUE_FIELDS},
			"checks": {name: False for name in CHECK_FIELDS},
			"count": len(VALUE_FIELDS) + len(CHECK_FIELDS),
			"pages": 13,
		}
		self.calls: list[tuple] = []

	def inspect(self, source: Path) -> dict:
		self.calls.append(("inspect", str(source)))
		return self.source_inspection

	def read_fields(self, pdf: Path, out: Path) -> dict:
		self.calls.append(("read", str(pdf)))
		out.parent.mkdir(parents=True, exist_ok=True)
		out.write_text(json.dumps(self.fields))
		return self.fields

	def render_pages(self, pdf: Path, out_dir: Path) -> dict:
		self.calls.append(("images", str(pdf)))
		out_dir.mkdir(parents=True, exist_ok=True)
		images = []
		for number in range(1, self.pages + 1):
			image = out_dir / f"page-{number}.png"
			image.write_bytes(b"fake-png")
			images.append(str(image))
		return {"pdf": str(pdf), "out_dir": str(out_dir), "pages": self.pages, "images": images}

	def map_legacy(self, fields: Path, out: Path, source: Path, questionnaire: Path) -> dict:
		self.calls.append(("map-legacy", str(fields)))
		answers = {
			"values": {
				"a.client.first_name": "Alice",
				"a.client.last_name": "Example",
				"people.01.name": "Bob Example",
			},
			"checks": {"about.relationship.married": True},
			"review": [{"field": "people.01.name", "note": "Confirm the roster row."}],
		}
		out.parent.mkdir(parents=True, exist_ok=True)
		out.write_text(json.dumps(answers))
		return {}

	def build(self, answers: Path, out: Path) -> dict:
		self.calls.append(("build", str(answers)))
		out.parent.mkdir(parents=True, exist_ok=True)
		out.write_bytes(b"%PDF-1.4 built")
		return {"out": str(out)}

	def validate(self, answers: Path, pdf: Path) -> dict:
		self.calls.append(("validate", str(answers)))
		return dict(self.validation)

	def report(self, answers: Path, out: Path, pdf: Path | None = None) -> dict:
		self.calls.append(("report", str(answers)))
		value = json.loads(answers.read_text())
		lines = [f"# Conversion Report — {value.get('client', 'Client')}", ""]
		lines.append("## Review Items")
		for item in value.get("review") or []:
			lines.append(f"- {item.get('note')}")
		out.parent.mkdir(parents=True, exist_ok=True)
		out.write_text("\n".join(lines) + "\n")
		return {"out": str(out)}

	def valid_fields(self, form: Path, work_dir: Path) -> tuple[set[str], set[str]]:
		self.calls.append(("valid-fields", str(form)))
		return set(self.fields["values"]), set(self.fields["checks"])


class FailingBuildConverter(FakeConverter):
	"""A converter whose build fails after the receipt has been withdrawn."""

	def build(self, answers: Path, out: Path) -> dict:
		self.calls.append(("build", str(answers)))
		raise QuestionnaireError("the converter could not build the form")


class QuestionnaireAgentTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.directory = Path(self.temporary.name)
		self.templates = self.directory / "Templates"
		self.project = make_project(self.templates)
		self.client = make_client(self.directory, "Flanagan Joint Estate Planning")
		self.run_root = self.directory / "run"

	def tearDown(self) -> None:
		self.temporary.cleanup()

	def source_pdf(self, name: str = "Old Questionnaire.pdf") -> Path:
		path = self.client / name
		path.write_bytes(b"%PDF-1.4 old form")
		return path

	def test_fillable_conversion_is_deterministic_and_never_calls_the_model(self) -> None:
		source = self.source_pdf()
		fake = FakeConverter(
			inspection(
				{
					"path": str(source),
					"kind": "fillable",
					"pages": 13,
					"form_fields": 201,
					"has_text": True,
				},
				recommended=str(source),
				candidates=[str(source)],
			)
		)
		with patch.object(
			ollama_agent, "chat", side_effect=AssertionError("the fillable path must not call the model")
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		self.assertEqual("converted", result["status"])
		self.assertEqual("fillable", result["kind"])
		self.assertTrue(result["ok"])
		self.assertEqual(13, result["page_count"])
		self.assertEqual(str(source), result["questionnaire"])
		answers = json.loads(Path(result["answers"]).read_text())
		self.assertEqual("Flanagan Joint Estate Planning", self.client.name)
		self.assertEqual(self.client.name, answers["client"])
		self.assertEqual(str(self.client), answers["source"])
		self.assertEqual(str(source), answers["questionnaire"])
		self.assertEqual("Bob Example", answers["values"]["people.01.name"])
		self.assertTrue((questionnaire_path(self.client, "Questionnaire - Alice Example.pdf")).is_file())
		self.assertTrue((questionnaire_path(self.client, "Conversion Report - Alice Example.md")).is_file())
		kinds = [call[0] for call in fake.calls]
		self.assertEqual(["inspect", "read", "map-legacy", "build", "validate", "report"], kinds)
		self.assertIn("people.01.name: Confirm the roster row.", result["review"])

	def test_an_explicit_source_overrides_the_folder_recommendation(self) -> None:
		source = self.client / client_lifecycle.SOURCE_DIR / "Old Questionnaire.pdf"
		source.parent.mkdir(parents=True, exist_ok=True)
		source.write_bytes(b"%PDF-1.4 old form")
		other = self.client / client_lifecycle.SOURCE_DIR / "Other.pdf"
		other.write_bytes(b"%PDF-1.4 other")
		fake = FakeConverter(
			inspection(
				pdf_entry(source, "flat-text"),
				pdf_entry(other, "flat-text"),
				recommended=str(other),
				candidates=[str(other)],
			)
		)
		with (
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(
				ollama_agent,
				"chat",
				return_value=submission(
					values={"a.client.first_name": "Alice"},
					sources={"a.client.first_name": "page 1"},
				),
			),
			patch.object(
				questionnaire_agent,
				"choose_questionnaire",
				side_effect=AssertionError("an explicit source must not be chosen from the folder"),
			),
		):
			result = convert(
				self.client,
				self.templates,
				source=source,
				converter=fake,
				run_root=self.run_root,
			)
		self.assertEqual("converted", result["status"])
		self.assertEqual("flat-text", result["kind"])
		self.assertEqual(str(source), result["questionnaire"])
		self.assertEqual(("inspect", str(source.parent)), fake.calls[0])

	def test_a_missing_client_folder_is_created_for_an_explicit_source(self) -> None:
		source = self.directory / "Loose Questionnaire.pdf"
		source.write_bytes(b"%PDF-1.4 old form")
		client = self.directory / "New Client"
		fake = FakeConverter(
			inspection(
				pdf_entry(source, "flat-text"),
				recommended=str(source),
				candidates=[str(source)],
			)
		)
		with (
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(
				ollama_agent,
				"chat",
				return_value=submission(
					values={"a.client.first_name": "Alice"},
					sources={"a.client.first_name": "page 1"},
				),
			),
		):
			result = convert(
				client,
				self.templates,
				source=source,
				converter=fake,
				run_root=self.run_root,
			)
		self.assertEqual("converted", result["status"])
		self.assertTrue((client / client_lifecycle.PREPARATION_DIR).is_dir())
		answers = json.loads(Path(result["answers"]).read_text())
		self.assertEqual("New Client", answers["client"])
		self.assertEqual(str(source), answers["questionnaire"])

	def test_a_missing_explicit_source_names_the_source_in_the_result(self) -> None:
		source = self.client / client_lifecycle.SOURCE_DIR / "Missing Questionnaire.pdf"
		result = convert(
			self.client,
			self.templates,
			source=source,
			converter=FakeConverter(inspection()),
			run_root=self.run_root,
		)
		self.assertEqual("failed", result["status"])
		self.assertEqual(str(source.resolve()), result["questionnaire"])
		self.assertIn("Source questionnaire not found", result["message"])

	def test_an_explicit_source_the_converter_does_not_recognize_fails(self) -> None:
		source = self.client / client_lifecycle.SOURCE_DIR / "Old Questionnaire.pdf"
		source.parent.mkdir(parents=True, exist_ok=True)
		source.write_bytes(b"%PDF-1.4 old form")
		fake = FakeConverter(inspection())
		result = convert(
			self.client,
			self.templates,
			source=source,
			converter=fake,
			run_root=self.run_root,
		)
		self.assertEqual("failed", result["status"])
		self.assertIn("did not recognize", result["message"])
		self.assertEqual(str(source), result["questionnaire"])

	def test_conversion_never_reads_a_current_form_or_a_final_as_its_source(self) -> None:
		preparation = self.client / client_lifecycle.PREPARATION_DIR
		current = preparation / "Questionnaire - Alice Example.pdf"
		current.write_bytes(b"%PDF-1.4 current form")
		finals = self.client / client_lifecycle.FINALS_DIR
		finals.mkdir()
		final = finals / "Will - Alice Example (ready).pdf"
		final.write_bytes(b"%PDF-1.4 final")
		fake = FakeConverter(
			inspection(
				pdf_entry(current, "fillable"),
				pdf_entry(final, "flat-text"),
				recommended=str(current),
				candidates=[str(current), str(final)],
			)
		)

		result = convert(
			self.client, self.templates, converter=fake, run_root=self.run_root
		)

		self.assertEqual("failed", result["status"])
		self.assertIn("No questionnaire was found", result["message"])
		self.assertEqual(
			["inspect"], [call[0] for call in fake.calls]
		)
		self.assertTrue(current.is_file())
		self.assertTrue(final.is_file())

	def test_scanned_questionnaire_reads_page_images_and_records_redacted_calls(self) -> None:
		source = self.source_pdf("Scanned EPQ.pdf")
		fake = FakeConverter(
			inspection(pdf_entry(source, "scanned"), recommended=str(source), candidates=[str(source)]),
			pages=2,
		)
		with (
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(
				ollama_agent,
				"chat",
				side_effect=[
					submission(
						values={"a.client.first_name": "Alice", "a.client.last_name": "Example"},
						checks={"about.relationship.married": True},
						sources={
							"a.client.first_name": "page 1",
							"a.client.last_name": "page 1",
							"about.relationship.married": "page 2",
						},
						review=[
							{
								"field": "a.client.dob",
								"note": "The birth date is illegible.",
								"source": "page 1",
							}
						],
					)
				],
			),
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		self.assertEqual("converted", result["status"])
		self.assertEqual("scanned", result["kind"])
		answers = json.loads(Path(result["answers"]).read_text())
		self.assertEqual(self.client.name, answers["client"])
		self.assertEqual(str(source), answers["questionnaire"])
		self.assertEqual("Alice", answers["values"]["a.client.first_name"])
		self.assertEqual("page 1", answers["sources"]["a.client.first_name"])
		self.assertTrue(answers["checks"]["about.relationship.married"])
		self.assertIn("a.client.dob: The birth date is illegible. (page 1)", result["review"])
		self.assertEqual(1, len(answers["review"]))
		recorded = sorted(Path(result["run_dir"]).glob("transcription-*-request.json"))
		self.assertTrue(recorded)
		request = recorded[0].read_text()
		self.assertIn("<embedded page image>", request)
		self.assertNotIn("ZmFrZS1wbmc=", request)

	def test_flat_text_pdf_reaches_the_same_transcription_path(self) -> None:
		source = self.source_pdf("Typed EPQ.pdf")
		fake = FakeConverter(
			inspection(pdf_entry(source, "flat-text"), recommended=str(source), candidates=[str(source)])
		)
		messages_seen: list[list[dict]] = []

		def chat(api_key, model, messages, max_tokens, timeout, tools=None):
			messages_seen.append(messages)
			return submission(
				values={"a.client.first_name": "Alice"},
				sources={"a.client.first_name": "page 1"},
			)

		with (
			patch.object(
				questionnaire_agent,
				"pdf_text",
				return_value="Estate Planning Questionnaire\nClient: Alice Example",
			),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(ollama_agent, "chat", side_effect=chat),
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		self.assertEqual("flat-text", result["kind"])
		self.assertEqual("converted", result["status"])
		self.assertIn("Flat text extracted from the PDF", messages_seen[0][1]["content"])
		self.assertIn("Client: Alice Example", messages_seen[0][1]["content"])

	def test_docx_questionnaire_is_converted_before_the_page_path(self) -> None:
		source = self.client / "Old Questionnaire.docx"
		source.write_bytes(b"PK fake docx")
		fake = FakeConverter(inspection({"path": str(source), "kind": "docx"}))
		converted_pdf = self.run_root / "docx" / "Old Questionnaire.pdf"
		converted_pdf.parent.mkdir(parents=True)
		converted_pdf.write_bytes(b"%PDF-1.4 converted")
		docx_calls: list[tuple[Path, Path]] = []

		def convert_docx(docx: Path, output_dir: Path) -> Path:
			docx_calls.append((docx, output_dir))
			return converted_pdf

		with (
			patch.object(questionnaire_agent, "convert_docx_to_pdf", side_effect=convert_docx),
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(
				ollama_agent,
				"chat",
				return_value=submission(
					values={"a.client.last_name": "Example"},
					sources={"a.client.last_name": "page 1"},
				),
			),
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		self.assertEqual("docx", result["kind"])
		self.assertEqual("converted", result["status"])
		self.assertEqual(source, docx_calls[0][0])
		self.assertIn(("images", str(converted_pdf)), fake.calls)

	def test_an_invalid_submission_is_corrected_by_its_tool_response(self) -> None:
		source = self.source_pdf()
		fake = FakeConverter(
			inspection(pdf_entry(source, "scanned"), recommended=str(source), candidates=[str(source)])
		)
		with (
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(
				ollama_agent,
				"chat",
				side_effect=[
					submission(
						values={"a.client.nickname": "Al"},
						sources={"a.client.nickname": "page 1"},
					),
					submission(
						values={"a.client.first_name": "Alice"},
						sources={"a.client.first_name": "page 1"},
					),
				],
			),
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		self.assertEqual("converted", result["status"])
		transcript = (Path(result["run_dir"]) / "transcription.md").read_text()
		self.assertIn("Unknown value field", transcript)
		answers = json.loads(Path(result["answers"]).read_text())
		self.assertEqual({"a.client.first_name": "Alice"}, answers["values"])

	def test_every_inferred_field_becomes_a_review_item(self) -> None:
		source = self.source_pdf()
		fake = FakeConverter(
			inspection(pdf_entry(source, "scanned"), recommended=str(source), candidates=[str(source)])
		)
		with (
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(
				ollama_agent,
				"chat",
				return_value=submission(
					values={"a.client.state": "CO"},
					sources={"a.client.state": "page 1"},
					inferred=[
						{
							"field": "a.client.state",
							"reason": "The ZIP 80302 is in Colorado.",
						}
					],
				),
			),
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		answers = json.loads(Path(result["answers"]).read_text())
		inferred = [item for item in answers["review"] if item.get("inferred")]
		self.assertEqual(1, len(inferred))
		self.assertEqual("a.client.state", inferred[0]["field"])
		self.assertEqual("Inferred: The ZIP 80302 is in Colorado.", inferred[0]["note"])
		self.assertEqual("page 1", inferred[0]["source"])
		self.assertIn(
			"a.client.state: Inferred: The ZIP 80302 is in Colorado. (page 1)",
			result["review"],
		)
		report = Path(result["report"]).read_text()
		self.assertIn("Inferred: The ZIP 80302 is in Colorado.", report)

	def test_page_truncation_splits_and_a_cross_page_conflict_keeps_no_value(self) -> None:
		source = self.source_pdf()
		fake = FakeConverter(
			inspection(pdf_entry(source, "scanned"), recommended=str(source), candidates=[str(source)]),
			pages=2,
		)
		chat = Mock(
			side_effect=[
				truncated_turn(),
				submission(
					values={"a.client.first_name": "Alice"},
					sources={"a.client.first_name": "page 1"},
				),
				submission(
					values={"a.client.first_name": "Alicia"},
					sources={"a.client.first_name": "page 2"},
				),
			]
		)
		with (
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(ollama_agent, "chat", chat),
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		self.assertEqual(3, chat.call_count)
		answers = json.loads(Path(result["answers"]).read_text())
		self.assertNotIn("a.client.first_name", answers["values"])
		self.assertNotIn("a.client.first_name", answers["sources"])
		conflict = next(
			item for item in answers["review"] if "Conflicting answers" in item["note"]
		)
		self.assertEqual("a.client.first_name", conflict["field"])
		self.assertIn("Alice", conflict["note"])
		self.assertIn("Alicia", conflict["note"])
		self.assertIn("page 1", conflict["note"])
		self.assertIn("page 2", conflict["note"])

	def test_a_single_page_that_truncates_is_a_structured_failure_with_a_report(self) -> None:
		source = self.source_pdf()
		fake = FakeConverter(
			inspection(pdf_entry(source, "scanned"), recommended=str(source), candidates=[str(source)])
		)
		with (
			patch.object(questionnaire_agent, "pdf_text", return_value=""),
			patch.dict(os.environ, {"OLLAMA_API_KEY": "test-key"}),
			patch.object(ollama_agent, "chat", return_value=truncated_turn()),
		):
			result = convert(
				self.client, self.templates, converter=fake, run_root=self.run_root
			)
		self.assertEqual("failed", result["status"])
		self.assertFalse(result["ok"])
		self.assertIn("single page", result["message"])
		self.assertTrue(Path(result["report"]).is_file())
		self.assertIn("Conversion Failed", Path(result["report"]).read_text())
		self.assertFalse((questionnaire_path(self.client, questionnaire_agent.ANSWERS_FILE)).exists())

	def test_convert_refuses_to_overwrite_an_existing_answers_file(self) -> None:
		answers = questionnaire_path(self.client, questionnaire_agent.ANSWERS_FILE)
		answers.write_text(json.dumps({"values": {}, "checks": {}, "review": []}))
		result = convert(
			self.client, self.templates, converter=FakeConverter(inspection()), run_root=self.run_root
		)
		self.assertEqual("failed", result["status"])
		self.assertIn("already exists", result["message"])
		self.assertEqual({"values": {}, "checks": {}, "review": []}, json.loads(answers.read_text()))

	def test_rebuild_preserves_attorney_edited_answers(self) -> None:
		answers = questionnaire_path(self.client, questionnaire_agent.ANSWERS_FILE)
		original = {
			"client": "Alice Example",
			"source": str(self.client),
			"questionnaire": str(self.project / questionnaire_agent.CURRENT_FORM),
			"values": {"a.client.first_name": "Alicia"},
			"checks": {},
			"sources": {},
			"review": [{"field": "a.client.dob", "note": "Confirm the date."}],
		}
		answers.write_text(json.dumps(original, indent=2) + "\n")
		before = answers.read_bytes()
		fake = FakeConverter(inspection())
		result = rebuild(self.client, self.templates, converter=fake, run_root=self.run_root)
		self.assertEqual("converted", result["status"])
		self.assertEqual("answers", result["kind"])
		self.assertEqual(before, answers.read_bytes())
		self.assertIn(("build", str(answers)), fake.calls)
		self.assertNotIn("inspect", [call[0] for call in fake.calls])
		self.assertTrue((questionnaire_path(self.client, "Questionnaire.pdf")).is_file())
		report = Path(result["report"]).read_text()
		self.assertIn("Confirm the date.", report)

	def test_rebuild_validation_failure_is_a_structured_needs_review_outcome(self) -> None:
		answers = questionnaire_path(self.client, questionnaire_agent.ANSWERS_FILE)
		answers.write_text(
			json.dumps(
				{
					"client": "Alice Example",
					"values": {"a.client.first_name": "Alice"},
					"checks": {},
					"review": [],
				}
			)
		)
		validation = {
			"ok": False,
			"page_count": 12,
			"required_client_name": False,
			"mismatches": [{"field": "a.client.first_name", "note": "expected \"Alice\", read \"Alicia\""}],
			"missing_fields": ["a.client.last_name"],
			"extra_values": ["people.01.name"],
			"empty_fields": [],
		}
		fake = FakeConverter(inspection(), validation=validation)
		result = rebuild(self.client, self.templates, converter=fake, run_root=self.run_root)
		self.assertEqual("needs_review", result["status"])
		self.assertFalse(result["ok"])
		self.assertEqual(12, result["page_count"])
		self.assertIn("did not validate", result["message"])
		self.assertTrue(Path(result["report"]).is_file())
		self.assertEqual(4, len(result["mismatches"]))
		self.assertIn("missing field: a.client.last_name", result["mismatches"])
		self.assertIn("client name: Client A's first and last name are missing", result["mismatches"])

	def test_validate_parses_exit_one_json_and_rejects_unreadable_failure(self) -> None:
		converter = Converter(Path("/tmp"))
		body = json.dumps({"ok": False, "page_count": 13, "mismatches": []})
		with patch.object(Converter, "run", return_value=(1, body, "")):
			value = converter.validate(self.client / "answers.json", self.client / "form.pdf")
		self.assertFalse(value["ok"])
		self.assertEqual(13, value["page_count"])
		with patch.object(Converter, "run", return_value=(2, "", "converter exploded")):
			with self.assertRaises(QuestionnaireError) as context:
				converter.validate(self.client / "answers.json", self.client / "form.pdf")
		self.assertIn("converter exploded", str(context.exception))

	def test_the_cli_prints_a_structured_result_and_exits_nonzero_for_needs_review(self) -> None:
		args = argparse.Namespace(
			client_dir=str(self.client),
			templates_dir=str(self.templates),
			agent_model=None,
			timeout=30,
		)
		result = {
			"status": "needs_review",
			"questionnaire": None,
			"kind": "scanned",
			"report": str(questionnaire_path(self.client, "Conversion Report.md")),
			"answers": str(questionnaire_path(self.client, questionnaire_agent.ANSWERS_FILE)),
			"page_count": 13,
			"ok": False,
			"review": [],
			"mismatches": ["a.client.first_name: expected"],
			"message": "did not validate",
		}
		stdout = io.StringIO()
		with (
			patch.object(questionnaire_agent, "convert", return_value=result),
			contextlib.redirect_stdout(stdout),
		):
			with self.assertRaises(SystemExit) as context:
				lily_cli.command_questionnaire_convert(args)
		self.assertNotEqual(0, context.exception.code)
		self.assertEqual(result["status"], json.loads(stdout.getvalue())["status"])
	def test_the_cli_infers_the_client_from_a_questionnaire_under_source(self) -> None:
		source = self.client / client_lifecycle.SOURCE_DIR / "Old Questionnaire.pdf"
		source.parent.mkdir(parents=True, exist_ok=True)
		source.write_bytes(b"%PDF-1.4 old form")
		args = argparse.Namespace(
			client_dir=None,
			questionnaire=str(source),
			templates_dir=str(self.templates),
			agent_model=None,
			timeout=30,
			run_root=None,
		)
		stdout = io.StringIO()
		with (
			patch.object(
				questionnaire_agent,
				"convert",
				return_value={"status": "converted", "ok": True},
			) as convert,
			contextlib.redirect_stdout(stdout),
		):
			lily_cli.command_questionnaire_convert(args)
		self.assertEqual(self.client, convert.call_args.args[0])
		self.assertEqual(source.resolve(), convert.call_args.kwargs["source"])

	def test_the_cli_infers_the_client_from_a_questionnaire_in_preparation(self) -> None:
		source = questionnaire_path(self.client, "Questionnaire - Example.pdf")
		source.write_bytes(b"%PDF-1.4 current")
		args = argparse.Namespace(
			client_dir=None,
			questionnaire=str(source),
			templates_dir=str(self.templates),
			agent_model=None,
			timeout=30,
			run_root=None,
		)
		stdout = io.StringIO()
		with (
			patch.object(
				questionnaire_agent,
				"convert",
				return_value={"status": "converted", "ok": True},
			) as convert,
			contextlib.redirect_stdout(stdout),
		):
			lily_cli.command_questionnaire_convert(args)
		self.assertEqual(self.client, convert.call_args.args[0])

	def test_the_cli_refuses_an_explicit_source_without_a_client_folder(self) -> None:
		outside = self.directory / "Loose Questionnaire.pdf"
		outside.write_bytes(b"%PDF-1.4 loose")
		args = argparse.Namespace(
			client_dir=None,
			questionnaire=str(outside),
			templates_dir=str(self.templates),
			agent_model=None,
			timeout=30,
			run_root=None,
		)
		with contextlib.redirect_stderr(io.StringIO()):
			with self.assertRaises(SystemExit) as context:
				lily_cli.command_questionnaire_convert(args)
		self.assertNotEqual(0, context.exception.code)
		parser = lily_cli.build_parser()
		parsed = parser.parse_args(
			["questionnaire", "convert", "--questionnaire", str(outside), "--templates-dir", "t"]
		)
		self.assertIs(lily_cli.command_questionnaire_convert, parsed.func)
		self.assertEqual(str(outside), parsed.questionnaire)
		self.assertIsNone(parsed.client_dir)

		parser = lily_cli.build_parser()
		parsed = parser.parse_args(
			["questionnaire", "rebuild", "--client-dir", "c", "--templates-dir", "t"]
		)
		self.assertIs(lily_cli.command_questionnaire_rebuild, parsed.func)


class ValidationReceiptTests(unittest.TestCase):
	def setUp(self) -> None:
		self.temporary = tempfile.TemporaryDirectory()
		self.directory = Path(self.temporary.name)
		self.templates = self.directory / "Templates"
		self.project = make_project(self.templates)
		self.client = make_client(self.directory, "Receipt Client")
		self.run_root = self.directory / "run"

	def tearDown(self) -> None:
		self.temporary.cleanup()

	def write_answers(self, review: list | None = None) -> Path:
		answers = questionnaire_path(self.client, questionnaire_agent.ANSWERS_FILE)
		answers.write_text(
			json.dumps(
				{
					"client": "Alice Example",
					"values": {"a.client.first_name": "Alice"},
					"checks": {},
					"review": review or [],
				}
			)
			+ "\n"
		)
		return answers

	def receipt(self) -> dict:
		return json.loads((questionnaire_path(self.client, questionnaire_agent.VALIDATION_FILE)).read_text())

	def test_a_successful_rebuild_writes_a_receipt_bound_to_both_files(self) -> None:
		answers = self.write_answers()
		result = rebuild(
			self.client,
			self.templates,
			converter=FakeConverter(inspection()),
			run_root=self.run_root,
		)
		self.assertEqual("converted", result["status"])
		receipt = self.receipt()
		self.assertTrue(receipt["ok"])
		self.assertEqual("converted", receipt["status"])
		self.assertEqual(13, receipt["page_count"])
		self.assertEqual(
			questionnaire_agent.sha256_file(answers), receipt["answers_sha256"]
		)
		self.assertEqual(
			questionnaire_agent.sha256_file(questionnaire_path(self.client, questionnaire_agent.OUTPUT_PDF)),
			receipt["questionnaire_sha256"],
		)
		self.assertEqual(OK_VALIDATION, receipt["validator"])
		self.assertEqual([], receipt["mismatches"])
		self.assertIsNone(validation_receipt_problem(self.client))

	def test_a_failed_validation_withdraws_an_earlier_good_receipt(self) -> None:
		self.write_answers()
		good = rebuild(
			self.client,
			self.templates,
			converter=FakeConverter(inspection()),
			run_root=self.run_root,
		)
		self.assertEqual("converted", good["status"])
		self.assertTrue(self.receipt()["ok"])

		validation = {
			"ok": False,
			"page_count": 12,
			"mismatches": [{"field": "a.client.first_name", "note": "expected \"Alice\""}],
		}
		failed = rebuild(
			self.client,
			self.templates,
			converter=FakeConverter(inspection(), validation=validation),
			run_root=self.run_root,
		)
		self.assertEqual("needs_review", failed["status"])
		receipt = self.receipt()
		self.assertFalse(receipt["ok"])
		self.assertEqual("needs_review", receipt["status"])
		self.assertIn('a.client.first_name: expected "Alice"', receipt["mismatches"])
		self.assertFalse(receipt["validator"]["ok"])
		problem = validation_receipt_problem(self.client)
		self.assertIn("did not validate", problem)
		self.assertIn("expected", problem)

	def test_a_build_failure_leaves_the_receipt_withdrawn(self) -> None:
		self.write_answers()
		write_validation_receipt(
			self.client,
			ok=True,
			status="converted",
			message="An earlier build validated.",
			page_count=13,
			answers=questionnaire_path(self.client, questionnaire_agent.ANSWERS_FILE),
			questionnaire=questionnaire_path(self.client, questionnaire_agent.OUTPUT_PDF),
		)
		# The earlier receipt is bound to the answers, but no PDF exists yet, so
		# the gate holds; the point is that the failure must not leave it true.
		failed = rebuild(
			self.client,
			self.templates,
			converter=FailingBuildConverter(inspection()),
			run_root=self.run_root,
		)
		self.assertEqual("failed", failed["status"])
		receipt = self.receipt()
		self.assertFalse(receipt["ok"])
		self.assertEqual("failed", receipt["status"])
		self.assertIn("could not build", receipt["message"])
		self.assertIn("could not build", validation_receipt_problem(self.client))

	def test_a_legacy_folder_with_no_answers_keeps_the_engagement_only_gate(self) -> None:
		(questionnaire_path(self.client, questionnaire_agent.OUTPUT_PDF)).write_bytes(b"%PDF-1.4")
		self.assertIsNone(validation_receipt_problem(self.client))

	def test_a_receipt_without_answers_holds_instead_of_passing_as_legacy(self) -> None:
		pdf = questionnaire_path(self.client, questionnaire_agent.OUTPUT_PDF)
		pdf.write_bytes(b"%PDF-1.4")
		self.assertIsNone(validation_receipt_problem(self.client))

		write_validation_receipt(
			self.client,
			ok=True,
			status="converted",
			message="Built and validated.",
			page_count=13,
			questionnaire=pdf,
		)
		problem = validation_receipt_problem(self.client)
		self.assertIn("Questionnaire Answers.json is missing", problem)
		self.assertIn("rebuild", problem)

		(questionnaire_path(self.client, questionnaire_agent.VALIDATION_FILE)).unlink()
		self.assertIsNone(validation_receipt_problem(self.client))

	def test_missing_invalid_and_stale_receipts_each_explain_themselves(self) -> None:
		answers = self.write_answers()
		pdf = questionnaire_path(self.client, questionnaire_agent.OUTPUT_PDF)
		pdf.write_bytes(b"%PDF-1.4 built")

		problem = validation_receipt_problem(self.client)
		self.assertIn(questionnaire_agent.VALIDATION_FILE, problem)
		self.assertIn("rebuild", problem)

		(questionnaire_path(self.client, questionnaire_agent.VALIDATION_FILE)).write_text("{not json")
		problem = validation_receipt_problem(self.client)
		self.assertIn("not readable", problem)

		write_validation_receipt(
			self.client,
			ok=False,
			status="needs_review",
			message="The built form did not match the answers.",
			mismatches=["a.client.first_name: expected \"Alice\""],
			answers=answers,
			questionnaire=pdf,
		)
		problem = validation_receipt_problem(self.client)
		self.assertIn("did not validate", problem)
		self.assertIn("expected", problem)

		write_validation_receipt(
			self.client,
			ok=True,
			status="converted",
			message="Built and validated.",
			answers=answers,
			questionnaire=pdf,
		)
		self.assertIsNone(validation_receipt_problem(self.client))

		answers.write_text(answers.read_text().replace("Alice", "Alicia"))
		problem = validation_receipt_problem(self.client)
		self.assertIn("Questionnaire Answers.json changed", problem)

		write_validation_receipt(
			self.client,
			ok=True,
			status="converted",
			message="Built and validated.",
			answers=answers,
			questionnaire=pdf,
		)
		self.assertIsNone(validation_receipt_problem(self.client))
		pdf.write_bytes(b"%PDF-1.4 rebuilt elsewhere")
		problem = validation_receipt_problem(self.client)
		self.assertIn("Questionnaire.pdf changed", problem)

	def test_resolved_review_items_no_longer_hold_the_questionnaire(self) -> None:
		answers = {
			"review": [
				{"field": "household.trust_name", "note": "Confirm the trust.", "resolved": True},
				{"field": "a.client.dob", "note": "Confirm the date."},
				{"field": "people.01.name", "note": "Settled.", "status": "resolved"},
			]
		}
		self.assertEqual(
			["a.client.dob: Confirm the date."],
			questionnaire_agent.pending_review_lines(answers),
		)


class TranscriptionValidationTests(unittest.TestCase):
	def test_unknown_and_malformed_fields_are_corrected(self) -> None:

		arguments = {
			"values": {
				"a.client.nickname": "Al",
				"a.client.first_name": 7,
				"a.client.last_name": "Example",
			},
			"checks": {"about.relationship.married": "yes"},
			"sources": {"a.client.last_name": "page 2", "a.client.unknown": "page 1"},
			"review": [{"note": ""}, "not an item"],
			"inferred": [{"field": "a.client.state", "reason": "It follows the ZIP."}],
		}
		with self.assertRaises(ValueError) as context:
			validate_transcription(arguments, VALUE_FIELDS, CHECK_FIELDS)
		message = str(context.exception)
		self.assertIn('Unknown value field "a.client.nickname"', message)
		self.assertIn('Value for "a.client.first_name" must be a string', message)
		self.assertIn('Check for "about.relationship.married" must be true or false', message)
		self.assertIn('Unknown source field "a.client.unknown"', message)
		self.assertIn("Each review item needs a non-empty note", message)
		self.assertIn("Each review item must be an object", message)
		self.assertIn('Inferred field "a.client.state" is not among', message)

	def test_missing_provenance_and_missing_inference_reason_are_corrected(self) -> None:
		arguments = {
			"values": {"a.client.first_name": "Alice", "a.client.last_name": "Example"},
			"checks": {"about.relationship.married": True},
			"sources": {"a.client.first_name": "page 1", "about.relationship.married": "somewhere"},
			"review": [],
			"inferred": [{"field": "a.client.first_name"}],
		}
		with self.assertRaises(ValueError) as context:
			validate_transcription(arguments, VALUE_FIELDS, CHECK_FIELDS)
		message = str(context.exception)
		self.assertIn('Field "a.client.last_name" has an answer but no source', message)
		self.assertIn('Source for "about.relationship.married" must name the page', message)
		self.assertIn('Inferred field "a.client.first_name" needs a reason', message)

	def test_only_nonempty_values_and_true_checks_survive_the_merge(self) -> None:
		normalised = validate_transcription(
			{
				"values": {
					"a.client.first_name": "  Alice  ",
					"a.client.last_name": "",
				},
				"checks": {
					"about.relationship.married": True,
					"household.no_minor_children": False,
				},
				"sources": {
					"a.client.first_name": "page 1",
					"a.client.last_name": "page 1",
					"about.relationship.married": "page 1",
				},
				"review": [],
				"inferred": [],
			},
			VALUE_FIELDS,
			CHECK_FIELDS,
		)
		self.assertEqual("Alice", normalised["values"]["a.client.first_name"])
		self.assertNotIn("a.client.last_name", normalised["sources"])
		merged = merge_transcriptions([normalised])
		self.assertEqual({"a.client.first_name": "Alice"}, merged["values"])
		self.assertEqual(
			{"about.relationship.married": True, "household.no_minor_children": False},
			merged["checks"],
		)
		self.assertEqual(
			{"about.relationship.married": True},
			persisted_checks(merged["checks"]),
		)
		self.assertEqual(
			{"a.client.first_name": "page 1", "about.relationship.married": "page 1"},
			merged["sources"],
		)

	def test_inference_entries_are_mechanical_review_items(self) -> None:
		normalised = validate_transcription(
			{
				"values": {"a.client.state": "CO"},
				"sources": {"a.client.state": "page 4"},
				"checks": {},
				"review": [{"field": "a.client.dob", "note": "Missing.", "source": "page 4"}],
				"inferred": [{"field": "a.client.state", "reason": "The ZIP is in Colorado."}],
			},
			VALUE_FIELDS,
			CHECK_FIELDS,
		)
		merged = merge_transcriptions([normalised])
		self.assertEqual(2, len(merged["review"]))
		self.assertEqual(
			{
				"field": "a.client.state",
				"note": "Inferred: The ZIP is in Colorado.",
				"source": "page 4",
				"inferred": True,
			},
			merged["review"][1],
		)

	def test_review_lines_include_provenance(self) -> None:
		lines = review_lines(
			{
				"review": [
					{"field": "a.client.dob", "note": "Illegible.", "source": "page 2"},
					{"note": "A legal-intent question."},
				]
			}
		)
		self.assertEqual(
			["a.client.dob: Illegible. (page 2)", "A legal-intent question."], lines
		)

	def test_choose_questionnaire_selects_a_docx_when_the_converter_recommends_nothing(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			docx = directory / "Old Questionnaire.docx"
			docx.write_bytes(b"PK")
			form = directory / "Estate Planning Questionnaire.pdf"
			form.write_bytes(b"%PDF")
			source, kind = choose_questionnaire(
				inspection({"path": str(docx), "kind": "docx"}, recommended=None), directory, form
			)
			self.assertEqual(docx, source)
			self.assertEqual("docx", kind)

	def test_choose_questionnaire_prefers_a_named_source_over_an_earlier_prior_document(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			fpoa = directory / "FPOA Martinez.pdf"
			fpoa.write_bytes(b"%PDF")
			old = directory / "Old Questionnaire - Client.pdf"
			old.write_bytes(b"%PDF")
			form = directory / "Estate Planning Questionnaire.pdf"
			form.write_bytes(b"%PDF")
			source, kind = choose_questionnaire(
				inspection(
					pdf_entry(fpoa, "scanned"),
					pdf_entry(old, "flat-text"),
					recommended=str(fpoa),
					candidates=[str(fpoa), str(old)],
				),
				directory,
				form,
			)
			self.assertEqual(old, source)
			self.assertEqual("flat-text", kind)

	def test_choose_questionnaire_prefers_the_recommended_pdf_over_a_docx(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			directory = Path(temporary)
			docx = directory / "Old Questionnaire.docx"
			docx.write_bytes(b"PK")
			pdf = directory / "Scanned EPQ.pdf"
			pdf.write_bytes(b"%PDF")
			form = directory / "Estate Planning Questionnaire.pdf"
			form.write_bytes(b"%PDF")
			source, kind = choose_questionnaire(
				inspection(
					{"path": str(docx), "kind": "docx"},
					pdf_entry(pdf, "scanned"),
					recommended=str(pdf),
				),
				directory,
				form,
			)
			self.assertEqual(pdf, source)
			self.assertEqual("scanned", kind)


class DocxPdfConversionTests(unittest.TestCase):
	def test_wordcraft_is_preferred_and_strict_is_forwarded(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			docx = root / "Will - Client.docx"
			docx.write_bytes(b"docx")
			output_dir = root / "pdf"
			calls = root / "calls.txt"
			script = root / "wordcraft-cli"
			script.write_text(
				f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{calls}'\necho PDF > \"$3\"\n"
			)
			script.chmod(0o755)
			with patch.dict(os.environ, {"LILY_WORDCRAFT": str(script)}):
				pdf = questionnaire_agent.convert_docx_to_pdf(
					docx, output_dir, strict=True
				)

			self.assertEqual(output_dir / "Will - Client.pdf", pdf)
			self.assertEqual("PDF\n", pdf.read_text())
			self.assertEqual(
				[
					"convert",
					str(docx),
					str(output_dir / "Will - Client.pdf"),
					"--strict",
				],
				calls.read_text().splitlines(),
			)

	def test_a_missing_converter_names_both_options(self) -> None:
		with tempfile.TemporaryDirectory() as temporary:
			root = Path(temporary)
			docx = root / "Will - Client.docx"
			docx.write_bytes(b"docx")
			with (
				patch.dict(
					os.environ,
					{"LILY_WORDCRAFT": "", "LILY_LIBREOFFICE": ""},
				),
				patch.object(questionnaire_agent.shutil, "which", return_value=None),
			):
				with self.assertRaises(QuestionnaireError) as context:
					questionnaire_agent.convert_docx_to_pdf(docx, root / "pdf")
			self.assertIn("WordCraft or LibreOffice", str(context.exception))


if __name__ == "__main__":
	unittest.main()
