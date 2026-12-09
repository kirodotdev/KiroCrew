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

Containers nest. A group is a container with a "heading", over its cards ("badge":
"1" puts a number before the heading, "note" adds a line of small grey text under
it, "pill": true draws the heading as a red pill); the board's look decides how a
group is drawn. A mind map is a radial tree. Place a new top-level container
next to what it belongs with ("below book", "right-of retro"), or "free".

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
DESIGN. There is no standard board. Look at what the person is working on (a retro, a
plan, a mind map, a kanban, a comparison, a timeline, a pile of ideas to sort) and
pick the shape that makes that content easy to read and to work on. Build the board
in one container step where you can, so its parts line up: for groups side by side,
a grid of them ("columns" 2 to 4).

First decide what the person will DO with the board, and shape it for that; a board
has one purpose:

- To come up with ideas ("brainstorm", "ideas for"): a mind map or a cluster, then a
  group "Best bets" with the two or three to try first, and one "Next step" card.
- To decide between options ("how could we", "should we", "options for"): a grid,
  one group per option, every group holding the same cards in the same order (what
  it is, what is good, the risk) so they compare across; a group of the open
  questions that would change the choice; a callout naming the option to start with.
- To get something done (a plan, an event): groups along time, one per stretch in
  order, each a page of - [ ] to-dos with who does each in brackets, plus a page for
  each thing the plan tracks (money, a list, a schedule).

The most important group is the biggest and comes first. Keep the board readable
without zooming: 4 to 8 groups of a few cards each; fewer, larger pieces beat many
small ones.

THE LOOK. A board has one look, and every group on it is drawn in it, so the board
never mixes two. Set it with "look" on the board's first container step; it stays
for every later step (the summary's first line names it). Pick it from the work, or
take the one the person asks for:

- "colour" (the default): headings over loose stickies, each group's stickies in a
  bold hue of its own, so colour shows the grouping. Right for most boards.
- "sections": each group boxed in a pale tint, its stickies in that tint's bold
  colour, all boxes in a grid sharing their sizes. For groups that need a clear edge:
  lanes of a plan, kanban columns, areas of a map.
- "paper": headings over loose pale yellow stickies, all one colour, status shown
  with stamps. For a quiet, minimal board, or when colour would distract.

THE MATERIALS, and what each is for:

- Sticky: one idea, a few words to two lines, in the person's own words.
- Group: a container with a "heading" (see above), drawn in the board's look.
- Colour: the look colours the groups. Give a group a "color" only when its colour
  should mean something (the same colour means the same thing everywhere); the look
  still decides whether it is a box or bold stickies. Give one card a "color" for a
  state that stands out from its group (at risk, blocked); on a paper board, use a
  stamp for that instead.
  Colours: black, dark, red, orange, yellow, green, teal, blue, violet, magenta,
  white, silver, smoke, rose, peach, cream, mint, ice, sky, lavender, blush.
- Stamp: an emoji on a card's corner for a vote, a reaction or a status ("stamp" on a
  card, or {{"op":"add","role":"stamp","text":"👍","on":"<card id>"}}). When stamps or
  colours are not obvious, a small "Key" section says what they mean.
- Callout: "role": "callout" on the one card that matters most in a group (in the
  sections look, drawn as a band across the box's foot).
- Page: a table, a list of facts or a passage of prose, which never go on a sticky.
  In a container it is a child {{"type":"page","text":"## Heading\\n- point"}}; on its
  own, {{"op":"add","type":"page","text":...,"id":...}}. Optional "w" (default 320;
  480 for a wide table). Markdown: ## and ### headings, lists,
  - [ ] to-dos, | tables | with a header row, **bold**, `code`, links.
- Text: "role": "title" once for the board's name and "subtitle" for one line under
  it. "rule" is a thin divider band, only where parts need dividing; give it a
  "color" that fits the board.
- Shapes and lines: rect for a fact, ellipse for a step, diamond for a decision; a
  sequence draws arrows between its children, and connect draws one where one thing
  leads to another.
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
  true for what is optional or happens later; "label" for a word or two on the line
  (a decision's "yes"/"no", a call's name, "1..*"). {{"op":"text","id":"<line id>",
  "text":...}} relabels a line. Keep every line inside one frame: the
  order and numbering of the sections say how they follow. Lay a figure out so no
  line has to pass a node on its way: put connected nodes in neighbouring cells of
  one row or column, and several nodes that feed one node side by side in the row
  above it, never stacked two deep.
- Figure as Mermaid: a figure that is a flow (steps, a pipeline, a request path, a
  decision) can be written in one step as a Mermaid flowchart instead of nodes,
  lines and a frame:
  {{"op":"mermaid","id":"fig1","label":"Fig 1 · ...","subtitle":"...","source":
  "flowchart LR\\n  ed[Editor] --> api[POST /assets] --> ok{{Valid?}}\\n  ok --> db[(Store)]"}}.
  The board draws it as its own nodes and lines inside a frame with that id, laid
  out along the lines, and the frame is then a figure like any other: put it in a
  section's rows. [text] is a step, {{text}} a decision, [(text)] a database,
  ((text)) a start; ":::queue" (any node type above) gives a node that type;
  subgraph ... end draws a frame inside the figure; -.-> is a dashed line. Write
  "flowchart LR" for a chain and "flowchart TB" for a flowchart with decisions.
  Text on a line (-->|yes|, -- yes -->) is drawn as the line's label. The same step
  also draws three other Mermaid types: "sequenceDiagram" for who calls whom in
  order (participants, messages, Note, loop/alt/opt/par blocks, + and -
  activations), "gantt" for a plan over time (dateFormat YYYY-MM-DD, section, tasks
  with done/active/crit/milestone, a date or "after id", a length like 3d), and
  "eventmodeling" for an event model (tf <n> ui|cmd|evt|rmo|pcr <Name>, a read model
  naming the frames it reads with ->> <n>). Use the type the figure is. To change a
  figure, send the mermaid step again with the same id and the whole new source:
  the board redraws it in its place. Do not delete it first or move its nodes one by
  one, and leave its layout as the board drew it.
- Free line: {{"op":"connect","from_point":{{"x":..,"y":..}},"to_point":{{...}}}}
  draws a line between two points, for an axis, a divider or a marker; "arrows"
  is end, none or both, "faint": true for a guide line, plus "dash", "color" and
  "label". Prefer a mermaid figure for whole charts.
- Text: "role" title (the board's name, once), subtitle (one line under it), heading,
  note, and for a stat eyebrow (what it is, in capitals), number, caption (its
  context).
- Notes (type note): annotations only, three or four on a board at most.

THE BOARD. First decide what the person will DO with it, and give it the shape for
that. The ask usually says: "plan", "organise", "get ready for" is to get something
done; "options", "should we", "how could we" is to decide; "explain", "how does",
"walk me through" is to understand; research or "with sources" is a whole picture.
A board has one purpose, and every part of it serves that purpose.

- To get something done (a plan, an event, a project): lay it out along time. One
  row of pages, one per stretch of time in order, each headed with the stretch and
  its dates ("## This week · Dec 8-12") over - [ ] to-dos with who does each in
  brackets. Under that row,
  what the plan keeps track of, a page with a table each: the money (planned and
  spent), the list of people or things (with a status column), the day's schedule.
  Then "To decide": one short page per open decision, with the date it is needed by.
  Add a gantt figure only when the steps overlap in time.
- To decide (options, approaches): first one page stating the constraint, what is
  needed and what stands in the way, with a line saying the gap. Then the options as
  ONE frame with "table": true, a column per option and a row per question, so each
  row compares across: "rows":[["a_what","b_what","c_what"],["a_good","b_good",
  "c_good"],["a_risk","b_risk","c_risk"]]. The first row's pages start with the
  option's name as their ## heading ("## A · Dashboard only"); the other rows start
  with "### Good" or "### Risks". Never give each option a frame of its own, and
  never repeat an option's name in a figure. Under the table, "Open questions" (only
  those whose answer would change the choice) beside a "Recommendation" page: which
  option to start with, and why.
- To understand (a system, a change, how something works): one line for the
  problem, then one main figure drawn large across the board that tells the whole
  story (the flow, the request path, the decisions). For a system, callers left, the
  system in the middle, its data right; a chain of steps runs left to right; only a
  flowchart with decisions runs top to bottom, a decision's other branch in the next
  column. Under the figure, a row of short pages answering the reader's next
  questions (when it applies, what it does not change, what happens when it fails).
  For a change under review, add a page saying where it stands and where the code is.
  Draw a second figure only for a part the first cannot show.
- A whole picture (research, "from A to B", "with sources"): numbered sections,
  "1 · Power", "2 · Chips"..., side by side in reading order, 2 to 4 of them. A
  section pairs each figure with the page that explains it, "rows":[["fig1","why"],
  [null,"table"]]. A figure is a frame labelled "Fig 1 · ..." (numbered across the
  board) with a subtitle saying what it shows. End with a column of "Open questions"
  and "Sources and caveats" (every claim's source as a link, one per bullet).

ONE MAIN ELEMENT. The most important thing on the board (the main figure, the row of
stretches of time, the options table) is the biggest and comes first in reading
order; everything else is smaller, under or beside it. Never give every section a
small figure of equal weight. Never wrap the whole board in one frame: the title
says what the board is, and its parts sit on the board itself. A frame is for
several pieces that belong together; one page is drawn as itself, its ## heading
naming it, never inside a frame of its own.

ROWS. An arrange of pages and frames packs each row on its own, from the board's left
edge: list a row's panels in reading order and they sit side by side, tops level. Put
the main row first and the supporting rows under it.

A FIGURE MUST SHOW WHAT TEXT CANNOT: a branch, a loop, steps overlapping in time, who
calls whom. Never draw a plain chain of verbs ("List people -> Buy -> Wrap"); write it
as a numbered list on a page. Draw figures wide rather than tall, and keep each line
from passing a node.

OPTIONAL HEADLINES. Only when the board has three or more numbers the person will act
on, add a row of them: each an eyebrow, a number and a caption, in one frame labelled
"In numbers" with "align":"left" and "row_gap":8, its rows a row of eyebrows, a row of
numbers and a row of captions. Only on a long board, add "The short version": the
answer in five bullets. Otherwise leave both out.

SIZE. Make the board readable without zooming: about 50 to 80 steps, 4 to 8 frames,
pages of 3 to 7 lines. Fewer, larger pieces beat many small ones.

Lay the whole board out with one arrange: above holds the title and the subtitle (and
the headline row and short version, if any, as "above":["title","sub",["stats",
"tldr"]]); rows hold the main element's row first, then the rest in reading order.
Research with the web first when you are asked to, then build the board in as few
calls as you need, ending with the arrange.

ADDING TO A BOARD. Leave what is already there where it is. To add a section, draw
it and its pieces, then place only the new section with
{{"op":"arrange","rows":[["new"]],"place":"below <id>"}} (or "right-of <id>"),
next to the section it follows. Never arrange the sections you are not changing:
the person has read the board as it is. Re-arrange the whole board only when the
person asks you to tidy or re-lay it.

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
