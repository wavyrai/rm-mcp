"""Landscape notebooks and ink outside the page frame.

The tablet stores a notebook page's ``paper_size`` in portrait even when the
notebook is written in landscape. These pages mirror notebooks written on a
reMarkable Paper Pro Move (paper size 820 x 1458): a ruler drawn from one page
edge to the other, in portrait and in landscape. Before the fix a landscape page
was drawn in the portrait frame and everything left of x = 0 or right of
x = 820 was cut off.

``.content`` does not always say a page is landscape: the Move can write
``"orientation": "portrait"`` (and a portrait ``P ...`` template) for notebooks
written in landscape. As a heuristic, a page whose ink reaches more than the
side margin past a side edge of the portrait page is drawn in the landscape
frame too, and the frame still grows to hold any ink outside it.
"""

import importlib.util
import io
import json
import zipfile
from pathlib import Path

import fitz
import pytest
from PIL import Image
from rmscene.scene_stream import SceneInfo
from rmscene.tagged_block_common import CrdtId, LwwValue

from rm_mcp.extract.render import render_page_from_document_zip, render_rm_file_to_png
from rm_mcp.extract.strokes import notebook_mapping, read_page_ink

FIXTURES = Path(__file__).parent / "fixtures"
PAPER = "#FBFBFB"
MOVE = (820, 1458)  # Paper Pro Move paper_size, portrait


def _make_fixtures():
    spec = importlib.util.spec_from_file_location("make_fixtures", FIXTURES / "make_fixtures.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MF = _make_fixtures()


def _ruler_page(path: Path, x_left: float, x_right: float, y: float = 520.0) -> None:
    """A ruler from x_left to x_right (scene units, x = 0 at the page centre) with end ticks."""
    scene_info = SceneInfo(
        current_layer=LwwValue(CrdtId(0, 1), MF.LAYER),
        background_visible=LwwValue(CrdtId(0, 1), True),
        root_document_visible=LwwValue(CrdtId(0, 1), True),
        paper_size=MOVE,
    )
    blocks = MF._without_root_text(MF._base_blocks())
    blocks.insert(3, scene_info)
    strokes = [
        MF._segment((x_left, y), (x_right, y), steps=40),
        MF._segment((x_left, y - 40), (x_left, y + 40)),
        MF._segment((x_right, y - 40), (x_right, y + 40)),
    ]
    left = CrdtId(0, 0)
    for n, pts in enumerate(strokes):
        item_id = CrdtId(1, 100 + n)
        blocks.append(MF._stroke(pts, item_id, left))
        left = item_id
    MF._write_rm(path, blocks)


def _notebook(tmp_path: Path, rm: Path, orientation) -> Path:
    content = {"cPages": {"pages": [{"id": "p1"}]}}
    if orientation:
        content["orientation"] = orientation
    zip_path = tmp_path / f"nb-{orientation}.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("nb.content", json.dumps(content))
        zf.write(rm, "nb/p1.rm")
    return zip_path


def _dark(img: Image.Image, x: int, y: int) -> bool:
    return img.convert("L").getpixel((x, y)) < 128


@pytest.fixture
def portrait(tmp_path):
    # The portrait test page: ruler from 15 to 797 in page units (scene -395..387).
    rm = tmp_path / "portrait.rm"
    _ruler_page(rm, -395, 387)
    return _notebook(tmp_path, rm, "portrait")


@pytest.fixture
def landscape(tmp_path):
    # The landscape test page: ruler from -303 to 1107 in portrait page units
    # (scene -713..697), the full width of the page turned on its side.
    rm = tmp_path / "landscape.rm"
    _ruler_page(rm, -713, 697)
    return _notebook(tmp_path, rm, "landscape")


def test_portrait_page_keeps_the_portrait_frame(portrait):
    img = Image.open(io.BytesIO(render_page_from_document_zip(portrait, 1, PAPER)))
    assert img.size == MOVE
    assert _dark(img, 15, 520) and _dark(img, 797, 520)


def test_landscape_page_is_the_frame_on_its_side(landscape):
    img = Image.open(io.BytesIO(render_page_from_document_zip(landscape, 1, PAPER)))
    assert img.size == (MOVE[1], MOVE[0])  # 1458 x 820
    # Both ends of the ruler are on the page: scene x -713 and 697 are pixels 16 and 1426.
    assert _dark(img, 16, 520) and _dark(img, 1426, 520)
    assert _dark(img, 729, 520)  # the middle


def test_landscape_strokes_frame_and_mapping(landscape):
    ink = read_page_ink(landscape, 1)
    assert ink.frame == (MOVE[1], MOVE[0])
    mapping = notebook_mapping(ink)
    xs = [mapping.point(p)[0] for s in ink.strokes for p in s.points]
    assert min(xs) >= 0 and max(xs) <= ink.frame[0]


def test_wide_ink_on_a_page_marked_portrait_is_landscape(tmp_path):
    # The Move can write "portrait" for a landscape notebook.
    rm = tmp_path / "wide.rm"
    _ruler_page(rm, -713, 697)
    zip_path = _notebook(tmp_path, rm, "portrait")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    assert img.size == (MOVE[1], MOVE[0])  # 1458 x 820
    assert _dark(img, 16, 520) and _dark(img, 1426, 520)
    assert read_page_ink(zip_path, 1).frame == (MOVE[1], MOVE[0])


def test_wide_ink_without_orientation_is_landscape(tmp_path):
    rm = tmp_path / "wide.rm"
    _ruler_page(rm, -713, 697)
    zip_path = _notebook(tmp_path, rm, None)
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    assert img.size == (MOVE[1], MOVE[0])
    assert read_page_ink(zip_path, 1).frame == img.size


def test_landscape_page_grows_downward_for_ink_below_it(tmp_path):
    # Landscape writing that goes below y = 820 (the page was scrolled).
    rm = tmp_path / "long.rm"
    _ruler_page(rm, -713, 697, y=900)
    zip_path = _notebook(tmp_path, rm, "portrait")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    width, height = img.size
    assert width == MOVE[1] and MOVE[0] < height < MOVE[1]
    assert _dark(img, 16, 900) and _dark(img, 1426, 900)
    assert _dark(img, 16, 940)  # the bottom of the end tick


def test_ink_wider_than_landscape_widens_the_page(tmp_path):
    rm = tmp_path / "wider.rm"
    _ruler_page(rm, -800, 800)
    zip_path = _notebook(tmp_path, rm, "portrait")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    width, height = img.size
    assert width >= 1600 and height == MOVE[0]
    centre = width // 2
    assert _dark(img, centre - 800, 520) and _dark(img, centre + 800, 520)
    assert read_page_ink(zip_path, 1).frame == (width, height)


def test_bare_rm_file_is_landscape_too(tmp_path):
    # render_rm_file_to_png has no .content, so only the ink can tell.
    rm = tmp_path / "wide.rm"
    _ruler_page(rm, -713, 697)
    img = Image.open(io.BytesIO(render_rm_file_to_png(rm, PAPER)))
    assert img.size == (MOVE[1], MOVE[0])


def test_ink_above_the_top_edge_grows_the_page_upward(tmp_path):
    # Writing scrolled above the frame: the tablet stores it at negative y.
    rm = tmp_path / "above.rm"
    _ruler_page(rm, -713, 697, y=-300)
    zip_path = _notebook(tmp_path, rm, "portrait")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    width, height = img.size
    assert width == MOVE[1] and height > MOVE[0] + 300
    top = height - MOVE[0]  # scene y = 0 sits this far down the image
    assert _dark(img, 16, top - 300) and _dark(img, 1426, top - 300)
    assert _dark(img, 16, top - 340)  # the top of the end tick
    ink = read_page_ink(zip_path, 1)
    assert ink.frame == img.size
    mapping = notebook_mapping(ink)
    ys = [mapping.point(p)[1] for s in ink.strokes for p in s.points]
    assert min(ys) >= 0 and max(ys) <= ink.frame[1]


def test_ink_off_one_side_grows_only_that_side(tmp_path):
    # Landscape page panned to the right: ink from scene x -100 to 1000.
    rm = tmp_path / "right.rm"
    _ruler_page(rm, -100, 1000)
    zip_path = _notebook(tmp_path, rm, "portrait")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    width, height = img.size
    assert height == MOVE[0]
    assert width == 729 + 1025  # left edge stays at -729, right grows to 1000 + 25
    assert _dark(img, 729 - 100, 520) and _dark(img, 729 + 1000, 520)
    ink = read_page_ink(zip_path, 1)
    xs = [notebook_mapping(ink).point(p)[0] for s in ink.strokes for p in s.points]
    assert min(xs) >= 0 and max(xs) <= ink.frame[0]


def test_ink_just_past_a_side_edge_stays_portrait(tmp_path):
    # One unit past the right edge (x = 410): within the margin, so the portrait
    # frame only widens on that side.
    rm = tmp_path / "edge.rm"
    _ruler_page(rm, -300, 411)
    zip_path = _notebook(tmp_path, rm, "portrait")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    assert img.size == (410 + 436, MOVE[1])  # right edge grows to 411 + 25
    assert _dark(img, 410 - 300, 520) and _dark(img, 410 + 411, 520)
    assert read_page_ink(zip_path, 1).frame == img.size


def test_narrow_ink_far_off_one_side_is_landscape(tmp_path):
    # Landscape writing on the left half only: narrower than the portrait page.
    rm = tmp_path / "left.rm"
    _ruler_page(rm, -600, -185)
    zip_path = _notebook(tmp_path, rm, "portrait")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    assert img.size == (MOVE[1], MOVE[0])
    assert _dark(img, 729 - 600, 520) and _dark(img, 729 - 185, 520)


def test_orientation_of_a_pdf_does_not_turn_an_inserted_page(tmp_path):
    # .content orientation applies to notebooks only; a page inserted into a PDF
    # keeps the portrait frame.
    pdf = fitz.open()
    pdf.new_page(width=842, height=595)
    rm = tmp_path / "inserted.rm"
    _ruler_page(rm, -300, 300)
    content = {"orientation": "landscape", "cPages": {"pages": [{"id": "p1"}]}}
    zip_path = tmp_path / "pdf.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("doc.content", json.dumps(content))
        zf.writestr("doc.pdf", pdf.tobytes())
        zf.write(rm, "doc/p1.rm")
    img = Image.open(io.BytesIO(render_page_from_document_zip(zip_path, 1, PAPER)))
    assert img.size == MOVE
    assert read_page_ink(zip_path, 1).frame == MOVE
