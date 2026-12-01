# SPDX-License-Identifier: AGPL-3.0-or-later
"""Direct Ollama Cloud drafting and visual review for copied DOCX files."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import docx_edit
from docx_utils import extract_document_text, read_docx_xml_parts

API_URL = "https://ollama.com/v1/chat/completions"
DEFAULT_MODEL = "deepseek-v4.1-flash:1017#max"
SYSTEM_PROMPT = """You are Lily's document editor. Work only from the client record, template text, and written guidance supplied by the user. Do not invent legal text or client facts. Do not create a document plan or refer to source paragraph numbers.

Return only a JSON object, never Markdown or commentary. A drafting response has this shape:
{
  "edit_script": {
    "lily_type": "docx-edit-script",
    "version": 1,
    "edits": [
      {"id": "client-name", "op": "replace_text", "find": "JOHN DOE", "replace": "JESSIE FLANAGAN", "expected": "all"}
    ]
  },
  "flags": [{"severity": "warning", "message": "Evidence-backed finding"}],
  "summary": "A concise explanation of the substantive edits and remaining flags."
}

Allowed edit operations:
- replace_text: find exact visible text and replace it. expected is an exact count in the original DOCX or "all". Optional within limits replacement to a paragraph, and parts limits the DOCX parts searched. Use this for names, facts, and paragraph revisions.
- delete_range: start and optional end are objects with a unique anchor or para_id. It removes whole body paragraphs including both anchors. For layout cleanup, empty_before with a unique following anchor selects one immediately preceding empty body paragraph.
- insert_snippet: after is a unique body-paragraph selector and snippet is the absolute path of an approved DOCX supplied in the prompt. Optional snippet_start and snippet_end select part of it.

Do not include XML in replacement text. Every find string must be copied verbatim from the supplied template, never invented from the client record. Use exact replacement counts from the original template. Replace client placeholders in headers and footers as well as the body. When clearing a sample signing date, witness name, notary name, or commission expiration, replace it with an empty string. Do not insert underscore runs; the template already contains its signing blanks and tab stops. Flag malformed or missing source material rather than improvising a correction.
"""
REVIEW_PROMPT = """Review the rendered legal document against its template, client instructions, text diff, extracted text, and every supplied page image. Inspect legal and factual consistency, residual sample content, headings, capitalization, underlining, tabs, spacing, blank pages, orphaned headings, and signature and notary blocks. Do not invent legal requirements or rewrite the instrument.

Return only a JSON object with this shape:
{
  "flags": [{"severity": "error", "message": "Evidence-backed issue"}],
  "summary": "The content and page-layout review, including any limitations.",
  "content_reviewed": true,
  "formatting_reviewed": true,
  "needs_revision": false,
  "additional_edits": []
}

Use error for a defect preventing use, gap for a missing fact or instruction, warning for attorney review, and info only for observations that require no change. A visible layout defect affecting a heading, signing blank, signature block, notary block, or clause flow is an error, even when the cause looks cosmetic. If a concrete revision is necessary, set needs_revision to true and put only the new operations needed to correct it in additional_edits. Do not return a complete edit_script. Every find string must come from the original template, never text introduced by an earlier edit. When changing a prior replacement, return the same original find string with the new replacement; the runner will merge it into that prior operation. Account for every supplied page in the summary.
"""


def load_api_key() -> str:
	if os.environ.get("OLLAMA_API_KEY"):
		return os.environ["OLLAMA_API_KEY"]
	try:
		dedicated = subprocess.check_output(
			["opencode", "service", "get", "env", "OLLAMA_API_KEY"], text=True
		).strip()
	except subprocess.CalledProcessError:
		dedicated = ""
	if dedicated:
		return dedicated
	try:
		entries = json.loads(subprocess.check_output(["opencode", "auth", "export"], text=True))
		item = next(
			entry
			for entry in entries
			if entry.get("integrationID") == "ollama-cloud" and entry.get("active")
		)
		key = item["value"]["key"]
	except (subprocess.CalledProcessError, StopIteration, KeyError, json.JSONDecodeError) as error:
		raise ValueError(
			"No active Ollama Cloud credential. Set OLLAMA_API_KEY or configure one with opencode auth login."
		) from error
	if not key:
		raise ValueError("The active Ollama Cloud credential is empty")
	return key


def chat(api_key: str, model: str, messages: list[dict], max_tokens: int, timeout: int) -> dict:
	if "#" in model:
		model_name, effort = model.rsplit("#", 1)
	else:
		model_name, effort = model, "max"
	payload = {
		"model": model_name,
		"messages": messages,
		"reasoning_effort": effort,
		"response_format": {"type": "json_object"},
		"max_tokens": max_tokens,
		"temperature": 0.1,
		"stream": False,
	}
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
	choice = result["choices"][0]
	content = choice["message"].get("content", "")
	if not content.strip():
		reason = choice.get("finish_reason", "unknown")
		usage = result.get("usage", {})
		raise ValueError(f"Ollama Cloud returned an empty response (finish_reason={reason}, usage={usage})")
	return {
		"content": content,
		"model": result.get("model", model_name),
		"usage": result.get("usage", {}),
	}


def parse_json_response(content: str) -> dict:
	text = content.strip()
	if text.startswith("```"):
		text = text.removeprefix("```json").removeprefix("```").strip()
		if text.endswith("```"):
			text = text[:-3].strip()
	try:
		value = json.loads(text)
	except json.JSONDecodeError as error:
		raise ValueError(f"The model did not return valid JSON: {error}\n{text[:1000]}") from error
	if not isinstance(value, dict):
		raise ValueError("The model response must be a JSON object")
	return value


def template_snapshot(base: Path) -> str:
	lines, meta = extract_document_text(base)
	output = [f"# Paragraphs: {meta['paragraphs']}", f"# Tables: {meta['tables']}", *lines]
	for name, xml in read_docx_xml_parts(str(base)).items():
		if name == "word/document.xml":
			continue
		paragraphs = docx_edit.outermost_paragraphs(xml)
		text = "\n".join(paragraph.text for paragraph in paragraphs if paragraph.text.strip())
		if text:
			output.extend([f"# {name}", text])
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


def image_parts(images: list[str]) -> list[dict]:
	parts = []
	for image in images:
		encoded = base64.b64encode(Path(image).read_bytes()).decode("ascii")
		parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
	return parts


def record_call(output_dir: Path, name: str, messages: list[dict], response: dict) -> None:
	serializable_messages = []
	for message in messages:
		content = message["content"]
		if isinstance(content, str):
			serializable_messages.append(message)
		else:
			serializable_messages.append(
				{
					**message,
					"content": [
						part if part.get("type") == "text" else {"type": "image_url", "image_url": {"url": "<embedded page image>"}}
						for part in content
					],
				}
			)
	(output_dir / f"{name}-request.json").write_text(json.dumps(serializable_messages, indent=2) + "\n")
	(output_dir / f"{name}-response.json").write_text(json.dumps(response, indent=2) + "\n")


def apply_with_repair(
	api_key: str,
	model: str,
	base: Path,
	output_dir: Path,
	edit_script: dict,
	candidate: Path,
	report_path: Path,
	initial_messages: list[dict],
	timeout: int,
) -> tuple[dict, dict, list[dict]]:
	messages = list(initial_messages)
	for attempt in range(3):
		try:
			report = docx_edit.apply_edits(base, candidate, write_script(output_dir, edit_script))
			report_path.write_text(json.dumps(report, indent=2) + "\n")
			return edit_script, report, messages
		except (ValueError, KeyError, json.JSONDecodeError) as error:
			if attempt == 2:
				raise
			messages.append(
				{
					"role": "user",
					"content": (
						f"The edit script failed deterministic validation: {error}\n"
						f"Rejected edit script:\n{json.dumps(edit_script, indent=2)}\n\n"
						"Return a corrected drafting JSON object with a complete edit_script, flags, and summary. "
						"Every find string must be copied verbatim from the supplied template, and every expected count must match that original template."
					),
				}
			)
			response = chat(api_key, model, messages, 32768, timeout)
			record_call(output_dir, f"ollama-repair-{attempt + 1}", messages, response)
			messages.append({"role": "assistant", "content": response["content"]})
			edit_script = parse_json_response(response["content"])["edit_script"]
	return edit_script, {}, messages


def write_script(output_dir: Path, edit_script: dict) -> Path:
	path = output_dir / "edits.json"
	path.write_text(json.dumps(edit_script, indent=2) + "\n")
	return path


def merge_review_edits(edit_script: dict, additional_edits: list[dict]) -> dict:
	merged = json.loads(json.dumps(edit_script))
	for addition in additional_edits:
		if addition.get("op") == "replace_text":
			match = next(
				(
					edit
					for edit in merged["edits"]
					if edit.get("op") == "replace_text"
					and edit.get("find") == addition.get("find")
					and edit.get("parts") == addition.get("parts")
					and edit.get("within") == addition.get("within")
				),
				None,
			)
			if match is not None:
				match["replace"] = addition.get("replace", "")
				continue
		merged["edits"].append(addition)
	return merged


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
	client = json.loads(client_path.read_text())
	context = (
		f"Client record:\n{json.dumps(client, indent=2)}\n\n"
		f"Template text:\n{template_snapshot(base)}\n\n"
		"Written guidance:\n"
		+ "\n\n".join(path.read_text() for path in guidance)
	)
	messages = [
		{"role": "system", "content": SYSTEM_PROMPT},
		{"role": "user", "content": context},
	]
	print(f"Ollama Cloud: drafting with {model}", file=sys.stderr, flush=True)
	draft_response = chat(api_key, model, messages, 32768, timeout)
	record_call(output_dir, "ollama-draft", messages, draft_response)
	messages.append({"role": "assistant", "content": draft_response["content"]})
	draft = parse_json_response(draft_response["content"])
	candidate = output_dir / "candidate.docx"
	report_path = output_dir / "edit-report.json"
	edit_script, _, messages = apply_with_repair(
		api_key, model, base, output_dir, draft["edit_script"], candidate, report_path, messages, timeout
	)
	prompt_log = SYSTEM_PROMPT + "\n\n" + context + "\n\n"

	for iteration in range(3):
		layout = render_pages(candidate, output_dir / f"ollama-pages-{iteration + 1}", 110)
		diff = text_diff(base, candidate)
		review_messages = [
			{"role": "system", "content": REVIEW_PROMPT},
			{
				"role": "user",
				"content": (
					f"Client record:\n{json.dumps(client, indent=2)}\n\n"
					f"Template text:\n{template_snapshot(base)}\n\n"
					f"Candidate text:\n{template_snapshot(candidate)}\n\n"
					f"Text diff:\n{diff}\n\n"
					"Written guidance:\n"
					+ "\n\n".join(path.read_text() for path in guidance)
					+ f"\n\nReview these {len(layout['images'])} page images in order."
				),
			},
			{"role": "user", "content": image_parts(layout["images"])},
		]
		print(
			f"Ollama Cloud: reviewing {len(layout['images'])} page(s), iteration {iteration + 1}",
			file=sys.stderr,
			flush=True,
		)
		response = chat(api_key, model, review_messages, 65536, timeout)
		record_call(output_dir, f"ollama-review-{iteration + 1}", review_messages, response)
		review = parse_json_response(response["content"])
		prompt_log += REVIEW_PROMPT + "\n\n" + template_snapshot(candidate) + "\n\n" + diff + "\n\n"
		if not review.get("needs_revision"):
			candidate_hash = docx_edit.sha256(candidate.read_bytes())
			(output_dir / "flags.json").write_text(json.dumps(review.get("flags", []), indent=2) + "\n")
			(output_dir / "summary.md").write_text(review.get("summary", ""))
			(output_dir / "review.json").write_text(
				json.dumps(
					{
						"lily_type": "docx-agent-review",
						"version": 1,
						"candidate_sha256": candidate_hash,
						"content_reviewed": review.get("content_reviewed") is True,
						"formatting_reviewed": review.get("formatting_reviewed") is True,
						"reviewed_pages": [Path(image).name for image in layout["images"]],
					},
					indent=2,
				)
				+ "\n"
			)
			(output_dir / "agent-prompt.md").write_text(prompt_log)
			return prompt_log
		edit_script = merge_review_edits(edit_script, review.get("additional_edits", []))
		edit_script, _, _ = apply_with_repair(
			api_key,
			model,
			base,
			output_dir,
			edit_script,
			candidate,
			report_path,
			messages,
			timeout,
		)
		(output_dir / "edits.json").write_text(json.dumps(edit_script, indent=2) + "\n")
		iteration += 1
	raise ValueError("The model requested revisions after three reviewed candidates")
