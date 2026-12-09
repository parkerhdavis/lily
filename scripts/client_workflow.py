#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Advance a client folder as far as its own files allow, without the app.

``advance`` is the file-first preparation the desktop actions perform: it puts
the folder in its lifecycle shape, validates the attorney's questionnaire
answers, reads the engagement stage, and plans the documents the record calls
for. It never drafts. ``draft`` repeats that preparation and then, only after a
fresh Dropbox and readiness check, drafts each ready document that is not
already filed under its stage.

The preparation stage drafts only the unsigned engagement letter, into
``1 - Preparation``. Every other document is a draft in ``3 - Drafts``.
Pass ``stage="preparation"`` to stop before the engagement stage, because the
letter is prepared before the clients sign it.

Every step reads and writes files in the client folder, so running either
command twice is safe: a rebuild never rewrites the answers, an unchanged
engagement reading skips the model, and a draft already in its stage is
never drafted again. A folder inside the firm's Dropbox is changed only while
``dropbox filestatus`` reports it ``up to date``; see ``dropbox_sync``.

The result is one structured object whose ``status`` is ``drafted``,
``ready_to_draft``, ``complete``, ``needs_review``, or ``failed``, so a
headless caller can branch on the outcome instead of parsing prose.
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
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import client_lifecycle
import client_names
import dropbox_sync
import engagement_agent
import lily_settings
import ollama_agent
import questionnaire_agent
from lily_cli import import_questionnaire_record

STAGE_DIRS = client_lifecycle.STAGE_DIRS
LEGACY_STAGES = client_lifecycle.LEGACY_STAGES
PREPARATION_DIR = client_lifecycle.PREPARATION_DIR
DRAFTS_DIR = client_lifecycle.DRAFTS_DIR
ANSWERS_FILE = questionnaire_agent.ANSWERS_FILE
DRAFT_SUFFIX = client_names.DRAFT_SUFFIX
REVIEW_NOTES = "Review Notes.md"
PREPARATION_NOTES = "Preparation Notes.md"
SIGNING_DATE_GUIDANCE = "Signing Date.md"
LETTER_DATE_GUIDANCE = "Letter Date.md"
RECORD_FILE = "client-record.lily"
DEFAULT_TIMEOUT = 1800
DRAFT_TIMEOUT_MARGIN = 300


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


def migrate_questionnaire_files(client: Path) -> str | None:
	"""Move the questionnaire working files into the preparation step.

	A folder from before the lifecycle folders kept these at the client root.
	The move is done only while the step folder has no file of that name, so a
	folder holding both is a conflict the attorney settles by hand.
	"""
	folder = client / PREPARATION_DIR
	moves = [
		(path, folder / path.name)
		for path in sorted(client.iterdir())
		if path.is_file()
		and not path.is_symlink()
		and client_lifecycle.is_preparation_file(path.name)
	]
	if not moves:
		return None
	for source, destination in moves:
		if destination.exists():
			return (
				f"Both {source.name} at the client root and in {PREPARATION_DIR} exist in "
				f"{client}. Merge them by hand, then run advance again; Lily does not "
				"guess which copy is current."
			)
	folder.mkdir(parents=True, exist_ok=True)
	for source, destination in moves:
		source.rename(destination)
	return None


# ── Document selection ──────────────────────────────────────────────────────


def draft_filename(filename: str) -> str:
	"""The draft's name, e.g. `Last Will - Jessie Flanagan (draft).docx`."""
	path = Path(filename)
	stem = path.stem or "Document"
	extension = path.suffix or ".docx"
	return f"{client_names.with_status_suffix(stem, DRAFT_SUFFIX)}{extension}"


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


def _planned_row(folder: Path, requirement: dict, stage: str) -> dict | None:
	"""One requirement's plan row, before any drafting."""
	if not isinstance(requirement, dict):
		return None
	template_rel_path = str(requirement.get("template_rel_path") or "").strip()
	if not template_rel_path:
		return None
	filename = proposed_filename(requirement)
	destination = folder / draft_filename(filename)
	ready_copy = folder / (
		client_names.with_status_suffix(Path(filename).stem, client_names.READY_SUFFIX)
		+ ".pdf"
	)
	filed = destination if destination.is_file() else (
		ready_copy if stage == client_lifecycle.PREPARATION_STAGE and ready_copy.is_file() else None
	)
	row = {
		"id": requirement.get("id"),
		"filename": filename,
		"template": template_rel_path,
		"stage": stage,
		"status": "ready",
		"ok": True,
		"skipped": False,
		"review_copy": None,
		"job": None,
		"summary": None,
		"flags": [],
		"message": "",
	}
	if filed is not None:
		row.update(
			status="filed",
			skipped=True,
			review_copy=str(filed),
			message=f"Already filed: {filed}",
		)
	elif requirement.get("draft_ready") is False:
		row.update(
			status="not_ready",
			skipped=True,
			message=str(
				requirement.get("notes")
				or "The record marks this document as not ready to draft."
			),
		)
	else:
		row["message"] = f"Ready to draft: {filename}"
	return row


def plan_requirements(
	client: Path,
	requirements: list,
	stage: str = client_lifecycle.DRAFTS_STAGE,
) -> list[dict]:
	"""The document plan for one stage: filed, ready, and held documents."""
	folder = client_lifecycle.stage_dir(client, stage)
	rows = []
	for requirement in requirements:
		if client_lifecycle.requirement_stage(requirement) != stage:
			continue
		row = _planned_row(folder, requirement, stage)
		if row is not None:
			rows.append(row)
	return rows


def letter_date_guidance(iso: str) -> str:
	"""The guidance file that dates the engagement letter on the day it is sent."""
	if not engagement_agent.is_iso_date(iso):
		return ""
	return (
		"# Letter Date\n\n"
		f"- ISO: {iso}\n"
		f"- Written: {engagement_agent.written_date(iso)}\n\n"
		"Use this date as the date the engagement letter is sent.\n"
	)


def draft_requirements(
	client: Path,
	templates: Path,
	requirements: list,
	signing_date: str,
	model: str,
	timeout: int,
	run_root: Path,
	stage: str = client_lifecycle.DRAFTS_STAGE,
) -> list[dict]:
	"""Draft each ready requirement that has no filed copy yet, one at a time.

	A preparation document is filed clean, because it is the unsigned letter
	that goes to the client. A review document is filed as the tracked-changes
	copy the attorney reads. A document that fails is recorded and the run
	continues, so one bad template does not hide the documents behind it.
	"""
	folder = client_lifecycle.stage_dir(client, stage)
	folder.mkdir(parents=True, exist_ok=True)
	if stage == client_lifecycle.PREPARATION_STAGE:
		guidance_path = run_root / LETTER_DATE_GUIDANCE
		guidance_path.write_text(
			letter_date_guidance(datetime.now(timezone.utc).date().isoformat()),
			encoding="utf-8",
		)
		bundle_file = "candidate.docx"
	else:
		guidance_path = run_root / SIGNING_DATE_GUIDANCE
		guidance_path.write_text(signing_date_guidance(signing_date), encoding="utf-8")
		bundle_file = "review-copy.docx"
	rows = plan_requirements(client, requirements, stage)
	position = 0
	for row in rows:
		if row["status"] != "ready":
			continue
		template_rel_path = row["template"]
		filename = row["filename"]
		destination = folder / draft_filename(filename)
		base = templates / template_rel_path
		if not base.is_file():
			row.update(status="failed", ok=False, skipped=False, message=f"Template not found: {base}")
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
			continue
		filed_copy = job / bundle_file
		if not filed_copy.is_file():
			row.update(
				status="failed",
				ok=False,
				skipped=False,
				message=f"The drafting workflow produced no {bundle_file}: {filed_copy}",
			)
			continue
		try:
			shutil.copyfile(filed_copy, destination)
		except OSError as error:
			row.update(
				status="failed",
				ok=False,
				skipped=False,
				message=f"The drafted document could not be filed: {error}",
			)
			continue
		row.update(
			status="drafted",
			ok=True,
			skipped=False,
			review_copy=str(destination),
			message=str(destination),
		)
	return rows


# ── Review notes ────────────────────────────────────────────────────────────


def _flag_counts(flags: list[dict]) -> list[int]:
	counts = [0, 0, 0, 0]
	for flag in flags:
		severity = str(flag.get("severity") or "info")
		slot = {"error": 0, "gap": 1, "warning": 2}.get(severity, 3)
		counts[slot] += 1
	return counts


def write_review_notes(
	client: Path,
	signing_date: str,
	rows: list[dict],
	stage: str = client_lifecycle.DRAFTS_STAGE,
) -> Path | None:
	"""Write the run's own notes, covering every document it actually touched."""
	run_rows = [row for row in rows if row["status"] in {"drafted", "failed"}]
	if not run_rows:
		return None
	drafted = sum(1 for row in run_rows if row["status"] == "drafted")
	failed = sum(1 for row in run_rows if row["status"] == "failed")
	written = engagement_agent.written_date(signing_date) if signing_date else ""
	preparation = stage == client_lifecycle.PREPARATION_STAGE
	if preparation:
		date_line = (
			f"- Letter date: {written} ({signing_date})"
			if signing_date and written != signing_date
			else f"- Letter date: {signing_date or 'Not recorded'}"
		)
	else:
		date_line = (
			f"- Signing date: {written} ({signing_date})"
			if signing_date and written != signing_date
			else f"- Signing date: {signing_date or 'Not recorded'}"
		)
	lines = [
		"# Preparation Notes" if preparation else "# Review Notes",
		"",
		f"- Client folder: {client}",
		date_line,
		f"- This run: {drafted} drafted, {failed} failed",
		"",
	]
	for row in run_rows:
		lines.append(f"## {row['filename']}")
		lines.append("")
		lines.append(f"- Status: {'Drafted' if row['status'] == 'drafted' else 'Failed'}")
		if row["review_copy"]:
			lines.append(
				("- Filed: " if preparation else "- Review copy: ") + row["review_copy"]
			)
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
	path = client_lifecycle.stage_dir(client, stage) / (
		PREPARATION_NOTES if preparation else REVIEW_NOTES
	)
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
		"ok": status in {"drafted", "ready_to_draft", "complete"},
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
	answers_path = client / PREPARATION_DIR / ANSWERS_FILE
	if not answers_path.is_file():
		return []
	try:
		return questionnaire_agent.pending_review_lines(
			questionnaire_agent.read_answers(answers_path)
		)
	except questionnaire_agent.QuestionnaireError:
		return []


def _planned_outcome(
	client: Path,
	templates: Path,
	rows: list[dict],
	questionnaire: dict,
	engagement: dict | None,
	signing_date: str,
	record_path: Path,
	run_dir: Path,
	base: dict,
	stage: str = client_lifecycle.DRAFTS_STAGE,
) -> dict:
	"""Report a prepared folder without drafting anything."""
	ready = [row for row in rows if row["status"] == "ready"]
	filed = [row for row in rows if row["status"] == "filed"]
	blocked = [row for row in rows if row["status"] == "not_ready"]
	if ready:
		message = f"{len(ready)} document(s) are ready to draft"
		if filed:
			message += f"; {len(filed)} already filed"
		flag = "" if stage == client_lifecycle.DRAFTS_STAGE else " --stage preparation"
		message += (
			f'. Run `scripts/lily client draft --client-dir "{client}" '
			f'--templates-dir "{templates}"{flag}` to draft them.'
		)
		return _outcome(
			"ready_to_draft",
			"ready",
			message,
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			documents=rows,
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
			record=record_path,
			run_dir=run_dir,
			**base,
		)
	if stage == client_lifecycle.PREPARATION_STAGE:
		message = (
			f"The engagement letter is already filed in {client_lifecycle.PREPARATION_DIR}."
			if filed
			else "The questionnaire calls for no engagement letter."
		)
	else:
		message = (
			"Every document the questionnaire calls for already has a draft in "
			f"{DRAFTS_DIR}."
			if filed
			else "The questionnaire calls for no documents to draft."
		)
	return _outcome(
		"complete",
		"complete",
		message,
		questionnaire=questionnaire,
		engagement=engagement,
		signing_date=signing_date,
		documents=rows,
		record=record_path,
		run_dir=run_dir,
		**base,
	)


def _import_record(
	client: Path,
	run_dir: Path,
	questionnaire: dict,
	engagement: dict | None,
	signing_date: str,
	base: dict,
) -> tuple[dict | None, Path | None, list]:
	"""Import the questionnaire record, or describe why it could not be read."""
	record_problem = io.StringIO()
	try:
		with contextlib.redirect_stderr(record_problem):
			record_path = import_questionnaire_record(client, run_dir / "record")
	except SystemExit as error:
		detail = _error_detail(record_problem.getvalue()) or f"exit {error.code}"
		return (
			_outcome(
				"failed",
				"record",
				f"The questionnaire record could not be imported: {detail}",
				questionnaire=questionnaire,
				engagement=engagement,
				signing_date=signing_date,
				run_dir=run_dir,
				**base,
			),
			None,
			[],
		)
	except OSError as error:
		return (
			_outcome(
				"failed",
				"record",
				f"The questionnaire record could not be imported: {error}",
				questionnaire=questionnaire,
				engagement=engagement,
				signing_date=signing_date,
				run_dir=run_dir,
				**base,
			),
			None,
			[],
		)
	try:
		record = json.loads(record_path.read_text(encoding="utf-8-sig"))
	except (OSError, json.JSONDecodeError) as error:
		return (
			_outcome(
				"failed",
				"record",
				f"The imported questionnaire record is not readable: {error}",
				questionnaire=questionnaire,
				engagement=engagement,
				signing_date=signing_date,
				run_dir=run_dir,
				**base,
			),
			None,
			[],
		)
	requirements = record.get("required_documents") if isinstance(record, dict) else None
	if not isinstance(requirements, list):
		requirements = []
	return None, record_path, requirements


def _draft_stage(
	client: Path,
	templates: Path,
	requirements: list,
	questionnaire: dict,
	engagement: dict | None,
	signing_date: str,
	record_path: Path,
	run_dir: Path,
	base: dict,
	model: str,
	timeout: int,
	sync_root: Path | str | None,
	sync_cli: str | None,
	stage: str,
) -> dict:
	"""Re-check Dropbox, draft one stage's documents, and report the run."""
	sync = dropbox_sync.check(client, root=sync_root, cli=sync_cli)
	rows = plan_requirements(client, requirements, stage)
	if not sync["ready"]:
		return _outcome(
			"needs_review",
			"sync",
			sync["message"],
			questionnaire=questionnaire,
			engagement=engagement,
			signing_date=signing_date,
			documents=rows,
			record=record_path,
			run_dir=run_dir,
			**base,
		)
	rows = draft_requirements(
		client,
		templates,
		requirements,
		signing_date,
		model,
		timeout,
		run_dir,
		stage=stage,
	)
	note_date = (
		datetime.now(timezone.utc).date().isoformat()
		if stage == client_lifecycle.PREPARATION_STAGE
		else signing_date
	)
	notes = write_review_notes(client, note_date, rows, stage=stage)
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
	if stage == client_lifecycle.PREPARATION_STAGE:
		message = (
			f"The engagement letter is already filed in {client_lifecycle.PREPARATION_DIR}."
			if filed
			else "The questionnaire calls for no engagement letter."
		)
	else:
		message = (
			"Every document the questionnaire calls for already has a draft in "
			f"{DRAFTS_DIR}."
			if filed
			else "The questionnaire calls for no documents to draft."
		)
	return _outcome(
		"complete",
		"complete",
		message,
		questionnaire=questionnaire,
		engagement=engagement,
		signing_date=signing_date,
		documents=rows,
		review_notes=notes,
		record=record_path,
		run_dir=run_dir,
		**base,
	)


def _advance(
	client_dir: Path | str,
	templates_dir: Path | str,
	*,
	start_drafting: bool,
	agent_model: str | None = None,
	timeout: int = DEFAULT_TIMEOUT,
	run_root: Path | str | None = None,
	converter=None,
	sync_root: Path | str | None = None,
	sync_cli: str | None = None,
	stage: str = client_lifecycle.DRAFTS_STAGE,
) -> dict:
	"""Prepare the folder, then draft only when the caller asked for it.

	The Dropbox check comes before anything writes into the folder, including
	the stage folders. When drafting, it is made again after preparation, so a
	long questionnaire or engagement reading cannot release a folder Dropbox
	has since fallen behind on.
	"""
	client = _resolved(client_dir)
	templates = _resolved(templates_dir)
	model = (
		agent_model
		or os.environ.get("LILY_AGENT_MODEL")
		or lily_settings.configured_agent_model()
		or ollama_agent.DEFAULT_MODEL
	)
	base = {"client": client, "templates": templates}
	if stage not in client_lifecycle.DOCUMENT_STAGES:
		return _outcome(
			"failed",
			"stage",
			f"Unknown document stage: {stage}. Use preparation or drafts.",
			**base,
		)
	if not client.is_dir():
		return _outcome("failed", "folder", f"Client folder not found: {client}", **base)
	sync = dropbox_sync.check(client, root=sync_root, cli=sync_cli)
	if not sync["ready"]:
		return _outcome("needs_review", "sync", sync["message"], **base)
	run_dir = _run_directory(run_root)

	# 1. Every lifecycle folder exists, and an old folder is migrated in place.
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
		conflict = migrate_questionnaire_files(client)
	except OSError as error:
		return _outcome(
			"failed",
			"stages",
			f"The stage folders could not be created: {error}",
			run_dir=run_dir,
			**base,
		)
	if conflict:
		return _outcome("needs_review", "stages", conflict, run_dir=run_dir, **base)

	# 2. The questionnaire is rebuilt from the attorney's answers, or converted
	# from the old form. Its structured result travels in the outcome.
	answers_path = client / PREPARATION_DIR / ANSWERS_FILE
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
			current = client_lifecycle.current_questionnaire(client)
			if current.path is not None:
				# The current form is already the intake the drafting run reads.
				# Converting it again would only write a second copy of itself.
				questionnaire = {
					"status": "current",
					"ok": True,
					"message": f"The current questionnaire is {current.path.name}.",
					"questionnaire": str(current.path),
					"kind": "current",
					"answers": None,
					"report": None,
					"page_count": 0,
					"review": [],
					"mismatches": [],
					"run_dir": None,
				}
			elif current.candidates:
				questionnaire = {
					"status": "needs_review",
					"ok": False,
					"message": current.problem
					or "More than one current questionnaire is in Preparation.",
					"questionnaire": None,
					"kind": None,
					"answers": None,
					"report": None,
					"page_count": 0,
					"review": [],
					"mismatches": [],
					"run_dir": None,
				}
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

	# 3. The preparation stage ends here. The engagement letter is drafted
	# before the clients sign it, so no engagement record can gate it.
	if stage == client_lifecycle.PREPARATION_STAGE:
		error, record_path, requirements = _import_record(
			client, run_dir, questionnaire, None, "", base
		)
		if error:
			return error
		if not start_drafting:
			return _planned_outcome(
				client,
				templates,
				plan_requirements(client, requirements, client_lifecycle.PREPARATION_STAGE),
				questionnaire,
				None,
				"",
				record_path,
				run_dir,
				base,
				stage=client_lifecycle.PREPARATION_STAGE,
			)
		return _draft_stage(
			client,
			templates,
			requirements,
			questionnaire,
			None,
			"",
			record_path,
			run_dir,
			base,
			model,
			timeout,
			sync_root,
			sync_cli,
			client_lifecycle.PREPARATION_STAGE,
		)

	# 4. The engagement stage is read, or an unchanged reading is preserved.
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

	# 5. The same readiness conditions are re-checked now that the record has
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
	error, record_path, requirements = _import_record(
		client, run_dir, questionnaire, engagement, signing_date, base
	)
	if error:
		return error

	# 6. Preparation is complete. `advance` reports what is waiting; `draft`
	# re-checks Dropbox and drafts the ready documents.
	if not start_drafting:
		return _planned_outcome(
			client,
			templates,
			plan_requirements(client, requirements, client_lifecycle.DRAFTS_STAGE),
			questionnaire,
			engagement,
			signing_date,
			record_path,
			run_dir,
			base,
		)
	return _draft_stage(
		client,
		templates,
		requirements,
		questionnaire,
		engagement,
		signing_date,
		record_path,
		run_dir,
		base,
		model,
		timeout,
		sync_root,
		sync_cli,
		client_lifecycle.DRAFTS_STAGE,
	)


def advance(
	client_dir: Path | str,
	templates_dir: Path | str,
	*,
	agent_model: str | None = None,
	timeout: int = DEFAULT_TIMEOUT,
	run_root: Path | str | None = None,
	converter=None,
	sync_root: Path | str | None = None,
	sync_cli: str | None = None,
	stage: str = client_lifecycle.DRAFTS_STAGE,
) -> dict:
	"""Prepare the folder and plan its documents without ever drafting."""
	return _advance(
		client_dir,
		templates_dir,
		start_drafting=False,
		agent_model=agent_model,
		timeout=timeout,
		run_root=run_root,
		converter=converter,
		sync_root=sync_root,
		sync_cli=sync_cli,
		stage=stage,
	)


def draft(
	client_dir: Path | str,
	templates_dir: Path | str,
	*,
	agent_model: str | None = None,
	timeout: int = DEFAULT_TIMEOUT,
	run_root: Path | str | None = None,
	converter=None,
	sync_root: Path | str | None = None,
	sync_cli: str | None = None,
	stage: str = client_lifecycle.DRAFTS_STAGE,
) -> dict:
	"""Prepare the folder, re-check Dropbox, then draft ready documents."""
	return _advance(
		client_dir,
		templates_dir,
		start_drafting=True,
		agent_model=agent_model,
		timeout=timeout,
		run_root=run_root,
		converter=converter,
		sync_root=sync_root,
		sync_cli=sync_cli,
		stage=stage,
	)
