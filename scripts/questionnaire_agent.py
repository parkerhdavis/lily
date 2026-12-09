#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read a completed questionnaire into the current form, or rebuild it from answers.

The converter in the template library owns the form: it reads a fillable PDF's
fields, maps a legacy form, builds and validates the current questionnaire, and
writes the conversion report. This module adds the page-by-page transcription
path for a scanned, flat-text, or DOCX questionnaire, then runs the same build,
validate, and report steps so every path ends at the same three files in the
preparation step: ``Questionnaire Answers.json``, ``Questionnaire.pdf``, and
``Conversion Report.md``.

The answers file is the attorney's record. ``rebuild`` reads it and never
rewrites it, so an edited answer survives the next build. A validation failure
is an ordinary ``ok:false`` outcome with a report, not a process failure.

Every build writes ``Questionnaire Validation.json`` in the preparation step,
hashing the built PDF and the answers it was validated against. Drafting reads
that receipt as a hard gate, so a build or validation failure writes ``ok:false``
before it returns and no earlier receipt can release answers it never saw.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import client_lifecycle
import client_names
import lily_settings
import ollama_agent

QUESTIONNAIRE_PROJECT = "00 - Questionnaire"
CONVERTER = "scripts/convert.ts"
CURRENT_FORM = "Estate Planning Questionnaire.pdf"
ANSWERS_FILE = client_lifecycle.QUESTIONNAIRE_ANSWERS
OUTPUT_PDF = client_lifecycle.QUESTIONNAIRE_PDF
REPORT_FILE = client_lifecycle.CONVERSION_REPORT
VALIDATION_FILE = client_lifecycle.QUESTIONNAIRE_VALIDATION
RECEIPT_VERSION = 1

DEFAULT_DPI = 150
PAGES_PER_GROUP = 4
TRANSCRIPTION_MAX_TOKENS = 8192
MAX_TRANSCRIPTION_ITERATIONS = 4
MAX_CORRECTIONS = 2
MAX_SOURCE_TEXT = 20000
COMMAND_TIMEOUT = 600
DOCX_TIMEOUT = 300

PAGE_REFERENCE = re.compile(r"(?:page|p\.)\s*\d+", re.IGNORECASE)
SOURCE_REFERENCE = re.compile(
	r"\b(?:page|sheet|pdf|docx|scan|scanned|text|form|attachment|transcript)\b",
	re.IGNORECASE,
)
QUESTIONNAIRE_NAME = re.compile(r"epq|questionnaire|estate planning", re.IGNORECASE)


class QuestionnaireError(Exception):
	"""The questionnaire flow cannot continue for a reason the report should state."""


class TranscriptionTruncated(Exception):
	"""The transcription model spent its whole output budget without answering."""


# ── Converter ───────────────────────────────────────────────────────────────


def bun_binary() -> str:
	override = os.environ.get("LILY_BUN", "").strip()
	if override:
		return override
	candidate = Path.home() / ".bun" / "bin" / "bun"
	if candidate.is_file():
		return str(candidate)
	return "bun"


def libreoffice_binary() -> str:
	override = os.environ.get("LILY_LIBREOFFICE", "").strip()
	if override:
		return override
	return shutil.which("libreoffice") or shutil.which("soffice") or ""


def wordcraft_binary() -> str:
	override = os.environ.get("LILY_WORDCRAFT", "").strip()
	if override:
		return override
	return shutil.which("wordcraft-cli") or ""


class Converter:
	"""The questionnaire project's deterministic commands."""

	def __init__(self, project: Path, timeout: int = COMMAND_TIMEOUT) -> None:
		self.project = project
		self.timeout = timeout

	def run(self, *arguments: str) -> tuple[int, str, str]:
		command = [bun_binary(), "run", CONVERTER, *arguments]
		try:
			completed = subprocess.run(
				command,
				cwd=self.project,
				capture_output=True,
				text=True,
				timeout=self.timeout,
			)
		except FileNotFoundError as error:
			raise QuestionnaireError(f"Bun was not found: {error}") from error
		except subprocess.TimeoutExpired as error:
			raise QuestionnaireError(
				f"The questionnaire converter timed out after {self.timeout} seconds: {' '.join(arguments)}"
			) from error
		return completed.returncode, completed.stdout, completed.stderr

	def json(self, *arguments: str) -> dict:
		code, stdout, stderr = self.run(*arguments)
		if code != 0:
			detail = stderr.strip() or stdout.strip() or f"exit {code}"
			raise QuestionnaireError(f"The questionnaire converter failed: {detail}")
		try:
			value = json.loads(stdout)
		except json.JSONDecodeError as error:
			raise QuestionnaireError(
				f"The questionnaire converter printed unreadable output: {error}"
			) from error
		if not isinstance(value, dict):
			raise QuestionnaireError("The questionnaire converter printed something that is not an object")
		return value

	def inspect(self, source: Path) -> dict:
		return self.json("inspect", "--source", _absolute(source), "--json")

	def read_fields(self, pdf: Path, out: Path) -> dict:
		out = Path(out).expanduser().resolve()
		out.parent.mkdir(parents=True, exist_ok=True)
		self.json("read", "--pdf", _absolute(pdf), "--out", str(out))
		try:
			value = json.loads(out.read_text(encoding="utf-8-sig"))
		except (OSError, json.JSONDecodeError) as error:
			raise QuestionnaireError(f"The questionnaire reader wrote no field map: {error}") from error
		if not isinstance(value, dict):
			raise QuestionnaireError("The questionnaire reader wrote no field map")
		return value

	def render_pages(self, pdf: Path, out_dir: Path) -> dict:
		return self.json(
			"images",
			"--pdf",
			_absolute(pdf),
			"--out-dir",
			_absolute(out_dir),
			"--dpi",
			str(DEFAULT_DPI),
		)

	def map_legacy(self, fields: Path, out: Path, source: Path, questionnaire: Path) -> dict:
		out = Path(out).expanduser().resolve()
		out.parent.mkdir(parents=True, exist_ok=True)
		return self.json(
			"map-legacy",
			"--fields",
			_absolute(fields),
			"--out",
			str(out),
			"--source",
			_absolute(source),
			"--questionnaire",
			_absolute(questionnaire),
		)

	def build(self, answers: Path, out: Path) -> dict:
		out = Path(out).expanduser().resolve()
		out.parent.mkdir(parents=True, exist_ok=True)
		return self.json("build", "--answers", _absolute(answers), "--out", str(out))

	def validate(self, answers: Path, pdf: Path) -> dict:
		"""Return the validator's JSON even when it exits 1 with ``ok:false``."""
		code, stdout, stderr = self.run(
			"validate", "--answers", _absolute(answers), "--pdf", _absolute(pdf)
		)
		try:
			value = json.loads(stdout)
		except json.JSONDecodeError as error:
			detail = stderr.strip() or stdout.strip() or f"exit {code}"
			raise QuestionnaireError(f"The questionnaire validator failed: {detail}") from error
		if not isinstance(value, dict) or "ok" not in value:
			raise QuestionnaireError("The questionnaire validator printed something that is not a validation")
		return value

	def report(self, answers: Path, out: Path, pdf: Path | None = None) -> dict:
		out = Path(out).expanduser().resolve()
		out.parent.mkdir(parents=True, exist_ok=True)
		arguments = ["report", "--answers", _absolute(answers), "--out", str(out)]
		if pdf is not None:
			arguments.extend(["--pdf", _absolute(pdf)])
		return self.json(*arguments)

	def valid_fields(self, form: Path, work_dir: Path) -> tuple[set[str], set[str]]:
		fields = self.read_fields(form, work_dir / "current-fields.json")
		values = fields.get("values")
		checks = fields.get("checks")
		if not isinstance(values, dict) or not isinstance(checks, dict) or not values:
			raise QuestionnaireError(f"The current questionnaire has no readable fields: {form}")
		return set(values), set(checks)


# ── Source selection ────────────────────────────────────────────────────────


def _resolved(path: str | Path) -> Path:
	return Path(path).expanduser().resolve()


def _absolute(path: str | Path) -> str:
	return str(Path(path).expanduser().resolve())


def _working_file(client: Path, name: str) -> Path:
	"""A questionnaire working file inside the preparation step."""
	return client / client_lifecycle.PREPARATION_DIR / name


def _answer_values(answers: dict | None) -> dict:
	"""The values object inside an answers record, or the mapping itself."""
	if not isinstance(answers, dict):
		return {}
	values = answers.get("values")
	return values if isinstance(values, dict) else answers


def questionnaire_target(client: Path, answers: dict | None = None) -> Path:
	"""The current questionnaire's path, client-qualified when the name is known."""
	name = client_names.questionnaire_filename(_answer_values(answers), client)
	return _working_file(client, name)


def report_target(client: Path, answers: dict | None = None) -> Path:
	"""The conversion report's path, client-qualified when the name is known."""
	name = client_names.report_filename(_answer_values(answers), client)
	return _working_file(client, name)


def questionnaire_kind(inspection: dict, path: Path) -> str:
	resolved = _resolved(path)
	for entry in inspection.get("files") or []:
		if not isinstance(entry, dict) or not entry.get("path"):
			continue
		if _resolved(str(entry["path"])) == resolved:
			kind = entry.get("kind")
			return str(kind) if kind else "unknown"
	return {".pdf": "unknown", ".docx": "docx"}.get(resolved.suffix.lower(), "unknown")


def _is_source_path(client: Path, path: str | Path) -> bool:
	"""Whether a questionnaire candidate sits where source material belongs.

	The converter inspects the whole client folder. A current form, a final PDF,
	or a signed letter is not source material, so the conversion must choose
	only from `0 - Source` or from a folder outside the lifecycle stages.
	"""
	try:
		relative = Path(path).resolve().relative_to(client.resolve())
	except ValueError:
		return False
	parts = relative.parts
	if not parts:
		return False
	if client_lifecycle.is_stage_name(parts[0]):
		return parts[0] == client_lifecycle.SOURCE_DIR
	return True


def _source_inspection(inspection: dict, client: Path) -> dict:
	"""The converter's inspection with every non-source candidate removed."""
	filtered = dict(inspection)
	filtered["files"] = [
		entry
		for entry in inspection.get("files") or []
		if isinstance(entry, dict)
		and entry.get("path")
		and _is_source_path(client, str(entry["path"]))
	]
	filtered["questionnaire_candidates"] = [
		path
		for path in inspection.get("questionnaire_candidates") or []
		if isinstance(path, str) and _is_source_path(client, path)
	]
	recommended = inspection.get("recommended")
	filtered["recommended"] = (
		recommended
		if isinstance(recommended, str) and _is_source_path(client, recommended)
		else None
	)
	return filtered


def choose_questionnaire(
	inspection: dict, client_dir: Path, current_form: Path
) -> tuple[Path, str]:
	"""Pick the source questionnaire from an inspection, including a DOCX.

	The converter recommends name-matched PDFs and never a DOCX, so a folder
	holding only a Word form falls through to the file list here.
	"""
	form = _resolved(current_form)

	def usable(path: str | Path) -> bool:
		candidate = _resolved(path)
		return (
			candidate.exists()
			and candidate != form
			and not client_names.is_questionnaire_name(candidate.name)
		)

	recommended = inspection.get("recommended")
	if isinstance(recommended, str) and usable(recommended):
		if QUESTIONNAIRE_NAME.search(Path(recommended).name):
			return _resolved(recommended), questionnaire_kind(inspection, Path(recommended))

	candidates = [
		path
		for path in inspection.get("questionnaire_candidates") or []
		if isinstance(path, str) and usable(path)
	]
	named_candidates = [
		path for path in candidates if QUESTIONNAIRE_NAME.search(Path(path).name)
	]
	if named_candidates:
		path = named_candidates[0]
		return _resolved(path), questionnaire_kind(inspection, Path(path))
	if isinstance(recommended, str) and usable(recommended):
		return _resolved(recommended), questionnaire_kind(inspection, Path(recommended))
	if candidates:
		return _resolved(candidates[0]), questionnaire_kind(inspection, Path(candidates[0]))

	files = [entry for entry in inspection.get("files") or [] if isinstance(entry, dict) and entry.get("path")]
	named = [entry for entry in files if QUESTIONNAIRE_NAME.search(Path(str(entry["path"])).name)]
	preferred = named or files
	for kind in ("docx", "fillable", "flat-text", "scanned"):
		for entry in preferred:
			if entry.get("kind") == kind and usable(str(entry["path"])):
				return _resolved(str(entry["path"])), kind
	for entry in files:
		if usable(str(entry["path"])) and _resolved(str(entry["path"])).suffix.lower() in {".pdf", ".docx"}:
			path = _resolved(str(entry["path"]))
			return path, questionnaire_kind(inspection, path)
	raise QuestionnaireError(
		"No questionnaire was found in this folder; put the old form in it first"
	)


# ── Input preparation ───────────────────────────────────────────────────────


def convert_docx_to_pdf(docx: Path, output_dir: Path, *, strict: bool = False) -> Path:
	"""Convert a Word document to PDF with WordCraft, or LibreOffice as a fallback.

	WordCraft's ordinary PDF export renders the document's final view, so a
	reviewed draft's tracked changes appear as accepted text; ``--markup`` is
	never passed. ``strict`` asks WordCraft to refuse a page whose character
	cannot be drawn or whose picture is missing rather than write a degraded
	PDF, which is the right choice for a signature-ready document.
	"""
	output_dir.mkdir(parents=True, exist_ok=True)
	target = output_dir / f"{docx.stem}.pdf"
	wordcraft = wordcraft_binary()
	if wordcraft:
		command = [wordcraft, "convert", str(docx), str(target)]
		if strict:
			command.append("--strict")
		try:
			completed = subprocess.run(
				command, capture_output=True, text=True, timeout=DOCX_TIMEOUT
			)
		except FileNotFoundError as error:
			raise QuestionnaireError(f"WordCraft could not be started: {error}") from error
		except subprocess.TimeoutExpired as error:
			raise QuestionnaireError(
				f"WordCraft timed out after {DOCX_TIMEOUT} seconds converting {docx}"
			) from error
		if completed.returncode != 0 or not target.is_file():
			detail = (completed.stderr or completed.stdout).strip() or f"exit {completed.returncode}"
			raise QuestionnaireError(f"WordCraft could not convert {docx.name} to PDF: {detail}")
		return target
	binary = libreoffice_binary()
	if not binary:
		raise QuestionnaireError(
			"WordCraft or LibreOffice is required to convert a DOCX to PDF; install WordCraft or LibreOffice, or set LILY_WORDCRAFT or LILY_LIBREOFFICE"
		)
	profile = output_dir / "libreoffice-profile"
	profile.mkdir(parents=True, exist_ok=True)
	command = [
		binary,
		"--headless",
		"--norestore",
		"--nolockcheck",
		f"-env:UserInstallation={profile.as_uri()}",
		"--convert-to",
		"pdf",
		"--outdir",
		str(output_dir),
		str(docx),
	]
	try:
		completed = subprocess.run(
			command, capture_output=True, text=True, timeout=DOCX_TIMEOUT
		)
	except FileNotFoundError as error:
		raise QuestionnaireError(f"LibreOffice could not be started: {error}") from error
	except subprocess.TimeoutExpired as error:
		raise QuestionnaireError(
			f"LibreOffice timed out after {DOCX_TIMEOUT} seconds converting {docx}"
		) from error
	if completed.returncode != 0 or not target.is_file():
		detail = (completed.stderr or completed.stdout).strip() or f"exit {completed.returncode}"
		raise QuestionnaireError(f"LibreOffice could not convert {docx.name} to PDF: {detail}")
	return target


def pdf_text(pdf: Path) -> str:
	"""Return the PDF's flat text when poppler is available, otherwise nothing."""
	binary = shutil.which("pdftotext")
	if not binary:
		return ""
	try:
		completed = subprocess.run(
			[binary, str(pdf), "-"], capture_output=True, text=True, timeout=120
		)
	except (FileNotFoundError, subprocess.TimeoutExpired):
		return ""
	if completed.returncode != 0:
		return ""
	text = completed.stdout.strip()
	if len(text) > MAX_SOURCE_TEXT:
		text = text[:MAX_SOURCE_TEXT] + "\n[remaining text omitted]"
	return text


# ── Transcription ───────────────────────────────────────────────────────────

TRANSCRIPTION_PROMPT = """You are Lily's questionnaire transcriber. You read page images of a client's completed Estate Planning Questionnaire and record what the pages say using the current form's exact field names.

The form holds text values and checkboxes. Use only the field names supplied in this conversation. A value or a checked box with any other name is rejected. Clients are not contacts: their identities belong in a.client.* and b.client.*, never in a people.NN row. Every person named in a role is written with their full name exactly as the roster or the clients write it, and the roster keeps that same spelling. Never draw a legal conclusion, give advice, or answer a question the client left blank.

Every value and every checked box must cite where it came from in sources, for example "page 3". Leave a field out when the page does not answer it rather than guessing. A short inference is allowed only when the form's own structure makes the answer unambiguous, such as a state that follows the city and ZIP on the same page; every inferred field must appear in the inferred array with the reason, and the attorney sees it as a review item. Anything illegible, ambiguous, conflicting across pages, missing where the form requires it, or asking for a legal decision such as a distribution election or a co-agent belongs in review, not in values or checks.

A failed call changes nothing: the tool returns the exact problem, you correct that call, and you continue. When you have recorded every answer this page group shows, call submit_transcription exactly once. Do not repeat answers from another page group, and do not flag a field as missing because this group does not contain it."""

SUBMIT_TRANSCRIPTION = {
	"type": "function",
	"function": {
		"name": "submit_transcription",
		"description": (
			"Submit the answers read from these pages. Call it once for this page group, with "
			"values, checks, sources, review, and the inferred array."
		),
		"parameters": {
			"type": "object",
			"properties": {
				"values": {
					"type": "object",
					"additionalProperties": {"type": "string"},
					"description": (
						"Answers keyed by exact field name. Omit a question the client left blank; "
						"an empty string is not an answer."
					),
				},
				"checks": {
					"type": "object",
					"additionalProperties": {"type": "boolean"},
					"description": "Checkbox results keyed by exact check field name.",
				},
				"sources": {
					"type": "object",
					"additionalProperties": {"type": "string"},
					"description": (
						'Page provenance for every answered field, for example "page 3". '
						"A value or checked box without one is rejected."
					),
				},
				"review": {
					"type": "array",
					"items": {
						"type": "object",
						"properties": {
							"field": {"type": "string"},
							"note": {"type": "string"},
							"source": {"type": "string"},
						},
						"required": ["note"],
					},
					"description": (
						"What the attorney must confirm: illegible, ambiguous, conflicting, or "
						"missing information, and any legal-intent question."
					),
				},
				"inferred": {
					"type": "array",
					"items": {
						"type": "object",
						"properties": {
							"field": {"type": "string"},
							"reason": {"type": "string"},
						},
						"required": ["field", "reason"],
					},
					"description": (
						"One item for every field whose answer was inferred rather than read. "
						"Empty when nothing was inferred."
					),
				},
			},
			"required": ["values", "checks", "sources", "review", "inferred"],
		},
	},
}


def has_source_evidence(source: str) -> bool:
	return bool(PAGE_REFERENCE.search(source) or SOURCE_REFERENCE.search(source))


def validate_transcription(
	arguments: dict, value_fields: set[str], check_fields: set[str]
) -> dict:
	"""Validate one submit_transcription call and return its normalised form.

	Only non-empty string values and true checks are kept for persistence, but
	false checks are kept here so a true/false disagreement across pages can be
	found during the merge. Every persisted answer needs page provenance.
	"""
	problems: list[str] = []
	raw_values = arguments.get("values")
	raw_checks = arguments.get("checks")
	raw_sources = arguments.get("sources")
	raw_review = arguments.get("review")
	raw_inferred = arguments.get("inferred")

	if not isinstance(raw_values, dict):
		problems.append("values must be an object of field names to strings")
		raw_values = {}
	if not isinstance(raw_checks, dict):
		problems.append("checks must be an object of field names to booleans")
		raw_checks = {}
	if not isinstance(raw_sources, dict):
		problems.append("sources must be an object of field names to page references")
		raw_sources = {}
	if not isinstance(raw_review, list):
		problems.append("review must be an array of review items")
		raw_review = []
	if not isinstance(raw_inferred, list):
		problems.append("inferred must be an array; send [] when nothing was inferred")
		raw_inferred = []

	values: dict[str, str] = {}
	checks: dict[str, bool] = {}
	sources: dict[str, str] = {}
	answered: set[str] = set()
	for field, value in raw_values.items():
		if not isinstance(field, str):
			problems.append("values keys must be field names as strings")
			continue
		if field not in value_fields:
			problems.append(f'Unknown value field "{field}"')
			continue
		if not isinstance(value, str):
			problems.append(f'Value for "{field}" must be a string')
			continue
		trimmed = value.strip()
		if trimmed:
			values[field] = trimmed
			answered.add(field)
		else:
			values[field] = ""
	for field, value in raw_checks.items():
		if not isinstance(field, str):
			problems.append("checks keys must be field names as strings")
			continue
		if field not in check_fields:
			problems.append(f'Unknown check field "{field}"')
			continue
		if not isinstance(value, bool):
			problems.append(f'Check for "{field}" must be true or false')
			continue
		checks[field] = value
		if value:
			answered.add(field)
	for field, source in raw_sources.items():
		if not isinstance(field, str) or not isinstance(source, str):
			problems.append("sources must map field names to page references")
			continue
		if field not in value_fields and field not in check_fields:
			problems.append(f'Unknown source field "{field}"')
			continue
		if not source.strip():
			continue
		sources[field] = source.strip()

	for field in sorted(answered):
		source = sources.get(field, "")
		if not source:
			problems.append(f'Field "{field}" has an answer but no source')
		elif not has_source_evidence(source):
			problems.append(
				f'Source for "{field}" must name the page or document, for example "page 3"'
			)

	review: list[dict] = []
	for item in raw_review:
		if not isinstance(item, dict):
			problems.append("Each review item must be an object")
			continue
		note = item.get("note")
		if not isinstance(note, str) or not note.strip():
			problems.append("Each review item needs a non-empty note")
			continue
		entry: dict = {"note": note.strip()}
		field = item.get("field")
		if field is not None:
			if not isinstance(field, str):
				problems.append("A review item's field must be a string")
				continue
			if field.strip():
				entry["field"] = field.strip()
		source = item.get("source")
		if source is not None:
			if not isinstance(source, str):
				problems.append("A review item's source must be a string")
				continue
			if source.strip():
				entry["source"] = source.strip()
		review.append(entry)

	inferred: list[dict] = []
	seen_inferred: set[str] = set()
	for item in raw_inferred:
		if not isinstance(item, dict):
			problems.append("Each inferred item must be an object")
			continue
		field = item.get("field")
		reason = item.get("reason")
		if not isinstance(field, str) or not field.strip():
			problems.append("Each inferred item needs a field name")
			continue
		field = field.strip()
		if field not in value_fields and field not in check_fields:
			problems.append(f'Inferred field "{field}" is not a field on the current form')
			continue
		if not isinstance(reason, str) or not reason.strip():
			problems.append(f'Inferred field "{field}" needs a reason')
			continue
		if field in seen_inferred:
			problems.append(f'The inferred array names "{field}" more than once')
			continue
		if field not in answered:
			problems.append(
				f'Inferred field "{field}" is not among this submission\'s answers'
			)
			continue
		seen_inferred.add(field)
		inferred.append({"field": field, "reason": reason.strip()})

	if problems:
		raise ValueError("; ".join(problems))

	return {
		"values": values,
		"checks": checks,
		"sources": {field: source for field, source in sources.items() if field in answered},
		"review": review,
		"inferred": inferred,
	}


def persisted_checks(checks: dict[str, bool]) -> dict[str, bool]:
	return {field: True for field, value in checks.items() if value is True}


def _join_sources(values) -> str:
	seen: list[str] = []
	for value in values:
		cleaned = str(value).strip()
		if cleaned and cleaned not in seen:
			seen.append(cleaned)
	return "; ".join(seen)


def merge_transcriptions(parts: list[dict]) -> dict:
	"""Combine page-group transcriptions without guessing across a conflict.

	A field answered differently in two groups is left out of the form and
	becomes a review item; no page's value wins. Every inferred field that
	survives the merge also becomes a review item marked as inferred.
	"""
	observed_values: dict[str, list[tuple[str, str]]] = {}
	observed_checks: dict[str, list[tuple[bool, str]]] = {}
	review: list[dict] = []
	seen_review: set[tuple[str, str]] = set()
	inferred: dict[str, dict] = {}

	for part in parts:
		for field, value in part["values"].items():
			if value:
				observed_values.setdefault(field, []).append((value, part["sources"].get(field, "")))
		for field, value in part["checks"].items():
			observed_checks.setdefault(field, []).append((value, part["sources"].get(field, "")))
		for item in part["review"]:
			key = (item.get("field", ""), item["note"])
			if key in seen_review:
				continue
			seen_review.add(key)
			review.append(dict(item))
		for item in part["inferred"]:
			inferred.setdefault(item["field"], dict(item))

	values: dict[str, str] = {}
	checks: dict[str, bool] = {}
	sources: dict[str, str] = {}
	conflicts: list[dict] = []

	for field in sorted(observed_values):
		seen = observed_values[field]
		if len({value for value, _ in seen}) == 1:
			values[field] = seen[0][0]
			sources[field] = _join_sources(source for _, source in seen)
		else:
			described = ", ".join(
				f'"{value}" ({source or "no source"})' for value, source in seen
			)
			conflicts.append(
				{
					"field": field,
					"note": (
						f"Conflicting answers across pages: {described}. "
						"Confirm the correct answer before drafting."
					),
					"source": _join_sources(source for _, source in seen),
				}
			)

	for field in sorted(observed_checks):
		seen = observed_checks[field]
		if len({value for value, _ in seen}) == 1:
			checks[field] = seen[0][0]
			if seen[0][0]:
				sources[field] = _join_sources(source for value, source in seen if value)
		else:
			conflicts.append(
				{
					"field": field,
					"note": (
						"Conflicting checkbox results across pages. "
						"Confirm whether the box is checked before drafting."
					),
					"source": _join_sources(source for _, source in seen),
				}
			)

	for item in conflicts:
		key = (item.get("field", ""), item["note"])
		if key in seen_review:
			continue
		seen_review.add(key)
		review.append(item)
	for field in sorted(inferred):
		if field not in values and checks.get(field) is not True:
			continue
		item = inferred[field]
		entry = {
			"field": field,
			"note": f"Inferred: {item['reason']}",
			"source": sources.get(field, ""),
			"inferred": True,
		}
		key = (field, entry["note"])
		if key in seen_review:
			continue
		seen_review.add(key)
		review.append(entry)

	return {
		"values": values,
		"checks": checks,
		"sources": sources,
		"review": review,
		"inferred": [inferred[field] for field in sorted(inferred) if field in values or checks.get(field) is True],
	}


def field_catalogue(value_fields: set[str], check_fields: set[str]) -> str:
	return (
		"Text fields (use these exact names for values):\n"
		+ "\n".join(sorted(value_fields))
		+ "\n\nCheckbox fields (use these exact names for checks):\n"
		+ "\n".join(sorted(check_fields))
	)


def transcription_context(
	source: Path, kind: str, value_fields: set[str], check_fields: set[str], text: str
) -> str:
	lines = [
		f"Questionnaire file: {source.name} ({kind}).",
		"",
		field_catalogue(value_fields, check_fields),
	]
	if text:
		lines.extend(["", "Flat text extracted from the PDF follows. It is a convenience; the page images are the evidence.", "", text])
	return "\n".join(lines)


def page_note(images: list[str], page_start: int, page_total: int) -> str:
	names = [Path(image).name for image in images]
	last = page_start + len(images) - 1
	if page_start == 1 and last == page_total:
		return f"\n\nPage images: {page_total} in order ({', '.join(names)}). Read every one."
	return (
		f"\n\nPage images: pages {page_start} to {last} of {page_total} ({', '.join(names)}). "
		"Another pass covers the remaining pages, so do not treat a field as missing because "
		"this page group does not show it."
	)


def transcribe_group(
	api_key: str,
	model: str,
	context: str,
	images: list[str],
	page_start: int,
	page_total: int,
	label: str,
	value_fields: set[str],
	check_fields: set[str],
	output_dir: Path,
	timeout: int,
	transcript: list[str],
) -> dict:
	messages = [
		{"role": "system", "content": TRANSCRIPTION_PROMPT},
		{"role": "user", "content": context + page_note(images, page_start, page_total)},
	]
	if images:
		messages.append({"role": "user", "content": ollama_agent.image_parts(images)})
	transcript.append(
		f"# Transcription {label}\n\n{TRANSCRIPTION_PROMPT}\n\n{messages[1]['content']}\n\n"
		f"({len(images)} page image(s) supplied)"
	)
	corrections = 0
	for attempt in range(MAX_TRANSCRIPTION_ITERATIONS):
		print(
			f"Ollama Cloud: transcribing {len(images)} page(s), {label}, attempt {attempt + 1}",
			file=sys.stderr,
			flush=True,
		)
		response = ollama_agent.chat(
			api_key, model, messages, TRANSCRIPTION_MAX_TOKENS, timeout, [SUBMIT_TRANSCRIPTION]
		)
		ollama_agent.record_call(
			output_dir, f"transcription-{label}-{attempt + 1}", messages, response
		)
		assistant = ollama_agent.assistant_message(response, attempt * 10)
		calls = assistant.get("tool_calls", [])
		if not calls:
			if response.get("finish_reason") == "length" and corrections == 0:
				transcript.append(
					f"## Transcription Truncated\n\nThe model used its whole output budget without "
					f"answering (finish_reason=length) on {len(images)} page(s)."
				)
				raise TranscriptionTruncated()
			corrections += 1
			transcript.append(
				f"## Transcription Correction {corrections}\n\n"
				f"The model returned no tool call (finish_reason={response.get('finish_reason')}):\n\n"
				f"{response.get('content')}"
			)
			if corrections > MAX_CORRECTIONS:
				raise QuestionnaireError(
					"The transcription model returned no submit_transcription call after two corrections"
				)
			messages.append(assistant)
			messages.append(
				{
					"role": "user",
					"content": (
						"You must finish by calling submit_transcription with values, checks, sources, "
						"review, and inferred."
					),
				}
			)
			continue
		messages.append(assistant)
		transcription = None
		for call in calls:
			name = call["function"]["name"]
			arguments, error = ollama_agent.parse_arguments(call["function"]["arguments"])
			if name != "submit_transcription":
				payload = {"ok": False, "error": f"Unknown tool {name!r}; call submit_transcription"}
			elif error:
				payload = {"ok": False, "error": error}
			else:
				try:
					transcription = validate_transcription(
						arguments or {}, value_fields, check_fields
					)
					payload = {"ok": True, "recorded": True}
				except ValueError as invalid:
					payload = {"ok": False, "error": str(invalid)}
			messages.append(ollama_agent.tool_message(call["id"], payload))
			transcript.append(
				ollama_agent.tool_log(
					attempt + 1,
					name,
					arguments if arguments is not None else call["function"]["arguments"],
					payload,
				)
			)
		if transcription is not None:
			return transcription
	raise QuestionnaireError("The transcription model did not submit a valid transcription")


def transcribe_pages(
	api_key: str,
	model: str,
	context: str,
	images: list[str],
	page_start: int,
	page_total: int,
	label: str,
	value_fields: set[str],
	check_fields: set[str],
	output_dir: Path,
	timeout: int,
	transcript: list[str],
) -> dict:
	"""Transcribe these pages, halving them when the model cannot answer in one pass."""
	try:
		return transcribe_group(
			api_key, model, context, images, page_start, page_total, label,
			value_fields, check_fields, output_dir, timeout, transcript,
		)
	except TranscriptionTruncated:
		if len(images) <= 1:
			raise QuestionnaireError(
				"The transcription model used its whole output budget on a single page and never answered"
			) from None
		middle = len(images) // 2
		return merge_transcriptions(
			[
				transcribe_pages(
					api_key, model, context, images[:middle], page_start, page_total,
					label + "a", value_fields, check_fields, output_dir, timeout, transcript,
				),
				transcribe_pages(
					api_key, model, context, images[middle:], page_start + middle, page_total,
					label + "b", value_fields, check_fields, output_dir, timeout, transcript,
				),
			]
		)


def transcribe(
	api_key: str,
	model: str,
	source_pdf: Path,
	kind: str,
	converter: Converter,
	form: Path,
	work_dir: Path,
	timeout: int,
) -> tuple[dict, int]:
	rendered = converter.render_pages(source_pdf, work_dir / "pages")
	images = [str(image) for image in rendered.get("images") or []]
	if not images:
		raise QuestionnaireError(f"The questionnaire renderer produced no pages for {source_pdf}")
	value_fields, check_fields = converter.valid_fields(form, work_dir)
	context = transcription_context(source_pdf, kind, value_fields, check_fields, pdf_text(source_pdf))
	transcript: list[str] = []
	try:
		parts = []
		groups = [images[index : index + PAGES_PER_GROUP] for index in range(0, len(images), PAGES_PER_GROUP)]
		for index, group in enumerate(groups):
			label = "all" if len(groups) == 1 else f"group-{index + 1}"
			parts.append(
				transcribe_pages(
					api_key,
					model,
					context,
					group,
					index * PAGES_PER_GROUP + 1,
					len(images),
					label,
					value_fields,
					check_fields,
					work_dir,
					timeout,
					transcript,
				)
			)
		merged = merge_transcriptions(parts)
	finally:
		(work_dir / "transcription.md").write_text("\n\n".join(transcript) + "\n", encoding="utf-8")
	return merged, len(images)


# ── Answers, results, and reports ───────────────────────────────────────────


def write_answers(path: Path, answers: dict) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	temporary = path.with_name(f"{path.name}.tmp")
	temporary.write_text(
		json.dumps(answers, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
	)
	temporary.replace(path)


def read_answers(path: Path) -> dict:
	try:
		text = path.read_text(encoding="utf-8-sig")
	except OSError as error:
		raise QuestionnaireError(f"The answers file could not be read: {error}") from error
	try:
		value = json.loads(text)
	except json.JSONDecodeError as error:
		raise QuestionnaireError(f"The answers file is not valid JSON: {error}") from error
	if not isinstance(value, dict):
		raise QuestionnaireError("The answers file is not a JSON object")
	if not isinstance(value.get("values", {}), dict) or not isinstance(value.get("checks", {}), dict):
		raise QuestionnaireError("The answers file needs values and checks objects")
	return value


# ── Validation receipt ──────────────────────────────────────────────────────


def sha256_file(path: Path) -> str:
	digest = hashlib.sha256()
	with Path(path).open("rb") as handle:
		for block in iter(lambda: handle.read(65536), b""):
			digest.update(block)
	return digest.hexdigest()


def _file_hash(path: Path) -> str | None:
	"""The file's hash, or ``None`` when the file is missing or unreadable."""
	if not path.is_file():
		return None
	try:
		return sha256_file(path)
	except OSError:
		return None


def write_validation_receipt(
	client_dir: Path | str,
	*,
	ok: bool,
	status: str,
	message: str,
	page_count: int = 0,
	answers: Path | None = None,
	questionnaire: Path | None = None,
	mismatches: list[str] | None = None,
	validator: dict | None = None,
) -> Path:
	"""Write the receipt the drafting gate reads, hashing the files it names."""
	client = _resolved(client_dir)
	answers_path = Path(answers) if answers is not None else _working_file(client, ANSWERS_FILE)
	pdf_path = Path(questionnaire) if questionnaire is not None else questionnaire_target(client)
	receipt = {
		"schema_version": RECEIPT_VERSION,
		"generated": _timestamp(),
		"ok": ok,
		"status": status,
		"message": message,
		"page_count": page_count,
		"answers": str(answers_path),
		"answers_sha256": _file_hash(answers_path),
		"questionnaire": str(pdf_path),
		"questionnaire_sha256": _file_hash(pdf_path),
		"mismatches": list(mismatches or []),
		"validator": validator if isinstance(validator, dict) else {},
	}
	path = _working_file(client, VALIDATION_FILE)
	path.parent.mkdir(parents=True, exist_ok=True)
	temporary = path.with_name(f"{path.name}.tmp")
	temporary.write_text(
		json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
	)
	temporary.replace(path)
	return path


def _write_receipt(client_dir: Path, **fields) -> bool:
	"""Write a failure receipt, reporting rather than raising a filesystem error."""
	try:
		write_validation_receipt(client_dir, **fields)
	except OSError:
		return False
	return True


def validation_receipt_problem(client_dir: Path | str) -> str | None:
	"""Why the folder's questionnaire does not release drafting, or ``None``.

	A folder holding a current questionnaire with neither answers nor a receipt
	is a legacy folder: it keeps the engagement-only gate. The current form may
	be ``Questionnaire.pdf`` or a client-qualified ``Questionnaire - <Name>.pdf``.
	A receipt without the answers it hashes cannot release anything, so it holds
	as a missing-answers folder rather than passing as legacy.
	"""
	client = _resolved(client_dir)
	answers = _working_file(client, ANSWERS_FILE)
	receipt_path = _working_file(client, VALIDATION_FILE)
	if not answers.is_file():
		if receipt_path.is_file():
			return (
				f"{VALIDATION_FILE} is present but Questionnaire Answers.json is missing; "
				"rebuild the questionnaire so its receipt has answers to validate"
			)
		return None
	if not receipt_path.is_file():
		return (
			f"No {VALIDATION_FILE} beside the questionnaire answers; rebuild the "
			"questionnaire so it validates before drafting"
		)
	try:
		receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
	except (OSError, json.JSONDecodeError) as error:
		return f"{VALIDATION_FILE} is not readable: {error}. Rebuild the questionnaire before drafting."
	if not isinstance(receipt, dict):
		return f"{VALIDATION_FILE} is not a validation receipt. Rebuild the questionnaire before drafting."
	if receipt.get("ok") is not True:
		detail = (
			"; ".join(str(item) for item in receipt.get("mismatches") or [])
			or str(receipt.get("message") or "").strip()
			or "the validator did not accept the built form"
		)
		return (
			f"The questionnaire did not validate: {detail}. "
			"Fix Questionnaire Answers.json and rebuild before drafting."
		)
	current = client_lifecycle.current_questionnaire(client)
	pdf = current.path
	if pdf is None:
		return current.problem or f"No questionnaire in {client}"
	if receipt.get("answers_sha256") != _file_hash(answers):
		return (
			"Questionnaire Answers.json changed since the questionnaire was last "
			"validated; rebuild it before drafting"
		)
	if receipt.get("questionnaire_sha256") != _file_hash(pdf):
		return (
			f"{pdf.name} changed since it was last validated; rebuild it before drafting"
		)
	return None


def review_item_resolved(item: dict) -> bool:
	"""Whether the attorney has settled one review item in the answers file."""
	return item.get("resolved") is True or str(item.get("status") or "").strip().lower() == "resolved"


def pending_review_lines(answers: dict) -> list[str]:
	"""The review items still holding drafting, in the readable form."""
	review = [
		item
		for item in answers.get("review") or []
		if isinstance(item, dict) and not review_item_resolved(item)
	]
	return review_lines({"review": review})


def review_lines(answers: dict) -> list[str]:
	lines: list[str] = []
	for item in answers.get("review") or []:
		if not isinstance(item, dict):
			continue
		note = str(item.get("note") or "").strip()
		if not note:
			continue
		field = str(item.get("field") or "").strip()
		source = str(item.get("source") or "").strip()
		line = f"{field}: {note}" if field else note
		if source:
			line += f" ({source})"
		lines.append(line)
	return lines


def validation_mismatches(validation: dict) -> list[str]:
	lines: list[str] = []
	for item in validation.get("mismatches") or []:
		if not isinstance(item, dict):
			continue
		field = str(item.get("field") or "").strip()
		note = str(item.get("note") or "").strip()
		if note:
			lines.append(f"{field}: {note}" if field else note)
	for field in validation.get("missing_fields") or []:
		lines.append(f"missing field: {field}")
	for field in validation.get("extra_values") or []:
		lines.append(f"extra value: {field}")
	if validation.get("required_client_name") is False:
		lines.append("client name: Client A's first and last name are missing")
	return lines


def build_result(
	*,
	status: str,
	questionnaire: str | None,
	kind: str | None,
	answers: Path | None,
	report: Path | None,
	page_count: int,
	ok: bool,
	review: list[str],
	mismatches: list[str],
	message: str,
	run_dir: Path | None = None,
) -> dict:
	return {
		"status": status,
		"questionnaire": questionnaire,
		"kind": kind,
		"report": str(report) if report else None,
		"answers": str(answers) if answers else None,
		"page_count": page_count,
		"ok": ok,
		"review": review,
		"mismatches": mismatches,
		"message": message,
		"run_dir": str(run_dir) if run_dir else None,
	}


def _timestamp() -> str:
	return datetime.now(timezone.utc).isoformat()


def write_report_fallback(
	path: Path,
	answers: dict | None,
	client_dir: Path,
	questionnaire: str | None,
	failure: str | None = None,
) -> None:
	"""Write a readable report when the converter's report command cannot."""
	name = (answers or {}).get("client") or client_dir.name
	lines = [
		f"# Conversion Report — {name}",
		"",
		f"Source folder: `{client_dir}`",
		f"Source questionnaire: `{questionnaire or '(not recorded)'}`",
		f"Generated: {_timestamp()}",
		"",
		"## Summary",
		"",
	]
	if answers is None:
		lines.extend(["- Filled values: 0", "- Checked boxes: 0", "- Review items: 0", ""])
	else:
		lines.extend(
			[
				f"- Filled values: {len(answers.get('values') or {})}",
				f"- Checked boxes: {len(answers.get('checks') or {})}",
				f"- Review items: {len(answers.get('review') or [])}",
				"",
			]
		)
	if failure:
		lines.extend(["## Conversion Failed", "", failure, ""])
	lines.extend(["## Review Items", ""])
	if answers is None or not answers.get("review"):
		lines.extend(["None.", ""])
	else:
		for index, item in enumerate(answers.get("review") or []):
			if not isinstance(item, dict):
				continue
			field = item.get("field")
			source = item.get("source")
			where = f"**{field}** — " if field else ""
			origin = f" ({source})" if source else ""
			lines.append(f"{index + 1}. {where}{item.get('note') or ''}{origin}")
		lines.append("")
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text("\n".join(lines), encoding="utf-8")


def _failed(
	client_dir: Path,
	message: str,
	*,
	questionnaire: str | None = None,
	kind: str | None = None,
	answers: Path | None = None,
	report: Path | None = None,
	run_dir: Path | None = None,
) -> dict:
	existing: dict | None = None
	if answers and answers.is_file():
		try:
			existing = read_answers(answers)
		except QuestionnaireError:
			existing = None
	report_path = report or report_target(client_dir, existing)
	try:
		write_report_fallback(
			report_path,
			existing,
			client_dir,
			questionnaire,
			message,
		)
		report = report_path
	except OSError:
		report = report if report and report.is_file() else None
	return build_result(
		status="failed",
		questionnaire=questionnaire,
		kind=kind,
		answers=answers if answers and answers.is_file() else None,
		report=report,
		page_count=0,
		ok=False,
		review=review_lines(existing) if existing else [],
		mismatches=[],
		message=message,
		run_dir=run_dir,
	)


def _finish(
	converter: Converter,
	answers_path: Path,
	pdf_path: Path,
	report_path: Path,
	client_dir: Path,
	questionnaire: str | None,
	kind: str | None,
	run_dir: Path,
	answers: dict | None = None,
) -> dict:
	"""Build, validate, and report; every outcome is a structured result."""
	try:
		answers = answers if answers is not None else read_answers(answers_path)
	except QuestionnaireError as error:
		return _failed(
			client_dir, str(error), questionnaire=questionnaire, kind=kind,
			answers=answers_path, run_dir=run_dir,
		)
	review = review_lines(answers)
	# Withdraw the receipt before anything is built, so an earlier good one can
	# never release answers this run has not validated yet.
	try:
		write_validation_receipt(
			client_dir,
			ok=False,
			status="building",
			message="The questionnaire is being rebuilt and has not been validated yet.",
			answers=answers_path,
			questionnaire=pdf_path,
		)
	except OSError as error:
		return _failed(
			client_dir,
			f"The questionnaire validation receipt could not be written: {error}",
			questionnaire=questionnaire,
			kind=kind,
			answers=answers_path,
			run_dir=run_dir,
		)
	try:
		converter.build(answers_path, pdf_path)
	except (QuestionnaireError, OSError) as error:
		try:
			converter.report(answers_path, report_path)
		except QuestionnaireError:
			write_report_fallback(report_path, answers, client_dir, questionnaire, str(error))
		message = f"The questionnaire could not be built: {error}"
		_write_receipt(
			client_dir,
			ok=False,
			status="failed",
			message=message,
			answers=answers_path,
			questionnaire=pdf_path,
		)
		return _failed(
			client_dir,
			message,
			questionnaire=questionnaire,
			kind=kind,
			answers=answers_path,
			report=report_path,
			run_dir=run_dir,
		)
	try:
		validation = converter.validate(answers_path, pdf_path)
	except (QuestionnaireError, OSError) as error:
		try:
			converter.report(answers_path, report_path, pdf_path)
		except QuestionnaireError:
			write_report_fallback(report_path, answers, client_dir, questionnaire, str(error))
		message = f"The questionnaire could not be validated: {error}"
		_write_receipt(
			client_dir,
			ok=False,
			status="failed",
			message=message,
			answers=answers_path,
			questionnaire=pdf_path,
		)
		return _failed(
			client_dir,
			message,
			questionnaire=questionnaire,
			kind=kind,
			answers=answers_path,
			report=report_path,
			run_dir=run_dir,
		)
	try:
		converter.report(answers_path, report_path, pdf_path)
	except (QuestionnaireError, OSError) as error:
		write_report_fallback(
			report_path, answers, client_dir, questionnaire, f"The converter report failed: {error}"
		)
	ok = validation.get("ok") is True
	page_count = int(validation.get("page_count") or 0)
	mismatches = validation_mismatches(validation)
	status = "converted" if ok else "needs_review"
	if ok:
		message = (
			f"Built a {page_count} page questionnaire with {len(review)} review item(s)."
		)
	else:
		message = (
			f"The questionnaire was built with {page_count} page(s) but did not validate: "
			f"{len(mismatches)} mismatch(es), {len(review)} review item(s)."
		)
	try:
		write_validation_receipt(
			client_dir,
			ok=ok,
			status=status,
			message=message,
			page_count=page_count,
			answers=answers_path,
			questionnaire=pdf_path,
			mismatches=mismatches,
			validator=validation,
		)
	except OSError as error:
		return build_result(
			status="failed",
			questionnaire=questionnaire,
			kind=kind,
			answers=answers_path,
			report=report_path,
			page_count=page_count,
			ok=False,
			review=review,
			mismatches=mismatches,
			message=(
				"The questionnaire was built, but its validation receipt could not be "
				f"written: {error}"
			),
			run_dir=run_dir,
		)
	return build_result(
		status=status,
		questionnaire=questionnaire,
		kind=kind,
		answers=answers_path,
		report=report_path,
		page_count=page_count,
		ok=ok,
		review=review,
		mismatches=mismatches,
		message=message,
		run_dir=run_dir,
	)


def _questionnaire_project(templates_dir: Path) -> tuple[Path, Path, Path]:
	project = templates_dir / QUESTIONNAIRE_PROJECT
	converter = project / CONVERTER
	form = project / CURRENT_FORM
	if not converter.is_file():
		raise QuestionnaireError(f"The questionnaire project is missing its converter: {converter}")
	if not form.is_file():
		raise QuestionnaireError(f"The current questionnaire is missing: {form}")
	return project, converter, form


def default_run_root() -> Path:
	override = os.environ.get("LILY_QUESTIONNAIRE_WORK_DIR", "").strip()
	if override:
		return Path(override).expanduser()
	return Path(__file__).resolve().parent.parent / ".tmp" / "questionnaire"


def _run_directory(client_dir: Path, run_root: Path | None) -> Path:
	root = Path(run_root).expanduser().resolve() if run_root is not None else default_run_root()
	run_dir = Path(root) / f"{client_dir.name}-{uuid.uuid4().hex[:8]}"
	run_dir.mkdir(parents=True, exist_ok=True)
	return run_dir


# ── Public flows ────────────────────────────────────────────────────────────


def convert(
	client_dir: Path | str,
	templates_dir: Path | str,
	*,
	source: Path | str | None = None,
	agent_model: str | None = None,
	timeout: int = 1800,
	run_root: Path | str | None = None,
	converter: Converter | None = None,
) -> dict:
	"""Convert the folder's old questionnaire into the current form.

	``source`` names the old questionnaire directly. Without it the converter
	inspects the folder and chooses the best old form in ``0 - Source``.
	"""
	client = _resolved(client_dir)
	templates = _resolved(templates_dir)
	answers_path = _working_file(client, ANSWERS_FILE)
	report_path = report_target(client)
	try:
		project, _, form = _questionnaire_project(templates)
	except QuestionnaireError as error:
		return _failed(client, str(error))
	if answers_path.exists():
		# The answers file is the attorney's edit target. Converting again would
		# rediscover its fields and destroy that work, so rebuilding is the only
		# path once it exists.
		try:
			existing_review = review_lines(read_answers(answers_path))
		except QuestionnaireError:
			existing_review = []
		return build_result(
			status="failed",
			questionnaire=str(form),
			kind=None,
			answers=answers_path,
			report=report_path if report_path.is_file() else None,
			page_count=0,
			ok=False,
			review=existing_review,
			mismatches=[],
			message=(
				"Questionnaire Answers.json already exists. Edit it and rebuild, or remove it "
				"before converting again."
			),
		)
	run_dir = _run_directory(client, Path(run_root).expanduser() if run_root else None)
	active = converter or Converter(project)
	if source is not None:
		source_path = _resolved(source)
		if not source_path.is_file():
			return _failed(
				client,
				f"Source questionnaire not found: {source_path}",
				questionnaire=str(source_path),
				run_dir=run_dir,
			)
		try:
			inspection = active.inspect(source_path.parent)
		except QuestionnaireError as error:
			return _failed(client, str(error), run_dir=run_dir)
		entry = next(
			(
				item
				for item in inspection.get("files") or []
				if isinstance(item, dict)
				and item.get("path")
				and _resolved(str(item["path"])) == source_path
			),
			None,
		)
		if entry is None:
			return _failed(
				client,
				f"The converter did not recognize the source questionnaire: {source_path}",
				questionnaire=str(source_path),
				run_dir=run_dir,
			)
		source_path = _resolved(str(entry["path"]))
		kind = str(entry.get("kind") or questionnaire_kind(inspection, source_path))
	else:
		try:
			inspection = _source_inspection(active.inspect(client), client)
			source_path, kind = choose_questionnaire(inspection, client, form)
		except QuestionnaireError as error:
			return _failed(client, str(error), run_dir=run_dir)

	if not client.is_dir():
		try:
			client.mkdir(parents=True, exist_ok=True)
		except OSError as error:
			return _failed(client, f"Client folder could not be created: {error}")

	try:
		if kind == "fillable":
			answers = _map_legacy(active, source_path, client, form, run_dir)
		else:
			answers = _transcribe(active, source_path, kind, client, form, run_dir, agent_model, timeout)
	except (QuestionnaireError, ValueError) as error:
		return _failed(
			client,
			str(error),
			questionnaire=str(source_path),
			kind=kind,
			run_dir=run_dir,
		)

	try:
		write_answers(answers_path, answers)
	except OSError as error:
		return _failed(
			client,
			f"The answers could not be written: {error}",
			questionnaire=str(source_path),
			kind=kind,
			run_dir=run_dir,
		)
	questionnaire_path = questionnaire_target(client, answers)
	report_path = report_target(client, answers)
	return _finish(
		active,
		answers_path,
		questionnaire_path,
		report_path,
		client,
		str(source_path),
		kind,
		run_dir,
	)


def _map_legacy(
	converter: Converter, source: Path, client: Path, form: Path, run_dir: Path
) -> dict:
	fields_path = run_dir / "fields.json"
	converter.read_fields(source, fields_path)
	mapped_path = run_dir / "mapped.json"
	converter.map_legacy(fields_path, mapped_path, client, form)
	try:
		answers = json.loads(mapped_path.read_text(encoding="utf-8-sig"))
	except (OSError, json.JSONDecodeError) as error:
		raise QuestionnaireError(f"The legacy mapping produced no readable answers: {error}") from error
	if not isinstance(answers, dict):
		raise QuestionnaireError("The legacy mapping produced no readable answers")
	answers["client"] = client.name
	answers["source"] = str(client)
	answers["questionnaire"] = str(source)
	return answers


def _transcribe(
	converter: Converter,
	source: Path,
	kind: str,
	client: Path,
	form: Path,
	run_dir: Path,
	agent_model: str | None,
	timeout: int,
) -> dict:
	if kind == "docx":
		source_pdf = convert_docx_to_pdf(source, run_dir / "docx")
	elif source.suffix.lower() == ".pdf":
		source_pdf = source
	else:
		raise QuestionnaireError(f"The questionnaire source is not a PDF or DOCX: {source}")
	api_key = ollama_agent.load_api_key()
	model = (
		agent_model
		or os.environ.get("LILY_AGENT_MODEL")
		or lily_settings.configured_agent_model()
		or ollama_agent.DEFAULT_MODEL
	)
	transcription, _ = transcribe(
		api_key, model, source_pdf, kind, converter, form, run_dir, timeout
	)
	values = dict(sorted(transcription["values"].items()))
	checks = dict(sorted(persisted_checks(transcription["checks"]).items()))
	sources = dict(sorted(transcription["sources"].items()))
	answers: dict = {
		"client": client.name,
		"source": str(client),
		"questionnaire": str(source),
		"values": values,
		"checks": checks,
		"sources": sources,
		"review": transcription["review"],
	}
	if transcription["inferred"]:
		answers["inferred"] = transcription["inferred"]
	return answers


def rebuild(
	client_dir: Path | str,
	templates_dir: Path | str,
	*,
	run_root: Path | str | None = None,
	converter: Converter | None = None,
) -> dict:
	"""Rebuild the questionnaire PDF from the attorney-edited root answers."""
	client = _resolved(client_dir)
	templates = _resolved(templates_dir)
	answers_path = _working_file(client, ANSWERS_FILE)
	report_path = report_target(client)
	try:
		project, _, form = _questionnaire_project(templates)
	except QuestionnaireError as error:
		return _failed(client, str(error))
	if not client.is_dir():
		return _failed(client, f"Client folder not found: {client}")
	if not answers_path.is_file():
		return _failed(
			client,
			"No Questionnaire Answers.json in this folder; convert the old questionnaire first",
		)
	run_dir = _run_directory(client, Path(run_root).expanduser() if run_root else None)
	active = converter or Converter(project)
	try:
		answers = read_answers(answers_path)
	except QuestionnaireError as error:
		return _failed(
			client, str(error), answers=answers_path, run_dir=run_dir
		)
	questionnaire = answers.get("questionnaire")
	if not isinstance(questionnaire, str) or not questionnaire.strip():
		questionnaire = str(form)
	questionnaire_path = questionnaire_target(client, answers)
	report_path = report_target(client, answers)
	return _finish(
		active,
		answers_path,
		questionnaire_path,
		report_path,
		client,
		questionnaire,
		"answers",
		run_dir,
		answers,
	)
