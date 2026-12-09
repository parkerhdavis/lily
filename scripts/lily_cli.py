#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Agent-facing command line over Lily's client, template, and document primitives.

The tool layer is deliberately thin. It reads a client folder, its questionnaire
PDF, and the template library; inspects a `.docx` without the UI; extracts
normalized document text; applies minimal formatting-preserving edits; and
verifies the result.

Usage:
	scripts/lily config show|set <name> <value>
	scripts/lily draft --questionnaire <pdf> [--templates-dir <templates-dir>] [--document <name> ...] [--client <name> ...]
	scripts/lily client prepare --client-dir <client-dir> [--templates-dir <templates-dir>]
	scripts/lily client advance --client-dir <client-dir> [--templates-dir <templates-dir>] [--stage preparation|drafts]
	scripts/lily client draft --client-dir <client-dir> --templates-dir <templates-dir> [--stage preparation|drafts]
	scripts/lily client status <library-root> [--no-sync]
	scripts/lily client lifecycle <client-dir> [--no-sync]
	scripts/lily template inspect <template.docx>
	scripts/lily docx text <document.docx>
	scripts/lily docx diff <left.docx> <right.docx>
	scripts/lily docx edit --base <base.docx> --edits <edits.json> --output <candidate.docx> --report <report.json>
	scripts/lily docx fidelity --base <base.docx> --candidate <candidate.docx> --report <report.json>
	scripts/lily docx tracked --base <template.docx> --candidate <draft.docx> --output <review.docx>
	scripts/lily docx final --docx <draft.docx> --output <final.pdf>
	scripts/lily docx draft-agent --base <template.docx> --client-dir <client-dir> --output-dir <dir>
	scripts/lily questionnaire convert --questionnaire <pdf> [--templates-dir <templates-dir>]
	scripts/lily questionnaire convert --client-dir <client-dir> [--templates-dir <templates-dir>]
	scripts/lily questionnaire rebuild --client-dir <client-dir> [--templates-dir <templates-dir>]
	scripts/lily layout --docx <document.docx> --output-dir <dir>
	scripts/lily doctor [--strict]

Every command prints JSON unless the command is explicitly a text diff. Errors
go to stderr with a non-zero exit code so an agent can branch on them.
"""

import argparse
import copy
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from docx_utils import extract_document_text, is_variable_part, render_snapshot
import client_lifecycle
import docx_edit
import lily_settings
import track_changes

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

CLIENT_LILY_TYPES = {"client", None}
NON_CLIENT_LILY_TYPES = {"template-library", "questionnaire", "template-schema"}

PARTS_TO_INSPECT = (
	"word/document.xml",
	"word/header1.xml",
	"word/header2.xml",
	"word/header3.xml",
	"word/footer1.xml",
	"word/footer2.xml",
	"word/footer3.xml",
	"word/footnotes.xml",
	"word/endnotes.xml",
)


def fail(message: str, exit_code: int = 1) -> None:
	print(json.dumps({"error": message}, indent=2), file=sys.stderr)
	raise SystemExit(exit_code)


def read_json(path: Path) -> dict:
	try:
		return json.loads(path.read_text(encoding="utf-8-sig"))
	except FileNotFoundError:
		fail(f"File not found: {path}")
	except json.JSONDecodeError as error:
		fail(f"Invalid JSON in {path}: {error}")






def sdt_tag(sdt) -> str | None:
	tag = sdt.find(f"{W}sdtPr/{W}tag")
	if tag is None:
		return None
	return tag.get(f"{W}val")


def run_text(run, tags: list[str]) -> str:
	parts: list[str] = []
	for child in run:
		if child.tag == f"{W}t":
			parts.append(child.text or "")
		elif child.tag == f"{W}tab":
			parts.append("\t")
		elif child.tag == f"{W}br":
			parts.append("\n")
		elif child.tag == f"{W}sdt":
			tag = sdt_tag(child)
			if tag:
				parts.append(f"[[{tag}]]")
				tags.append(tag)
			else:
				parts.append("".join(node.text or "" for node in child.iter(f"{W}t")))
		elif child.tag == f"{W}drawing":
			parts.append("[drawing]")
	return "".join(parts)


def paragraph_text(paragraph) -> tuple[str, list[str]]:
	parts: list[str] = []
	tags: list[str] = []
	for child in paragraph:
		if child.tag == f"{W}r":
			parts.append(run_text(child, tags))
		elif child.tag == f"{W}sdt":
			tag = sdt_tag(child)
			if tag:
				parts.append(f"[[{tag}]]")
				tags.append(tag)
			else:
				parts.append("".join(node.text or "" for node in child.iter(f"{W}t")))
		elif child.tag == f"{W}hyperlink":
			parts.append("".join(node.text or "" for node in child.iter(f"{W}t")))
		elif child.tag == f"{W}bookmarkStart":
			name = child.get(f"{W}name", "")
			if name.startswith("lily:"):
				parts.append(f"[[{name}]]")
				tags.append(name)
		elif child.tag == f"{W}pPr":
			continue
		else:
			parts.append("".join(node.text or "" for node in child.iter(f"{W}t")))
	return "".join(parts), tags


def part_base_context(part_name: str) -> str:
	if part_name.startswith("word/header"):
		return "header"
	if part_name.startswith("word/footer"):
		return "footer"
	if part_name.startswith("word/footnotes"):
		return "footnotes"
	if part_name.startswith("word/endnotes"):
		return "endnotes"
	return "document"


def inspect_part(part_name: str, xml: bytes) -> dict:
	root = ET.fromstring(xml)
	paragraphs: list[dict] = []
	sdts: list[dict] = []
	base_context = part_base_context(part_name)

	def walk(element, context: str, paragraph_index: int | None) -> None:
		for child in element:
			next_context = context
			if child.tag == f"{W}tbl":
				next_context = f"{context}/table"
			elif child.tag == f"{W}txbxContent":
				next_context = f"{context}/textbox"

			if child.tag == f"{W}p":
				index = len(paragraphs)
				text, tags = paragraph_text(child)
				style = child.find(f"{W}pPr/{W}pStyle")
				paragraphs.append(
					{
						"index": index,
						"context": context,
						"style": style.get(f"{W}val") if style is not None else "",
						"text": text,
						"tags": tags,
					}
				)
				walk(child, next_context, index)
			elif child.tag == f"{W}sdt":
				tag = sdt_tag(child)
				if tag:
					sdts.append(
						{
							"tag": tag,
							"text": "".join(node.text or "" for node in child.iter(f"{W}t")),
							"paragraph": paragraph_index,
							"context": context,
						}
					)
				walk(child, next_context, paragraph_index)
			else:
				walk(child, next_context, paragraph_index)

	walk(root, base_context, None)
	return {"paragraphs": paragraphs, "sdts": sdts}




def command_config_show(args) -> None:
	try:
		settings = lily_settings.read_settings()
	except ValueError as error:
		fail(str(error))
	print(
		json.dumps(
			{
				"path": str(lily_settings.settings_path()),
				"settings": lily_settings.redacted_settings(settings),
			},
			indent=2,
		)
	)


def command_config_set(args) -> None:
	try:
		settings = lily_settings.read_settings()
	except ValueError as error:
		fail(str(error))
	value = args.value.strip()
	if args.name == "templates_dir":
		path = Path(value).expanduser()
		if not path.is_dir():
			fail(f"Template library not found: {path}")
		value = str(path.resolve())
	elif args.name == "ollama_api_key":
		if not value:
			fail("The Ollama Cloud key must not be empty.")
	elif args.name == "agent_model":
		if not value:
			fail("The agent model must not be empty.")
	settings[args.name] = value
	path = lily_settings.write_settings(settings)
	print(
		json.dumps(
			{
				"ok": True,
				"path": str(path),
				"settings": lily_settings.redacted_settings(settings),
			},
			indent=2,
		)
	)


def command_draft(args) -> None:
	import draft_workflow

	result = draft_workflow.draft(
		Path(args.questionnaire).expanduser(),
		resolve_templates_dir(args.templates_dir),
		documents=args.documents,
		clients=args.clients,
		output_dir=Path(args.output_dir).expanduser() if args.output_dir else None,
		guidance=[Path(value).expanduser() for value in (args.guidance or [])],
		agent_model=args.agent_model,
		timeout=args.timeout,
		run_root=Path(args.run_root).expanduser() if args.run_root else None,
		force=args.force,
		no_sync=args.no_sync,
		plan_only=args.plan,
	)
	print(json.dumps(result, indent=2))
	if result.get("status") not in {"drafted", "complete", "ready_to_draft"}:
		raise SystemExit(1)


def command_client_prepare(args) -> None:
	"""Generate or rebuild the client's current questionnaire from its source."""
	import client_workflow

	result = client_workflow.advance(
		Path(args.client_dir).expanduser(),
		resolve_templates_dir(args.templates_dir),
		agent_model=args.agent_model,
		timeout=args.timeout,
		run_root=Path(args.run_root).expanduser() if getattr(args, "run_root", None) else None,
		stage=client_lifecycle.PREPARATION_STAGE,
	)
	questionnaire = result.get("questionnaire") or {}
	summary = {
		"status": result.get("status"),
		"ok": result.get("ok"),
		"message": questionnaire.get("message") or result.get("message"),
		"client_dir": result.get("client_dir"),
		"templates_dir": result.get("templates_dir"),
		"run_dir": result.get("run_dir"),
		"questionnaire": questionnaire,
		"engagement_letter": result.get("documents") or [],
	}
	print(json.dumps(summary, indent=2))
	if result.get("status") not in {"ready_to_draft", "complete"}:
		raise SystemExit(1)


def command_client_advance(args) -> None:
	import client_workflow

	result = client_workflow.advance(
		Path(args.client_dir).expanduser(),
		resolve_templates_dir(args.templates_dir),
		agent_model=args.agent_model,
		timeout=args.timeout,
		stage=args.stage,
	)
	print(json.dumps(result, indent=2))
	if result.get("status") not in {"ready_to_draft", "complete"}:
		raise SystemExit(1)


def command_client_draft(args) -> None:
	import client_workflow

	result = client_workflow.draft(
		Path(args.client_dir).expanduser(),
		resolve_templates_dir(args.templates_dir),
		agent_model=args.agent_model,
		timeout=args.timeout,
		stage=args.stage,
	)
	print(json.dumps(result, indent=2))
	if result.get("status") not in {"drafted", "complete"}:
		raise SystemExit(1)


def command_client_status(args) -> None:
	import client_status

	root = Path(args.library_root).expanduser()
	if not root.is_dir():
		fail(f"Library root not found: {root}")
	report = client_status.scan_library(root, check_sync=not args.no_sync)
	print(json.dumps(report, indent=2))


def command_client_lifecycle(args) -> None:
	import client_status

	try:
		matter = client_status.inspect_client(
			Path(args.client_dir).expanduser(),
			check_sync=not args.no_sync,
		)
	except ValueError as error:
		fail(str(error))
	print(json.dumps(matter, indent=2))


def command_template_inspect(args) -> None:
	docx_path = Path(args.template).expanduser().resolve()
	if not docx_path.is_file():
		fail(f"Template not found: {docx_path}")

	with zipfile.ZipFile(docx_path) as archive:
		names = set(archive.namelist())
		parts = {}
		for part_name in PARTS_TO_INSPECT:
			if part_name not in names:
				continue
			parts[part_name] = inspect_part(part_name, archive.read(part_name))

	total_paragraphs = sum(len(part["paragraphs"]) for part in parts.values())
	total_sdts = sum(len(part["sdts"]) for part in parts.values())
	conditional_sdts = sum(
		1 for part in parts.values() for sdt in part["sdts"] if sdt["tag"].startswith("lily-cond:")
	)
	textbox_sdts = sum(
		1 for part in parts.values() for sdt in part["sdts"] if "textbox" in sdt["context"]
	)

	payload = {
		"file": str(docx_path),
		"parts": parts,
		"summary": {
			"parts": len(parts),
			"paragraphs": total_paragraphs,
			"sdts": total_sdts,
			"conditional_sdts": conditional_sdts,
			"textbox_sdts": textbox_sdts,
		},
	}
	print(json.dumps(payload, indent=2))


def parse_conditional_schema(entry: dict) -> dict:
	schema: dict[str, list] = {}
	for name, variable in entry.get("variables", {}).items():
		conditions = variable.get("conditions") or []
		condition = variable.get("condition")
		if conditions:
			schema[name] = conditions
		elif condition:
			schema[name] = [condition]
	return schema




def command_docx_text(args) -> None:
	docx_path = Path(args.document).expanduser().resolve()
	if not docx_path.is_file():
		fail(f"Document not found: {docx_path}")
	lines, meta = extract_document_text(docx_path)
	if args.json:
		print(json.dumps({"file": str(docx_path), "lines": lines, "meta": meta}, indent=2))
	else:
		print(render_snapshot(docx_path.name, "", lines, meta), end="")


def render_diff_snapshot(lines: list[str], meta: dict) -> str:
	header = [
		f"# Paragraphs: {meta['paragraphs']}",
		f"# Tables: {meta['tables']}",
		f"# Styles: {', '.join(meta['styles'])}",
		"# ---",
	]
	return "\n".join(header + lines) + "\n"


def command_docx_diff(args) -> None:
	left = Path(args.left).expanduser().resolve()
	right = Path(args.right).expanduser().resolve()
	for path in (left, right):
		if not path.is_file():
			fail(f"Document not found: {path}")
	left_lines, left_meta = extract_document_text(left)
	right_lines, right_meta = extract_document_text(right)
	left_snapshot = render_diff_snapshot(left_lines, left_meta)
	right_snapshot = render_diff_snapshot(right_lines, right_meta)
	diff = "".join(
		difflib.unified_diff(
			left_snapshot.splitlines(keepends=True),
			right_snapshot.splitlines(keepends=True),
			fromfile=str(left),
			tofile=str(right),
		)
	)
	if args.json:
		print(json.dumps({"equal": not diff, "diff": diff}, indent=2))
	else:
		print(diff, end="")
	if diff:
		raise SystemExit(1)


def command_docx_edit(args) -> None:
	base = Path(args.base).expanduser().resolve()
	edits = Path(args.edits).expanduser().resolve()
	output = Path(args.output).expanduser().resolve()
	report_path = Path(args.report).expanduser().resolve()
	for path in (base, edits):
		if not path.is_file():
			fail(f"File not found: {path}")
	try:
		report = docx_edit.apply_edits(base, output, edits)
		report_path.parent.mkdir(parents=True, exist_ok=True)
		report_path.write_text(json.dumps(report, indent=2) + "\n")
	except (ValueError, KeyError, json.JSONDecodeError, zipfile.BadZipFile) as error:
		fail(str(error))
	print(json.dumps({"output": str(output), "report": str(report_path), "fidelity": report["fidelity"]}, indent=2))


def command_docx_fidelity(args) -> None:
	base = Path(args.base).expanduser().resolve()
	candidate = Path(args.candidate).expanduser().resolve()
	report_path = Path(args.report).expanduser().resolve()
	for path in (base, candidate, report_path):
		if not path.is_file():
			fail(f"File not found: {path}")
	result = docx_edit.check_fidelity(base, candidate, report_path)
	print(json.dumps(result, indent=2))
	if not result["ok"]:
		raise SystemExit(1)


def command_docx_tracked(args) -> None:
	base = Path(args.base).expanduser().resolve()
	candidate = Path(args.candidate).expanduser().resolve()
	output = Path(args.output).expanduser().resolve()
	report_path = (
		Path(args.report).expanduser().resolve() if args.report else output.with_suffix(".json")
	)
	for path in (base, candidate):
		if not path.is_file():
			fail(f"File not found: {path}")
	try:
		report = track_changes.build_tracked(base, candidate, output, args.author, args.date)
		report_path.parent.mkdir(parents=True, exist_ok=True)
		report_path.write_text(json.dumps(report, indent=2) + "\n")
	except (ValueError, KeyError, zipfile.BadZipFile) as error:
		fail(str(error))
	summary = {
		"output": str(output),
		"report": str(report_path),
		"parts": report["parts"],
		"unrevised_parts": report["unrevised_parts"],
		"verification": report["verification"],
	}
	print(json.dumps(summary, indent=2))


def command_docx_final(args) -> None:
	"""Accept tracked changes and render a signature-ready PDF."""
	import questionnaire_agent

	docx_path = Path(args.docx).expanduser().resolve()
	output = Path(args.output).expanduser().resolve()
	if not docx_path.is_file():
		fail(f"Document not found: {docx_path}")
	if output.suffix.lower() != ".pdf":
		fail("The final output must be a .pdf")
	if output.resolve() == docx_path.resolve():
		fail("The draft and the final PDF must be different files")
	output.parent.mkdir(parents=True, exist_ok=True)
	try:
		entries = docx_edit.read_entries(docx_path)
	except (OSError, zipfile.BadZipFile) as error:
		fail(f"{docx_path} is not a readable DOCX: {error}")
	revised = False
	clean_entries = []
	for info, data in entries:
		if not info.filename.startswith("word/") or not info.filename.endswith(".xml"):
			clean_entries.append((info, data))
			continue
		if not is_variable_part(info.filename):
			clean_entries.append((info, data))
			continue
		try:
			xml = data.decode("utf-8")
		except UnicodeDecodeError:
			clean_entries.append((info, data))
			continue
		if "<w:ins " not in xml and "<w:del " not in xml:
			clean_entries.append((info, data))
			continue
		accepted = track_changes.accept_changes(xml)
		try:
			ET.fromstring(accepted)
		except ET.ParseError as error:
			fail(f"Accepting the changes in {info.filename} produced invalid XML: {error}")
		clean_entries.append((info, accepted.encode("utf-8")))
		revised = True
	try:
		with tempfile.TemporaryDirectory(prefix=".lily-final-", dir=output.parent) as temporary:
			work = Path(temporary)
			if revised:
				source = work / f"{docx_path.stem} (clean).docx"
				docx_edit.write_entries(source, clean_entries)
			else:
				source = docx_path
			pdf = questionnaire_agent.convert_docx_to_pdf(source, work, strict=True)
			os.replace(pdf, output)
	except questionnaire_agent.QuestionnaireError as error:
		fail(str(error))
	except (OSError, ValueError) as error:
		fail(f"The final PDF could not be written: {error}")
	print(
		json.dumps(
			{
				"ok": True,
				"docx": str(docx_path),
				"pdf": str(output),
				"accepted_changes": revised,
			},
			indent=2,
		)
	)


def import_questionnaire_path(questionnaire: Path, output_dir: Path) -> Path:
	"""Derive a client record from one completed questionnaire PDF."""
	questionnaire = Path(questionnaire).expanduser().resolve()
	if not questionnaire.is_file():
		fail(f"Questionnaire not found: {questionnaire}")
	binary = resolve_render_binary()
	if not binary.is_file():
		fail(
			f"lily-render not found: {binary}\n"
			"Build it with: cargo build --bin lily-render (from apps/desktop/backend)"
		)
	result = subprocess.run(
		[str(binary), "--questionnaire", str(questionnaire)], capture_output=True, text=True
	)
	if result.returncode != 0:
		fail(result.stderr.strip() or f"lily-render exited {result.returncode}")
	try:
		record = json.loads(result.stdout)
	except json.JSONDecodeError as error:
		fail(f"lily-render printed no client record for {questionnaire}: {error}")
	if not isinstance(record, dict) or record.get("lily_type") != "client":
		fail(f"lily-render printed an unusable client record for {questionnaire}")
	path = output_dir / "client-record.lily"
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(record, indent=2) + "\n")
	return path


def import_questionnaire_record(client_dir: Path, output_dir: Path) -> Path:
	"""Derive the client record from the preparation step's current questionnaire."""
	current = client_lifecycle.current_questionnaire(client_dir)
	questionnaire = current.path
	if questionnaire is None:
		fail(
			current.problem
			or f"No current questionnaire in {client_dir / client_lifecycle.PREPARATION_DIR}; "
			"the drafting run imports the completed questionnaire"
		)
	return import_questionnaire_path(questionnaire, output_dir)


def command_docx_draft_agent(args) -> None:
	base = Path(args.base).expanduser().resolve()
	client_dir = Path(args.client_dir).expanduser().resolve()
	output_dir = Path(args.output_dir).expanduser().resolve()
	guidance = [Path(value).expanduser().resolve() for value in (args.guidance or [])]
	for path in (base, client_dir, *guidance):
		if not path.exists():
			fail(f"Path not found: {path}")
	base_hash = docx_edit.sha256(base.read_bytes())
	output_dir.mkdir(parents=True, exist_ok=True)
	candidate = output_dir / "candidate.docx"
	edit_report = output_dir / "edit-report.json"
	edits_path = output_dir / "edits.json"
	flags_path = output_dir / "flags.json"
	summary_path = output_dir / "summary.md"
	review_path = output_dir / "review.json"
	for path in (candidate, edit_report, edits_path, flags_path, summary_path, review_path):
		if path.exists():
			path.unlink()

	from ollama_agent import API_URL, DEFAULT_MODEL, run_ollama_agent

	client_path = import_questionnaire_record(client_dir, output_dir)
	client_hash = docx_edit.sha256(client_path.read_bytes())
	agent_command = API_URL
	agent_model = args.agent_model or DEFAULT_MODEL
	try:
		prompt = run_ollama_agent(
			base,
			client_path,
			guidance,
			output_dir,
			agent_model,
			args.timeout,
			render_pdf_pages,
		)
	except (ValueError, KeyError, json.JSONDecodeError) as error:
		fail(str(error))
	if docx_edit.sha256(base.read_bytes()) != base_hash:
		fail("The drafting agent modified the base document")
	if docx_edit.sha256(client_path.read_bytes()) != client_hash:
		fail("The drafting agent modified the client record")
	for path in (edits_path, candidate, edit_report, flags_path, summary_path, review_path):
		if not path.is_file():
			fail(f"Drafting agent did not produce {path.name}")

	verified = output_dir / "verified-candidate.docx"
	verified_report_path = output_dir / "verified-edit-report.json"
	try:
		verified_report = docx_edit.apply_edits(base, verified, edits_path)
		verified_report_path.write_text(json.dumps(verified_report, indent=2) + "\n")
	except (ValueError, KeyError, json.JSONDecodeError, zipfile.BadZipFile) as error:
		fail(f"The final edit script did not verify: {error}")
	candidate_hash = docx_edit.sha256(candidate.read_bytes())
	if candidate_hash != verified_report["candidate_sha256"]:
		fail("The reviewed candidate is not byte-identical to an independent application of its edit script")
	try:
		review = read_json(review_path)
		flags = read_json(flags_path)
	except json.JSONDecodeError as error:
		fail(f"Agent review output is not valid JSON: {error}")
	if review.get("lily_type") != "docx-agent-review" or review.get("version") != 1:
		fail("review.json must be docx-agent-review version 1")
	if review.get("candidate_sha256") != candidate_hash:
		fail("The agent reviewed a different candidate hash")
	if not isinstance(flags, list) or not all(isinstance(flag, dict) for flag in flags):
		fail("flags.json must be an array of objects")
	layout = render_pdf_pages(verified, output_dir / "verified-pages", args.dpi)
	expected_pages = [Path(image).name for image in layout["images"]]
	if review.get("reviewed_pages") != expected_pages:
		fail("The agent's reviewed_pages does not cover every final page in order")
	fidelity = docx_edit.check_fidelity(base, verified, verified_report_path)
	if not fidelity["ok"]:
		fail("The verified candidate failed formatting fidelity: " + "; ".join(fidelity["errors"]))
	# Every draft carries the revision copy an attorney reviews it against, so
	# a bundle without one is not a finished draft.
	review_copy = output_dir / "review-copy.docx"
	review_copy_report_path = output_dir / "review-copy.json"
	try:
		review_copy_report = track_changes.build_tracked(base, verified, review_copy)
	except (ValueError, KeyError, zipfile.BadZipFile) as error:
		fail(f"The revision copy could not be built: {error}")
	review_copy_report_path.write_text(json.dumps(review_copy_report, indent=2) + "\n")
	approvable = (
		review.get("content_reviewed") is True
		and review.get("formatting_reviewed") is True
		and not any(flag.get("severity") in {"error", "gap"} for flag in flags)
	)
	result = {
		"candidate": str(verified),
		"edit_report": str(verified_report_path),
		"review": str(review_path),
		"review_copy": str(review_copy),
		"review_copy_report": str(review_copy_report_path),
		"review_copy_sha256": docx_edit.sha256(review_copy.read_bytes()),
		"flags": flags,
		"summary": summary_path.read_text(),
		"layout": layout,
		"candidate_sha256": candidate_hash,
		"approvable": approvable,
		"agent": {
			"command": agent_command,
			"model": agent_model,
			"prompt_sha256": docx_edit.sha256(prompt),
		},
	}
	(output_dir / "draft-result.json").write_text(json.dumps(result, indent=2) + "\n")
	print(json.dumps(result, indent=2))


def resolve_templates_dir(value: str | None) -> Path:
	"""The explicit template library, or the one Lily's settings names."""
	candidate = (
		Path(value).expanduser()
		if value
		else lily_settings.configured_templates_dir()
	)
	if candidate is None:
		fail(
			"No template library is configured. Pass --templates-dir, or set "
			f"templates_dir in Lily's Settings ({lily_settings.settings_path()})."
		)
	candidate = candidate.resolve()
	if not candidate.is_dir():
		fail(f"Template library not found: {candidate}")
	return candidate


def resolve_render_binary() -> Path:
	override = os.environ.get("LILY_RENDER_BIN")
	if override:
		return Path(override).expanduser().resolve()
	local = REPO_ROOT / "target" / "debug" / "lily-render"
	if local.is_file():
		return local
	# A worktree is a checkout without the main clone's build artifacts. Use
	# the main checkout's binary when the worktree has not been built.
	if REPO_ROOT.parent.name == ".worktrees":
		main = REPO_ROOT.parent.parent / "target" / "debug" / "lily-render"
		if main.is_file():
			return main
	return local






def lookup_variable(variables: dict, name: str):
	if name in variables:
		return variables[name]
	lowered = name.lower()
	for key, value in variables.items():
		if key.lower() == lowered:
			return value
	return None


def condition_variables(condition) -> set[str]:
	if not isinstance(condition, dict):
		return set()
	names: set[str] = set()
	for key in ("eq", "neq"):
		pair = condition.get(key)
		if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str):
			names.add(pair[0])
	includes = condition.get("includes")
	if isinstance(includes, list) and len(includes) == 2 and isinstance(includes[0], str):
		names.add(includes[0])
	for key in ("and", "or"):
		for child in condition.get(key) or []:
			names |= condition_variables(child)
	if "not" in condition:
		names |= condition_variables(condition["not"])
	if isinstance(condition.get("exists"), str):
		names.add(condition["exists"])
	return names


def evaluate_condition(condition, variables: dict, lists: dict, roles: dict | None = None):
	if isinstance(condition, bool):
		return condition
	if not isinstance(condition, dict):
		return None
	if "eq" in condition or "neq" in condition:
		key = "eq" if "eq" in condition else "neq"
		pair = condition.get(key)
		if not isinstance(pair, list) or len(pair) != 2:
			return None
		name, expected = pair
		actual = lookup_variable(variables, name)
		if actual is None:
			return None
		if isinstance(expected, bool):
			result = (str(actual).strip().lower() == "true") == expected
		elif isinstance(expected, (int, float)):
			try:
				result = float(actual) == float(expected)
			except (TypeError, ValueError):
				return None
		else:
			result = str(actual) == str(expected)
		return result if key == "eq" else not result
	if "includes" in condition:
		pair = condition.get("includes")
		if not isinstance(pair, list) or len(pair) != 2:
			return None
		name, needle = pair
		return str(needle) in lists.get(name, [])
	if "and" in condition:
		results = [
			evaluate_condition(child, variables, lists, roles)
			for child in condition.get("and") or []
		]
		if any(result is False for result in results):
			return False
		return None if any(result is None for result in results) else True
	if "or" in condition:
		results = [
			evaluate_condition(child, variables, lists, roles)
			for child in condition.get("or") or []
		]
		if any(result is True for result in results):
			return True
		return None if any(result is None for result in results) else False
	if "not" in condition:
		result = evaluate_condition(condition["not"], variables, lists, roles)
		return None if result is None else not result
	if isinstance(condition.get("exists"), str):
		value = lookup_variable(variables, condition["exists"])
		return bool(value) if value is not None else False
	if isinstance(condition.get("has_role"), str):
		return bool((roles or {}).get(condition["has_role"]))
	return None






def computed_slot(name: str) -> bool:
	return (
		name.startswith("Settlor ")
		or name == "And Spouse Name"
		or "Co-" in name
		or name.endswith(" And Name")
		or name.endswith(" And Phone")
		or name.endswith(" Title")
		or name.endswith(" Verb")
	)












def document_diff(left: Path, right: Path) -> str:
	left_lines, left_meta = extract_document_text(left)
	right_lines, right_meta = extract_document_text(right)
	return "".join(
		difflib.unified_diff(
			render_diff_snapshot(left_lines, left_meta).splitlines(keepends=True),
			render_diff_snapshot(right_lines, right_meta).splitlines(keepends=True),
			fromfile=str(left),
			tofile=str(right),
		)
	)




def render_pdf_pages(docx_path: Path, output_dir: Path, dpi: int) -> dict:
	import questionnaire_agent

	output_dir.mkdir(parents=True, exist_ok=True)
	pdftoppm = shutil.which("pdftoppm")
	if not pdftoppm:
		fail("pdftoppm is not on PATH")
	try:
		pdf_path = questionnaire_agent.convert_docx_to_pdf(docx_path, output_dir)
	except questionnaire_agent.QuestionnaireError as error:
		fail(str(error))
	for old in output_dir.glob("page-*.png"):
		old.unlink()
	prefix = output_dir / "page"
	render = subprocess.run(
		[pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)],
		capture_output=True,
		text=True,
	)
	if render.returncode != 0:
		fail(render.stderr.strip() or f"pdftoppm exited {render.returncode}")
	images = sorted(
		output_dir.glob("page-*.png"),
		key=lambda path: int(path.stem.rsplit("-", 1)[-1]),
	)
	return {
		"docx": str(docx_path),
		"pdf": str(pdf_path),
		"pages": len(images),
		"images": [str(path) for path in images],
	}








def command_layout(args) -> None:
	docx_path = Path(args.docx).expanduser().resolve()
	if not docx_path.is_file():
		fail(f"Document not found: {docx_path}")
	output_dir = Path(args.output_dir).expanduser().resolve()
	report = render_pdf_pages(docx_path, output_dir, args.dpi)
	if args.json:
		print(json.dumps(report, indent=2))
	else:
		print(f"Rendered {report['pages']} page(s) from {docx_path.name}")
		print(f"PDF: {report['pdf']}")
		for image in report["images"]:
			print(image)






def command_doctor(args) -> None:
	import questionnaire_agent

	render_binary = resolve_render_binary()
	configured = lily_settings.configured_templates_dir()
	templates = (
		configured.expanduser()
		if configured is not None
		else Path("~/Carelaw/carelaw-lily/Templates").expanduser()
	)
	form = templates / "00 - Questionnaire" / "Estate Planning Questionnaire.pdf"
	wordcraft = questionnaire_agent.wordcraft_binary()
	libreoffice = questionnaire_agent.libreoffice_binary()
	converter = wordcraft or libreoffice
	settings_path = lily_settings.settings_path()
	key_source = lily_settings.api_key_source()

	checks = {
		"python": {"version": sys.version.split()[0], "ok": sys.version_info >= (3, 10)},
		"lily_render": {"path": str(render_binary), "ok": render_binary.is_file()},
		"settings": {"path": str(settings_path), "ok": settings_path.is_file()},
		"templates": {"path": str(templates), "ok": templates.is_dir()},
		"questionnaire_form": {"path": str(form), "ok": form.is_file()},
		"ollama_api_key": {
			"source": key_source,
			"ok": key_source != "missing",
			"message": (
				"Set OLLAMA_API_KEY, save it in Lily's Settings, or run "
				"`scripts/lily config set ollama_api_key`."
				if key_source == "missing"
				else ""
			),
		},
		"pdf_converter": {
			"path": converter,
			"backend": "wordcraft" if wordcraft else "libreoffice" if libreoffice else "",
			"ok": bool(converter),
		},
	}
	print(json.dumps({"checks": checks}, indent=2))
	if args.strict and not all(check.get("ok") for check in checks.values()):
		raise SystemExit(1)


def client_dir_for_questionnaire(questionnaire: Path | None) -> Path | None:
	"""The nearest client folder around a questionnaire, by its own markers."""
	if questionnaire is None:
		return None
	return client_lifecycle.client_dir_for_path(questionnaire)


def command_questionnaire_convert(args) -> None:
	import questionnaire_agent

	questionnaire = (
		Path(args.questionnaire).expanduser()
		if getattr(args, "questionnaire", None)
		else None
	)
	client_dir = (
		Path(args.client_dir).expanduser()
		if getattr(args, "client_dir", None)
		else client_dir_for_questionnaire(questionnaire)
	)
	if client_dir is None:
		fail(
			"Name --client-dir, or put the questionnaire inside a client folder "
			"with its lifecycle folders or questionnaire working files."
		)
	result = questionnaire_agent.convert(
		client_dir,
		resolve_templates_dir(args.templates_dir),
		source=questionnaire,
		agent_model=args.agent_model,
		timeout=args.timeout,
		run_root=Path(args.run_root).expanduser() if getattr(args, "run_root", None) else None,
	)
	print(json.dumps(result, indent=2))
	if result.get("status") != "converted" or not result.get("ok"):
		raise SystemExit(1)


def command_questionnaire_rebuild(args) -> None:
	import questionnaire_agent

	result = questionnaire_agent.rebuild(
		Path(args.client_dir),
		resolve_templates_dir(args.templates_dir),
	)
	print(json.dumps(result, indent=2))
	if result.get("status") != "converted" or not result.get("ok"):
		raise SystemExit(1)


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(
		prog="lily",
		description="Agent-facing CLI over Lily's client, template, and document primitives.",
	)
	subparsers = parser.add_subparsers(dest="command", required=True)

	config = subparsers.add_parser(
		"config", help="Show or change Lily's shared settings"
	)
	config_sub = config.add_subparsers(dest="config_command", required=True)
	config_show = config_sub.add_parser(
		"show", help="Print the settings path and every setting, with secrets redacted"
	)
	config_show.set_defaults(func=command_config_show)
	config_set = config_sub.add_parser(
		"set", help="Set templates_dir, ollama_api_key, or agent_model"
	)
	config_set.add_argument(
		"name",
		choices=["templates_dir", "ollama_api_key", "agent_model"],
	)
	config_set.add_argument("value")
	config_set.set_defaults(func=command_config_set)

	draft = subparsers.add_parser(
		"draft",
		help="Draft selected documents from one questionnaire PDF, without the lifecycle",
	)
	draft.add_argument("--questionnaire", required=True, help="The completed questionnaire PDF")
	draft.add_argument("--templates-dir", help="The template library; defaults to Lily's Settings")
	draft.add_argument(
		"--document",
		action="append",
		dest="documents",
		help=(
			"A document to draft, by the name the plan uses (for example, "
			"'Pour Over Will' or 'Living Will'); repeat for more. Omit to draft "
			"every review document the questionnaire calls for."
		),
	)
	draft.add_argument(
		"--client",
		action="append",
		dest="clients",
		help=(
			"Client A, Client B, or a client name; repeat for more. Omit to "
			"draft each per-client document for every client the record names."
		),
	)
	draft.add_argument(
		"--output-dir",
		help=(
			"Where the (draft) DOCX files go. Defaults to the client folder's "
			"3 - Drafts when the questionnaire is inside one."
		),
	)
	draft.add_argument(
		"--guidance",
		action="append",
		help="Additional written guidance; repeat for multiple files",
	)
	draft.add_argument("--agent-model", default=os.environ.get("LILY_AGENT_MODEL"))
	draft.add_argument("--timeout", type=int, default=1800)
	draft.add_argument(
		"--run-root",
		help="Where to keep the importing and drafting bundles; defaults to .tmp/draft",
	)
	draft.add_argument(
		"--plan",
		action="store_true",
		help="Import the questionnaire and print the selected documents without drafting",
	)
	draft.add_argument(
		"--force",
		action="store_true",
		help="Draft even when a filed copy exists or the record marks the document not ready",
	)
	draft.add_argument(
		"--no-sync",
		action="store_true",
		help="Skip the Dropbox check",
	)
	draft.set_defaults(func=command_draft)

	client = subparsers.add_parser("client", help="Inspect a client folder")
	client_sub = client.add_subparsers(dest="client_command", required=True)
	client_prepare = client_sub.add_parser(
		"prepare",
		help="Generate or rebuild the client's current questionnaire from its source materials",
	)
	client_prepare.add_argument("--client-dir", required=True, help="The client folder")
	client_prepare.add_argument(
		"--templates-dir",
		help="The template library; defaults to Lily's Settings",
	)
	client_prepare.add_argument("--agent-model", default=os.environ.get("LILY_AGENT_MODEL"))
	client_prepare.add_argument("--timeout", type=int, default=1800)
	client_prepare.add_argument(
		"--run-root",
		help="Where to keep the conversion bundle; defaults to .tmp/client-advance",
	)
	client_prepare.set_defaults(func=command_client_prepare)

	client_advance = client_sub.add_parser(
		"advance",
		help="Prepare a client folder and plan its documents without drafting",
	)
	client_advance.add_argument("--client-dir", required=True, help="The client folder")
	client_advance.add_argument("--templates-dir", help="The template library; defaults to Lily's Settings")
	client_advance.add_argument("--agent-model", default=os.environ.get("LILY_AGENT_MODEL"))
	client_advance.add_argument("--timeout", type=int, default=1800)
	client_advance.add_argument(
		"--stage",
		choices=["preparation", "drafts"],
		default="drafts",
		help="Which document stage to plan: the engagement letter or the review drafts",
	)
	client_advance.set_defaults(func=command_client_advance)

	client_draft = client_sub.add_parser(
		"draft",
		help="Prepare a client folder, then deliberately draft its ready documents",
	)
	client_draft.add_argument("--client-dir", required=True, help="The client folder")
	client_draft.add_argument("--templates-dir", help="The template library; defaults to Lily's Settings")
	client_draft.add_argument("--agent-model", default=os.environ.get("LILY_AGENT_MODEL"))
	client_draft.add_argument("--timeout", type=int, default=1800)
	client_draft.add_argument(
		"--stage",
		choices=["preparation", "drafts"],
		default="drafts",
		help="Which document stage to draft: the engagement letter or the review drafts",
	)
	client_draft.set_defaults(func=command_client_draft)

	client_status_command = client_sub.add_parser(
		"status",
		help="Report every client folder's readiness under a library root",
	)
	client_status_command.add_argument("library_root", help="The library root to scan")
	client_status_command.add_argument(
		"--no-sync",
		action="store_true",
		help="Skip the Dropbox check; every matter reports not_checked",
	)
	client_status_command.set_defaults(func=command_client_status)

	client_lifecycle = client_sub.add_parser(
		"lifecycle",
		help="Report one client folder's lifecycle steps and available action",
	)
	client_lifecycle.add_argument("client_dir", help="The client folder")
	client_lifecycle.add_argument(
		"--no-sync",
		action="store_true",
		help="Skip the Dropbox check",
	)
	client_lifecycle.set_defaults(func=command_client_lifecycle)

	template = subparsers.add_parser("template", help="Inspect templates")
	template_sub = template.add_subparsers(dest="template_command", required=True)
	template_inspect = template_sub.add_parser(
		"inspect", help="Print every paragraph and SDT, including headers, footers, and text boxes"
	)
	template_inspect.add_argument("template")
	template_inspect.set_defaults(func=command_template_inspect)

	docx = subparsers.add_parser("docx", help="Read and compare document text")
	docx_sub = docx.add_subparsers(dest="docx_command", required=True)
	docx_text = docx_sub.add_parser("text", help="Print normalized document text and paragraph styles")
	docx_text.add_argument("document")
	docx_text.add_argument("--json", action="store_true", help="Print JSON instead of plain text")
	docx_text.set_defaults(func=command_docx_text)

	docx_diff = docx_sub.add_parser("diff", help="Diff two documents by normalized text and styles")
	docx_diff.add_argument("left")
	docx_diff.add_argument("right")
	docx_diff.add_argument("--json", action="store_true", help="Print JSON instead of a unified diff")
	docx_diff.set_defaults(func=command_docx_diff)

	docx_edit_command = docx_sub.add_parser(
		"edit", help="Apply minimal text and paragraph edits to a copied DOCX"
	)
	docx_edit_command.add_argument("--base", required=True, help="Original template or document")
	docx_edit_command.add_argument("--edits", required=True, help="docx-edit-script JSON")
	docx_edit_command.add_argument("--output", required=True, help="Candidate .docx path")
	docx_edit_command.add_argument("--report", required=True, help="Edit and fidelity report JSON")
	docx_edit_command.set_defaults(func=command_docx_edit)

	docx_fidelity = docx_sub.add_parser(
		"fidelity", help="Verify that a candidate preserves the base document's formatting"
	)
	docx_fidelity.add_argument("--base", required=True, help="Original template or document")
	docx_fidelity.add_argument("--candidate", required=True, help="Edited candidate .docx")
	docx_fidelity.add_argument("--report", required=True, help="Report produced by docx edit")
	docx_fidelity.set_defaults(func=command_docx_fidelity)

	docx_tracked = docx_sub.add_parser(
		"tracked", help="Build a tracked-changes review copy of a drafted DOCX"
	)
	docx_tracked.add_argument("--base", required=True, help="Template the draft was made from")
	docx_tracked.add_argument("--candidate", required=True, help="Finished client draft")
	docx_tracked.add_argument("--output", required=True, help="Revision copy to write")
	docx_tracked.add_argument(
		"--report", help="Revision report JSON; defaults to the output name with .json"
	)
	docx_tracked.add_argument(
		"--author", default=track_changes.DEFAULT_AUTHOR, help="Name shown on every revision"
	)
	docx_tracked.add_argument(
		"--date", default=None, help="Revision timestamp; defaults to now in UTC"
	)
	docx_tracked.set_defaults(func=command_docx_tracked)

	docx_final = docx_sub.add_parser(
		"final", help="Accept tracked changes and render a signature-ready PDF"
	)
	docx_final.add_argument("--docx", required=True, help="Reviewed draft DOCX")
	docx_final.add_argument("--output", required=True, help="Final PDF to write")
	docx_final.set_defaults(func=command_docx_final)

	docx_draft_agent = docx_sub.add_parser(
		"draft-agent", help="Draft and visually review a copied DOCX with an agent"
	)
	docx_draft_agent.add_argument("--base", required=True, help="Template or existing DOCX to copy")
	docx_draft_agent.add_argument(
		"--client-dir",
		required=True,
		help="Client folder whose preparation step holds Questionnaire.pdf",
	)
	docx_draft_agent.add_argument("--output-dir", required=True, help="Candidate and review bundle directory")
	docx_draft_agent.add_argument(
		"--guidance", action="append", help="Written drafting guidance; repeat for multiple files"
	)
	docx_draft_agent.add_argument("--agent-model", default=os.environ.get("LILY_AGENT_MODEL"))
	docx_draft_agent.add_argument("--timeout", type=int, default=1800)
	docx_draft_agent.add_argument("--dpi", type=int, default=110)
	docx_draft_agent.set_defaults(func=command_docx_draft_agent)

	questionnaire = subparsers.add_parser(
		"questionnaire", help="Convert an old questionnaire or rebuild from edited answers"
	)
	questionnaire_sub = questionnaire.add_subparsers(dest="questionnaire_command", required=True)
	questionnaire_convert = questionnaire_sub.add_parser(
		"convert", help="Read the folder's old questionnaire into the current form"
	)
	questionnaire_convert.add_argument(
		"--client-dir",
		help=(
			"Client folder holding the old questionnaire and receiving the current "
			"form. Inferred from the questionnaire's nearest client folder."
		),
	)
	questionnaire_convert.add_argument(
		"--questionnaire",
		help="The old questionnaire PDF or DOCX to convert, instead of the folder's recommended form",
	)
	questionnaire_convert.add_argument(
		"--templates-dir",
		help="Template library holding 00 - Questionnaire; defaults to Lily's Settings",
	)
	questionnaire_convert.add_argument("--agent-model", default=os.environ.get("LILY_AGENT_MODEL"))
	questionnaire_convert.add_argument("--timeout", type=int, default=1800)
	questionnaire_convert.add_argument(
		"--run-root",
		help="Where to keep the conversion bundle; defaults to .tmp/questionnaire",
	)
	questionnaire_convert.set_defaults(func=command_questionnaire_convert)

	questionnaire_rebuild = questionnaire_sub.add_parser(
		"rebuild",
		help="Build Questionnaire.pdf from the preparation step's answers and regenerate the report",
	)
	questionnaire_rebuild.add_argument(
		"--client-dir",
		required=True,
		help="Client folder whose preparation step holds Questionnaire Answers.json",
	)
	questionnaire_rebuild.add_argument(
		"--templates-dir",
		help="Template library holding 00 - Questionnaire; defaults to Lily's Settings",
	)
	questionnaire_rebuild.set_defaults(func=command_questionnaire_rebuild)

	layout = subparsers.add_parser(
		"layout", help="Render a document to PDF pages for layout review"
	)
	layout.add_argument("--docx", required=True, help="Document to render")
	layout.add_argument(
		"--output-dir", required=True, help="Directory for the PDF and page images"
	)
	layout.add_argument("--dpi", type=int, default=80, help="Page image resolution")
	layout.add_argument("--json", action="store_true", help="Print the render report as JSON")
	layout.set_defaults(func=command_layout)

	doctor = subparsers.add_parser("doctor", help="Check the tool layer's environment")
	doctor.add_argument("--strict", action="store_true", help="Exit non-zero if a check fails")
	doctor.set_defaults(func=command_doctor)

	return parser


def main() -> None:
	parser = build_parser()
	args = parser.parse_args()
	args.func(args)


if __name__ == "__main__":
	main()
