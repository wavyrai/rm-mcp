"""MCP Apps: the ui:// pages, the tools bound to them, and what the pages may load."""

import hashlib
import re

import pytest
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID
from test_tools import NOTEBOOK, SKETCHES, call, cloud  # noqa: F401  (cloud is a fixture)

from rm_mcp import apps
from rm_mcp.server import mcp

BOUND = {
    "remarkable_view": apps.VIEWER,
    "remarkable_organize": apps.REVIEW,
    "remarkable_strokes": apps.INK,
    "remarkable_list": apps.LIBRARY,
    "remarkable_find": apps.LIBRARY,
}


def test_server_advertises_the_apps_extension():
    assert EXTENSION_ID in mcp._lowlevel_server.extensions


async def test_each_bound_tool_points_at_a_registered_page():
    tools = {t.name: t for t in await mcp.list_tools()}
    for name, uri in BOUND.items():
        assert tools[name].meta == {"ui": {"resourceUri": uri}}, name
    unbound = [n for n, t in tools.items() if n not in BOUND and (t.meta or {}).get("ui")]
    assert unbound == [], "only the tools the panels are designed for carry a UI"
    for uri in set(BOUND.values()):
        [page] = await mcp.read_resource(uri)
        assert page.mime_type == APP_MIME_TYPE
        assert page.content.startswith("<!doctype html>")


@pytest.mark.parametrize("stem", ["viewer", "review", "ink", "library"])
def test_pages_are_self_contained(stem):
    html = apps.page_html(stem)
    assert "/*@rm-" not in html, "a marker was left in the page"
    assert "const rm = (() =>" in html and "--rm-bg" in html, "bridge or style not inlined"
    # Nothing from the network: the restrictive default CSP would block it, and
    # page images come inside tool results as data: URIs.
    assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", html)
    for banned in ("fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "import(", "<link"):
        assert banned not in html, f"{stem}: {banned}"
    # The theme keeps its own look: a host palette (Claude Desktop always sends
    # one) would otherwise replace every colour. Only light/dark follows the host.
    assert "var(--color-" not in html and "var(--font-" not in html, stem
    assert "setProperty" not in html, f"{stem}: host style variables applied"
    # Hosts sandbox the panel without allow-forms: a <form> submit is blocked.
    for banned in ("<form", "<a "):
        assert banned not in html, f"{stem}: {banned}"
    # Tool results are untrusted text: no HTML parsing of it, no eval.
    for banned in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert banned not in html, f"{stem}: {banned}"


def test_ui_meta_refuses_an_unknown_page():
    with pytest.raises(ValueError):
        apps.ui_meta("ui://rm-mcp/nope.html")


async def test_view_carries_page_facts_for_the_viewer(cloud):  # noqa: F811
    result = await call("remarkable_view", id=SKETCHES, pages="2-6")
    info = result.structured_content
    images = [b for b in result.content if b.type == "image"]
    assert info["id"] == SKETCHES and info["size"] == "normal"
    assert info["shown"] == [2, 3, 4, 5] and info["left_out"] == [6]
    assert len(images) == len(info["shown"])
    assert info["page_count"] >= 6 and info["name"] and info["path"].startswith("/")
    # The images stay in content only: structured content never repeats them.
    assert all(not isinstance(v, str) or len(v) < 500 for v in info.values())


async def test_view_text_for_the_model_is_unchanged(cloud):  # noqa: F811
    result = await call("remarkable_view", id=NOTEBOOK, pages="1")
    text = " ".join(b.text for b in result.content if b.type == "text")
    assert "remarkable_save_transcript" in text and "page(s) 1 of" in text


async def test_page_address_is_versioned_by_its_content():
    # Claude Desktop caches a page by its address and never reads it again, so
    # the address must change whenever the page does (and only then).
    for uri, (stem, _title) in apps.PAGES.items():
        [page] = await mcp.read_resource(uri)
        digest = hashlib.sha256(page.content.encode("utf-8")).hexdigest()[:12]
        assert uri == f"ui://rm-mcp/{stem}.{digest}.html"
        # A client that appends a query (VS Code does) still gets the page.
        [same] = await mcp.read_resource(uri + "?version=1")
        assert same.content == page.content


def test_a_changed_page_gets_a_new_address(monkeypatch):
    before = apps.page_uri("viewer")
    real = apps._static
    monkeypatch.setattr(
        apps, "_static", lambda name: real(name) + ("\n/* x */" if name == "base.css" else "")
    )
    apps.page_html.cache_clear()
    try:
        assert apps.page_uri("viewer") != before
    finally:
        monkeypatch.undo()
        apps.page_html.cache_clear()
    assert apps.page_uri("viewer") == before
