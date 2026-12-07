#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Decide whether a Dropbox-backed client folder may be changed.

Lily can keep client folders under a Dropbox root, where the local files can
be behind the cloud copy. This module is the one place that decides whether a
folder is settled: a folder inside the configured Dropbox root is changed only
while ``dropbox filestatus`` reports it ``up to date``. Every other answer —
syncing, uploading, downloading, connecting, paused, an error, a missing CLI, a
missing folder, a failed command, or unreadable output — holds the action and
reports exactly what Dropbox said.

The check is only made inside the root. A folder elsewhere on disk is not
Dropbox-backed, so the CLI is never run for it and its behavior is unchanged.

A whole library is checked through ``check_many``: every folder inside the root
travels in one ``dropbox filestatus`` call, so a status report is one process
rather than one process per client folder. A batch line is matched to its
folder by the path it carries, never by its position, so a missing or
unexpected line holds that folder instead of guessing. ``check`` remains the
single-folder answer and reads from the same code.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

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


def settings_path() -> Path | None:
	"""The app's settings file, in the location the desktop app uses."""
	if os.name == "nt":
		base = os.environ.get("APPDATA", "").strip()
		return Path(base) / "lily" / "settings.json" if base else None
	if sys.platform == "darwin":
		return Path.home() / "Library" / "Application Support" / "lily" / "settings.json"
	base = os.environ.get("XDG_CONFIG_HOME", "").strip()
	return Path(base or Path.home() / ".config") / "lily" / "settings.json"


def _settings_root() -> Path | None:
	"""The Dropbox root stored by the app, or ``None`` when it is unset."""
	path = settings_path()
	if path is None or not path.is_file():
		return None
	try:
		settings = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError):
		return None
	root = settings.get("dropbox_root") if isinstance(settings, dict) else None
	if isinstance(root, str) and root.strip():
		return Path(root).expanduser()
	return None


def dropbox_root() -> Path | None:
	"""The configured root, from the environment or the app settings."""
	override = os.environ.get("LILY_DROPBOX_ROOT", "").strip()
	if override:
		return Path(override).expanduser()
	return _settings_root()


def dropbox_cli() -> str:
	"""The configured Dropbox command, or the `dropbox` on PATH."""
	override = os.environ.get("LILY_DROPBOX_CLI", "").strip()
	return override or DEFAULT_DROPBOX_CLI


def _resolved(path: str | Path) -> Path:
	return Path(path).expanduser().resolve()


def is_inside_root(folder: str | Path, root: str | Path | None) -> bool:
	"""Whether a folder sits at or below a root, resolving symlinks.

	No root means no folder is Dropbox-backed.
	"""
	if root is None or not str(root).strip():
		return False
	folder_path = _resolved(folder)
	root_path = _resolved(root)
	return folder_path == root_path or root_path in folder_path.parents


def normalized_status(status: str) -> str:
	"""A status's comparable form, so `Up-to-Date` reads as `up to date`."""
	return " ".join(status.lower().replace("-", " ").replace("_", " ").split())


def is_up_to_date(status: str) -> bool:
	return normalized_status(status) == UP_TO_DATE


def _status_of_line(line: str) -> tuple[str, str] | None:
	"""A `<path>: <status>` line split at its final ``": "``, or ``None``.

	Reading from the final ``": "`` keeps a path that contains a colon from
	being mistaken for the status, and the path half is returned unchanged so a
	caller can match the line to the folder it asked about.
	"""
	head, separator, status = line.rpartition(": ")
	if separator and status.strip():
		return head.strip(), status.strip()
	return None


def _bare_status(line: str) -> str | None:
	"""A status line that carries no path, when it is one the command prints."""
	return line if normalized_status(line) in BARE_STATUSES else None


def parse_filestatus(output: str) -> str | None:
	"""The status text from one `dropbox filestatus` line.

	The command prints `<path>: <status>`. A bare line counts only when it is
	one of the statuses the command is known to print.
	"""
	for line in (output or "").splitlines():
		line = line.strip()
		if not line:
			continue
		split = _status_of_line(line)
		if split is not None:
			return split[1]
		bare = _bare_status(line)
		if bare is not None:
			return bare
	return None


def _same_path(left: str, right: str) -> bool:
	"""Whether two printed paths name the same folder."""
	return Path(left).expanduser() == Path(right).expanduser()


def parse_filestatuses(output: str, folders: list[Path]) -> dict[str, str | None]:
	"""The status text for each folder from one multi-folder `filestatus`.

	The command prints one `<path>: <status>` line per folder. A batch line
	belongs to a folder only when the line carries that folder's own path, so
	a missing, unexpected, or duplicated line holds the folder instead of
	handing it another folder's answer. A bare status names no folder and is
	read only in the single-folder case, exactly as ``parse_filestatus`` reads
	it.
	"""
	keys = [str(Path(folder).expanduser()) for folder in folders]
	statuses: dict[str, str | None] = {key: None for key in keys}
	if len(keys) == 1:
		statuses[keys[0]] = parse_filestatus(output)
		return statuses
	lines = [
		split
		for split in (
			_status_of_line(line.strip())
			for line in (output or "").splitlines()
			if line.strip()
		)
		if split is not None
	]
	for key in keys:
		matches = [status for head, status in lines if _same_path(head, key)]
		if len(matches) == 1:
			statuses[key] = matches[0]
	return statuses


def _reading(applies: bool, ready: bool, status: str | None, message: str) -> dict:
	return {
		"applies": applies,
		"ready": ready,
		"status": status,
		"message": message,
	}


def _hold(message: str, status: str | None = None) -> dict:
	return _reading(True, False, status, message)


def _run_filestatus(cli: str, folders: list[Path]) -> subprocess.CompletedProcess:
	"""The one subprocess seam, so a test can supply any command result.

	Every folder travels in one ``filestatus`` call, so checking a library is
	one process rather than one process per client folder.
	"""
	return subprocess.run(
		[cli, "filestatus", *(str(folder) for folder in folders)],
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


def _missing_folder_message(folder_path: Path) -> str:
	return (
		f"Dropbox sync could not be checked for {folder_path}. The client "
		f"folder does not exist. {RELEASE_RULE}"
	)


def _status_message(folder_path: Path, status: str) -> str:
	return (
		f'Dropbox reports "{status}" for {folder_path}. {RELEASE_RULE} '
		f"{_advice_for(normalized_status(status))}"
	)


def _failure_message(command: str, folders: list[Path], problem: str) -> str:
	"""The hold's message, naming one folder or the whole batch it covers."""
	if len(folders) == 1:
		return (
			f"Dropbox sync could not be checked for {folders[0]}: {problem}. "
			f"{RELEASE_RULE}"
		)
	return (
		f"Dropbox sync could not be checked for {len(folders)} client folders: "
		f"{problem}. {RELEASE_RULE}"
	)


def _hold_all(readings: dict, folders: list[Path], message: str) -> dict:
	"""Hold every folder a failed command covered, with the same answer."""
	for folder_path in folders:
		readings[str(folder_path)] = _hold(message)
	return readings


def check_many(
	folders: list[str | Path],
	*,
	root: str | Path | None = None,
	cli: str | None = None,
) -> dict[str, dict]:
	"""Whether each folder may be changed, in one `filestatus` call.

	Returns one reading per folder, keyed by the folder as given (expanded). A
	folder outside the root, or every folder when no root is configured, is
	never sent to the CLI and reads as ``applies: False``. Every folder inside
	the root that exists is checked in
	a single command, and a command that fails holds all of them with the same
	actionable message. A folder whose own line is missing, unreadable,
	unexpected, or printed twice is held too, so one broken Dropbox cannot
	leave a folder looking settled or hand it another folder's answer.
	"""
	root_path = (
		Path(root).expanduser()
		if root is not None and str(root).strip()
		else dropbox_root()
	)
	readings: dict[str, dict] = {}
	pending: list[Path] = []
	for value in folders:
		folder_path = Path(value).expanduser()
		key = str(folder_path)
		if key in readings:
			continue
		if not is_inside_root(folder_path, root_path):
			readings[key] = _reading(False, True, None, "")
		elif not folder_path.is_dir():
			readings[key] = _hold(_missing_folder_message(folder_path))
		else:
			pending.append(folder_path)
	if not pending:
		return readings
	command = cli or dropbox_cli()
	try:
		completed = _run_filestatus(command, pending)
	except FileNotFoundError as error:
		problem = (
			f"the Dropbox CLI ({command}) could not be run: {error}. Install or "
			f"start Dropbox, then try again"
		)
		return _hold_all(readings, pending, _failure_message(command, pending, problem))
	except subprocess.TimeoutExpired:
		problem = (
			f"`{command} filestatus` did not answer within {FILESTATUS_TIMEOUT} "
			f"seconds. Wait for Dropbox to answer, then try again"
		)
		return _hold_all(readings, pending, _failure_message(command, pending, problem))
	except OSError as error:
		problem = (
			f"the Dropbox CLI ({command}) could not be run: {error}. Install or "
			f"start Dropbox, then try again"
		)
		return _hold_all(readings, pending, _failure_message(command, pending, problem))
	stdout = completed.stdout or ""
	stderr = completed.stderr or ""
	if completed.returncode != 0:
		detail = _first_detail(stderr) or _first_detail(stdout) or "no output"
		problem = (
			f"`{command} filestatus` exited {completed.returncode}: {detail}. "
			f"Resolve the failure, then try again"
		)
		return _hold_all(readings, pending, _failure_message(command, pending, problem))
	statuses = parse_filestatuses(stdout, pending)
	detail = _first_detail(stdout) or _first_detail(stderr) or "no output"
	for folder_path in pending:
		status = statuses.get(str(folder_path))
		if status is None:
			problem = f"`{command} filestatus` printed no readable status: {detail}"
			readings[str(folder_path)] = _hold(
				_failure_message(command, [folder_path], problem)
			)
		elif is_up_to_date(status):
			readings[str(folder_path)] = _reading(True, True, status, "")
		else:
			readings[str(folder_path)] = _hold(
				_status_message(folder_path, status), status
			)
	return readings


def check(folder: str | Path, *, root: str | Path | None = None, cli: str | None = None) -> dict:
	"""Whether one folder may be changed.

	Returns ``applies`` (the folder is inside the root), ``ready``, the parsed
	``status``, and a readable ``message`` that holds the action when not ready.
	The CLI is never run for a folder outside the root.
	"""
	folder_path = Path(folder).expanduser()
	return check_many([folder_path], root=root, cli=cli)[str(folder_path)]
