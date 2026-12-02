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

The app is three actions over a client folder. The folder holds the record; Lily keeps no client state of its own.

### Organize a Folder
- The client folder is chosen once, in the header, and every action works on it
- Lily proposes the moves and renames that put the folder in the standard shape: the source and drafts folders, loose material gathered into the source folder, category names settled on one spelling, and a draft's `(review)` marker matched to whether the file carries tracked changes
- Nothing changes until the proposal is applied, and a move whose destination exists is skipped

### Build a Questionnaire
- Lily reads the old fillable questionnaire in the folder and builds the current Estate Planning Questionnaire from it
- The conversion report lists the values the new form could not place and the questions the attorney has to settle
- A scanned or plain-text form has to be read page by page; the app reports that instead of guessing values

### Draft Documents
- Lily lists the documents the questionnaire calls for, ready ones selected, and each can be dropped before running
- Every run drafts from the template, reviews each rendered page, and files a review copy in `1 - Drafts`

### What a Client Folder Holds
- `Questionnaire.pdf` and `Conversion Report.md` at the root
- `0 - Source Files/` for the material the questionnaire came from
- `1 - Drafts/` for the drafts and their review copies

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
