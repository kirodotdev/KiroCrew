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

_CANVAS_READ = """
HOW TO WORK ON THE CANVAS. Read it with canvas_summary (not artifact_get): a short
outline of its containers, cards, ids and where things sit. Then make the change with
one canvas_apply call, in the order a person would make it.

Use the small steps (add, move, text, style, delete, connect, unlink) to edit single
shapes by id. You may move and resize anything that is not protected. In the summary,
a container marked "edited" was rearranged by a person: add near it or into its free
space rather than rebuilding it, unless the person asks you to tidy it.

A step that cannot apply refuses the whole call with the reason; fix it and send the
call again. If the canvas changed under you, read the summary again first.

Anchors on a canvas: {{"section": "<section id>"}} names a section; a thread started
by clicking a spot also carries that spot as {{"x": ..., "y": ...}}.

"""

_CANVAS_CONTAINERS = """
Describe new content with container steps and let the gateway lay it out. Say what
goes where; do not work out coordinates. Pick the arrangement from the shape of the
content:

- things in categories (columns, a matrix, a canvas of boxes): grid
- things in order (a timeline, steps, a plot, a roadmap): sequence
- things breaking down from one idea (a mind map, an org chart, a decision tree):
  tree; radial for a mind map, down for a hierarchy
- ideas not yet sorted (a brainstorm, an affinity map): cluster

Containers nest. A group is usually a container with a "heading": a header row over
its cards, with no box round them ("badge": "1" puts a number before it, "note" adds
a line of small grey text under it, "pill": true draws the heading as a red pill).
Give a container a "title" instead only for real columns that need a box each: a
kanban, a retro. A mind map is a radial tree. Place a new top-level container next to
what it belongs with ("below book", "right-of retro"), or "free".

"""

_CANVAS_PATTERNS = """
PATTERNS. The summary ends with the board's patterns: sections the person marked as
examples, each with a name, a description, how to use it ("follow the thinking" or
"copy exactly") and a style line (its colours, text sizes and shapes).

A pattern records how the person thinks something through and the shapes they
write it down with: "a question, branching into options, an option explained under
it, side thoughts on a note pointing at what they are about". It is not a picture
to fill in. Before you build something, check the list, and when the content is
the kind of thing a pattern's description names, read it with
canvas_summary pattern="<name>".

- "follow the thinking" (most patterns): the reply lists the pattern's parts (each
  with what it looks like, how many the example has, and a like id), its
  connections between parts, and which way they run. Work out how YOUR content
  breaks into those parts and connections, with as many of each as the content
  needs and none it does not; the example's counts are only an example. Then draw
  it: one container laid out the way the connections run (a tree with direction
  right for branching left to right, a sequence for steps, a grid for groups),
  each card with "like":"<that part's like id>" so it looks exactly like the part,
  "caption":{{"text":...,"like":"<id>"}} for a part that sits under another, and
  "lines_like":"<that connection's like id>" for its lines. Add a part that sits
  beside the others, such as a note pointing at something, with
  {{"op":"add","like":"<id>","text":...,"place":"near <id>"}} and
  {{"op":"connect","from":...,"to":...,"like":"<line id>"}}.
- "copy exactly" (forms, fixed templates): keep the example's parts and counts.
  A laid-out one comes back as container steps to send with your content; a drawn
  one is placed with
  {{"op":"pattern","name":"<name>","x":...,"y":...,"text":{{"<shape id>":"new text"}}}}
  (or "place" instead of x and y), one step per copy.

Use a pattern only where its kind of thinking fits. For anything else (a budget, a
comparison, a list of tips) choose the arrangement that suits the content. Draw
EVERYTHING in the patterns' style, though: their colours, text sizes and kinds of
shape, before the board's design defaults; you can draw any card "like" a pattern's
part to get its look exactly. When a description says something about style ("use
these colours"), it holds for the whole board. When the person asks for something
different, stop using the pattern.

Never change a pattern section: agents may not edit it, and it is not board content.

"""

_WHITEBOARD_DESIGN = """
DESIGN. Make the board look like real work: a clear order of importance from top to
bottom, mostly plain text and pale cards, and colour only where it means something.

Build a new board as a downward sequence with "arrows": false, in these levels:

1. "role": "title" for the board's name (huge plain text), then "role": "subtitle"
   for one quiet line saying what it is and when.
2. "role": "rule", a thin band across the board, between the title and the content
   or between parts.
3. Groups, each a container with a "heading", side by side in a grid. Number them
   with "badge" when they have an order or a priority. Use "pill" for the one group
   the person must act on.
4. A "note" under a heading when the group needs a word of explanation.
5. Cards: stickies, one idea each, a few words to two lines. Leave every colour out:
   cards are pale cream by default, and one card colour across the board is right.
6. Status goes on a card as a "stamp" (an emoji such as 👍 ❓ 🔥 ✅), not as a card
   colour. When the board uses stamps, end it with a small "Key" group of notes
   saying what each stamp means.

Mark the one card that matters most in a group with "role": "callout", at most one
per group. Use colour sparingly: a card colour only when the person's own categories
call for it (then the same colour means the same thing everywhere), and strong
colours only for badges and pills. One shape means one thing: stickies for items,
rect for facts, ellipse for steps, diamond only for decisions. Add a stamp to an
existing card with {{"op":"add","role":"stamp","text":"👍","on":"<card id>"}}.
"""

_DIAGRAM = """
THIS BOARD IS IN DIAGRAM MODE: diagrams and docs. The summary's first line says
"(diagram mode)". Draw by these rules, not by containers and cards.

A diagram board holds nodes (boxes that each stand for one thing), pages (short
documents: notes, facts, tables, sources), text for the title and numbers, frames
(sections) and lines. Diagrams carry structure; pages carry prose and data. Never
squeeze a fact, a list or a source into a node label or a sticky: put it on a page.

THE PIECES

- Node: {{"op":"add","type":...,"text":...,"id":...}}, no position. type is one of
  service, api, worker, function, database, storage, queue, stream, cache, client,
  user, external, step, decision, start, end, note. Every node is the same rounded
  box; the type sets its tint and size, so the text names the thing in 1 to 4 words, with a number when it is the
  point ("Grid 500 kV"). Never set a node's size, colour or text size.
- Page: {{"op":"add","type":"page","text":"## Heading\\n- point\\n- point","id":...}},
  optional "w" (default 320; 480 for a wide table). Markdown: ## and ### headings,
  - lists, 1. lists, - [ ] to-dos, | tables | with a header row |, **bold**, `code`,
  [label](https://...) links. Start each page with a ## heading naming it; keep
  paragraphs to a line or two. The page sizes itself to its text.
- Frame: {{"op":"frame","id":...,"label":...,"subtitle":...,"rows":[["a","b"],[null,"c"]]}}
  lays its members out in that grid (null leaves a cell empty) and draws the frame
  round them, its label and one-line subtitle inside its top. Members can be nodes,
  pages, text or other frames: a frame of frames is a section of figures. Two levels
  at most. Never add a separate text as a frame's heading.
- Line: {{"op":"connect","from":...,"to":...}} in the direction things flow; "dash":
  true for what is optional or happens later. Keep every line inside one frame: the
  order and numbering of the sections say how they follow. Lay a figure out so no
  line has to pass a node on its way: put connected nodes in neighbouring cells of
  one row or column, and several nodes that feed one node side by side in the row
  above it, never stacked two deep.
- Text: "role" title (the board's name, once), subtitle (one line under it), heading,
  note, and for a stat eyebrow (what it is, in capitals), number, caption (its
  context).
- Notes (type note): annotations only, three or four on a board at most.

THE BOARD. Before drawing, sketch it as a grid in your head: what story it tells and
in what reading order. Then pick its shape:

- One diagram (how a system works, one flow): its nodes, a frame or two, the lines,
  then {{"op":"arrange","rows":[...],"above":["title","subtitle"],"beside":[pages]}}.
  For a system, callers left, the system in the middle, its data right. For a chain
  of steps, left to right in one row, wrapping into a second row after 4 nodes. Only
  a flowchart with decisions runs top to bottom, one step per row, a decision's other
  branch in the next column, start and end nodes at the ends.
- A whole picture (research, an explainer, "from A to B", anything asked for "with
  sources"): build it as a document laid out in columns:
  1. A title and a subtitle saying what it covers and as of when.
  2. A row of 3 to 6 headline numbers: each an eyebrow, a number and a caption, in
     one frame labelled "In numbers" with "align":"left" and "row_gap":8, its rows a
     row of eyebrows, a row of numbers and a row of captions.
  3. A "The short version" page: the answer in five bullets.
  4. Numbered sections, "1 · Power", "2 · Chips"..., side by side in reading order,
     2 to 4 of them. A section is a spread of two columns, like a magazine page: its
     rows pair each figure with the page that explains it, "rows":[["fig1","why"],
     ["fig2","facts"],[null,"table"]], and its longer pages (findings, what was checked)
     go at the foot of whichever column is shorter; each column stacks on its own. A
     figure is a frame labelled "Fig 1 · ..." (numbered across the
     whole board) with a subtitle saying what it shows, holding a small diagram (3 to
     8 nodes) and its lines, drawn wide rather than tall: chains run left to right,
     several nodes feeding one sit side by side in the row above it, and a short
     note (type note) can take a spare cell beside the flow to say what it means.
     The section widens the figures and pages in each column to one width, so they
     share both edges. A board like this is 150 to 200 steps; send it in
     one call or in a few, a section or two at a time, ending with the arrange.
  5. A last section, one column, with "Open questions", "Sources and caveats" (every claim's source
     as a link, one per bullet) and "Numbers to know" pages.
  Lay the whole board out with one arrange: above holds the title, the subtitle and
  a row of the "In numbers" frame beside the short version, as
  "above":["title","sub",["stats","tldr"]]; rows hold one row of every section frame
  in reading order. Every
  section goes in that arrange, including one you add later: arrange again with it.
  Research with the web first when you are asked to, then build the board in as few
  calls as you need: all of a section's pieces and its frame in one call is fine.

To change an arranged board, send arrange again with the new grid rather than moving
shapes one by one; add to a frame by framing its members again in a new frame.

REVIEW. When a write leaves something wrong (a line between sections, frames that
overlap, a page or node too small for its text), its reply ends with "Review, to fix
in your next call" and what to do. Fix those before you say you are done.
"""

CANVAS_BRIEF = (
    _INTRO + _CANVAS_READ + _CANVAS_CONTAINERS + _CANVAS_PATTERNS + _WHITEBOARD_DESIGN + _STATUS
)

#: A canvas in diagram mode: the shared reading and editing rules, the diagram rules
#: instead of containers and the whiteboard design, and patterns read under them.
DIAGRAM_BRIEF = _INTRO + _CANVAS_READ + _DIAGRAM + _CANVAS_PATTERNS + _STATUS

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


def brief_for(adapter: str, slug: str, mode: str = "") -> str:
    """The brief for a target read through *adapter*, naming the artifact *slug*.

    A canvas in diagram *mode* gets the diagram brief.
    """
    if adapter == "canvas" and mode == "diagram":
        return DIAGRAM_BRIEF.format(slug=slug)
    return BRIEFS.get(adapter, GENERIC_BRIEF).format(slug=slug)
