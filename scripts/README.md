# Lily Agent Tool Layer

`scripts/lily` is the command line over the client, template, and document primitives that agent workflows need. It reads `.lily` client files and template libraries, inspects a `.docx` without the UI, extracts and diffs normalized document text, applies minimal formatting-preserving edits, and produces independently verified agent review bundles. Legacy plan rendering remains available for old material; new drafting starts from a copied DOCX rather than a document plan. The CLI prints JSON unless a command is explicitly a text diff.

## Commands

```bash
# Client data and a read-only derived summary
scripts/lily client show "/path/to/client/Client.lily"
scripts/lily client show "/path/to/client-folder"

# Every paragraph and SDT, including headers, footers, tables, and text boxes
scripts/lily template inspect "/path/to/Template.docx"

# A template's schema and plan path
scripts/lily template schema "/path/to/Templates" "03 - Will Templates/Last Will and Testament Template.docx"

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

# Render and audit a legacy document plan
scripts/lily plan render --plan "/path/to/plan.json" --client-dir "/path/to/client" \
  --output "/path/to/rendered.docx"
scripts/lily plan audit --plan "/path/to/plan.json" --client-dir "/path/to/client" --json

# Compile a template into a document plan
scripts/lily compile --templates-dir "/path/to/Templates" \
  --template-rel-path "03 - Will Templates/Last Will and Testament Template.docx" \
  --output "/path/to/plan.json" --json

# Produce a draft review bundle, or render pages for a layout check
scripts/lily draft --plan "/path/to/plan.json" --client-dir "/path/to/client" \
  --output-dir ".tmp/draft/review" --json
scripts/lily layout --docx "/path/to/draft.docx" --output-dir ".tmp/draft/pages"

# Render, audit, and compare a plan against its template and a reference draft
scripts/lily review --plan "/path/to/plan.json" --client-dir "/path/to/client" \
  --output-dir ".tmp/draft/review" \
  --reference "/path/to/as-drafted.docx" --json

# Run the LLM reviewer over an existing review bundle
scripts/lily review-agent --bundle ".tmp/draft/review" --json

# Check the environment
scripts/lily doctor
scripts/lily doctor --strict
```

## Agent-First DOCX Drafting

The drafting agent writes a small `docx-edit-script` with `replace_text`, `delete_range`, and `insert_snippet` operations. The editor changes text inside existing runs or adds and removes whole recorded paragraphs. It never regenerates the document body. Approved snippets are plain DOCX paragraphs without relationships, fields, drawings, notes, or section properties.

`docx edit` writes a candidate and a receipt. `docx fidelity` independently compares the base and candidate: retained paragraph formatting XML, non-paragraph XML, and untouched package entries must remain identical, and every inserted or deleted paragraph must match the receipt. The agent must also inspect every rendered page and bind its review to the candidate hash. `docx draft-agent` independently reapplies the final script and requires a byte-identical candidate before reporting it as reviewable. See `prompts/docx-drafting-agent.md` for the edit schema and review contract, and the `lily-draft` skill for the drafting procedure.

The default `--agent-backend ollama` calls Ollama Cloud directly at `https://ollama.com/v1/chat/completions`; it does not start an OpenCode session. `--agent-model deepseek-v4.1-flash:1017#max` selects the enforced drafting model used by the batch runner. Set `OLLAMA_API_KEY` to a dedicated key, store it with `opencode service set env OLLAMA_API_KEY`, or rely on the active Ollama Cloud account from `opencode auth export`, in that precedence order. Use `--agent-backend opencode` only for the older session-based path.

## Release

`scripts/release.py` owns the version files. `make release V=X.Y.Z` updates `package.json`, the frontend `package.json`, `Cargo.toml`, `tauri.conf.json`, and the `lily` entry in `Cargo.lock`, then commits `Bump version to X.Y.Z`. After that bump merges, `make release-tag V=X.Y.Z` tags `origin/main` with the annotated version tag. Push the tag to start the release workflow.

`make release-check` fails when the version files disagree, and `make release-notes` drafts Markdown from the previous tag to `HEAD` (or `V=X.Y.Z`). The release workflow in `.forgejo/workflows/release.yml` runs on a `v*` tag, builds Linux, Windows, and macOS bundles, and publishes them to a Forgejo release with the generated notes. The macOS bundle from CI is unsigned; signing and notarization stay a manual Mac step.

## Environment

- `LILY_RENDER_BIN` overrides the `lily-render` path. The default is `target/debug/lily-render` at the repository root.
- `LILY_TEMPLATES` overrides the template library path. The default is `~/Carelaw/carelaw-lily/Templates`.
- `OLLAMA_API_KEY` supplies a dedicated Ollama Cloud key. `LILY_AGENT_BACKEND` selects `ollama` or `opencode`, and `LILY_AGENT_MODEL` overrides the model when a different variant is wanted.
- `review` also needs `pdftotext` for page text statistics; `layout` and `review` need LibreOffice and `pdftoppm`.
- `review-agent` runs `opencode` by default, or `LILY_AGENT_COMMAND`, and writes `agent-flags.json` and `agent-summary.md` into the bundle.

Build the renderer before using `plan render`, `draft`, `review`, or `doctor --strict`:

```bash
cd apps/desktop/backend
cargo build --bin lily-render
```

## Notes

- `template inspect` traverses the whole document tree, so it finds content inside footer text boxes that a body-only map would miss.
- `client show` derives spouse, children, minor-children, and role assignments for the agent's benefit. It does not write the resolved values back to the `.lily` file; that remains the app's job.
- The templates live in the private `carelaw-lily` repository because they carry the firm's legal text. The CLI is safe to run against synthetic fixtures; do not point it at a real client folder while testing.
- The old SDT tooling and corpus were retired. Their archive lives at `Archive/SDT Tooling/` and in the Carelaw repository's `Archive/SDT Golden Corpus/`.
