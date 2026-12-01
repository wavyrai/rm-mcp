"""Methods templates, as real accounts hold them."""

import base64
import io
import json
import zipfile

from rm_mcp.extract.document import read_document_pages
from rm_mcp.extract.render import render_page_from_document_zip

SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="150" height="200">'
    b'<rect x="10" y="10" width="130" height="180" fill="black"/></svg>'
)


def template_zip() -> io.BytesIO:
    template = {
        "name": "Meeting minutes",
        "categories": ["Productivity"],
        "labels": ["Meetings"],
        "iconData": base64.b64encode(SVG).decode(),
        "items": [
            {
                "type": "group",
                "children": [
                    {"type": "text", "text": "Name:"},
                    {"type": "text", "text": "Date"},
                    {"type": "text", "text": "Date"},
                ],
            }
        ],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("t.content", "{}")
        zf.writestr("t.metadata", json.dumps({"type": "TemplateType", "visibleName": "M"}))
        zf.writestr("t.template", json.dumps(template))
    buf.seek(0)
    return buf


class TestTemplates:
    def test_template_reads_as_one_page_of_its_labels(self):
        doc = read_document_pages(template_zip())
        assert doc.kind == "template"
        assert len(doc.pages) == 1
        text = doc.pages[0].text
        assert "Meeting minutes" in text
        assert "Labels: Meetings" in text
        assert "Name: · Date" in text  # repeated labels once
        assert not doc.pages[0].has_ink

    def test_template_page_renders_its_preview(self):
        png = render_page_from_document_zip(template_zip(), 1, scale=0.2)
        assert png is not None and png.startswith(b"\x89PNG")
        assert render_page_from_document_zip(template_zip(), 2) is None
