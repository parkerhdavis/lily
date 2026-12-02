#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Advance a client folder as far as its own files allow, without the app.

``advance`` is the file-first run the desktop actions perform, end to end: it
puts the folder in its four-stage shape, validates the attorney's questionnaire
answers, reads the engagement stage, imports the completed questionnaire, and
drafts every document the record calls for that is not already filed. Every
step reads and writes files in the client folder, so running it twice is safe:
a rebuild never rewrites the answers, an unchanged engagement reading skips the
model, and a review copy already in ``2 - Drafts`` is never drafted again.

The result is one structured object whose ``status`` is ``drafted``,
``complete``, ``needs_review``, or ``failed``, so a headless caller can branch
on the outcome instead of parsing prose.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import engagement_agent
import ollama_agent
import questionnaire_agent
from lily_cli import import_questionnaire_record

STAGE_DIRS = ("0 - Information", "1 - Engagement", "2 - Drafts", "3 - Signed")
LEGACY_STAGES = (
	("0 - Source Files", "0 - Information"),
	("1 - Drafts", "2 - Drafts"),
	("2 - Executed Docs", "3 - Signed"),
)
DRAFTS_DIR = "2 - Drafts"
ANSWERS_FILE = questionnaire_agent.ANSWERS_FILE
REVIEW_SUFFIX = " (review)"
REVIEW_NOTES = "Review Notes.md"
SIGNING_DATE_GUIDANCE = "Signing Date.md"
RECORD_FILE = "client-record.lily"
DEFAULT_TIMEOUT = 1800
DRAFT_TIMEOUT_MARGIN = 300
DRAFT_BACKEND = "ollama"


def _resolved(path: str | Path) -> Path:
	return Path(path).expanduser().resolve()


def default_run_root() -> Path:
	"""Where a run keeps its importing and drafting bundles."""
	override = os.environ.get("LILY_ADVANCE_WORK_DIR", "").strip()
	if override:
		return Path(override).expanduser()
	return REPO_ROOT / ".tmp" / "client-advance"


def _run_directory(run_root: Path | str | None) -> Path:
	root = Path(run_root).expanduser().resolve() if run_root is not None else default_run_root()
	run_dir = root / uuid.uuid4().hex
	run_dir.mkdir(parents=True, exist_ok=True)
	return run_dir


# ── Stage folders ───────────────────────────────────────────────────────────


def migrate_stages(client: Path) -> str | None:
	"""Rename an old stage folder into its current name, or explain a conflict.

	Only a whole folder that still carries an old stage name is renamed, and
	only while the current name is absent. When both exist, nothing is moved:
	merging two folders is the attorney's decision, not a guess.
	"""
	for legacy, canonical in LEGACY_STAGES:
		source = client / legacy
		if not source.is_dir():
			continue
		destination = client / canonical
		if destination.exists():
			return (
				f"Both {legacy} and {canonical} exist in {client}. Merge them by hand, then "
				"run advance again; Lily does not guess which files belong where."
			)
		source.rename(destination)
	return None


def ensure_stage_dirs(client: Path) -> None:
	for name in STAGE_DIRS:
		(client / name).mkdir(parents=True, exist_ok=True)


# ── Document selection ──────────────────────────────────────────────────────


def review_filename(filename: str) -> str:
	"""The review copy's name, e.g. `Last Will - Jessie Flanagan (review).docx`."""
	stem = Path(filename).stem or "Document"
	return f"{stem}{REVIEW_SUFFIX}.docx"


def proposed_filename(requirement: dict) -> str:
	"""The filename the record proposes, falling back the way the app does."""
	proposed = str(requirement.get("proposed_filename") or "").strip()
	if proposed:
		return proposed
	stem = Path(str(requirement.get("template_rel_path") or "")).stem or "Document"
	return f"{stem}.docx"


def signing_date_guidance(iso: str) -> str:
	"""The guidance file that dates every document's signature the same way."""
	if not engagement_agent.is_iso_date(iso):
		return ""
	return (
		"# Signing Date\n\n"
		f"- ISO: {iso}\n"
		f"- Written: {engagement_agent.written_date(iso)}\n\n"
		"Use this date wherever a document dates the client's signature.\n"
	)


def last_lines(text: str, limit: int) -> str:
	trimmed = (text or "").strip()
	if len(trimmed) <= limit:
		return trimmed
	tail = trimmed[-limit:]
	newline = tail.find("\n")
	return tail[newline + 1 :].strip() if newline >= 0 else tail.strip()


def run_draft_command(
	command: list[str], environment: dict, timeout: int
) -> subprocess.CompletedProcess:
	"""Run one drafting job through the CLI; tests replace this seam."""
	return subprocess.run(
		command, env=environment, capture_output=True, text=True, timeout=timeout
	)


def _read_summary(job: Path) -> str | None:
	try:
		text = (job / "summary.md").read_text(encoding="utf-8").strip()
	except OSError:
		return None
	return text or None


def _read_flags(job: Path) -> list[dict]:
	try:
		value = json.loads((job / "flags.json").read_text(encoding="utf-8"))
	except (OSError, json.JSONDecodeError):
		return []
	if not isinstance(value, list):
		return []
	return [item for item in value if isinstance(item, dict)]


def draft_requirements(
	client: Path,
	templates: Path,
	requirements: list,
	signing_date: str,
	model: str,
	timeout: int,
	run_root: Path,
) -> list[dict]:
	"""Draft each ready requirement that has no review copy yet, one at a time.

	A document that fails is recorded and the run continues, so one bad template
	does not hide the documents behind it.
	"""
	drafts = client / DRAFTS_DIR
	drafts.mkdir(parents=True, exist_ok=True)
	guidance_path = run_root / SIGNING_DATE_GUIDANCE
	guidance_path.write_text(signing_date_guidance(signing_date), encoding="utf-8")
	rows: list[dict] = []
	position = 0
	for requirement in requirements:
		if not isinstance(requirement, dict):
			continue
		template_rel_path = str(requirement.get("template_rel_path") or "").strip()
		if not template_rel_path:
			continue
		filename = proposed_filename(requirement)
		destination = drafts / review_filename(filename)
		row = {
			"id": requirement.get("id"),
			"filename": filename,
			"template": template_rel_path,
			"status": "not_ready",
			"ok": True,
			"skipped": True,
			"review_copy": None,
			"job": None,
			"summary": None,
			"flags": [],
			"message": "",
		}
		if destination.is_file():
			row.update(
				status="filed",
				skipped=True,
				review_copy=str(destination),
				message=f"Already filed: {destination}",
			)
			rows.append(row)
			continue
		if requirement.get("draft_ready") is False:
			row.update(
				status="not_ready",
				skipped=True,
				message=str(
					requirement.get("notes")
					or "The record marks this document as not ready to draft."
				),
			)
			rows.append(row)
			continue
		base = templates / template_rel_path
		if not base.is_file():
			row.update(status="failed", ok=False, skipped=False, message=f"Template not found: {base}")
			rows.append(row)
			continue
		position += 1
		job = run_root / f"{position:02}"
		row["job"] = str(job)
		command = [
			str(REPO_ROOT / "scripts" / "lily"),
			"docx",
			"draft-agent",
			"--base",
			str(base),
			"--client-dir",
			str(client),
			"--output-dir",
			str(job),
			"--guidance",
			str(guidance_path),
			"--agent-backend",
			DRAFT_BACKEND,
			"--agent-model",
			model,
			"--timeout",
			str(timeout),
		]
		try:
			completed = run_draft_command(
				command, os.environ.copy(), timeout + DRAFT_TIMEOUT_MARGIN
			)
		except (OSError, subprocess.TimeoutExpired) as error:
			row.update(
				status="failed",
				ok=False,
				skipped=False,
				message=f"The drafting workflow could not run: {error}",
			)
			rows.append(row)
			continue
		row["summary"] = _read_summary(job)
		row["flags"] = _read_flags(job)
		if completed.returncode != 0:
			detail = last_lines(completed.stderr, 900) or last_lines(completed.stdout, 900)
			row.update(
				status="failed",
				ok=False,
				skipped=False,
				message=detail or f"The drafting workflow exited {completed.returncode}",
			)
			rows.append(row)
			continue
		review_copy = job / "review-copy.docx"
		if not review_copy.is_file():
			row.update(
				status="failed",
				ok=False,
				skipped=False,
				message=f"The drafting workflow produced no review copy: {review_copy}",
			)
			rows.append(row)
			continue
		try:
			shutil.copyfile(review_copy, destination)
		except OSError as error:
			row.update(
				status="failed",
				ok=False,
				skipped=False,
				message=f"The review copy could not be filed: {error}",
			)
			rows.append(row)
			continue
		row.update(
			status="drafted",
			ok=True,
			skipped=False,
			review_copy=str(destination),
			message=str(destination),
		)
		rows.append(row)
	return rows


# ── Review notes ────────────────────────────────────────────────────────────


def _flag_counts(flags: list[dict]) -> list[int]:
	counts = [0, 0, 0, 0]
	for flag in flags:
		severity = str(flag.get("severity") or "info")
		slot = {"error": 0, "gap": 1, "warning": 2}.get(severity, 3)
		counts[slot] += 1
	return counts


def write_review_notes(client: Path, signing_date: str, rows: list[dict]) -> Path | None:
	"""Write the run's own notes, covering every document it actually touched."""
	run_rows = [row for row in rows if row["status"] in {"drafted", "failed"}]
	if not run_rows:
		return None
	drafted = sum(1 for row in run_rows if row["status"] == "drafted")
	failed = sum(1 for row in run_rows if row["status"] == "failed")
	written = engagement_agent.written_date(signing_date) if signing_date else ""
	lines = [
		"# Review Notes",
		"",
		f"- Client folder: {client}",
		(
			f"- Signing date: {written} ({signing_date})"
			if signing_date and written != signing_date
			else f"- Signing date: {signing_date or 'Not recorded'}"
		),
		f"- This run: {drafted} drafted, {failed} failed",
		"",
	]
	for row in run_rows:
		lines.append(f"## {row['filename']}")
		lines.append("")
		lines.append(f"- Status: {'Drafted' if row['status'] == 'drafted' else 'Failed'}")
		if row["review_copy"]:
			lines.append(f"- Review copy: {row['review_copy']}")
		lines.append(f"- Template: {row['template']}")
		if row["job"]:
			lines.append(f"- Job bundle: {row['job']}")
			if row["summary"]:
				lines.append("- Agent summary:")
				lines.append("")
				lines.append(row["summary"])
			else:
				lines.append("- Agent summary: none written")
			flags = row["flags"]
			counts = _flag_counts(flags)
			lines.append(
				f"- Agent flags: {len(flags)} total ({counts[0]} errors, {counts[1]} gaps, "
				f"{counts[2]} warnings, {counts[3]} info)"
			)
			for flag in flags:
				lines.append(
					f"  - {flag.get('severity') or 'info'}: {flag.get('message') or ''}"
				)
		if row["status"] == "failed":
			lines.append("- Message:")
			lines.append("")
			lines.append(row["message"])
		lines.append("")
	path = client / DRAFTS_DIR / REVIEW_NOTES
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text("\n".join(lines), encoding="utf-8")
	return path


# ── The run ─────────────────────────────────────────────────────────────────


def _outcome(
	status: str,
	stage: str,
	message: str,
	*,
	client: Path | None = None,
	templates: Path | None = None,
	run_dir: Path | None = None,
	signing_date: str = "",
	questionnaire: dict | None = None,
	engagement: dict | None = None,
	documents: list[dict] | None = None,
	review_notes: Path | None = None,
	record: Path | None = None,
) -> dict:
	return {
		"status": status,
		"ok": status in {"drafted", "complete"},
		"stage": stage,
		"message": message,
		"client_dir": str(client) if client else None,
		"templates_dir": str(templates) if templates else None,
		"run_dir": str(run_dir) if run_dir else None,
		"signing_date": signing_date,
		"questionnaire": questionnaire,
		"engagement": engagement,
		"documents": documents or [],
		"review_notes": str(review_notes) if review_notes else None,
		"record": str(record) if record else None,
	}


def _error_detail(text: str) -> str:
	"""Read the CLI's own error object, falling back to its raw text."""
	cleaned = (text or "").strip()
	try:
		value = json.loads(cleaned)
	except json.JSONDecodeError:
		return cleaned
	if isinstance(value, dict) and isinstance(value.get("error"), str):
		return value["error"].strip()
	return cleaned


def _engagement_reasons(engagement: dict) -> list[str]:
	notes = []
	for item in engagement.get("review") or []:
		if not isinstance(item, dict):
			continue
		note = str(item.get("note") or "").strip()
		if not note:
			continue
		field = str(item.get("field") or "").strip()
		notes.append(f"{field}: {note}" if field else note)
	return notes


def _pending_reviews(client: Path) -> list[str]:
	answers_path = client / ANSWERS_FILE
	if not answers_path.is_file():
		return []
	try:
		return questionnaire_agent.pending_review_lines(
			questionnaire_agent.read_answers(answers_path)
		)
	except questionnaire_agent.QuestionnaireError:
		return []


def advance(
	client_dir: Path | str,
	templates_dir: Path | str,
	*,
	agent_model: str | None = None,
	timeout: int = DEFAULT_TIMEOUT,
	run_root: Path | str | None = None,
	converter=None,
) -> dict:
	"""Run the folder's whole workflow once, in order, as far as it will go."""
	client = _resolved(client_dir)
	templates = _resolved(templates_dir)
	model = (
		agent_model
		or os.environ.get("LILY_AGENT_MODEL")
		or ollama_agent.DEFAULT_MODEL
	)
	base = {"client": client, "templates": templates}
	if not client.is_dir():
		return _outcome("failed", "folder", f"Client folder not found: {client}", **base)
	run_dir = _run_directory(run_root)

	# 1. The four stages exist, and an old folder is migrated in place.
	try:
		conflict = migrate_stages(client)
	except OSError as error:
		return _outcome(
			"failed",
			"stages",
			f"The stage folders could not be migrated: {error}",
			run_dir=run_dir,
			**base,
		)
	if conflict:
		return _outcome("needs_review", "stages", conflict, run_dir=run_dir, **base)
	try:
		ensure_stage_dirs(client)
	except OSError as error:
		return _outcome(
			"failed",
			"stages",
			f"The stage folders could not be created: {error}",
			run_dir=run_dir,
			**base,
		)

	# 2. The questionnaire is rebuilt from the attorney's answers, or converted
	# from the old form. Its structured result travels in the outcome.
	answers_path = client / ANSWERS_FILE
	questionnaire_run = run_dir / "questionnaire"
	try:
		if answers_path.is_file():
			questionnaire = questionnaire_agent.rebuild(
				client,
				templates,
				run_root=questionnaire_run,
				converter=converter,
			)
		else:
			questionnaire = questionnaire_agent.convert(
				client,
				templates,
				agent_model=model,
				timeout=timeout,
				run_root=questionnaire_run,
				converter=converter,
			)
	except (questionnaire_agent.QuestionnaireError, OSError) as error:
		return _outcome(
			"failed",
			"questionnaire",
			f"The questionnaire workflow failed: {error}",
			run_dir=run_dir,
			**base,
		)
	if not questionnaire.get("ok"):
		status = "needs_review" if questionnaire.get("status") == "needs_review" else "failed"
		return _outcome(
			status,
			"questionnaire",
			str(questionnaire.get("message") or "The questionnaire did not validate."),
			questionnaire=questionnaire,
			run_dir=run_dir,
			**base,
		)
	reviews = _pending_reviews(client)
	if reviews:
		return _outcome(
			"needs_review",
			"questionnaire-review",
			(
				f"The questionnaire answers still have {len(reviews)} unresolved review "
				f"item{'s' if len(reviews) != 1 else ''}: " + "; ".join(reviews)
			),
			questionnaire=questionnaire,
			run_dir=run_dir,
			**base,
		)

	# 3. The engagement stage is read, or an unchanged reading is preserved.
	try:
		engagement = engagement_agent.run_engagement_agent(client, model, timeout)
	except (ValueError, OSError) as error:
		return _outcome(
			"needs_review",
			"engagement",
			str(error),
			questionnaire=questionnaire,
			run_dir=run_dir,
			**base,
		)
	if not engagement.get("ready"):
		reasons = _engagement_reasons(engagement)
		message = "Drafting is held at the file gate: the engagement record is not ready."
		if reasons:
			message += " " + " ".join(reasons)
		return _outcome(
			"needs_review",
			"engagement",
			message,
			questionnaire=questionnaire,
			engagement=engagement,
			run_dir=run_dir,
			**base,
		)
	signing_date = str(engagement.get("signing_date") or "")

	# 4. The same readiness conditions are re-checked now that the record has
	# been written, then the questionnaire supplies the document list.
	gate = []
	problem = questionnaire_agent.validation_receipt_problem(client)
	if problem:
		gate.append(problem)
	reviews = _pending_reviews(client)
	if reviews:
		gate.append(
			f"Questionnaire answers still have {len(reviews)} unresolved review item"
			f"{'s' if len(reviews) != 1 else ''}: " + "; ".join(reviews)
		)
	if gate:
		return _outcome(
			"needs_review",
			"readiness",
			"Drafting is held at the file gate.\n" + "\n".join(gate),
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			run_dir=run_dir,
			**base,
		)
	record_problem = io.StringIO()
	try:
		with contextlib.redirect_stderr(record_problem):
			record_path = import_questionnaire_record(client, run_dir / "record")
	except SystemExit as error:
		detail = _error_detail(record_problem.getvalue()) or f"exit {error.code}"
		return _outcome(
			"failed",
			"record",
			f"The questionnaire record could not be imported: {detail}",
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			run_dir=run_dir,
			**base,
		)
	except OSError as error:
		return _outcome(
			"failed",
			"record",
			f"The questionnaire record could not be imported: {error}",
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			run_dir=run_dir,
			**base,
		)
	try:
		record = json.loads(record_path.read_text(encoding="utf-8-sig"))
	except (OSError, json.JSONDecodeError) as error:
		return _outcome(
			"failed",
			"record",
			f"The imported questionnaire record is not readable: {error}",
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			run_dir=run_dir,
			**base,
		)
	requirements = record.get("required_documents") if isinstance(record, dict) else None
	if not isinstance(requirements, list):
		requirements = []

	# 5. Every ready document without a filed review copy is drafted in turn.
	rows = draft_requirements(
		client, templates, requirements, signing_date, model, timeout, run_dir
	)
	notes = write_review_notes(client, signing_date, rows)
	drafted = [row for row in rows if row["status"] == "drafted"]
	failed = [row for row in rows if row["status"] == "failed"]
	filed = [row for row in rows if row["status"] == "filed"]
	blocked = [row for row in rows if row["status"] == "not_ready"]
	if failed:
		return _outcome(
			"failed",
			"drafting",
			(
				f"Drafted {len(drafted)} document(s); {len(failed)} failed: "
				+ "; ".join(f"{row['filename']} ({row['message']})" for row in failed)
			),
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			documents=rows,
			review_notes=notes,
			record=record_path,
			run_dir=run_dir,
			**base,
		)
	if drafted:
		return _outcome(
			"drafted",
			"drafting",
			(
				f"Drafted {len(drafted)} document(s)"
				+ (f"; {len(filed)} already filed" if filed else "")
				+ "."
			),
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			documents=rows,
			review_notes=notes,
			record=record_path,
			run_dir=run_dir,
			**base,
		)
	if blocked:
		return _outcome(
			"needs_review",
			"drafting",
			(
				f"{len(blocked)} document(s) in the record are not ready to draft: "
				+ "; ".join(f"{row['filename']} ({row['message']})" for row in blocked)
			),
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			documents=rows,
			review_notes=notes,
			record=record_path,
			run_dir=run_dir,
			**base,
		)
	return _outcome(
		"complete",
		"complete",
		(
			"Every document the questionnaire calls for already has a review copy in "
			f"{DRAFTS_DIR}."
			if filed
			else "The questionnaire calls for no documents to draft."
		),
		questionnaire=questionnaire,
		engagement=engagement,
		signing_date=signing_date,
		documents=rows,
		review_notes=notes,
		record=record_path,
		run_dir=run_dir,
		**base,
	)
