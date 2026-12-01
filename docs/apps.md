# Panels (MCP Apps)

In a client that supports [MCP Apps](https://github.com/modelcontextprotocol/ext-apps)
(the `io.modelcontextprotocol/ui` extension), five tools also open a panel next
to the chat. Other clients ignore the panel and get the same results as before.
There is nothing to switch on.

| Panel | Opens with | What you can do in it |
|-------|------------|-----------------------|
| Page viewer (`ui://rm-mcp/viewer.<hash>.html`) | `remarkable_view` | Flip pages (buttons, arrow keys, page number), switch between the page image and its text, expand |
| Organize review (`ui://rm-mcp/review.<hash>.html`) | `remarkable_organize` | See every change, before and after; **Apply** it, **Don't apply** it, or **Undo** it |
| Ink viewer (`ui://rm-mcp/ink.<hash>.html`) | `remarkable_strokes` | The page's ink as vector paths; switch pens and colours off; ask Claude to put it on a canvas |
| Library browser (`ui://rm-mcp/library.<hash>.html`) | `remarkable_list`, `remarkable_find` | Browse folders, search, preview a document's first page, ask Claude to read it |

## How a panel works

- Each panel is one HTML page that the server serves as a `ui://` resource. The
  host shows it in a sandboxed iframe.
- A page's address carries the first 12 hex digits of its content's SHA-256
  (`ui://rm-mcp/viewer.3f9a1c0b7d2e.html`). Hosts cache a page by its address:
  Claude Desktop reuses its saved copy and never reads the resource again. So
  an updated page has to get a new address, and gets one only when it changes.
- The panel gets the tool's result and calls the same tools the model calls:
  `remarkable_view`, `remarkable_read`, `remarkable_list`, `remarkable_find`,
  `remarkable_strokes`, `remarkable_organize` and `remarkable_undo`. The model
  and the person go through one code path, so read-only mode, the write root,
  the root guard and never-delete apply to the panels unchanged.
- The panels keep their own theme ("crisp paper"). A host may send its own
  palette and fonts (Claude Desktop always does), and those would replace the
  whole look, so the bridge does not apply them. Only light and dark mode
  follow the host.
- A panel loads nothing from the network. Page images and ink arrive inside tool
  results, so the spec's restrictive default CSP is enough.
- `remarkable_view` returns its images for the model as before. It also adds
  `structuredContent` with the page facts the viewer needs: `id`, `name`,
  `path`, `page_count`, `shown`, `left_out` and `size`.

## Applying a plan from the review panel

**Apply** commits the plan Claude proposed, with the same `changes`. First it
runs the dry run again: if the plan is no longer the one on screen (because the
library changed), it shows the new plan and does not apply anything. After an
apply, the panel offers **Undo** with the batch's undo token. It also tells the
model what happened, through `ui/update-model-context`, where the host supports
it. Hosts may ask for confirmation before a panel calls a tool that writes.

## Testing

`tests/test_apps.py` checks the wiring and that each page is self-contained.
`tests/apps/harness.mjs` drives the pages in headless Chromium against a fake
host (see `tests/apps/README.md`).
