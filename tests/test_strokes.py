# ruff: noqa: F811  (the cloud fixture is imported from test_tools and named as a parameter)
"""remarkable_strokes and image sends: ink as canvas-ready SVG, and back.

Everything runs through ``mcp.call_tool`` on the in-process fake cloud. PDF
coordinates are checked against the renderer's goldens: a point the tool
reports must land on ink in the golden render of the same page.
"""

import importlib.util
import io
import re
from pathlib import Path

import fitz
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image
from rmscene import scene_items as si
from test_tools import (  # noqa: F401  (cloud is a fixture)
    ANNOTATED,
    HIGHLIGHTED,
    NOTEBOOK,
    cloud,  # noqa: F401
    data,
    edit,
    notebook_files,
)
from test_writes import web  # noqa: F401  (a fixture)

from rm_mcp.clients.cloud import parse_index
from rm_mcp.extract.render import UNITS_PER_POINT
from rm_mcp.server import mcp

FIXTURES = Path(__file__).parent / "fixtures"
GOLDENS = FIXTURES / "goldens"
PAPER = (0xFB, 0xFB, 0xFB)
DRAWN = "d0000000-0000-4000-8000-000000000001"


def _make_fixtures():
    spec = importlib.util.spec_from_file_location("make_fixtures", FIXTURES / "make_fixtures.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MF = _make_fixtures()


def _path_points(d: str):
    """Every (x, y) in a path's d attribute, subpath by subpath."""
    subpaths = []
    for part in re.findall(r"M[^M]+", d):
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", part)]
        subpaths.append(list(zip(nums[0::2], nums[1::2])))
    return subpaths


def _paths(svg: str):
    return re.findall(r"<path [^>]*\bd=\"([^\"]+)\"", svg)


def _viewbox(svg: str):
    return [float(v) for v in re.search(r'viewBox="([^"]+)"', svg).group(1).split()]


def _inked(img: Image.Image, x: float, y: float, radius: int = 2) -> bool:
    """True when a pixel near (x, y) is clearly not paper."""
    rgb = img.convert("RGB")
    for dx in range(-radius, radius + 1):
        for dy in range(-radius, radius + 1):
            px = rgb.getpixel((int(round(x)) + dx, int(round(y)) + dy))
            if sum(abs(a - b) for a, b in zip(px, PAPER)) > 60:
                return True
    return False


async def strokes(**arguments) -> dict:
    return await data("remarkable_strokes", **arguments)


def _drawn_page(cloud, strokes_spec, name="Drawn"):
    """A one-page notebook holding the given (points, style) strokes."""
    edit(cloud, DRAWN, name, notebook_files(DRAWN, {"p1": MF._ink_page(strokes_spec)}))


# =============================================================================
# Notebook pages: tablet units
# =============================================================================


async def test_tool_is_read_only_with_an_output_schema():
    tools = {t.name: t for t in await mcp.list_tools()}
    tool = tools["remarkable_strokes"]
    assert tool.output_schema and tool.annotations.read_only_hint is True
    assert tool.annotations.destructive_hint is False


async def test_handwriting_page_is_one_group_in_tablet_units(cloud):
    result = await strokes(id=NOTEBOOK, page=2)
    assert result["coordinate_space"] == "tablet"
    assert result["page_frame"] == [0, 0, 1404, 1872]
    assert result["page_size"] is None and result["source_image"] is None
    [group] = result["groups"]
    assert group == {
        "stroke": "#000000",
        "width": 6,
        "opacity": 1.0,
        "tool": "fineliner",
        "subpaths": 3,
        "points": group["points"],
    }
    assert result["strokes"] == 3 and result["points_after"] <= result["points_before"]
    svg = result["svg"]
    assert svg.startswith("<svg") and "<title>Standup, page 2</title>" in svg
    [d] = _paths(svg)
    points = [p for sub in _path_points(d) for p in sub]
    # The house spans x -240..240 and y 380..1000 with x = 0 at the page centre.
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    assert min(xs) == 702 - 240 and max(xs) == 702 + 240
    assert min(ys) == 380 and max(ys) == 1000
    vx, vy, vw, vh = result["viewbox"]
    assert vx <= 462 and vy <= 380 and vx + vw >= 942 and vy + vh >= 1000
    assert vw < 1404 and vh < 1872, "the viewBox is the drawn bounds, not the page"
    assert _viewbox(svg) == result["viewbox"]
    assert "remarkable_strokes" not in result["hint"] and "opacity" in result["hint"]


async def test_highlighters_come_first_and_colors_follow_color_rgba(cloud):
    _drawn_page(
        cloud,
        [
            (MF._segment((-300, 300), (300, 300), 10), dict(tool=si.Pen.BALLPOINT_2, width=16)),
            (
                MF._segment((-300, 500), (300, 500), 10),
                dict(
                    tool=si.Pen.HIGHLIGHTER_2,
                    color=si.PenColor.HIGHLIGHT,
                    width=120,
                    color_rgba=(255, 0, 255, 255),
                ),
            ),
            (
                MF._segment((-300, 700), (300, 700), 10),
                dict(color=si.PenColor.BLACK, color_rgba=(10, 20, 200, 255)),
            ),
            (MF._segment((-300, 900), (300, 900), 10), dict(tool=si.Pen.PENCIL_2, width=16)),
        ],
    )
    result = await strokes(id=DRAWN, page=1)
    groups = result["groups"]
    assert [g["tool"] for g in groups] == ["highlighter", "ballpoint", "fineliner", "pencil"]
    high = groups[0]
    assert high["stroke"] == "#ff00ff" and 0.35 <= high["opacity"] <= 0.45
    assert high["width"] == 30, "a highlighter keeps its real broad width"
    assert groups[2]["stroke"] == "#0a14c8"
    # Pencil is drawn lighter, as the renderer draws it.
    assert groups[3]["stroke"] != "#000000" and groups[3]["stroke"] > "#300000"
    paths = re.findall(r"<path [^>]*>", result["svg"])
    assert 'stroke="#ff00ff"' in paths[0] and 'stroke-opacity="0.35"' in paths[0]
    assert all("stroke-opacity" not in p for p in paths[1:])


async def test_erasers_are_left_out(cloud):
    _drawn_page(
        cloud,
        [
            (MF._segment((-300, 300), (300, 300), 10), {}),
            (MF._segment((-300, 600), (300, 600), 10), dict(tool=si.Pen.ERASER)),
        ],
    )
    result = await strokes(id=DRAWN, page=1)
    assert result["strokes"] == 1 and [g["subpaths"] for g in result["groups"]] == [1]


async def test_empty_page_says_there_is_no_ink(cloud):
    result = await strokes(id=NOTEBOOK, page=1)
    assert result["groups"] == [] and result["strokes"] == 0
    assert "no ink" in result["hint"].lower()


# =============================================================================
# Pages over a PDF: PDF points, where the renderer draws them
# =============================================================================


async def test_pdf_page_is_in_source_points_and_matches_the_golden(cloud):
    result = await strokes(id=ANNOTATED, page=1)
    assert result["coordinate_space"] == "pdf_points"
    assert result["page_size"] == [595, 842] and result["source_page"] == 1
    assert result["viewbox"] == [0, 0, 595, 842]
    high, pen = result["groups"]
    assert high["tool"] == "highlighter" and high["stroke"] == "#ffed75"
    assert high["opacity"] == 0.35 and high["width"] == pytest.approx(30 / UNITS_PER_POINT, 0.1)
    assert pen["tool"] == "ballpoint" and pen["stroke"] == "#c23132"

    high_d, pen_d = _paths(result["svg"])
    [high_pts] = _path_points(high_d)
    assert high_pts[0] == (72, 96) and high_pts[-1] == (367, 96)

    golden = Image.open(GOLDENS / "annotated_pdf_p1.png")
    scale = golden.size[1] / 842
    [pen_pts] = _path_points(pen_d)
    for x, y in pen_pts:
        assert _inked(golden, x * scale, y * scale), (x, y)
    # Control: the same points shifted 40 pt down are paper.
    assert not any(_inked(golden, x * scale, (y + 40) * scale) for x, y in pen_pts)


async def test_ring_on_the_third_pdf_page_lands_on_the_golden(cloud):
    result = await strokes(id=ANNOTATED, page=4)
    assert result["coordinate_space"] == "pdf_points" and result["source_page"] == 3
    [group] = result["groups"]
    assert group["stroke"] == "#304ae0"
    golden = Image.open(GOLDENS / "annotated_pdf_p4.png")
    scale = golden.size[1] / 842
    [ring] = _path_points(_paths(result["svg"])[0])
    assert len(ring) >= 8
    for x, y in ring:
        assert _inked(golden, x * scale, y * scale), (x, y)


async def test_inserted_page_is_a_notebook_page(cloud):
    result = await strokes(id=ANNOTATED, page=2)
    assert result["coordinate_space"] == "tablet" and result["source_page"] is None
    assert result["page_frame"] == [0, 0, 1404, 1872]
    [group] = result["groups"]
    assert group["subpaths"] == 2
    golden = Image.open(GOLDENS / "annotated_pdf_p2.png")
    for sub in _path_points(_paths(result["svg"])[0]):
        for x, y in sub:
            assert _inked(golden, x, y), (x, y)


async def test_glyph_highlight_is_a_highlighter_stroke(cloud):
    result = await strokes(id=HIGHLIGHTED, page=1)
    [group] = result["groups"]
    assert group["tool"] == "highlighter" and group["opacity"] == 0.35
    assert result["coordinate_space"] == "pdf_points" and result["source_page"] == 1


# =============================================================================
# Size caps
# =============================================================================


def _scribble(n_strokes=120, n_points=160):
    import math

    out = []
    for s in range(n_strokes):
        y0 = 100 + s * 14
        pts = [
            (-600 + i * 7.5, y0 + 6 * math.sin(i * 0.9 + s) + 3 * math.sin(i * 2.3))
            for i in range(n_points)
        ]
        out.append((pts, {}))
    return out


async def test_size_cap_simplifies_more_until_it_fits(cloud):
    _drawn_page(cloud, _scribble())
    loose = await strokes(id=DRAWN, page=1)
    tight = await strokes(id=DRAWN, page=1, max_bytes=20000)
    assert len(loose["svg"].encode()) > 20000
    assert len(tight["svg"].encode()) <= 20000
    assert tight["tolerance"] > loose["tolerance"]
    assert tight["points_after"] < loose["points_after"] < loose["points_before"]
    assert tight["strokes"] == loose["strokes"] == 120
    assert tight["points_before"] == 120 * 160


async def test_size_cap_that_cannot_be_met_is_a_clear_error(cloud):
    _drawn_page(cloud, _scribble())
    with pytest.raises(ToolError) as exc:
        await mcp.call_tool("remarkable_strokes", {"id": DRAWN, "page": 1, "max_bytes": 500})
    assert "max_bytes" in str(exc.value)


async def test_element_cap_merges_widths(cloud):
    _drawn_page(
        cloud,
        [
            (MF._segment((-300, 200 + 60 * n), (300, 200 + 60 * n), 4), dict(width=8 + 8 * n))
            for n in range(6)
        ],
    )
    loose = await strokes(id=DRAWN, page=1)
    assert len(loose["groups"]) == 6
    capped = await strokes(id=DRAWN, page=1, max_elements=2)
    assert len(capped["groups"]) <= 2 and len(_paths(capped["svg"])) <= 2
    assert sum(g["subpaths"] for g in capped["groups"]) == 6


# =============================================================================
# Images: send, then map the ink back onto the image
# =============================================================================


def _png(width: int, height: int, fmt: str = "PNG") -> bytes:
    img = Image.new("RGB", (width, height), (240, 240, 240))
    for x in range(0, width, 7):
        img.putpixel((x, height // 2), (x % 255, 0, 0))
    out = io.BytesIO()
    img.save(out, fmt)
    return out.getvalue()


def _doc_files(cloud, doc_id):
    entry = next(e for e in parse_index(cloud.blobs[cloud.root_hash]) if e["id"] == doc_id)
    return {
        f["id"]: cloud.blobs[f["hash"]]
        for f in parse_index(cloud.blobs[entry["hash"]])
        if not f["id"].endswith(".metadata")
    }


async def test_send_png_makes_a_page_of_the_image_aspect(cloud, tmp_path):
    path = tmp_path / "Whiteboard.png"
    path.write_bytes(_png(1200, 800))
    sent = await data("remarkable_send", source=str(path), folder="/Boards")
    assert sent["type"] == "pdf" and sent["page_count"] == 1 and sent["source"] == "file"
    assert sent["name"] == "Whiteboard"
    assert sent["image"] == {"width": 1200, "height": 800, "name": "Whiteboard.png"}
    assert cloud.root_updates == 1

    pdf = fitz.open("pdf", _doc_files(cloud, sent["id"])[f"{sent['id']}.pdf"])
    rect = pdf[0].rect
    assert rect.width / rect.height == pytest.approx(1.5, abs=0.002)
    assert rect.width <= 1404 / UNITS_PER_POINT + 0.01
    assert rect.height <= 1872 / UNITS_PER_POINT + 0.01
    [image] = pdf[0].get_images(full=True)
    assert image[2:4] == (1200, 800), "the image keeps its full resolution"

    view = await mcp.call_tool("remarkable_view", {"id": sent["id"], "pages": "1"})
    assert any(block.type == "image" for block in view.content)
    read = await data("remarkable_read", id=sent["id"], pages="1")
    assert read["page_count"] == 1


async def test_send_portrait_jpeg_fits_the_page_height(cloud, tmp_path):
    path = tmp_path / "scan.jpg"
    path.write_bytes(_png(600, 1600, "JPEG"))
    sent = await data("remarkable_send", source=str(path), title="Scan")
    pdf = fitz.open("pdf", _doc_files(cloud, sent["id"])[f"{sent['id']}.pdf"])
    rect = pdf[0].rect
    assert rect.height == pytest.approx(1872 / UNITS_PER_POINT, abs=0.01)
    assert rect.width / rect.height == pytest.approx(600 / 1600, abs=0.002)
    assert sent["image"] == {"width": 600, "height": 1600, "name": "scan.jpg"}


async def test_send_png_from_a_url(cloud, web):
    from test_writes import FakeHTTP

    pages, _ = web
    pages["https://example.org/board.png"] = FakeHTTP(_png(400, 300), "image/png")
    sent = await data("remarkable_send", source="https://example.org/board.png")
    assert sent["image"] == {"width": 400, "height": 300, "name": "board.png"}
    assert sent["source"] == "url"


async def test_send_webp_is_refused_with_the_fix(cloud, tmp_path):
    path = tmp_path / "board.webp"
    path.write_bytes(_png(40, 30, "WEBP"))
    with pytest.raises(ToolError) as exc:
        await mcp.call_tool("remarkable_send", {"source": str(path)})
    assert "PNG" in str(exc.value) and "Nothing was sent" in str(exc.value)
    assert cloud.root_updates == 0


async def test_send_image_respects_the_write_root(cloud, tmp_path, monkeypatch):
    monkeypatch.setenv("REMARKABLE_WRITE_ROOT", "/Work")
    path = tmp_path / "b.png"
    path.write_bytes(_png(40, 30))
    with pytest.raises(ToolError) as exc:
        await mcp.call_tool("remarkable_send", {"source": str(path), "folder": "/Elsewhere"})
    assert "outside the write root" in str(exc.value)
    assert cloud.methods["PUT"] == 0


async def test_strokes_on_a_sent_image_map_back_onto_the_image(cloud, tmp_path):
    path = tmp_path / "Board.png"
    path.write_bytes(_png(1200, 800))
    sent = await data("remarkable_send", source=str(path))
    doc = sent["id"]
    files = _doc_files(cloud, doc)
    rect = fitz.open("pdf", files[f"{doc}.pdf"])[0].rect
    page_w = rect.width * UNITS_PER_POINT

    # The owner draws on the tablet: a line from image pixel (300, 200) to (900, 600).
    def scene(px, py):
        return (px / 1200 * page_w - page_w / 2, py / 800 * rect.height * UNITS_PER_POINT)

    ink = MF._ink_page(
        [(MF._segment(scene(300, 200), scene(900, 600), 10), dict(color=si.PenColor.RED))]
    )
    files[f"{doc}.content"] = b'{"cPages": {"pages": [{"id": "pg", "redir": {"value": 0}}]}}'
    files[f"{doc}/pg.rm"] = ink
    edit(cloud, doc, "Board", files)

    result = await strokes(id=doc, page=1)
    assert result["coordinate_space"] == "pdf_points"
    assert result["source_image"] == {"width": 1200, "height": 800, "name": "Board.png"}
    image_svg = result["image_svg"]
    assert _viewbox(image_svg) == [0, 0, 1200, 800]
    [sub] = _path_points(_paths(image_svg)[0])
    assert all(0 <= x <= 1200 and 0 <= y <= 800 for x, y in sub)
    assert sub[0] == pytest.approx((300, 200), abs=1)
    assert sub[-1] == pytest.approx((900, 600), abs=1)
    assert 'stroke="#c23132"' in image_svg
    assert "image_svg" in result["hint"]


async def test_a_plain_pdf_has_no_image_mapping(cloud):
    result = await strokes(id=ANNOTATED, page=1)
    assert result["source_image"] is None and result["image_svg"] is None
