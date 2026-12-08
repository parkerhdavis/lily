---
name: lily-draft
description: Draft or update a Lily document for a client by editing a copied DOCX and reviewing the rendered result. Use when asked to draft a Will, Trust, POA, HIPAA, letter, or other Lily document from a client record, written guidance, or approved snippets. Not for authoring the underlying templates or approved snippet library.
---

# Lily Draft

The agent is the editor. Start with the actual template or existing DOCX, make the smallest content edits the client facts and written guidance support, and review every rendered page. Do not create a document plan or a parallel representation of the document.

The deterministic editing tool owns DOCX manipulation and formatting preservation. The agent owns language, legal and factual consistency within its instructions, and visual review. The attorney approves the candidate before it replaces a client document.

## Inputs

- The base DOCX: a pristine template for a new draft or the existing document for a revision.
- The client directory containing the current questionnaire in `1 - Preparation`, either `Questionnaire.pdf` or its client-qualified `Questionnaire - <Client>.pdf`. The drafting run derives its record directly from that PDF.
- Written drafting guidance and approved DOCX snippets, when supplied.
- An output directory for the candidate and review bundle. Keep client data in the task's `.tmp/` directory.

## Agent Loop

1. **Inspect.** Read the client's `1 - Preparation/Questionnaire Answers.json` and questionnaire PDF, use `scripts/lily client lifecycle <client-dir>` to see which steps are settled, and inspect the base with `scripts/lily template inspect <base.docx>` and `scripts/lily docx text <base.docx>`. Read every guidance document.
2. **Write `edits.json`.** Use only the four operations below. Do not edit OOXML, unzip and repack the document by hand, or use a DOCX library to regenerate it.
3. **Apply.** Run `scripts/lily docx edit --base <base.docx> --edits <out>/edits.json --output <out>/candidate.docx --report <out>/edit-report.json`.
4. **Compare.** Run `scripts/lily docx diff <base.docx> <out>/candidate.docx`. Its exit 1 means a text difference exists, not that drafting failed. Confirm every difference is intended.
5. **Review the pages.** Run `scripts/lily layout --docx <out>/candidate.docx --output-dir <out>/pages` and read every page image in order. Check headings, capitalization, underlining, tabs, spacing, blank pages, orphaned headings, signature blocks, and notary blocks. Compare the base's rendered pages when useful.
6. **Iterate.** Revise the edit script and repeat until the content and layout are right. Use a fresh page directory after each revision. Do not overwrite the base or the client record.
7. **Verify.** Run `scripts/lily docx fidelity --base <base.docx> --candidate <out>/candidate.docx --report <out>/edit-report.json` and resolve every failure through the edit script.
8. **Record the review.** Write `flags.json`, `summary.md`, and `review.json` as described below. Record the final candidate's SHA-256 and every final page in `reviewed_pages`.

## Edit Script

```json
{
  "lily_type": "docx-edit-script",
  "version": 1,
  "edits": [
    {
      "id": "client-name",
      "op": "replace_text",
      "find": "JOHN DOE",
      "replace": "JESSIE FLANAGAN",
      "expected": "all"
    },
    {
      "id": "remove-inapplicable-clause",
      "op": "delete_range",
      "start": { "anchor": "Unique starting paragraph text" },
      "end": { "anchor": "Unique ending paragraph text" }
    },
    {
      "id": "insert-approved-clause",
      "op": "insert_snippet",
      "after": { "anchor": "Unique preceding paragraph text" },
      "snippet": "/absolute/path/to/approved-snippet.docx"
    },
    {
      "id": "fourth-beneficiary",
      "op": "repeat_paragraph",
      "source": { "para_id": "0012AB34" },
      "after": { "para_id": "0012AB34" },
      "text": "Fourth: CAROL CLARK, 456 PINE STREET"
    }
  ]
}
```

`replace_text` works across split Word runs and changes only text nodes. Unchanged words retain their source runs. `expected` is an exact count in the original DOCX or `"all"`; zero matches and unexpected counts fail. The editor applies longer replacements before shorter nested replacements and records both original matches and actual replacements. Optional `within` restricts a replacement to a paragraph and `parts` restricts the DOCX parts searched.

`delete_range` removes whole body paragraphs, including both anchors. Omit `end` to remove one paragraph. `insert_snippet` inserts whole paragraphs from an approved DOCX after a unique anchor. Optional `snippet_start` and `snippet_end` select part of the snippet. Relationship-bearing drawings, hyperlinks, notes, fields, and section-property snippets are rejected rather than merged incorrectly.

`repeat_paragraph` clones the formatting of one plain-text body paragraph, inserts the copy after another unique body paragraph, and replaces the copy's whole visible text with `text`. `source` needs `para_id` or `anchor` and must be a paragraph with visible text; `after` is the insertion point. Paragraph and run formatting is preserved, and the copy's `paraId` and `textId` are removed so the document keeps unique paragraph identities. A source carrying a relationship, drawing, field, note, or section properties is rejected rather than duplicated. The supplied `text` is final: a later `replace_text` cannot target it, because the recorded script applies every text replacement before its structural operations.

Ordered people lists are never capped, whether they are assignment chains or rosters of children, beneficiaries, recipients, grantors, or grantees. The written guidance and its sidecars define each list's grammar, its recurrence, and any compound or co-assigned tier; indices ascend until every person the client facts name is represented. Fewer people than the template's rows trim the unused material, and more people extend it, using `repeat_paragraph` once per added row with that row's complete text and the guidance's compound pattern for a compound or co-assigned tier rather than singular wording.

## Review Outputs

`flags.json` is an array of objects with `severity` (`error`, `warning`, `gap`, or `info`), `message`, and optional `path`. Use `gap` for a missing client fact or instruction. Use `error` for a defect that prevents use of the candidate.

`summary.md` explains the substantive edits, page-layout findings, flags, and limitations.

`review.json` binds the review to the exact candidate:

```json
{
  "lily_type": "docx-agent-review",
  "version": 1,
  "candidate_sha256": "SHA-256 of candidate.docx",
  "content_reviewed": true,
  "formatting_reviewed": true,
  "reviewed_pages": ["page-1.png", "page-2.png"]
}
```

The app independently reapplies `edits.json` and requires a byte-identical candidate. A different final document, a stale review hash, or an incomplete page list fails the draft.

## One-Command App Flow

When Lily supplies the base, client, guidance, and output directory, the complete loop is:

```bash
scripts/lily docx draft-agent \
  --base <base.docx> \
  --client-dir <client-dir> \
  --guidance <guidance.md> \
  --output-dir <output-dir>
```

The command runs the agent, independently reapplies the edits, verifies the candidate and review hash, reruns the fidelity gate, and renders the verified pages. It reports `approvable: false` when the review is incomplete or an `error` or `gap` remains.

The command calls Ollama Cloud directly at `https://ollama.com/v1/chat/completions` and does not start an OpenCode session. It uses `deepseek-v4.1-flash:1017#low` for incremental tool calls: each edit is validated on its own, the accumulated operations are reproduced from the base, and a fresh reviewer inspects every page. `OLLAMA_API_KEY` is the required credential source.

## Rules

- Never invent legal text or a missing client fact. Use written guidance and approved snippets; record a gap when they do not cover the need.
- Never guess a condition from a desired narrative. Contradictory or legacy data belongs in the flags.
- Make minimal edits. Standard template content stays unless the instructions require a change.
- Never cap an ordered people list at the template's printed rows. Add or trim rows until every person the guidance and client facts name appears, and give each `repeat_paragraph` row its complete final text.
- Use uppercase for every client or contact person's name in body text, snippets, headers, footers, and signing blocks. A mixed-case person name requires revision.
- Preserve the fixed notary lines exactly: `Julie Davis Ratner, Notary Public` and `My commission expires: April 16, 2028`. Never clear, substitute, or uppercase them.
- Preserve formatting through the tool. Never repair formatting by editing XML directly.
- Review the actual pages, not only extracted text or an HTML preview.
- Keep client data local and out of commits.
- Do not overwrite the base or approve the candidate yourself. Attorney approval is the final gate.

## Review Checklist

- Every replacement count and paragraph selector is intentional and verified.
- Every ordered people list carries exactly the people the facts and guidance name, with no fixed cap and no leftover unused row.
- The diff contains only the intended client fills, removals, insertions, and revisions.
- No sample names, stale placeholders, conflicting clauses, or unsupported legal text remain.
- The fidelity gate passes with no unexplained package or formatting changes.
- Every page has been inspected, with special attention to signature and notary blocks.
- The review hash matches the final candidate and `reviewed_pages` covers every final page.
- Every `error` and `gap` is resolved before the candidate is presented as approvable.
