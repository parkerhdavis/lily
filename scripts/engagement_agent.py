#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read the engagement folder into a durable record and a readable review.

The engagement stage holds the signed letter, payment evidence, and the
scheduling material that fixes the signing date. This script reads only the
files already in `1 - Engagement`, asks the model to submit one structured
record through a validating tool, and writes `Engagement.json` beside a
readable `Engagement Review.md`.

On a repeat invocation whose evidence fingerprints are unchanged, the existing
record is the attorney's copy: the script does not call the model and does not
rewrite the JSON, only regenerating the review view from it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import client_lifecycle
import ollama_agent

ENGAGEMENT_DIRECTORY = client_lifecycle.ENGAGEMENT_DIR
ENGAGEMENT_JSON = "Engagement.json"
ENGAGEMENT_REVIEW = "Engagement Review.md"
CALL_LOG_DIRECTORY = ".agent-calls"
SCHEMA_VERSION = 1
DEFAULT_TIMEOUT = 1800
MAX_TOKENS = 8192
MAX_ITERATIONS = 8
MAX_CORRECTIONS = 2
TEXT_SUFFIXES = {".txt", ".md", ".markdown"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
EVIDENCE_SUFFIXES = TEXT_SUFFIXES | IMAGE_SUFFIXES | {".pdf", ".docx"}
GENERATED_NAMES = {ENGAGEMENT_JSON, ENGAGEMENT_REVIEW}
FIELDS = ("signed_engagement", "payment_received", "signing_date")
FIELD_KINDS = {"signature", "payment", "schedule", "other"}
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

SYSTEM_PROMPT = """You are Lily's engagement clerk. You read only the files supplied from this client's engagement folder, and you record what those files prove. Never infer a fact from a template, a fee schedule, or what a signed engagement usually looks like.

A signed engagement letter needs either a visible signature on a page image or an explicit written statement that the client signed it. A handwritten signature, an imaged signature, or a visible typed or electronic signature such as `/s/ Alice Example` all count. Do not add a review item solely because a signature is electronic. An unsigned letter, a fee demand, or a signature block with no name in it does not prove a signature.

Payment received needs payment evidence: a completed check (a scan of the check the client wrote, front or back), a canceled check, a receipt, a bank or card record, or an explicit statement that funds were received. A blank check, a fee demand, and the engagement letter's fee terms are not payment, and neither is its request that payment be sent.

The signing date is when the client's estate-planning documents are scheduled to be signed, or when they were signed, not when the client signed the engagement letter. It can be a confirmed future appointment that follows the engagement and payment dates; those earlier dates do not conflict with it and must not be used as its substitute. Use scheduling or logistics evidence such as a calendar entry, appointment confirmation, scheduling email, or office note. A confirmed appointment is sufficient without evidence that the appointment has already happened. Never use the engagement letter's send date or its own signature-block date as the estate-document signing date.

For every fact you mark true, cite at least one supplied file in sources for that field. Give the file's path relative to the engagement folder, the page number when the evidence is a page image, a short verbatim quote, and the kind of evidence: "signature", "payment", "schedule", or "other". When evidence is missing, ambiguous, or conflicts across files, leave the fact false or the date empty and add a review item naming the field and the specific problem.

Call submit_engagement exactly once with the complete record."""

NO_TOOL_CORRECTION = (
    "You did not call a tool. Call submit_engagement with signed_engagement, "
    "payment_received, signing_date, sources, and review."
)

EVIDENCE_SCHEMA = {
    "type": "object",
    "properties": {
        "file": {
            "type": "string",
            "description": "Path relative to the engagement folder, exactly as supplied.",
        },
        "page": {
            "type": "integer",
            "description": "Page number of the page image carrying the evidence.",
        },
        "quote": {
            "type": "string",
            "description": "A short verbatim quote or a description of the visible signature.",
        },
        "kind": {
            "type": "string",
            "enum": ["signature", "payment", "schedule", "other"],
        },
    },
    "required": ["file", "quote", "kind"],
}

SUBMIT_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_engagement",
        "description": "Submit the completed engagement record. Call it once, after reading every supplied file.",
        "parameters": {
            "type": "object",
            "properties": {
                "signed_engagement": {
                    "type": "boolean",
                    "description": "True only when the client's signature is visible or explicitly evidenced.",
                },
                "payment_received": {
                    "type": "boolean",
                    "description": (
                        "True only when payment evidence is present, such as a completed "
                        "check scan, a canceled check, a receipt, or a bank record, not a "
                        "blank check or the letter's fee terms."
                    ),
                },
                "signing_date": {
                    "type": "string",
                    "description": "YYYY-MM-DD from scheduling or logistics evidence, or an empty string.",
                },
                "sources": {
                    "type": "object",
                    "properties": {
                        field: {
                            "type": "array",
                            "items": EVIDENCE_SCHEMA,
                        }
                        for field in FIELDS
                    },
                    "required": list(FIELDS),
                },
                "review": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "note": {"type": "string"},
                            "source": {"type": "string"},
                        },
                        "required": ["note"],
                    },
                },
            },
            "required": [
                "signed_engagement",
                "payment_received",
                "signing_date",
                "sources",
                "review",
            ],
        },
    },
}


# ── Record and readiness ────────────────────────────────────────────────────


def is_iso_date(value: object) -> bool:
    """Whether a value is a real calendar date written as YYYY-MM-DD."""
    if not isinstance(value, str) or len(value) != 10:
        return False
    if value[4] != "-" or value[7] != "-":
        return False
    if any(not character.isdigit() for index, character in enumerate(value) if index not in (4, 7)):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def written_date(value: str) -> str:
    """Render an ISO date the way a person writes it, or return it unchanged."""
    if not is_iso_date(value):
        return value
    date = datetime.strptime(value, "%Y-%m-%d")
    return f"{MONTHS[date.month - 1]} {date.day}, {date.year}"


def engagement_ready(record: dict | None) -> bool:
    """Whether an engagement record may release drafting, without any model call."""
    if not isinstance(record, dict):
        return False
    return (
        record.get("signed_engagement") is True
        and record.get("payment_received") is True
        and is_iso_date(record.get("signing_date"))
        and not record.get("review")
    )


def read_record(path: Path) -> dict:
    """Read the durable record, refusing to guess at an unreadable attorney copy."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(
            f"{path} is not a readable engagement record: {error}. Fix or remove it before reading again."
        ) from error
    if not isinstance(record, dict):
        raise ValueError(f"{path} is not a readable engagement record")
    return record


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


# ── Evidence files ──────────────────────────────────────────────────────────


def evidence_files(directory: Path) -> list[Path]:
    """Every readable evidence file, in a stable order.

    The generated record and review view are never evidence, and a hidden
    directory is never evidence, so the call log cannot feed back into a later
    reading.
    """
    files = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.name in GENERATED_NAMES:
            continue
        if path.suffix.lower() not in EVIDENCE_SUFFIXES:
            continue
        files.append(path)
    return files


def source_fingerprints(files: list[Path], directory: Path) -> list[dict]:
    return [
        {
            "path": path.relative_to(directory).as_posix(),
            "sha256": sha256_file(path),
        }
        for path in files
    ]


def same_fingerprints(existing: object, current: list[dict]) -> bool:
    """Compare the record's fingerprints with the files on disk."""
    if not isinstance(existing, list):
        return False
    pairs = []
    for item in existing:
        if not isinstance(item, dict):
            return False
        path = item.get("path")
        digest = item.get("sha256")
        if not isinstance(path, str) or not isinstance(digest, str):
            return False
        pairs.append((path, digest))
    return sorted(pairs) == sorted((item["path"], item["sha256"]) for item in current)


def require_binary(name: str) -> str:
    binary = shutil.which(name)
    if not binary:
        raise ValueError(f"{name} is not on PATH, so the engagement files cannot be read")
    return binary


def pdf_page_images(pdf_path: Path, output_dir: Path) -> list[Path]:
    """Render each PDF page to a PNG with pdftoppm."""
    output_dir.mkdir(parents=True, exist_ok=True)
    for old in output_dir.glob("page-*.png"):
        old.unlink()
    prefix = output_dir / "page"
    result = subprocess.run(
        [require_binary("pdftoppm"), "-png", "-r", "150", str(pdf_path), str(prefix)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ValueError(result.stderr.strip() or f"pdftoppm exited {result.returncode}")
    images = sorted(
        output_dir.glob("page-*.png"),
        key=lambda path: int(path.stem.rsplit("-", 1)[-1]),
    )
    if not images:
        raise ValueError(f"{pdf_path.name} produced no pages")
    return images


def docx_page_images(docx_path: Path, output_dir: Path) -> list[Path]:
    """Convert a DOCX to PDF with headless LibreOffice, then render its pages."""
    output_dir.mkdir(parents=True, exist_ok=True)
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ValueError("LibreOffice (soffice) is not on PATH, so a DOCX cannot be read")
    profile = output_dir / "lo-profile"
    profile.mkdir(exist_ok=True)
    result = subprocess.run(
        [
            soffice,
            "--headless",
            f"-env:UserInstallation={profile.resolve().as_uri()}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(output_dir.resolve()),
            str(docx_path.resolve()),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ValueError(result.stderr.strip() or f"LibreOffice exited {result.returncode}")
    pdf_path = output_dir / f"{docx_path.stem}.pdf"
    if not pdf_path.is_file():
        raise ValueError(f"LibreOffice produced no PDF for {docx_path.name}")
    return pdf_page_images(pdf_path, output_dir / "pages")


def page_images(path: Path, work_dir: Path) -> list[Path]:
    """The page images one evidence file supplies."""
    suffix = path.suffix.lower()
    target = work_dir / f"{len(work_dir.parts)}-{path.stem}"
    if suffix == ".pdf":
        return pdf_page_images(path, target)
    if suffix == ".docx":
        return docx_page_images(path, target)
    if suffix in IMAGE_SUFFIXES:
        return [path]
    return []


def evidence_message(directory: Path, files: list[Path], work_dir: Path):
    """The opening message: text evidence inline, every page image in order."""
    blocks = ["# Supplied engagement files", ""]
    images: list[tuple[str, Path]] = []
    for path in files:
        relative = path.relative_to(directory).as_posix()
        suffix = path.suffix.lower()
        if suffix in TEXT_SUFFIXES:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
            blocks.append(f"## {relative}\n\n{text}")
        else:
            pages = page_images(path, work_dir / f"{len(images):02}-{path.stem}")
            blocks.append(
                f"## {relative}\n\n{len(pages)} page image(s) supplied below."
            )
            for number, page in enumerate(pages, 1):
                if suffix in IMAGE_SUFFIXES:
                    label = relative
                else:
                    label = f"{relative}, page {number}"
                images.append((label, page))
    text = "\n\n".join(blocks)
    if not images:
        return text
    content: list[dict] = [{"type": "text", "text": text}]
    for label, image in images:
        content.append({"type": "text", "text": f"Page image: {label}"})
        content.extend(ollama_agent.image_parts([str(image)]))
    return content


# ── Submission validation ───────────────────────────────────────────────────


def validate_submission(arguments: dict, evidence_paths: set[str]) -> dict:
    """Validate one submit_engagement call and return its cleaned record fields."""
    problems: list[str] = []
    signed = arguments.get("signed_engagement")
    payment = arguments.get("payment_received")
    signing_date = arguments.get("signing_date")
    if not isinstance(signed, bool):
        problems.append("signed_engagement must be true or false")
        signed = False
    if not isinstance(payment, bool):
        problems.append("payment_received must be true or false")
        payment = False
    if not isinstance(signing_date, str):
        problems.append("signing_date must be a YYYY-MM-DD string or an empty string")
        signing_date = ""
    elif signing_date and not is_iso_date(signing_date):
        problems.append("signing_date must be YYYY-MM-DD or empty")
    sources = arguments.get("sources")
    if not isinstance(sources, dict):
        problems.append("sources must be an object with one array per field")
        sources = {}
    entries: dict[str, list[dict]] = {}
    for field in FIELDS:
        raw = sources.get(field, [])
        if not isinstance(raw, list):
            problems.append(f"sources.{field} must be an array")
            raw = []
        cleaned = []
        for item in raw:
            if not isinstance(item, dict):
                problems.append(f"each sources.{field} entry must be an object")
                continue
            file = item.get("file")
            if not isinstance(file, str) or not file.strip():
                problems.append(f"each sources.{field} entry needs a file")
                continue
            if file not in evidence_paths:
                problems.append(f"sources.{field} cites {file}, which was not supplied")
                continue
            kind = item.get("kind")
            if kind not in FIELD_KINDS:
                problems.append(
                    f"sources.{field} for {file} needs a kind in {sorted(FIELD_KINDS)}"
                )
                continue
            quote = item.get("quote")
            if not isinstance(quote, str) or not quote.strip():
                problems.append(f"sources.{field} for {file} needs a quote")
                continue
            page = item.get("page")
            if page is not None and (not isinstance(page, int) or page < 1):
                problems.append(f"sources.{field} for {file} has an invalid page")
                continue
            if Path(file).suffix.lower() not in TEXT_SUFFIXES and page is None:
                problems.append(
                    f"sources.{field} for {file} is a page image, so it needs a page number"
                )
                continue
            cleaned.append(
                {
                    "file": file,
                    "page": page,
                    "quote": quote.strip(),
                    "kind": kind,
                }
            )
        entries[field] = cleaned
    if signed and not any(entry["kind"] == "signature" for entry in entries["signed_engagement"]):
        problems.append(
            "signed_engagement is true, so sources.signed_engagement needs signature evidence; "
            "an unsigned letter or a fee demand is not enough"
        )
    if payment and not any(entry["kind"] == "payment" for entry in entries["payment_received"]):
        problems.append(
            "payment_received is true, so sources.payment_received needs payment evidence: "
            "a completed or canceled check, a receipt, a bank or card record, or an "
            "explicit receipt statement; a blank check and the engagement letter's fee "
            "terms are not payment"
        )
    if signing_date and not any(entry["kind"] == "schedule" for entry in entries["signing_date"]):
        problems.append(
            "signing_date is set, so sources.signing_date needs scheduling or logistics evidence; "
            "the engagement letter's send or signature date is not the signing date"
        )
    review = arguments.get("review")
    if not isinstance(review, list):
        problems.append("review must be an array")
        review = []
    cleaned_review = []
    for item in review:
        if not isinstance(item, dict):
            problems.append("each review entry must be an object")
            continue
        note = item.get("note")
        if not isinstance(note, str) or not note.strip():
            problems.append("each review entry needs a note")
            continue
        entry = {"note": note.strip()}
        field = item.get("field")
        if isinstance(field, str) and field.strip():
            entry["field"] = field.strip()
        source = item.get("source")
        if isinstance(source, str) and source.strip():
            entry["source"] = source.strip()
        cleaned_review.append(entry)
    if problems:
        raise ValueError("; ".join(problems))
    return {
        "signed_engagement": signed,
        "payment_received": payment,
        "signing_date": signing_date,
        "sources": entries,
        "review": cleaned_review,
    }


GAP_NOTES = {
    "signed_engagement": (
        "No signed engagement letter was found, or the signature is not visible and not "
        "explicitly evidenced."
    ),
    "payment_received": (
        "No payment evidence was found; a blank check, a fee demand, or the engagement "
        "letter's fee terms do not show that payment was received."
    ),
    "signing_date": (
        "No scheduling or logistics evidence fixes the signing date; the engagement letter's "
        "send or signature date is not that date."
    ),
}


def complete_review(submission: dict) -> list[dict]:
    """Make sure every unmet fact has a review item explaining what is missing."""
    review = list(submission["review"])
    named = {item.get("field") for item in review}
    if not submission["signed_engagement"] and "signed_engagement" not in named:
        review.append(
            {
                "field": "signed_engagement",
                "note": GAP_NOTES["signed_engagement"],
                "source": "Lily",
            }
        )
    if not submission["payment_received"] and "payment_received" not in named:
        review.append(
            {
                "field": "payment_received",
                "note": GAP_NOTES["payment_received"],
                "source": "Lily",
            }
        )
    if not is_iso_date(submission["signing_date"]) and "signing_date" not in named:
        review.append(
            {
                "field": "signing_date",
                "note": GAP_NOTES["signing_date"],
                "source": "Lily",
            }
        )
    return review


def build_record(submission: dict, fingerprints: list[dict]) -> dict:
    """The durable record in its stable field order."""
    return {
        "schema_version": SCHEMA_VERSION,
        "signed_engagement": submission["signed_engagement"],
        "payment_received": submission["payment_received"],
        "signing_date": submission["signing_date"],
        "sources": submission["sources"],
        "review": complete_review(submission),
        "source_files": fingerprints,
    }


def empty_record() -> dict:
    """A record for an engagement folder that holds no evidence yet."""
    return {
        "schema_version": SCHEMA_VERSION,
        "signed_engagement": False,
        "payment_received": False,
        "signing_date": "",
        "sources": {field: [] for field in FIELDS},
        "review": [
            {
                "field": field,
                "note": GAP_NOTES[field],
                "source": "Lily",
            }
            for field in FIELDS
        ],
        "source_files": [],
    }


# ── Views ───────────────────────────────────────────────────────────────────


def review_view(record: dict) -> str:
    """The readable view of a record, regenerated from whatever the JSON holds."""
    ready = engagement_ready(record)
    signing_date = record.get("signing_date") or ""
    lines = [
        "# Engagement Review",
        "",
        f"- Signed engagement: {'Yes' if record.get('signed_engagement') else 'No'}",
        f"- Payment received: {'Yes' if record.get('payment_received') else 'No'}",
        f"- Signing date: {written_date(signing_date) if signing_date else 'Not recorded'}",
        f"- Ready to draft: {'Yes' if ready else 'No'}",
        "",
        "## Evidence",
        "",
    ]
    sources = record.get("sources") if isinstance(record.get("sources"), dict) else {}
    for field in FIELDS:
        label = field.replace("_", " ").capitalize()
        lines.append(f"### {label}")
        lines.append("")
        entries = sources.get(field) if isinstance(sources, dict) else None
        if not isinstance(entries, list) or not entries:
            lines.append("None recorded.")
            lines.append("")
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            location = entry.get("file") or "unknown file"
            if entry.get("page"):
                location += f", page {entry['page']}"
            kind = entry.get("kind") or "other"
            quote = entry.get("quote") or ""
            lines.append(f"- `{location}` ({kind}): \"{quote}\"")
        lines.append("")
    lines.append("## Review Items")
    lines.append("")
    review = record.get("review")
    if not isinstance(review, list) or not review:
        lines.append("None.")
    else:
        for item in review:
            if not isinstance(item, dict):
                continue
            field = item.get("field")
            prefix = f"**{field}**: " if field else ""
            source = item.get("source")
            suffix = f" ({source})" if source else ""
            lines.append(f"- {prefix}{item.get('note', '')}{suffix}")
    lines.append("")
    lines.append("## Source Files")
    lines.append("")
    fingerprints = record.get("source_files")
    if not isinstance(fingerprints, list) or not fingerprints:
        lines.append("None.")
    else:
        for item in fingerprints:
            if not isinstance(item, dict):
                continue
            lines.append(f"- `{item.get('path', '')}` — {item.get('sha256', '')}")
    lines.append("")
    return "\n".join(lines)


def write_record(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def write_review_view(directory: Path, record: dict) -> Path:
    path = directory / ENGAGEMENT_REVIEW
    path.write_text(review_view(record), encoding="utf-8")
    return path


def summary(status: str, record: dict, directory: Path) -> dict:
    """The JSON line the CLI prints for the app to read."""
    return {
        "status": status,
        "ready": engagement_ready(record),
        "signed_engagement": record.get("signed_engagement") is True,
        "payment_received": record.get("payment_received") is True,
        "signing_date": record.get("signing_date") or "",
        "review": record.get("review") or [],
        "record": str(directory / ENGAGEMENT_JSON),
        "review_view": str(directory / ENGAGEMENT_REVIEW),
        "source_files": len(record.get("source_files") or []),
    }


# ── Model reading ───────────────────────────────────────────────────────────


def read_with_model(
    api_key: str,
    model: str,
    timeout: int,
    directory: Path,
    files: list[Path],
    log_dir: Path,
) -> dict:
    """Ask the model for one validated submission over the supplied files."""
    work_dir = log_dir / "pages"
    opening = evidence_message(directory, files, work_dir)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": opening},
    ]
    evidence_paths = {path.relative_to(directory).as_posix() for path in files}
    corrections = 0
    for turn in range(1, MAX_ITERATIONS + 1):
        print(f"Ollama Cloud: reading engagement evidence, turn {turn}", file=sys.stderr, flush=True)
        response = ollama_agent.chat(
            api_key, model, messages, MAX_TOKENS, timeout, [SUBMIT_TOOL]
        )
        ollama_agent.record_call(
            log_dir, f"ollama-engagement-{turn:02d}", messages, response
        )
        assistant = ollama_agent.assistant_message(response, turn)
        calls = assistant.get("tool_calls", [])
        if not calls:
            corrections += 1
            if corrections > MAX_CORRECTIONS:
                raise ValueError("The engagement model returned no tool call after two corrections")
            messages.append(assistant)
            messages.append({"role": "user", "content": NO_TOOL_CORRECTION})
            continue
        messages.append(assistant)
        submission = None
        for call in calls:
            name = call["function"]["name"]
            arguments, error = ollama_agent.parse_arguments(call["function"]["arguments"])
            if name != "submit_engagement":
                payload = {
                    "ok": False,
                    "error": f"Unknown engagement tool {name!r}; call submit_engagement",
                }
            elif error:
                payload = {"ok": False, "error": error}
            else:
                try:
                    submission = validate_submission(arguments or {}, evidence_paths)
                    payload = {"ok": True, "recorded": True}
                except ValueError as invalid:
                    payload = {"ok": False, "error": str(invalid)}
            messages.append(ollama_agent.tool_message(call["id"], payload))
        if submission is not None:
            return submission
    raise ValueError("The engagement model did not submit a valid record")


# ── Entry points ────────────────────────────────────────────────────────────


def run_engagement_agent(
    client_dir: Path,
    model: str = ollama_agent.DEFAULT_MODEL,
    timeout: int = DEFAULT_TIMEOUT,
    api_key: str | None = None,
) -> dict:
    """Read the engagement folder, or preserve an unchanged record."""
    engagement = client_dir / ENGAGEMENT_DIRECTORY
    if not engagement.is_dir():
        raise ValueError(
            f"No {ENGAGEMENT_DIRECTORY} folder in {client_dir}; organize the client folder first"
        )
    files = evidence_files(engagement)
    fingerprints = source_fingerprints(files, engagement)
    record_path = engagement / ENGAGEMENT_JSON
    existing = read_record(record_path) if record_path.is_file() else None
    if existing is not None and same_fingerprints(existing.get("source_files"), fingerprints):
        write_review_view(engagement, existing)
        return summary("unchanged", existing, engagement)
    if not files:
        record = empty_record()
        write_record(record_path, record)
        write_review_view(engagement, record)
        return summary("no_evidence", record, engagement)
    log_dir = engagement / CALL_LOG_DIRECTORY
    log_dir.mkdir(parents=True, exist_ok=True)
    key = api_key if api_key is not None else ollama_agent.load_api_key()
    submission = read_with_model(key, model, timeout, engagement, files, log_dir)
    record = build_record(submission, fingerprints)
    write_record(record_path, record)
    write_review_view(engagement, record)
    return summary("read", record, engagement)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read a client's engagement folder into Engagement.json and its review."
    )
    parser.add_argument("--client-dir", required=True, help="The client folder")
    parser.add_argument("--model", default=ollama_agent.DEFAULT_MODEL)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    client_dir = Path(args.client_dir).expanduser().resolve()
    try:
        result = run_engagement_agent(client_dir, args.model, args.timeout)
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
