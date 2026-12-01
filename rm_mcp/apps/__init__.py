"""MCP Apps: interactive panels for clients that support `io.modelcontextprotocol/ui`.

Four `ui://` pages, each bound to tools that already exist, so a person in the
panel and the model go through the same code path:

- viewer  <- remarkable_view      page images, page flipping, the page's text
- review  <- remarkable_organize  the dry-run plan, Apply and Undo
- ink     <- remarkable_strokes   the page's vector ink, filtered by pen
- library <- remarkable_list, remarkable_find   folders, search, a preview

Every page is one self-contained HTML document: the shared bridge script and
stylesheet are inlined when it is served, and it loads nothing from the
network (page images arrive as data: URIs inside tool results), so the spec's
restrictive default CSP is enough. A client without Apps support ignores the
`_meta.ui` on the tools and gets the same results as before.
"""

import hashlib
from functools import lru_cache
from importlib import resources
from typing import Any, Dict

from mcp.server.apps import Apps

_BRIDGE_MARK = "/*@rm-bridge*/"
_STYLE_MARK = "/*@rm-style*/"


def ui_meta(uri: str) -> Dict[str, Any]:
    """The `_meta` that binds a tool to one of our pages."""
    if uri not in PAGES:
        raise ValueError(f"{uri} is not an rm-mcp app page")
    return {"ui": {"resourceUri": uri}}


def _static(name: str) -> str:
    return resources.files(__package__).joinpath("static", name).read_text(encoding="utf-8")


@lru_cache(maxsize=None)
def page_html(stem: str) -> str:
    """One page with the bridge script and the shared stylesheet inlined."""
    html = _static(f"{stem}.html")
    if _BRIDGE_MARK not in html or _STYLE_MARK not in html:
        raise ValueError(f"{stem}.html is missing the bridge or style marker")
    return html.replace(_STYLE_MARK, _static("base.css")).replace(
        _BRIDGE_MARK, _static("bridge.js")
    )


_TITLES = {
    "viewer": "reMarkable page viewer",
    "review": "reMarkable organize review",
    "ink": "reMarkable ink viewer",
    "library": "reMarkable library browser",
}


def page_uri(stem: str) -> str:
    """The page's address, versioned by its content: ui://rm-mcp/<stem>.<hash>.html.

    Hosts cache a ui:// page by its address (Claude Desktop reuses a saved copy
    and never reads the resource again), so an updated page needs a new address.
    The version is in the path, not a query: normalize_resource_uri strips
    queries before lookup.
    """
    digest = hashlib.sha256(page_html(stem).encode("utf-8")).hexdigest()[:12]
    return f"ui://rm-mcp/{stem}.{digest}.html"


VIEWER = page_uri("viewer")
REVIEW = page_uri("review")
INK = page_uri("ink")
LIBRARY = page_uri("library")

PAGES = {page_uri(stem): (stem, title) for stem, title in _TITLES.items()}


def build_apps() -> Apps:
    """The Apps extension with our four pages, for `MCPServer(extensions=[...])`."""
    apps = Apps()
    for uri, (stem, title) in PAGES.items():
        apps.add_html_resource(
            uri, page_html(stem), name=f"rm-mcp-{stem}", title=title, prefers_border=False
        )
    return apps
