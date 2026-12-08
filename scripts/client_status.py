#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Report every client folder's readiness without changing any of them.

``client status`` is the read-only overview behind a client list: it walks a
library root, recognizes the firm's open and closed archive shapes, and reports
what each client folder still needs before drafting. It never writes into a
client folder, never renames a stage folder, never reads a ``.lily`` file, and
never runs the questionnaire or engagement agents. The one expensive step is
planning the documents a completed questionnaire calls for, which imports
``Questionnaire.pdf`` through ``lily-render`` into a scratch folder under the
repository's ``.tmp/`` and compares the plan with the stage folders.

Every matter carries a ``next_step`` — one word the desktop can branch on —
with a short ``message`` naming the reason. The scan is bounded: at most two
levels below the given root, never into a matter, never through a symlink, and
the closed archive is walked only through its single-letter buckets. Dropbox
state is checked for every folder inside the Dropbox root in one
``dropbox filestatus`` call, and ``--no-sync`` skips the check entirely.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

import client_lifecycle
import client_names
import dropbox_sync
import engagement_agent
import questionnaire_agent
from client_workflow import LEGACY_STAGES, STAGE_DIRS, plan_requirements
from lily_cli import import_questionnaire_record

OPEN_DIRECTORY = "Estate Planning Open"
CLOSED_DIRECTORY = "Estate Planning Closed"
CANONICAL_STAGES = STAGE_DIRS
STAGE_NAMES = frozenset(STAGE_DIRS) | frozenset(
	legacy for legacy, _ in LEGACY_STAGES
)
# The new folder holds signed PDFs; the older folders may still hold the
# signed DOCX files that predate the PDF-only convention.
SIGNED_DIRECTORIES = (
	client_lifecycle.SIGNED_DIR,
	"4 - Signings",
	"3 - Signed",
	"2 - Executed Docs",
)
SIGNED_SUFFIXES = {".pdf", ".docx"}
SIGNED_NOTES = re.compile(r"notes|guidance", re.IGNORECASE)
ROOT_FILES = client_lifecycle.QUESTIONNAIRE_FILES
PREPARATION_DIRECTORY = client_lifecycle.PREPARATION_DIR
ENGAGEMENT_DIRECTORY = engagement_agent.ENGAGEMENT_DIRECTORY
ENGAGEMENT_FILE = engagement_agent.ENGAGEMENT_JSON
DRAFTS_DIRECTORY = client_lifecycle.DRAFTS_DIR
FINALS_DIRECTORY = client_lifecycle.FINALS_DIR
MAX_DEPTH = 2
DETAIL_LIMIT = 400
PERSON_NAME = re.compile(r"^[A-Za-z][A-Za-z .'\-]*,\s*\S")


def _resolved(path: str | Path) -> Path:
	return Path(path).expanduser().resolve()


def default_run_root() -> Path:
	"""Where a scan keeps the imported records it never writes back."""
	override = os.environ.get("LILY_CLIENT_STATUS_WORK_DIR", "").strip()
	if override:
		return Path(override).expanduser()
	return REPO_ROOT / ".tmp" / "client-status"


def _run_directory(run_root: Path | str | None) -> Path:
	root = Path(run_root).expanduser().resolve() if run_root is not None else default_run_root()
	run_dir = root / uuid.uuid4().hex
	run_dir.mkdir(parents=True, exist_ok=True)
	return run_dir


def _shorten(text: str, limit: int = DETAIL_LIMIT) -> str:
	cleaned = " ".join((text or "").split())
	if len(cleaned) > limit:
		return cleaned[:limit] + "..."
	return cleaned


# ── The bounded walk ────────────────────────────────────────────────────────


def _entries(folder: Path) -> dict[str, str]:
	"""Each child's name and kind: ``directory``, ``file``, or ``link``.

	A link is recorded but never followed, so a symlinked folder is never
	walked and a symlinked file is never read as a stage marker.
	"""
	kinds: dict[str, str] = {}
	try:
		with os.scandir(folder) as entries:
			for entry in entries:
				if entry.is_symlink():
					kinds[entry.name] = "link"
				elif entry.is_dir():
					kinds[entry.name] = "directory"
				elif entry.is_file():
					kinds[entry.name] = "file"
	except OSError:
		return {}
	return kinds


def _skip_name(name: str) -> bool:
	"""A folder the scan never enters: a dotfolder or the inbox."""
	return name.startswith(".") or name.lower().startswith("_inbox")


def _is_letter_bucket(name: str) -> bool:
	return len(name) == 1 and name.isalpha()


def _person_name(name: str) -> bool:
	"""Whether a folder name reads as ``Last, First...`` rather than a bucket."""
	return bool(PERSON_NAME.match(name))


class _Scan:
	"""The bounded walk's counters and the client folders it found."""

	def __init__(self, run_root: Path | str | None = None) -> None:
		self.run_root = run_root
		self.matters: list[dict] = []
		self.scanned_directories = 0
		self.skipped_non_matters = 0

	def library(self, root: Path) -> None:
		"""Walk a library root: its archive folders, buckets, and matters.

		The archive folder itself may be the root the caller named, in which
		case its own children are the matters or the letter buckets.
		"""
		if root.name == OPEN_DIRECTORY:
			self._walk_open(root)
			return
		if root.name == CLOSED_DIRECTORY:
			self._walk_closed(root)
			return
		self.scanned_directories += 1
		for child in self._children(root):
			self._classify(child, depth=1)

	def _children(self, folder: Path) -> list[Path]:
		"""The real child folders, skipping and counting the ones never entered."""
		children = []
		for name, kind in sorted(_entries(folder).items()):
			path = folder / name
			if kind == "link":
				if path.is_dir():
					self.skipped_non_matters += 1
				continue
			if kind != "directory":
				continue
			if _skip_name(name):
				self.skipped_non_matters += 1
				continue
			children.append(path)
		return children

	def _classify(self, folder: Path, depth: int) -> None:
		"""Sort one folder at ``depth`` into a matter, a bucket, or neither.

		``depth`` counts the folders the walk has descended into: the root's
		children are one, a bucket's children are two, and a non-matter folder
		at the limit is never entered. A matter is always the last thing
		entered, and the archive folders are read by their own shape.
		"""
		if folder.name == OPEN_DIRECTORY:
			if depth <= MAX_DEPTH:
				self._walk_open(folder)
			else:
				self.skipped_non_matters += 1
			return
		if folder.name == CLOSED_DIRECTORY:
			if depth < MAX_DEPTH:
				self._walk_closed(folder)
			else:
				self.skipped_non_matters += 1
			return
		if self._looks_like_matter(folder):
			self._inspect(folder)
			return
		if depth < MAX_DEPTH:
			self._walk_bucket(folder, depth)
			return
		self.skipped_non_matters += 1

	def _walk_open(self, folder: Path) -> None:
		"""Every direct child of the open archive is a client folder."""
		self.scanned_directories += 1
		for child in self._children(folder):
			self._inspect(child)

	def _walk_closed(self, folder: Path) -> None:
		"""Only the single-letter buckets are walked; the rest is left alone."""
		self.scanned_directories += 1
		for child in self._children(folder):
			if _is_letter_bucket(child.name):
				self._walk_matter_bucket(child)
			else:
				self.skipped_non_matters += 1

	def _walk_matter_bucket(self, folder: Path) -> None:
		"""Every child of a closed archive's letter bucket is a client folder."""
		self.scanned_directories += 1
		for child in self._children(folder):
			self._inspect(child)

	def _walk_bucket(self, folder: Path, depth: int) -> None:
		"""A folder of folders; its children are the last level inspected."""
		self.scanned_directories += 1
		for child in self._children(folder):
			self._classify(child, depth + 1)

	def _looks_like_matter(self, folder: Path) -> bool:
		"""Whether a folder carries a client folder's markers, by name alone."""
		kinds = _entries(folder)
		if any(kind == "directory" and name in STAGE_NAMES for name, kind in kinds.items()):
			return True
		if any(
			kind == "file" and client_lifecycle.is_preparation_file(name)
			for name, kind in kinds.items()
		):
			return True
		if any(name.lower().endswith(".lily") for name in kinds):
			return True
		return _person_name(folder.name)

	def _inspect(self, folder: Path) -> None:
		"""One client folder's readiness, read without changing the folder."""
		self.scanned_directories += 1
		self.matters.append(inspect_matter(folder, self.run_root))


def inspect_matter(folder: Path, run_root: Path | str | None = None) -> dict:
	"""One client folder's readiness, read without changing the folder."""
	kinds = _entries(folder)
	questionnaire = _questionnaire(folder)
	documents = _documents(folder, questionnaire["present"], run_root)
	matter = {
		"path": str(folder),
		"name": folder.name,
		"organization": _organization(kinds),
		"sync": {},
		"questionnaire": _intake_state(questionnaire, documents),
		"engagement_letter": _engagement_letter(folder),
		"engagement": _engagement(folder),
		"documents": documents,
		"signed_count": _signed_count(folder),
		"finals_count": _finals_count(folder),
		"drafts_present": _drafts_present(folder),
		"naming": _naming(folder),
		"lifecycle": [],
		"next_step": "",
		"message": "",
	}
	directories = {
		name for name, kind in kinds.items() if kind == "directory"
	}
	matter["lifecycle"] = _lifecycle(matter, directories)
	return matter


# ── What each folder holds ──────────────────────────────────────────────────


def _organization(kinds: dict[str, str]) -> str:
	"""``canonical``, ``legacy``, or ``conflict`` when both spellings exist."""
	directories = {name for name, kind in kinds.items() if kind == "directory"}
	for legacy, canonical in LEGACY_STAGES:
		if legacy in directories and canonical in directories:
			return "conflict"
	root_questionnaire = any(
		kind == "file" and client_lifecycle.is_preparation_file(name)
		for name, kind in kinds.items()
	)
	if PREPARATION_DIRECTORY in directories and root_questionnaire:
		return "conflict"
	if root_questionnaire:
		return "legacy"
	if any(name in directories for name in CANONICAL_STAGES):
		return "canonical"
	return "legacy"


def _questionnaire(client: Path) -> dict:
	"""The intake state, read without writing a receipt or an answer."""
	folder = client / PREPARATION_DIRECTORY
	answers = folder / questionnaire_agent.ANSWERS_FILE
	current = client_lifecycle.current_questionnaire(client)
	pdf = current.path
	if pdf is None:
		ambiguous = len(current.candidates) > 1
		return {
			"state": "unvalidated" if ambiguous else "missing",
			"present": ambiguous,
			"filename": None,
			"review_count": 0,
			"problem": _shorten(
				current.problem
				or f"No questionnaire in {PREPARATION_DIRECTORY}."
			),
		}
	problem = questionnaire_agent.validation_receipt_problem(client)
	if problem:
		return {
			"state": "unvalidated",
			"present": True,
			"filename": pdf.name,
			"review_count": 0,
			"problem": _shorten(problem),
		}
	if not answers.is_file():
		# A PDF with neither answers nor a receipt is a legacy questionnaire:
		# the engagement alone releases drafting, exactly as advance treats it.
		return {
			"state": "ready",
			"present": True,
			"filename": pdf.name,
			"review_count": 0,
			"problem": None,
		}
	try:
		lines = questionnaire_agent.pending_review_lines(
			questionnaire_agent.read_answers(answers)
		)
	except questionnaire_agent.QuestionnaireError as error:
		return {
			"state": "unvalidated",
			"present": True,
			"filename": pdf.name,
			"review_count": 0,
			"problem": _shorten(str(error)),
		}
	if lines:
		return {
			"state": "review",
			"present": True,
			"filename": pdf.name,
			"review_count": len(lines),
			"problem": _shorten("; ".join(lines)),
		}
	return {
		"state": "ready",
		"present": True,
		"filename": pdf.name,
		"review_count": 0,
		"problem": None,
	}


def _engagement_letter(client: Path) -> dict:
	"""The unsigned letter the preparation step sends, if one is filed.

	The letter is not generated here and its exact filename is the attorney's;
	a DOCX or PDF whose name names the engagement letter or agreement is enough
	to prove the preparation step has material behind it. When the draft and
	the ready PDF both exist, the ready PDF is the one reported.
	"""
	folder = client / PREPARATION_DIRECTORY
	if folder.is_symlink() or not folder.is_dir():
		return {"state": "missing", "filename": None, "status": None}
	candidates = [
		path
		for path in sorted(folder.iterdir())
		if path.is_file()
		and not path.is_symlink()
		and path.suffix.lower() in {".docx", ".pdf"}
		and client_names.is_engagement_letter(path.name)
	]
	if not candidates:
		return {"state": "missing", "filename": None, "status": None}

	def rank(path: Path) -> tuple[int, str]:
		status = client_names.status_suffix(path.stem)
		order = {
			client_names.READY_SUFFIX: 0,
			client_names.DRAFT_SUFFIX: 1,
			client_names.SIGNED_SUFFIX: 2,
		}
		return order.get(status or "", 3), path.name

	best = sorted(candidates, key=rank)[0]
	return {
		"state": "present",
		"filename": best.name,
		"status": client_names.status_suffix(best.stem),
	}


def _issue(kind: str, path: Path, message: str) -> dict:
	return {"kind": kind, "path": str(path), "message": message}


def _naming(client: Path) -> dict:
	"""The file-level shape the lifecycle expects, and what breaks it.

	Structural issues are the ones Organize can fix: a document carrying the
	status of another stage, or a status marker the stage does not name. They
	hold the later steps until Source is organized. Everything else — a legacy
	Word file, a manually added document without the client's name, a nested
	folder — is advisory, because Organize does not rewrite those names.
	"""
	structural: list[dict] = []
	advisory: list[dict] = []
	display = client_names.display_name_from_folder(client.name)
	tokens = [
		token
		for token in re.split(r"[\s,]+", display or "")
		if len(token) >= 3 and token.casefold() != "and"
	]
	documents = {".docx", ".doc", ".pdf"}

	current = client_lifecycle.current_questionnaire(client)
	if len(current.candidates) == 1:
		path = current.candidates[0]
		expected = client_names.questionnaire_filename({}, client)
		if expected != "Questionnaire.pdf" and path.name != expected:
			advisory.append(
				_issue(
					"client-name",
					path,
					f"The current questionnaire is named {expected}.",
				)
			)
	report = client_lifecycle.current_report(client)
	if len(report.candidates) == 1:
		path = report.candidates[0]
		expected = client_names.report_filename({}, client)
		if expected != "Conversion Report.md" and path.name != expected:
			advisory.append(
				_issue(
					"client-name",
					path,
					f"The conversion report is named {expected}.",
				)
			)

	for stage in (
		PREPARATION_DIRECTORY,
		ENGAGEMENT_DIRECTORY,
		DRAFTS_DIRECTORY,
		FINALS_DIRECTORY,
		client_lifecycle.SIGNED_DIR,
	):
		directory = client / stage
		if directory.is_symlink() or not directory.is_dir():
			continue
		for path in sorted(directory.iterdir()):
			if path.is_symlink():
				continue
			if path.is_dir():
				advisory.append(
					_issue(
						"nested",
						path,
						f"Files belong directly in {stage}, not in a subfolder.",
					)
				)
				continue
			if not path.is_file() or path.name.startswith("."):
				continue
			if client_lifecycle.is_preparation_file(path.name):
				continue
			if path.suffix.lower() not in documents:
				continue
			status = client_names.status_suffix(path.stem)
			target = client_lifecycle.target_stage_and_status(stage, path.name)
			if target is not None:
				target_stage, target_status = target
				if target_stage != stage:
					structural.append(
						_issue(
							"misplaced",
							path,
							f"Belongs in {target_stage} with {target_status}.",
						)
					)
				elif status != target_status:
					if status == client_names.LEGACY_REVIEW_SUFFIX:
						structural.append(
							_issue(
								"legacy-review",
								path,
								"The retired review marker is now (draft).",
							)
						)
					else:
						structural.append(
							_issue(
								"status",
								path,
								f"Carries {target_status} because it sits in {stage}.",
							)
						)
			elif stage in {FINALS_DIRECTORY, client_lifecycle.SIGNED_DIR} and path.suffix.lower() != ".pdf":
				advisory.append(
					_issue("wrong-format", path, f"{stage} holds PDFs, not Word files.")
				)
			elif stage == DRAFTS_DIRECTORY and path.suffix.lower() == ".pdf":
				advisory.append(
					_issue(
						"wrong-format",
						path,
						f"The drafts stage holds Word drafts; move this PDF out of {stage}.",
					)
				)
			if tokens and not any(
				token.casefold() in path.stem.casefold() for token in tokens
			):
				advisory.append(
					_issue(
						"client-name",
						path,
						f"The file name does not include the client's name ({display}).",
					)
				)
			if path.suffix.lower() == ".doc":
				advisory.append(
					_issue(
						"legacy-format",
						path,
						"Legacy Word format; Lily finalizes .docx files.",
					)
				)

	state = "review" if structural else ("advisory" if advisory else "ready")
	return {"state": state, "structural": structural, "advisory": advisory}


def _review_reasons(record: dict) -> list[str]:
	reasons = []
	for item in record.get("review") or []:
		if not isinstance(item, dict):
			continue
		note = str(item.get("note") or "").strip()
		if not note:
			continue
		field = str(item.get("field") or "").strip()
		reasons.append(f"{field}: {note}" if field else note)
	return reasons


def _engagement(client: Path) -> dict:
	"""The engagement state, read from the record the agent already wrote."""
	path = client / ENGAGEMENT_DIRECTORY / ENGAGEMENT_FILE
	if not path.is_file():
		return {
			"state": "missing",
			"present": False,
			"signing_date": None,
			"reasons": [],
		}
	try:
		record = engagement_agent.read_record(path)
	except ValueError as error:
		return {
			"state": "unreadable",
			"present": True,
			"signing_date": None,
			"reasons": [_shorten(str(error))],
		}
	signing_date = str(record.get("signing_date") or "")
	if engagement_agent.engagement_ready(record):
		return {
			"state": "ready",
			"present": True,
			"signing_date": signing_date,
			"reasons": [],
		}
	reasons = _review_reasons(record)
	if record.get("signed_engagement") is not True:
		reasons.append("The signed engagement letter is not recorded.")
	if record.get("payment_received") is not True:
		reasons.append("Payment is not recorded.")
	if not engagement_agent.is_iso_date(record.get("signing_date")):
		reasons.append("The signing date is missing or is not a calendar date.")
	if not reasons:
		reasons.append("The engagement record does not release drafting.")
	return {
		"state": "review",
		"present": True,
		"signing_date": signing_date or None,
		"reasons": reasons,
	}


def _cli_error(text: str) -> str:
	"""Read the CLI's own error object, falling back to its raw text."""
	cleaned = (text or "").strip()
	try:
		value = json.loads(cleaned)
	except json.JSONDecodeError:
		return cleaned
	if isinstance(value, dict) and isinstance(value.get("error"), str):
		return value["error"].strip()
	return cleaned


def _intake_error(detail: str) -> dict:
	"""Classify a failed questionnaire import for the dashboard's next step."""
	message = _shorten(detail)
	if "lily-render not found" in detail:
		return {"kind": "missing_renderer", "message": message}
	if "printed no client record" in detail or "printed an unusable client record" in detail:
		return {"kind": "record", "message": message}
	return {"kind": "unreadable_intake", "message": message}


def _documents(client: Path, present: bool, run_root: Path | str | None) -> dict:
	"""The document plan's counts, derived only when the questionnaire exists.

	The import runs into a scratch folder under the repository, never into the
	client folder, and any failure is this matter's error rather than the whole
	report's.
	"""
	empty = {"required": 0, "ready": 0, "filed": 0, "blocked": 0, "error": None}
	if not present:
		return empty
	try:
		run_dir = _run_directory(run_root)
	except OSError as error:
		return {
			**empty,
			"error": {
				"kind": "record",
				"message": f"The document plan could not be staged: {error}",
			},
		}
	problem = io.StringIO()
	try:
		with contextlib.redirect_stderr(problem):
			record_path = import_questionnaire_record(client, run_dir / "record")
		record = json.loads(Path(record_path).read_text(encoding="utf-8-sig"))
	except SystemExit as error:
		detail = _cli_error(problem.getvalue()) or f"lily-render exited {error.code}"
		return {**empty, "error": _intake_error(detail)}
	except (OSError, ValueError) as error:
		return {
			**empty,
			"error": {
				"kind": "record",
				"message": f"The questionnaire record could not be read: {error}",
			},
		}
	finally:
		shutil.rmtree(run_dir, ignore_errors=True)
	requirements = record.get("required_documents") if isinstance(record, dict) else None
	rows = plan_requirements(
		client,
		requirements if isinstance(requirements, list) else [],
		stage=client_lifecycle.DRAFTS_STAGE,
	)
	return {
		"required": len(rows),
		"ready": sum(1 for row in rows if row["status"] == "ready"),
		"filed": sum(1 for row in rows if row["status"] == "filed"),
		"blocked": sum(1 for row in rows if row["status"] == "not_ready"),
		"error": None,
	}


def _intake_state(questionnaire: dict, documents: dict) -> dict:
	"""The questionnaire state a failed document import proves.

	An ``unreadable_intake`` is the importer saying the PDF itself cannot be
	read, so the questionnaire is ``unreadable`` and carries the importer's
	message; that keeps the dashboard from showing a green legacy form beside a
	next step that asks for conversion. A missing renderer or an unreadable
	record is the environment's error, not proof about the PDF, and stays in
	``documents.error``.
	"""
	error = documents.get("error")
	if error is None or error.get("kind") != "unreadable_intake":
		return questionnaire
	state = dict(questionnaire)
	state["state"] = "unreadable"
	state["problem"] = error["message"]
	return state


def _visible_documents(folder: Path, suffixes: set[str]) -> list[Path]:
	"""Visible files of the given suffixes, never a note, a link, or a folder."""
	documents = []
	if folder.is_symlink() or not folder.is_dir():
		return documents
	for directory, folders, files in os.walk(folder, followlinks=False):
		folders[:] = sorted(part for part in folders if not part.startswith("."))
		for filename in files:
			if filename.startswith("."):
				continue
			path = Path(directory) / filename
			if path.suffix.lower() not in suffixes:
				continue
			if SIGNED_NOTES.search(path.stem):
				continue
			documents.append(path)
	return documents


def _signed_count(client: Path) -> int:
	"""Visible signed PDFs in the signing stage, plus older signed files.

	The current folder holds the signed PDFs; the legacy signed folders may
	still hold the DOCX files that predate the PDF-only convention.
	"""
	total = 0
	for name in SIGNED_DIRECTORIES:
		suffixes = {".pdf"} if name == client_lifecycle.SIGNED_DIR else SIGNED_SUFFIXES
		total += len(_visible_documents(client / name, suffixes))
	return total


def _finals_count(client: Path) -> int:
	"""The PDFs filed in the finals stage, ready for signature."""
	return len(_visible_documents(client / FINALS_DIRECTORY, {".pdf"}))


def _drafts_present(client: Path) -> int:
	"""The Word drafts the finals step can draw from, including legacy .doc files."""
	return len(_visible_documents(client / DRAFTS_DIRECTORY, {".docx", ".doc"}))


# ── The lifecycle ───────────────────────────────────────────────────────────


def _lifecycle(matter: dict, directories: set[str]) -> list[dict]:
	"""The six lifecycle steps, each in the state its folder's files prove.

	The library, the client screen, and the command line all render this one
	list. A step's ``action`` names the operation that advances it, so the
	folder list and the actions cannot drift apart.
	"""
	states = {
		"source": _source_step(matter["organization"], directories, matter["naming"]),
		"preparation": _preparation_step(
			matter["questionnaire"], matter["engagement_letter"]
		),
		"engagement": _engagement_step(matter["engagement"]),
		"drafts": _drafts_step(matter["documents"]),
		"finals": _finals_step(
			matter["finals_count"], matter["documents"]["required"], matter["drafts_present"]
		),
		"signed": _signed_step(matter["signed_count"], matter["finals_count"]),
	}
	return [
		{
			**step,
			"state": states[step["id"]][0],
			"detail": states[step["id"]][1],
		}
		for step in client_lifecycle.LIFECYCLE
	]


def _source_step(
	organization: str, directories: set[str], naming: dict
) -> tuple[str, str]:
	if organization == "conflict":
		return (
			"review",
			"Old and current folder names both exist; merge them by hand before working the matter.",
		)
	if organization == "legacy":
		return (
			"review",
			"The folder is not in the lifecycle shape yet; organize it to settle the step folders.",
		)
	missing = [name for name in client_lifecycle.STAGE_DIRS if name not in directories]
	if missing:
		return (
			"review",
			f"The folder is missing {', '.join(missing)}; organize it to create every lifecycle step.",
		)
	structural = naming.get("structural") or []
	if structural:
		count = len(structural)
		return (
			"review",
			f"{count} file{'s' if count != 1 else ''} carry a status or a stage Organize needs to settle before the matter can advance.",
		)
	advisory = naming.get("advisory") or []
	if advisory:
		count = len(advisory)
		return (
			"ready",
			f"The lifecycle folders are in place; {count} naming note{'s' if count != 1 else ''} {'are' if count != 1 else 'is'} advisory.",
		)
	return "ready", "The lifecycle folders are in place."


def _preparation_step(questionnaire: dict, engagement_letter: dict) -> tuple[str, str]:
	if questionnaire["state"] == "missing":
		return "missing", questionnaire["problem"]
	if questionnaire["state"] != "ready":
		return "review", questionnaire["problem"] or "The questionnaire needs review."
	if engagement_letter["state"] == "present":
		return (
			"complete",
			"The questionnaire is validated and the unsigned engagement letter is filed.",
		)
	return (
		"ready",
		"The questionnaire is validated; draft or add the unsigned engagement letter.",
	)


def _engagement_step(engagement: dict) -> tuple[str, str]:
	if engagement["state"] == "missing":
		return (
			"missing",
			"No engagement record yet; read the signed letter, payment, and scheduling files.",
		)
	if engagement["state"] == "ready":
		return "ready", "The engagement record releases drafting."
	return "review", " ".join(engagement["reasons"]) or "The engagement record needs review."


def _drafts_step(documents: dict) -> tuple[str, str]:
	error = documents.get("error")
	if error:
		return "review", str(error.get("message") or "The document plan could not be read.")
	if documents["required"] == 0:
		return "waiting", "The questionnaire calls for no documents yet."
	if documents["blocked"] > 0 and documents["ready"] == 0:
		return (
			"review",
			f"{documents['blocked']} document(s) are blocked until the questionnaire record assigns their roles.",
		)
	parts = []
	if documents["ready"]:
		parts.append(f"{documents['ready']} document(s) are ready to draft")
	if documents["filed"]:
		parts.append(
			f"{documents['filed']} of {documents['required']} drafts are filed"
		)
	if not parts:
		parts.append("No document is ready to draft yet")
	if documents["filed"] == documents["required"]:
		return "complete", f"Every document the questionnaire calls for is filed in {DRAFTS_DIRECTORY}."
	return "ready", "; ".join(parts) + "."


def _finals_step(
	finals_count: int, required: int, drafts_present: int
) -> tuple[str, str]:
	if required and finals_count >= required:
		return "complete", f"{finals_count} final PDF(s) are ready for signature."
	if finals_count:
		return (
			"ready",
			f"{finals_count} of {required} final PDFs are filed; finalize the remaining drafts into {FINALS_DIRECTORY}.",
		)
	if drafts_present:
		return (
			"ready",
			f"{drafts_present} draft(s) are in {DRAFTS_DIRECTORY}; finalize the approved ones into {FINALS_DIRECTORY}.",
		)
	if required:
		return "waiting", "No drafts are filed yet; draft the documents first."
	return "waiting", "The questionnaire calls for no documents to finalize."


def _signed_step(signed_count: int, finals_count: int) -> tuple[str, str]:
	if finals_count and signed_count >= finals_count:
		return "complete", f"{signed_count} signed PDF(s) are filed."
	if signed_count and not finals_count:
		return "complete", f"{signed_count} signed PDF(s) are filed."
	if signed_count:
		return (
			"ready",
			f"{signed_count} of {finals_count} signed PDFs are filed; file the remaining signed copies here.",
		)
	if finals_count:
		return (
			"ready",
			f"{finals_count} final PDF(s) are ready; file the signed copies here.",
		)
	return "waiting", "No signed PDFs are filed yet."


# ── Sync, next step, and the report ─────────────────────────────────────────


def _sync_state(reading: dict) -> dict:
	"""The public sync answer: outside the root is not a green badge."""
	if not reading["applies"]:
		return {
			"state": "not_applicable",
			"status": None,
			"message": "This folder is outside the Dropbox root, so Dropbox sync does not apply.",
		}
	if reading["ready"]:
		return {"state": "ready", "status": reading["status"], "message": ""}
	return {
		"state": "not_ready",
		"status": reading["status"],
		"message": reading["message"],
	}


def _add_sync(
	matters: list[dict],
	*,
	enabled: bool,
	root: str | Path | None,
	cli: str | None,
) -> None:
	if not enabled:
		for matter in matters:
			matter["sync"] = {
				"state": "not_checked",
				"status": None,
				"message": "Dropbox sync was not checked; this report ran with --no-sync.",
			}
		return
	readings = dropbox_sync.check_many(
		[Path(matter["path"]) for matter in matters], root=root, cli=cli
	)
	for matter in matters:
		reading = readings.get(matter["path"])
		if reading is None:
			matter["sync"] = {
				"state": "not_checked",
				"status": None,
				"message": "Dropbox sync was not reported for this folder.",
			}
		else:
			matter["sync"] = _sync_state(reading)


def inspect_client(
	client_dir: str | Path,
	*,
	check_sync: bool = True,
	sync_root: str | Path | None = None,
	sync_cli: str | None = None,
	run_root: str | Path | None = None,
) -> dict:
	"""One client folder's lifecycle report, read without changing the folder.

	This is the per-matter half of ``scan_library``, so the client screen and
	the library list render the same state machine.
	"""
	folder = _resolved(client_dir)
	if not folder.is_dir():
		raise ValueError(f"Client folder not found: {folder}")
	matter = inspect_matter(folder, run_root)
	_add_sync([matter], enabled=check_sync, root=sync_root, cli=sync_cli)
	matter["next_step"], matter["message"] = _next_step(matter)
	return matter


def _sentence(reason: str, action: str = "") -> str:
	"""A reason and an action as one readable message, each closed with a period."""
	cleaned = (reason or "").strip()
	if cleaned and not cleaned.endswith((".", "!", "?")):
		cleaned += "."
	return f"{cleaned} {action}".strip()


def _next_step(matter: dict) -> tuple[str, str]:
	"""The one word the client list shows, and the reason under it."""
	if matter["sync"]["state"] == "not_ready":
		status = matter["sync"]["status"]
		if status:
			return (
				"wait_for_sync",
				f'Dropbox reports "{status}" for this folder; wait until it is '
				"up to date before working it.",
			)
		return "wait_for_sync", matter["sync"]["message"]
	if matter["signed_count"] > 0:
		return (
			"signed",
			f"{matter['signed_count']} signed document(s) are filed; verify them "
			"and close the matter when the work is finished.",
		)
	if matter["organization"] == "conflict":
		return (
			"organize",
			"Old and current stage names both exist in this folder; merge them by "
			"hand before working it.",
		)
	if matter["organization"] == "legacy":
		return (
			"organize",
			"This folder is not in the lifecycle layout yet; organize it before "
			"working it.",
		)
	questionnaire = matter["questionnaire"]
	if questionnaire["state"] == "missing":
		return (
			"preparation",
			_sentence(
				questionnaire["problem"],
				"Add the completed form before preparing the engagement letter.",
			),
		)
	if questionnaire["state"] == "unreadable":
		return (
			"preparation",
			_sentence(
				questionnaire["problem"] or "The questionnaire cannot be read",
				"Convert or transcribe the questionnaire before preparing the engagement letter.",
			),
		)
	if questionnaire["state"] == "unvalidated":
		return "preparation_review", questionnaire["problem"] or _sentence(
			"The questionnaire has not been validated"
		)
	if questionnaire["state"] == "review":
		return (
			"preparation_review",
			_sentence(
				questionnaire["problem"]
				or "The questionnaire answers have unresolved review items",
				"Resolve the review items, then rebuild the questionnaire.",
			),
		)
	documents = matter["documents"]
	if documents["error"] is not None:
		if documents["error"]["kind"] == "unreadable_intake":
			return (
				"preparation",
				_sentence(
					documents["error"]["message"],
					"Convert or transcribe the questionnaire before drafting.",
				),
			)
		return "review", documents["error"]["message"]
	engagement = matter["engagement"]
	engagement_letter = matter.get("engagement_letter") or {"state": "missing"}
	if engagement_letter.get("state") != "present" and engagement["state"] == "missing":
		return (
			"prepare",
			_sentence(
				"The questionnaire is ready",
				"Draft or add the unsigned engagement letter in "
				f"{PREPARATION_DIRECTORY}, then file the signed letter and payment "
				f"in {ENGAGEMENT_DIRECTORY}.",
			),
		)
	if engagement["state"] == "missing":
		return (
			"engagement",
			"No engagement record; read the engagement stage once the signed "
			"engagement letter and payment are filed.",
		)
	if engagement["state"] in {"unreadable", "review"}:
		return "engagement_review", " ".join(engagement["reasons"]) or _sentence(
			"The engagement record is not ready"
		)
	if documents["blocked"] > 0 and documents["ready"] == 0:
		return (
			"needs_roles",
			f"{documents['blocked']} document(s) are blocked until the record "
			"assigns the roles they need.",
		)
	if documents["ready"] > 0:
		message = f"{documents['ready']} document(s) are ready to draft"
		if documents["filed"]:
			message += f"; {documents['filed']} already filed"
		return "draft", message + "."
	if documents["filed"] == documents["required"]:
		if not documents["required"]:
			return "drafted", "The questionnaire calls for no documents to draft."
		finals = matter.get("finals_count", 0)
		if finals < documents["required"]:
			return (
				"finalize",
				f"{documents['filed']} of {documents['required']} drafts are "
				f"filed; finalize the approved drafts into {FINALS_DIRECTORY}.",
			)
		return (
			"signing",
			f"{finals} final PDF(s) are ready; file the signed copies in "
			f"{client_lifecycle.SIGNED_DIR}.",
		)
	return "review", "The document plan is incomplete; review the folder by hand."


def scan_library(
	root: str | Path,
	*,
	check_sync: bool = True,
	sync_root: str | Path | None = None,
	sync_cli: str | None = None,
	run_root: str | Path | None = None,
) -> dict:
	"""Report every client folder under ``root`` without changing any of them.

	``check_sync`` is ``False`` for ``--no-sync``: no Dropbox process runs and
	every matter reads ``not_checked``. ``sync_root`` and ``sync_cli`` are the
	Dropbox root and command, for a test stand-in or a different installation.
	``run_root`` is where imported records are staged before they are deleted.
	"""
	root_path = _resolved(root)
	if not root_path.is_dir():
		raise ValueError(f"Library root not found: {root_path}")
	scan = _Scan(run_root)
	scan.library(root_path)
	_add_sync(scan.matters, enabled=check_sync, root=sync_root, cli=sync_cli)
	for matter in scan.matters:
		matter["next_step"], matter["message"] = _next_step(matter)
	return {
		"root": str(root_path),
		"scanned_directories": scan.scanned_directories,
		"skipped_non_matters": scan.skipped_non_matters,
		"matters": scan.matters,
	}
