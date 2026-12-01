# MCP Apps browser harness

`harness.mjs` plays the host side of the MCP Apps bridge. It loads each page in
a sandboxed `srcdoc` iframe (`allow-scripts` only) under the spec's restrictive
default CSP. Then it sends canned tool inputs and results, answers the page's
`tools/call` requests, and checks what the page does. It covers the review
panel's write path: re-plan, then apply, then undo; refuse when the plan
changed; send no call when the person declines.

It needs Node and `playwright-core` with a Chromium headless shell, so it is
not part of `pytest` or CI. Run it after changing anything in
`rm_mcp/apps/static/`:

```bash
uv run python tests/apps/export_pages.py /tmp/rm-apps
PW_CORE=/path/to/node_modules/playwright-core \
CHROMIUM_PATH=/path/to/chrome-linux/headless_shell \
node tests/apps/harness.mjs /tmp/rm-apps   # SHOTS=/dir also saves screenshots
```

It prints PASS or FAIL per check and exits non-zero on any failure.
