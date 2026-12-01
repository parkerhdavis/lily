---
name: lily-template-author
description: Create or repair Lily DOCX templates and approved snippet documents for agent-first drafting. Use when editing a Carelaw template's text or layout, adding an approved clause or section snippet, or checking that a template works with the minimal DOCX editor. Not for creating document plans or compiling templates into JSON; the plan engine is legacy.
---

# Lily Template Author

A Lily template is a real DOCX with representative names, dates, role holders, and standard legal content. The drafting agent copies it and makes minimal edits. Preserve the template's formatting and make the intended replacements obvious from the visible text. Do not compile the template into a parallel plan.

## Authoring Loop

1. **Edit the real template.** Work on the DOCX in the template library, not in a client folder and not in generated JSON. Keep placeholders concrete and unique enough for an agent to locate, such as `JOHN DOE`, `JANE DOE`, and named role holders.
2. **Inspect the structure.** Run `scripts/lily template inspect <template.docx>` and `scripts/lily docx text <template.docx>`. Check split placeholders, headers, footers, tabs, underlining, and signature blocks.
3. **Render the pages.** Run `scripts/lily layout --docx <template.docx> --output-dir .tmp/template-pages/<name>` and read every page. The template itself must not contain the formatting defect a draft should avoid.
4. **Test a minimal edit.** Write a small `docx-edit-script` that replaces representative values, then run `scripts/lily docx edit` and `scripts/lily docx fidelity`. Review the candidate's text diff and page images.
5. **Run the agent proof.** For a substantial template or snippet change, run `scripts/lily docx draft-agent` with a synthetic client and written guidance. The agent must be able to produce a correct candidate without paragraph-number mappings.

## Approved Snippets

An approved snippet is a DOCX containing one or more plain body paragraphs with legal text approved for reuse. The drafting agent chooses the snippet and its insertion point from written guidance.

- Keep the snippet's paragraph and run formatting deliberate; insertion preserves that formatting.
- Do not include images, hyperlinks, comments, footnotes, endnotes, fields, drawings, relationships, or section properties in the initial snippet format.
- Use styles and numbering already present in the destination template family.
- Give the snippet a descriptive filename and written guidance explaining when the agent may use it.
- Test insertion with `insert_snippet`, including a render and visual review of the resulting signature and heading flow.

## Minimal Edit Contract

The agent has four operations: `replace_text`, `delete_range`, `insert_snippet`, and `repeat_paragraph`. Text replacement works across split runs. Structural edits add, remove, or repeat whole recorded paragraphs. Retained paragraph formatting, non-paragraph XML, and untouched package entries must remain identical. `repeat_paragraph` clones a plain source paragraph's formatting for final text without duplicating its paragraph IDs or bookmarks, so ordered groups of people have no fixed depth.

Do not add a feature that requires positional block IDs, a full document rebuild, or a new document-plan schema. If the existing operations cannot express a necessary change, improve the small DOCX editor and its independent fidelity gate instead.

## Verification

- `scripts/lily docx edit --base <template.docx> --edits <edits.json> --output <candidate.docx> --report <report.json>`
- `scripts/lily docx fidelity --base <template.docx> --candidate <candidate.docx> --report <report.json>`
- `scripts/lily docx diff <template.docx> <candidate.docx>` (exit 1 means the expected text differs)
- `scripts/lily layout --docx <candidate.docx> --output-dir <pages>`
- `scripts/lily docx draft-agent --base <template.docx> --client-dir <synthetic-client> --guidance <guidance.md> --output-dir <bundle>`

A `.dotx` source may produce a `.docx` candidate. The editor changes only the package's main content type and records that conversion in the receipt.

## Legacy Material

`*.plan.json`, `lily compile`, `plan render`, `plan audit`, `draft-spec.json`, and the excerpt model belong to the retired deterministic plan workflow. They remain for old fixtures and migration reference only. Do not use them for new template or drafting work.
