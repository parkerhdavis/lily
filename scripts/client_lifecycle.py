#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The client lifecycle: the stage folders and the action each one holds.

The lifecycle is the client folder. Each step names the folder that holds its
material and the action that advances it, so the folder list, the steps, and
the actions cannot drift apart. A client folder is in the lifecycle shape when
it holds every folder here; an older folder is migrated into that shape before
any action reads it.

Questionnaire files live inside their step folder rather than at the client
root. The step folder is the record for that stage, and moving between stages
is what advancing the matter means.
"""

from __future__ import annotations

from pathlib import Path

# The ordered lifecycle. `folder` is the directory inside a client folder,
# `action` is the one operation that advances this step, and `purpose` is what
# the folder holds.
LIFECYCLE = (
	{
		"id": "setup",
		"folder": "0 - Setup",
		"label": "Setup",
		"action": "organize",
		"purpose": (
			"Source files for setting up the client: old questionnaires, existing "
			"documents, correspondence, and notes."
		),
	},
	{
		"id": "questionnaire",
		"folder": "1 - Questionnaire",
		"label": "Questionnaire",
		"action": "questionnaire",
		"purpose": (
			"The current Estate Planning Questionnaire, with the answers, validation "
			"receipt, and conversion report behind it."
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
			"Review copies of the documents the questionnaire calls for, with the "
			"run's review notes."
		),
	},
	{
		"id": "signings",
		"folder": "4 - Signings",
		"label": "Signings",
		"action": "signings",
		"purpose": "The executed instruments.",
	},
)

STAGE_DIRS = tuple(step["folder"] for step in LIFECYCLE)
STEP_IDS = tuple(step["id"] for step in LIFECYCLE)
STEP_BY_ID = {step["id"]: step for step in LIFECYCLE}
STEP_BY_FOLDER = {step["folder"]: step for step in LIFECYCLE}

SETUP_DIR = STEP_BY_ID["setup"]["folder"]
QUESTIONNAIRE_DIR = STEP_BY_ID["questionnaire"]["folder"]
ENGAGEMENT_DIR = STEP_BY_ID["engagement"]["folder"]
DRAFTS_DIR = STEP_BY_ID["drafts"]["folder"]
SIGNINGS_DIR = STEP_BY_ID["signings"]["folder"]

# Working files the questionnaire step owns. They lived at the client root
# before the lifecycle folders existed; tidy and advance move them in.
QUESTIONNAIRE_PDF = "Questionnaire.pdf"
QUESTIONNAIRE_ANSWERS = "Questionnaire Answers.json"
QUESTIONNAIRE_VALIDATION = "Questionnaire Validation.json"
CONVERSION_REPORT = "Conversion Report.md"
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
	("3 - Signed", SIGNINGS_DIR),
	("2 - Executed Docs", SIGNINGS_DIR),
	("2 - Drafts", DRAFTS_DIR),
	("1 - Drafts", DRAFTS_DIR),
	("1 - Engagement", ENGAGEMENT_DIR),
	("0 - Information", SETUP_DIR),
	("0 - Source Files", SETUP_DIR),
)
LEGACY_STAGE_NAMES = tuple(legacy for legacy, _ in LEGACY_STAGES)


def step_dir(client_dir: str | Path, step_id: str) -> Path:
	"""The folder a lifecycle step owns inside a client folder."""
	return Path(client_dir) / STEP_BY_ID[step_id]["folder"]


def questionnaire_file(client_dir: str | Path, name: str) -> Path:
	"""A questionnaire working file inside the questionnaire step."""
	return step_dir(client_dir, "questionnaire") / name


def is_stage_name(name: str) -> bool:
	"""Whether a directory name is one of the lifecycle folders, past or present."""
	return name in STEP_BY_FOLDER or name in LEGACY_STAGE_NAMES
