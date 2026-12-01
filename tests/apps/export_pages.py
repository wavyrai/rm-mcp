"""Write the four MCP Apps pages (bridge and style inlined) and three test PNGs
to a directory, for harness.mjs. Usage: uv run python tests/apps/export_pages.py DIR"""

import base64
import io
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from rm_mcp import apps

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
pages = {stem: apps.page_html(stem) for stem, _ in apps.PAGES.values()}
(out / "pages.json").write_text(json.dumps(pages))
pngs = []
for i, colour in enumerate([(240, 240, 240), (220, 235, 250), (250, 230, 220)]):
    image = Image.new("RGB", (140, 187), colour)
    ImageDraw.Draw(image).text((10, 10), f"page {i + 1}", fill=(0, 0, 0))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    pngs.append(base64.b64encode(buf.getvalue()).decode("ascii"))
(out / "pngs.json").write_text(json.dumps(pngs))
print(f"wrote {len(pages)} pages to {out}")
