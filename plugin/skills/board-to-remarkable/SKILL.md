---
name: board-to-remarkable
description: Use when the user wants to mark up a canvas or whiteboard by hand on their reMarkable and bring the handwriting back onto the board (for example "send this board to my tablet, I'll sketch on it"). Renders the board to PNG, sends it with remarkable_send, then reads the ink with remarkable_strokes and draws it onto the board at the frame's position and scale.
---

# Send a board to the reMarkable and bring the handwriting back

You need the `remarkable` MCP server and a canvas or whiteboard tool that can export a PNG and accepts SVG drawings. Prototyper's `scene_render` and `scene_draw` are the example used here. If `remarkable_status` says writes are off (read-only), say so and stop.

## Part 1: send the board

1. **Render the area.** Render the frame or region the user means as a PNG, for example `scene_render(workspaceId, target={frameId}, format="png")`. Note the area's world box: its `x`, `y`, width and height (`bounds` in the answer). You need it in part 2.
2. **Save the PNG** to a local file (or use a URL to it), named after the board.
3. **Send it.** `remarkable_send(source=<png path>, folder=<folder>, title=<title>)`. The image becomes a one-page PDF with the image's aspect ratio at full resolution. The result's `image` gives the pixel size. Keep the returned `id` and write it down for the user with the board box from step 1.
4. Tell the user the page is on the tablet after it syncs, and to write on it and say when they are done.

## Part 2: bring the handwriting back

1. **Read the ink.** `remarkable_strokes(id=<id>, page=1)`. The answer has `source_image` and `image_svg`: the ink in the image's pixels (`viewBox="0 0 W H"`), so it lines up with the PNG you sent. If `image_svg` is null (the local index was unavailable when it was sent), use `svg` instead: it is in PDF points over the whole page (`page_size`), which maps onto the image by `W / page_size[0]`.
2. **Work out position and scale.** The PNG covered the board box from part 1, so image pixel (px, py) is board point (box.x + px * box.width / W, box.y + py * box.height / H).
3. **Draw it.** `scene_draw(workspaceId, svg=<image_svg>, x=box.x, y=box.y, w=box.width)`. Then render the area (`scene_render`) and check that the strokes sit where they were written on the tablet, for example a circle around the shape the user circled. If the canvas fitted the drawn strokes rather than the whole `viewBox`, the strokes look shifted and scaled: draw again without `w`, scaling the paths yourself by `box.width / W`, or place it by the strokes' bounds.
4. **Restore colours and opacity.** For each drawn shape, in order of `groups`, set its stroke to the group's `stroke` hex and its opacity to `opacity` (highlighters 0.35).
5. **Report** what was drawn (the group count and pens) and where on the board.

The send cannot be undone (rm-mcp never deletes); the user removes the page on the tablet if it is unwanted.
