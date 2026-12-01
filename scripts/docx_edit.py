# SPDX-License-Identifier: AGPL-3.0-or-later
"""Minimal, formatting-preserving edits to a copied DOCX package.

Text edits change only w:t contents. Structural edits add or remove whole
body paragraphs from an approved DOCX snippet, or clone one body paragraph's
formatting for new final text. Every other byte of XML and every other package
entry is preserved. The independent fidelity check proves that the resulting
differences have exactly those shapes.
"""

from __future__ import annotations

import argparse
import copy
import difflib
import hashlib
import html
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from docx_utils import is_variable_part

TAG_RE = re.compile(r"<(?P<closing>/)?(?P<name>[A-Za-z_][\w.-]*(?::[A-Za-z_][\w.-]*)?)\b[^>]*>")
TEXT_RE = re.compile(r"<w:t\b[^>]*>(?P<text>.*?)</w:t>|<w:t\b[^>]*/>", re.DOTALL)
PARA_ID_RE = re.compile(r"\bw14:paraId=\"([0-9A-Fa-f]+)\"")
PARA_ID_ATTR_RE = re.compile(r"\s+w14:(?:paraId|textId)=\"[^\"]*\"")
XML_SPACE_RE = re.compile(r"\s+xml:space=\"[^\"]*\"")
RELATIONSHIP_RE = re.compile(
	r"<(?:w:drawing|w:pict|w:object|w:footnoteReference|w:endnoteReference|"
	r"w:commentReference|w:fldSimple|w:instrText)\b|\br:(?:id|embed|link)="
)
TOKEN_RE = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)
TEMPLATE_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
DOCUMENT_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"


@dataclass
class TextNode:
	start: int
	end: int
	content_start: int
	content_end: int
	opening: str
	self_closing: bool
	text: str


@dataclass
class Paragraph:
	start: int
	end: int
	opening: str
	para_id: str | None
	direct_body: bool
	text_nodes: list[TextNode]
	text: str


def sha256(data: bytes | str) -> str:
	if isinstance(data, str):
		data = data.encode("utf-8")
	return hashlib.sha256(data).hexdigest()


def read_entries(path: Path) -> list[tuple[zipfile.ZipInfo, bytes]]:
	with zipfile.ZipFile(path) as archive:
		return [(copy.copy(info), archive.read(info.filename)) for info in archive.infolist()]


def write_entries(path: Path, entries: list[tuple[zipfile.ZipInfo, bytes]]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
	try:
		with zipfile.ZipFile(temporary, "w") as archive:
			for info, data in entries:
				archive.writestr(info, data)
		os.replace(temporary, path)
	finally:
		if temporary.exists():
			temporary.unlink()


def parse_text_nodes(xml: str, start: int = 0, end: int | None = None) -> list[TextNode]:
	end = len(xml) if end is None else end
	nodes = []
	for match in TEXT_RE.finditer(xml, start, end):
		opening_end = xml.find(">", match.start()) + 1
		self_closing = match.group(0).endswith("/>")
		content_start = opening_end if not self_closing else match.start()
		content_end = match.end() - len("</w:t>") if not self_closing else match.start()
		raw = "" if self_closing else match.group("text")
		nodes.append(
			TextNode(
				start=match.start(),
				end=match.end(),
				content_start=content_start,
				content_end=content_end,
				opening=xml[match.start() : opening_end],
				self_closing=self_closing,
				text=html.unescape(raw),
			)
		)
	return nodes


def parse_paragraphs(xml: str) -> list[Paragraph]:
	paragraphs = []
	open_paragraphs = []
	stack = []
	for match in TAG_RE.finditer(xml):
		name = match.group("name")
		closing = bool(match.group("closing"))
		self_closing = match.group(0).endswith("/>")
		if closing:
			if name == "w:p" and open_paragraphs:
				start, opening, direct_body = open_paragraphs.pop()
				nodes = parse_text_nodes(xml, start, match.end())
				para_id_match = PARA_ID_RE.search(opening)
				paragraphs.append(
					Paragraph(
						start=start,
						end=match.end(),
						opening=opening,
						para_id=para_id_match.group(1).upper() if para_id_match else None,
						direct_body=direct_body,
						text_nodes=nodes,
						text="".join(node.text for node in nodes),
					)
				)
			if stack and stack[-1] == name:
				stack.pop()
			continue
		direct_body = bool(stack and stack[-1] == "w:body" and not open_paragraphs)
		if name == "w:p":
			open_paragraphs.append((match.start(), match.group(0), direct_body))
			if self_closing:
				start, opening, direct = open_paragraphs.pop()
				para_id_match = PARA_ID_RE.search(opening)
				paragraphs.append(
					Paragraph(
						start=start,
						end=match.end(),
						opening=opening,
						para_id=para_id_match.group(1).upper() if para_id_match else None,
						direct_body=direct,
						text_nodes=[],
						text="",
					)
				)
		if not self_closing:
			stack.append(name)
	return sorted(paragraphs, key=lambda paragraph: paragraph.start)



def revised_node_texts(
	paragraph: Paragraph,
	start: int,
	end: int,
	replacement: str,
) -> list[str]:
	"""Replace one span while retaining unchanged words in their source runs."""
	nodes = paragraph.text_nodes
	old = paragraph.text
	old_span = old[start:end]
	old_tokens = TOKEN_RE.findall(old_span)
	new_tokens = TOKEN_RE.findall(replacement)
	ranges = []
	cursor = 0
	for node in nodes:
		ranges.append((cursor, cursor + len(node.text)))
		cursor += len(node.text)

	def pieces(text: str, text_offset: int) -> list[tuple[str, int]]:
		result = []
		for index, (node_start, node_end) in enumerate(ranges):
			left = max(text_offset, node_start)
			right = min(text_offset + len(text), node_end)
			if left < right:
				result.append((old[left:right], index))
		return result

	segments = pieces(old[:start], 0)
	matcher = difflib.SequenceMatcher(a=old_tokens, b=new_tokens, autojunk=False)
	old_positions = []
	position = 0
	for token in old_tokens:
		old_positions.append(position)
		position += len(token)
	for tag, a1, a2, b1, b2 in matcher.get_opcodes():
		if tag == "equal":
			for token_index in range(a1, a2):
				token_start = start + old_positions[token_index]
				token = old_tokens[token_index]
				segments.extend(pieces(token, token_start))
		elif tag in {"replace", "insert"} and b1 != b2:
			if a1 < len(old_positions):
				insert_at = start + old_positions[a1]
			else:
				insert_at = end
			node_index = len(nodes) - 1
			for index, (node_start, node_end) in enumerate(ranges):
				if node_start <= insert_at < node_end or (insert_at == node_end and node_start < node_end):
					node_index = index
					break
				if insert_at < node_start:
					node_index = index
					break
			segments.append(("".join(new_tokens[b1:b2]), node_index))
	segments.extend(pieces(old[end:], end))
	result = ["" for _ in nodes]
	for text, index in segments:
		result[index] += text
	return result


def replace_in_paragraph(paragraph_xml: str, start: int, end: int, replacement: str) -> str:
	paragraph = parse_paragraphs(paragraph_xml)[0]
	new_texts = revised_node_texts(paragraph, start, end, replacement)
	output = paragraph_xml
	for node, new_text in zip(reversed(paragraph.text_nodes), reversed(new_texts)):
		opening = node.opening
		if new_text[:1].isspace() or new_text[-1:].isspace():
			if "xml:space=" not in opening:
				opening = opening[:-1].rstrip("/") + ' xml:space="preserve">'
		replacement_xml = opening + escape(new_text) + "</w:t>"
		output = output[: node.start] + replacement_xml + output[node.end :]
	return output


def find_selector(paragraphs: list[Paragraph], selector: dict, label: str) -> Paragraph:
	candidates = [paragraph for paragraph in paragraphs if paragraph.direct_body]
	if para_id := selector.get("para_id"):
		matches = [p for p in candidates if p.para_id == str(para_id).upper()]
	elif anchor := selector.get("empty_before"):
		following = [p for p in candidates if anchor in p.text]
		if len(following) != 1:
			raise ValueError(f"{label} matched {len(following)} following body paragraphs; use a unique anchor")
		index = candidates.index(following[0])
		if index == 0 or candidates[index - 1].text.strip():
			raise ValueError(f"{label} requires an empty body paragraph immediately before the anchor")
		return candidates[index - 1]
	elif anchor := selector.get("anchor"):
		matches = [p for p in candidates if anchor in p.text]
	else:
		raise ValueError(f"{label} needs para_id, anchor, or empty_before")
	if len(matches) != 1:
		raise ValueError(f"{label} matched {len(matches)} body paragraphs; use a unique anchor")
	return matches[0]


def paragraph_skeleton(paragraph_xml: str) -> str:
	output = paragraph_xml
	for node in reversed(parse_text_nodes(paragraph_xml)):
		opening = XML_SPACE_RE.sub("", node.opening)
		if node.self_closing:
			opening = opening.rstrip("/>") + ">"
		output = output[: node.start] + opening + "</w:t>" + output[node.end :]
	return output


def outside_paragraphs(xml: str) -> str:
	paragraphs = parse_paragraphs(xml)
	outer = [
		p
		for p in paragraphs
		if not any(other.start < p.start and p.end <= other.end for other in paragraphs)
	]
	output = xml
	for paragraph in reversed(outer):
		output = output[: paragraph.start] + output[paragraph.end :]
	return output


def paragraph_key(paragraph: Paragraph, xml: str) -> str:
	if paragraph.para_id:
		return "id:" + paragraph.para_id
	return "xml:" + sha256(paragraph_skeleton(xml[paragraph.start : paragraph.end]))


def require_plain_paragraph(paragraph_xml: str, label: str) -> None:
	"""Refuse a paragraph that would duplicate more than its text and formatting."""
	if RELATIONSHIP_RE.search(paragraph_xml):
		raise ValueError(f"{label} contains a relationship, field, drawing, or note; use plain text paragraphs")
	if "<w:sectPr" in paragraph_xml:
		raise ValueError(f"{label} contains section properties")
	if re.search(r"<w:bookmark(?:Start|End)\b", paragraph_xml):
		raise ValueError(f"{label} contains a bookmark; use plain text paragraphs")


def snippet_paragraphs(path: Path, start: dict | None, end: dict | None) -> list[str]:
	entries = read_entries(path)
	document = next((data.decode("utf-8") for info, data in entries if info.filename == "word/document.xml"), None)
	if document is None:
		raise ValueError(f"Snippet has no word/document.xml: {path}")
	paragraphs = [p for p in parse_paragraphs(document) if p.direct_body]
	if start:
		first = find_selector(paragraphs, start, "snippet start")
		last = find_selector(paragraphs, end or start, "snippet end")
		if first.start > last.start:
			raise ValueError("Snippet start follows snippet end")
		paragraphs = [p for p in paragraphs if first.start <= p.start <= last.start]
	if not paragraphs:
		raise ValueError("Snippet contains no selected body paragraphs")
	xml = [document[p.start : p.end] for p in paragraphs]
	for paragraph in xml:
		require_plain_paragraph(paragraph, "Snippet")
	return xml


def without_paragraph_ids(paragraph_xml: str) -> str:
	paragraph = parse_paragraphs(paragraph_xml)[0]
	opening = PARA_ID_ATTR_RE.sub("", paragraph.opening)
	return opening + paragraph_xml[len(paragraph.opening) :]


def outermost_paragraphs(xml: str) -> list[Paragraph]:
	paragraphs = parse_paragraphs(xml)
	return [
		paragraph
		for paragraph in paragraphs
		if not any(other.start < paragraph.start and paragraph.end <= other.end for other in paragraphs)
	]


def replacement_matches(parts: dict[str, str], edit: dict) -> list[dict]:
	find = edit.get("find")
	if not isinstance(find, str) or not find or not isinstance(edit.get("replace"), str):
		raise ValueError(f"{edit.get('id') or 'replace_text'}: replace_text needs find and replace strings")
	selected_parts = edit.get("parts") or list(parts)
	unknown = set(selected_parts) - set(parts)
	if unknown:
		raise ValueError(f"{edit.get('id') or 'replace_text'}: unknown DOCX parts {sorted(unknown)}")
	matches = []
	for part in selected_parts:
		for paragraph_index, paragraph in enumerate(outermost_paragraphs(parts[part])):
			if within := edit.get("within"):
				if within not in paragraph.text:
					continue
			cursor = 0
			while (position := paragraph.text.find(find, cursor)) >= 0:
				matches.append(
					{
						"part": part,
						"paragraph": paragraph_index,
						"start": position,
						"end": position + len(find),
					}
				)
				cursor = position + len(find)
	return matches


def apply_replacements(
	parts: dict[str, str], edits: list[dict], original_matches: dict[int, list[dict]], touched: set[str]
) -> dict[int, int]:
	# Longer edits win overlapping spans. This prevents a short replacement from
	# being applied again inside a longer paragraph replacement.
	candidates = []
	for index, edit in enumerate(edits):
		if edit.get("op") != "replace_text":
			continue
		for match in original_matches[index]:
			candidates.append(
				{
					**match,
					"index": index,
					"length": len(edit["find"]),
				}
			)
	candidates.sort(key=lambda match: (-match["length"], match["index"], match["start"]))
	accepted = []
	for candidate in candidates:
		if any(
			candidate["part"] == other["part"]
			and candidate["paragraph"] == other["paragraph"]
			and candidate["start"] < other["end"]
			and other["start"] < candidate["end"]
			for other in accepted
		):
			continue
		accepted.append(candidate)
	counts = {index: 0 for index in original_matches}
	by_paragraph = {}
	for match in accepted:
		by_paragraph.setdefault((match["part"], match["paragraph"]), []).append(match)
	for (part, paragraph_index), matches in by_paragraph.items():
		xml = parts[part]
		paragraph = outermost_paragraphs(xml)[paragraph_index]
		paragraph_xml = xml[paragraph.start : paragraph.end]
		for match in sorted(matches, key=lambda match: match["start"], reverse=True):
			edit = edits[match["index"]]
			actual = paragraph.text[match["start"] : match["end"]]
			if paragraph_xml and actual != edit["find"]:
				raise ValueError(
					f"{edit.get('id') or 'replace_text'}: original paragraph mapping changed unexpectedly "
					f"at {part} paragraph {paragraph_index} offset {match['start']} "
					f"(actual={actual!r}, find={edit['find']!r})"
				)
			paragraph_xml = replace_in_paragraph(
				paragraph_xml, match["start"], match["end"], edit["replace"]
			)
			counts[match["index"]] += 1
		parts[part] = xml[: paragraph.start] + paragraph_xml + xml[paragraph.end :]
		touched.add(part)
	return counts


def apply_edits(base: Path, output: Path, script_path: Path) -> dict:
	if base.resolve() == output.resolve():
		raise ValueError("The candidate must not overwrite the base document")
	script = json.loads(script_path.read_text())
	if script.get("lily_type") != "docx-edit-script" or script.get("version") != 1:
		raise ValueError("Edit script must be docx-edit-script version 1")
	edits = script.get("edits")
	if not isinstance(edits, list):
		raise ValueError("Edit script needs an edits array")
	entries = read_entries(base)
	data = {info.filename: content for info, content in entries}
	parts = {
		name: content.decode("utf-8")
		for name, content in data.items()
		if is_variable_part(name)
	}
	touched = set()
	convert_dotx = base.suffix.lower() == ".dotx"
	if convert_dotx:
		if output.suffix.lower() != ".docx":
			raise ValueError("A .dotx base must produce a .docx candidate")
		content_types = data.get("[Content_Types].xml", b"").decode("utf-8")
		if content_types.count(TEMPLATE_CONTENT_TYPE) != 1:
			raise ValueError("The .dotx template content type was not found exactly once")
		touched.add("[Content_Types].xml")
	base_hash = sha256(base.read_bytes())
	deleted = []
	inserted = []
	operation_reports = []
	original_matches = {}
	deferred_replacements = []
	validation_parts = dict(parts)
	for index, edit in enumerate(edits):
		if edit.get("op") != "replace_text":
			continue
		matches = replacement_matches(parts, edit)
		sequential_matches = replacement_matches(validation_parts, edit)
		expected = edit.get("expected", 1)
		edit_id = edit.get("id") or f"edit-{index + 1}"
		if expected != "all" and expected not in {len(matches), len(sequential_matches)}:
			raise ValueError(
				f"{edit_id}: expected {expected} replacement(s), found {len(sequential_matches)}"
			)
		if not matches and not sequential_matches:
			raise ValueError(f"{edit_id}: text was not found")
		if not matches and sequential_matches:
			deferred_replacements.append(index)
		original_matches[index] = matches
		apply_replacements(validation_parts, [edit], {0: sequential_matches}, set())

	replacement_counts = apply_replacements(parts, edits, original_matches, touched)
	for index in deferred_replacements:
		edit = edits[index]
		matches = replacement_matches(parts, edit)
		# The single-edit call is rebuilt at position 0, so its match table is
		# keyed 0 rather than by its place in the full edit list.
		apply_replacements(parts, [edit], {0: matches}, touched)
		replacement_counts[index] += len(matches)
	for index, edit in enumerate(edits):
		op = edit.get("op")
		edit_id = edit.get("id") or f"edit-{index + 1}"
		if op == "replace_text":
			operation_reports.append(
				{
					"id": edit_id,
					"op": op,
					"replacements": replacement_counts[index],
					"original_matches": len(original_matches[index]),
				}
			)
			continue
		if op == "delete_range":
			xml = parts["word/document.xml"]
			paragraphs = parse_paragraphs(xml)
			first = find_selector(paragraphs, edit.get("start") or {}, f"{edit_id} start")
			last = find_selector(paragraphs, edit.get("end") or edit.get("start") or {}, f"{edit_id} end")
			if first.start > last.start:
				raise ValueError(f"{edit_id}: start follows end")
			removed = [p for p in paragraphs if p.direct_body and first.start <= p.start <= last.start]
			for paragraph in removed:
				paragraph_xml = xml[paragraph.start : paragraph.end]
				deleted.append(
					{
						"part": "word/document.xml",
						"edit": edit_id,
						"text": paragraph.text,
						"skeleton_sha256": sha256(paragraph_skeleton(paragraph_xml)),
					}
				)
			parts["word/document.xml"] = xml[: first.start] + xml[last.end :]
			touched.add("word/document.xml")
			operation_reports.append({"id": edit_id, "op": op, "paragraphs_deleted": len(removed)})
		elif op == "insert_snippet":
			snippet_value = edit.get("snippet")
			if not snippet_value:
				raise ValueError(f"{edit_id}: insert_snippet needs a snippet DOCX")
			snippet_path = Path(snippet_value).expanduser()
			if not snippet_path.is_absolute():
				snippet_path = script_path.parent / snippet_path
			snippet_path = snippet_path.resolve()
			new_paragraphs = snippet_paragraphs(
				snippet_path, edit.get("snippet_start"), edit.get("snippet_end")
			)
			xml = parts["word/document.xml"]
			anchor = find_selector(
				parse_paragraphs(xml), edit.get("after") or {}, f"{edit_id} after"
			)
			new_paragraphs = [without_paragraph_ids(paragraph) for paragraph in new_paragraphs]
			for paragraph in new_paragraphs:
				inserted.append(
					{
						"part": "word/document.xml",
						"edit": edit_id,
						"text": "".join(node.text for node in parse_text_nodes(paragraph)),
						"skeleton_sha256": sha256(paragraph_skeleton(paragraph)),
						"snippet": str(snippet_path),
					}
				)
			parts["word/document.xml"] = (
				xml[: anchor.end] + "".join(new_paragraphs) + xml[anchor.end :]
			)
			touched.add("word/document.xml")
			operation_reports.append({"id": edit_id, "op": op, "paragraphs_inserted": len(new_paragraphs)})
		elif op == "repeat_paragraph":
			text = edit.get("text")
			if not isinstance(text, str) or not text.strip():
				raise ValueError(f"{edit_id}: repeat_paragraph needs the complete text for the new paragraph")
			xml = parts["word/document.xml"]
			paragraphs = parse_paragraphs(xml)
			source = find_selector(paragraphs, edit.get("source") or {}, f"{edit_id} source")
			anchor = find_selector(paragraphs, edit.get("after") or {}, f"{edit_id} after")
			source_xml = xml[source.start : source.end]
			require_plain_paragraph(source_xml, f"{edit_id} source")
			if not source.text.strip():
				raise ValueError(
					f"{edit_id}: repeat_paragraph needs a source paragraph with visible text to clone"
				)
			replaced = replace_in_paragraph(source_xml, 0, len(source.text), text)
			clone = without_paragraph_ids(replaced)
			inserted.append(
				{
					"part": "word/document.xml",
					"edit": edit_id,
					"text": "".join(node.text for node in parse_text_nodes(clone)),
					"skeleton_sha256": sha256(paragraph_skeleton(clone)),
					"source_para_id": source.para_id,
				}
			)
			parts["word/document.xml"] = xml[: anchor.end] + clone + xml[anchor.end :]
			touched.add("word/document.xml")
			operation_reports.append({"id": edit_id, "op": op, "paragraphs_inserted": 1})
		else:
			raise ValueError(f"{edit_id}: unsupported operation {op!r}")

	new_entries = []
	for info, original in entries:
		name = info.filename
		if convert_dotx and name == "[Content_Types].xml":
			content = original.decode("utf-8").replace(TEMPLATE_CONTENT_TYPE, DOCUMENT_CONTENT_TYPE).encode("utf-8")
		else:
			content = parts[name].encode("utf-8") if name in touched else original
		new_entries.append((info, content))
	report = {
		"lily_type": "docx-edit-report",
		"version": 1,
		"base": str(base.resolve()),
		"candidate": str(output.resolve()),
		"base_sha256": base_hash,
		"operations": operation_reports,
		"deleted": deleted,
		"inserted": inserted,
		"touched_parts": sorted(touched),
		"dotx_content_type_converted": convert_dotx,
	}
	fidelity = check_fidelity_entries(entries, new_entries, report)
	report["fidelity"] = fidelity
	if not fidelity["ok"]:
		raise ValueError("Formatting fidelity check failed: " + "; ".join(fidelity["errors"]))
	write_entries(output, new_entries)
	report["candidate_sha256"] = sha256(output.read_bytes())
	return report


def check_fidelity_entries(
	base_entries: list[tuple[zipfile.ZipInfo, bytes]],
	candidate_entries: list[tuple[zipfile.ZipInfo, bytes]],
	report: dict,
) -> dict:
	errors = []
	base_map = {info.filename: data for info, data in base_entries}
	candidate_map = {info.filename: data for info, data in candidate_entries}
	if list(base_map) != list(candidate_map):
		errors.append("Package entries changed")
		return {"ok": False, "errors": errors}
	touched = set(report.get("touched_parts", []))
	for name in base_map:
		if name not in touched and base_map[name] != candidate_map[name]:
			errors.append(f"Untouched package entry changed: {name}")
	expected_deleted = Counter(item["skeleton_sha256"] for item in report.get("deleted", []))
	expected_inserted = Counter(item["skeleton_sha256"] for item in report.get("inserted", []))
	actual_deleted = Counter()
	actual_inserted = Counter()
	for name in sorted(touched):
		base_xml = base_map[name].decode("utf-8")
		candidate_xml = candidate_map[name].decode("utf-8")
		if name == "[Content_Types].xml" and report.get("dotx_content_type_converted"):
			expected = base_xml.replace(TEMPLATE_CONTENT_TYPE, DOCUMENT_CONTENT_TYPE)
			if candidate_xml != expected:
				errors.append("The .dotx content-type conversion changed additional XML")
			continue
		try:
			ET.fromstring(candidate_xml)
		except ET.ParseError as error:
			errors.append(f"Candidate XML is not well formed in {name}: {error}")
			continue
		if outside_paragraphs(base_xml) != outside_paragraphs(candidate_xml):
			errors.append(f"Non-paragraph XML changed in {name}")
		base_paragraphs = parse_paragraphs(base_xml)
		candidate_paragraphs = parse_paragraphs(candidate_xml)
		matcher = difflib.SequenceMatcher(
			a=[paragraph_key(p, base_xml) for p in base_paragraphs],
			b=[paragraph_key(p, candidate_xml) for p in candidate_paragraphs],
			autojunk=False,
		)
		for tag, a1, a2, b1, b2 in matcher.get_opcodes():
			if tag == "equal":
				for left, right in zip(base_paragraphs[a1:a2], candidate_paragraphs[b1:b2]):
					left_xml = base_xml[left.start : left.end]
					right_xml = candidate_xml[right.start : right.end]
					if paragraph_skeleton(left_xml) != paragraph_skeleton(right_xml):
						errors.append(f"Retained paragraph formatting changed in {name}: {left.text[:80]}")
				continue
			for paragraph in base_paragraphs[a1:a2]:
				actual_deleted[sha256(paragraph_skeleton(base_xml[paragraph.start : paragraph.end]))] += 1
			for paragraph in candidate_paragraphs[b1:b2]:
				actual_inserted[sha256(paragraph_skeleton(candidate_xml[paragraph.start : paragraph.end]))] += 1
	if actual_deleted != expected_deleted:
		errors.append("Deleted paragraphs do not match the edit report")
	if actual_inserted != expected_inserted:
		errors.append("Inserted paragraphs do not match the edit report")
	return {"ok": not errors, "errors": errors}


def check_fidelity(base: Path, candidate: Path, report_path: Path) -> dict:
	report = json.loads(report_path.read_text())
	if report.get("base_sha256") != sha256(base.read_bytes()):
		return {"ok": False, "errors": ["The base document does not match the edit report"]}
	result = check_fidelity_entries(read_entries(base), read_entries(candidate), report)
	result["candidate_sha256"] = sha256(candidate.read_bytes())
	if report.get("candidate_sha256") != result["candidate_sha256"]:
		result["ok"] = False
		result["errors"].append("The candidate does not match the edit report")
	return result


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	subparsers = parser.add_subparsers(dest="command", required=True)
	edit = subparsers.add_parser("edit")
	edit.add_argument("--base", required=True, type=Path)
	edit.add_argument("--edits", required=True, type=Path)
	edit.add_argument("--output", required=True, type=Path)
	edit.add_argument("--report", required=True, type=Path)
	fidelity = subparsers.add_parser("fidelity")
	fidelity.add_argument("--base", required=True, type=Path)
	fidelity.add_argument("--candidate", required=True, type=Path)
	fidelity.add_argument("--report", required=True, type=Path)
	args = parser.parse_args()
	try:
		if args.command == "edit":
			report = apply_edits(args.base, args.output, args.edits)
			args.report.parent.mkdir(parents=True, exist_ok=True)
			args.report.write_text(json.dumps(report, indent=2) + "\n")
			print(json.dumps({"output": str(args.output), "report": str(args.report), "fidelity": report["fidelity"]}, indent=2))
		else:
			result = check_fidelity(args.base, args.candidate, args.report)
			print(json.dumps(result, indent=2))
			if not result["ok"]:
				raise SystemExit(1)
	except (ValueError, KeyError, json.JSONDecodeError, zipfile.BadZipFile) as error:
		parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
	main()
