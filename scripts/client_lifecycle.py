#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The client lifecycle: the stage folders and the action each one holds.

The lifecycle is the client folder. Each step names the folder that holds its
material and the action that advances it, so the folder list, the steps, and
the actions cannot drift apart. A client folder is in the lifecycle shape when
it holds every folder here; an older folder is migrated into that shape before
any action reads it.

Each stage holds one kind of file. Preparation holds the questionnaire and the
unsigned engagement letter, Engagement holds the signed letter and payment
evidence, Drafts holds the drafts, Finals holds the PDFs ready for signature,
and Signed holds the signed PDFs. A document therefore never shares a folder
with its own signed version.

Questionnaire files live inside their step folder rather than at the client
root. The step folder is the record for that stage, and moving between stages
is what advancing the matter means.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import client_names

# The ordered lifecycle. `folder` is the directory inside a client folder,
# `action` is the one operation that advances this step, and `purpose` is what
# the folder holds.
LIFECYCLE = (
	{
		"id": "source",
		"folder": "0 - Source",
		"label": "Source",
		"action": "organize",
		"purpose": (
			"Source files for setting up the client: old questionnaires, existing "
			"documents, correspondence, and notes."
		),
	},
	{
		"id": "preparation",
		"folder": "1 - Preparation",
		"label": "Preparation",
		"action": "prepare",
		"purpose": (
			"The current Estate Planning Questionnaire, its answers, validation, "
			"and report, with the unsigned engagement letter."
		),
	},
	{
		"id": "engagement",
		"folder": "2 - Engagement",
		"label": "Engagement",
		"action": "engagement",
		"purpose": (
			"The signed engagement letter, payment evidence, and the scheduling that "
			"fixes the clients' signing date."
		),
	},
	{
		"id": "drafts",
		"folder": "3 - Drafts",
		"label": "Drafts",
		"action": "draft",
		"purpose": (
			"Drafts of the documents the questionnaire calls for, with the "
			"run's review notes."
		),
	},
	{
		"id": "finals",
		"folder": "4 - Finals",
		"label": "Finals",
		"action": "finalize",
		"purpose": "PDFs of the approved documents, ready for signature.",
	},
	{
		"id": "signed",
		"folder": "5 - Signed",
		"label": "Signed",
		"action": "signed",
		"purpose": "The signed PDFs of the executed documents.",
	},
)

STAGE_DIRS = tuple(step["folder"] for step in LIFECYCLE)
STEP_IDS = tuple(step["id"] for step in LIFECYCLE)
STEP_BY_ID = {step["id"]: step for step in LIFECYCLE}
STEP_BY_FOLDER = {step["folder"]: step for step in LIFECYCLE}

SOURCE_DIR = STEP_BY_ID["source"]["folder"]
PREPARATION_DIR = STEP_BY_ID["preparation"]["folder"]
ENGAGEMENT_DIR = STEP_BY_ID["engagement"]["folder"]
DRAFTS_DIR = STEP_BY_ID["drafts"]["folder"]
FINALS_DIR = STEP_BY_ID["finals"]["folder"]
SIGNED_DIR = STEP_BY_ID["signed"]["folder"]

# The two stages a questionnaire requirement can draft into. The engagement
# letter is prepared unsigned; every other document is drafted for review.
PREPARATION_STAGE = "preparation"
DRAFTS_STAGE = "drafts"
DOCUMENT_STAGES = (PREPARATION_STAGE, DRAFTS_STAGE)

# Working files the preparation step owns. They lived at the client root
# before the lifecycle folders existed; tidy and advance move them in.
QUESTIONNAIRE_PDF = "Questionnaire.pdf"
QUESTIONNAIRE_ANSWERS = "Questionnaire Answers.json"
QUESTIONNAIRE_VALIDATION = "Questionnaire Validation.json"
CONVERSION_REPORT = "Conversion Report.md"
QUESTIONNAIRE_PREFIX = "Questionnaire - "
REPORT_PREFIX = "Conversion Report - "
QUESTIONNAIRE_FILES = (
	QUESTIONNAIRE_PDF,
	QUESTIONNAIRE_ANSWERS,
	QUESTIONNAIRE_VALIDATION,
	CONVERSION_REPORT,
)

# Earlier folder names and the step folder that now holds their material.
# Highest slot first, so a rename never lands on a folder that is itself
# waiting to move out of the way. An arrow into a folder that still exists is
# a merge the caller performs one entry at a time.
LEGACY_STAGES = (
	("4 - Signings", SIGNED_DIR),
	("3 - Signed", SIGNED_DIR),
	("2 - Executed Docs", SIGNED_DIR),
	("2 - Drafts", DRAFTS_DIR),
	("1 - Drafts", DRAFTS_DIR),
	("1 - Questionnaire", PREPARATION_DIR),
	("1 - Engagement", ENGAGEMENT_DIR),
	("0 - Setup", SOURCE_DIR),
	("0 - Information", SOURCE_DIR),
	("0 - Source Files", SOURCE_DIR),
)
LEGACY_STAGE_NAMES = tuple(legacy for legacy, _ in LEGACY_STAGES)


def step_dir(client_dir: str | Path, step_id: str) -> Path:
	"""The folder a lifecycle step owns inside a client folder."""
	return Path(client_dir) / STEP_BY_ID[step_id]["folder"]


def questionnaire_file(client_dir: str | Path, name: str) -> Path:
	"""A questionnaire working file inside the preparation step."""
	return step_dir(client_dir, PREPARATION_STAGE) / name


def requirement_stage(requirement: dict) -> str:
	"""The stage a questionnaire requirement drafts into.

	An older record does not carry the field; every document it names is a
	review draft, so a missing or unknown stage means Drafts.
	"""
	value = str(requirement.get("stage") or DRAFTS_STAGE)
	return value if value in DOCUMENT_STAGES else DRAFTS_STAGE


def stage_dir(client_dir: str | Path, stage: str) -> Path:
	"""The folder a document stage writes into."""
	return step_dir(client_dir, stage if stage in DOCUMENT_STAGES else DRAFTS_STAGE)


def is_stage_name(name: str) -> bool:
	"""Whether a directory name is one of the lifecycle folders, past or present."""
	return name in STEP_BY_FOLDER or name in LEGACY_STAGE_NAMES


def is_preparation_file(name: str) -> bool:
	"""Whether a file belongs to the preparation step's working set."""
	return (
		name in QUESTIONNAIRE_FILES
		or client_names.is_questionnaire_name(name)
		or client_names.is_report_name(name)
	)


def looks_like_client_dir(folder: str | Path) -> bool:
	"""Whether a folder carries a client folder's markers.

	A folder is a client folder when it has one of the lifecycle stage folders,
	a legacy stage folder, a questionnaire working file at its root, or a
	``.lily`` record. A stage folder itself is never a client folder; its parent
	is.
	"""
	path = Path(folder).expanduser()
	if not path.is_dir():
		return False
	if path.name in STEP_BY_FOLDER or path.name in LEGACY_STAGE_NAMES:
		return False
	if any(
		(path / name).is_dir()
		for name in (*STEP_BY_FOLDER, *LEGACY_STAGE_NAMES)
	):
		return True
	try:
		entries = list(path.iterdir())
	except OSError:
		return False
	if any(entry.is_file() and entry.suffix.lower() == ".lily" for entry in entries):
		return True
	return any(entry.is_file() and is_preparation_file(entry.name) for entry in entries)


def client_dir_for_path(path: str | Path) -> Path | None:
	"""The nearest client folder containing a file or folder, when it has markers.

	A questionnaire can sit anywhere inside the client folder: its root, a step
	folder, a correspondence subfolder, or an old stage folder. A path outside
	every client folder returns ``None`` so the caller can ask for the folder
	instead of guessing one.
	"""
	resolved = Path(path).expanduser().resolve()
	start = resolved if resolved.is_dir() else resolved.parent
	for candidate in (start, *start.parents):
		if looks_like_client_dir(candidate):
			return candidate
	return None


@dataclass(frozen=True)
class CurrentFile:
	"""The one current questionnaire or report, or the conflict that blocks it."""

	candidates: tuple[Path, ...] = ()
	problem: str | None = None

	@property
	def path(self) -> Path | None:
		if self.problem is None and len(self.candidates) == 1:
			return self.candidates[0]
		return None


def _current_file(
	client_dir: str | Path, matches, label: str
) -> CurrentFile:
	folder = step_dir(client_dir, PREPARATION_STAGE)
	if not folder.is_dir():
		return CurrentFile(problem=f"No {label} in {folder}")
	candidates = tuple(
		sorted(
			path
			for path in folder.iterdir()
			if path.is_file() and not path.is_symlink() and matches(path.name)
		)
	)
	if not candidates:
		return CurrentFile(problem=f"No {label} in {folder}")
	if len(candidates) > 1:
		return CurrentFile(
			candidates=candidates,
			problem=(
				f"More than one {label} is in {folder}; settle which is current."
			),
		)
	return CurrentFile(candidates=candidates)


def current_questionnaire(client_dir: str | Path) -> CurrentFile:
	"""``Questionnaire.pdf``, or exactly one client-qualified questionnaire."""
	return _current_file(client_dir, client_names.is_questionnaire_name, "questionnaire")


def current_report(client_dir: str | Path) -> CurrentFile:
	"""``Conversion Report.md``, or exactly one client-qualified report."""
	return _current_file(client_dir, client_names.is_report_name, "conversion report")


def stage_accepts(stage: str, extension: str) -> bool:
	"""Whether a lifecycle stage accepts a document with this extension."""
	extension = extension.lower()
	if stage == DRAFTS_DIR:
		return extension in {".docx", ".doc"}
	if stage in {FINALS_DIR, SIGNED_DIR}:
		return extension == ".pdf"
	if stage in {PREPARATION_DIR, ENGAGEMENT_DIR}:
		return extension in {".docx", ".pdf"}
	return False


def status_for_stage(stage: str, name: str) -> str | None:
	"""The status a document should carry in the stage it already sits in."""
	extension = Path(name).suffix.lower()
	engagement = client_names.is_engagement_letter(name)
	if stage == PREPARATION_DIR and engagement:
		return client_names.DRAFT_SUFFIX if extension == ".docx" else (
			client_names.READY_SUFFIX if extension == ".pdf" else None
		)
	if stage == ENGAGEMENT_DIR and engagement and extension == ".pdf":
		return client_names.SIGNED_SUFFIX
	if stage == DRAFTS_DIR and extension in {".docx", ".doc"}:
		return client_names.DRAFT_SUFFIX
	if stage == FINALS_DIR and extension == ".pdf":
		return client_names.READY_SUFFIX
	if stage == SIGNED_DIR and extension == ".pdf":
		return client_names.SIGNED_SUFFIX
	return None


def target_stage_and_status(stage: str, name: str) -> tuple[str, str] | None:
	"""The stage and status a document should have, if it should move or rename."""
	if stage == SOURCE_DIR:
		return None
	stem = Path(name).stem
	extension = Path(name).suffix
	current = client_names.status_suffix(stem)
	if current == client_names.LEGACY_REVIEW_SUFFIX:
		current = client_names.DRAFT_SUFFIX
	engagement = client_names.is_engagement_letter(name)
	if stage == ENGAGEMENT_DIR and not engagement:
		return None
	if current:
		target = stage_for_status(current, engagement)
		if target is None or not stage_accepts(target, extension):
			return None
		return target, current
	status = status_for_stage(stage, name)
	if status is None:
		return None
	return stage, status


def stage_for_status(status: str, engagement_letter: bool) -> str | None:
	"""The stage a status marker belongs to, accounting for the engagement letter."""
	mapping = {
		(client_names.DRAFT_SUFFIX, False): DRAFTS_DIR,
		(client_names.READY_SUFFIX, False): FINALS_DIR,
		(client_names.SIGNED_SUFFIX, False): SIGNED_DIR,
		(client_names.DRAFT_SUFFIX, True): PREPARATION_DIR,
		(client_names.READY_SUFFIX, True): PREPARATION_DIR,
		(client_names.SIGNED_SUFFIX, True): ENGAGEMENT_DIR,
	}
	return mapping.get((status, engagement_letter))
