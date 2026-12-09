#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Draft selected documents from a questionnaire, without the client lifecycle.

``scripts/lily draft`` is the short path from one completed questionnaire PDF
to the tracked-changes drafts an attorney reviews. It reads the questionnaire
through the same importer the app uses, selects the documents the record
proposes (or the names the caller asks for), drafts each one with the existing
``docx draft-agent`` pipeline, and files the tracked review copy as
``<Document> - <Client> (draft).docx``.

The client folder's six-step lifecycle is not a prerequisite. A questionnaire
inside a client folder defaults the output to that folder's ``3 - Drafts`` and the
Dropbox check to the client folder; any other questionnaire defaults to a
``drafts`` folder beside it. The command never
rewrites the questionnaire, the answers file, or the template library.

Each requirement in the record already names the client it belongs to. A
per-client document is drafted once for each client the record names, unless
the caller limits it with ``--client``. The generated guidance tells the
drafting agent which client record to use, which matters because the imported
record keeps Client A in ``variables`` and Client B in ``co_client``.
"""

from __future__ import annotations

import json
import os
import re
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
import lily_settings
import ollama_agent

DRAFT_SUFFIX = client_names.DRAFT_SUFFIX
REVIEW_NOTES = "Review Notes.md"
DEFAULT_TIMEOUT = 1800
DRAFT_TIMEOUT_MARGIN = 300
DRAFTS_DIR = client_lifecycle.DRAFTS_DIR
PREPARATION_DIR = client_lifecycle.PREPARATION_DIR

# The names people type, mapped onto the stem the template library uses.
# Matching is case- and punctuation-insensitive, so a mapping only needs to
# list the words; ``pour-over`` and ``pour over`` both normalize to the latter.
DOCUMENT_ALIASES = {
	"last will and testament": "last will",
	"last will": "last will",
	"pour over will": "pour over will",
	"pour over": "pour over will",
	"living will": "living will",
	"advance directive": "living will",
	"advanced directive": "living will",
	"advanced health care directive": "living will",
	"colorado advanced health care directive": "living will",
	"health care directive": "living will",
	"general power of attorney": "gpoa",
	"financial power of attorney": "gpoa",
	"durable power of attorney": "gpoa",
	"health care power of attorney": "hpoa",
	"medical power of attorney": "hpoa",
	"durable power of attorney for health care": "hpoa",
	"hipaa": "hipaa",
	"hipaa authorization": "hipaa",
	"release of information": "hipaa",
	"trust": "trust agreement",
	"revocable trust": "trust agreement",
	"trust agreement": "trust agreement",
	"engagement letter": "engagement letter",
	"cover letter": "cover letter",
}


def _resolved(path: str | Path) -> Path:
	return Path(path).expanduser().resolve()


def default_run_root() -> Path:
	"""Where a run keeps its importing and drafting bundles."""
	override = os.environ.get("LILY_DRAFT_WORK_DIR", "").strip()
	if override:
		return Path(override).expanduser()
	return REPO_ROOT / ".tmp" / "draft"


def _run_directory(run_root: Path | str | None) -> Path:
	root = Path(run_root).expanduser().resolve() if run_root is not None else default_run_root()
	run_dir = root / uuid.uuid4().hex
	run_dir.mkdir(parents=True, exist_ok=True)
	return run_dir


def questionnaire_client_dir(questionnaire: str | Path) -> Path | None:
	"""The client folder containing a questionnaire, when its markers name one."""
	return client_lifecycle.client_dir_for_path(questionnaire)


def default_output_dir(questionnaire: str | Path) -> Path:
	"""The folder a draft belongs in when the caller names none."""
	client = questionnaire_client_dir(questionnaire)
	if client is not None:
		return client / DRAFTS_DIR
	return _resolved(questionnaire).parent / "drafts"


def normalize_document_name(value: str) -> str:
	"""A document name's comparable form, with the common aliases applied."""
	text = str(value or "").casefold().replace("&", " and ")
	text = re.sub(r"[^a-z0-9]+", " ", text)
	text = " ".join(text.split())
	while text.startswith("the "):
		text = text[4:]
	if text.endswith(" template"):
		text = text[: -len(" template")].strip()
	return DOCUMENT_ALIASES.get(text, text)


def _template_stem(requirement: dict) -> str:
	stem = Path(str(requirement.get("template_rel_path") or "")).stem
	if stem.casefold().endswith(" template"):
		stem = stem[: -len(" template")].strip()
	return stem


def _proposed_stem(requirement: dict) -> str:
	"""The document part of a proposed filename, without the client or status."""
	stem = Path(str(requirement.get("proposed_filename") or "")).stem
	if " - " in stem:
		stem = stem.split(" - ", 1)[0].strip()
	return stem


def document_name(requirement: dict) -> str:
	"""The readable document name, e.g. ``Pour Over Will``."""
	return _proposed_stem(requirement) or _template_stem(requirement) or "Document"


def document_names(requirement: dict) -> set[str]:
	"""Every normalized name one requirement answers to."""
	names = {
		normalize_document_name(_template_stem(requirement)),
		normalize_document_name(_proposed_stem(requirement)),
	}
	return {name for name in names if name}


def catalog(record: dict) -> list[dict]:
	"""The record's requirements, with the names and client keys we match on."""
	rows = []
	for requirement in record.get("required_documents") or []:
		if not isinstance(requirement, dict):
			continue
		rows.append(
			{
				"requirement": requirement,
				"document": document_name(requirement),
				"names": document_names(requirement),
				"template_rel_path": str(requirement.get("template_rel_path") or ""),
				"proposed_filename": str(requirement.get("proposed_filename") or ""),
				"client_key": str(requirement.get("client_key") or "").strip() or None,
				"draft_ready": requirement.get("draft_ready") is not False,
				"stage": client_lifecycle.requirement_stage(requirement),
			}
		)
	return rows


def available_documents(record: dict) -> list[str]:
	"""The distinct document names the record plans, in plan order."""
	names = []
	for row in catalog(record):
		if row["document"] not in names:
			names.append(row["document"])
	return names


def _client_identity(record: dict) -> dict[str, dict]:
	"""Client A and Client B as the imported record spells them."""
	variables = record.get("variables") if isinstance(record.get("variables"), dict) else {}
	co_client = record.get("co_client") if isinstance(record.get("co_client"), dict) else {}
	identities: dict[str, dict] = {}

	def first(value) -> str:
		return str(value or "").strip()

	def add(key: str, first_name, middle_name, last_name, full_name="") -> None:
		first_name = first(first_name)
		middle_name = first(middle_name)
		last_name = first(last_name)
		name = first(full_name) or " ".join(part for part in (first_name, middle_name, last_name) if part)
		if name or first_name or last_name:
			identities[key] = {
				"key": key,
				"name": name,
				"first": first_name,
				"middle": middle_name,
				"last": last_name,
			}

	add(
		"a",
		variables.get("Client First Name") or variables.get("a.client.first_name"),
		variables.get("Client Middle Name") or variables.get("a.client.middle_name"),
		variables.get("Client Last Name") or variables.get("a.client.last_name"),
		variables.get("Client Full Name"),
	)
	add(
		"b",
		co_client.get("first_name") or variables.get("b.client.first_name"),
		co_client.get("middle_name") or variables.get("b.client.middle_name"),
		co_client.get("last_name") or variables.get("b.client.last_name"),
		co_client.get("full_name") or variables.get("b.client.full_name"),
	)
	return identities


def client_label(record: dict, client_key: str | None) -> str:
	"""One client's readable label, or the joint label when the role is shared."""
	identities = _client_identity(record)
	if client_key in identities:
		identity = identities[client_key]
		return f"Client {client_key.upper()}: {identity['name'] or identity['first'] or identity['last']}"
	people = [(item["first"], item["last"]) for item in identities.values() if item["first"] or item["last"]]
	joint = client_names.joint_name(people) if people else ""
	return f"Both clients: {joint}" if joint else "Both clients"


def _match_client_value(record: dict, value: str) -> set[str]:
	"""The client keys one ``--client`` value names."""
	text = " ".join(str(value or "").casefold().split())
	if text in {"a", "client a"}:
		return {"a"}
	if text in {"b", "client b"}:
		return {"b"}
	identities = _client_identity(record)
	matches = {
		key
		for key, identity in identities.items()
		if text
		and (
			text in identity["name"].casefold()
			or text == identity["first"].casefold()
			or text == identity["last"].casefold()
			or text == f"{identity['first']} {identity['last']}".casefold()
		)
	}
	if matches:
		return matches
	known = ", ".join(
		f"{identity['name'] or identity['first'] or identity['last']} (Client {key.upper()})"
		for key, identity in identities.items()
	)
	raise ValueError(
		f"No client matches {value!r}. The questionnaire names {known or 'no clients'}."
	)


def select_requirements(
	record: dict,
	documents: list[str] | None = None,
	clients: list[str] | None = None,
	force: bool = False,
) -> list[dict]:
	"""The requirements a run should draft, in the record's own order."""
	rows = catalog(record)
	if not rows:
		raise ValueError("The questionnaire's document plan is empty.")
	if documents:
		selected = []
		for requested in documents:
			key = normalize_document_name(requested)
			matches = [row for row in rows if key in row["names"]]
			if not matches:
				raise ValueError(
					f"No document named {requested!r} is in the questionnaire's plan. "
					f"Available: {', '.join(available_documents(record))}."
				)
			templates = {row["template_rel_path"] for row in matches}
			if len(templates) > 1:
				raise ValueError(
					f"{requested!r} matches more than one template: "
					+ ", ".join(sorted(templates))
					+ ". Use a more specific document name."
				)
			selected.extend(matches)
	else:
		selected = [row for row in rows if row["stage"] != client_lifecycle.PREPARATION_STAGE]
	if clients:
		allowed: set[str] = set()
		for value in clients:
			allowed |= _match_client_value(record, value)
		selected = [
			row for row in selected if row["client_key"] is None or row["client_key"] in allowed
		]
	# One draft per template and client, keeping the record's order.
	deduped = []
	seen = set()
	for row in selected:
		identity = (row["template_rel_path"], row["client_key"])
		if identity in seen:
			continue
		seen.add(identity)
		deduped.append(row)
	if not deduped:
		raise ValueError(
			"The selected documents name no client in the questionnaire. "
			"Omit --client or choose Client A or Client B."
		)
	if any(row["stage"] == client_lifecycle.PREPARATION_STAGE for row in deduped):
		raise ValueError(
			"The engagement letter is prepared before the client signs, by "
			"`scripts/lily client draft --stage preparation`. This command files "
			"review documents in 3 - Drafts."
		)
	if not force:
		for row in deduped:
			if not row["draft_ready"]:
				row["hold"] = (
					str(row["requirement"].get("notes") or "").strip()
					or "The record marks this document as not ready to draft."
				)
	return deduped


def destination_filename(record: dict, row: dict) -> str:
	"""``<Document> - <Client> (draft).docx`` for one requirement."""
	stem = row["proposed_filename"] or ""
	if not stem:
		client = client_label(record, row["client_key"])
		client = client.split(": ", 1)[-1]
		stem = f"{row['document']} - {client}"
	return f"{client_names.with_status_suffix(Path(stem).stem, DRAFT_SUFFIX)}.docx"


def _extra_guidance(paths: list[str | Path] | None) -> str:
	blocks = []
	for value in paths or []:
		path = _resolved(value)
		if not path.is_file():
			raise ValueError(f"Guidance file not found: {path}")
		blocks.append(f"## {path}\n\n{path.read_text(encoding='utf-8').strip()}")
	return "\n\n".join(blocks)


def guidance_text(
	record: dict,
	row: dict,
	questionnaire: str | Path,
	extra_paths: list[str | Path] | None = None,
) -> str:
	"""The per-document guidance that settles which client the draft is for."""
	client_key = row["client_key"]
	identities = _client_identity(record)
	lines = [
		"# Draft Guidance",
		"",
		f"- Questionnaire: {_resolved(questionnaire)}",
		f"- Document: {row['document']}",
		f"- Template: {row['template_rel_path']}",
		f"- Proposed filename: {row['proposed_filename'] or destination_filename(record, row)}",
	]
	if client_key in identities:
		identity = identities[client_key]
		lines.append(f"- Client: Client {client_key.upper()} — {identity['name'] or identity['first'] or identity['last']}")
		other_keys = [key for key in identities if key != client_key]
		if other_keys:
			other = identities[other_keys[0]]
			lines.append(f"- Co-client: Client {other_keys[0].upper()} — {other['name'] or other['first'] or other['last']}")
		lines.extend(
			[
				"",
				f"This draft is for Client {client_key.upper()} only. Use Client {client_key.upper()}'s facts "
				+ (
					"from the `variables` object and `client_roles.a`."
					if client_key == "a"
					else "from the `co_client` object and `client_roles.b`."
				),
			]
		)
		if client_key == "b":
			lines.append(
				"Client A's facts are in the `variables` object. Use Client A's name only for this "
				"client's spouse; do not use `variables` for Client B's own name, county, or roles."
			)
		elif other_keys:
			lines.append(
				"The co-client's facts are in `co_client`. Use them only for the spouse's name, not "
				"for this client's own name or roles."
			)
	else:
		lines.extend(
			[
				"",
				"This draft is joint. Use both clients' facts: Client A is in `variables` and "
				"Client B is in `co_client`. Use `client_roles.a` and `client_roles.b` for their roles.",
			]
		)
	lines.append("")
	lines.append(
		"Draft only this document. Do not draft another client's copy, and do not change the "
		"questionnaire or the template."
	)
	extra = _extra_guidance(extra_paths)
	if extra:
		lines.extend(["", "# Additional Guidance", "", extra])
	return "\n".join(lines).rstrip() + "\n"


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


def _last_lines(text: str, limit: int) -> str:
	trimmed = (text or "").strip()
	if len(trimmed) <= limit:
		return trimmed
	tail = trimmed[-limit:]
	newline = tail.find("\n")
	return tail[newline + 1 :].strip() if newline >= 0 else tail.strip()


def run_draft_command(
	command: list[str], environment: dict, timeout: int
) -> subprocess.CompletedProcess:
	"""Run one drafting job; tests replace this seam."""
	return subprocess.run(
		command, env=environment, capture_output=True, text=True, timeout=timeout
	)


def _draft_one(
	questionnaire: Path,
	templates: Path,
	record: dict,
	row: dict,
	output_dir: Path,
	run_dir: Path,
	position: int,
	model: str,
	timeout: int,
	guidance: list[str | Path] | None,
	force: bool,
	runner,
) -> dict:
	destination = output_dir / destination_filename(record, row)
	result = {
		"document": row["document"],
		"client": client_label(record, row["client_key"]),
		"client_key": row["client_key"],
		"filename": destination.name,
		"template": row["template_rel_path"],
		"status": "ready",
		"ok": True,
		"skipped": False,
		"review_copy": None,
		"job": None,
		"summary": None,
		"flags": [],
		"message": "",
	}
	if destination.is_file() and not force:
		result.update(
			status="filed",
			skipped=True,
			review_copy=str(destination),
			message=f"Already filed: {destination}",
		)
		return result
	if not row["draft_ready"] and not force:
		result.update(
			status="not_ready",
			skipped=True,
			message=row.get("hold") or "The record marks this document as not ready to draft.",
		)
		return result
	base = templates / row["template_rel_path"]
	if not base.is_file():
		result.update(status="failed", ok=False, message=f"Template not found: {base}")
		return result
	job = run_dir / f"{position:02} {client_names.sanitize_name(Path(destination).stem)}"
	job.mkdir(parents=True, exist_ok=True)
	result["job"] = str(job)
	client_dir = job / "client"
	preparation = client_dir / PREPARATION_DIR
	try:
		preparation.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(questionnaire, preparation / "Questionnaire.pdf")
	except OSError as error:
		result.update(
			status="failed",
			ok=False,
			message=f"The drafting workspace could not be prepared: {error}",
		)
		return result
	guidance_path = job / "Draft Guidance.md"
	try:
		guidance_path.write_text(
			guidance_text(record, row, questionnaire, guidance),
			encoding="utf-8",
		)
	except (OSError, ValueError) as error:
		result.update(status="failed", ok=False, message=f"Guidance could not be written: {error}")
		return result
	command = [
		str(REPO_ROOT / "scripts" / "lily"),
		"docx",
		"draft-agent",
		"--base",
		str(base),
		"--client-dir",
		str(client_dir),
		"--output-dir",
		str(job / "draft"),
		"--guidance",
		str(guidance_path),
		"--agent-model",
		model,
		"--timeout",
		str(timeout),
	]
	try:
		completed = runner(command, os.environ.copy(), timeout + DRAFT_TIMEOUT_MARGIN)
	except (OSError, subprocess.TimeoutExpired) as error:
		result.update(
			status="failed",
			ok=False,
			message=f"The drafting workflow could not run: {error}",
		)
		return result
	bundle = job / "draft"
	result["summary"] = _read_summary(bundle)
	result["flags"] = _read_flags(bundle)
	if completed.returncode != 0:
		detail = _last_lines(completed.stderr, 1200) or _last_lines(completed.stdout, 1200)
		result.update(
			status="failed",
			ok=False,
			message=detail or f"The drafting workflow exited {completed.returncode}",
		)
		return result
	review_copy = bundle / "review-copy.docx"
	if not review_copy.is_file():
		result.update(
			status="failed",
			ok=False,
			message=f"The drafting workflow produced no tracked review copy: {review_copy}",
		)
		return result
	try:
		output_dir.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(review_copy, destination)
	except OSError as error:
		result.update(
			status="failed",
			ok=False,
			message=f"The tracked draft could not be filed: {error}",
		)
		return result
	result.update(
		status="drafted",
		ok=True,
		review_copy=str(destination),
		message=str(destination),
	)
	return result


def write_review_notes(
	output_dir: Path,
	questionnaire: Path,
	record_path: Path,
	rows: list[dict],
	model: str,
) -> Path | None:
	"""Write the run's notes beside the drafts it touched."""
	run_rows = [row for row in rows if row["status"] in {"drafted", "failed", "not_ready"}]
	if not run_rows:
		return None
	drafted = sum(1 for row in run_rows if row["status"] == "drafted")
	failed = sum(1 for row in run_rows if row["status"] == "failed")
	held = sum(1 for row in run_rows if row["status"] == "not_ready")
	lines = [
		"# Review Notes",
		"",
		f"- Run date: {datetime.now(timezone.utc).date().isoformat()}",
		f"- Questionnaire: {questionnaire}",
		f"- Client record: {record_path}",
		f"- Agent model: {model}",
		f"- This run: {drafted} drafted, {failed} failed, {held} held",
		"",
	]
	for row in run_rows:
		lines.append(f"## {row['filename']}")
		lines.append("")
		lines.append(f"- Status: {row['status'].replace('_', ' ').title()}")
		lines.append(f"- Client: {row['client']}")
		lines.append(f"- Template: {row['template']}")
		if row["review_copy"]:
			lines.append(f"- Review copy: {row['review_copy']}")
		if row["job"]:
			lines.append(f"- Job bundle: {row['job']}")
			if row["summary"]:
				lines.append("- Agent summary:")
				lines.append("")
				lines.append(row["summary"])
			else:
				lines.append("- Agent summary: none written")
			flags = row["flags"]
			if flags:
				lines.append(f"- Agent flags: {len(flags)}")
				for flag in flags:
					lines.append(f"  - {flag.get('severity') or 'info'}: {flag.get('message') or ''}")
			else:
				lines.append("- Agent flags: none")
		if row["message"] and row["status"] != "drafted":
			lines.append("- Message:")
			lines.append("")
			lines.append(row["message"])
		lines.append("")
	path = output_dir / REVIEW_NOTES
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text("\n".join(lines), encoding="utf-8")
	return path


def _outcome(
	status: str,
	message: str,
	*,
	questionnaire: Path,
	templates: Path,
	output_dir: Path,
	run_dir: Path | None = None,
	record_path: Path | None = None,
	rows: list[dict] | None = None,
	review_notes: Path | None = None,
) -> dict:
	return {
		"status": status,
		"ok": status in {"drafted", "ready_to_draft", "complete"},
		"message": message,
		"questionnaire": str(questionnaire),
		"templates_dir": str(templates),
		"output_dir": str(output_dir),
		"run_dir": str(run_dir) if run_dir else None,
		"record": str(record_path) if record_path else None,
		"documents": rows or [],
		"review_notes": str(review_notes) if review_notes else None,
	}


def _planned_row(record: dict, row: dict, output_dir: Path, force: bool) -> dict:
	"""One selected requirement's plan row, before any drafting."""
	destination = output_dir / destination_filename(record, row)
	if destination.is_file() and not force:
		status = "filed"
		message = f"Already filed: {destination}"
	elif not row["draft_ready"] and not force:
		status = "not_ready"
		message = row.get("hold") or "The record marks this document as not ready to draft."
	else:
		status = "ready"
		message = f"Ready to draft: {destination}"
	return {
		"document": row["document"],
		"client": client_label(record, row["client_key"]),
		"client_key": row["client_key"],
		"filename": destination.name,
		"template": row["template_rel_path"],
		"status": status,
		"ok": status == "ready",
		"skipped": status != "ready",
		"review_copy": str(destination) if status == "filed" else None,
		"job": None,
		"summary": None,
		"flags": [],
		"message": message,
	}


def draft(
	questionnaire: str | Path,
	templates_dir: str | Path,
	documents: list[str] | None = None,
	clients: list[str] | None = None,
	output_dir: str | Path | None = None,
	guidance: list[str | Path] | None = None,
	agent_model: str | None = None,
	timeout: int = DEFAULT_TIMEOUT,
	run_root: str | Path | None = None,
	force: bool = False,
	no_sync: bool = False,
	plan_only: bool = False,
	sync_root: str | Path | None = None,
	sync_cli: str | None = None,
	record_importer=None,
	runner=None,
) -> dict:
	"""Draft the selected documents from one questionnaire PDF."""
	questionnaire_path = _resolved(questionnaire)
	templates = _resolved(templates_dir)
	if not questionnaire_path.is_file():
		return _outcome(
			"failed",
			f"Questionnaire not found: {questionnaire_path}",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=default_output_dir(questionnaire_path),
		)
	if not templates.is_dir():
		return _outcome(
			"failed",
			f"Template library not found: {templates}",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=default_output_dir(questionnaire_path),
		)
	output = _resolved(output_dir) if output_dir is not None else default_output_dir(questionnaire_path)
	client_dir = questionnaire_client_dir(questionnaire_path)
	if not no_sync:
		sync = dropbox_sync.check(
			client_dir or output.parent,
			root=sync_root,
			cli=sync_cli,
		)
		if not sync["ready"]:
			return _outcome(
				"needs_review",
				sync["message"],
				questionnaire=questionnaire_path,
				templates=templates,
				output_dir=output,
			)
	run_dir = _run_directory(run_root)
	import lily_cli

	importer = record_importer or lily_cli.import_questionnaire_path
	try:
		record_path = importer(questionnaire_path, run_dir / "record")
	except SystemExit as error:
		return _outcome(
			"failed",
			f"The questionnaire record could not be imported (exit {error.code}).",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
		)
	except (OSError, ValueError) as error:
		return _outcome(
			"failed",
			f"The questionnaire record could not be imported: {error}",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
		)
	try:
		record = json.loads(Path(record_path).read_text(encoding="utf-8-sig"))
	except (OSError, json.JSONDecodeError) as error:
		return _outcome(
			"failed",
			f"The imported client record is not readable: {error}",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
			record_path=Path(record_path),
		)
	if not isinstance(record, dict) or record.get("lily_type") != "client":
		return _outcome(
			"failed",
			f"The imported record is not a Lily client record: {record_path}",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
			record_path=Path(record_path),
		)
	try:
		selected = select_requirements(record, documents, clients, force=force)
	except ValueError as error:
		return _outcome(
			"needs_review",
			str(error),
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
			record_path=Path(record_path),
		)
	model = (
		agent_model
		or os.environ.get("LILY_AGENT_MODEL")
		or lily_settings.configured_agent_model()
		or ollama_agent.DEFAULT_MODEL
	)
	run = runner or run_draft_command
	if plan_only:
		rows = [
			_planned_row(record, row, output, force)
			for row in selected
		]
		ready = [row for row in rows if row["status"] == "ready"]
		filed = [row for row in rows if row["status"] == "filed"]
		held = [row for row in rows if row["status"] == "not_ready"]
		if ready:
			message = f"{len(ready)} document(s) are ready to draft"
			if filed:
				message += f"; {len(filed)} already filed"
			if held:
				message += f"; {len(held)} held for review"
			return _outcome(
				"ready_to_draft",
				message + ".",
				questionnaire=questionnaire_path,
				templates=templates,
				output_dir=output,
				run_dir=run_dir,
				record_path=Path(record_path),
				rows=rows,
			)
		if held:
			return _outcome(
				"needs_review",
				(
					f"{len(held)} document(s) are not ready to draft: "
					+ "; ".join(f"{row['filename']} ({row['message']})" for row in held)
				),
				questionnaire=questionnaire_path,
				templates=templates,
				output_dir=output,
				run_dir=run_dir,
				record_path=Path(record_path),
				rows=rows,
			)
		return _outcome(
			"complete",
			f"Every selected document already has a filed draft in {output}.",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
			record_path=Path(record_path),
			rows=rows,
		)
	rows = [
		_draft_one(
			questionnaire_path,
			templates,
			record,
			row,
			output,
			run_dir,
			position,
			model,
			timeout,
			guidance,
			force,
			run,
		)
		for position, row in enumerate(selected, start=1)
	]
	notes = write_review_notes(output, questionnaire_path, Path(record_path), rows, model)
	failed = [row for row in rows if row["status"] == "failed"]
	drafted = [row for row in rows if row["status"] == "drafted"]
	filed = [row for row in rows if row["status"] == "filed"]
	held = [row for row in rows if row["status"] == "not_ready"]
	if failed:
		return _outcome(
			"failed",
			(
				f"Drafted {len(drafted)} document(s); {len(failed)} failed: "
				+ "; ".join(f"{row['filename']} ({row['message']})" for row in failed)
			),
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
			record_path=Path(record_path),
			rows=rows,
			review_notes=notes,
		)
	if drafted:
		message = f"Drafted {len(drafted)} document(s)"
		if filed:
			message += f"; {len(filed)} already filed"
		if held:
			message += f"; {len(held)} held for review"
		return _outcome(
			"drafted",
			message + ".",
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
			record_path=Path(record_path),
			rows=rows,
			review_notes=notes,
		)
	if held:
		return _outcome(
			"needs_review",
			(
				f"{len(held)} document(s) are not ready to draft: "
				+ "; ".join(f"{row['filename']} ({row['message']})" for row in held)
			),
			questionnaire=questionnaire_path,
			templates=templates,
			output_dir=output,
			run_dir=run_dir,
			record_path=Path(record_path),
			rows=rows,
			review_notes=notes,
		)
	return _outcome(
		"complete",
		(
			f"Every selected document already has a filed draft in {output}."
			if filed
			else "The questionnaire's plan names no document to draft."
		),
		questionnaire=questionnaire_path,
		templates=templates,
		output_dir=output,
		run_dir=run_dir,
		record_path=Path(record_path),
		rows=rows,
		review_notes=notes,
	)
