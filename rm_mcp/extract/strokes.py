"""A page's pen ink as grouped, simplified SVG paths, for canvas and whiteboard tools.

The ink is read with rmscene the way the renderer reads it (``render.py``):
visible layers only, erasers skipped, colours from ``color_rgba`` when newer
firmware writes it, pencils lightened and highlighters translucent. Strokes
are grouped by (colour, width, pen kind) into one ``<path>`` per group, one
subpath per stroke, highlighter and shader groups first so they sit under the
ink.

Coordinates follow the renderer's page model:

- a notebook page (or a page inserted into a PDF) is in tablet units (226 dpi)
  with the origin at the page's top-left corner, the frame 1404 x 1872 (or the
  scene's paper size; turned on its side for a landscape notebook; grown
  in any direction when ink goes past it, see ``render.notebook_box``);
- a page over a PDF/EPUB is in the source page's PDF points, origin top-left:
  scene x = 0 is the source page's horizontal centre and one point is 226/72
  units, exactly as ``render._compose_page`` places the source page.

Points are simplified in tablet units (a distance pass, then
Ramer-Douglas-Peucker) and written as integers in the output space. The
tolerance grows step by step until the SVG fits the byte cap.
"""

import hashlib
import io
import math
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape, quoteattr

from rm_mcp.extract.pages import read_page_plan
from rm_mcp.extract.render import (
    _COLORS,
    _ERASERS,
    _HIGHLIGHT_OPACITY,
    _PENS,
    UNITS_PER_POINT,
    _line_color,
    _PenStyle,
    _visible_items,
    notebook_box,
    open_source_document,
    read_scene,
)

Point = Tuple[float, float]

# Simplification tolerances, in tablet units (1 unit = 0.11 mm).
TOLERANCES = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0, 32.0, 48.0)

# rmscene Pen value -> pen kind on the canvas.
_KINDS = {
    0: "paintbrush",
    12: "paintbrush",
    1: "pencil",
    14: "pencil",
    7: "mechanical_pencil",
    13: "mechanical_pencil",
    2: "ballpoint",
    15: "ballpoint",
    3: "marker",
    16: "marker",
    4: "fineliner",
    17: "fineliner",
    21: "calligraphy",
    5: "highlighter",
    18: "highlighter",
    23: "shader",
}
_UNDER = {"highlighter", "shader"}


@dataclass
class Stroke:
    kind: str
    color: str  # #rrggbb, after the renderer's lightening
    opacity: float
    width: float  # tablet units
    points: List[Point]  # scene coordinates (x = 0 at the page centre)


@dataclass
class PageInk:
    strokes: List[Stroke]
    frame: Tuple[float, float]  # page width and height in tablet units
    source_size: Optional[Tuple[float, float]]  # PDF points, when over a source page
    source_page: Optional[int]  # 0-based source page, when over one
    source_sha256: Optional[str] = None  # of the PDF/EPUB under the page
    # Scene coordinates of the notebook page's top-left corner (None over a source page).
    corner: Optional[Tuple[float, float]] = None


@dataclass(frozen=True)
class Mapping:
    """Scene coordinates to output coordinates: (x * scale + dx, y * scale + dy)."""

    scale: float
    dx: float
    dy: float = 0.0

    def point(self, p: Point) -> Point:
        return (p[0] * self.scale + self.dx, p[1] * self.scale + self.dy)

    def then(self, factor: float) -> "Mapping":
        return Mapping(self.scale * factor, self.dx * factor, self.dy * factor)


def notebook_mapping(ink: PageInk) -> Mapping:
    left, top = ink.corner
    return Mapping(1.0, -left, -top)


def pdf_mapping(ink: PageInk) -> Mapping:
    """The renderer's mapping: the source page centred on x = 0, 226/72 units a point."""
    return Mapping(1 / UNITS_PER_POINT, ink.source_size[0] / 2)


# --- Reading ------------------------------------------------------------------


def _hex(rgb: Sequence[float]) -> str:
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in rgb[:3])


def _lighten(rgb, amount: float):
    return tuple(c + (255 - c) * amount for c in rgb)


def _line_stroke(line) -> Optional[Stroke]:
    tool = int(line.tool)
    if tool in _ERASERS or not line.points:
        return None
    style = _PENS.get(tool, _PenStyle(1.0))
    widths = sorted(max(p.width / 4 * style.width_factor, 0.8) for p in line.points)
    return Stroke(
        kind=_KINDS.get(tool, "pen"),
        color=_hex(_lighten(_line_color(line), style.lighten)),
        opacity=style.opacity,
        width=widths[len(widths) // 2],
        points=[(float(p.x), float(p.y)) for p in line.points],
    )


def _glyph_strokes(glyph) -> List[Stroke]:
    """A text highlight's rectangles as highlighter strokes as tall as each rectangle."""
    color = glyph.color_rgba[:3] if glyph.color_rgba is not None else _COLORS[3]
    out = []
    for r in glyph.rectangles:
        half = min(r.h, r.w) / 2
        y = r.y + r.h / 2
        out.append(
            Stroke(
                kind="highlighter",
                color=_hex(color),
                opacity=_HIGHLIGHT_OPACITY,
                width=float(r.h),
                points=[(r.x + half, y), (r.x + r.w - half, y)],
            )
        )
    return out


def read_page_ink(zip_file, page: int) -> PageInk:
    """The ink of one tablet page (1-based) of a document archive (path or file object)."""
    from rmscene import scene_items as si

    with zipfile.ZipFile(zip_file, "r") as zf:
        plan = read_page_plan(zf)
        if page < 1 or page > len(plan.pages):
            raise IndexError(f"page {page} of {len(plan.pages)}")
        ref = plan.pages[page - 1]
        tree = read_scene(zf.read(ref.rm_member)) if ref.rm_member else None
        source_bytes = (
            zf.read(plan.source_member)
            if plan.source_member and ref.source_page is not None
            else None
        )

    source_size = None
    if source_bytes is not None:
        source = open_source_document(source_bytes, plan.source_kind)
        try:
            if ref.source_page < source.page_count:
                rect = source[ref.source_page].rect
                source_size = (rect.width, rect.height)
        finally:
            source.close()

    strokes: List[Stroke] = []
    if tree is not None:
        for item in _visible_items(tree.root):
            if isinstance(item, si.GlyphRange):
                strokes.extend(_glyph_strokes(item))
            elif isinstance(item, si.Line):
                stroke = _line_stroke(item)
                if stroke is not None:
                    strokes.append(stroke)

    corner = None
    if source_size is not None:
        frame = (source_size[0] * UNITS_PER_POINT, source_size[1] * UNITS_PER_POINT)
    else:
        left, top, width, height = notebook_box(tree, plan.orientation)
        frame, corner = (width, height), (left, top)
    return PageInk(
        strokes=strokes,
        frame=frame,
        corner=corner,
        source_size=source_size,
        source_page=ref.source_page if source_size is not None else None,
        source_sha256=hashlib.sha256(source_bytes).hexdigest() if source_size else None,
    )


# --- Simplifying --------------------------------------------------------------


def _segment_distance(p: Point, a: Point, b: Point) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _rdp(points: List[Point], tolerance: float) -> List[Point]:
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        start, end = stack.pop()
        worst, index = 0.0, -1
        for i in range(start + 1, end):
            d = _segment_distance(points[i], points[start], points[end])
            if d > worst:
                worst, index = d, i
        if index >= 0 and worst > tolerance:
            keep[index] = True
            stack.append((start, index))
            stack.append((index, end))
    return [p for p, k in zip(points, keep) if k]


def simplify(points: List[Point], tolerance: float) -> List[Point]:
    """Drop points closer than half the tolerance to the last kept one, then RDP."""
    if len(points) < 3:
        return list(points)
    near = tolerance / 2
    kept = [points[0]]
    for p in points[1:-1]:
        if math.hypot(p[0] - kept[-1][0], p[1] - kept[-1][1]) >= near:
            kept.append(p)
    kept.append(points[-1])
    return _rdp(kept, tolerance)


# --- Grouping -----------------------------------------------------------------


@dataclass
class Group:
    color: str
    opacity: float
    kind: str
    width: float  # tablet units
    strokes: List[Stroke] = field(default_factory=list)


def _bucket(width_out: float, step: float) -> float:
    return max(1.0, round(width_out / step) * step)


def group_strokes(strokes: List[Stroke], scale: float, max_elements: int) -> List[Group]:
    """One group per (colour, width, kind), under-ink pens first; coarser widths if needed.

    Widths are compared in output units (``scale`` per tablet unit). When there
    are more groups than ``max_elements``, widths are bucketed more coarsely,
    and finally one group per colour and kind takes the median width.
    """
    for step in (1.0, 2.0, 4.0, 8.0, 16.0, None):
        groups: Dict[tuple, Group] = {}
        for s in strokes:
            width_key = None if step is None else _bucket(s.width * scale, step)
            key = (s.kind in _UNDER, s.color, s.opacity, s.kind, width_key)
            if key not in groups:
                groups[key] = Group(s.color, s.opacity, s.kind, 0.0)
            groups[key].strokes.append(s)
        if len(groups) <= max_elements:
            break
    else:
        raise ValueError(
            f"the page has {len(groups)} different colour and pen combinations, more than "
            f"max_elements={max_elements}"
        )
    ordered = sorted(groups.items(), key=lambda kv: not kv[0][0])  # stable: under-ink first
    out = []
    for key, g in ordered:
        widths = sorted(s.width for s in g.strokes)
        g.width = key[4] / scale if key[4] is not None else widths[len(widths) // 2]
        out.append(g)
    return out


# --- SVG ----------------------------------------------------------------------


def _num(value: float) -> str:
    value = round(value, 1)
    return str(int(value)) if value == int(value) else f"{value}"


def _subpath(points: List[Point]) -> Tuple[str, int]:
    ints: List[Tuple[int, int]] = []
    for x, y in points:
        p = (round(x), round(y))
        if not ints or ints[-1] != p:
            ints.append(p)
    if len(ints) == 1:
        ints.append(ints[0])  # a dot: a zero-length segment with round caps
    head, rest = ints[0], ints[1:]
    return f"M{head[0]} {head[1]}L" + " ".join(f"{x} {y}" for x, y in rest), len(ints)


@dataclass
class Drawn:
    svg: str
    paths: List[Tuple[Group, str, int]]  # group, d, points
    viewbox: List[float]


def draw(
    groups: List[Group],
    simplified: Dict[int, List[Point]],
    mapping: Mapping,
    title: str,
    viewbox: Optional[List[float]] = None,
) -> Drawn:
    """One SVG document: a <path> per group. viewbox None = the drawn bounds."""
    paths = []
    xs: List[float] = []
    ys: List[float] = []
    pad = 0.0
    for g in groups:
        parts, count = [], 0
        for s in g.strokes:
            mapped = [mapping.point(p) for p in simplified[id(s)]]
            d, n = _subpath(mapped)
            parts.append(d)
            count += n
            xs.extend(p[0] for p in mapped)
            ys.extend(p[1] for p in mapped)
        pad = max(pad, g.width * mapping.scale / 2)
        paths.append((g, "".join(parts), count))
    if viewbox is None:
        if xs:
            x0, y0 = math.floor(min(xs) - pad - 2), math.floor(min(ys) - pad - 2)
            x1, y1 = math.ceil(max(xs) + pad + 2), math.ceil(max(ys) + pad + 2)
            viewbox = [x0, y0, x1 - x0, y1 - y0]
        else:
            viewbox = [0, 0, 1, 1]
    vb = " ".join(_num(v) for v in viewbox)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" '
        f'width="{_num(viewbox[2])}" height="{_num(viewbox[3])}">',
        f"<title>{escape(title)}</title>",
    ]
    for g, d, _ in paths:
        attrs = (
            f'stroke="{g.color}" stroke-width="{_num(g.width * mapping.scale)}" fill="none" '
            'stroke-linecap="round" stroke-linejoin="round"'
        )
        if g.opacity < 1:
            attrs += f' stroke-opacity="{g.opacity:g}"'
        lines.append(f'<path data-tool={quoteattr(g.kind)} {attrs} d="{d}"/>')
    lines.append("</svg>")
    return Drawn("\n".join(lines), paths, viewbox)


def page_ink_from_bytes(data: bytes, page: int) -> PageInk:
    return read_page_ink(io.BytesIO(data), page)
