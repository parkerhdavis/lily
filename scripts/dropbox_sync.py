#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Decide whether a Dropbox-backed client folder may be changed.

Lily keeps client folders under the firm's Dropbox, where the local files can
be behind the cloud copy. This module is the one place that decides whether a
folder is settled: a folder inside the configured Dropbox root is changed only
while ``dropbox filestatus`` reports it ``up to date``. Every other answer —
syncing, uploading, downloading, connecting, paused, an error, a missing CLI, a
missing folder, a failed command, or unreadable output — holds the action and
reports exactly what Dropbox said.

The check is only made inside the root. A folder elsewhere on disk is not
Dropbox-backed, so the CLI is never run for it and its behavior is unchanged.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

DEFAULT_DROPBOX_ROOT = Path(
	"/home/parker/Carelaw/carelaw-dropbox/Team Care Law Dropbox/CLC and EAB DATA/JDR/Estate Planning Files"
)
DEFAULT_DROPBOX_CLI = "dropbox"
FILESTATUS_TIMEOUT = 60
UP_TO_DATE = "up to date"
BARE_STATUSES = {
	"up to date",
	"syncing",
	"uploading",
	"downloading",
	"connecting",
	"paused",
	"error",
	"file doesn't exist",
	"not found",
	"not synced",
	"unwatched",
}
RELEASE_RULE = (
	'Lily changes a Dropbox-backed folder only while `dropbox filestatus` '
	'reports "up to date".'
)


def dropbox_root() -> Path:
	"""The configured Dropbox root, or the firm's own."""
	override = os.environ.get("LILY_DROPBOX_ROOT", "").strip()
	return Path(override).expanduser() if override else DEFAULT_DROPBOX_ROOT


def dropbox_cli() -> str:
	"""The configured Dropbox command, or the `dropbox` on PATH."""
	override = os.environ.get("LILY_DROPBOX_CLI", "").strip()
	return override or DEFAULT_DROPBOX_CLI


def _resolved(path: str | Path) -> Path:
	return Path(path).expanduser().resolve()


def is_inside_root(folder: str | Path, root: str | Path) -> bool:
	"""Whether a folder sits at or below a root, resolving symlinks."""
	folder_path = _resolved(folder)
	root_path = _resolved(root)
	return folder_path == root_path or root_path in folder_path.parents


def normalized_status(status: str) -> str:
	"""A status's comparable form, so `Up-to-Date` reads as `up to date`."""
	return " ".join(status.lower().replace("-", " ").replace("_", " ").split())


def is_up_to_date(status: str) -> bool:
	return normalized_status(status) == UP_TO_DATE


def parse_filestatus(output: str) -> str | None:
	"""The status text from one `dropbox filestatus` line.

	The command prints `<path>: <status>`. Reading from the final ``": "`` keeps
	a path that contains a colon from being mistaken for the status. A bare line
	counts only when it is one of the statuses the command is known to print.
	"""
	for line in (output or "").splitlines():
		line = line.strip()
		if not line:
			continue
		_, separator, status = line.rpartition(": ")
		if separator and status.strip():
			return status.strip()
		if normalized_status(line) in BARE_STATUSES:
			return line
	return None


def _reading(applies: bool, ready: bool, status: str | None, message: str) -> dict:
	return {
		"applies": applies,
		"ready": ready,
		"status": status,
		"message": message,
	}


def _hold(message: str, status: str | None = None) -> dict:
	return _reading(True, False, status, message)


def _run_filestatus(cli: str, folder: Path) -> subprocess.CompletedProcess:
	"""The one subprocess seam, so a test can supply any command result."""
	return subprocess.run(
		[cli, "filestatus", str(folder)],
		capture_output=True,
		text=True,
		timeout=FILESTATUS_TIMEOUT,
	)


def _first_detail(text: str) -> str:
	lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
	detail = " ".join(lines)
	if len(detail) > 400:
		return detail[:400] + "..."
	return detail


def _advice_for(status: str) -> str:
	if status in {"syncing", "uploading", "downloading"}:
		return "Wait for Dropbox to finish syncing this folder, then try again."
	if status == "connecting":
		return "Wait for Dropbox to connect, then try again."
	if status == "paused":
		return "Resume Dropbox syncing, then try again."
	if status in {"error", "file doesn't exist", "not found"}:
		return "Resolve what Dropbox reports for this folder, then try again."
	return 'Wait until Dropbox reports the folder "up to date", then try again.'


def check(folder: str | Path, *, root: str | Path | None = None, cli: str | None = None) -> dict:
	"""Whether one folder may be changed.

	Returns ``applies`` (the folder is inside the root), ``ready``, the parsed
	``status``, and a readable ``message`` that holds the action when not ready.
	The CLI is never run for a folder outside the root.
	"""
	folder_path = Path(folder).expanduser()
	root_path = Path(root).expanduser() if root is not None else dropbox_root()
	if not is_inside_root(folder_path, root_path):
		return _reading(False, True, None, "")
	if not folder_path.is_dir():
		return _hold(
			f"Dropbox sync could not be checked for {folder_path}. The client "
			f"folder does not exist. {RELEASE_RULE}"
		)
	command = cli or dropbox_cli()
	try:
		completed = _run_filestatus(command, folder_path)
	except FileNotFoundError as error:
		return _hold(
			f"Dropbox sync could not be checked for {folder_path}: the Dropbox "
			f"CLI ({command}) could not be run: {error}. Install or start "
			f"Dropbox, then try again. {RELEASE_RULE}"
		)
	except subprocess.TimeoutExpired:
		return _hold(
			f"Dropbox sync could not be checked for {folder_path}: `{command} "
			f"filestatus` did not answer within {FILESTATUS_TIMEOUT} seconds. "
			f"Wait for Dropbox to answer, then try again. {RELEASE_RULE}"
		)
	except OSError as error:
		return _hold(
			f"Dropbox sync could not be checked for {folder_path}: the Dropbox "
			f"CLI ({command}) could not be run: {error}. Install or start "
			f"Dropbox, then try again. {RELEASE_RULE}"
		)
	stdout = completed.stdout or ""
	stderr = completed.stderr or ""
	if completed.returncode != 0:
		detail = _first_detail(stderr) or _first_detail(stdout) or "no output"
		return _hold(
			f"Dropbox sync could not be checked for {folder_path}: `{command} "
			f"filestatus` exited {completed.returncode}: {detail}. Resolve the "
			f"failure, then try again. {RELEASE_RULE}"
		)
	status = parse_filestatus(stdout)
	if status is None:
		detail = _first_detail(stdout) or _first_detail(stderr) or "no output"
		return _hold(
			f"Dropbox sync could not be checked for {folder_path}: `{command} "
			f"filestatus` printed no readable status: {detail}. {RELEASE_RULE}"
		)
	if is_up_to_date(status):
		return _reading(True, True, status, "")
	normalized = normalized_status(status)
	return _hold(
		f'Dropbox reports "{status}" for {folder_path}. {RELEASE_RULE} '
		f"{_advice_for(normalized)}",
		status,
	)
