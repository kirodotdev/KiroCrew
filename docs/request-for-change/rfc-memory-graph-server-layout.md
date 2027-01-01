---
title: Memory graph -- lay out every memory on the server, draw it with cosmos.gl
summary: "The server lays out every memory of a store once and keeps the layout in a file beside the store, so the Memory graph shows all memories and not a sample. Partly on main since [#42948](https://github.com/kirodotdev/KiroCrew/pull/42948)."
status: partial
author: buluoray
created: 2026-11-26
last-audited: 2026-11-26
audited-at: fa33c7d2fd
doc-pr: 42947
implementation-prs: [42948, 46993, 43848, 45555, 47741, 47816, 47962, 48212]
tracking-issues: [42180]
supersedes: []
superseded-by: []
---

# RFC: Memory graph, laid out on the server

**Status:** partial. Accepted at team review, 2026-11-26 (maintainer Ray Xu),
with the memory page and search redesign it belongs to
([#43002](https://github.com/kirodotdev/KiroCrew/pull/43002)). The document
merged in [#42947](https://github.com/kirodotdev/KiroCrew/pull/42947). It
accepts two things: a new file on disk next to each memory store, and a new
frontend dependency (cosmos.gl, §5.6). §5.7 says what the graph shows and what
it no longer shows, and §12 records the decisions made while building it. The
build, [#42948](https://github.com/kirodotdev/KiroCrew/pull/42948), merged on
2026-12-02, and the gateway now builds the layout before the graph is first
opened. Every main-side reference below was read at
`3e1a8a99cd`; this revision was checked against `fa33c7d2fd`. The parts marked
*Proposed* below are in open pull requests, each named where it is described
(#46993, #43848, #45555, #47741, #47816, #47962, #48212); until they merge, main
serves the GET routes of #42948, reconciles inside the read, and reads an open
Graph tab again every 10 minutes.

## 1. Summary

The Memory page's graph shows a sample. The server reads at most 200 facts and
200 lessons (`GRAPH_SEMANTIC_LIMIT`, `GRAPH_LESSON_LIMIT` in
`dashboard/handlers/memory_graph.py`), the browser lays them out with a force
simulation, and a note says only part of memory is shown. On a store of 23,010
memories the graph draws 759.

This RFC proposes:

- **Lay out every memory once, on the server.** The result goes in a derived
  file, `graph_layout.sqlite`, next to each store's database.
- **Keep the file current by placing each new or changed row.** Nothing else
  moves. A full rebuild runs in the background when drift is large.
- **Draw memories at every zoom.** *Proposed in #46993.* There is no cluster stage: the browser reads
  the whole store into one picture and draws one dot per memory at every zoom,
  the kinds in view and around it. The overview supplies the topic names and
  geometry; the browser colours the dots and draws no filled topic disc under
  them (topic links stay). Search and box select run on the server over every
  node. This replaced "zoomed out, the server sends clusters" on 2026-12-03,
  after Ray's finding on a real 22k store: the discs carried no meaning for him,
  and while vectors were being filled they hid the dots through two zoom-ins,
  because every store change threw the arrived pages away.

  First measured while dots were still drawn tile by tile as each read landed
  (a pod, a synthetic store, phone viewport 390 x 844, headless Chromium with
  software WebGL, loopback, so the frame times show the tab's own work, not a
  phone's GPU; load is the host's 1-minute load average):

  | store | far view: first dots / all dots | frame p95: one-finger pan / zoom | host load |
  |---|---|---|---|
  | 23,015 memories | 345 ms / 1,095 ms | 66.6 ms / 16.8 ms (median 16.7 ms in both) | 16 to 21 |

  *Proposed in #47741:* the stored picture below replaced the tile-by-tile drawing: a read now shows
  once all of its tiles have landed.
- **Place rows with no vector by their tags.**
- **Draw with cosmos.gl 3.x** instead of sigma 3, in a lazy chunk. On an NVIDIA
  T4 it spends about 0.7 ms per frame against sigma's 6.2 ms at 23k, which is
  the headroom phones and larger stores need (§5.6).

## 2. What main had before this RFC

- `GET /api/memory/graph` returns up to 200 facts, 200 lessons, 14 days of
  history, preferences and project lines, with edges by project name.
- `website/src/pages/overview/MemoryGraphTab.tsx` lays them out in the browser
  (d3-force) and draws with sigma 3.0.2 + graphology 0.26.0.
- Nothing about the graph is stored on disk.

## 3. Goals

- The graph shows every memory in a store: the global store and each bot's.
- Search, filters and box select cover every node, loaded on screen or not.
- A dense view pans smoothly on machines without a GPU (cloud desktops, VMs,
  phones).
- New memories appear in the right neighbourhood at once, with no full
  relayout.

## 4. Non-goals

- A 3D view.
- Dense similarity edges. The graph draws a few thin links between similar
  memories, under the rules in §12; it never draws every pair above a floor.
- Any change to recall, ranking or what is stored in memory.
- New Python dependencies.

## 5. Design

### 5.1 The layout file

There is one `graph_layout.sqlite` beside each store's `memory.db`. It is a
derived cache. It holds:

- for each memory: x, y, cluster id, recall weight, how it was placed (vector,
  tags or band) and its tokens;
- for each cluster: x, y, radius, count, and its 64-dim centre and 2-axis map;
- the PCA basis (1024 × 64), token positions, and a `meta` row with the
  version, row count, embedding width and incremental count.

It never holds memory text. A missing or corrupt file, or one with an older
`version`, is rebuilt and never read. Deleting it loses nothing.

Size, measured on copies: 5.3 MB for the global store (23k rows), 3.5 MB for a
bot store of 14.7k rows, and 10.5 MB for a synthetic store of 100k rows.

### 5.2 Full build

The build runs in a child process with every BLAS thread variable set to 1. On
a busy 32-core host, numpy's default thread pool made a 23k build 300 times
slower. The child reads the store read-only (it runs in WAL mode):

1. A streaming PCA projects each embedding to 64 dims, in two passes of 1024
   rows each.
2. k-means groups the rows into `2 × √(n/2)` clusters, classical MDS places
   the cluster centres, and a push step removes overlaps.
3. Each cluster spreads its rows over a disc with its own 2-axis PCA. That map
   is kept, so new rows go through it.
4. Rows with no vector are placed by tags (§5.4).

The build took 2.2 s with 109 MB peak RAM on the global copy (23k), and 9.8 s
with 142 MB on the synthetic 100k store. The gateway swaps the finished file
in with one `os.replace`, and the old file serves until then.

**Why our own build, and not UMAP, PaCMAP or openTSNE.** All were measured on
the same store copies and input. Quality is on a 2,000-row sample against the
1024-dim vectors.

| Method | Build at 23k | Peak RAM at 100k | Neighbour cos@10, global / slack | kNN@10, global / slack | New dependencies |
|---|---|---|---|---|---|
| **ours** (PCA-64, k ×2) | **0.6 s** | **178 MB** | **0.649 / 0.671** | **0.235 / 0.265** | **none** |
| PaCMAP 0.9.1 | 7.7 s | 497 MB | 0.592 / 0.629 | 0.179 / 0.210 | faiss-cpu, numba, llvmlite, scikit-learn: about 440 MB |
| UMAP (umap-learn 0.6.0), PCA-50 | 44 s | 688 MB | — | 0.215 / 0.264 | numba, llvmlite, scipy, scikit-learn, pynndescent: about 370 MB |
| openTSNE 1.0.4 | 61 s | 900 MB | — | 0.166 / 0.226 | scipy, scikit-learn: about 170 MB; no Linux arm64 or Windows arm64 wheel |

Build time here excludes the store read. numba 0.63 and later ship no macOS
Intel wheel. The full comparison, with the method, the sources and topic purity
on labelled stores, is section 11 of the design doc that the build PR links.

The mature products split the same way:

- Apple's Embedding Atlas uses UMAP, ported to WebAssembly
  ([algorithms](https://apple.github.io/embedding-atlas/algorithms.html)).
- Nomic Atlas uses UMAP below 50,000 points and its own projection above that
  ([docs](https://docs.nomic.ai/atlas/models/dimensionality-reduction)).

The layout file does not depend on the method. A later build could switch to
UMAP or PaCMAP and change nothing else.

### 5.3 Keeping it current

`place()` puts a new or changed row where a full build would:

- a row with a vector goes through its nearest cluster's map;
- a row without one goes by its tags (§5.4);
- otherwise it goes on the band.

No other row moves. Placing a row takes about 10 ms at 23k and 12 ms at 100k.
This is an out-of-sample extension, as in
[Hägele & Weiskopf 2024](https://arxiv.org/html/2408.04129v1). On the global
copy, rows held out of the build and then placed scored kNN@10 0.114, against
0.125 for UMAP's `transform()`, in 1/30 of the time.

No memory write path calls into the graph, so a graph failure can never fail
a write. *Proposed in #47816 (main reconciles inside the read):* a graph read answers from a usable file as it is and, when the
store changed since the last look (its files' stamps, then its revision), asks
one background pass per store to bring the file up to date; the read never waits
for it, and a progress poll asks for none. A Refresh asks the server to reconcile
and waits for that pass up to 60 s; past that it shows the file as it is. The
pass compares every live row's id and the first 16 bytes of its vector with the file
inside SQLite (the store attached read-only), places the rows the file lacks and
the rows whose vector appeared or changed (the embedding backfill) in batches of
512, and removes the rows that were forgotten. Measured on a synthetic store of
26,679 memories beside a file built at 23,015: the first read after a restart was
2,106 ms inside the read before, and is about 1 ms now with the catch-up after it.
When nothing changed, the look is one `stat` per file. A full rebuild starts in the
background when more than 20% of rows were placed incrementally (held while
the store is still embedding, until it has been quiet for 120 s), or when the
embedding width changes.

### 5.4 Rows with no vector

On copies made 2026-11-25:

| Store | Rows without a vector |
|---|---|
| global | 0 of 23,010 |
| slack bot | 9,746 of 14,707 (66%) |
| kiro-crew-rust bot | 81 of 7,766 |

Such a row is placed in these steps, best signal first:

1. **Tags.** It goes to the mean position of the rows that share its tags, or
   share its fact key's namespace (`project.acme_bug.*`). Rare tokens weigh
   more, and tokens on more than 5% of rows are ignored. Up to 3 more rounds
   let rows placed this way place others.
2. **The band.** What is left goes on an outer band, one arc per fact
   namespace.

On the slack copy, 85% of rows get a position that means something. When the
backfill adds a vector, the row moves to its real place.

### 5.5 API

All of it is JSON on the dashboard's authenticated API, with the same store
scoping as today's graph route, and none of it is tied to a renderer:

| Route | Returns |
|---|---|
| `GET /api/memory/graph/overview?store=` | clusters with position, radius and count (the topic names, the dots' colour and ink), plus totals, bounds, `layout` and `revision` (moves whenever a node page could differ); while the first build runs, `building` with `progress`, how far that build is from 0 to below 1, and its phase, row count and, in a counted phase, `done`/`total`, once it wrote its status |
| `GET /api/memory/graph/nodes?store=&bbox=&kind=&cursor=&limit=&fields=` | nodes in the box, heaviest first, at most 2,000 per page, with a cursor; `kind` repeats (`kind=fact&kind=lesson`); `fields=dots` (2026-12-03) sends only id, kind, place, topic and weight, the read the browser paints a store over 2,000 memories from (a smaller store is read with whole rows) |
| `GET /api/memory/graph/search?store=&q=&mode=&kind=` | id and position of the placed records the Memories list's matcher finds for the same words in the same mode (`words` or `meaning`), at most 50,000, with `total` counted before that cut |
| `POST /api/memory/graph/select?store=` (JSON body: `boxes`, a list of `[disc, x0, y0, x1, y1]` in the build's frame, at most 2,048; optional `kinds`, `q`, `mode`, words by default) | how many nodes the boxes hold, loaded or not; with `q`, how many of the search's matches they hold |

*Proposed:* `fields=dots` in #47741; `mode` on search in #43848; the `POST`
select with `boxes` and `POST /api/memory/records` in #47962. Main serves
`GET /api/memory/graph/select?store=&bbox=&kind=` and
`GET /api/memory/records?box=…&box_kinds=…`.

The browser makes the boxes from the rectangle a person draws: for each disc it
crosses, the rectangle moved back by that disc's drawing shift and clipped to
the disc, in build coordinates. "View in Memories" for a box selection sends
them to the list (`POST /api/memory/records`, the list's parameters in a JSON
body: `box` with the same list and `box_layout`, the layout the count was made
on). The list resolves it against that layout, so a selection of any size
reaches the list without sending its ids. A clicked memory's Select all is the
one selection that names its memories: the opened memory and every memory it
links to, sent by record (`items` to a copy, `ref` to the list); a set past
500 (`MAX_EXPLICIT_ROWS`, `_MAX_REFS`) gets no button, where a made-up store of
22,841 memories had at most 69 links on one memory and 19 at p99.

Search reuses the Memories list's own matcher, so the graph and the list find
the same rows; the graph lights the matches that are in the picture it shows. The node weight is recall's weight, computed by recall's own scoring
helper; the browser maps it to opacity and holds no formula.

### 5.6 Renderer: sigma 3 to cosmos.gl 3.x

The graph draws in the user's own browser, on their own device. The canvas
moves from sigma 3 to cosmos.gl 3.x (`@cosmos.gl/graph`, MIT). The reason is
headroom, for two reasons:

- **Phone GPUs** are several times weaker than the T4 measured below.
- **Stores grow.** They hold 15k-23k memories today and will pass 100k.

**Measured 2026-11-26 on an NVIDIA T4.** The host was an EC2 g4dn.xlarge with
Chrome 158 headless and `--use-angle=gl-egl`.
`UNMASKED_RENDERER_WEBGL` read `ANGLE (NVIDIA Corporation, Tesla T4/PCIe/SSE2,
OpenGL ES 3.2)`. The bench panned and zoomed the camera every frame for 5 s at
1280×800 over clustered points:

| Library | Bundle min / gzip | 23k at 60 Hz | 100k at 60 Hz | 23k uncapped | 100k uncapped |
|---|---|---|---|---|---|
| sigma 3.0.2 (today) | 157 / 38 KB | 59.6 fps | 59.6 fps | 157 fps (6.2 ms per frame) | 123 fps (8.1 ms) |
| **cosmos.gl 3.6.0** | **808 / 217 KB** | **59.6 fps** | **59.6 fps** | **1,476 fps (0.7 ms)** | **1,440 fps (0.7 ms)** |
| regl-scatterplot 1.16.0 | 221 / 76 KB | 59.6 fps | 59.6 fps | 1,400 fps | 1,331 fps |

- At 60 Hz both renderers keep up on a T4.
- Uncapped, sigma 3 spends 6.2 ms of the 16.7 ms frame at 23k, and 8.1 ms at
  100k. cosmos.gl spends about 0.7 ms at either size, about 9x the headroom.
- On a device with no GPU (SwiftShader), sigma 3 ran 1.6 fps at 23k and
  cosmos.gl 59 fps.

**What else comes with it:**

- cosmos.gl takes the server's positions as they are, with its simulation off.
  It has rect and polygon select, and it fades points in and out.
- It draws no text and takes no keyboard focus. A thin DOM layer draws labels
  for the top visible nodes, and an offscreen list gives keyboard access. Both
  are measured to stay inside the frame budget.
- It needs luma.gl ~9.3 as a peer. The canvas loads as a lazy chunk when the
  Graph tab opens, so the main bundle and the Bundle Size Gate do not change.
  sigma, graphology and d3-force leave the bundle once nothing else imports
  them.
- `@cosmograph/cosmos` and deepscatter are not used: their licences restrict
  commercial use.

The API returns plain JSON positions and does not depend on the renderer.

### 5.7 What the graph shows

The graph draws the three kinds of memory record: facts, lessons and
experiences. They are the rows the Memories list lists, each one has a vector
or tags to place it by, and a click on one opens it in that list.

It no longer draws the preference, project and history nodes that today's
graph adds (`GET /api/memory/graph`, §2), or the edges by project name:

- **Preferences and projects** are two Markdown documents
  (`preferences.md`, `projects.md`), drawn as one node per bullet line and
  per project heading. A line is not a memory
  record: it has no vector, no tags and no row in the Memories list, so it has
  no place by meaning and nothing for a click to open.
- **History** is the last 14 days of chat, not memory. Recall reads the
  experiences that consolidation writes from it, and those are on the graph.
- **The project edges** joined nodes that shared a project name. Position by
  meaning shows that relation for every record, so the graph draws no project
  edges. It draws a few similarity links instead (§12).

All three stay on the page: preferences and projects on the Profile tab,
experiences in the Memories list and on the graph.

### 5.8 When the graph is read

*Proposed in #48212; main reads an open tab again every 10 minutes.*

The Graph tab draws a picture the browser kept at once, then reads the store
again once, in the background and with no bar, the first time the page uses that
picture, and again when the tab is entered with a picture the page read 10
minutes ago or more. While the tab stays open, nothing reads the graph by
itself; Refresh does.

What a person notices: an open graph does not move under them. A timed re-read
swaps the whole picture in and moves every dot to its new place over a second,
while the person may be reading a title, drawing a box or following a search.
With no timer, the picture changes only when they enter the tab or press
Refresh, and the title line says how old it is.

How a change made elsewhere reaches an open tab: a memory forgotten anywhere
leaves at the next gone check (every 30 s while the page is shown, and at once on
each new picture), with no read. A memory added elsewhere shows at the next
Refresh or the next entry to the tab; a reply that names a newer build of the
layout (a search, a box count, the names) turns Refresh solid, so the person sees
that a newer picture is there.

## 6. Migration plan

There is no data migration. After a gateway start, once boot migration and
re-embedding are over, the gateway's memory loop builds the layout of each store
that has memories and no usable layout file, open in the gateway or not, one store
at a time, the store written last first, and each finished build is adopted (as
below), so the next start builds nothing for that store
(`memory_graph_service.start_due_build`). A layout file is unusable when it is
missing, of another `LAYOUT_VERSION`, built for another vector width, from before a
forget cleared its topics' names, or past the drift limit of rows placed one by
one; for a store not open in the gateway the width check waits for its first graph
read. A bot store that nothing has opened since boot is built from its database
path without being opened, and its first graph read reconciles the adopted file.
The loop adopts a finished build itself for an open store, and for a store not open
only while no graph read has reconciled it in this process; otherwise the next read
adopts it; that choice is made under the store's lock from one look at the child.
A failed build is recorded on the loop's next pass over its store. Write times are
compared among the stores still to ask, so an older bot store goes first once Global
has a usable layout; a store with no rows when it is asked waits for its first open.
That costs one core for one build at a time at such a boot: 9-11 s for a
23,015-memory store of short texts, 16-19 s at 600 characters a memory, 37-40 s at
2,500, and 67-83 s for 92,060 memories at 600 characters (a synthetic 534 MB bot
store, measured in a pod), with
a child peak of 290-390 MB at 23,015 memories and about 660 MB at 92,060. At most 8
builds start this way per gateway process, and none for a store whose database and
WAL together are over 1 GiB; those stores are built on their first open, as before.
Extrapolated from the one 92,060-memory store, not measured: a store near the limit
needs about 1.3 GB and 130-170 s, and eight such builds one after another keep one
core busy for about 20 minutes after a start that finds no usable layout, which
happens after a `LAYOUT_VERSION` change, not at every start. Until the first build finishes, the graph's loading bar fills with how far that
build is, with the build's stages listed under it (read from a status file the build attempt writes beside its work file,
never memory text, and written first thing in the child, before the redaction chain loads),
and sweeps only before that first write. A person's own graph open is never queued behind
it: a store whose layout is missing builds at once on its first open, beside any
background build, and a store whose background build is running waits for that
build. A build
that exits after the loop's last pass and before a stop is not adopted, and the
next start builds that store again. The build child exits once its stdin
pipe, which the gateway writes, closes, which happens on a stop, a crash, a kill
and an in-place restart, or once the gateway pid it was given is gone. The worst
case: one build child is left behind, finishing the one build it was started for: 10.9 s for 23,015 memories of short text, 19.1 s at 600 characters a memory and 47.7 s at 2,500 (three runs each on one core, synthetic stores; longer for a larger store), with a peak resident size of 287 MB to 394 MB on those stores. Nobody adopts its result, and the next build's start tries to remove its work file. It can happen only while a forked copy of the gateway that has not yet closed its descriptors holds the pipe's write end across an in-place restart, which keeps the pid the child was given, so neither watcher fires. A watcher's exit is non-zero, each attempt writes its own
work file, and only a live gateway adopts its own attempt's file, after exit 0,
so a half-written file is never served. No new child is admitted after the gateway's stop signal is set.
Each adopted build logs
its store, rows, seconds and bytes, at the default log level too.

On Windows all of the above runs too, with one difference (#46207): no thread in
the build child reads its stdin pipe, because a read left waiting on a pipe
handle there holds up other calls on the same handle, and the build stalled
behind it. The gateway pid alone ties the child there: it exits at its next poll
once that pid is gone, which an in-place restart there also causes, since it
starts a new gateway process. The worst case above happens there while the child
cannot prove that pid gone, as when another process takes it within one poll.

## 7. Backward compatibility

- `GET /api/memory/graph` stays until the new tab ships. Then it is removed
  with its only reader, the old tab.
- A redacted off-host backup drops the layout file and any half-written
  build as a derived index (`snapshot_redact._is_derived_index`), like
  `memory_index.db`; the next graph read rebuilds it.
- Deleting a store deletes the layout file with it.

## 8. Risks

| Risk | Answer |
|---|---|
| A large store makes builds heavy | 100k rows: 9.8 s and 142 MB, in a child process with one thread |
| The layout goes stale as memories change | (proposed in #47816) a graph read asks a background pass to place new and changed rows, never waiting for it; Refresh waits for that pass up to 60 s; a background rebuild runs past 20% drift |
| cosmos.gl is younger than sigma (1.3k stars, v3.6.0 on 2026-11-04) | it is MIT; the API is renderer-independent, so a swap changes only the canvas chunk |
| cosmos.gl draws no text and takes no focus | a DOM label layer for the top visible nodes and an offscreen keyboard list, both measured against the frame budget |

## 9. Security and data considerations

- The layout file holds positions, ids, tokens (tags and key namespaces) and a
  PCA basis, never memory text. Tags and key namespaces already appear in the
  Memories list.
- The file sits beside the store's database, with the same owner and mode.
- No new route is reachable without dashboard authentication, and none takes a
  path from the client.

## 10. Alternatives considered

- **Raise the sample cap.** The browser layout falls apart: a force simulation
  over 23k nodes runs on the main thread.
- **Lay out in the browser with WebAssembly UMAP**, as embedding-atlas does. It
  took 65 s at 23k in the survey, in the browser, on every open.
- **UMAP, PaCMAP or openTSNE on the server.** See §5.2: lower or equal quality
  on our stores, 13-100x slower, and 170-440 MB of new dependencies.
- **Keep sigma 3.** It holds 60 Hz on a T4 at 23k and 100k, but with about
  1/9 of cosmos.gl's headroom, which phones and growing stores would use up
  (§5.6).

## 11. Open questions

None left open; the one this draft had is answered in §12.

## 12. Decision

Accepted at team review, 2026-11-26 (maintainer Ray Xu), with the memory page
redesign ([#43002](https://github.com/kirodotdev/KiroCrew/pull/43002)). These
decisions were made while building it, in
[#42948](https://github.com/kirodotdev/KiroCrew/pull/42948):

- **Renderer: cosmos.gl 3.x.** Ray first kept sigma 3 unless it fell under
  60 fps on a real GPU. It held 60 fps on the T4 (§5.6), and he then chose
  cosmos.gl for its headroom on phones and larger stores, with every feature of
  the sigma tab kept: gestures, click to open, box select, keyboard access and
  reduced motion.
- **Layout: our own build** (PCA-64, k-means, a 2-axis map per cluster), not
  UMAP, PaCMAP or openTSNE, by the measurements in §5.2.
- **Cluster labels: yes.** The build names each cluster by its most
  distinctive tokens, with no model call, and the overview shows them.
- **Dots at every zoom, no cluster discs** (Ray, 2026-12-03, §1). *Proposed in #46993.* Every
  loaded dot is drawn for a store of any size. Nothing is drawn under the dots
  (Ray, 2026-12-03: the tinted round under each topic goes). A tap on a
  topic's name flies into the topic, as a tap on its disc did. A touch screen
  has no hover, so a tapped memory's detail names its topic and that topic's
  count. A memory forgotten from the Graph tab leaves the canvas when the
  forget succeeds, before any read.
- **A stored picture, read again in the background** (Ray, 2026-12-03). *Proposed in #47741;
  the read on open with no periodic read in #48212.* The
  browser keeps each store's picture in IndexedDB per signed-in person: dots
  (ids, places, kinds, topics, weights), topic geometry and counts and the disc
  shifts it worked out, no memory text and no topic name; at most 12 pictures and
  about 48 MiB, and a picture too big to keep is not kept. It paints from a kept
  picture at once on an open, return or reload, then reads it again once in the
  background: on the first use of a kept picture in a page, and when the Graph
  tab is entered with a picture this page read 10 minutes ago or more. There is
  no periodic read; while the tab stays open the picture changes only on Refresh
  (and a forget made on the page removes its dot at once). Refresh turns solid
  when a reply comes from another build. New memories do not start a read. The
  title line says how old the picture is. A store over 2,000 memories is read in
  dots pages (`fields=dots`) with no memory text; titles, links and records are
  read for a view that needs them. This replaced
  the re-read on every `revision` move and the tiles drawn as they land, after
  measuring a phone link: about 15 s to the first dots at 1 Mbit/s, and a 30 s
  poll that never let a full re-read finish there.
- **A new memory takes a slot of its topic's disc, and the page draws the discs
  apart.** *Proposed in #47962.* A row placed between builds takes the free slot of its topic's
  sunflower nearest its place; a full topic's disc grows by one slot of its own
  sunflower, and that growth moves no other dot (the same pass may still move a
  dot that sits off its slots or on another's onto a free slot). A grown disc can
  overlap a neighbour in the build's frame, so the page runs the build's own
  push-apart over the discs of each picture it reads from the server and keeps
  the shifts with the picture. A box select is counted and handed to the
  Memories list per disc, in build coordinates (§5.5).
- **Search by words or by meaning** (*proposed in #43848*), with the Memories list's own switch and
  matcher, so the graph and the list find the same rows (§5.5 for the graph's
  limits). Without an embedding model the
  graph shows the list's notice and offers words.
- **Search hits light on their dots, by rank, in the point shader.** *Proposed in #45555.* The best hit
  lights first and the rest follow by rank while every other dot dims and greys;
  a hit keeps its own size and shape. The dots' light is not repainted on the CPU
  per frame (the links still are, during the fade); with reduced motion the
  lights show at once.
- **One ink for the view, set every frame of a zoom.** *Proposed in #45555.* The zoom's dot size and ink
  are two uniforms, not a per-dot buffer repainted every 100 ms, which stepped the
  canvas's brightness during a zoom.
- **What it shows:** facts, lessons and experiences only (§5.7).
- **V2 stores do not fade.** V2 recall is age-neutral by default
  (`memory_v2.rank_score`: no decay; an opt-in recency boost only lifts recent
  rows), so the memory page shows no strength for a V2 store
  (`memory_decay.applies`, [#43075](https://github.com/kirodotdev/KiroCrew/pull/43075)).
  The graph follows it: every experience of a V2 store has weight 1, and none
  fades.
- **No work at gateway boot.** The layout code imports numpy, so the dashboard
  registers the graph routes without it and imports the graph service on the
  first graph request, or in the memory loop's pass after boot that builds a
  layout before its first open.
- **The routes say what they do.** Each one may ask a background pass to bring
  the layout file up to date, or start a background build, so `route_access` names them
  `memory.graph.<route>.refresh`, not `.read`.
- **Where it lives:** a Graph tab on the memory page
  ([rfc-memory-page-audit-and-recall.md](rfc-memory-page-audit-and-recall.md),
  [#43064](https://github.com/kirodotdev/KiroCrew/pull/43064)).
- **Similarity links: a few, thin, tidy.** Ray asked for animated zoom with
  thin nearest-neighbour links on 2026-11-26, and on 2026-11-27 said the first
  links looked messy: related memories may be joined, but strong joining reads
  as clutter. The build keeps each memory's 3 nearest rows at recall's own
  cosine floor (0.55) as `links` in the layout file, and the canvas draws:
  - at most 2 links per memory, closest first;
  - curved links, fainter for a less similar pair and faint at the overview,
    stronger as the view zooms in;
  - at the farthest level, no memory's own links, only one link between two
    neighbouring topics;
  - in the middle levels, links inside a topic only; close up, also a short
    link to a neighbouring topic, never a long one across the map.
  - a clicked memory's own lines grow out of it to the memories they join, all
    at once, on the curve and time the phone's sidebar opens with (owner
    decision 2026-12-11); with reduced motion they are there at once.
  - on a phone, a tapped memory first shows only a small card in the box the
    search and kind controls hold above the canvas: its kind, its topic and
    its text cut at three lines, with Details opening the full sheet and a
    close. The canvas keeps its size and stays in sight, so the memory's lines
    can be seen growing (owner decision 2026-12-11). A wide screen keeps its
    side panel.
- **Later, in their own changes:** group-by, colour-by and density contours.
