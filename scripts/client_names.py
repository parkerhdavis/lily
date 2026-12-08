#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The firm's client-name and status-suffix conventions for client files.

A document name is ``<Document> - <Name> (<status>)``. The name is the full
client name: ``First Last`` for one client, ``FirstA and FirstB Surname`` for
a couple sharing a surname, and ``FirstA LastA and FirstB LastB`` for a couple
whose surnames differ. Names are ordered by surname and then first name, so a
couple reads the same way in every file.

The status suffix is the file's lifecycle state, not a property of its
contents: ``(draft)`` is a working draft, ``(ready)`` is signature-ready, and
``(signed)`` is executed. ``(review)`` is the retired marker Lily used before
the six-step lifecycle; it is read as a draft and rewritten by Organize.
"""

from __future__ import annotations

import re
from pathlib import Path

DRAFT_SUFFIX = " (draft)"
READY_SUFFIX = " (ready)"
SIGNED_SUFFIX = " (signed)"
LEGACY_REVIEW_SUFFIX = " (review)"
STATUS_SUFFIXES = (DRAFT_SUFFIX, READY_SUFFIX, SIGNED_SUFFIX)
ALL_STATUS_SUFFIXES = (*STATUS_SUFFIXES, LEGACY_REVIEW_SUFFIX)

# Characters a client name may not carry into a file name. The list matches
# the machine-wide file-name rule; a comma is safe and is left alone.
_UNSAFE = re.compile(r'[<>:"/\\|?*#^\[\]\x00-\x1f]')
_PARENTHETICAL = re.compile(r"\s*\([^)]*\)")
_ENTITY = re.compile(r"\b(?:SNT|LLC|Inc|Esq|Trust)\b", re.IGNORECASE)


def strip_status_suffix(stem: str) -> str:
	"""The document stem without any status or legacy review marker."""
	lowered = stem.casefold()
	for suffix in ALL_STATUS_SUFFIXES:
		if lowered.endswith(suffix.casefold()):
			return stem[: -len(suffix)]
	return stem


def status_suffix(stem: str) -> str | None:
	"""The status marker a stem carries, in its canonical spelling."""
	lowered = stem.casefold()
	for suffix in ALL_STATUS_SUFFIXES:
		if lowered.endswith(suffix.casefold()):
			return suffix
	return None


def with_status_suffix(stem: str, suffix: str) -> str:
	"""The stem with one status marker, replacing any it already carries."""
	return f"{strip_status_suffix(stem)}{suffix}"


def sanitize_name(value: str) -> str:
	"""A client name safe to put in a file name on Windows and Android too."""
	cleaned = _UNSAFE.sub("-", value).strip()
	cleaned = re.sub(r"\s+", " ", cleaned)
	while cleaned.endswith(" ") or cleaned.endswith("."):
		cleaned = cleaned[:-1]
	return cleaned


def _clean_first(value: str) -> str:
	"""A first-name field without a parenthetical former or preferred name."""
	cleaned = _PARENTHETICAL.sub("", value).strip()
	return sanitize_name(cleaned or value.strip())


def person_name(first: str, last: str) -> str:
	"""One client's file-name form, ``First Last``."""
	first = _clean_first(first)
	last = sanitize_name(last)
	return " ".join(part for part in (first, last) if part)


def _sort_key(person: tuple[str, str]) -> tuple[str, str]:
	first, last = person
	return (last.casefold(), first.casefold())


def joint_name(people: list[tuple[str, str]]) -> str:
	"""The file-name form for one or two clients.

	Two clients are ordered by surname and then first name. When they share a
	surname, it is written once: ``Jessie and Timothy Flanagan``. Otherwise
	each keeps the full name: ``Sarah Olsen and Jeremy Valdez``.
	"""
	cleaned = [
		(_clean_first(first), sanitize_name(last))
		for first, last in people
		if first.strip() or last.strip()
	]
	cleaned = [person for person in cleaned if person[0] or person[1]]
	if not cleaned:
		return ""
	if len(cleaned) == 1:
		return person_name(*cleaned[0])
	ordered = sorted(cleaned[:2], key=_sort_key)
	first_a, last_a = ordered[0]
	first_b, last_b = ordered[1]
	if (
		last_a
		and first_a
		and first_b
		and last_a.casefold() == last_b.casefold()
	):
		return f"{first_a} and {first_b} {last_a}"
	return f"{person_name(first_a, last_a)} and {person_name(first_b, last_b)}"


def folder_name(people: list[tuple[str, str]]) -> str:
	"""The firm's folder form, ``Last, First`` or ``Last, FirstA and FirstB``."""
	cleaned = [
		(_clean_first(first), sanitize_name(last))
		for first, last in people
		if first.strip() or last.strip()
	]
	cleaned = [person for person in cleaned if person[0] or person[1]]
	if not cleaned:
		return ""
	if len(cleaned) == 1:
		first, last = cleaned[0]
		if first and last:
			return f"{last}, {first}"
		return first or last
	ordered = sorted(cleaned[:2], key=_sort_key)
	first_a, last_a = ordered[0]
	first_b, last_b = ordered[1]
	if last_a and first_a and first_b and last_a.casefold() == last_b.casefold():
		return f"{last_a}, {first_a} and {first_b}"
	return f"{last_a}, {first_a} and {last_b}, {first_b}"


def names_from_values(values: dict) -> list[tuple[str, str]]:
	"""The complete client names a questionnaire's answers carry."""
	people = []
	for key in ("a", "b"):
		first = values.get(f"{key}.client.first_name")
		last = values.get(f"{key}.client.last_name")
		first = str(first).strip() if isinstance(first, str) else ""
		last = str(last).strip() if isinstance(last, str) else ""
		if first or last:
			people.append((first, last))
	if any(not first or not last for first, last in people):
		return []
	return people


def display_name_from_values(values: dict) -> str | None:
	"""The client display name the answers prove, or ``None``."""
	people = names_from_values(values)
	if not people:
		return None
	if len(people) == 1:
		return person_name(*people[0]) or None
	return joint_name(people[:2]) or None


def _split_couple(folder_name: str) -> list[str] | None:
	"""Split ``Last, First and First Last`` at the top-level conjunction."""
	name = folder_name.replace(" & ", " and ")
	depth = 0
	for index, character in enumerate(name):
		if character == "(":
			depth += 1
		elif character == ")":
			depth = max(0, depth - 1)
		elif depth == 0 and name[index : index + 5].casefold() == " and ":
			left = name[:index].strip()
			right = name[index + 5 :].strip()
			return [left, right] if left and right else None
	return [name.strip()] if name.strip() else None


def display_name_from_folder(folder_name: str) -> str | None:
	"""The display name for a firm folder named ``Last, First and First Last``.

	The parser handles the three forms the firm uses: one client
	(``McFail, Leah``), a couple sharing a surname (``Flanagan, Timothy and
	Jessie``), and a couple whose surnames differ (``Olsen, Sarah and Valdez,
	Jeremy`` or ``Firth, Maura and Matthew Mientka``). A name it cannot read
	confidently returns ``None`` so Organize proposes nothing rather than
	guessing at a rename.
	"""
	if _ENTITY.search(folder_name):
		return None
	parts = _split_couple(folder_name)
	if parts is None or len(parts) > 2:
		return None
	first_part = parts[0]
	surname, separator, given = first_part.partition(",")
	if not separator or not surname.strip() or not given.strip():
		return None
	people = [(_clean_first(given), sanitize_name(surname))]
	if len(parts) == 2:
		second = parts[1]
		if "," in second:
			second_surname, _, second_given = second.partition(",")
			if not second_surname.strip() or not second_given.strip():
				return None
			people.append(
				(_clean_first(second_given), sanitize_name(second_surname))
			)
		elif " " in second.strip():
			second_given, _, second_surname = second.strip().rpartition(" ")
			if not second_given.strip() or not second_surname.strip():
				return None
			people.append(
				(_clean_first(second_given), sanitize_name(second_surname))
			)
		else:
			people.append((_clean_first(second), people[0][1]))
	return joint_name(people) or None


def display_name(client_dir: str | Path, values: dict | None = None) -> str | None:
	"""The client display name for a folder, preferring the questionnaire."""
	if values:
		from_values = display_name_from_values(values)
		if from_values:
			return from_values
	return display_name_from_folder(Path(client_dir).name)


def questionnaire_filename(values: dict, client_dir: str | Path) -> str:
	"""The current questionnaire's file name, e.g. ``Questionnaire - Jessie and Timothy Flanagan.pdf``."""
	name = display_name(client_dir, values)
	return f"Questionnaire - {name}.pdf" if name else "Questionnaire.pdf"


def report_filename(values: dict, client_dir: str | Path) -> str:
	"""The conversion report's file name, beside the current questionnaire."""
	name = display_name(client_dir, values)
	return f"Conversion Report - {name}.md" if name else "Conversion Report.md"


def is_questionnaire_name(name: str) -> bool:
	"""Whether a file name is the current questionnaire, fixed or qualified."""
	return name == "Questionnaire.pdf" or (
		name.startswith("Questionnaire - ") and name.lower().endswith(".pdf")
	)


def is_report_name(name: str) -> bool:
	"""Whether a file name is the conversion report, fixed or qualified."""
	return name == "Conversion Report.md" or (
		name.startswith("Conversion Report - ") and name.lower().endswith(".md")
	)


def is_engagement_letter(name: str) -> bool:
	"""Whether a file name names the engagement letter or agreement."""
	lowered = name.lower()
	return "engagement" in lowered and (
		"letter" in lowered or "agreement" in lowered
	)
