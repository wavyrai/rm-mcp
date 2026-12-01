// Fake MCP Apps host: loads each rm-mcp page in a sandboxed srcdoc iframe under
// the spec's restrictive default CSP, plays the host side of the bridge, and
// checks what the page does. Usage: node run.mjs <dir with pages.json, pngs.json>
import { createRequire } from "node:module";
import fs from "node:fs";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW_CORE);
const dir = process.argv[2];
const pages = JSON.parse(fs.readFileSync(path.join(dir, "pages.json"), "utf8"));
const pngs = JSON.parse(fs.readFileSync(path.join(dir, "pngs.json"), "utf8"));
const CSP = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' data:; connect-src 'none';";

let failures = 0;
let shot = 0;
const check = (ok, label) => { console.log(`${ok ? "PASS" : "FAIL"}  ${label}`); if (!ok) failures++; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const HOST = `<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${CSP}"></head>
<body style="margin:0"><iframe id="app" sandbox="allow-scripts" style="width:720px;height:900px;border:0"></iframe>
<script>
  window.log = [];
  const frame = document.getElementById("app");
  function send(msg) { frame.contentWindow.postMessage(Object.assign({ jsonrpc: "2.0" }, msg), "*"); }
  window.sendToApp = send;
  window.addEventListener("message", async (e) => {
    if (e.source !== frame.contentWindow) return;
    const m = e.data; window.log.push(m);
    if (m.method === "ui/initialize") {
      send({ id: m.id, result: { protocolVersion: "2026-01-26", hostInfo: { name: "fake" }, hostCapabilities: {},
        hostContext: { theme: "light", displayMode: "inline", availableDisplayModes: ["inline", "fullscreen"],
          // A host palette like Claude Desktop's: the panels must not take it.
          styles: { variables: { "--color-background-primary": "rgb(240, 238, 230)", "--color-text-primary": "rgb(61, 57, 41)", "--font-sans": "Georgia, serif" } } } } });
    } else if (m.method === "tools/call") {
      const result = await window.answerTool(m.params.name, m.params.arguments);
      send({ id: m.id, result });
    } else if (m.method === "ui/message" || m.method === "ui/update-model-context") {
      send({ id: m.id, result: {} });
    } else if (m.method === "ui/request-display-mode") {
      send({ id: m.id, result: { mode: m.params.mode } });
    }
  });
  document.addEventListener("securitypolicyviolation", (e) => window.log.push({ csp: e.violatedDirective + " " + e.blockedURI }));
</script></body></html>`;

async function open(browser, stem, answer) {
  const ctx = await browser.newContext();
  const page = await ctx.newPage();
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  const calls = [];
  await page.exposeFunction("answerTool", async (name, args) => { calls.push({ name, args }); return answer(name, args, calls); });
  await page.setContent(HOST);
  await page.evaluate((html) => { document.getElementById("app").srcdoc = html; }, pages[stem]);
  const app = page.frameLocator("#app");
  // Wait for the handshake to finish.
  for (let i = 0; i < 50; i++) {
    const done = await page.evaluate(() => window.log.some((m) => m.method === "ui/notifications/initialized"));
    if (done) break;
    await sleep(100);
  }
  const send = (msg) => page.evaluate((m) => window.sendToApp(m), msg);
  const log = () => page.evaluate(() => window.log);
  return { ctx, page, app, calls, errors, send, log };
}

const img = (i) => ({ type: "image", mimeType: "image/png", data: pngs[i] });
const viewResult = (shown, n = 3) => ({
  content: [{ type: "text", text: "view text" }, ...shown.map((p) => img(p - 1))],
  structuredContent: { id: "doc-1", name: "Sketchbook", path: "/Sketchbook", page_count: n, shown, left_out: [], size: "normal" },
});

async function commonChecks(h, stem) {
  const log = await h.log();
  check(log.some((m) => m.method === "ui/initialize" && m.params.protocolVersion === "2026-01-26"), `${stem}: initialize with protocol 2026-01-26`);
  check(log.some((m) => m.method === "ui/notifications/size-changed" && m.params.height > 0), `${stem}: reports its size`);
  check(!log.some((m) => m.csp), `${stem}: no CSP violations ${JSON.stringify(log.filter((m) => m.csp))}`);
  check(h.errors.length === 0, `${stem}: no console errors ${JSON.stringify(h.errors)}`);
  const look = () => h.app.locator("body").evaluate((b) => { const s = getComputedStyle(b); return [s.backgroundColor, s.color, s.fontFamily]; });
  const [bg, fg, font] = await look();
  check(bg === "rgb(245, 245, 246)" && fg === "rgb(15, 15, 17)" && !font.includes("Georgia"), `${stem}: keeps its own colours and font under a host palette (${bg}, ${fg})`);
  await h.send({ method: "ui/notifications/host-context-changed", params: { theme: "dark" } });
  await sleep(100);
  const [darkBg] = await look();
  check(darkBg === "rgb(17, 17, 19)", `${stem}: follows the host into dark mode (${darkBg})`);
}

async function viewer(browser) {
  const h = await open(browser, "viewer", (name, args) => {
    if (name === "remarkable_view") return viewResult([parseInt(args.pages, 10)]);
    if (name === "remarkable_read") return { content: [], structuredContent: { id: "doc-1", pages: [{ page: 2, text: "Typed words on page two", handwriting: true, transcript: null }] } };
  });
  await h.send({ method: "ui/notifications/tool-input", params: { arguments: { id: "doc-1", pages: "1" } } });
  await h.send({ method: "ui/notifications/tool-result", params: viewResult([1]) });
  await sleep(200);
  check(await h.app.locator("#title").textContent() === "Sketchbook", "viewer: shows the document name");
  check((await h.app.locator("#body img").getAttribute("src")).startsWith("data:image/png;base64,"), "viewer: shows page 1 as a data: image");
  check(await h.app.locator("#prev").isDisabled(), "viewer: previous is disabled on page 1");
  await h.app.locator("#next").click();
  await sleep(300);
  check(JSON.stringify(h.calls[0]) === JSON.stringify({ name: "remarkable_view", args: { id: "doc-1", pages: "2", size: "normal" } }), `viewer: next calls view for page 2 ${JSON.stringify(h.calls[0])}`);
  check(await h.app.locator("#page").inputValue() === "2", "viewer: page input follows");
  await h.app.locator("#mode-text").click();
  await sleep(300);
  check(h.calls[1] && h.calls[1].name === "remarkable_read" && h.calls[1].args.pages === "2", "viewer: Text reads page 2");
  const text = await h.app.locator("#body").textContent();
  check(text.includes("Typed words on page two") && text.includes("no saved transcript"), "viewer: shows text and the handwriting note");
  await h.app.locator("#prev").click();
  await sleep(300);
  check(h.calls.length === 3 && h.calls[2].name === "remarkable_read" && h.calls[2].args.pages === "1", "viewer: text mode reads page 1 on previous");
  await h.app.locator("#mode-page").click();
  await sleep(200);
  check(h.calls.length === 3, "viewer: page 1 image comes from its cache, no new call");
  // HTML in tool text must stay text.
  await h.send({ method: "ui/notifications/tool-result", params: { isError: true, content: [{ type: "text", text: "<img src=x onerror=alert(1)>Boom" }] } });
  await sleep(200);
  check((await h.app.locator("#body .error").textContent()).includes("<img src=x"), "viewer: error text is shown as text, not HTML");
  await commonChecks(h, "viewer");
  if (process.env.SHOTS) await h.page.locator("#app").screenshot({ path: `${process.env.SHOTS}/${String(++shot).padStart(2, "0")}.png` });
  await h.ctx.close();
}

const plan = (applied, token) => ({
  dry_run: !applied, applied, undo_token: token || null, previous_root: applied ? "abc" : null, hint: "",
  changes: [
    { op: "rename", id: "d1", kind: "document", before: "/Work/untitled (3)", after: "/Work/Retro notes" },
    { op: "move", id: "d2", kind: "document", before: "/Inbox/scan-0042.pdf", after: "/Work/Archive/scan-0042.pdf" },
  ],
});
const changes = [{ op: "rename", item: "d1", name: "Retro notes" }, { op: "move", item: "d2", to: "/Work/Archive" }];

async function review(browser, drift) {
  const label = drift ? "review (library changed)" : "review";
  const h = await open(browser, "review", (name, args, calls) => {
    if (name === "remarkable_organize" && args.dry_run) {
      const p = plan(false);
      if (drift) p.changes[1].after = "/Elsewhere/scan-0042.pdf";
      return { content: [], structuredContent: p };
    }
    if (name === "remarkable_organize") return { content: [], structuredContent: plan(true, "tok-1") };
    if (name === "remarkable_undo") return { content: [], structuredContent: { token: args.token, reverted: [], left_in_place: [], previous_root: "x", root: "y", hint: "" } };
  });
  await h.send({ method: "ui/notifications/tool-input", params: { arguments: { changes } } });
  await h.send({ method: "ui/notifications/tool-result", params: { content: [], structuredContent: plan(false) } });
  await sleep(200);
  check(await h.app.locator("#apply").textContent() === "Apply 2 changes", `${label}: Apply names the count`);
  check(await h.app.locator("tbody tr").count() === 2, `${label}: shows both changes`);
  await h.app.locator("#apply").click();
  await sleep(400);
  if (drift) {
    check(h.calls.length === 1 && h.calls[0].args.dry_run === true, `${label}: re-plans, then does not apply ${JSON.stringify(h.calls)}`);
    check((await h.app.locator("#status").textContent()).includes("library changed"), `${label}: says the plan changed`);
    check(!(await h.app.locator("#apply").isHidden()), `${label}: Apply stays available for the new plan`);
    check((await h.app.locator("tbody").textContent()).includes("/Elsewhere/"), `${label}: shows the new plan`);
  } else {
    check(h.calls.length === 2 && h.calls[0].args.dry_run === true && h.calls[1].args.dry_run === false, `${label}: dry run, then apply ${JSON.stringify(h.calls.map((c) => c.args.dry_run))}`);
    check(JSON.stringify(h.calls[1].args.changes) === JSON.stringify(changes), `${label}: applies exactly the changes Claude proposed`);
    check(await h.app.locator("#badge").textContent() === "applied", `${label}: badge says applied`);
    check(await h.app.locator("#apply").isHidden(), `${label}: Apply is gone after applying`);
    const log = await h.log();
    check(log.some((m) => m.method === "ui/update-model-context" && m.params.content[0].text.includes("tok-1")), `${label}: tells the model, with the undo token`);
    await h.app.locator("#undo").click();
    await sleep(300);
    check(h.calls[2] && h.calls[2].name === "remarkable_undo" && h.calls[2].args.token === "tok-1", `${label}: Undo calls remarkable_undo with the token`);
    check(await h.app.locator("#badge").textContent() === "undone", `${label}: badge says undone`);
  }
  await commonChecks(h, label);
  if (process.env.SHOTS) await h.page.locator("#app").screenshot({ path: `${process.env.SHOTS}/${String(++shot).padStart(2, "0")}.png` });
  await h.ctx.close();
}

async function reviewDecline(browser) {
  const h = await open(browser, "review", () => { throw new Error("no call expected"); });
  await h.send({ method: "ui/notifications/tool-input", params: { arguments: { changes } } });
  await h.send({ method: "ui/notifications/tool-result", params: { content: [], structuredContent: plan(false) } });
  await sleep(200);
  await h.app.locator("#cancel").click();
  await sleep(200);
  check(h.calls.length === 0 && await h.app.locator("#apply").isHidden(), "review (declined): no tool call, Apply gone");
  if (process.env.SHOTS) await h.page.locator("#app").screenshot({ path: `${process.env.SHOTS}/${String(++shot).padStart(2, "0")}.png` });
  await h.ctx.close();
}

const SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 200"><path data-tool="highlighter" stroke="#f3c54a" stroke-width="20" stroke-opacity="0.35" fill="none" d="M10 150 L290 150"/><path data-tool="fineliner" stroke="#000000" stroke-width="2" fill="none" d="M10 20 L150 120 L290 20"/></svg>';
const inkResult = (page) => ({ content: [], structuredContent: {
  id: "doc-1", name: "Sketchbook", path: "/Sketchbook", type: "notebook", page_count: 3, page, svg: SVG, viewbox: [0, 0, 300, 200],
  groups: [{ stroke: "#f3c54a", width: 20, opacity: 0.35, tool: "highlighter", subpaths: 1, points: 2 },
           { stroke: "#000000", width: 2, opacity: 1, tool: "fineliner", subpaths: 1, points: 3 }],
  strokes: 2, points_before: 5, points_after: 5, tolerance: 0, svg_bytes: SVG.length, coordinate_space: "tablet" } });

async function ink(browser) {
  const h = await open(browser, "ink", (name, args) => inkResult(args.page));
  await h.send({ method: "ui/notifications/tool-result", params: inkResult(1) });
  await sleep(200);
  const decode = async () => {
    const src = await h.app.locator("#body img").getAttribute("src");
    return Buffer.from(src.split(",")[1], "base64").toString("utf8");
  };
  check((await decode()).split("<path").length - 1 === 2, "ink: draws both groups");
  await h.app.locator("#tools button", { hasText: "highlighter" }).click();
  await sleep(150);
  const svg = await decode();
  check(svg.split("<path").length - 1 === 1 && svg.includes("fineliner"), "ink: switching off the highlighter hides it");
  await h.app.locator("#next").click();
  await sleep(300);
  check(h.calls[0] && h.calls[0].name === "remarkable_strokes" && h.calls[0].args.page === 2, "ink: next calls strokes for page 2");
  await h.app.locator("#canvas").click();
  await sleep(200);
  const log = await h.log();
  const msg = log.find((m) => m.method === "ui/message");
  check(msg && msg.params.role === "user" && Array.isArray(msg.params.content) && msg.params.content[0].type === "text" && msg.params.content[0].text.includes("doc-1") && msg.params.content[0].text.includes("switched off"), "ink: canvas button posts a user message naming the doc and the filter");
  await commonChecks(h, "ink");
  if (process.env.SHOTS) await h.page.locator("#app").screenshot({ path: `${process.env.SHOTS}/${String(++shot).padStart(2, "0")}.png` });
  await h.ctx.close();
}

const listResult = (folder) => ({ content: [], structuredContent: {
  folder, total: 2, next_cursor: null, hint: "",
  items: [{ id: "f1", name: "Work", path: "/Work", type: "folder", parent_id: null, depth: 1, item_count: 4 },
          { id: "doc-1", name: "Sketchbook", path: "/Sketchbook", type: "notebook", parent_id: null, depth: 1, page_count: 3, modified: "2026-11-30T10:00:00Z" }] } });

async function library(browser) {
  const h = await open(browser, "library", (name, args) => {
    if (name === "remarkable_list") return listResult({ id: args.folder, path: "/Work" });
    if (name === "remarkable_view") return viewResult([1]);
    if (name === "remarkable_find") return { content: [], structuredContent: { query: args.query, total: 1, hint: "", index_coverage: { indexed: 1, total: 1 },
      results: [{ id: "doc-1", name: "Sketchbook", path: "/Sketchbook", type: "notebook", page_count: 3, matched_on: ["text"], hits: [{ page: 2, snippet: "treehouse plans", source: "text" }] }] } };
  });
  await h.send({ method: "ui/notifications/tool-result", params: listResult({ id: null, path: "/" }) });
  await sleep(200);
  check(await h.app.locator(".row").count() === 2, "library: lists the folder");
  await h.app.locator(".row", { hasText: "Work" }).click();
  await sleep(300);
  check(h.calls[0] && h.calls[0].name === "remarkable_list" && h.calls[0].args.folder === "f1", "library: folder click lists it by id");
  check((await h.app.locator("#crumbs").textContent()).includes("Work"), "library: breadcrumb shows the folder");
  await h.app.locator(".row", { hasText: "Sketchbook" }).click();
  await sleep(300);
  check(h.calls[1] && h.calls[1].name === "remarkable_view" && h.calls[1].args.id === "doc-1", "library: picking a doc previews page 1");
  check(await h.app.locator("#preview img").count() === 1, "library: preview image shown");
  await h.app.locator("#q").fill("treehouse");
  await h.app.locator("#q").press("Enter");
  await sleep(300);
  check(h.calls[2] && h.calls[2].name === "remarkable_find" && h.calls[2].args.query === "treehouse", "library: search calls find");
  check((await h.app.locator("#total").textContent()).includes("1 matches"), "library: shows the match count");
  await h.app.locator(".row", { hasText: "Sketchbook" }).click();
  await sleep(300);
  check((await h.app.locator("#preview").textContent()).includes("treehouse plans"), "library: preview shows the search hit");
  await commonChecks(h, "library");
  if (process.env.SHOTS) await h.page.locator("#app").screenshot({ path: `${process.env.SHOTS}/${String(++shot).padStart(2, "0")}.png` });
  await h.ctx.close();
}

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
try {
  await viewer(browser);
  await review(browser, false);
  await review(browser, true);
  await reviewDecline(browser);
  await ink(browser);
  await library(browser);
} finally {
  await browser.close();
}
console.log(failures ? `${failures} FAILED` : "ALL PASSED");
process.exit(failures ? 1 : 0);
