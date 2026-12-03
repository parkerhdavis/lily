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

The app is three actions over a client folder, plus a read-only view of the whole library. The folder holds the record; Lily keeps no client state of its own, and the drafting action reads the engagement stage before it starts because a folder without a signed engagement or recorded payment is not ready to draft.

### Organize a Folder
- The client folder is chosen once, in the header, and every action works on it
- Lily proposes the moves and renames that put the folder in the standard shape: four stage folders, loose material gathered into `0 - Information`, category names settled on one spelling, and a draft's `(review)` marker matched to whether the file carries tracked changes
- An older folder's stage names are migrated in place: `0 - Source Files` becomes `0 - Information`, `1 - Drafts` becomes `2 - Drafts`, and `2 - Executed Docs` becomes `3 - Signed`
- The root keeps the working record: `Questionnaire.pdf`, `Conversion Report.md`, `Questionnaire Answers.json`, `Questionnaire Validation.json`, and any workflow-level review notes
- Nothing changes until the proposal is applied, and a move whose destination exists is skipped

### Build a Questionnaire
- The folder is the record. Lily reads the old questionnaire from the files already in it and builds the current Estate Planning Questionnaire at the root
- A fillable form is read field by field; a scanned, handwritten, or plain-text form is transcribed page by page. Anything illegible or ambiguous stays a review item, a minor inferred value such as a state read from the city and ZIP is explicitly marked for attorney review, and every review item holds drafting until the attorney settles it
- The conversion report lists the values the new form could not place and the questions the attorney has to settle, and the answers file carries the review items that hold drafting until they are resolved
- Every build writes `Questionnaire Validation.json` beside the form and the answers, with the page count, the hash of the built PDF, the hash of the answers it validated, and the validator's own details. Drafting reads that receipt, so editing the answers or rebuilding the PDF holds drafting until the questionnaire is rebuilt and revalidated

### Record the Engagement
- `1 - Engagement` holds the material that proves the engagement: the signed letter, the payment evidence, and the scheduling or logistics record that fixes the signing date
- `Read engagement files` reads every supported file in that folder, including PDF pages, DOCX files through headless LibreOffice, plain text and markdown, and image scans
- Lily writes `Engagement.json` as the durable record and `Engagement Review.md` as its readable view. A signature must be visible or explicitly evidenced, payment needs a check, receipt, or similar record rather than the letter's fee terms, and the signing date comes from scheduling evidence rather than the letter's send or signature date
- Missing, ambiguous, or conflicting evidence leaves a review item and keeps drafting held. When the evidence files are unchanged, a repeat reading preserves the attorney's edits to the record and only regenerates the review view

### Draft Documents
- Lily lists the documents the questionnaire calls for and holds them until the engagement record is ready, the questionnaire's validation receipt matches the current questionnaire and answers, and the answers have no unresolved review items
- Lily never starts drafting on its own. The plan shows which documents are ready, and the attorney selects the documents and presses Draft; a document already filed in `2 - Drafts` is never drafted again
- The signing date is written into the job as guidance beside the template's own instructions, so every document dates the client's signature the same way
- Every run drafts from the template, reviews each rendered page, and files a review copy in `2 - Drafts`
- Each run writes `2 - Drafts/Review Notes.md` with every document it selected, the review copy's path, and the agent's summary and flags, including the rows that failed

### Dropbox-Backed Client Folders
- A client folder inside the firm's Dropbox is changed only while Dropbox reports it up to date. The root is `/home/parker/Carelaw/carelaw-dropbox/Team Care Law Dropbox/CLC and EAB DATA/JDR/Estate Planning Files`, overridden with `LILY_DROPBOX_ROOT`
- Lily runs `dropbox filestatus` on the client folder and releases it only when the answer parses as `up to date`. `syncing`, `uploading`, `downloading`, `connecting`, `paused`, an error, a missing CLI, a missing folder, a failed command, or unreadable output holds every action that writes into the folder, and the message names what Dropbox reported
- Organizing is held when the proposal is applied, but the proposal itself is read-only and may still be viewed. Questionnaire conversion and rebuild, engagement reading, and drafting are held before they touch the folder
- A folder outside the root is not Dropbox-backed: Lily makes no Dropbox call and behaves exactly as before

### Browse the Client Library
- The Client Library screen reads every client folder under a configured library root and reports each matter's organization, Dropbox sync state, questionnaire and engagement state, filed and blocked documents, signed count, and the next step the scan names
- The screen is read-only: it changes no client folder, and **Open Client** is its only action, selecting that folder and opening the Organize screen
- Library roots are chosen from the list already stored in Settings, and **Add Folder** saves a new one from the same screen
- `scripts/lily client status <library-root>` prints the same report without the app

### Run the Workflow Without the App
- `scripts/lily client advance --client-dir <client> --templates-dir <templates>` prepares the folder headlessly: it settles the stage folders, validates the questionnaire, reads the engagement, and plans the documents. It never drafts, and its `status` is `ready_to_draft` when documents are waiting, `complete` when everything is already filed or none are required, `needs_review` for a gate the files cannot pass, or `failed`
- `scripts/lily client draft --client-dir <client> --templates-dir <templates>` is the deliberate drafting run. It repeats the same preparation, rechecks Dropbox and the file gate, then drafts every ready document with no review copy yet and writes the review notes. Its `status` is `drafted`, `complete`, `needs_review`, or `failed`
- Running either command twice is safe: a rebuild never rewrites the answers, an unchanged engagement reading skips the model, and a filed review copy is never drafted again
- A gate the folder's files cannot pass is a `needs_review` result naming the file that holds it, not a crash. `advance` exits non-zero for `needs_review` and `failed`; `draft` exits non-zero for `needs_review` and `failed`, while still printing the JSON

### What a Client Folder Holds
- `Questionnaire.pdf`, `Conversion Report.md`, `Questionnaire Answers.json`, and `Questionnaire Validation.json` at the root
- `0 - Information/` for the material the questionnaire came from
- `1 - Engagement/` for the engagement evidence, its record, and its review
- `2 - Drafts/` for the drafts, their review copies, and the run's review notes
- `3 - Signed/` for the executed documents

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
