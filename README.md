![Lily Icon](./resources/icons/128x128.png)
# Lily

Legal document drafting toolkit, created custom for an estate-planning law firm.

Lily turns a client's Estate Planning Questionnaire into drafts. An agent edits a copy of the appropriate Word template, reviews every rendered page, and writes the draft as a tracked-changes copy the attorney reads against the template. Deterministic checks prove the draft keeps the template's formatting and that accepting every change reproduces the drafted text.


## Stack
- **Runtime / Package Manager:** Bun
- **Desktop Framework:** Tauri 2 (Rust backend)
- **Frontend:** React + TypeScript
- **Styling:** Tailwind CSS + daisyUI


## Workflow

The workflow is headless first: `scripts/lily` exposes every lifecycle action, and the app is a GUI convenience over the same client folder and document primitives. Nothing in the workflow requires the GUI. The client folder holds the record, and the six folders inside it are the six lifecycle steps: `0 - Source`, `1 - Preparation`, `2 - Engagement`, `3 - Drafts`, `4 - Finals`, and `5 - Signed`. Each step opens the one action that advances it, so the folder list, the lifecycle, and the actions are the same definition rather than three that can drift apart.

### The Client Lifecycle
- **Source** holds the source material the matter starts from: old questionnaires, existing documents, correspondence, and notes. Its action is Organize.
- **Preparation** holds the current Estate Planning Questionnaire, its answers, its validation receipt, the conversion report, and the unsigned engagement letter. Its action is Prepare.
- **Engagement** holds the signed letter, payment evidence, and scheduling that fix the signing date. Its action is Read Engagement Files.
- **Drafts** holds the drafts and the drafting run's notes. Its action is Draft Documents.
- **Finals** holds the PDFs of the approved documents, ready for signature. Its action is Finalize Documents.
- **Signed** holds the signed PDFs of the executed documents. Its action opens the folder.

### Organize a Folder
- Organize proposes the moves and renames that put the folder in the lifecycle shape: the six step folders, loose material gathered into `0 - Source`, category names settled on one spelling, the current questionnaire and report named for the client, and each document carrying the status marker its stage expects. A draft carries `(draft)`, a signature-ready PDF carries `(ready)`, and a signed PDF carries `(signed)`; a document carrying another stage's marker is proposed for the move.
- The questionnaire working files move from the client root into `1 - Preparation`; an older folder's stage names are migrated in place, highest slot first so a rename never lands on a folder that is itself waiting to move
- Nothing changes until the proposal is applied, and a move whose destination exists is skipped

### Build a Questionnaire
- The folder is the record. Lily reads the old questionnaire from the files already in `0 - Source` and builds the current Estate Planning Questionnaire in `1 - Preparation` as `Questionnaire - <Client>.pdf`. A current form that is already in `1 - Preparation` is the intake itself and is not converted again
- `scripts/lily client prepare --client-dir <client>` is the one-command path: it finds the old form in the source material, uses the configured template library, converts or rebuilds the current form, and writes the working files into `1 - Preparation`. The CLI reads the same `settings.json` as the app, so a template library or Ollama Cloud key saved in Settings is available headlessly; `scripts/lily config show` and `config set` manage those values
- `scripts/lily questionnaire convert --questionnaire <old form> --templates-dir <templates>` runs the same conversion headlessly when the form must be named explicitly. When the form sits anywhere inside a client folder, the client folder and the `1 - Preparation` output are inferred from its lifecycle markers; `--client-dir` names the folder explicitly when the form is elsewhere, and is created if needed
- A fillable form is read field by field; a scanned, handwritten, or plain-text form is transcribed page by page. Anything illegible or ambiguous stays a review item, a minor inferred value such as a state read from the city and ZIP is explicitly marked for attorney review, and every review item holds drafting until the attorney settles it
- The conversion report lists the values the new form could not place and the questions the attorney has to settle, and the answers file carries the review items that hold drafting until they are resolved
- Every build writes `Questionnaire Validation.json` beside the form and the answers, with the page count, the hash of the built PDF, the hash of the answers it validated, and the validator's own details. Drafting reads that receipt, so editing the answers or rebuilding the PDF holds drafting until the questionnaire is rebuilt and revalidated

### Prepare the Engagement Letter
- The Preparation step drafts the unsigned engagement letter from its template into `1 - Preparation` as `Engagement Letter - <Client> (draft).docx`, before the clients sign it, so the letter never waits on an engagement record that the letter itself creates
- The letter is finalized beside the draft as `Engagement Letter - <Client> (ready).pdf`, and the signed copy is filed in `2 - Engagement` as `(signed).pdf`
- The letter is handed the current date as guidance, because its date is the date it is sent; the substantive documents are dated later with the signing date

### Record the Engagement
- `2 - Engagement` holds the material that proves the engagement: the signed letter, the payment evidence, and the scheduling or logistics record that fixes the signing date
- Read Engagement Files reads every supported file in that folder, including PDF pages, DOCX files through WordCraft or LibreOffice, plain text and markdown, and image scans
- Lily writes `Engagement.json` as the durable record and `Engagement Review.md` as its readable view. A signature must be visible or explicitly evidenced, payment needs a check, receipt, or similar record rather than the letter's fee terms, and the signing date comes from scheduling evidence rather than the letter's send or signature date
- Missing, ambiguous, or conflicting evidence leaves a review item and keeps drafting held. When the evidence files are unchanged, a repeat reading preserves the attorney's edits to the record and only regenerates the review view

### Draft Documents
- Lily lists the documents the questionnaire calls for and holds them until the engagement record is ready, the questionnaire's validation receipt matches the current questionnaire and answers, and the answers have no unresolved review items
- Lily never starts drafting on its own. The plan shows which documents are ready, and the attorney selects the documents and presses Draft; a document already filed in its stage is never drafted again
- The signing date is written into the job as guidance beside the template's own instructions, so every document dates the client's signature the same way
- Every run drafts from the template, reviews each rendered page, and files a `(draft)` copy in `3 - Drafts`
- Each run writes `3 - Drafts/Review Notes.md` with every document it selected, the draft's path, and the agent's summary and flags, including the rows that failed

### Draft from a Questionnaire Without the App
- `scripts/lily draft --questionnaire <pdf> --templates-dir <templates> [--document <name> ...] [--client <name> ...]` is the short headless path from one completed questionnaire to its tracked-changes drafts. It needs no answers file, validation receipt, engagement record, or client lifecycle
- The questionnaire is imported through the same `lily-render --questionnaire` record the app uses. The record's own document plan supplies each requirement's template and client, so `--document "Pour Over Will" --document "Living Will"` drafts each per-client document for every client the record names. `--client` limits a run to one client; a joint document is drafted once
- Each selected document runs through `docx draft-agent` and is filed as the tracked-changes `<Document> - <Client> (draft).docx`; the run writes `Review Notes.md` beside it. When the questionnaire sits anywhere inside a client folder, the drafts default to that folder's `3 - Drafts`, and the Dropbox check uses the client folder
- An existing draft is never replaced without `--force`, and a document the record marks not ready is held unless `--force` overrides it. A failed document does not stop the run; it is recorded and the remaining documents continue

### Finalize Documents
- The Finals step lists the DOCX files in `3 - Drafts` and lets the attorney select the approved ones
- Each selected draft has its tracked changes accepted and is rendered to PDF with WordCraft (or LibreOffice as a fallback), then filed in `4 - Finals` as `<Document> - <Client> (ready).pdf`
- The Preparation step uses the same finalize action for the engagement letter, writing `(ready).pdf` beside the `(draft).docx`
- A signed PDF is filed in `5 - Signed` as `(signed).pdf` after execution; the app never alters a signed instrument

### Dropbox-Backed Client Folders
- A client folder inside the firm's Dropbox is changed only while Dropbox reports it up to date. The root is `/home/parker/Carelaw/carelaw-dropbox/Team Care Law Dropbox/CLC and EAB DATA/JDR/Estate Planning Files`, overridden with `LILY_DROPBOX_ROOT`
- Lily runs `dropbox filestatus` on the client folder and releases it only when the answer parses as `up to date`. `syncing`, `uploading`, `downloading`, `connecting`, `paused`, an error, a missing CLI, a missing folder, a failed command, or unreadable output holds every action that writes into the folder, and the message names what Dropbox reported
- Organizing is held when the proposal is applied, but the proposal itself is read-only and may still be viewed. Questionnaire conversion and rebuild, engagement reading, and drafting are held before they touch the folder
- A folder outside the root is not Dropbox-backed: Lily makes no Dropbox call and behaves exactly as before

### Browse the Client Library
- The Client Library is the home screen. It reads every client folder under a configured library root and reports each matter's organization, Dropbox sync state, questionnaire and engagement state, filed and blocked documents, final and signed counts, and the next step the scan names
- The screen is read-only: it changes no client folder, and **Open Client** is its only action, selecting that folder and opening its lifecycle at the step the scan's next action names
- Library roots are chosen from the list already stored in Settings, and **Add Folder** saves a new one from the same screen. An install with no root selected is prompted to choose one
- `scripts/lily client status <library-root>` prints the same report without the app, and `scripts/lily client lifecycle <client-dir>` prints one matter's lifecycle

### Run the Workflow Without the App
- `scripts/lily client advance --client-dir <client> --templates-dir <templates> [--stage preparation|drafts]` prepares the folder headlessly: it settles the lifecycle folders, moves the questionnaire files into their step, validates the questionnaire, reads the engagement, and plans the documents. It never drafts, and its `status` is `ready_to_draft` when documents are waiting, `complete` when everything is already filed or none are required, `needs_review` for a gate the files cannot pass, or `failed`. With `--stage preparation` it stops after the questionnaire and plans the engagement letter instead.
- `scripts/lily client draft --client-dir <client> --templates-dir <templates> [--stage preparation|drafts]` is the deliberate drafting run. It repeats the same preparation, rechecks Dropbox and the file gate, then drafts every ready document with no filed copy yet and writes the stage notes. Its `status` is `drafted`, `complete`, `needs_review`, or `failed`
- Running either command twice is safe: a rebuild never rewrites the answers, an unchanged engagement reading skips the model, and a filed draft is never drafted again
- A gate the folder's files cannot pass is a `needs_review` result naming the file that holds it, not a crash. `advance` exits non-zero for `needs_review` and `failed`; `draft` exits non-zero for `needs_review` and `failed`, while still printing the JSON

### What a Client Folder Holds
- `0 - Source/` for the material the matter started from
- `1 - Preparation/` for `Questionnaire - <Client>.pdf`, `Conversion Report - <Client>.md`, `Questionnaire Answers.json`, `Questionnaire Validation.json`, and the engagement letter's `(draft).docx` and `(ready).pdf`
- `2 - Engagement/` for the engagement evidence, its record, and its review
- `3 - Drafts/` for the `(draft)` copies and the run's review notes
- `4 - Finals/` for the `(ready)` PDFs of approved documents, ready for signature
- `5 - Signed/` for the `(signed)` PDFs of executed documents

### File Names
- A generated document is `<Document> - <Name> (<status>)`. The status is `(draft)` while the document is being worked on, `(ready)` when it is signature-ready, and `(signed)` once it is executed. The stage folder and the status marker agree, and Organize moves a document whose marker names another stage.
- `<Name>` is the full client name. One client is `First Last`; a couple sharing a surname is `Jessie and Timothy Flanagan`; a couple with different surnames is `Sarah Olsen and Jeremy Valdez`. The two names are ordered by surname and then first name, and a new folder suggestion uses the same order.
- The current questionnaire and conversion report carry the client name: `Questionnaire - Jessie and Timothy Flanagan.pdf` and `Conversion Report - Jessie and Timothy Flanagan.md`. `Questionnaire Answers.json` and `Questionnaire Validation.json` keep their fixed names because they are machine records that pair with each other.
- A manually added document keeps its own stem and takes the stage's status marker. A stem that does not carry the client name is reported as advisory rather than rewritten.
- `(review)` is the retired marker from before the six-step lifecycle. Organize reads it as `(draft)` and rewrites it.

## Development

```bash
# Install dependencies
make setup

# Run in development mode
make dev

# Build for production
make build
```


## License

Covered under the AGPL License, see [LICENSE](./LICENSE.md)

Beyond that, I only have one rule: **First, do no harm. Then, help where you can.**


## Financial Support

If you have some cash to spare and are inspired to share, that's very kind. Rather than sharing that kindness with me, I encourage you to share it with your charity of choice. 

Mine is the [GiveWell top charities fund](https://www.givewell.org/top-charities-fund) , which does excellent research to figure out which causes can save the most human lives for the money, and put their funds there.

Their grant to the [Against Malaria Foundation](https://www.againstmalaria.com) was shown to deliver outcomes at a cost of just $1,700 per life saved.

![GiveWell Logo](.github/assets/givewell_logo.png)
