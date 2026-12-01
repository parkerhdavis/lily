![Lily Icon](./resources/icons/128x128.png)
# Lily

Legal document drafting and client info management toolkit, created custom for an estate-planning law firm.

Lily reads a client's Estate Planning Questionnaire into a structured client record, then an agent edits a copy of the appropriate Word template and reviews every rendered page. Deterministic checks preserve unrelated formatting and bind the review to the exact candidate, and the attorney approves the result before it enters the client folder.


![Screenshot from v0.3.0 dev build 2026-03-25](./.github/assets/lily_screenshot_home.png)

## Stack
- **Runtime / Package Manager:** Bun
- **Desktop Framework:** Tauri 2 (Rust backend)
- **Frontend:** React + TypeScript
- **Styling:** Tailwind CSS + daisyUI


## Workflow

### Client Management
- Configure one or more **client library directories** to browse all clients from the Clients Hub
- Or open any folder directly — Lily creates a `.lily` project file to track client data
- **Questionnaire-based intake** walks through structured sections (organized by tabs) to gather client info upfront
- **Contacts** can be added and assigned to roles (e.g., "Healthcare POA Agent"); their properties auto-fill across documents via `{Role.property}` syntax

### Document Drafting
1. Choose a template (`.docx` / `.dotx`) to add it to the client's drafting queue
2. The agent edits a copy of the actual template and reviews every page
3. An independent fidelity check proves that unrelated formatting did not change
4. Review the candidate, its changes, and the agent's flags, then approve it as the client draft
5. Open the finished file without Lily rewriting it, or start a new agent revision from the current document

### Client Data
- The filled questionnaire supplies client identities, contacts, roles, and document selections
- Joint matters carry separate identities and role assignments for each client
- Written guidance and approved DOCX snippets supply instructions that do not belong in the client record

### Save and Track
- Track documents through statuses: Not Started → Drafting → Reviewing → Complete → Executed
- Create **dated versions** of documents to preserve history (kept under Lily's local data directory, 20 per document)
- Retain the edit script, formatting receipt, page review, and approval record for each agent-drafted document
- The completed `.docx` is a standard Word file, ready for editing in any word processor

![Screenshot from v0.3.0 dev build 2026-03-25](./.github/assets/lily_screenshot_hpoa.png)
![](./.github/assets/lily_screenshot_saved.png)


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
