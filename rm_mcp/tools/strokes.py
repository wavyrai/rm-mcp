"""remarkable_strokes — a page's ink as grouped SVG paths, for canvas and whiteboard tools."""

from rm_mcp import reader
from rm_mcp.apps import INK, ui_meta
from rm_mcp.server import mcp
from rm_mcp.tools import _helpers
from rm_mcp.tools.schemas import StrokesResult


@mcp.tool(
    title="reMarkable Strokes",
    annotations=_helpers.read_only("reMarkable Strokes"),
    meta=ui_meta(INK),
)
async def remarkable_strokes(
    id: str, page: int = 1, max_elements: int = 90, max_bytes: int = 450000
) -> StrokesResult:
    """A page's pen ink as one SVG document, to redraw it on a canvas or whiteboard.

    Strokes are grouped by colour, width and pen into one <path> each (one
    subpath per stroke), highlighters first so they sit under the ink, and
    simplified until the SVG fits max_bytes. A notebook page is in tablet
    units (viewBox = the drawn area, page_frame = the whole page); a page over
    a PDF/EPUB is in the source page's PDF points (viewBox = the page). For a
    document remarkable_send made from an image, image_svg holds the same ink
    in the image's pixels, to overlay the original image. Canvases snap colours
    to a palette: set each shape's exact stroke and opacity from groups after.

    Args:
        id: Document id; a path or name also works.
        page: Tablet page number. Default 1.
        max_elements: Most <path> elements (widths are merged to stay under it).
        max_bytes: Largest SVG in bytes; simplification increases until it fits.
    """
    data = await _helpers.run_blocking(reader.strokes, id, page, max_elements, max_bytes)
    return StrokesResult(**data)
