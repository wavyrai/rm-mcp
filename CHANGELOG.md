# Changelog

## Unreleased

- Notebook ink is no longer cut off: a notebook page is now the union of the device frame and the ink's bounding box, so ink above the page, off one side or on a landscape page shows in `remarkable_view`, the page resources and `remarkable_strokes`. A page renders in the landscape frame when `.content` says `"orientation": "landscape"` or, as a heuristic, when its ink reaches past a side edge of the portrait page (a Paper Pro Move can write `"portrait"` for landscape notebooks).

## 2.1.2

- The panels keep their own theme in Claude Desktop. Desktop sends its own colours and fonts, and the bridge applied them over the theme, so every panel came out in Desktop's beige. Now only light and dark mode follow the host.

## 2.1.1

- Panel pages now have versioned addresses, `ui://rm-mcp/<page>.<hash>.html`, where the hash comes from the page's content. Claude Desktop caches a panel page by its address and never asked for the new one, so updated panels kept their old look. Each new version of a page now gets a new address.

## 2.1.0

- MCP Apps panels (`io.modelcontextprotocol/ui`): `remarkable_view` opens a page viewer, `remarkable_organize` a review panel with Apply and Undo, `remarkable_strokes` an ink viewer, and `remarkable_list` and `remarkable_find` a library browser. Each panel is one self-contained `ui://` page that calls the same tools the model does. Apply re-runs the dry run and refuses if the plan changed. Clients without Apps support get the same results as before. See docs/apps.md.
- `remarkable_view` also returns `structuredContent` (`id`, `name`, `path`, `page_count`, `shown`, `left_out`, `size`); the text and images are unchanged.
- New read tool `remarkable_strokes(id, page, max_elements=90, max_bytes=450000)`: a page's pen ink as one SVG document for canvas and whiteboard tools. Strokes are grouped by colour, width and pen into one `<path>` each, highlighters first with their real width and opacity, and simplified (distance pass, then Ramer-Douglas-Peucker) until the SVG fits `max_bytes`. Notebook pages come back in tablet units, pages over a PDF/EPUB in the source page's PDF points, mapped the way the renderer draws them.
- `remarkable_send` accepts PNG and JPEG images (file or URL): each becomes a one-page PDF with the image's aspect ratio, fitted to the tablet's page, the image embedded at full resolution. The local index remembers the image's size, so `remarkable_strokes` also returns `image_svg`: the ink drawn on that page in the image's pixels. WebP is refused with a hint to convert it.
- Plugin skills `sketch-to-canvas` and `board-to-remarkable` for moving drawings between the tablet and a canvas tool that accepts SVG.

## 2.0.1

- Accounts with schema 3 indexes load again (#21, #23). A schema 3 index is addressed by the SHA-256 of its entry hashes, ordered by entry id, not of its bytes; 2.0.0 rejected every such blob with "failed its hash check", which lost the whole library when the root was schema 3 and dropped each document whose own index was. The blob store caches these indexes too.
- `rm-mcp doctor` now downloads the root index and reports "Library index readable" or the reason it is not, instead of passing on a valid token alone.
- Removed the daily canary workflow (`canary.yml`, `scripts/canary.py`).

## 2.0.0

A rebuild of rm-mcp: ten id-addressed tools, writes that never delete, a token that setup can actually replace, and installs for Claude Code and Claude Desktop.

### Tools

- Ten tools: `remarkable_find`, `remarkable_list`, `remarkable_read`, `remarkable_view`, `remarkable_annotations`, `remarkable_save_transcript`, `remarkable_status`, `remarkable_send`, `remarkable_organize` and `remarkable_undo`. Every document is addressed by a stable id; paths and names still work. Every tool except `remarkable_view` returns structured output with an `outputSchema`.
- Page numbers are tablet pages: a page inserted into a PDF counts.
- Handwriting: Claude views the page and saves a transcript with `remarkable_save_transcript`. The transcript is tied to the page's content hash and becomes searchable. MCP sampling OCR is gone (clients don't support it); transcripts it produced are still read.
- `remarkable_send` puts a PDF, EPUB, URL or Markdown (typeset to a tablet-sized PDF) on the tablet.
- `remarkable_organize` renames, moves and creates folders as one batch, as a dry run by default, and returns an undo token when applied. `remarkable_undo` reverts a batch if nothing it touched changed since.
- Resource templates `remarkable://doc/{id}` and `remarkable://doc/{id}/page/{n}.png`, and three prompts (`transcribe_notebook`, `weekly_review`, `find_topic`).

### Safety

- Nothing deletes: no HTTP DELETE, no dropped root entry, no `deleted` flag. A test scans for it.
- `REMARKABLE_READ_ONLY=1` refuses every write; `REMARKABLE_WRITE_ROOT` (default `REMARKABLE_ROOT_PATH`) bounds every write path. One violation refuses the whole batch before any upload.
- Every write is one root commit based on the generation it read, behind a root guard that refuses any change outside the batch.
- An organize batch is refused, with nothing uploaded, when its undo log can't be recorded.
- Renames and moves keep each document's modified time.

### Setup and auth

- rm-mcp keeps its token in its own file: `~/.config/rm-mcp/token.json` (Linux), `~/Library/Application Support/rm-mcp/token.json` (macOS), `%APPDATA%\rm-mcp\token.json` (Windows), mode 0600. It reads that file first, then `REMARKABLE_TOKEN`, then `~/.rmapi` (read only; rm-mcp no longer writes rmapi's file). Re-running setup now replaces the token in use, also in a running server (#6).
- `rm-mcp setup` registers with the real OS name, saves the token, and offers to add rm-mcp to Claude Code (`claude mcp add -s user`, no token in the command) and Claude Desktop (edited only when its JSON parses, written atomically, `.bak` kept, full path to `uvx`). Commands are shown with the right quoting for each OS (#1).
- `rm-mcp doctor` checks the token, the connection, `uvx` and client configs and prints fixes. `rm-mcp logout` removes rm-mcp's token file.
- The renewed user token is saved and reused for its lifetime, so a restart doesn't need a renewal.
- `setup.sh` only installs uv if needed and runs `uvx rm-mcp@latest setup`.

### Distribution

- Claude Code plugin with three skills (transcribe a notebook to Markdown, send to reMarkable, weekly review): `/plugin marketplace add wavyrai/rm-mcp`, then `/plugin install remarkable@rm-mcp`.
- Claude Desktop bundle (`.mcpb`), attached to each release. It takes a one-time code in its settings and redeems it on first start.

### Under the hood

- MCP Python SDK 2.x.
- Incremental sync: only new or changed documents are fetched; page counts come from `.content` without a download.
- Content-addressed download cache (`~/.cache/rm-mcp/blobs`, sha256-verified, size-capped).
- Pages render with rmscene and PyMuPDF; Cairo and other system libraries are no longer needed.
- Dependencies dropped: `ebooklib`, `beautifulsoup4`, `rmc`, `cairosvg`; `Pillow` is now test-only.
- CI runs on Linux, macOS and Windows with Python 3.10 to 3.13, and a daily read-only canary probes the real cloud.

### Thanks

To JasonC-AerisMapping for tracking down the `rm-filename` header change (#7) and the Cairo failure on Windows (#8), to tuzumkuru for diagnosing the SDK 2.0 import error (#9), and to everyone who reported setup problems (#1, #6).

### Migrating from 0.7

1. Run `uvx rm-mcp@latest setup` once. It saves a token in rm-mcp's own file and can rewrite your Claude Code and Claude Desktop entries.
2. Remove these from your client configs:
   - `REMARKABLE_TOKEN`: no longer needed, and ignored while the token file exists.
   - `REMARKABLE_OCR_BACKEND`: removed; handwriting is read by Claude through `remarkable_view` and saved with `remarkable_save_transcript`.
   - `REMARKABLE_PAGE_SIZE`: removed; `remarkable_read` takes `pages` (such as `"1-5"` or `"all"`) and `REMARKABLE_MAX_OUTPUT_CHARS` caps the text per call.
3. Update prompts or scripts that use the old tool names. They still answer in 2.0 as deprecated aliases and will be removed in the next release:

   | 0.7 tool | 2.0 tool |
   |----------|----------|
   | `remarkable_search` | `remarkable_find(query)` |
   | `remarkable_recent` | `remarkable_find()` |
   | `remarkable_browse` | `remarkable_list(folder)` |
   | `remarkable_image` | `remarkable_view(id, pages)` |
   | `remarkable_rename` | `remarkable_organize` with `op: rename` |
   | `remarkable_move` | `remarkable_organize` with `op: move` |
   | `remarkable_create_folder` | `remarkable_organize` with `op: create_folder` |

   `remarkable_read`'s old `document`, `page`, `grep` and `content_type` parameters also still work for one release; use `id` and `pages`.
4. `rm-mcp --setup` and `rm-mcp --register CODE` still work. `--register` now saves the token to the file and prints nothing secret; `--register CODE --quiet` no longer prints the token.
