# DOGGS

DOGGS is a small, self-hosted document inbox and archive for a Mac, Ubuntu server, or NAS. Drop PDFs, Office files, open document formats, text files, or tabular data into an incoming folder and DOGGS extracts text, optionally uses local OCR and local AI, stores the document in a dated archive, and keeps a plain CSV index.

It has no cloud account, no database server, and no mandatory AI dependency.

## What it does

- Watches an inbox for supported documents every five minutes, and scans once immediately at startup.
- Reads embedded PDF metadata (title, author, subject, keywords, creator, producer, and dates) and extracts text from PDFs, DOCX, XLSX, PPTX, ODT, ODS, ODP, CSV, TSV, TXT, Markdown, HTML, XML, JSON, YAML, RTF, EPUB, and similar text-based files.
- Uses Tesseract OCR for scanned PDFs with little embedded text and for scanned images (PNG, JPEG, TIFF, BMP, WebP, GIF).
- Assigns a main category with a fast built-in classifier (German keyword seeds plus Naive Bayes that learns from your manual category choices); no LLM needed.
- Classifies every document with Claude (Haiku, through the Claude CLI) for date, category, tags, filename slug, and summary; see "Claude classification, night window and budget". Settings → AI & classification has a selector "Klassifizierung" (Claude Haiku, default; Lokales LLM (Ollama), optional; Heuristik). The local LLM has no night window and is never counted in the Claude budget or usage log.
- Falls back to deterministic rules for the file name when Claude fails or has not run yet.
- Stores documents under `archive/YYYY/YYYY-MM-DD_slug.<original-extension>` and detects duplicates by SHA-256.
- Keeps searchable metadata in `data/index.csv`.
- Provides search, PDF preview, live Ollama/OCR status, and an expandable processing pipeline.
- Filters documents by year, tags, duplicate state, and free-text search.
- Shows inferred and custom document tags; tags can be added, removed, renamed, ignored, and used as filters.
- Lets you edit document title, filename, archive year, summary, and custom tags. OCR text is shown read-only and is always saved automatically; **OCR ausführen** (top region) and **OCR alle Seiten** (full OCR) sit in the document header.
- Navigates the document list with the up and down arrow keys outside form fields.
- Groups duplicate copies under one list item and provides a preview grid for reviewing or removing copies.
- Reprocesses all indexed documents with first-page OCR and heuristics, without Claude, through **Alle Dokumente neu einlesen (ohne Claude)** in the footer (Claude runs through **Neu klassifizieren**, also in the footer next to the Claude status).
- Switches the document list between **Kompakt** (one long list) and **Spalten** (several columns) in the header; the choice is kept in the browser (`localStorage` key `doggs-view`).
- Filters documents without stored OCR text (**OCR fehlt**, `missing_ocr=1` on `/api/index`, next to "Duplicates only").
- Uses custom tooltips (`static/js/tooltip.js`, `data-tip` attributes) instead of native `title` tooltips; they show instantly on hover and keyboard focus.
- Provides screenshot data at `/?demo=true` without writing to the archive or CSV index.

## Quick start

Clone the repository and run the interactive installer:

```bash
chmod +x install.sh run.sh
./install.sh
```

It asks for storage folders, local versus systemd installation, OCR language, and local Ollama preferences. Nothing is installed until the final confirmation.

### One-line installation

This creates a shallow Git checkout in `./doggs` and starts the same interactive installer. Git must be installed first:

```bash
curl -fsSL "https://raw.githubusercontent.com/nickyreinert/doggs/main/install.sh?cache_bust=$(date +%s)" | bash
```

Set `DOGGS_INSTALL_DIR` to choose a different destination:

```bash
curl -fsSL "https://raw.githubusercontent.com/nickyreinert/doggs/main/install.sh?cache_bust=$(date +%s)" | DOGGS_INSTALL_DIR="$HOME/Applications/doggs" bash
```

For a local installation, start DOGGS with:

```bash
./run.sh
```

Open [http://localhost:8383](http://localhost:8383), drop supported documents into the configured incoming folder, and use the expandable **Pipeline** footer to inspect processing files or trigger a manual scan.

### Updating

From the installed DOGGS folder, run:

```bash
./update.sh
```

It stops `doggs.service` when active, fetches and checks out the latest `origin/main` commit, refreshes dependencies, and starts the service again. It does not download archives or alter configuration/data folders.

To update with a one-liner from inside the installed DOGGS folder, use the update wrapper rather than the installer:

```bash
curl -fsSL "https://raw.githubusercontent.com/nickyreinert/doggs/main/update.sh?cache_bust=$(date +%s)" | bash
```

The first update on an archive-based installation creates a shallow Git checkout; after that, plain `git pull` works from the DOGGS folder.

The scripts use plain high-contrast text by default. Set `DOGGS_COLOR=1` if your terminal theme renders ANSI colors clearly.

## Document flow

```text
incoming/ ──→ text extraction / OCR / metadata ──→ archive/YYYY/
                 │                    │
                 │                    └── data/index.csv
                 ├── duplicate hash ─────→ duplicates/
                 └── processing failure ─→ errors/
```

Supported documents are moved, not copied, after processing. OCR actions are available for PDFs and images; native text extraction is used for the other formats. Keep a source-scanner folder separate if it needs its own retention policy.

The archive heals itself on every scan: a document you move or rename inside the year folders by hand is re-linked to its index entry by SHA-256, supported files in a year folder that have no index entry are indexed where they are (identical copies go to `_Duplicates`), and dates outside 1900 to next year, such as reference numbers that look like dates, are ignored.

## Installation

### macOS

The installer creates `.venv`. When OCR is needed, it detects Homebrew and installs the Tesseract engine plus language data automatically after confirmation:

```bash
brew install tesseract tesseract-lang
```

For German, enter `deu` for **Tesseract OCR language**. For combined German and English OCR, enter `deu+eng` (a comma is accepted and normalized too). The installer verifies each language before continuing.

### Ubuntu, Debian, and NAS systems

Run the same installer and answer `y` to **Install as a systemd service**:

```bash
./install.sh
```

It installs Python, Tesseract, and the selected language package (for example `tesseract-ocr-deu`), installs the app under `/opt/doggs`, and starts `doggs.service`.

The system service is enabled at boot and runs in the background as the account that installed DOGGS, so it can access that account's mounted document folders. Do not run `run.sh` for a system install. To inspect it, use `sudo systemctl status doggs --no-pager`; its logs are available through `sudo journalctl -u doggs -n 100 --no-pager`.

```bash
sudo systemctl status doggs
sudo systemctl restart doggs
sudo journalctl -u doggs -f
```

## Configuration

The installer creates `.env`, which is not committed to Git. You can create it manually too:

```bash
cp .env.example .env
```

Restart DOGGS after changing `.env`. Relative local paths are resolved from the app directory; use absolute paths for systemd and NAS mounts.

| Setting | Purpose | Default |
| --- | --- | --- |
| `INCOMING_DIR` | Folder scanned for PDFs | `./incoming` |
| `ARCHIVE_DIR` | Destination archive root | `./archive` |
| `DATA_DIR` / `CSV_PATH` | CSV metadata storage | `./data` |
| `ERROR_DIR` / `DUPLICATE_DIR` | Files that need attention | `./errors`, `./duplicates` |
| `HOST` / `PORT` | Web server binding | `0.0.0.0`, `8383` |
| `POLL_SECONDS` | Inbox rescan interval | `300` |
| `RECURSIVE_SCAN` | Scan inbox subfolders (`0` or `1`) | `0` |
| `OCR_LANG` | Tesseract language code | `eng` |
| `AI_MODE` | `ollama` (search embeddings available) or `heuristic`; not used for classification | `ollama` |
| `OCR_AUTO` | OCR new incoming documents automatically (`1`) or only when you trigger it in the UI (`0`) | `1` |
| `CLAUDE_MODEL` | Claude model for classification (newest Haiku: `claude-haiku-5-5`) | `claude-haiku-4-5` |
| `CLAUDE_INPUT_CHARS` | Maximum characters sent to Claude | `6000` |
| `CLAUDE_NIGHT_START` / `CLAUDE_NIGHT_END` | Window (Europe/Berlin) for automatic Claude calls | `01:00` / `06:00` |
| `CLAUDE_DAILY_BUDGET_EUR` | Local daily budget estimate for automatic calls | `1.00` |
| `CLASSIFY_BACKEND` | Classification backend: `claude` (Haiku), `ollama` (optional local LLM, uses `AI_MODEL`) or `heuristic`. Also the Settings selector "Klassifizierung"; setting it here locks the selector | `claude` |
| `CLAUDE_USAGE_PATH` | Token usage log (see "Claude token usage log") | `./cache/claude_usage.jsonl` |
| `FAST_MIN_CONFIDENCE` | Minimum confidence before the fast classifier assigns a category | `0.6` |
| `EMBED_MODEL` | Ollama embedding model for semantic search (empty disables embeddings; keyword search still works; also selectable in Settings → AI & classification when not set in `.env`) | `jina/jina-embeddings-v2-base-de` |
| `SEARCH_DB_PATH` | Local search index (a rebuildable cache; keep it out of synced folders) | `./cache/search.sqlite` |
| `SEARCH_OCR_PAGES` | Pages OCR'd for the search index when a PDF has no text layer | `3` |
| `EXTERNAL_API_TOKEN` | Bearer token required by the external archive API | unset (API disabled) |

The footer reports Ollama connectivity, selected-model availability, and OCR-language readiness.

For multiple Tesseract languages, use `+`, for example `OCR_LANG=deu+eng`. DOGGS also accepts the older comma form (`deu,eng`) and normalizes it automatically.

By default, DOGGS scans only PDFs placed directly in `INCOMING_DIR`; subfolders are ignored. Set `RECURSIVE_SCAN=1` only when nested inbox folders are intentional.

## Opening DOGGS from another device

`HOST=0.0.0.0` means “listen on every network interface”; it is not an address to type into a browser. Open the LAN address shown by `run.sh`, for example `http://192.168.178.150:8383`. If that address still cannot be reached while DOGGS is running, allow incoming TCP port `8383` in the host or NAS firewall. For Docker, publish the port as well (for example, `-p 8383:8383`).

## External LLM API

DOGGS offers a read-only API for external LLM tools. It runs on the same port as the web app, configured through `PORT`. Enable it by setting a strong bearer token in `.env` and restarting DOGGS:

```dotenv
EXTERNAL_API_TOKEN=replace-with-a-long-random-secret
```

In **Settings → API & MCP**, enter the SMB share URL that exposes the archive to the external client, for example `smb://nas.local/documents`. SMB sharing must be enabled and the archive must be reachable through that share. DOGGS returns archive-relative document pointers as `smb_url`; it does not transfer document bytes through the external API.

Every request requires the header `Authorization: Bearer <EXTERNAL_API_TOKEN>`.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/external/v1/catalog` | Lists available years, categories, tags, and SMB configuration status. |
| `GET /api/external/v1/documents` | Searches documents. Supports `q`, `years`, `categories`, `tags`, and `limit` (1-100). Multiple values are comma-separated. |
| `GET /api/external/v1/documents/<id>` | Returns one indexed archive document. |

Example search:

```bash
curl -H "Authorization: Bearer $EXTERNAL_API_TOKEN" \
    "http://nas.local:8383/api/external/v1/documents?q=insurance&categories=insurance&limit=10"
```

The response includes document metadata, summary, tags, category, and an `smb_url` such as `smb://nas.local/documents/2026/2026-08-23_policy.pdf`.

### Full-text and semantic search

DOGGS keeps a search index of the complete text of every archived document: SQLite FTS5 for keywords plus vector embeddings for meaning. The embeddings come from `jina/jina-embeddings-v2-base-de`, a small German/English model of about 0.4 GB RAM. The index lives in `SEARCH_DB_PATH`, builds itself in the background at low CPU priority, and follows every archive change within a minute. Scans without a text layer are OCR'd for the first `SEARCH_OCR_PAGES` pages. Pull the model once:

```bash
ollama pull jina/jina-embeddings-v2-base-de
```

| Endpoint | Purpose |
| --- | --- |
| `GET /api/external/v1/search` | Searches document contents. `q`, optional `mode` (`hybrid` default, `keyword`, `semantic`), `years`, `categories`, `tags`, `limit`. Results include `score`, `similarity`, and the best matching `snippets`. |
| `GET /api/external/v1/documents/<id>/text` | Extracted plain text of one document, paginated with `offset` and `limit` (characters); follow `next_offset`. |
| `GET /api/external/v1/search/status` | Index progress: documents indexed, embedded chunks, pending work. |

### MCP server (Claude and other LLM clients)

The same token also enables a [Model Context Protocol](https://modelcontextprotocol.io) server at `/api/external/v1/mcp`, using the Streamable HTTP transport. It offers the read-only tools `search_documents`, `list_documents`, `get_document`, `get_document_text`, and `list_catalog`.

Each document in the results carries `view_url`, an absolute link that opens the document in the DOGGS web UI (`<base>/?years=<year>&document=<id>`), and `preview_url`, an inline view at `/preview?id=<id>`. Both use the host that served the request. Clients should give the user `view_url` as a clickable link. The same fields appear in the REST document responses. `smb_url` is unchanged.

Claude Code:

```bash
claude mcp add --transport http doggs http://192.168.178.150:8383/api/external/v1/mcp \
    --header "Authorization: Bearer $DOGGS_TOKEN"
```

Claude Desktop launches local servers only, so copy [`mcp_stdio.py`](mcp_stdio.py) (standard library only) to that computer and add it to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "doggs": {
      "command": "python3",
      "args": ["/path/to/mcp_stdio.py"],
      "env": { "DOGGS_URL": "http://192.168.178.150:8383", "DOGGS_TOKEN": "<EXTERNAL_API_TOKEN>" }
    }
  }
}
```

## Local AI with Ollama

DOGGS defaults to `qwen2.5:1.5b`, a small model for local metadata extraction. Ollama is optional: documents still archive using deterministic heuristics when it is unavailable.

## Supported file formats

DOGGS archives these formats and keeps the original file in the archive:

- **PDF** and **XPS/OXPS**
- **Images** (`.jpg`, `.png`, `.tiff`, `.webp`, `.heic`/`.heif`, …), read with OCR
- **Microsoft Office**, modern and legacy: `.docx`/`.docm`/`.dotx`, `.xlsx`/`.xlsm`, `.pptx`/`.pptm`, and the old binary `.doc`, `.xls`, `.ppt`, `.pps`, `.dot`, `.xlt`, `.pot`. Legacy files are read in pure Python; no LibreOffice is needed. A `.doc` that is really RTF or HTML is detected by its content.
- **OpenDocument**: `.odt`, `.ods`, `.odp`, `.odg` and their templates
- **Apple iWork**: `.pages`, `.numbers`, `.key`. Text comes from the `.iwa` archives or the embedded QuickLook PDF, and the embedded preview image is used for thumbnails. iWork *package folders* (a `.pages` directory, as copied by some sync tools) are zipped into the equivalent single-file document before import; empty package folders are reported and left alone.
- **Mail and text**: `.eml`, `.msg` (Outlook), `.rtf`, `.txt`, `.md`, `.csv`, `.json`, `.xml`, `.html`, `.vcf`, `.ics`

For non-PDF documents, DOGGS reads the first 80 non-empty lines (configurable through `LLM_SOURCE_LINES`), where sender, subject, and letterhead usually are, and sends the top part to Claude (at most `CLAUDE_INPUT_CHARS`). Images, and iWork files without extractable text, go through OCR. Formats the browser cannot display open as a text preview with a page image (where available) and a download link.

Office documents, including PowerPoint, Word, Excel, and OpenDocument files, can have a visual PDF preview when LibreOffice is available. DOGGS calls [LibreOffice's headless PDF conversion](https://help.libreoffice.org/latest/en-GB/text/shared/guide/start_parameters.html), using a temporary copy and private profile. The original stays unchanged. One conversion runs at a time, with a bounded queue and a 90-second timeout; completed PDFs are cached in `cache/previews/` (override with `PREVIEW_DIR`). Thumbnails use embedded cover images or an already converted PDF, so browsing a folder does not launch conversions for every card. Previews are static; fonts and complex Office layouts may differ from Microsoft Office. Text preview remains available if conversion fails.

Install the optional renderer on Ubuntu/Debian with `sudo apt-get install --no-install-recommends libreoffice-impress libreoffice-writer libreoffice-calc`, then restart DOGGS. A renderer on `PATH`, an executable set through `LIBREOFFICE_BIN`, or a local `.office/soffice` wrapper is detected at startup. Text extraction itself still requires no LibreOffice.

Unsupported file types remain untouched in the incoming folder and are listed in the pipeline panel.

The **Categories** Settings tab manages the allowed high-level categories. Claude chooses the category from the list in `config/tags.json`; the built-in fast classifier (keywords plus Naive Bayes trained on your manual choices) only fills in when Claude has not run or failed. Categories you set by hand are never overwritten by re-scans.

When local AI is enabled during installation, `install.sh` installs Ollama automatically when it is missing and pulls the selected model (default: `qwen2.5:1.5b`).

Install Ollama from [ollama.com](https://ollama.com/download), then pull the model:

```bash
ollama pull qwen2.5:1.5b
```

To disable local-model calls altogether:

```dotenv
AI_MODE=heuristic
```

## Web UI and pipeline

- The top bar holds free-text search; the collapsible left sidebar filters by year, category, type, tags, and duplicate state (`Ctrl+B` toggles it; on small screens it opens as a drawer).
- `Ctrl+Y` focuses year filters and `Ctrl+W` focuses category filters. Within year, category, and type filters, arrow keys move focus, `Home`/`End` jump to the first/last option, and `Enter` or `Space` toggles the focused filter.
- Documents load in batches of 60 as you scroll, with a **Load more documents** button as an alternative. Counts cover all matching documents; duplicate copies are grouped before paging. Arrow-key navigation loads the next batch when needed.
- Without a selection, documents appear as a full-width thumbnail grid grouped by year. Opening a document switches to a compact list next to the preview (`Ctrl+E` toggles the preview, `Esc` closes it, arrow keys move between documents, `Enter` opens the focused one).
- Thumbnails of the first PDF page or image are rendered on demand and cached in `cache/thumbs/` (override with `THUMB_DIR`).
- Cards show a readable title, category, date, short summary, and up to three tags, with custom tags first.
- The fixed menu button beside sidebar and quick tags provides favorite and rename actions without moving the tag list on hover. Quick tags also offer **Remove from this document** (if assigned) and **Remove from quick tags**; removing a shortcut keeps document tags intact. Renames carry through to Favorites and Latest.
- **Details → Display title** gives the document your own name independently of the filename and embedded PDF title. Custom titles survive re-extraction and are searchable. Clear the field to restore an automatic title from PDF metadata, the summary, or a readable filename.
- The detail view also edits filename, year, summary, and custom tags. Changing the display title alone leaves the file on disk unchanged.
- **Settings → Appearance** chooses automatic (follows the system), light, or dark appearance.
- Duplicate cards open a grid of all copies with per-copy removal.
- The footer reports Ollama/model state, OCR readiness, queued inbox files, and processing errors.
- **Re-Scan all** runs first-page OCR and metadata classification for every indexed document.
- `/?demo=true` shows fake documents and a shared fake PDF for screenshots.

Browsing reads a short-lived in-memory CSV snapshot, invalidated on DOGGS writes or a change to the file's identity, size, or timestamps. The snapshot expires after five seconds to handle external edits on filesystems with coarse timestamps. Edit transactions always read from disk. `/api/index` returns document metadata without `ocr_text`; the UI loads OCR text from `/api/file/<id>/details` for the selected document. Free-text search still includes OCR text.

`/api/index` accepts `limit` (1–200, default 60), `offset` (default 0), and an optional `revision` from the previous response to reject paging through a changing archive with HTTP 409. Its `pagination` object contains the total, year counts, and `next_offset` (null on the last page). ETags allow unchanged background checks to return HTTP 304 without a list payload. Background polling pauses in hidden tabs and avoids refreshing the list while typing; superseded list and document-detail requests are cancelled.

Run the browsing, filter, and CSV edit regression checks with temporary storage:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Troubleshooting

### PDFs remain in the inbox

Open **Pipeline** and choose **Re-Scan all** only to refresh existing archive metadata. Incoming PDFs are scanned automatically; failed files move to `errors/` and duplicate hashes move to `duplicates/`.

### `OCR deu: missing`

Re-run `./install.sh` and keep `deu` selected. macOS installs `tesseract-lang`; Ubuntu/Debian installs `tesseract-ocr-deu`. Restart DOGGS afterwards.

### Ollama or the model is unavailable

Processing continues with heuristics. Start Ollama and run `ollama pull qwen2.5:1.5b` to enable AI metadata later.

### System service cannot start

```bash
sudo journalctl -u doggs -n 100 --no-pager
```

Confirm paths in `/opt/doggs/.env` exist and the `doggs` account can read/write them, especially NAS mounts.

## Data and privacy

All processing occurs locally. When enabled, the only AI request goes to the configured local Ollama URL. DOGGS provides no authentication, so do not expose its built-in server directly to the public internet. Bind to `127.0.0.1`, restrict access to a trusted LAN/VPN, or use an authenticated reverse proxy.

Runtime content is excluded from Git:

```text
incoming/  archive/  data/  duplicates/  errors/  .env  .venv/
```

## Claude classification (optional)

### Claude classification, night window and budget

Every document is classified by Claude (Haiku) through the Claude CLI (`llm_claude.py`) against the controlled vocabulary in `config/tags.json` (categories, tags, aliases). The model is `CLAUDE_MODEL` (default `claude-haiku-4-5`; the newest Haiku, `claude-haiku-5-5`, can be set in `.env`). There is no catch-all category: if the model returns nothing from the list, the document gets the flagged category `unclassified` (shown in the category filter as "unclassified (needs review)") instead of a guess. Place names, addresses and recipient names are never valid tags. Only the top of a document is sent: the upper half of PDF page 1, the top half of the first page of a Word file (header and text up to the first page break), the first slide of a PowerPoint file, and the first two rows plus the header row of a spreadsheet or CSV (`extract_top.py`). Other formats use the extracted text.

### Re-classify a subset ("Neu klassifizieren")

The button in the top bar opens a dialog: set a year (free field, e.g. `2025, 2026`, or the 2025/2026 shortcuts), tick **Alle auswählen** or single documents, and see the count and an upper-bound cost estimate (`CLAUDE_PRICE_IN_PER_MTOK` / `CLAUDE_PRICE_OUT_PER_MTOK`, USD per million tokens, default 1 / 5). Pressing the button once asks for confirmation; the second press starts the run. The search, category, type and tag filters of the list apply too. Results are written by the normal pipeline step; files are never deleted (the archive filename is regenerated from date and slug as in a normal run), manual categories are kept, and a document whose Claude call fails keeps its old metadata and is reported in the dialog. Routes: `GET /api/reclassify/candidates`, `POST /api/reclassify/estimate`, `POST /api/reclassify` (needs `confirm: true` and `expected_count`), `POST /api/reclassify/stop`; progress is `reclassify` in `GET /api/status`.

### Local read-only index MCP (`mcp_index.py`)

Separate from the HTTP MCP endpoint above (which needs the service and `EXTERNAL_API_TOKEN`), `mcp_index.py` is a stdio server that only reads `index.csv` (paths from `CSV_PATH`/`DATA_DIR` and `ARCHIVE_DIR` in the environment or `.env`). Tools: `search_index` (words in summary, filename, tags, category; filters `year` (comma list), `category`, `tag`, `limit`), `get_document_meta` (path, filename, date, category, tags, summary by id) and `list_index_catalog`. It cannot delete, rename or classify. Register it with Claude Code:

```bash
claude mcp add doggs-index -- /mnt/data/projects/doggs/.venv/bin/python /mnt/data/projects/doggs/mcp_index.py
```

### OCR, caching and when Claude runs

- OCR results are always stored in the index (`ocr_text`). Pages of a cached OCR text are separated by a form feed.
- `OCR_AUTO=1` (default): OCR runs automatically for new incoming scans. `OCR_AUTO=0` (also a Settings toggle): OCR runs only when you start it (**OCR ausführen**, **OCR alle Seiten**, **Alle Dokumente neu einlesen (ohne Claude)**). The search index never starts OCR; it reads the cache.
- "Dieses Dokument neu klassifizieren" (formerly Re-extract) and Neu klassifizieren use the cached text and do not start OCR, except when a document has no text at all: then OCR runs once on page 1, the result is saved, and the response says so.
- Claude input is the top half of page 1 from the text layer, otherwise the cached OCR text (`extract_top.py` for Office and table formats).
- **Automatic** calls only run between `CLAUDE_NIGHT_START` and `CLAUDE_NIGHT_END` (Europe/Berlin, default 01:00 to 06:00) and only while the local daily budget `CLAUDE_DAILY_BUDGET_EUR` (default 1.00) is not used up. Documents arriving at other times are archived with heuristic names and marked `pending_llm`; the next window classifies them from the cached text. Other `llm_status` values: `no_text` (no text; run OCR, after which it becomes `pending_llm`) and `llm_failed` (Claude failed; not retried automatically).
- **Manual** actions (Dieses Dokument neu klassifizieren, Neu klassifizieren) run at any time after a confirmation that shows the remaining budget; they are not blocked by the window or the budget, but they are counted in it.
- The budget is a **local estimate**: the Claude CLI does not expose the remaining quota or the real cost. DOGGS sums token counts (from the CLI report, otherwise the text length) times `CLAUDE_PRICE_IN_PER_MTOK` / `CLAUDE_PRICE_OUT_PER_MTOK` and `CLAUDE_USD_TO_EUR` in `cache/claude_budget.json` (date, call count, estimated cost). It limits what DOGGS starts; it does not read or protect your actual account.

### Claude token usage log

Every Claude CLI call is appended to `cache/claude_usage.jsonl` (override with `CLAUDE_USAGE_PATH`), one JSON object per line. Local LLM calls are not logged. The file holds only ids, file names, counts and numbers, never document text or prompts. It is **append-only**: DOGGS never rotates or deletes it. At a few hundred bytes per call it stays small; archive it yourself when you like (stop or ignore it, move the file away, DOGGS starts a new one).

`"type":"call"` lines, one per CLI call:

| Field | Meaning |
| --- | --- |
| `ts` | ISO timestamp with timezone (Europe/Berlin) |
| `doc_id`, `file` | Document id (first 16 hex characters of the SHA-256) and file name |
| `trigger` | `auto` (scan of new files), `queue` (night queue), `manual_reextract`, `manual_reclassify` |
| `run_id` | Short id (8 characters), created once per scan or per manual action; a scan and the queue it starts share one id |
| `model` | `CLAUDE_MODEL` used |
| `input_tokens`, `output_tokens`, `cache_tokens` | As reported by the CLI; `input_tokens` excludes cache tokens; `cache_tokens` is cache creation plus cache read, null when not reported |
| `cost_usd`, `cost_eur` | Estimate from the token counts and `CLAUDE_PRICE_IN_PER_MTOK`, `CLAUDE_PRICE_OUT_PER_MTOK`, `CLAUDE_USD_TO_EUR` (cache tokens priced like input); not the real bill |
| `ok`, `error` | Success flag; on failure a short code: `timeout`, `cli_start`, `cli_exit`, `not_json`, `cli_error` |
| `usage_missing` | 1 when the CLI reported no token usage (token and cost fields are then null, nothing is invented); failed calls count here too |

`"type":"run_summary"` lines are written when a scan or manual action that made at least one call finishes: `run_id`, `trigger`, `documents`, `calls`, total `input_tokens`, `output_tokens`, `cache_tokens`, `cost_usd`, `cost_eur`, `failures`, `usage_missing`. Totals sum the non-null values only.

Read it with `GET /api/claude/usage` (read-only): query `day` (`YYYY-MM-DD`, default today in Europe/Berlin) and optional `run_id` (without `day`, the run is reported across all days). The answer has `totals`, `by_trigger`, `by_run`, `by_document` (top 50 by cost) and the last 50 calls (`recent_calls`, newest first). Quick look from a shell: `jq -s 'map(select(.type=="call")) | group_by(.ts[:10]) | map({day: .[0].ts[:10], calls: length, eur: (map(.cost_eur // 0) | add)})' cache/claude_usage.jsonl`.
