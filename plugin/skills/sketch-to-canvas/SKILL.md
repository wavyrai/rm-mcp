---
name: sketch-to-canvas
description: Use when the user wants a drawing, sketch or diagram from their reMarkable on a canvas or whiteboard (for example "put my sketch from page 3 on the board"). Reads the page's ink with remarkable_strokes and draws it with a canvas tool that accepts SVG, then restores the exact ink colours and opacity.
---

# Move a reMarkable sketch onto a canvas

You need the `remarkable` MCP server and a canvas or whiteboard tool that accepts SVG and turns each element into an editable shape. Prototyper's `scene_draw` is the example used here (one SVG up to 512 KB, at most 99 elements; `scene_render` shows the result). If no such tool is connected, say so and stop.

1. **Find the page.** Use `remarkable_find` or `remarkable_list` to get the document id. If the user did not name a page, look with `remarkable_view(id, pages)` and ask which one when it is not obvious.
2. **Read the ink.** `remarkable_strokes(id=<id>, page=<n>)`. Keep `max_elements` below the canvas tool's element limit (the default 90 suits `scene_draw`) and `max_bytes` below its size limit (default 450000).
   - `groups` is empty: the page has no pen ink (typed text and PDF text are not strokes). Say so and stop.
   - A tool error about `max_bytes` or `max_elements`: the page is too dense for one call. Raise the limit if the canvas allows it, or tell the user.
3. **Draw it.** Pass `svg` unchanged to the canvas tool, for example `scene_draw(workspaceId, svg=<svg>, x, y)`. Pick a free spot on the board; add `w` or `h` to scale it. The `<title>` names the drawing ("<document>, page <n>"). Each `<path>` is one entry of `groups`, in the same order, highlighters first.
4. **Restore colours and opacity.** Canvases snap colours to their palette. For each drawn shape, in order, set its stroke to the group's `stroke` hex and its opacity to the group's `opacity` (highlighters are 0.35, shaders 0.2), with whatever tool the canvas offers for editing a shape's style. Skip a group whose colour the canvas reported as unchanged and whose opacity is 1.
5. **Check.** Render the board (`scene_render`, target the new shapes) and compare it with `remarkable_view` of the same page. Report where the drawing landed and anything the canvas could not draw.

Coordinates: a notebook page is in tablet units (226 dpi), its `viewbox` the drawn area. A page over a PDF is in that PDF page's points with the whole page as `viewbox`. Positions inside the drawing are kept either way.
