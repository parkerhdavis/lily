# Lily Agent Tool Layer

`scripts/lily` is the headless command line over the client, template, and document primitives that agent workflows need. Every workflow the app offers is available here; the GUI is a convenience over the same primitives, never a prerequisite. It reads a client folder, its questionnaire PDF, and the template library; inspects a `.docx` without the UI; extracts and diffs normalized document text; applies minimal formatting-preserving edits; and produces independently verified agent review bundles. Drafting starts from a copied DOCX and its `.instructions.md` sidecar rather than a document plan. The CLI prints JSON unless a command is explicitly a text diff.

## Commands

```bash
# Generate a client's current questionnaire from its source materials
scripts/lily client prepare --client-dir "/path/to/client"

# Draft selected documents from one questionnaire PDF, headless
scripts/lily draft --questionnaire "/path/to/Questionnaire - Client.pdf" \
  --templates-dir "/path/to/Templates" \
  --document "Pour Over Will" --document "Living Will"

# Show or change the settings the app and the CLI share
scripts/lily config show
scripts/lily config set templates_dir "/path/to/Templates"
scripts/lily config set ollama_api_key "<key>"

# Prepare the folder's file-first workflow and plan its documents (never drafts)
scripts/lily client advance --client-dir "/path/to/client" \
  --templates-dir "/path/to/Templates" [--stage preparation|drafts]

# Deliberately draft the ready documents after repeating the checks
scripts/lily client draft --client-dir "/path/to/client" \
  --templates-dir "/path/to/Templates" [--stage preparation|drafts]

# Report every client folder's readiness under a library root (read-only)
scripts/lily client status "/path/to/Estate Planning Files" [--no-sync]

# Report one client folder's lifecycle steps and the action each one holds
scripts/lily client lifecycle "/path/to/client" [--no-sync]

# Every paragraph and SDT, including headers, footers, tables, and text boxes
scripts/lily template inspect "/path/to/Template.docx"

# Normalized text and paragraph styles
scripts/lily docx text "/path/to/draft.docx"
scripts/lily docx text "/path/to/draft.docx" --json

# Compare two drafts by text and styles; exits 1 when they differ
scripts/lily docx diff "/path/to/left.docx" "/path/to/right.docx"

# Apply a minimal edit script and independently verify formatting preservation
scripts/lily docx edit --base "/path/to/Template.docx" \
  --edits ".tmp/draft/edits.json" --output ".tmp/draft/candidate.docx" \
  --report ".tmp/draft/edit-report.json"
scripts/lily docx fidelity --base "/path/to/Template.docx" \
  --candidate ".tmp/draft/candidate.docx" --report ".tmp/draft/edit-report.json"

# Let an agent edit and visually review a copied DOCX, then verify its exact candidate
scripts/lily docx draft-agent --base "/path/to/Template.docx" \
  --client-dir "/path/to/client" --guidance "/path/to/guidance.md" \
  --output-dir ".tmp/draft/agent"

# Build the current questionnaire from an old form, or rebuild after editing answers
scripts/lily questionnaire convert --questionnaire "/path/to/old-questionnaire.pdf" \
  --templates-dir "/path/to/Templates"
scripts/lily questionnaire convert --client-dir "/path/to/client" \
  --templates-dir "/path/to/Templates"
scripts/lily questionnaire rebuild --client-dir "/path/to/client" \
  --templates-dir "/path/to/Templates"

# Build a tracked-changes review copy of a finished draft
scripts/lily docx tracked --base "/path/to/Template.docx" \
  --candidate ".tmp/draft/candidate.docx" --output ".tmp/draft/review.docx"

# Accept the review copy's tracked changes and render the final PDF
scripts/lily docx final --docx "/path/to/Drafts/Will - Client (draft).docx" \
  --output "/path/to/Finals/Will - Client (ready).pdf"

# Render a document to PDF pages for a layout check
scripts/lily layout --docx "/path/to/draft.docx" --output-dir ".tmp/draft/pages"

# Check the environment
scripts/lily doctor
scripts/lily doctor --strict
```

## Prepare a Questionnaire

`client prepare` is the goal-sized command: point it at a client folder and it finds the old questionnaire in the source material, uses the configured template library, converts or rebuilds the current form, and writes the four working files into `1 - Preparation`.

```bash
scripts/lily client prepare --client-dir "/path/to/client"
```

It needs no source path, template path, or `questionnaire convert` step. A folder with `Questionnaire Answers.json` is rebuilt rather than converted; a folder with a current questionnaire and no answers keeps that form. `--templates-dir` overrides the configured library, and `--run-root` keeps the conversion bundle elsewhere.

Use `questionnaire convert` when you need to name the old form explicitly or choose between several candidates.

## Settings Shared with the App

The CLI reads the same `settings.json` the desktop app writes, so a template library or Ollama Cloud key saved in the app is available headlessly. `config show` prints the settings with the key redacted; `config set` changes one value and writes the file owner-only.

```bash
scripts/lily config show
scripts/lily config set templates_dir "/path/to/Templates"
scripts/lily config set ollama_api_key "<key>"
scripts/lily config set agent_model "deepseek-v4.1-flash:1017#low"
```

`LILY_TEMPLATES`, `OLLAMA_API_KEY`, and `LILY_AGENT_MODEL` override the settings file for a single run. The settings file lives at `~/.config/lily/settings.json` unless `LILY_SETTINGS` or `XDG_CONFIG_HOME` moves it.

## Draft from a Questionnaire

`draft` is the short headless path from one completed questionnaire PDF to the tracked-changes drafts an attorney reviews. It needs no answers file, validation receipt, engagement record, or client lifecycle:

```bash
scripts/lily draft \
  --questionnaire "/path/to/1 - Preparation/Questionnaire - Client.pdf" \
  --templates-dir "/path/to/0 - Templates" \
  --document "Pour Over Will" \
  --document "Living Will"
```

The questionnaire is imported through `lily-render --questionnaire`, the same importer the app uses. The record's own document plan supplies each requirement's template and client. A per-client document is drafted once for every client the record names; `--client "Client A"` or `--client "Dawn"` limits it, and a joint document is drafted once. `--document` is repeatable and accepts the names people use, including `Last Will and Testament`, `Pour Over Will`, `Living Will`, `GPOA`, `HPOA`, `HIPAA`, and `Trust`. With no `--document`, every review document in the plan is selected; the engagement letter is not.

Each draft runs through `docx draft-agent` and is filed as the tracked-changes `review-copy.docx` named `<Document> - <Client> (draft).docx`. The run writes `Review Notes.md` beside the drafts with each agent summary and flag. When the questionnaire sits anywhere inside a client folder, the drafts default to that folder's `3 - Drafts` and the Dropbox check uses the client folder; otherwise the output defaults to a `drafts` folder beside the questionnaire. An existing draft is never replaced without `--force`, and a document the record marks not ready is held unless `--force` overrides it.

The generated per-document guidance tells the editor which client record to use. That matters because the imported record keeps Client A in `variables` and Client B in `co_client`; without it, the editor could draft Client B's document from Client A's facts.

## Agent-First DOCX Drafting

The drafted document is described by a small `docx-edit-script` with `replace_text`, `delete_range`, `insert_snippet`, and `repeat_paragraph` operations. The editor changes text inside existing runs, adds and removes whole recorded paragraphs, or clones one paragraph's formatting for new final text. It never regenerates the document body. Approved snippets are plain DOCX paragraphs without relationships, fields, drawings, notes, or section properties; `repeat_paragraph` refuses such a source for the same reason rather than duplicating it.

Ordered people lists are never capped, whether they are assignment chains or rosters of children, beneficiaries, recipients, grantors, or grantees. The written guidance and its sidecars define each list's grammar, its recurrence, and any compound or co-assigned tier, and the editor trims unused rows or extends the list until every person the facts name is represented. `repeat_paragraph` adds an arbitrary number of rows: it clones a plain-text paragraph's formatting, inserts the copy after a unique anchor, and sets the row's complete final text in one operation.

`docx edit` writes a candidate and a receipt. `docx fidelity` independently compares the base and candidate: retained paragraph formatting XML, non-paragraph XML, and untouched package entries must remain identical, and every inserted or deleted paragraph must match the receipt. The agent must also inspect every rendered page and bind its review to the candidate hash. `docx draft-agent` independently reapplies the final script and requires a byte-identical candidate before reporting it as reviewable. See the `lily-draft` skill for the edit schema, review contract, and drafting procedure.

`docx tracked` rebuilds a finished draft as a Word revision document against the template it came from, and `docx draft-agent` writes one into every bundle it completes as `review-copy.docx` beside the verified candidate. A `{{PLACEHOLDER}}` is cleared without a revision mark and its value arrives as an insertion, which is what a hand edit looks like when tracking is switched off to delete the placeholder and back on to type the value; the substitution is listed under `fills` in the receipt. Every other change becomes a deleted run holding the template's words beside an inserted run holding the draft's, and a paragraph that exists on only one side is inserted or deleted whole with its paragraph mark. The copy opens in Word's All Markup view, and WordCraft or LibreOffice renders the same deletions, insertions, and change bars, so the review bundle shows the legal text the drafting run changed without burying it in struck-through placeholders.

The revision copy is verified before it is written: accepting every change must reproduce the draft's visible text and run formatting, and rejecting every change must reproduce the template's text with each recorded placeholder site left as a gap. Paragraphs whose XML differs only in serialization keep the draft's own bytes and are compared by text, so a template and a draft last saved by different versions of Word do not produce false revisions. Headers and footers that draw a rule, frame, or text box cannot hold a revision safely, so those parts are carried from the draft unchanged and listed under `unrevised_parts` in the report. The clean draft stays the deliverable; the revision copy is the attorney's review file.

The editor calls Ollama Cloud directly at `https://ollama.com/v1/chat/completions`; it does not start an OpenCode session. It drafts through incremental tool calls (`replace_text`, `delete_range`, `insert_snippet`, `repeat_paragraph`, `read_candidate`, `read_snippet`, `finish_drafting`), so each operation is validated against the current candidate and a rejected call is corrected from its own tool response instead of by regenerating a script. The run starts from the base document, proves the accumulated operations reproduce its candidate byte for byte, then hands the rendered result to a fresh reviewer that inspects every page and submits its findings through `submit_review`; a revision resumes the same tool loop.

`--agent-model deepseek-v4.1-flash:1017#low` is the default, where `#low` selects the `low` reasoning effort. `OLLAMA_API_KEY` is the only credential source, and a missing key fails the draft.

Drafting inputs come from the client folder, the template, and the template's own sidecars. The run imports the folder's current questionnaire (`1 - Preparation/Questionnaire.pdf` or its client-qualified name) through `lily-render --questionnaire`, so the client record is current and no `.lily` file is needed. Only drafting-relevant client fields are sent. A template's optional `<name>.instructions.md` sidecar is read automatically beside `--guidance` files, and approved snippets resolve only inside the sibling `<name> Snippets/` directory.

## Questionnaire Conversion and Rebuild

`questionnaire convert` turns an old questionnaire into the current form, headlessly. Give it the old form directly, or give it the client folder and let it choose the recommended form from `0 - Source`:

```bash
scripts/lily questionnaire convert \
  --questionnaire "/path/to/client/0 - Source/Old Questionnaire.pdf" \
  --templates-dir "/path/to/0 - Templates"
```

When the questionnaire sits anywhere inside a client folder, the command infers that folder from its lifecycle stage folders, questionnaire working files, or a `.lily` record. The form can be in the client root, `1 - Preparation`, a correspondence subfolder, or an old stage folder, not only `0 - Source`. A form anywhere else is fine too; name the folder that should receive the converted files with `--client-dir`, which is created if it does not exist:

```bash
scripts/lily questionnaire convert \
  --questionnaire "$HOME/Downloads/Old Questionnaire.pdf" \
  --client-dir "/path/to/client" \
  --templates-dir "/path/to/0 - Templates"
```

`--run-root` keeps the conversion bundle elsewhere. A fillable PDF goes through `read` and `map-legacy` with no model call. A scanned or flat-text PDF is rendered page by page and transcribed with vision tool calls; a DOCX is converted to PDF with WordCraft (or LibreOffice as a fallback) first and then read the same way. The source is a file in `0 - Source` or outside the lifecycle stages; a current form or a final PDF is never chosen as the source. Every path ends by building `Questionnaire - <Client>.pdf`, validating it against the answers, and writing `Conversion Report - <Client>.md` and `Questionnaire Validation.json`, all beside `Questionnaire Answers.json` in `1 - Preparation`.

`Questionnaire Validation.json` is the durable validation receipt: `ok`, `page_count`, `questionnaire_sha256` of the exact built PDF, `answers_sha256` of the answers it was validated against, the validator's mismatches, and its full JSON. A build or validation failure writes `ok:false` before it returns, so an earlier good receipt cannot release answers this run never validated. Drafting requires the receipt to say `ok:true` and match both current files; a folder holding a current questionnaire but no answers file keeps the engagement-only gate.

Transcription is one validating tool, `submit_transcription`. It accepts `values`, `checks`, `sources`, `review`, and `inferred`. Field names come from reading the current blank form, every value and checked box needs page provenance, and an unknown field, malformed value, missing source, or malformed review item is returned to the model as a correction. Only non-empty values and true checks are persisted. A field inferred from the form's structure must also appear in `inferred`; each one becomes a review item marked `Inferred`. Anything illegible, ambiguous, missing, or a legal-intent question stays in `review`.

Long questionnaires are transcribed in page groups, and a group whose output truncates is split in half recursively. The merged result keeps a field only when the page groups agree. A real cross-page conflict drops the value, records no guessed answer, and becomes a review item naming both sources.

`Questionnaire Answers.json` is the attorney's record. `questionnaire rebuild` reads it, builds, validates, and regenerates the report without rediscovering fields or rewriting the answers. The converter's `validate` exits 1 with JSON when the built form does not match the answers; the CLI treats that as a normal `needs_review` outcome with a report rather than a process failure. Both commands print a structured result (`status`, `questionnaire`, `kind`, `report`, `answers`, `page_count`, `ok`, `review`, `mismatches`, `message`) and exit non-zero unless the status is `converted`.

Scanned and Word transcription needs poppler (`pdftoppm`, and `pdftotext` when the PDF has text), WordCraft or LibreOffice for a DOCX, and `OLLAMA_API_KEY`. Fillable conversion needs only Bun and the project's dependencies.

## Client Workflow

`client advance` prepares the folder's file-first workflow once, in the order the desktop actions run it, and never drafts. It creates the six lifecycle folders, renames an old stage name in place, moves the questionnaire working files from the client root into `1 - Preparation`, rebuilds the questionnaire when answers exist or converts the old form when no current questionnaire exists, reads the engagement step, and imports the current questionnaire through `lily-render` to produce the document plan. A current form already in `1 - Preparation` is used as it is and is never converted into a second copy. `--stage preparation` stops after the questionnaire and reports the engagement letter's plan instead, because the letter is prepared before the clients sign. Two stage names that both exist stop the run with a readable `needs_review` rather than a guessed merge, and no loose file is moved and nothing is deleted.

`client draft` is the deliberate drafting command. It repeats the same preparation, rechecks Dropbox and the file gate, then drafts every ready document whose filed copy is not already in its stage. A preparation document is the unsigned engagement letter and is filed as `Engagement Letter - <Client> (draft).docx` in `1 - Preparation`; every other document is filed as a tracked review copy named `(draft).docx` in `3 - Drafts`. Each selected document runs through `docx draft-agent` in a fresh job under `.tmp/client-advance/<uuid>/`. A review draft is handed the engagement's signing date in a `Signing Date.md` guidance file, in both ISO and written form, and only its `review-copy.docx` is filed. The engagement letter is handed the current date in a `Letter Date.md`, and its clean `candidate.docx` is filed. A document that fails is recorded and the run continues to the next one, and `3 - Drafts/Review Notes.md` (or `1 - Preparation/Preparation Notes.md` for the letter) covers the documents the run drafted and the ones that failed, with the filed copy's path, the job bundle, `summary.md`, and `flags.json`. A run that drafted nothing leaves the previous notes in place, and repeating the command never regenerates a filed draft.

Both commands check the client folder's Dropbox state before writing anything, including the lifecycle folders. The canonical root is `/home/parker/Carelaw/carelaw-dropbox/Team Care Law Dropbox/CLC and EAB DATA/JDR/Estate Planning Files`, overridden with `LILY_DROPBOX_ROOT`. Inside it, only a `dropbox filestatus` answer that parses as `up to date` releases the folder; `syncing`, `uploading`, `downloading`, `connecting`, `paused`, an error, a missing CLI, a missing folder, a failed command, or unreadable output returns `needs_review` at the `sync` stage before any client file changes. `client draft` checks again after preparation and before the first drafting job. A folder outside the root makes no Dropbox call.

`client advance` prints one JSON result whose `status` is `ready_to_draft` (the document plan is waiting), `complete` (everything is already filed or no documents are required), `needs_review`, or `failed`. `client draft` prints the same shape with `drafted`, `complete`, `needs_review`, or `failed`. `needs_review` is a normal file-gate outcome naming what holds the folder: a stage-name conflict, a failed validation or unresolved review item, an engagement record that is not ready, a stale validation receipt, or Dropbox not reporting the folder up to date. `advance` exits non-zero for `needs_review` and `failed`; `draft` exits non-zero for `needs_review` and `failed`. Both still print the JSON.

## Finals

`docx final` accepts every tracked change in a reviewed draft and renders the clean document to PDF with WordCraft (or LibreOffice as a fallback). The app's Finals step lists the DOCX files in `3 - Drafts`, lets the attorney select the approved ones, and files each PDF in `4 - Finals` as `<Document> - <Client> (ready).pdf`. The Preparation step uses the same command for the engagement letter and writes `(ready).pdf` beside its `(draft).docx`. A PDF with the same name is replaced deliberately; a draft without tracked changes is converted directly. The signed copies are then filed in `5 - Signed` as `(signed).pdf`; the app never alters a signed instrument.

## Client Status

`client status` reports every client folder a library root holds, without changing any of them. It never creates or renames a stage folder, never writes a validation receipt or a review view, never runs the questionnaire or engagement agents, and never reads a `.lily` file — a `.lily` name only marks a folder as a matter. The one file the scan produces is the questionnaire record it imports for a matter that has a questionnaire: it is staged under the repository's `.tmp/client-status/<uuid>/` and deleted before that matter's report is finished, so no client folder gains a file.

The walk is bounded. Direct children of `Estate Planning Open` are matters, and children of a single-letter bucket under `Estate Planning Closed` are matters; either archive may be the root the caller names, or sit one level below it. Every other root recognizes those two archive folders, the six lifecycle folder names, the ten old ones, the four questionnaire working files at a client root, a `.lily` name, and an ordinary `Last, First...` folder name. Below the root the walk enters only the folders that lead to client folders — the archive, a bucket of client folders, or a single-letter bucket — and never more than two of them before a matter. A folder at that limit that is neither a matter nor a named archive is counted and skipped rather than entered. The closed archive's other buckets (`2010-2015 clients`, `2024.3.26.Executed Documents`) are thus counted and never walked, dotfolders and `_Inbox*` are skipped, symlinks are never followed, and nothing inside a matter is walked. The report carries `scanned_directories` and `skipped_non_matters` so a caller can see the bound held.

Every matter reports `path`, `name`, `organization`, `sync`, `questionnaire`, `engagement_letter`, `engagement`, `documents`, `signed_count`, `finals_count`, `drafts_present`, `lifecycle`, `next_step`, and `message`. `lifecycle` is the six steps in order, each with its `id`, `folder`, `label`, `action`, `purpose`, `state`, and `detail`. `organization` is `canonical`, `legacy` when the folder still uses an old stage name or keeps questionnaire files at the client root, or `conflict` when an old and a current stage name coexist or the questionnaire files exist in both places.

`sync` is `ready`, `not_ready`, `not_applicable`, or `not_checked`, with Dropbox's own `status` and the message that holds the folder. Only an `up to date` answer is ready. A folder outside the Dropbox root is `not_applicable`, never a green badge, and its message says so. Every folder inside the root is checked in one `dropbox filestatus <folder...>` call; a status that is not up to date holds that folder, and a command that fails holds all of them with the same actionable message. A batch line belongs only to the folder whose own path it carries: a folder whose line is missing, unreadable, unexpected, or printed twice is held rather than matched to another folder's answer, because two client folders are never allowed to borrow each other's `up to date`. `--no-sync` runs no check at all and reports `not_checked`.

`questionnaire` is `missing` (no current questionnaire in `1 - Preparation`, whether fixed or client-qualified), `unreadable` (the PDF exists but the document import could not read it, so `problem` carries the importer's message), `unvalidated` (a missing, stale, unreadable, or failed receipt, or unreadable answers), `review` (validated, with unresolved review items counted in `review_count`), or `ready`. A PDF with neither answers nor a receipt is a valid legacy questionnaire and stays `ready` while the document import reads it. A broken answers file or receipt never aborts the library scan; it is that matter's `problem`. Only an import that proves the PDF itself cannot be read makes the questionnaire `unreadable`; a missing renderer or an unreadable record stays in `documents.error`.

`engagement` is `missing`, `unreadable`, `review`, or `ready`, with `present`, `signing_date`, and the `reasons` it is not ready. It reads `2 - Engagement/Engagement.json` through the same `read_record` and `engagement_ready` the drafting gate uses; it never runs the engagement agent and never writes `Engagement Review.md`.

`documents` is `required`, `ready`, `filed`, `blocked`, and `error`, derived only when a current questionnaire exists in `1 - Preparation`: the scan imports that questionnaire through `lily-render` into its scratch folder and compares the drafts-stage plan with the stage folders, exactly as `client advance` does. The engagement letter is a preparation-stage requirement, so it is reported separately as `engagement_letter` rather than counted among the drafts. A missing renderer or an unreadable or scanned PDF becomes that matter's `error` (`missing_renderer`, `unreadable_intake`, or `record`) instead of failing the report, and an `unreadable_intake` also marks the questionnaire `unreadable`. `signed_count` counts visible PDFs in `5 - Signed` and visible PDF or DOCX files in the older `4 - Signings`, `3 - Signed`, and `2 - Executed Docs`, excluding notes and guidance files and hidden files; a `.lily` file or a folder never counts.

`naming` reports the file-level shape: `state` is `ready`, `advisory`, or `review`, with `structural` and `advisory` lists. A structural issue is one Organize can fix, such as a document carrying another stage's status marker or a draft sitting in Finals; it puts Source in review and holds the later steps. An advisory issue is one Organize does not rewrite, such as a legacy `.doc` file or a manually added document whose stem does not carry the client name.

`next_step` is the one word a client list needs, in this precedence: `wait_for_sync` while Dropbox is not ready, `signed` when signed documents are already filed, `organize` for a `conflict` or `legacy` folder, `preparation` when the intake is missing or cannot be read, `preparation_review` for unvalidated answers or pending review items, `prepare` when the questionnaire is ready, no engagement record exists, and the unsigned engagement letter is missing, `engagement` when there is no engagement record, `engagement_review` when it is unreadable or not ready, `needs_roles` when only blocked document requirements remain, `draft` when ready requirements remain, `finalize` when every draft is filed but the finals PDFs are not, `signing` when the finals PDFs are ready and no signed copy is filed, `drafted` when the questionnaire calls for no documents, and `review` for a document error or an unknown state. `message` carries the specific reason or the next action rather than restating the word.

The command prints one JSON report (`root`, `scanned_directories`, `skipped_non_matters`, `matters`) and exits 0 even when matters carry blockers, because the report is a description and not a failure. Only a library root that does not exist is an error, printed as JSON on stderr with a non-zero exit.

## Release

`scripts/release.py` owns the version files. `make release V=X.Y.Z` updates `package.json`, the frontend `package.json`, `Cargo.toml`, `tauri.conf.json`, the `lily` entry in `Cargo.lock`, and the frontend workspace entry in `bun.lock`, then commits `Bump version to X.Y.Z`. After that bump merges, `make release-tag V=X.Y.Z` tags `origin/main` with the annotated version tag.

`make release-check` fails when the version files disagree, and `make release-notes` drafts Markdown from the previous tag to `HEAD` (or `V=X.Y.Z`). Releases are built and published manually: build the platform bundles with `make build`, then publish them with `scripts/release.py publish --api <forge-api> --repo <owner>/<repo> --tag <tag> --title <title> --notes <file> --assets-dir <dir>`. The macOS bundle is unsigned; signing and notarization stay a manual Mac step.

## Environment

- `LILY_RENDER_BIN` overrides the `lily-render` path. The default is `target/debug/lily-render` at the repository root. `docx draft-agent` uses it to import the client questionnaire, `layout` uses it to render pages, and `doctor --strict` checks it.
- `LILY_TEMPLATES` overrides the template library path. The default is `~/Carelaw/carelaw-lily/Templates`.
- `LILY_BUN` overrides the Bun binary the questionnaire converter runs through. `LILY_WORDCRAFT` overrides the `wordcraft-cli` path, which is the preferred DOCX-to-PDF converter for the questionnaire, page rendering, and finals. `LILY_LIBREOFFICE` overrides the LibreOffice fallback. `doctor --strict` checks that one of the two is available.
- `LILY_ADVANCE_WORK_DIR` overrides where `client advance` and `client draft` keep their run bundles; the default is `.tmp/client-advance` at the repository root.
- `LILY_CLIENT_STATUS_WORK_DIR` overrides where `client status` stages the questionnaire record it imports for a matter; the default is `.tmp/client-status` at the repository root.
- `LILY_DROPBOX_ROOT` overrides the Dropbox root whose client folders are gated on `dropbox filestatus` reporting `up to date`; the default is `/home/parker/Carelaw/carelaw-dropbox/Team Care Law Dropbox/CLC and EAB DATA/JDR/Estate Planning Files`. `LILY_DROPBOX_CLI` overrides the `dropbox` command, for a different install location or a test stand-in.
- `OLLAMA_API_KEY` supplies the Ollama Cloud key for the drafting run and for questionnaire transcription. `LILY_AGENT_MODEL` overrides the model when a different variant is wanted.
- `layout` needs WordCraft or LibreOffice and `pdftoppm`; `docx draft-agent` needs the same renderer and `pdftoppm` for page review. `docx final` uses the same converter. `questionnaire convert` needs `pdftoppm` for every transcribed form, `pdftotext` when the PDF carries text, and WordCraft or LibreOffice for a DOCX.

Build the renderer before using `docx draft-agent`, `layout`, or `doctor --strict`:

```bash
cd apps/desktop/backend
cargo build --bin lily-render
```

## Notes

- `template inspect` traverses the whole document tree, so it finds content inside footer text boxes that a body-only map would miss.
- The templates live in the private `carelaw-lily` repository because they carry the firm's legal text. The CLI is safe to run against synthetic fixtures; do not point it at a real client folder while testing.
- The old SDT tooling and corpus were retired. Their archive lives at `Archive/SDT Tooling/` and in the Carelaw repository's `Archive/SDT Golden Corpus/`.
