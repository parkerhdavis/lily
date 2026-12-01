# SPDX-License-Identifier: AGPL-3.0-or-later
"""Derive a tracked-changes review copy of a drafted DOCX package.

The drafting engine edits a copy of a template in place, so an attorney
reviewing the result has no record of what changed. This module rebuilds the
draft as a Word revision document: every changed span becomes a w:del run
holding the template's words and a w:ins run holding the draft's words, and a
paragraph that exists on only one side is deleted or inserted whole.

A replaced placeholder is cleared without a revision mark and its value
arrives as an insertion, which is what a hand edit looks like when tracking is
switched off to delete the placeholder and back on to type the value. The
substitution is recorded in the report, and verification treats the clearing
as applied rather than reversible.

The revision copy is proven against the two documents it came from. Accepting
every change reproduces the drafting candidate's visible text and run
formatting, and rejecting every change reproduces the template's text with
each recorded placeholder site left as a gap. A paragraph whose XML already
differed in spelling between the two files keeps the draft's own bytes and is
compared by wording alone, so serialization drift is never presented as an
edit. A revision that fails either comparison is not written.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from xml.sax.saxutils import quoteattr

from docx_edit import (
	TAG_RE,
	TOKEN_RE,
	outermost_paragraphs,
	paragraph_skeleton,
	parse_text_nodes,
	read_entries,
	sha256,
	write_entries,
)
from docx_utils import is_variable_part

DEFAULT_AUTHOR = "Lily"
PPR_RE = re.compile(r"<w:pPr\b[^>]*?(?:/>|>.*?</w:pPr>)", re.DOTALL)
FILL_RE = re.compile(r"\{\{[^}]+\}\}[.,;:]?\s*")

RPR_RE = re.compile(r"<w:rPr\b[^>]*>.*?</w:rPr>", re.DOTALL)
PARAGRAPH_OPEN_RE = re.compile(r"<w:p\b[^>]*>")
TEXT_OPEN_RE = re.compile(r"<w:t\b")
ELEMENT_RE = re.compile(r"<(?P<name>[\w:.-]+)(?P<attrs>[^>]*?)(?P<close>/?)>")
ATTRIBUTE_RE = re.compile(r'([\w:.-]+)="([^"]*)"')
TOGGLE_ELEMENTS = {
	"w:b",
	"w:bCs",
	"w:i",
	"w:iCs",
	"w:caps",
	"w:smallCaps",
	"w:strike",
	"w:dstrike",
	"w:vanish",
}
UNSUPPORTED_RUN = (
	"<w:tab",
	"<w:br",
	"<w:cr",
	"<w:drawing",
	"<w:pict",
	"<w:object",
	"<w:fldChar",
	"<w:instrText",
	"<w:footnoteReference",
	"<w:endnoteReference",
	"<w:commentReference",
	"<w:sym",
	"<w:noBreakHyphen",
	"<w:softHyphen",
)


@dataclass
class Piece:
	start: int
	end: int
	char_start: int
	char_end: int
	xml: str


class UnsupportedContent(ValueError):
	"""A paragraph holds content a tracked revision cannot reproduce."""


class ChangeIds:
	"""One monotonically increasing w:id for every revision element."""

	def __init__(self) -> None:
		self.value = 0

	def next(self) -> int:
		self.value += 1
		return self.value


def change_open(kind: str, change_id: int, author: str, date: str) -> str:
	return f"<w:{kind} w:id=\"{change_id}\" w:author={quoteattr(author)} w:date={quoteattr(date)}>"


def change_close(kind: str) -> str:
	return f"</w:{kind}>"


def run_spans(paragraph_xml: str) -> list[tuple[int, int]]:
	"""Outermost run spans; runs inside a drawing's text box are not body runs."""
	spans: list[tuple[int, int]] = []
	stack: list[int] = []
	for match in TAG_RE.finditer(paragraph_xml):
		if match.group("name") != "w:r":
			continue
		if match.group("closing"):
			if stack:
				spans.append((stack.pop(), match.end()))
		elif not match.group(0).endswith("/>"):
			stack.append(match.start())
	ordered = sorted(spans)
	outer: list[tuple[int, int]] = []
	for start, end in ordered:
		if outer and start < outer[-1][1]:
			continue
		outer.append((start, end))
	return outer


def run_text(run_xml: str) -> str:
	return direct_text(run_xml)


def run_shell(run_xml: str) -> str:
	"""The run's opening tag and its run properties, with no content children."""
	opening = re.match(r"<w:r\b[^>]*>", run_xml)
	if not opening:
		raise ValueError("Run has no opening tag")
	properties = RPR_RE.match(run_xml, opening.end())
	return run_xml[: properties.end()] if properties else run_xml[: opening.end()]


def run_children(run_xml: str) -> list[tuple[int, int]]:
	"""Top-level child spans of a run, excluding its properties."""
	start = len(run_shell(run_xml))
	end = run_xml.rfind("</w:r>")
	children: list[tuple[int, int]] = []
	depth = 0
	child_start = None
	for match in TAG_RE.finditer(run_xml, start, end if end > 0 else len(run_xml)):
		if match.group("closing"):
			depth -= 1
			if depth == 0 and child_start is not None:
				children.append((child_start, match.end()))
				child_start = None
		elif match.group(0).endswith("/>"):
			if depth == 0:
				children.append((match.start(), match.end()))
		else:
			if depth == 0:
				child_start = match.start()
			depth += 1
	return children


def split_complex_runs(paragraph_xml: str) -> str:
	"""Give every tab, break, or field in a run its own run.

	Splitting keeps the same run properties on both halves, so the paragraph
	reads and prints identically while every remaining text run holds nothing
	but text.
	"""
	output: list[str] = []
	cursor = 0
	for start, end in run_spans(paragraph_xml):
		run_xml = paragraph_xml[start:end]
		children = run_children(run_xml)
		if not children or all(TEXT_OPEN_RE.match(run_xml, one) for one, two in children):
			continue
		shell = run_shell(run_xml)
		output.append(paragraph_xml[cursor:start])
		for one, two in children:
			output.append(shell + run_xml[one:two] + "</w:r>")
		cursor = end
	output.append(paragraph_xml[cursor:])
	return "".join(output)


def run_prefix(run_xml: str) -> str:
	"""The run's opening and property elements, through the first w:t."""
	first = TEXT_OPEN_RE.search(run_xml)
	return run_xml[: first.start()] if first else run_xml


def require_simple_run(run_xml: str) -> None:
	for needle in UNSUPPORTED_RUN:
		if needle in run_xml:
			raise UnsupportedContent(f"a changed run holds {needle}>")


def direct_text(run_xml: str) -> str:
	"""The text a run prints itself, not text held by a drawing inside it."""
	spans = [span for span in run_children(run_xml) if TEXT_OPEN_RE.match(run_xml, span[0])]
	return "".join(
		node.text for node in parse_text_nodes(run_xml) if any(start <= node.start < end for start, end in spans)
	)


def masked_text(paragraph_xml: str) -> str:
	"""Everything the paragraph prints except field results Word recalculates."""
	markers: list[tuple[int, str]] = []
	for match in TAG_RE.finditer(paragraph_xml):
		if match.group(0).startswith("<w:fldChar"):
			kind = re.search(r'w:fldCharType="(\w+)"', match.group(0))
			markers.append((match.start(), kind.group(1) if kind else ""))
	text: list[str] = []
	for node in parse_text_nodes(paragraph_xml):
		in_result = False
		for position, kind in markers:
			if position > node.start:
				break
			if kind == "separate":
				in_result = True
			elif kind in {"begin", "end"}:
				in_result = False
		if not in_result:
			text.append(node.text)
	return "".join(text)


def pieces(paragraph_xml: str) -> list[Piece]:
	"""Text-bearing runs, ignoring field results Word will recalculate."""
	result: list[Piece] = []
	cursor = 0
	in_result = False
	for start, end in run_spans(paragraph_xml):
		xml = paragraph_xml[start:end]
		marker = re.search(r'w:fldCharType="(begin|separate|end)"', xml)
		if marker:
			kind = marker.group(1)
			if kind == "begin":
				in_result = False
			elif kind == "separate":
				in_result = True
			else:
				in_result = False
		text = direct_text(xml)
		if not text or in_result:
			continue
		length = len(text)
		result.append(Piece(start, end, cursor, cursor + length, xml))
		cursor += length
	return result


def run_with_text(run_xml: str, text: str) -> str:
	return run_prefix(run_xml) + f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def as_deleted(run_xml: str) -> str:
	"""Turn the run's text elements into deleted text, leaving other elements alone."""
	converted = re.sub(r"<w:t(?=[\s/>])", "<w:delText", run_xml)
	return converted.replace("</w:t>", "</w:delText>")


def paragraph_mark(paragraph_xml: str, marker: str) -> str:
	"""Add an inserted/deleted paragraph-mark revision to the paragraph properties."""
	match = PPR_RE.search(paragraph_xml)
	if not match:
		opening = PARAGRAPH_OPEN_RE.match(paragraph_xml)
		if not opening:
			raise ValueError("Paragraph has no opening tag")
		return paragraph_xml[: opening.end()] + f"<w:pPr><w:rPr>{marker}</w:rPr></w:pPr>" + paragraph_xml[opening.end() :]
	properties = match.group(0)
	if properties.endswith("/>"):
		replacement = f"<w:pPr><w:rPr>{marker}</w:rPr></w:pPr>"
	else:
		run_properties = RPR_RE.search(properties)
		if run_properties:
			cut = run_properties.end() - len("</w:rPr>")
			replacement = properties[:cut] + marker + properties[cut:]
		else:
			replacement = properties[: -len("</w:pPr>")] + f"<w:rPr>{marker}</w:rPr></w:pPr>"
	return paragraph_xml[: match.start()] + replacement + paragraph_xml[match.end() :]


def wrap_paragraph(
	paragraph_xml: str, kind: str, ids: ChangeIds, author: str, date: str
) -> tuple[str, int]:
	"""Mark a whole paragraph as inserted or deleted, including its paragraph mark."""
	marker = f'<w:{kind} w:id="{ids.next()}" w:author={quoteattr(author)} w:date={quoteattr(date)}/>'
	marked = paragraph_mark(paragraph_xml, marker)
	output: list[str] = []
	cursor = 0
	count = 1
	for start, end in run_spans(marked):
		run_xml = marked[start:end]
		if not parse_text_nodes(run_xml):
			continue
		body = as_deleted(run_xml) if kind == "del" else run_xml
		output.append(marked[cursor:start])
		output.append(change_open(kind, ids.next(), author, date) + body + change_close(kind))
		cursor = end
		count += 1
	output.append(marked[cursor:])
	return "".join(output), count


def inline_paragraph(
	base_xml: str, candidate_xml: str, ids: ChangeIds, author: str, date: str
) -> tuple[str, int, int, bool]:
	"""Mark the word-level differences between two versions of one paragraph.

	Replacing a template placeholder is not a revision to read, so the filled
	value is written as ordinary draft text and recorded separately. Every
	other change stays a deletion and an insertion.
	"""
	base_xml = split_complex_runs(base_xml)
	candidate_xml = split_complex_runs(candidate_xml)
	runs = pieces(base_xml)
	base_text = "".join(run_text(piece.xml) for piece in runs)
	candidate_text = "".join(run_text(piece.xml) for piece in pieces(candidate_xml))
	whole_base = masked_text(base_xml)
	whole_candidate = masked_text(candidate_xml)
	if not runs:
		if whole_base != whole_candidate:
			raise UnsupportedContent("a paragraph prints through a drawing or text box")
		return base_xml, 0, 0, False, []
	run_at: list[int] = []
	for index, piece in enumerate(runs):
		run_at.extend([index] * (piece.char_end - piece.char_start))

	draft_runs = pieces(candidate_xml)
	draft_at: list[int] = []
	for index, piece in enumerate(draft_runs):
		draft_at.extend([index] * (piece.char_end - piece.char_start))

	def run_at_draft(position: int) -> str | None:
		if not draft_runs:
			return None
		index = draft_at[position] if position < len(draft_at) else len(draft_runs) - 1
		return draft_runs[index].xml

	def offsets(tokens: list[str]) -> list[int]:
		positions: list[int] = []
		cursor = 0
		for token in tokens:
			positions.append(cursor)
			cursor += len(token)
		return positions

	base_tokens = TOKEN_RE.findall(base_text)
	candidate_tokens = TOKEN_RE.findall(candidate_text)
	base_positions = offsets(base_tokens)
	candidate_positions = offsets(candidate_tokens)
	if (base_positions[-1] + len(base_tokens[-1]) if base_tokens else 0) != len(base_text):
		raise ValueError("Paragraph text was not fully tokenized")

	atoms: list[dict] = []
	fills: list[tuple[str, str, int, int, str]] = []

	def emit_base(kind: str, start: int, end: int, draft_start: int | None = None) -> None:
		origin = start
		while start < end:
			run = run_at[start]
			stop = min(end, runs[run].char_end)
			atom = {"kind": kind, "text": base_text[start:stop], "run": run}
			if draft_start is not None:
				atom["draft"] = run_at_draft(draft_start + (start - origin))
			atoms.append(atom)
			start = stop

	def emit_insert(text: str, anchor: int, candidate_start: int) -> None:
		if not text:
			return
		run = run_at[anchor] if anchor < len(run_at) else len(runs) - 1
		# Inserted words take the draft's formatting so that accepting the
		# change reproduces the draft exactly.
		draft_run = run_at_draft(candidate_start)
		atoms.append({"kind": "ins", "text": text, "run": run, "draft": draft_run})

	matcher = difflib.SequenceMatcher(a=base_tokens, b=candidate_tokens, autojunk=False)
	operations = []
	for tag, a1, a2, b1, b2 in matcher.get_opcodes():
		start = base_positions[a1] if a1 < len(base_tokens) else len(base_text)
		end = base_positions[a2 - 1] + len(base_tokens[a2 - 1]) if a2 > a1 else start
		candidate_start = candidate_positions[b1] if b1 < len(candidate_tokens) else len(candidate_text)
		candidate_end = (
			candidate_positions[b2 - 1] + len(candidate_tokens[b2 - 1]) if b2 > b1 else candidate_start
		)
		operations.append(
			{
				"tag": tag,
				"start": start,
				"end": end,
				"candidate_start": candidate_start,
				"candidate_end": candidate_end,
			}
		)
	# A placeholder and its value can diff as several edits around a shared
	# space, so a run of edits that spans one placeholder is treated as one fill.
	units = []
	index = 0
	while index < len(operations):
		operation = operations[index]
		if operation["tag"] == "equal":
			units.append(operation)
			index += 1
			continue
		last = index
		while (
			last + 2 < len(operations)
			and operations[last + 1]["tag"] == "equal"
			and not base_text[operations[last + 1]["start"] : operations[last + 1]["end"]].strip()
			and operations[last + 2]["tag"] != "equal"
		):
			last += 2
		span = base_text[operation["start"] : operations[last]["end"]]
		if last > index and FILL_RE.fullmatch(span):
			units.append(
				{
					"tag": "fill",
					"start": operation["start"],
					"end": operations[last]["end"],
					"candidate_start": operation["candidate_start"],
					"candidate_end": operations[last]["candidate_end"],
				}
			)
		else:
			units.append(operation)
			index += 1
			continue
		index = last + 1

	for unit in units:
		start = unit["start"]
		end = unit["end"]
		candidate_start = unit["candidate_start"]
		replacement = candidate_text[candidate_start : unit["candidate_end"]]
		old = base_text[start:end]
		is_fill = unit["tag"] == "fill" or (
			unit["tag"] != "equal" and replacement and FILL_RE.fullmatch(old)
		)
		if is_fill:
			# The placeholder leaves without a revision mark and the value
			# arrives as an insertion, the way a hand edit reads when tracking
			# is switched off to clear the placeholder and back on to type.
			emit_insert(replacement, start, candidate_start)
			token_end = old.index("}}") + len("}}")
			suffix = old[token_end:]
			value = replacement[: -len(suffix)] if suffix and replacement.endswith(suffix) else replacement
			fills.append((old[:token_end], value, start, end, replacement))
		elif unit["tag"] == "equal":
			emit_base("equal", start, end, candidate_start)
		else:
			emit_base("del", start, end)
			emit_insert(replacement, start, candidate_start)

	by_run: dict[int, list[dict]] = {}
	for atom in atoms:
		by_run.setdefault(atom["run"], []).append(atom)
	touched = {atom["run"] for atom in atoms if atom["kind"] != "equal"}
	consumed: set[int] = set()
	for _, _, start, end, _ in fills:
		consumed.update(run_at[start:end])
	consumed -= set(by_run)
	output: list[str] = []
	cursor = 0
	insertions = 0
	deletions = 0
	for index, piece in enumerate(runs):
		if index not in by_run:
			if index in consumed:
				# A run holding only placeholder text simply leaves.
				output.append(base_xml[cursor : piece.start])
				cursor = piece.end
			continue
		require_simple_run(piece.xml)
		output.append(base_xml[cursor : piece.start])
		for atom in by_run[index]:
			if atom["kind"] in {"equal", "fill"}:
				output.append(run_with_text(atom.get("draft") or piece.xml, atom["text"]))
			elif atom["kind"] == "ins":
				output.append(change_open("ins", ids.next(), author, date))
				output.append(run_with_text(atom.get("draft") or piece.xml, atom["text"]))
				output.append(change_close("ins"))
				insertions += 1
			else:
				output.append(change_open("del", ids.next(), author, date))
				output.append(as_deleted(run_with_text(piece.xml, atom["text"])))
				output.append(change_close("del"))
				deletions += 1
		cursor = piece.end
	output.append(base_xml[cursor:])
	result = "".join(output)
	drifted = any(
		atom["kind"] == "equal" and atom.get("draft") and run_prefix(atom["draft"]) != run_prefix(runs[atom["run"]].xml)
		for atom in atoms
	)
	base_properties = PPR_RE.search(base_xml)
	candidate_properties = PPR_RE.search(candidate_xml)
	if (
		base_properties
		and candidate_properties
		and canonical_properties(base_properties.group(0))
		!= canonical_properties(candidate_properties.group(0))
	):
		# Paragraph properties come from the draft when the two copies spell
		# them differently, so accepting the revision lands on the draft's own
		# paragraph definition.
		result = (
			result[: base_properties.start()]
			+ candidate_properties.group(0)
			+ result[base_properties.end() :]
		)
		drifted = True
	if not insertions and not deletions and whole_base != whole_candidate:
		raise UnsupportedContent("a change sits inside a drawing or text box")
	return result, insertions, deletions, drifted, fills


def alignment_key(paragraph, xml: str) -> str:
	"""A paragraph's structure, ignoring XML spelling and the words it holds."""
	skeleton = paragraph_skeleton(xml[paragraph.start : paragraph.end])
	return sha256(canonical_properties(skeleton))


def text_key(paragraph) -> str:
	return re.sub(r"\s+", " ", paragraph.text).strip()


def pair_in_order(lefts, rights) -> list[tuple[str, object, object]]:
	"""Pair two runs of paragraphs by order, keeping each pair one paragraph.

	A value written into a numbered or indented line stays that line, so the
	review copy keeps the list's numbering and spacing instead of renumbering
	around a deleted paragraph.
	"""
	operations: list[tuple[str, object, object]] = []
	pairs = min(len(lefts), len(rights))
	for offset in range(pairs):
		left = lefts[offset]
		right = rights[offset]
		if bool(left.text.strip()) != bool(right.text.strip()):
			operations.append(("delete", left, None))
			operations.append(("insert", None, right))
		else:
			operations.append(("inline", left, right))
	for paragraph in lefts[pairs:]:
		operations.append(("delete", paragraph, None))
	for paragraph in rights[pairs:]:
		operations.append(("insert", None, paragraph))
	return operations


def align_gap(lefts, rights) -> list[tuple[str, object, object]]:
	"""Align paragraphs whose structure changed, anchoring on identical wording."""
	if not lefts:
		return [("insert", None, paragraph) for paragraph in rights]
	if not rights:
		return [("delete", paragraph, None) for paragraph in lefts]
	matcher = difflib.SequenceMatcher(
		a=[text_key(paragraph) for paragraph in lefts],
		b=[text_key(paragraph) for paragraph in rights],
		autojunk=False,
	)
	operations: list[tuple[str, object, object]] = []
	for tag, a1, a2, b1, b2 in matcher.get_opcodes():
		if tag == "equal":
			for offset in range(a2 - a1):
				operations.append(("inline", lefts[a1 + offset], rights[b1 + offset]))
			continue
		operations.extend(pair_in_order(lefts[a1:a2], rights[b1:b2]))
	return operations


def align(base_xml: str, candidate_xml: str) -> list[tuple[str, object, object]]:
	"""Pair paragraphs across the two documents, in reading order."""
	base_paragraphs = outermost_paragraphs(base_xml)
	candidate_paragraphs = outermost_paragraphs(candidate_xml)
	keys = [alignment_key(paragraph, base_xml) for paragraph in base_paragraphs]
	candidate_keys = [alignment_key(paragraph, candidate_xml) for paragraph in candidate_paragraphs]
	matcher = difflib.SequenceMatcher(a=keys, b=candidate_keys, autojunk=False)
	operations: list[tuple[str, object, object]] = []
	for tag, a1, a2, b1, b2 in matcher.get_opcodes():
		if tag == "equal":
			for offset in range(a2 - a1):
				operations.append(("inline", base_paragraphs[a1 + offset], candidate_paragraphs[b1 + offset]))
			continue
		operations.extend(align_gap(base_paragraphs[a1:a2], candidate_paragraphs[b1:b2]))
	return operations


def tracked_part(
	base_xml: str, candidate_xml: str, ids: ChangeIds, author: str, date: str
) -> tuple[str, dict]:
	operations = align(base_xml, candidate_xml)
	output: list[str] = []
	cursor = 0
	stats = {
		"insertions": 0,
		"deletions": 0,
		"inserted_paragraphs": 0,
		"deleted_paragraphs": 0,
		"revised_paragraphs": 0,
		"drifted_paragraphs": [],
		"filled_paragraphs": {},
		"fills": {},
	}
	base_index = 0
	for kind, left, right in operations:
		if kind == "inline":
			paragraph_xml = base_xml[left.start : left.end]
			candidate_xml_paragraph = candidate_xml[right.start : right.end]
			revised, insertions, deletions, drifted, fills = inline_paragraph(
				paragraph_xml, candidate_xml_paragraph, ids, author, date
			)
			if not insertions and not deletions and paragraph_xml != candidate_xml_paragraph:
				# Same words, different XML spelling: keep the draft's own bytes
				# rather than presenting serialization drift as a revision.
				if not fills:
					drifted = True
				revised = candidate_xml_paragraph
			if drifted:
				stats["drifted_paragraphs"].append(base_index)
			if fills:
				stats["filled_paragraphs"][str(base_index)] = [
					[start, end] for *_, start, end, _ in fills
				]
				for token, value, *_ in fills:
					entry = stats["fills"].setdefault(token, {"token": token, "value": value, "count": 0})
					entry["count"] += 1
			output.append(base_xml[cursor : left.start])
			output.append(revised)
			cursor = left.end
			base_index += 1
			stats["insertions"] += insertions
			stats["deletions"] += deletions
			if insertions or deletions:
				stats["revised_paragraphs"] += 1
		elif kind == "delete":
			output.append(base_xml[cursor : left.start])
			base_index += 1
			marked, count = wrap_paragraph(base_xml[left.start : left.end], "del", ids, author, date)
			output.append(marked)
			cursor = left.end
			stats["deletions"] += count
			stats["deleted_paragraphs"] += 1
		else:
			marked, count = wrap_paragraph(candidate_xml[right.start : right.end], "ins", ids, author, date)
			output.append(marked)
			stats["insertions"] += count
			stats["inserted_paragraphs"] += 1
	output.append(base_xml[cursor:])
	return "".join(output), stats


def strip_paragraphs_with_marker(xml: str, kind: str) -> str:
	"""Remove whole paragraphs whose paragraph mark carries an ins/del revision."""
	needle = f"<w:{kind} "
	spans = []
	for paragraph in outermost_paragraphs(xml):
		body = xml[paragraph.start : paragraph.end]
		properties = PPR_RE.search(body)
		if properties and needle in properties.group(0):
			spans.append((paragraph.start, paragraph.end))
	for start, end in reversed(spans):
		xml = xml[:start] + xml[end:]
	return xml


def drop_paragraph_mark(xml: str, kind: str) -> str:
	"""Remove a revision marker from paragraph properties, with any empty rPr it created."""

	def clean(match: re.Match) -> str:
		properties = match.group(0)
		if not re.search(rf"<w:{kind}\b", properties):
			return properties
		properties = re.sub(rf"<w:{kind}\b[^>]*/>", "", properties)
		return properties.replace("<w:rPr></w:rPr>", "")

	return PPR_RE.sub(clean, xml)


def accept_changes(xml: str) -> str:
	xml = strip_paragraphs_with_marker(xml, "del")
	xml = drop_paragraph_mark(xml, "ins")
	xml = re.sub(r"<w:del\b[^>]*/>", "", xml)
	xml = re.sub(r"<w:del\b[^>]*>.*?</w:del>", "", xml, flags=re.DOTALL)
	xml = re.sub(r"<w:ins\b[^>]*/>", "", xml)
	return re.sub(r"</?w:ins\b[^>]*>", "", xml)


def reject_changes(xml: str) -> str:
	xml = strip_paragraphs_with_marker(xml, "ins")
	xml = drop_paragraph_mark(xml, "del")
	xml = re.sub(r"<w:ins\b[^>]*/>", "", xml)
	xml = re.sub(r"<w:ins\b[^>]*>.*?</w:ins>", "", xml, flags=re.DOTALL)
	xml = re.sub(r"<w:del\b[^>]*/>", "", xml)
	xml = re.sub(r"</?w:del\b[^>]*>", "", xml)
	return xml.replace("<w:delText", "<w:t").replace("</w:delText>", "</w:t>")


def canonical_element(match: re.Match) -> str:
	"""Order attributes and spell toggles one way, for comparison only."""
	name = match.group("name")
	pairs = sorted(ATTRIBUTE_RE.findall(match.group("attrs") or ""))
	if name == "w:tab":
		pairs = [(key, value) for key, value in pairs if not (key == "w:leader" and value == "none")]
	if name in TOGGLE_ELEMENTS:
		pairs = [
			(key, "false" if value.lower() in {"0", "false", "off"} else "true" if key == "w:val" else value)
			for key, value in pairs
		]
	attributes = "".join(f' {key}="{value}"' for key, value in pairs)
	return f"<{name}{attributes}{match.group('close')}>"


def canonical_properties(xml: str) -> str:
	canonical = ELEMENT_RE.sub(canonical_element, xml)
	return canonical.replace("<w:rPr></w:rPr>", "")


def paragraph_signature(paragraph, xml: str) -> tuple:
	"""Visible content and formatting, ignoring text Word recalculates."""
	body = xml[paragraph.start : paragraph.end]
	properties = PPR_RE.search(body)
	stream: list[tuple[str, str]] = []
	for piece in pieces(body):
		text = run_text(piece.xml)
		properties_match = RPR_RE.search(piece.xml)
		run_properties = canonical_properties(properties_match.group(0)) if properties_match else ""
		if stream and stream[-1][1] == run_properties:
			stream[-1] = (stream[-1][0] + text, run_properties)
		else:
			stream.append((text, run_properties))
	content = "".join(text for text, _ in stream)
	return (content, canonical_properties(properties.group(0)) if properties else "", tuple(stream))


def document_signature(xml: str) -> list[tuple]:
	return [paragraph_signature(paragraph, xml) for paragraph in outermost_paragraphs(xml)]


def first_difference(left: list[tuple], right: list[tuple], relaxed: set[int] | None = None) -> str:
	relaxed = relaxed or set()
	for index, (one, other) in enumerate(zip(left, right)):
		if index in relaxed:
			if one[0] != other[0]:
				return f"paragraph {index} text: {one[0][:80]!r} != {other[0][:80]!r}"
			continue
		if one != other:
			return f"paragraph {index}: {one[0][:80]!r} != {other[0][:80]!r}"
	if len(left) != len(right):
		return f"paragraph count {len(left)} != {len(right)}"
	return ""


def tracked_bytes(
	base: Path, candidate: Path, author: str, date: str
) -> tuple[list[tuple[zipfile.ZipInfo, bytes]], dict]:
	base_entries = read_entries(base)
	candidate_entries = read_entries(candidate)
	base_map = {info.filename: data for info, data in base_entries}
	candidate_map = {info.filename: data for info, data in candidate_entries}
	missing = [
		name
		for name in candidate_map
		if name not in base_map and name.endswith(".xml") and is_variable_part(name)
	]
	if missing:
		raise ValueError(f"The template has no package entry for {sorted(missing)}")
	for name in candidate_map:
		if not name.endswith(".xml") or not is_variable_part(name):
			continue
		for label, data in (("template", base_map[name]), ("draft", candidate_map[name])):
			if b"<w:ins " in data or b"<w:del " in data:
				raise ValueError(f"The {label} already contains tracked changes in {name}")
	ids = ChangeIds()
	parts: dict[str, dict] = {}
	unrevised: dict[str, str] = {}
	updated: dict[str, bytes] = {}
	for name, original in candidate_map.items():
		if not name.endswith(".xml") or not is_variable_part(name):
			continue
		if name not in base_map:
			unrevised[name] = "the template has no such part"
			continue
		base_xml = base_map[name].decode("utf-8")
		candidate_xml = original.decode("utf-8")
		if base_xml == candidate_xml:
			continue
		try:
			revised, stats = tracked_part(base_xml, candidate_xml, ids, author, date)
		except UnsupportedContent as error:
			if name == "word/document.xml":
				raise
			# A header, footer, or note that draws a rule, frame, or text box is
			# carried from the draft unchanged rather than half revised.
			unrevised[name] = str(error)
			continue
		ET.fromstring(revised)
		parts[name] = stats
		updated[name] = revised.encode("utf-8")
	entries = [
		(info, updated.get(info.filename, data)) for info, data in candidate_entries
	]
	return entries, parts, unrevised


def verify(base: Path, candidate: Path, entries: list[tuple[zipfile.ZipInfo, bytes]], parts: dict) -> dict:
	tracked_map = {info.filename: data for info, data in entries}
	base_map = {info.filename: data for info, data in read_entries(base)}
	candidate_map = {info.filename: data for info, data in read_entries(candidate)}
	errors: list[str] = []
	for name in parts:
		base_xml = base_map[name].decode("utf-8")
		candidate_xml = candidate_map[name].decode("utf-8")
		tracked_xml = tracked_map[name].decode("utf-8")
		accepted = accept_changes(tracked_xml)
		rejected = reject_changes(tracked_xml)
		try:
			ET.fromstring(accepted)
			ET.fromstring(rejected)
		except ET.ParseError as error:
			errors.append(f"{name}: accepting or rejecting changes produced invalid XML: {error}")
			continue
		difference = first_difference(document_signature(accepted), document_signature(candidate_xml))
		if difference:
			errors.append(f"{name}: accepting every change does not reproduce the draft ({difference})")
		base_signature = document_signature(base_xml)
		expected = list(base_signature)
		filled = {int(index): spans for index, spans in parts[name].get("filled_paragraphs", {}).items()}
		for index, spans in filled.items():
			if index >= len(expected):
				errors.append(f"{name}: a token fill names a paragraph that does not exist")
				continue
			text = expected[index][0]
			for start, end in reversed(spans):
				# Rejecting the value leaves nothing behind, because the
				# placeholder was cleared with tracking switched off.
				text = text[:start] + text[end:]
			expected[index] = (text, "", ())
		difference = first_difference(
			document_signature(rejected),
			expected,
			set(parts[name].get("drifted_paragraphs", [])) | set(filled),
		)
		if difference:
			errors.append(
				f"{name}: rejecting every change does not reproduce the template with its token fills ({difference})"
			)
		if "<w:delText" in accepted:
			errors.append(f"{name}: accepted text still holds deleted words")
		for kind, attribute in (("ins", "w:author"), ("del", "w:author")):
			for match in re.finditer(rf"<w:{kind}\b[^>]*>", tracked_xml):
				if attribute not in match.group(0) or "w:date=" not in match.group(0) or "w:id=" not in match.group(0):
					errors.append(f"{name}: a {kind} revision is missing its author, date, or id")
					break
		stats = parts[name]
		if tracked_xml.count("<w:ins ") != stats["insertions"]:
			errors.append(f"{name}: inserted revisions do not match the report")
		if tracked_xml.count("<w:del ") != stats["deletions"]:
			errors.append(f"{name}: deleted revisions do not match the report")
	return {"ok": not errors, "errors": errors}


def build_tracked(
	base: Path, candidate: Path, output: Path, author: str = DEFAULT_AUTHOR, date: str | None = None
) -> dict:
	if base.resolve() == candidate.resolve() or output.resolve() in {base.resolve(), candidate.resolve()}:
		raise ValueError("The template, the draft, and the revision copy must be three different files")
	if output.suffix.lower() != ".docx":
		raise ValueError("The revision copy must be a .docx")
	date = date or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
	if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", date):
		raise ValueError("The revision date must be an ISO 8601 UTC timestamp like 2026-12-01T09:30:00Z")
	entries, parts, unrevised = tracked_bytes(base, candidate, author, date)
	verification = verify(base, candidate, entries, parts)
	report = {
		"lily_type": "docx-tracked-report",
		"version": 1,
		"base": str(base.resolve()),
		"candidate": str(candidate.resolve()),
		"output": str(output.resolve()),
		"author": author,
		"date": date,
		"base_sha256": sha256(base.read_bytes()),
		"candidate_sha256": sha256(candidate.read_bytes()),
		"parts": parts,
		"unrevised_parts": unrevised,
		"verification": verification,
	}
	if not verification["ok"]:
		raise ValueError("Tracked-change verification failed: " + "; ".join(verification["errors"]))
	write_entries(output, entries)
	report["output_sha256"] = sha256(output.read_bytes())
	return report


def main() -> None:
	parser = argparse.ArgumentParser(description=__doc__)
	command = parser.add_subparsers(dest="command", required=True)
	tracked = command.add_parser("build", help="Build a tracked-changes review copy")
	tracked.add_argument("--base", required=True, type=Path, help="Template the draft was made from")
	tracked.add_argument("--candidate", required=True, type=Path, help="Finished client draft")
	tracked.add_argument("--output", required=True, type=Path, help="Revision copy to write")
	tracked.add_argument("--report", required=True, type=Path, help="Revision report JSON")
	tracked.add_argument("--author", default=DEFAULT_AUTHOR)
	tracked.add_argument("--date", default=None)
	args = parser.parse_args()
	try:
		report = build_tracked(args.base, args.candidate, args.output, args.author, args.date)
		args.report.parent.mkdir(parents=True, exist_ok=True)
		args.report.write_text(json.dumps(report, indent=2) + "\n")
		print(json.dumps({"output": str(args.output), "report": str(args.report), "verification": report["verification"]}, indent=2))
	except (ValueError, KeyError, zipfile.BadZipFile) as error:
		parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
	main()
