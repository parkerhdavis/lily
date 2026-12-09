# SPDX-License-Identifier: AGPL-3.0-or-later
"""Direct Ollama Cloud tool-calling drafting and visual review for copied DOCX files.

The editor drafts through OpenAI-compatible function calls: every edit tool
applies exactly one operation to the current candidate through docx_edit, so a
rejected call is corrected on its own instead of by regenerating a whole
script. The accumulated operations stay a reproducible docx-edit-script
version 1, and a fresh reviewer inspects every rendered page before it submits
its review through a tool call.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import docx_edit
import lily_settings
from docx_utils import extract_document_text, read_docx_xml_parts

API_URL = "https://ollama.com/v1/chat/completions"
DEFAULT_MODEL = "deepseek-v4.1-flash:1017#low"
DEFAULT_REASONING_EFFORT = "low"
DRAFT_MAX_TOKENS = 8192
REVIEW_MAX_TOKENS = 8192
MAX_DRAFT_ITERATIONS = 32
MAX_REVIEW_ROUNDS = 2
MAX_REVIEW_ITERATIONS = 3
MAX_CORRECTIONS = 2
SNIPPET_DIRECTORY_SUFFIX = " Snippets"
CLIENT_FIELDS = ("variables", "contacts", "contact_bindings", "co_client", "client_roles")
IDENTIFIER_FIELDS = ("id", "contact_id")
SEVERITIES = {"error", "gap", "warning", "info"}

SYSTEM_PROMPT = """You are Lily's document editor. You edit a copy of a legal template one tool call at a time. Use only the client facts, template text, and written guidance in this conversation; never invent legal text or a client fact. Every client or contact person's name must be uppercase wherever you insert it, including body text, approved snippets, headers, footers, and signing blocks.

Every find string and anchor must be copied verbatim from the template text or from a read_candidate result. Call read_candidate when you need the exact text of a paragraph, a para_id, or a part name. Approved snippets live in the snippet library beside the base document: read_snippet without a name lists it, and read_snippet with a name shows its paragraphs.

replace_text changes only Word text nodes, so the surrounding run and paragraph formatting is preserved. Replace client placeholders in headers and footers as well as the body, naming those parts explicitly. Set expected to the exact number of occurrences in the current candidate, or "all". Use an empty replacement to clear a sample execution date or witness name; the template already contains its signing blanks and tab stops, so never insert underscore runs. A signing field that is already blank needs no operation. Notary identity and commission are fixed template content: preserve exactly `Julie Davis Ratner, Notary Public` and `My commission expires: April 16, 2028`; never clear, substitute, or uppercase them. Use within to limit a replacement to the paragraph that contains that text.

delete_range removes whole body paragraphs, including both anchors. Omit end to remove one paragraph. empty_before with a unique following anchor selects one immediately preceding empty body paragraph, which is how a stray layout blank is removed.

insert_snippet inserts whole paragraphs from an approved snippet after a unique body-paragraph anchor. snippet_start and snippet_end select part of a snippet with the same selector shapes. A later replacement cannot target text an inserted snippet added, because the recorded script applies every text replacement before its inserts, so choose the right snippet rather than editing one after inserting it.

Ordered people lists are never capped. Assignment chains and rosters of children, beneficiaries, recipients, grantors, grantees, or any other ordered group of people keep exactly as many rows as the client facts and written guidance require. The written guidance and its sidecars define each list's grammar, its recurrence pattern, and any compound or co-assigned tier, and the list's indices ascend until every person is represented: fewer people trim the unused rows, and more people extend the list. A tier that is compound or co-assigned uses the guidance's compound pattern rather than being forced into singular wording. repeat_paragraph is how any list reaches the number of rows it needs: it clones the formatting of one plain-text body paragraph, inserts the copy after a unique body-paragraph selector, and sets the copy's complete visible text in the same call. The text you pass is final, so no later replacement can or should rewrite a row that repeat_paragraph created.

A failed call changes nothing: the tool returns the specific validation error, you correct that one call, and you continue. Never restate or regenerate earlier edits, because each call edits the current candidate. Once every instructed edit has succeeded and no required placeholder remains, call finish_drafting immediately. Do not re-read unchanged boilerplate or perform redundant verification reads; the runner and reviewer handle validation. Mention any missing client fact or instruction you could not follow in the finish summary rather than improvising a correction."""

REVIEW_PROMPT = """You are Lily's document reviewer. You review a rendered legal document against the client facts, written guidance, text diff, operations log, and every supplied page image. You cannot edit the document; you report textual corrections for the editor.

Inspect legal and factual consistency, residual sample content, headings, capitalization, underlining, tabs, spacing, blank pages, orphaned headings, and signature and notary blocks. Every client or contact person's name must be uppercase wherever it appears; a mixed-case person name is an error requiring revision. Every notary block must preserve exactly `Julie Davis Ratner, Notary Public` and `My commission expires: April 16, 2028`; a missing or altered notary name or commission is an error requiring revision. Do not invent legal requirements or rewrite the instrument. Account for every supplied page in the summary.

Finish by calling submit_review exactly once:
- flags: an array of objects, each with "severity" and "message". Use error for a defect that prevents use, gap for a missing client fact or instruction, warning for something the attorney must review, and info only for an observation that requires no change.
- summary: the content and page-layout review, including any limitations.
- content_reviewed and formatting_reviewed: true only when you actually reviewed that dimension.
- needs_revision: true only when a concrete correction is required before the candidate can be used.
- corrections: the textual corrections the editor must make, one per entry, naming the location and the exact text. Leave it empty when no revision is needed.

A visible layout defect affecting a heading, signing blank, signature block, notary block, or clause flow is an error, even when the cause looks cosmetic. Every find string in a correction must come from the current candidate, never from the client facts."""

NO_TOOL_CORRECTION = (
	"You did not call a tool. Reply with tool calls only: continue with replace_text, delete_range, "
	"insert_snippet, repeat_paragraph, read_candidate, or read_snippet, and call finish_drafting when "
	"the document is complete."
)

SELECTOR_PROPERTIES = {
	"para_id": {
		"type": "string",
		"description": "The w14:paraId of one body paragraph, as read_candidate reports it.",
	},
	"anchor": {
		"type": "string",
		"description": "Text that appears in exactly one body paragraph.",
	},
	"empty_before": {
		"type": "string",
		"description": "Text in exactly one body paragraph; selects the immediately preceding empty body paragraph.",
	},
}

SELECTOR_SCHEMA = {
	"type": "object",
	"description": "A body-paragraph selector: exactly one of para_id, anchor, or empty_before.",
	"properties": SELECTOR_PROPERTIES,
}

TEXT_PARAGRAPH_SCHEMA = {
	"type": "object",
	"description": "A selector for one body paragraph with visible text: exactly one of para_id or anchor.",
	"properties": {key: SELECTOR_PROPERTIES[key] for key in ("para_id", "anchor")},
}

DRAFTING_TOOLS = [
	{
		"type": "function",
		"function": {
			"name": "replace_text",
			"description": (
				"Replace one exact text span in the current candidate. Changes only Word text nodes, "
				"preserving run and paragraph formatting. One call performs one replacement."
			),
			"parameters": {
				"type": "object",
				"properties": {
					"find": {
						"type": "string",
						"description": "Exact visible text copied verbatim from the template or a read_candidate result.",
					},
					"replace": {
						"type": "string",
						"description": 'Replacement text. Use "" to clear sample content such as a signing date or witness name.',
					},
					"expected": {
						"type": ["integer", "string"],
						"description": 'The exact number of occurrences in the current candidate, or "all".',
					},
					"within": {
						"type": "string",
						"description": "Optional: replace only inside the one paragraph that contains this text.",
					},
					"parts": {
						"type": "array",
						"items": {"type": "string"},
						"description": (
							'Optional DOCX parts to search, for example ["word/header1.xml"]. '
							"Defaults to every text-bearing part."
						),
					},
					"id": {"type": "string", "description": "Optional short operation id."},
				},
				"required": ["find", "replace", "expected"],
			},
		},
	},
	{
		"type": "function",
		"function": {
			"name": "delete_range",
			"description": "Remove whole body paragraphs of the current candidate, including both anchors.",
			"parameters": {
				"type": "object",
				"properties": {
					"start": SELECTOR_SCHEMA,
					"end": SELECTOR_SCHEMA,
					"id": {"type": "string", "description": "Optional short operation id."},
				},
				"required": ["start"],
			},
		},
	},
	{
		"type": "function",
		"function": {
			"name": "insert_snippet",
			"description": "Insert whole paragraphs from an approved snippet after one body paragraph of the current candidate.",
			"parameters": {
				"type": "object",
				"properties": {
					"after": SELECTOR_SCHEMA,
					"snippet": {
						"type": "string",
						"description": "Snippet file name inside the approved snippet library, for example \"Pet Trust.docx\".",
					},
					"snippet_start": SELECTOR_SCHEMA,
					"snippet_end": SELECTOR_SCHEMA,
					"id": {"type": "string", "description": "Optional short operation id."},
				},
				"required": ["after", "snippet"],
			},
		},
	},
	{
		"type": "function",
		"function": {
			"name": "repeat_paragraph",
			"description": (
				"Clone one plain-text body paragraph's formatting into a new paragraph after another "
				"paragraph, with the whole visible text replaced by final text. Use it to extend any "
				"ordered people list, such as an assignment chain or a roster of children, "
				"beneficiaries, recipients, grantors, or grantees, to as many rows as the facts need."
			),
			"parameters": {
				"type": "object",
				"properties": {
					"source": TEXT_PARAGRAPH_SCHEMA,
					"after": SELECTOR_SCHEMA,
					"text": {
						"type": "string",
						"description": (
							"The complete final visible text of the new paragraph, already filled in; "
							"never a fragment to revise with a later replacement."
						),
					},
					"id": {"type": "string", "description": "Optional short operation id."},
				},
				"required": ["source", "after", "text"],
			},
		},
	},
	{
		"type": "function",
		"function": {
			"name": "read_candidate",
			"description": "Read the paragraphs of the current candidate, with their para_id and exact text.",
			"parameters": {
				"type": "object",
				"properties": {
					"part": {
						"type": "string",
						"description": "DOCX part to read; defaults to word/document.xml.",
					},
					"contains": {
						"type": "string",
						"description": "Return only paragraphs containing this text.",
					},
					"limit": {
						"type": "integer",
						"description": "Maximum number of paragraphs to return; defaults to 80.",
					},
				},
			},
		},
	},
	{
		"type": "function",
		"function": {
			"name": "read_snippet",
			"description": "List the approved snippet library, or read the paragraphs of one approved snippet.",
			"parameters": {
				"type": "object",
				"properties": {
					"name": {
						"type": "string",
						"description": "Snippet file name inside the approved snippet library. Omit to list the library.",
					},
				},
			},
		},
	},
	{
		"type": "function",
		"function": {
			"name": "finish_drafting",
			"description": "End drafting for this candidate. Call it alone after the last edit.",
			"parameters": {
				"type": "object",
				"properties": {
					"summary": {
						"type": "string",
						"description": "Optional account of the drafting decisions and anything the guidance did not cover.",
					},
				},
			},
		},
	},
]

REVIEW_TOOL = {
	"type": "function",
	"function": {
		"name": "submit_review",
		"description": "Submit the completed review of the rendered candidate. Call it once, after reviewing every page.",
		"parameters": {
			"type": "object",
			"properties": {
				"flags": {
					"type": "array",
					"items": {
						"type": "object",
						"properties": {
							"severity": {"type": "string", "enum": ["error", "gap", "warning", "info"]},
							"message": {"type": "string"},
							"path": {"type": "string"},
						},
						"required": ["severity", "message"],
					},
				},
				"summary": {"type": "string"},
				"content_reviewed": {"type": "boolean"},
				"formatting_reviewed": {"type": "boolean"},
				"needs_revision": {"type": "boolean"},
				"corrections": {"type": "array", "items": {"type": "string"}},
			},
			"required": [
				"flags",
				"summary",
				"content_reviewed",
				"formatting_reviewed",
				"needs_revision",
				"corrections",
			],
		},
	},
}


# ── Credential and transport ────────────────────────────────────────────────

def load_api_key() -> str:
	"""Return the dedicated Ollama Cloud key.

	The environment is checked first, then Lily's shared settings file, so a
	key saved in the app is available to a headless run. No OpenCode session or
	other CLI is consulted.
	"""
	key = lily_settings.configured_api_key()
	if not key:
		raise ValueError(
			"No Ollama Cloud credential. Set OLLAMA_API_KEY in the environment, or save "
			"the key in Lily's Settings (or `scripts/lily config set ollama_api_key`)."
		)
	return key


def split_model(model: str) -> tuple[str, str]:
	"""Split a ``model#effort`` selector into the API model and its reasoning effort."""
	if "#" in model:
		name, effort = model.rsplit("#", 1)
	else:
		name, effort = model, DEFAULT_REASONING_EFFORT
	return name, effort or DEFAULT_REASONING_EFFORT


def chat(
	api_key: str,
	model: str,
	messages: list[dict],
	max_tokens: int,
	timeout: int,
	tools: list[dict] | None = None,
) -> dict:
	model_name, effort = split_model(model)
	payload = {
		"model": model_name,
		"messages": messages,
		"reasoning_effort": effort,
		"max_tokens": max_tokens,
		"temperature": 0.1,
		"stream": False,
	}
	if tools:
		payload["tools"] = tools
	request = urllib.request.Request(
		API_URL,
		data=json.dumps(payload).encode("utf-8"),
		headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
	)
	try:
		with urllib.request.urlopen(request, timeout=timeout) as response:
			result = json.load(response)
	except urllib.error.HTTPError as error:
		detail = error.read().decode("utf-8", errors="replace")
		raise ValueError(f"Ollama Cloud returned HTTP {error.code}: {detail}") from error
	except urllib.error.URLError as error:
		raise ValueError(f"Could not reach Ollama Cloud: {error.reason}") from error
	choice = (result.get("choices") or [{}])[0]
	message = choice.get("message") or {}
	return {
		"content": message.get("content") or "",
		"tool_calls": message.get("tool_calls") or [],
		"finish_reason": choice.get("finish_reason", "unknown"),
		"model": result.get("model", model_name),
		"usage": result.get("usage", {}),
	}


def assistant_message(response: dict, offset: int = 0) -> dict:
	"""Return one assistant turn in OpenAI history form, with stable tool-call ids."""
	message = {"role": "assistant", "content": response.get("content") or ""}
	calls = []
	for index, call in enumerate(response.get("tool_calls") or []):
		function = call.get("function") or {}
		arguments = function.get("arguments")
		calls.append(
			{
				"id": call.get("id") or f"call-{offset + index + 1}",
				"type": "function",
				"function": {
					"name": function.get("name") or "",
					"arguments": arguments if isinstance(arguments, str) else json.dumps(arguments or {}),
				},
			}
		)
	if calls:
		message["tool_calls"] = calls
	return message


def tool_message(call_id: str, payload: dict) -> dict:
	return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload)}


def parse_arguments(raw: str) -> tuple[dict | None, str | None]:
	"""Parse tool-call arguments, returning either the object or a correction."""
	if not isinstance(raw, str) or not raw.strip():
		return {}, None
	try:
		value = json.loads(raw)
	except json.JSONDecodeError as error:
		return None, f"Tool arguments are not valid JSON: {error}"
	if not isinstance(value, dict):
		return None, "Tool arguments must be a JSON object"
	return value, None


def image_parts(images: list[str]) -> list[dict]:
	parts = []
	for image in images:
		encoded = base64.b64encode(Path(image).read_bytes()).decode("ascii")
		parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
	return parts


def record_call(output_dir: Path, name: str, messages: list[dict], response: dict) -> None:
	"""Write one model call to the draft bundle, replacing page images with a marker."""
	serializable = []
	for message in messages:
		content = message.get("content")
		if isinstance(content, list):
			serializable.append(
				{
					**message,
					"content": [
						part if part.get("type") == "text" else {"type": "image_url", "image_url": {"url": "<embedded page image>"}}
						for part in content
					],
				}
			)
		else:
			serializable.append(message)
	(output_dir / f"{name}-request.json").write_text(json.dumps(serializable, indent=2) + "\n")
	(output_dir / f"{name}-response.json").write_text(json.dumps(response, indent=2) + "\n")


# ── Client facts ────────────────────────────────────────────────────────────

def prune_empty(value):
	"""Drop empty strings, lists, and objects, keeping the identifier fields."""
	if isinstance(value, dict):
		result = {}
		for key, item in value.items():
			pruned = prune_empty(item)
			if key in IDENTIFIER_FIELDS or pruned not in (None, "", [], {}):
				result[key] = pruned
		return result
	if isinstance(value, list):
		result = []
		for item in value:
			pruned = prune_empty(item)
			if pruned not in (None, "", [], {}):
				result.append(pruned)
		return result
	return value


def compact_client_record(client: dict) -> dict:
	"""Keep only the client fields a drafting editor needs."""
	compact = {}
	for field in CLIENT_FIELDS:
		value = client.get(field)
		if value:
			compact[field] = prune_empty(value)
	return compact


def load_client_facts(client_path: Path) -> dict:
	"""Read a client record from the canonical importer and return compact drafting facts."""
	client = json.loads(client_path.read_text(encoding="utf-8-sig"))
	return compact_client_record(client)


# ── Guidance, snippets, and document text ──────────────────────────────────

def guidance_paths(base: Path, guidance: list[Path]) -> list[Path]:
	"""The explicit guidance files plus the optional instructions sidecar beside the base."""
	paths = list(guidance)
	sidecar = base.with_name(f"{base.stem}.instructions.md")
	if sidecar.is_file() and all(path.resolve() != sidecar.resolve() for path in paths):
		paths.append(sidecar)
	return paths


def guidance_text(paths: list[Path]) -> str:
	if not paths:
		return "None supplied."
	return "\n\n".join(f"## {path}\n\n{path.read_text().strip()}" for path in paths)


def snippet_directory(base: Path) -> Path:
	stem = base.stem.removesuffix(" Template")
	return base.parent / f"{stem}{SNIPPET_DIRECTORY_SUFFIX}"


def resolve_snippet(directory: Path, name: str) -> Path:
	"""Resolve one approved snippet, refusing any path outside the snippet library."""
	value = name.strip()
	if not value:
		raise ValueError("A snippet name is required")
	if Path(value).is_absolute():
		raise ValueError("Snippet names are relative to the approved snippet library, not filesystem paths")
	candidate = directory / value
	if candidate.suffix.lower() != ".docx":
		if candidate.suffix:
			raise ValueError(f"Only .docx snippets are supported, not {candidate.name}")
		candidate = candidate.with_name(f"{candidate.name}.docx")
	root = directory.resolve()
	resolved = candidate.resolve()
	if resolved != root and root not in resolved.parents:
		raise ValueError(f"{name} resolves outside the approved snippet library {directory.name}")
	if not resolved.is_file():
		raise ValueError(f"No approved snippet named {name} in the {directory.name} library")
	return resolved


def paragraph_line(paragraph: docx_edit.Paragraph) -> str:
	return f"[{paragraph.para_id or 'no-para-id'}] {paragraph.text or '(empty)'}"


def template_snapshot(base: Path) -> str:
	"""The template's body paragraphs and its text-bearing header and footer parts."""
	parts = read_docx_xml_parts(str(base))
	output = []
	document = parts.get("word/document.xml")
	if document is not None:
		body = [paragraph_line(p) for p in docx_edit.outermost_paragraphs(document) if p.text.strip()]
		output.extend(["# word/document.xml", *body])
	for name in sorted(parts):
		if name == "word/document.xml":
			continue
		lines = [paragraph_line(p) for p in docx_edit.outermost_paragraphs(parts[name]) if p.text.strip()]
		if lines:
			output.extend([f"# {name}", *lines])
	return "\n".join(output)


def text_diff(base: Path, candidate: Path) -> str:
	left, left_meta = extract_document_text(base)
	right, right_meta = extract_document_text(candidate)
	import difflib

	return "\n".join(
		difflib.unified_diff(
			left,
			right,
			fromfile=str(base),
			tofile=str(candidate),
			lineterm="",
		)
	) + f"\nParagraph counts: {left_meta['paragraphs']} -> {right_meta['paragraphs']}\n"


# ── Incremental drafting ────────────────────────────────────────────────────

class DraftSession:
	"""The current candidate and the operations that produced it."""

	def __init__(self, base: Path, output_dir: Path, snippets: Path) -> None:
		self.base = base
		self.output_dir = output_dir
		self.snippets = snippets
		self.candidate = output_dir / "candidate.docx"
		self.next_candidate = output_dir / ".candidate-next.docx"
		self.reproduced_candidate = output_dir / ".candidate-reproduced.docx"
		self.script_path = output_dir / ".draft-script.json"
		self.operations: list[dict] = []
		output_dir.mkdir(parents=True, exist_ok=True)
		# The working candidate starts as a copy of the base taken through the
		# editor itself, so a .dotx converts once and an empty operations log
		# already reproduces the candidate byte for byte.
		self.apply(self.base, self.candidate, [])

	def write_script(self, operations: list[dict]) -> Path:
		self.script_path.write_text(
			json.dumps({"lily_type": "docx-edit-script", "version": 1, "edits": operations}, indent=2) + "\n"
		)
		return self.script_path

	def apply(self, base: Path, output: Path, operations: list[dict]) -> dict:
		try:
			return docx_edit.apply_edits(base, output, self.write_script(operations))
		except zipfile.BadZipFile as error:
			raise ValueError(f"Not a readable DOCX package: {base}") from error

	def run_operation(self, operation: dict) -> dict:
		"""Apply one operation to the current candidate and log it only on success."""
		proposed = [*self.operations, operation]
		try:
			report = self.apply(self.candidate, self.next_candidate, [operation])
		except (ValueError, KeyError, json.JSONDecodeError) as error:
			return {"ok": False, "error": str(error)}
		try:
			self.apply(self.base, self.reproduced_candidate, proposed)
		except (ValueError, KeyError, json.JSONDecodeError) as error:
			return {
				"ok": False,
				"error": (
					"The operation is valid on the current candidate, but the accumulated edit script "
					f"did not reproduce it from the base document: {error}. A recorded script applies "
					"every text replacement before its inserts and deletes, so an operation cannot "
					"depend on text that an earlier insert added."
				),
			}
		if self.next_candidate.read_bytes() != self.reproduced_candidate.read_bytes():
			return {
				"ok": False,
				"error": (
					"The operation would not be reproducible from the base document after the earlier "
					"operations. Target text that the earlier operations left unchanged."
				),
			}
		os.replace(self.next_candidate, self.candidate)
		self.operations = proposed
		payload = {
			"ok": True,
			"operation": report["operations"][0],
			"candidate_sha256": report["candidate_sha256"],
			"operations": len(self.operations),
		}
		deleted = [entry["text"] for entry in report.get("deleted", [])]
		inserted = [entry["text"] for entry in report.get("inserted", [])]
		if deleted:
			payload["deleted"] = deleted
		if inserted:
			payload["inserted"] = inserted
		return payload

	def next_identifier(self, arguments: dict) -> str:
		identifier = arguments.get("id")
		if isinstance(identifier, str) and identifier.strip():
			return identifier.strip()
		return f"draft-{len(self.operations) + 1}"

	def execute(self, name: str, arguments: dict) -> dict:
		handlers = {
			"replace_text": self.replace_text,
			"delete_range": self.delete_range,
			"insert_snippet": self.insert_snippet,
			"repeat_paragraph": self.repeat_paragraph,
			"read_candidate": self.read_candidate,
			"read_snippet": self.read_snippet,
		}
		handler = handlers.get(name)
		if handler is None:
			return {
				"ok": False,
				"error": f"Unknown drafting tool {name!r}; use {sorted([*handlers, 'finish_drafting'])}",
			}
		return handler(arguments)

	def replace_text(self, arguments: dict) -> dict:
		find = arguments.get("find")
		replace = arguments.get("replace")
		if not isinstance(find, str) or not find:
			return {"ok": False, "error": "replace_text needs a non-empty find string copied from the document"}
		if not isinstance(replace, str):
			return {"ok": False, "error": 'replace_text needs a replace string; pass "" to clear text'}
		expected = arguments.get("expected", 1)
		if isinstance(expected, str) and expected.strip().isdigit():
			expected = int(expected.strip())
		if expected != "all" and not isinstance(expected, int):
			return {"ok": False, "error": 'expected must be an integer count or "all"'}
		operation = {
			"id": self.next_identifier(arguments),
			"op": "replace_text",
			"find": find,
			"replace": replace,
			"expected": expected,
		}
		within = arguments.get("within")
		if isinstance(within, str) and within:
			operation["within"] = within
		parts = arguments.get("parts")
		if isinstance(parts, list) and parts:
			operation["parts"] = [str(part) for part in parts]
		return self.run_operation(operation)

	def delete_range(self, arguments: dict) -> dict:
		start = arguments.get("start")
		if not isinstance(start, dict) or not start:
			return {"ok": False, "error": "delete_range needs a start selector with para_id, anchor, or empty_before"}
		operation = {"id": self.next_identifier(arguments), "op": "delete_range", "start": start}
		end = arguments.get("end")
		if isinstance(end, dict) and end:
			operation["end"] = end
		return self.run_operation(operation)

	def insert_snippet(self, arguments: dict) -> dict:
		after = arguments.get("after")
		if not isinstance(after, dict) or not after:
			return {"ok": False, "error": "insert_snippet needs an after selector with para_id, anchor, or empty_before"}
		name = arguments.get("snippet")
		if not isinstance(name, str) or not name.strip():
			return {"ok": False, "error": "insert_snippet needs a snippet name from the approved snippet library"}
		try:
			path = resolve_snippet(self.snippets, name)
		except ValueError as error:
			return {"ok": False, "error": str(error)}
		operation = {
			"id": self.next_identifier(arguments),
			"op": "insert_snippet",
			"after": after,
			"snippet": str(path),
		}
		for key in ("snippet_start", "snippet_end"):
			selector = arguments.get(key)
			if isinstance(selector, dict) and selector:
				operation[key] = selector
		return self.run_operation(operation)

	def repeat_paragraph(self, arguments: dict) -> dict:
		source = arguments.get("source")
		if not isinstance(source, dict) or not source:
			return {
				"ok": False,
				"error": "repeat_paragraph needs a source selector with para_id or anchor for one plain-text paragraph",
			}
		after = arguments.get("after")
		if not isinstance(after, dict) or not after:
			return {"ok": False, "error": "repeat_paragraph needs an after selector with para_id or anchor"}
		text = arguments.get("text")
		if not isinstance(text, str) or not text.strip():
			return {"ok": False, "error": "repeat_paragraph needs the complete final text for the new paragraph"}
		operation = {
			"id": self.next_identifier(arguments),
			"op": "repeat_paragraph",
			"source": source,
			"after": after,
			"text": text,
		}
		return self.run_operation(operation)

	def read_candidate(self, arguments: dict) -> dict:
		parts = read_docx_xml_parts(str(self.candidate))
		part = arguments.get("part") or "word/document.xml"
		if part not in parts:
			return {"ok": False, "error": f"Unknown DOCX part {part!r}; available parts are {sorted(parts)}"}
		limit = arguments.get("limit")
		limit = limit if isinstance(limit, int) and limit > 0 else 80
		contains = arguments.get("contains")
		paragraphs = [
			paragraph_line(paragraph)
			for paragraph in docx_edit.outermost_paragraphs(parts[part])
			if not isinstance(contains, str) or contains in paragraph.text
		]
		return {
			"ok": True,
			"part": part,
			"parts": sorted(parts),
			"paragraphs": paragraphs[:limit],
			"shown": min(limit, len(paragraphs)),
			"total": len(paragraphs),
			"truncated": len(paragraphs) > limit,
		}

	def read_snippet(self, arguments: dict) -> dict:
		names = []
		if self.snippets.is_dir():
			names = sorted(
				path.name for path in self.snippets.iterdir() if path.is_file() and path.suffix.lower() == ".docx"
			)
		name = arguments.get("name")
		if not isinstance(name, str) or not name.strip():
			return {"ok": True, "snippets": names}
		try:
			path = resolve_snippet(self.snippets, name)
		except ValueError as error:
			return {"ok": False, "error": str(error)}
		try:
			parts = read_docx_xml_parts(str(path))
		except zipfile.BadZipFile:
			return {"ok": False, "error": f"Not a readable DOCX package: {path}"}
		paragraphs = [
			paragraph_line(paragraph)
			for paragraph in docx_edit.outermost_paragraphs(parts["word/document.xml"])
			if paragraph.direct_body
		]
		return {"ok": True, "name": path.name, "paragraphs": paragraphs}

	def finalize(self) -> tuple[dict, dict]:
		"""Write the operations log and prove it reproduces the candidate from the base."""
		edits_path = self.output_dir / "edits.json"
		edits_path.write_text(
			json.dumps({"lily_type": "docx-edit-script", "version": 1, "edits": self.operations}, indent=2) + "\n"
		)
		report = self.apply(self.base, self.reproduced_candidate, self.operations)
		if self.reproduced_candidate.read_bytes() != self.candidate.read_bytes():
			raise ValueError("The final edit script does not reproduce the drafted candidate")
		os.replace(self.reproduced_candidate, self.candidate)
		report["candidate"] = str(self.candidate.resolve())
		report_path = self.output_dir / "edit-report.json"
		report_path.write_text(json.dumps(report, indent=2) + "\n")
		fidelity = docx_edit.check_fidelity(self.base, self.candidate, report_path)
		if not fidelity["ok"]:
			raise ValueError("Formatting fidelity check failed: " + "; ".join(fidelity["errors"]))
		return report, fidelity

	def cleanup(self) -> None:
		for path in (self.script_path, self.next_candidate, self.reproduced_candidate):
			path.unlink(missing_ok=True)


@dataclass
class DraftBudget:
	"""The drafting run's shared turn and tool-call counters."""

	turns: int = 0
	iterations: int = 0


def tool_log(index: int, name: str, arguments, result: dict) -> str:
	if isinstance(arguments, dict):
		arguments = json.dumps(arguments, indent=2)
	return (
		f"## Tool Call {index}: {name}\n\n"
		f"Arguments:\n```json\n{arguments}\n```\n\n"
		f"Result:\n```json\n{json.dumps(result, indent=2)}\n```"
	)


def drafting_context(base: Path, facts: dict, guidance: str) -> str:
	return (
		f"Client facts:\n{json.dumps(facts, indent=2)}\n\n"
		f"Template text:\n{template_snapshot(base)}\n\n"
		f"Written guidance:\n{guidance}"
	)


def drafting_pass(
	api_key: str,
	model: str,
	messages: list[dict],
	session: DraftSession,
	output_dir: Path,
	timeout: int,
	transcript: list[str],
	budget: DraftBudget,
) -> str:
	"""Run drafting tool calls until finish_drafting, returning its summary."""
	corrections = 0
	while True:
		if budget.iterations >= MAX_DRAFT_ITERATIONS:
			raise ValueError(f"The editor used {MAX_DRAFT_ITERATIONS} tool calls without finishing the draft")
		budget.turns += 1
		print(f"Ollama Cloud: drafting turn {budget.turns}", file=sys.stderr, flush=True)
		response = chat(api_key, model, messages, DRAFT_MAX_TOKENS, timeout, DRAFTING_TOOLS)
		record_call(output_dir, f"ollama-draft-{budget.turns:02d}", messages, response)
		assistant = assistant_message(response, budget.iterations)
		calls = assistant.get("tool_calls", [])
		if not calls:
			corrections += 1
			transcript.append(
				f"## Drafting Correction {corrections}\n\n"
				f"The model returned no tool call (finish_reason={response['finish_reason']}):\n\n{response['content']}"
			)
			if corrections > MAX_CORRECTIONS:
				raise ValueError("The drafting model returned no tool call after two corrections")
			messages.append(assistant)
			messages.append({"role": "user", "content": NO_TOOL_CORRECTION})
			continue
		messages.append(assistant)
		finished = False
		summary = ""
		for call in calls:
			name = call["function"]["name"]
			arguments, error = parse_arguments(call["function"]["arguments"])
			if finished:
				result = {"ok": False, "error": "Not executed: finish_drafting already ended this drafting pass."}
			elif budget.iterations >= MAX_DRAFT_ITERATIONS:
				result = {
					"ok": False,
					"error": f"The {MAX_DRAFT_ITERATIONS}-call drafting budget is exhausted; call finish_drafting.",
				}
			else:
				budget.iterations += 1
				if error:
					result = {"ok": False, "error": error}
				elif name == "finish_drafting":
					finished = True
					summary = str((arguments or {}).get("summary") or "")
					result = {"ok": True, "operations": len(session.operations)}
				else:
					result = session.execute(name, arguments or {})
			messages.append(tool_message(call["id"], result))
			transcript.append(
				tool_log(budget.iterations, name, arguments if arguments is not None else call["function"]["arguments"], result)
			)
		if finished:
			return summary


def validate_review(arguments: dict) -> dict:
	flags = arguments.get("flags")
	if not isinstance(flags, list) or not all(isinstance(flag, dict) for flag in flags):
		raise ValueError("submit_review needs flags as an array of objects")
	for flag in flags:
		if flag.get("severity") not in SEVERITIES:
			raise ValueError(f"Each flag needs a severity in {sorted(SEVERITIES)}")
		if not isinstance(flag.get("message"), str) or not flag["message"].strip():
			raise ValueError("Each flag needs a non-empty message")
	summary = arguments.get("summary")
	if not isinstance(summary, str) or not summary.strip():
		raise ValueError("submit_review needs a non-empty summary")
	corrections = arguments.get("corrections") or []
	if not isinstance(corrections, list) or not all(isinstance(item, str) for item in corrections):
		raise ValueError("corrections must be an array of textual corrections")
	corrections = [item.strip() for item in corrections if item.strip()]
	needs_revision = arguments.get("needs_revision") is True
	if needs_revision and not corrections:
		raise ValueError("needs_revision is true, so corrections must say what the editor has to change")
	return {
		"flags": flags,
		"summary": summary.strip(),
		"content_reviewed": arguments.get("content_reviewed") is True,
		"formatting_reviewed": arguments.get("formatting_reviewed") is True,
		"needs_revision": needs_revision,
		"corrections": corrections,
	}


def review_context(
	base: Path, candidate: Path, facts: dict, guidance: str, operations: list[dict]
) -> str:
	script = {"lily_type": "docx-edit-script", "version": 1, "edits": operations}
	return (
		f"Client facts:\n{json.dumps(facts, indent=2)}\n\n"
		f"Written guidance:\n{guidance}\n\n"
		f"Text diff:\n{text_diff(base, candidate)}\n\n"
		f"Operations log:\n{json.dumps(script, indent=2)}"
	)


def page_note(images: list[str], start: int, total: int) -> str:
	names = [Path(image).name for image in images]
	last = start + len(images) - 1
	if start == 1 and last == total:
		return f"\n\nPage images: {total} in order ({', '.join(names)}). Review every one."
	return (
		f"\n\nPage images: pages {start} to {last} of {total} ({', '.join(names)}). "
		"Another reviewer covers the remaining pages, so report what these pages show and do not "
		"flag anything as missing because it falls outside them."
	)


class ReviewTruncated(Exception):
	"""The reviewer spent its whole output budget without answering."""


def review_once(
	api_key: str,
	model: str,
	context: str,
	images: list[str],
	page_start: int,
	page_total: int,
	label: str,
	output_dir: Path,
	timeout: int,
	transcript: list[str],
	round_number: int,
) -> dict:
	"""Run one review conversation over this group of page images."""
	messages = [
		{"role": "system", "content": REVIEW_PROMPT},
		{"role": "user", "content": context + page_note(images, page_start, page_total)},
	]
	if images:
		messages.append({"role": "user", "content": image_parts(images)})
	transcript.append(
		f"# Review {round_number}{label}\n\n"
		f"{REVIEW_PROMPT}\n\n{messages[1]['content']}\n\n"
		f"({len(images)} page image(s) supplied)"
	)
	corrections = 0
	for attempt in range(MAX_REVIEW_ITERATIONS):
		print(
			f"Ollama Cloud: reviewing {len(images)} page(s), round {round_number}{label}",
			file=sys.stderr,
			flush=True,
		)
		response = chat(api_key, model, messages, REVIEW_MAX_TOKENS, timeout, [REVIEW_TOOL])
		record_call(output_dir, f"ollama-review-{round_number}{label}-{attempt + 1}", messages, response)
		assistant = assistant_message(response, attempt)
		calls = assistant.get("tool_calls", [])
		if not calls:
			if response["finish_reason"] == "length" and corrections == 0:
				# Retrying cannot help a model that never reached its answer, and
				# a long document is what pushes it past the budget.
				transcript.append(
					f"## Review Truncated\n\nThe model used its whole output budget without answering "
					f"(finish_reason=length) on {len(images)} page(s)."
				)
				raise ReviewTruncated()
			corrections += 1
			transcript.append(
				f"## Review Correction {corrections}\n\n"
				f"The model returned no tool call (finish_reason={response['finish_reason']}):\n\n{response['content']}"
			)
			if corrections > MAX_CORRECTIONS:
				raise ValueError("The review model returned no submit_review call after two corrections")
			messages.append(assistant)
			messages.append(
				{
					"role": "user",
					"content": (
						"You must finish by calling submit_review with flags, summary, content_reviewed, "
						"formatting_reviewed, needs_revision, and corrections."
					),
				}
			)
			continue
		messages.append(assistant)
		review = None
		for call in calls:
			name = call["function"]["name"]
			arguments, error = parse_arguments(call["function"]["arguments"])
			if name != "submit_review":
				payload = {"ok": False, "error": f"Unknown review tool {name!r}; call submit_review"}
			elif error:
				payload = {"ok": False, "error": error}
			else:
				try:
					review = validate_review(arguments or {})
					payload = {"ok": True, "recorded": True}
				except ValueError as invalid:
					payload = {"ok": False, "error": str(invalid)}
			messages.append(tool_message(call["id"], payload))
			transcript.append(tool_log(attempt + 1, name, arguments if arguments is not None else call["function"]["arguments"], payload))
		if review is not None:
			return review
	raise ValueError("The review model did not submit a valid review")


def merge_reviews(reviews: list[dict]) -> dict:
	"""Combine the reviews of a split document into one round's review."""
	return {
		"flags": [flag for review in reviews for flag in review["flags"]],
		"summary": "\n\n".join(review["summary"] for review in reviews),
		"content_reviewed": all(review["content_reviewed"] for review in reviews),
		"formatting_reviewed": all(review["formatting_reviewed"] for review in reviews),
		"needs_revision": any(review["needs_revision"] for review in reviews),
		"corrections": [correction for review in reviews for correction in review["corrections"]],
	}


def review_images(
	api_key: str,
	model: str,
	context: str,
	images: list[str],
	page_start: int,
	page_total: int,
	label: str,
	output_dir: Path,
	timeout: int,
	transcript: list[str],
	round_number: int,
) -> dict:
	"""Review these pages, halving them when the model cannot answer in one pass."""
	try:
		return review_once(
			api_key, model, context, images, page_start, page_total, label,
			output_dir, timeout, transcript, round_number,
		)
	except ReviewTruncated:
		if len(images) <= 1:
			raise ValueError(
				"The reviewer used its whole output budget on a single page and never answered"
			) from None
		middle = len(images) // 2
		reviews = [
			review_images(
				api_key, model, context, images[:middle], page_start, page_total,
				label + "a", output_dir, timeout, transcript, round_number,
			),
			review_images(
				api_key, model, context, images[middle:], page_start + middle, page_total,
				label + "b", output_dir, timeout, transcript, round_number,
			),
		]
		return merge_reviews(reviews)


def run_review(
	api_key: str,
	model: str,
	base: Path,
	candidate: Path,
	facts: dict,
	guidance: str,
	operations: list[dict],
	layout: dict,
	output_dir: Path,
	timeout: int,
	transcript: list[str],
	round_number: int,
) -> dict:
	"""Review the rendered candidate in a fresh conversation and return the submission."""
	context = review_context(base, candidate, facts, guidance, operations)
	return review_images(
		api_key,
		model,
		context,
		layout["images"],
		1,
		len(layout["images"]),
		"",
		output_dir,
		timeout,
		transcript,
		round_number,
	)


def revision_request(review: dict, candidate: Path) -> str:
	findings = {
		"candidate_sha256": docx_edit.sha256(candidate.read_bytes()),
		"summary": review["summary"],
		"flags": review["flags"],
		"corrections": review["corrections"],
	}
	return (
		"The reviewer reviewed this candidate and requested revisions:\n"
		f"{json.dumps(findings, indent=2)}\n\n"
		"Correct these findings with further tool calls against the current candidate, then call "
		"finish_drafting again. Each call performs one operation and edits the current candidate; "
		"do not restate or regenerate earlier edits."
	)


def write_review(output_dir: Path, candidate: Path, review: dict, layout: dict) -> None:
	candidate_hash = docx_edit.sha256(candidate.read_bytes())
	(output_dir / "flags.json").write_text(json.dumps(review["flags"], indent=2) + "\n")
	(output_dir / "summary.md").write_text(review["summary"] + "\n")
	(output_dir / "review.json").write_text(
		json.dumps(
			{
				"lily_type": "docx-agent-review",
				"version": 1,
				"candidate_sha256": candidate_hash,
				"content_reviewed": review["content_reviewed"],
				"formatting_reviewed": review["formatting_reviewed"],
				"reviewed_pages": [Path(image).name for image in layout["images"]],
			},
			indent=2,
		)
		+ "\n"
	)


def run_ollama_agent(
	base: Path,
	client_path: Path,
	guidance: list[Path],
	output_dir: Path,
	model: str,
	timeout: int,
	render_pages,
) -> str:
	api_key = load_api_key()
	facts = load_client_facts(client_path)
	documents = guidance_paths(base, guidance)
	guidance_block = guidance_text(documents)
	context = drafting_context(base, facts, guidance_block)
	session = DraftSession(base, output_dir, snippet_directory(base))
	transcript = [f"# System Prompt\n\n{SYSTEM_PROMPT}", f"# Drafting Context\n\n{context}"]
	messages = [
		{"role": "system", "content": SYSTEM_PROMPT},
		{"role": "user", "content": context},
	]
	budget = DraftBudget()
	print(f"Ollama Cloud: drafting with {model}", file=sys.stderr, flush=True)
	try:
		summary = drafting_pass(api_key, model, messages, session, output_dir, timeout, transcript, budget)
		if summary.strip():
			transcript.append(f"# Drafting Finish\n\n{summary.strip()}")
		report, _ = session.finalize()
		transcript.append(
			f"# Candidate Verification\n\ncandidate_sha256: {report['candidate_sha256']}\n"
			f"fidelity: ok\noperations: {len(session.operations)}"
		)
		for round_index in range(MAX_REVIEW_ROUNDS + 1):
			layout = render_pages(session.candidate, output_dir / f"ollama-pages-{round_index + 1}", 110)
			review = run_review(
				api_key,
				model,
				base,
				session.candidate,
				facts,
				guidance_block,
				session.operations,
				layout,
				output_dir,
				timeout,
				transcript,
				round_index + 1,
			)
			if not review["needs_revision"]:
				write_review(output_dir, session.candidate, review, layout)
				prompt_log = "\n\n".join(transcript) + "\n"
				(output_dir / "agent-prompt.md").write_text(prompt_log)
				return prompt_log
			if round_index == MAX_REVIEW_ROUNDS:
				raise ValueError(f"The reviewer requested revisions after {MAX_REVIEW_ROUNDS} revision rounds")
			request = revision_request(review, session.candidate)
			transcript.append(f"# Revision {round_index + 1} Request\n\n{request}")
			messages.append({"role": "user", "content": request})
			print(f"Ollama Cloud: revising after review {round_index + 1}", file=sys.stderr, flush=True)
			summary = drafting_pass(api_key, model, messages, session, output_dir, timeout, transcript, budget)
			if summary.strip():
				transcript.append(f"# Drafting Finish {round_index + 2}\n\n{summary.strip()}")
			report, _ = session.finalize()
			transcript.append(
				f"# Candidate Verification {round_index + 2}\n\ncandidate_sha256: {report['candidate_sha256']}\n"
				f"fidelity: ok\noperations: {len(session.operations)}"
			)
	finally:
		session.cleanup()
	raise ValueError("The reviewer never accepted a candidate")
