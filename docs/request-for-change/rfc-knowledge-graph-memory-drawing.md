---
title: The Knowledge graph is drawn with the Memory graph's parts
summary: "Answers [#53259](https://github.com/kirodotdev/KiroCrew/issues/53259). Acceptance is recorded by a maintainer's approval of the PR that sets this row; section 11 records what [#53343](https://github.com/kirodotdev/KiroCrew/pull/53343), not merged yet, shows. Verified at `c97315ecdd`: the Knowledge page's Graph View (`pages/knowledge/KnowledgeGraph.tsx`) draws with sigma, names inside the canvas and its own Physics and Recenter controls. Proposes drawing it with the Memory graph's parts (cosmos.gl, `placeLabels`, `GraphViewControls`, `GraphPeek`, the side panel) on the Knowledge data, and naming each document of a tapped entity by its file. Built in one implementation pull request at the same time."
status: accepted
author: kirocrew agent session, directed by the repository owner
created: 2026-12-15
last-audited: 2026-12-15
audited-at: c97315ecdd
doc-pr: 53339
implementation-prs: [53343]
tracking-issues: [53259]
supersedes: []
superseded-by: []
---

# RFC: The Knowledge graph is drawn with the Memory graph's parts

- Status: accepted. A maintainer's approval of the PR that set this status records
  the acceptance; section 11 lists what the implementation shows. Drafted
  2026-12-15: the product owner asked for it on that day, from a phone
  screenshot of Customize > Knowledge > Graph View, and agreed to the direction
  this document writes down: reuse the Memory page graph's drawing, keep the
  Knowledge data. Claims about today's code were checked at `c97315ecdd` (main).
- Tracking: [#53259](https://github.com/kirodotdev/KiroCrew/issues/53259).
- Implementation: [#53343](https://github.com/kirodotdev/KiroCrew/pull/53343), one PR
  against main, built at the same time as this document.

## 1. Summary

The Knowledge page's Graph View draws the library's entities with sigma.js.
The Memory page's Graph tab draws memories with cosmos.gl and a set of parts
around it: names placed over the canvas so none overlap, fit and zoom buttons,
one gesture model for mouse, trackpad and touch, and a tapped item's detail as a
panel on a wide screen or a small card plus a sheet on a phone.

This RFC moves the Knowledge graph onto those parts. Its data does not change
shape: the top entities by links from `GET /api/knowledge/graph`, and the
documents that mention an entity from
`GET /api/knowledge/entities/by-name/{name}/items`, which now also names each
document's file.

## 2. Motivation

At `c97315ecdd`, `website/src/pages/knowledge/KnowledgeGraph.tsx`:

- draws names inside the WebGL canvas (`renderLabels`, `labelRenderedSizeThreshold: 8`,
  `labelSize: 11`). Sigma shows a name only for a dot above the size cut and does
  not keep names apart, so on a phone most names are missing and the rest overlap;
- on a tap, calls `onSelectEntity`, and `pages/knowledge/index.tsx` puts the list of
  "Items mentioning" below the 500 px canvas. On a phone that list is off screen,
  and each row shows only the chunk's title, not the file it came from;
- has its own controls (Recenter, a Physics toggle that runs a ForceAtlas2 worker
  for up to 8 s) and its own look (flat dots coloured by entity type, a vignette),
  none of which the Memory graph has. One product, two graph languages.

## 3. Goals

1. On a phone, the names on the graph can be read, and none overlap.
2. A tap on an entity lists the documents that mention it, in view, each naming its
   file and source and opening that document.
3. The same look and motion as the Memory page graph, in dark and light, on a phone
   and a desktop.
4. No slower than today to first frame, and no lower frame rate while panning, at
   the 200 entities the page reads (section 8).

## 4. Non-goals

- Memory-only features: box select, copy to another bot, pinning, search lighting,
  memory-kind marks or words. Knowledge shows documents and sources, never memories.
- A server-side layout or tiles. The page reads at most 200 entities; a layout in
  the browser is fast at that size (section 8).
- Per-bot Knowledge sources. That is its own work item; this graph reads whatever
  the Knowledge API returns for the caller, so it follows that rule once it lands.
- Changing how ingest merges entities (section 10).

## 5. Design

### 5.1 What is reused and what is kept

| Part | From | Used here as |
|---|---|---|
| Canvas | cosmos.gl, set up as `MemoryGraphTab` does (no simulation, its own zoom off, curved links) | the entity dots and their links |
| Camera | `graphView` (`View`, `fitBox`, `zoomTo`, `panBy`), `zoomFloor`, `silenceCosmosZoom` | the same pan and zoom maths and the same zoom floor |
| Gestures | `attachGraphGestures` | wheel and trackpad pan, pinch and Ctrl-wheel zoom, one-finger pan, two-finger pinch |
| Names | `placeLabels`, `GraphLabels` / `GraphLabel` | names beside their dots, never overlapping, kept off the zoom buttons |
| Colour | `topicColors`, `mixInto`, `SELECTION_DIM_SHARE` | each Louvain group takes a hue; outside an open entity, dots fade |
| Controls | `GraphViewControls` (its `select` switch becomes optional) | fit, zoom in and zoom out, with the touch sizes |
| Phone detail | `GraphPeek` and `Modal` | the tapped entity's card over the header box, Details opens the full list |
| Desktop detail | `MemoryGraphDetail`'s `PANEL_PX` panel position | the list of documents at the graph's right edge |

Kept from Knowledge: the data endpoints, the source filter, the counts line, and
entity type, now shown as a shape (circle, square, triangle, diamond) with a
legend of shapes. Removed: the Physics toggle and Recenter (Fit replaces it).

### 5.2 Layout

`knowledgeGraphLayout.ts` runs once per read: Louvain groups the entities, each group
starts on its own point of a ring, and a synchronous ForceAtlas2 pass (linLog,
Barnes-Hut, the same settings the sigma view used) pulls them apart. The places are
scaled into one frame centred on 0 (±1000) so the Memory graph's view maths applies
unchanged. Nothing moves after the first frame, as on the Memory graph.

### 5.3 Opening an entity

A tap (or a pick from the search box's entity list) opens the entity. It and its
neighbours keep their colour and their names, and its links are lit; everything
else fades. On a wide screen the list sits in a panel at the right, left of the zoom
buttons, and the camera moves the entity into the free part when the panel would
cover it. On a phone a card covers the header box above the canvas (the box keeps
that height whether or not a card is open, so the canvas never moves), with the
first files; Details opens a sheet with the full list. Escape, the close button and
a tap on empty canvas close it.

Each document row leads with its file name, then `source · passage title`, so a row
reads as a document. To give it the file, the entity items endpoint now attaches
`_file_path` with the same helper the List View uses (`_attach_file_paths`). A
document with no file (pasted text) is named by its title.

### 5.4 When the canvas cannot start

A browser without WebGL shows one line in the canvas's place, "This browser can't
draw the graph. List View still finds your documents.", and keeps the header.

## 6. Migration plan

One phase, one PR: the Graph View switches to the new drawing. Exit criteria: the
tests in `KnowledgeGraphCoverage.test.tsx` and `KnowledgeGraph.loadError.test.tsx`
pass; stills on a phone and a desktop in dark and light show readable names and the
open entity's list; the numbers in section 8 hold.

## 7. Backward compatibility

The two endpoints keep their shape; the items endpoint gains one optional field.
The page keeps addressing entities by name. `sigma` stays in `package.json` with no
importer left; dropping it is a follow-up.

## 8. Measurements

Measured 2026-12-15 on a 48-core Linux cloud desktop, headless Chromium with
SwiftShader (software WebGL, no GPU), the dashboard served by the Vite dev server
for both builds, the same synthetic graph answered for `/api/knowledge/graph`, dark
theme. Before is main `c97315ecdd` (sigma); after is the implementation PR's head then, `66dc0548a0`.
Desktop is a 1280 x 900 viewport, phone a 390 x 844 touch viewport at 2x. Render is
from the press on the Graph View tab to two frames after the canvas and its names
are up; pan is frames per second while a mouse drag pans the graph for about two
seconds. Each cell is the median of three fresh page loads. The host's load average
was 14 to 20 during the runs.

| Entities | Viewport | Render, before | Render, after | Pan fps, before | Pan fps, after |
|---|---|---|---|---|---|
| 200 | desktop | 759 ms | 777 ms | 58 | 56 |
| 200 | phone | 574 ms | 751 ms | 60 | 60 |
| 2000 | desktop | 1706 ms | 2438 ms | 34 | 45 |
| 2000 | phone | 1389 ms | 1943 ms | 17 | 46 |

At 200 entities panning holds 60 fps on a phone and drops 2 fps on a desktop
(58 → 56); at 2000 it is faster on both. The first frame
is slower: about the same on a desktop at 200, 177 ms slower on a phone at 200, and
0.5 to 0.7 s slower at 2000. My guess, not yet profiled: starting cosmos.gl's WebGL
device and its lazy chunk, which sigma does not have, plus measuring every name for
placement. On that head goal 4's first-frame half is not met on a phone; section
8.1 re-measures it on the head the PR now has.

### 8.1 Re-measured on `009379b408`

Measured 2026-12-18, 12:15 to 12:28 UTC, on #53343's head `009379b408` against main
`c97315ecdd`, both builds in the same run on a 32-vCPU Linux cloud desktop, with the
method above: headless Chromium with SwiftShader, the Vite dev server, dark theme,
1280 x 900 desktop and 390 x 844 phone at 2x. The synthetic graph has the six
extracted types and about 1.5 links per entity; render runs from the press on the
Graph View tab to two frames after the canvas (and, after, its names) are up; pan
is frames per second during a two-second circular mouse drag. Each cell is the
median of six fresh page loads over two passes, after one warm-up load that is
dropped. The host's one-minute load was 12 to 15 at each start and under 18
throughout. Absolute numbers differ from the 12-15 table (a different graph and
drag), so compare within this table only.

| Entities | Viewport | Render, before | Render, after | Pan fps, before | Pan fps, after |
|---|---|---|---|---|---|
| 200 | desktop | 558 ms | 550 ms | 58 | 58 |
| 200 | phone | 574 ms | 454 ms | 54 | 60 |
| 2000 | desktop | 1247 ms | 1377 ms | 11 | 18 |
| 2000 | phone | 1224 ms | 1148 ms | 9 | 22 |

At the 200 entities the page reads, goal 4 is met on `009379b408`: the first frame
is no slower (8 ms faster on a desktop, 120 ms on a phone) and panning holds the
frame rate (58 → 58 fps on a desktop, 54 → 60 on a phone). At 2000 panning is
faster on both, and the first frame is 130 ms slower on a desktop and 76 ms faster
on a phone.

## 9. Security considerations

The one backend change adds a field to an owner-gated route
(`get_entity_items`, `require_owner_for_dashboard_caller`) and computes it from the
same rows `GET /api/knowledge/items` already labels for the same caller. No new
route, listener or permission.

## 10. Open questions

1. **Duplicate entities that differ by a space (`Kiro Crew` and `KiroCrew`).** Seen
   as two nodes on a real library. `entity_resolution.py` does not merge them, and
   that is the rule as designed, not a bug: the canonical match (`resolve_entity`,
   tier 1) compares the stored name under SQLite's `LOWER()`, so a space makes a
   different name, and alias merging (`alias_merge_allowed`) only joins names in
   disjoint scripts, while both of these are Latin. A rule that also joins Latin
   names longer than four letters, of the same type, that match once spaces and
   punctuation are ignored would merge this pair; it could also join two things that
   only spell alike. This RFC changes nothing there and asks whether such a rule
   should exist.
2. Should the graph read more than 200 entities? At 2000 the browser layout costs
   the time in section 8; beyond that a server layout like the Memory graph's would
   be needed.
3. Is a first frame about 180 ms later on a phone at 200 entities acceptable for
   readable names and a usable tap, or should the implementation be profiled and the
   start made cheaper (for example, loading cosmos.gl's chunk when the Knowledge page
   opens instead of when its Graph View tab does) before it merges?

## 11. Results from the implementation PR

[#53343](https://github.com/kirodotdev/KiroCrew/pull/53343) builds sections 5.1
to 5.4. What it shows, read from its description and tests at head `009379b408`:

| Goal | What #53343 shows |
|---|---|
| 1. Names a person can read | Names wrap over two lines and none overlap on 390 px and 1280 px, dark and light. A name with no break that fits (Chinese, Japanese, a long identifier) is broken by character, its second line ending in "…". |
| 2. A tap lists the entity's documents | Phone: a small card under the source filter, whose Details opens a sheet. Desktop: the side panel, with the graph fitted left of it. Each row leads with the file name, then `source · passage title`, and opens that document in List View. The list also shows while the graph loads, and for an entity the graph does not draw. |
| 3. The Memory graph's look and motion | It uses the Memory graph's canvas setup, names, fit and zoom controls, gestures, card and panel. Each extracted entity type has its own shape. Physics and Recenter are gone; Fit replaces Recenter. |
| 4. No slower to first frame or pan | Met at 200 entities, re-measured on `009379b408` (section 8.1): first frame 558 → 550 ms desktop, 574 → 454 ms phone; pan 58 → 58 fps desktop, 54 → 60 fps phone. At 2000: pan higher on both (11 → 18, 9 → 22 fps), first frame 1247 → 1377 ms desktop, 1224 → 1148 ms phone. The 12-15 run on `66dc0548a0` (section 8) had missed both halves. |

Bundle (`vite build --mode analyze`): first load stays at 6.87 MB, and the
KnowledgeGraph lazy chunk drops from 628 KB to 564 KB; the size gates pass.

Known limits at that head: on a desktop canvas narrower than about 570 px the
panel covers most of it, so an opened entity can sit under it; a name with no room
beside its mark (for example at the screen edge) is not drawn, as for every name.

Stills, after, taken 2026-12-18 on #53343 head `009379b408` (the same head as
section 8.1), on a small synthetic graph of 37 entities with "Kiro Crew" opened:

- Phone, an entity opened, dark: ![phone dark entity](https://github.com/user-attachments/assets/8b371aab-086e-4d43-8986-47d706c3d94e)
- Phone, Details sheet, dark: ![phone dark documents sheet](https://github.com/user-attachments/assets/581d1683-d2ef-430a-91b5-8f92f735f72a)
- Desktop, an entity opened, dark: ![desktop dark entity](https://github.com/user-attachments/assets/c7ed78a8-eb86-4f0c-afe4-885012945330)
- Desktop, an entity opened, light: ![desktop light entity](https://github.com/user-attachments/assets/6d4fc8d0-a128-4b50-8e51-68905a4a0120)

Accepting this RFC answers open question 3: on `009379b408` the first frame at 200
entities is no later than before (section 8.1), so no start-up profiling is needed
before #53343 merges. The 130 ms later desktop first frame at 2000 entities is
accepted; the page reads 200. Open questions 1 and 2 stay open.
