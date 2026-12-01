"""MCP Apps: the ui:// pages, the tools bound to them, and what the pages may load."""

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
