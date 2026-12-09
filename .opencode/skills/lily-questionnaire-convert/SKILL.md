---
name: lily-questionnaire-convert
description: Convert an old Carelaw questionnaire (fillable, scanned, flat-text, or DOCX) into the current Estate Planning Questionnaire with the headless Lily CLI. Use when an old form needs Questionnaire Answers.json, a validated Questionnaire - <Client>.pdf, a Conversion Report, and a reviewable client folder; also use when migrating a filled questionnaire after the form changes or rebuilding attorney-edited answers. Not for drafting client documents or authoring the questionnaire template.
---

# Lily Questionnaire Convert

This skill turns an old questionnaire into the current Estate Planning Questionnaire, headlessly. The entry point is `scripts/lily questionnaire convert`: a fillable AcroForm maps deterministically, while a scanned, flat-text, or DOCX form goes through the transcription agent. Every path writes `Questionnaire Answers.json`, `Questionnaire - <Client>.pdf`, `Questionnaire Validation.json`, and `Conversion Report - <Client>.md` into the client folder's `1 - Preparation` step. It never edits the source form and never drafts a client document.

## The Tool

The goal-sized command is `client prepare`: it finds the old form in the client's source material, uses the configured template library, converts or rebuilds the current form, and writes the working files into `1 - Preparation`.

```bash
scripts/lily client prepare --client-dir "/path/to/client"
```

The CLI reads the same `settings.json` as the desktop app, so a template library or Ollama Cloud key saved in Settings is available to the headless run. `scripts/lily config show` prints the settings with the key redacted, and `scripts/lily config set templates_dir|ollama_api_key|agent_model <value>` changes one. `--templates-dir` overrides the configured library for a run.

To name the old form explicitly, or to choose between several candidates, run the lower-level conversion:

```bash
scripts/lily questionnaire convert \
  --questionnaire "/path/to/old-questionnaire.pdf" \
  --templates-dir "/path/to/0 - Templates"
```

When the old form sits anywhere inside a client folder, the command infers that folder from its lifecycle stage folders, questionnaire working files, or a `.lily` record. The form does not have to be under `0 - Source`; it can be in the client root, `1 - Preparation`, a correspondence subfolder, or an old stage folder.

An old form outside every client folder is fine; name where the converted files belong. The client folder is created if it does not exist:

```bash
scripts/lily questionnaire convert \
  --questionnaire "$HOME/Downloads/Old Questionnaire.pdf" \
  --client-dir "/path/to/client" \
  --templates-dir "/path/to/0 - Templates"
```

With no `--questionnaire`, the command inspects the client folder and chooses its recommended old form from `0 - Source`; a current questionnaire and a final PDF are never chosen:

```bash
scripts/lily questionnaire convert \
  --client-dir "/path/to/client" \
  --templates-dir "/path/to/0 - Templates"
```

`--run-root` keeps the conversion bundle somewhere other than the default `.tmp/questionnaire`.

After the attorney edits `Questionnaire Answers.json`, rebuild rather than converting again:

```bash
scripts/lily questionnaire rebuild \
  --client-dir "/path/to/client" \
  --templates-dir "/path/to/0 - Templates"
```

`convert` refuses to overwrite an existing answers file. `rebuild` never rewrites answers; it builds and validates the PDF, rewrites the conversion report, and binds the exact answers and PDF hashes in `Questionnaire Validation.json`. A `needs_review` result still writes its report and receipt. The transcription agent needs `OLLAMA_API_KEY`, poppler, and, for DOCX, WordCraft on `PATH` or LibreOffice as a fallback. Fillable conversion needs no model call.

The deterministic converter remains `scripts/convert.ts` in the questionnaire project. Run it from that project only for the lower-level operations that the CLI does not expose, such as `migrate`, or for a manual fallback:

```bash
cd "/path/to/0 - Templates/00 - Questionnaire"
bun run scripts/convert.ts <command> ...
```

If the script is missing, stop and say so; do not reimplement the builder in a throwaway script. The new form is the only document producer.

The lower-level commands print JSON unless noted:

| Command | Purpose |
| --- | --- |
| `inspect --source <dir>` | Inventory PDFs and DOCX files, identify fillable, flat-text, or scanned questionnaires, and suggest the questionnaire. |
| `read --pdf <pdf> --out <fields.json>` | Read an AcroForm questionnaire's values and checks. |
| `images --pdf <pdf> --out-dir <dir> [--dpi 150]` | Render the pages to upright PNGs for reading. |
| `map-legacy --fields <fields.json> --out <answers.json> [--source <dir>] [--questionnaire <pdf>]` | Map the old EPQ field map to the new one. |
| `scaffold --out <answers.json> [--source <dir>] [--questionnaire <pdf>]` | Create an empty answers file for a form the automatic map does not cover. |
| `migrate --answers <answers.json> --out <answers.json>` | Upgrade a previous version's answers file: remove the clients from Contacts, renumber the roster, and set the About You relationship. |
| `migrate --pdf <pdf> --out <answers.json> [--source <dir>] [--questionnaire <pdf>]` | The same upgrade when only the filled PDF survives. |
| `build --answers <answers.json> --out <pdf>` | Build the new questionnaire from the answers. |
| `validate --answers <answers.json> --pdf <pdf>` | Compare the new PDF's fields and checks to the answers, and report page count, missing fields, extra values, and empty fields. |
| `report --answers <answers.json> --out <report.md> [--pdf <pdf>]` | Write the conversion report with filled fields, sources, blanks, dropped values, and review items. |

The answers file is:

```json
{
  "client": "Flanagan, Timothy and Jessie",
  "source": "/path/to/client",
  "questionnaire": "/path/to/old-questionnaire.pdf",
  "values": { "a.client.first_name": "Timothy" },
  "checks": { "household.no_minor_children": true },
  "sources": { "a.client.first_name": "page 1" },
  "dropped": { "people.01.email": "legacy@example.com" },
  "review": [
    { "field": "household.trust_name", "note": "Confirm whether the plan includes a trust.", "source": "page 6" }
  ]
}
```

`values` and `checks` are the only fields the builder reads. `sources`, `dropped`, and `review` are for the report and the attorney. A review item may carry `resolved: true` or `status: "resolved"` after the attorney settles it.

## The Loop

1. **Run the canonical conversion.** Give `questionnaire convert` the old questionnaire or the client folder and the template library. It inventories the source, maps a fillable form without a model, or reads a scanned, flat-text, or DOCX form page by page. The result names the source and kind.
2. **Read the outcome and report.** `Questionnaire Answers.json` records each answer and its source. `Conversion Report - <Client>.md` records filled values, dropped legacy values, uncertainties, and every inferred value. `Questionnaire Validation.json` must say `ok: true`, the page count must match the built form, and its hashes must match the current answers and PDF.
3. **Settle review through the files.** Minor inference is allowed only when the source's own structure supports it, and every inferred value remains visible in review. Illegible, ambiguous, conflicting, or legally undecided answers stay review items. Edit the answers or mark an item resolved, then run `questionnaire rebuild`. Never hand-edit the PDF's fields, and never draft with unresolved review or a stale receipt.
4. **Look at the pages.** Render the new PDF with `images` and read every page. Check that a long table value is not cut off, a note is readable, and the signature-adjacent pages are intact. If a narrow table value truncates, shorten it in the answers' table field, put the full detail in the section's Notes, record the change, and rebuild.
5. **Make the client folder.** Keep the questionnaire's four working files in `<client>/1 - Preparation/`. The source form belongs in `<client>/0 - Source/`. Set `answers.client` to the client folder name so the report title is the whole matter, including both clients in a joint matter. Use `2 - Engagement` for the signed engagement letter, payment evidence, and scheduling or logistics, `3 - Drafts` for review copies and review notes, `4 - Finals` for the signature-ready PDFs, and `5 - Signed` for the signed PDFs.
6. **Hand off.** The folder is ready for `scripts/lily client advance`. Do not hand-write a `.lily`, and do not advance a conversion whose review or validation gate is open.

## Manual Fallback

Use the manual path only when the canonical transcription agent cannot run and the attorney still asks for a manual conversion. Run `inspect`, then `images` for a scanned or unknown form, and read every page in order. Transcribe into an `answers.json` made by `scaffold`, using `references/new-field-map.md`. Record `sources[field]` as `page N` for every value. Leave an illegible value blank and add a review item; mark any minor inference for review rather than presenting it as source text. Run `build`, `validate`, and `report`, then continue with the page review and client-folder steps above.

A fillable PDF whose fields include `a.client.first_name`, `people.01.name`, `household.trust_name`, and `estate.real.1.description` fits the old EPQ map. Run `read`, then `map-legacy`, and add any review items the script could not know.

## Batch Runs

When several source clients are waiting, run the loop one client at a time. Keep each client's answers, receipt, and report separate in `1 - Preparation`, and validate every PDF independently. Never merge two clients into one answers file or one folder.

## Upgrading an Existing Folder

When the questionnaire changes and a client folder already has a filled PDF, run `migrate` on the answers file, or on the PDF when the answers file is gone, then use `questionnaire rebuild`. The migration removes the clients from Contacts, renumbers the remaining roster, and records the clients' relationship on About You. Read the report before handoff: an inferred marriage or a relationship that is not Married is a review item, not a settled answer. Never hand-edit the new PDF's fields; change the answers and rebuild.

## Reading Rules

- **One value, one field.** A value with no matching new field goes into the nearest Notes field and into `review`, never into an invented field.
- **Names are names.** Roles use the full name as it appears on Contacts or About You. The new form is name-only; the importer resolves names against the roster and the two clients. Do not write role numbers.
- **Contacts are the roster, but the clients are not.** Every person named in a role must be a Contact with a relationship and phone, except the two clients, who are named on About You. Never copy the clients into the roster.
- **Married is the only ordinary joint case.** When Client B is present, check `about.relationship.married` if the clients are spouses. Civil union, partners, and other need a review item because the templates' spouse language may not fit.
- **Dates keep the client's answer.** Write them as they appear, normalized to `MM / DD / YYYY` when the source is a form; quote an approximate date in Notes instead of guessing.
- **No legal conclusions.** The conversion records answers. It does not decide whether a trust exists, whether a share is outright, or which per-stirpes rule applies; those are review items.
- **The source is evidence.** A scanned form's page number is the citation. A fillable form's field name is the citation.

## Review Items

Add a review item for every one of these:

- an illegible or ambiguous handwritten value;
- a minor inference rather than text read directly from the source;
- a value the new form has no field for;
- a co-trustee election or another choice the new form cannot express;
- a conflict inside the source, such as "will based" beside a filled successor-trustee table;
- a trust name, guardian, or distribution election that is blank but implied;
- a table value likely to truncate in the new form's narrower column.

The attorney resolves these before drafting. A conversion with open review items is a lead, not a finished intake.

## Files

- `references/new-field-map.md` — every section, field name, label, and the checks the new form expects.
- `references/legacy-mappings.md` — the automatic old-EPQ map and the handwritten Joint Trust Planning form.
