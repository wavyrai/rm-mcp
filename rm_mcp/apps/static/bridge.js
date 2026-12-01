// rm-mcp MCP Apps bridge: JSON-RPC 2.0 over postMessage with the host
// (io.modelcontextprotocol/ui, spec 2026-01-26). No dependencies, no network.
const rm = (() => {
  const PROTOCOL = "2026-01-26";
  const TIMEOUT_MS = 120000;
  let nextId = 1;
  const pending = new Map();
  const listeners = {};
  let context = {};

  function post(message) {
    window.parent.postMessage({ jsonrpc: "2.0", ...message }, "*");
  }

  function request(method, params) {
    const id = nextId++;
    post({ id, method, params });
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error(`${method} got no answer from the host`));
      }, TIMEOUT_MS);
      pending.set(id, { resolve, reject, timer });
    });
  }

  function notify(method, params) {
    post({ method, params: params || {} });
  }

  function emit(method, params) {
    for (const fn of listeners[method] || []) {
      try {
        fn(params || {});
      } catch (err) {
        console.error(err);
      }
    }
  }

  function applyContext(update) {
    if (!update) return;
    context = { ...context, ...update };
    const root = document.documentElement;
    if (context.theme) root.dataset.theme = context.theme;
    const vars = context.styles && context.styles.variables;
    if (vars) {
      for (const [name, value] of Object.entries(vars)) {
        if (name.startsWith("--") && typeof value === "string") root.style.setProperty(name, value);
      }
    }
    emit("context", context);
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window.parent) return;
    const msg = event.data;
    if (!msg || msg.jsonrpc !== "2.0") return;
    if (msg.id !== undefined && !msg.method) {
      const waiter = pending.get(msg.id);
      if (!waiter) return;
      pending.delete(msg.id);
      clearTimeout(waiter.timer);
      if (msg.error) waiter.reject(new Error(msg.error.message || "The host refused the request"));
      else waiter.resolve(msg.result);
      return;
    }
    if (msg.method && msg.id !== undefined) {
      // A request from the host. Teardown is the only one we serve.
      if (msg.method === "ui/resource-teardown") post({ id: msg.id, result: {} });
      else post({ id: msg.id, error: { code: -32601, message: `Method not found: ${msg.method}` } });
      return;
    }
    if (msg.method === "ui/notifications/host-context-changed") applyContext(msg.params);
    else if (msg.method) emit(msg.method, msg.params);
  });

  function errorText(result) {
    const text = textOf(result);
    return text || "The tool call failed.";
  }

  function textOf(result) {
    return ((result && result.content) || [])
      .filter((block) => block.type === "text")
      .map((block) => block.text)
      .join("\n");
  }

  function imagesOf(result) {
    return ((result && result.content) || [])
      .filter((block) => block.type === "image" && /^image\/(png|jpeg)$/.test(block.mimeType || ""))
      .map((block) => `data:${block.mimeType};base64,${block.data}`);
  }

  function structured(result) {
    return (result && result.structuredContent) || null;
  }

  async function callTool(name, args) {
    const result = await request("tools/call", { name, arguments: args || {} });
    if (!result || result.isError) throw new Error(errorText(result));
    return result;
  }

  function on(method, fn) {
    (listeners[method] = listeners[method] || []).push(fn);
  }

  let lastSize = "";
  function reportSize() {
    const el = document.documentElement;
    const size = { width: Math.ceil(el.scrollWidth), height: Math.ceil(el.scrollHeight) };
    const key = `${size.width}x${size.height}`;
    if (key === lastSize) return;
    lastSize = key;
    notify("ui/notifications/size-changed", size);
  }

  async function start(appName) {
    const result = await request("ui/initialize", {
      protocolVersion: PROTOCOL,
      appInfo: { name: appName, version: "2.1.0" },
      appCapabilities: { availableDisplayModes: ["inline", "fullscreen"] },
    });
    applyContext((result && result.hostContext) || {});
    notify("ui/notifications/initialized", {});
    new ResizeObserver(reportSize).observe(document.documentElement);
    reportSize();
    return context;
  }

  // Tell the model what the person did in the panel (ui/update-model-context).
  // Each call replaces the last; a host without it rejects, which is fine.
  function updateModelContext(text) {
    return request("ui/update-model-context", { content: [{ type: "text", text }] }).catch(() => null);
  }

  // Post a message into the chat as the person (ui/message). The host may ask first.
  function sendMessage(text) {
    // content is an array of blocks; hosts reject a single object.
    return request("ui/message", { role: "user", content: [{ type: "text", text }] });
  }

  async function fullscreen(on) {
    const modes = context.availableDisplayModes || [];
    const mode = on ? "fullscreen" : "inline";
    if (!modes.includes(mode)) return context.displayMode || "inline";
    const result = await request("ui/request-display-mode", { mode });
    applyContext({ displayMode: result && result.mode });
    return result && result.mode;
  }

  // DOM helper: el("div", {class: "x", onclick: fn}, "text", child). Text is
  // always set as text, never parsed as HTML.
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (key === "class") node.className = value;
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    for (const child of children.flat()) {
      if (child === undefined || child === null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function show(container, ...children) {
    container.replaceChildren(...children.flat().filter(Boolean));
  }

  function errorBox(err) {
    return el("div", { class: "error", role: "alert" }, err && err.message ? err.message : String(err));
  }

  return {
    start, on, callTool, notify, fullscreen, updateModelContext, sendMessage, textOf, imagesOf, structured, el, show, errorBox,
    get context() { return context; },
  };
})();
