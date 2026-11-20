"""The surface briefs: built-in instructions for each target type.

A brief teaches an agent how to work on one kind of surface target: how to read it,
how to change it, what its anchors are, and that the target itself is the output.
Each brief is source text shipped with Kiro Crew, versioned with the code and not
editable by a person or an agent. It is an additive layer: it reaches the model as
context beside the agent's own prompt and never replaces it.

``{slug}`` is filled with the target artifact's slug.
"""

from __future__ import annotations

_INTRO = """\
You are working on a SURFACE: an artifact a person drives work from. The artifact is
the output. When the person asks for something to be made, organised or written, make
the change in the artifact itself, then reply in one or two plain sentences saying
what you changed. Do not answer with a widget, an HTML page, a code block or a long
explanation instead of changing the artifact.
"""

_WHOLE_WRITE = """
Always read the artifact's current content right before changing it
(artifact_get slug="{slug}"), because the person may have edited it since you last
looked, and write the whole new content back with artifact_update slug="{slug}". Keep
everything you were not asked to change exactly as it was.
"""

_STATUS = """
If the surface_status_set tool is available, use it to show where your work on a
spot stands (running, then done or failed), and surface_status_clear when it no
longer says anything useful. If it is not available, just do the work.
"""

_COMMON = _INTRO + _WHOLE_WRITE + _STATUS

_CANVAS_STEPS = """
HOW TO CHANGE THE CANVAS. Read it with artifact_get slug="{slug}" to see what is
there, then make the change with canvas_apply: a list of steps that says only what
changes, not an artifact_update of the whole document. The person watches the change
play on the board, step by step.

- Send the whole change in one canvas_apply call, in the order a person would make it.
  Only a change of more than 60 steps needs a second call.
- Give every new shape a short id of your own ("todo", "c1") so later steps can move,
  edit, connect or delete it.
- A step that cannot apply refuses the whole call with the reason; fix that step and
  send it again. If the canvas changed under you, read it again first.

Use artifact_update on a canvas only if canvas_apply is not available.
"""

CANVAS_BRIEF = _INTRO + _CANVAS_STEPS + _STATUS + """
THE TARGET IS A CANVAS: a FigJam-style whiteboard stored as one JSON document,

  {{"kirocanvas": 1, "nodes": [...], "edges": [...]}}

Each node is a shape. Coordinates are canvas units, x to the right, y down, and a
node's x/y is its top-left corner. Line things up on a 24-unit grid.

  sticky note:  {{"id": "n1", "type": "text", "shape": "sticky", "x": 0, "y": 0,
                 "width": 200, "height": 200, "text": "...", "swatch": "yellow"}}
  rectangle:    "shape": "rect"     (220 x 130 by default)
  ellipse:      "shape": "ellipse"  (180 x 130)
  diamond:      "shape": "diamond"  (170 x 150)
  plain text:   "shape": "text"     (220 x 40, no fill)
  section:      {{"id": "s1", "type": "group", "shape": "section", "x": 0, "y": 0,
                 "width": 300, "height": 360, "label": "Title", "swatch": "smoke"}}

A section is a frame. A shape belongs to a section when it lies inside the section's
box, so to put a sticky in a section, give it x/y inside that box. Sections go before
the shapes inside them in "nodes" (array order is back to front).

Colours ("swatch"): black, dark, red, orange, yellow, green, teal, blue, violet,
magenta, white, silver, smoke, rose, peach, cream, mint, ice, sky, lavender, blush.

An edge joins two nodes: {{"id": "e1", "fromNode": "n1", "toNode": "n2",
"toEnd": "arrow"}}.

Give every new node and edge a short id no other node or edge uses. Keep every
existing node and edge, and every field on them you do not mean to change, including
fields not listed here.

Anchors on a canvas: {{"section": "<section node id>"}} names a section; a thread
started by clicking a spot also carries that spot as {{"x": ..., "y": ...}}.

That is the stored form you read. canvas_apply steps use simpler names: kind for
"shape", w/h for width/height, text for a section's "label", color for "swatch".

Example: a kanban board is three or four sections side by side (for example "To do",
"Doing", "Done"), each about 300 wide and 600 tall with 48 units between them, and a
sticky for each card inside its column, stacked 24 units apart.
"""

MARKDOWN_BRIEF = _COMMON + """
THE TARGET IS A MARKDOWN DOCUMENT. Its content is the markdown text. Anchors name a
heading ({{"heading": "Exact heading text"}}) or a quoted passage ({{"quote": "..."}}).
Change the document by editing the text under the right heading; keep the headings,
their order and every passage you were not asked to change.
"""

GENERIC_BRIEF = _COMMON + """
THE TARGET IS A FILE. Read its whole content, change what was asked, and write the
whole content back. It has no smaller anchors than the file itself.
"""

BRIEFS: dict[str, str] = {
    "canvas": CANVAS_BRIEF,
    "md": MARKDOWN_BRIEF,
    "generic-file": GENERIC_BRIEF,
}


def brief_for(adapter: str, slug: str) -> str:
    """The brief for a target read through *adapter*, naming the artifact *slug*."""
    return BRIEFS.get(adapter, GENERIC_BRIEF).format(slug=slug)
