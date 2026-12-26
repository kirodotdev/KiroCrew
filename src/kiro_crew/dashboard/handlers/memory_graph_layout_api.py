"""The memory graph over every memory in a store, served from its layout file.

``GET /api/memory/graph/overview`` -- clusters, per-kind totals and bounds, and
the ``revision`` its node pages were read at, or ``{"status": "building"}``
while the first build runs, with ``progress``, how far that build is from 0
to below 1, and its ``phase``, ``rows`` and, in a counted phase,
``done``/``total``, once it wrote its status; ``{"status": "failed"}`` when that
build failed and no new one runs.
``GET /api/memory/graph/nodes`` -- the nodes inside a box, heaviest first, paged.
``GET /api/memory/graph/search`` -- id, position, cluster and score of every
record the Memories list lists for the same words and ``mode`` (words or meaning).
``POST /api/memory/graph/select`` -- how many nodes a box holds, loaded or not: one
box per disc it covers, in the layout's build frame, in a JSON body.

Each route resolves its store the way ``GET /api/memory/graph`` does, brings the
layout up to date in a worker thread (:mod:`kiro_crew.memory_graph_service`),
and answers only positions, ids, kinds, weights and redacted labels.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from pathlib import Path
from typing import Any, Callable

from aiohttp import web

from kiro_crew import memory_edit
from kiro_crew import memory_graph_forgotten as forgotten
from kiro_crew import memory_graph_redact as graph_redact
from kiro_crew import memory_graph_selection as selection
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers._shared import (
    _redact_memory_field,
    read_bounded_json,
    resolve_requested_memory_store,
    vector_memory_for_store,
)

# The graph service imports numpy, so it loads on the first graph request or in
# the memory loop's build pass after boot, not with the dashboard
# (no-new-work-on-gateway-boot-path).
from kiro_crew.memory_graph_files import LABEL_CHARS, PAGE_CAP, STATUS_READY
from kiro_crew.memory_graph_progress import share
from kiro_crew.memory_record_facets import (
    BAD_FILTER,
    BOX_IDS,
    BOX_KINDS,
    FacetError,
    parse_box,
    parse_disc_boxes,
    record_ref,
)

logger = logging.getLogger(__name__)

#: The ``layout`` a reply carries when a rebuilt file was adopted while it was
#: read: matching no revision, it tells the browser to read everything again.
LAYOUT_CHANGED = "changed"


#: How many times a box count reads the box again when a catch-up batch moved the
#: revision between its two reads. shortcut: a store placed faster than three short
#: batches in a row still answers 409 stale_memory_box; raise it if that shows up.
_SELECT_TRIES = 3
#: Longest a box count waits for the catch-up pass that is due before it counts.
SELECT_WAIT_SECS = 10.0


#: How many times the overview reads its topic names while removals land among
#: the reads (see ``api_memory_graph_overview``), before it names no topic.
NAMES_TRIES = 3


def _read_at_one_layout(graph: Any, read: Callable[[], dict]) -> dict:
    """``read()``'s reply with the ``layout`` revision it was read at.

    The revision is read before and after, so a rebuild adopted by another
    request mid-read is reported as :data:`LAYOUT_CHANGED`, never as either side.
    Rows placed mid-read under the same build name the newer placement: every
    other row kept its place. A read that names the revision it used (a box
    count, which its hand-off reads under) keeps it.
    """
    before = graph.sidecar.revision()
    body = read()
    after = graph.sidecar.revision()
    same = before == after or (bool(before) and _build_of(before) == _build_of(after))
    if not same:
        return {**body, "layout": LAYOUT_CHANGED}
    return {"layout": after, **body}


def _build_of(revision: str) -> str:
    """The build part of a layout revision (``built_at.positions``)."""
    return revision.rsplit(".", 1)[0]


#: This gateway process. A node page's label and record text come from code
#: (``memory_graph_service.node_labels``, ``record_ref``) that an upgrade can
#: change with the layout file untouched, so a new process reads them again once.
_PROCESS = secrets.token_hex(4)


def _nodes_revision(graph: Any) -> str:
    """What a node page was read under: the layout file's counters
    (:meth:`~kiro_crew.memory_graph_sidecar.LayoutSidecar.nodes_revision`), this
    process, and a digest of the redaction chain's inputs besides the text
    (:func:`kiro_crew.memory_graph_redact.exemptions`: its code and the installed
    context's two exemption sets). A redacted label and record id depend on
    those, so a rule that masks more moves it and the browser asks again."""
    return f"{graph.sidecar.nodes_revision()}.{_PROCESS}.{_exempt_digest()}"


def _exempt_digest() -> str:
    """A digest of the redaction chain's inputs besides the text: a change spells
    the salted ids differently."""
    return hashlib.blake2b(repr(graph_redact.exemptions()).encode(), digest_size=4).hexdigest()


#: The digits of the largest 64-bit count: a ``gone_since`` counter longer than
#: this was not written by this route.
_COUNTER_DIGITS = len(str(2**64 - 1))


def _gone(graph: Any, since: str | None) -> dict:
    """``gone_at``, the token a later overview names its removals from, and with
    *since* (an earlier ``gone_at``) ``gone``: the graph ids (:func:`_graph_id`)
    of every row that left the layout after it, or None when
    that cannot be told (another build or redaction set, a token older than
    the kept removals, or one this route did not write). The page drops a gone
    row from every cached picture at once and reads again on None.

    The process part does not decide: the removals are the layout file's
    (``LayoutSidecar.removed_since``) and a graph id is keyed by the file's own
    salt, so a token from before a gateway restart is still answered. The
    redaction digest does: titles the page holds were redacted under it, and a
    set that masks more must make the page drop them (None)."""
    exempt = _exempt_digest()
    parts = (since or "").rsplit(".", 3)
    # A counter this route wrote: ASCII digits, at most as long as a 64-bit count, so
    # ``int()`` takes it; any other token is answered ``gone: null``.
    counter = parts[1] if len(parts) == 4 else ""
    mine = (
        counter.isascii()
        and counter.isdigit()
        and len(counter) <= _COUNTER_DIGITS
        and parts[3] == exempt
    )
    built_at, removals, raws = graph.sidecar.removed_since(int(parts[1]) if mine else None)
    if mine and parts[0] != built_at:
        raws = None
    body: dict = {"gone_at": f"{built_at}.{removals}.{_PROCESS}.{exempt}"}
    if since is not None:
        salt = graph.sidecar.id_salt() if raws else b""
        body["gone"] = None if raws is None else [_graph_id(r, salt) for r in raws]
    return body


#: A graph node kind -> the Memories list's record kind for the same row.
_RECORD_KIND = {"episode": "episode", "fact": "fact", "lesson": "directive"}


def _redacted(text: str, cut: int | None = None) -> str:
    """*text* through the memory redaction chain, cut to *cut* characters after
    (remembered by :mod:`kiro_crew.memory_graph_redact`)."""
    return graph_redact.redact(text, cut)


def _graph_id(raw: str, salt: bytes) -> str:
    """The id the graph's browser side keys a memory by: opaque.

    A fact's raw id is its key, words a person or an agent wrote, and a lesson's
    is a digest of its rule that a guessed rule can be checked against. The
    browser keeps the graph's ids (its stored picture), so every graph route sends
    a digest of the raw id keyed with *salt*, the layout file's own random key
    (``id_salt``): stable for a memory while the file lasts, and without the key
    it cannot be read back or checked against a guess. The full page's ``record``
    still carries the redacted raw id the Memories list opens a row by.
    """
    return "m" + hashlib.blake2b(raw.encode(), digest_size=8, key=salt).hexdigest()


def _bad(message: str) -> web.Response:
    return web.json_response({"error": message, "code": "invalid_graph_query"}, status=400)


def _unavailable() -> web.Response:
    return web.json_response(
        {"error": "This store's memory graph is not available.", "code": "store_unavailable"},
        status=503,
    )


def _kinds(request: web.Request) -> list[str] | None:
    kinds = request.query.getall("kind", [])
    if any(k not in BOX_KINDS for k in kinds):
        raise ValueError("kind is episode, fact or lesson")
    # Each kind once: a repeated one would only add bound variables to the query.
    return list(dict.fromkeys(kinds)) or None


async def _ready_graph(
    request: web.Request, force: bool = False, ask: bool = True, asked: list | None = None
):
    """``(graph, tier, status)`` for the store the request names, or a refusal;
    *force* asks the layout for a reconcile whatever the store's stamps say."""
    state = request.app["state"]
    store, denial = await resolve_requested_memory_store(request, state, "graph.read")
    if denial is not None:
        return None, None, None, denial
    try:
        tier = await vector_memory_for_store(state, store)
    except (OSError, sqlite3.Error):
        tier = None
    except Exception:  # noqa: BLE001 - a store that cannot open is reported, not raised
        logger.exception("memory graph: store %r did not open", store)
        tier = None
    db_path = getattr(tier, "_db_path", None)
    if tier is None or db_path is None:
        return None, None, None, _unavailable()
    from kiro_crew.memory_graph_service import LayoutUnsupported, graph_for

    graph = graph_for(Path(db_path))
    try:
        # Never waits for the layout's upkeep: that runs in the background
        # (StoreGraph.serve), and this answer is read from the file as it is.
        # ``ask`` False: the page's progress poll reads the state only.
        status = await asyncio.to_thread(graph.serve, tier, force=force, ask=ask, asked=asked)
    except LayoutUnsupported:
        # Logged once by the service; every request is told the graph is not served.
        return None, None, None, _unavailable()
    except (OSError, sqlite3.Error):
        logger.exception("memory graph: layout refresh failed for %s", db_path)
        return None, None, None, _unavailable()
    return graph, tier, status, None


async def api_memory_graph_overview(request: web.Request) -> web.Response:
    # ``reconcile=1`` (the graph tab's Refresh) reconciles
    # the layout whatever the store's stamps say, rate-limited per store; any
    # other value is the plain poll.
    force = request.query.get("reconcile") == "1"
    # ``poll=1``: the page's progress poll while a catch-up runs, which asks for
    # no pass of its own (a store written all the time would get one per poll).
    poll = request.query.get("poll") == "1" and not force
    asked: list[int] = []
    graph, _tier, status, refusal = await _ready_graph(
        request, force=force, ask=not poll, asked=asked if force else None
    )
    if refusal is not None:
        return refusal
    if status != STATUS_READY:
        # How far the running build is, as one share from 0 to below 1
        # (memory_graph_progress.share), or nothing before the build's first write.
        # Beside it, what the status file says (a phase id, the row count and a
        # counted phase's done/total: numbers only), for the tab's stage list.
        state = await asyncio.to_thread(graph.build_progress)
        done = share(state)
        return web.json_response(
            {"status": status} if done is None else {"status": status, "progress": done, **state}
        )

    since = request.query.get("gone_since")

    def read() -> dict:
        # First, so a row that leaves while the rest is read is named next time.
        left = _gone(graph, since)
        catchup = graph.catch_up_state()
        # The forgotten rows first, the names after: a pass that removes a row
        # between the two reads has already cleared its topics' names. Read again
        # after the names, last, the topics' exit: a row placed and forgotten while
        # they were read is named by the second read, and its topic goes unnamed.
        # The file's removals counter brackets the three reads: a removal that
        # completed among them (a memory live at the first read, gone from the file
        # by the last) may have left its words in the names copied, so they are read
        # again; when removals keep landing, this reply names no topic.
        for _ in range(NAMES_TRIES):
            removals = graph.sidecar.removed_since(None)[1]
            hidden = forgotten.forgotten_in(graph)
            clusters = graph.sidecar.clusters()
            hidden.update(forgotten.forgotten_in(graph))
            if graph.sidecar.removed_since(None)[1] == removals:
                break
        else:
            clusters = [{**c, "label": None} if c["id"] >= 0 else c for c in clusters]
        gone = set(hidden.values())
        if isinstance(left.get("gone"), list) and hidden:
            # Forgotten in the store, not yet out of the layout file: every reply
            # already leaves them out, and the page drops them now too.
            salt = graph.sidecar.id_salt()
            named = set(left["gone"])
            left["gone"] += [i for i in (_graph_id(r, salt) for r in hidden) if i not in named]
        # Names come from the layout file as it is: a band's name (id < 0) is
        # fixed text, a topic's name is redacted like any memory field. A topic
        # that still holds a row the store forgot goes unnamed until the catch-up
        # removes it: its name may be made of that memory's words.
        for c in clusters:
            if c["id"] in gone and c["id"] >= 0:
                c["label"] = None
            elif c["label"] is not None:
                c["label"] = _redact_memory_field(c["label"])
        # ``revision`` moves whenever a node page could differ, so the browser
        # reads its memories again only when it does. It is read before the
        # summary: a row placed in between then shows as a newer revision at
        # the next poll, instead of new-revision counters over the old bounds.
        # ``catchup``: while the background pass brings the file up to date,
        # rows placed of rows to place (``total`` null until counted);
        # ``{"failed": true}`` once it failed.
        revision = _nodes_revision(graph)
        return {
            "status": STATUS_READY,
            "clusters": clusters,
            **graph.sidecar.summary(),
            "revision": revision,
            **left,
            **({"catchup": catchup} if catchup else {}),
            # Passes are numbered per store: a forced read is told the pass
            # that covers it; every overview says the last one that ended.
            "pass_done": graph.passes_finished(),
            **({"pass_asked": asked[0]} if asked else {}),
        }

    return web.json_response(await asyncio.to_thread(_read_at_one_layout, graph, read))


async def api_memory_graph_nodes(request: web.Request) -> web.Response:
    try:
        box = tuple(parse_box(request.query.get("bbox", "")))
        kinds = _kinds(request)
        limit = int(request.query.get("limit", str(PAGE_CAP)))
    except (FacetError, ValueError) as exc:
        return _bad(str(exc))
    cursor = request.query.get("cursor") or None
    # ``poll=1``: a picture read started again after a placement moved, which
    # asks for no pass of its own, so the page's own reads never keep a
    # catch-up going on a store written all the time.
    graph, _tier, status, refusal = await _ready_graph(
        request, ask=request.query.get("poll") != "1"
    )
    if refusal is not None:
        return refusal
    if status != STATUS_READY:
        return web.json_response({"status": status, "nodes": [], "cursor": None})

    def read_dots() -> dict:
        # A dot whose memory the store forgot (the catch-up has not removed it yet)
        # is left out: not even its opaque id comes back. The exit runs after the
        # page is read, so a row placed and forgotten in between is left out too.
        nodes, nxt = graph.sidecar.nodes_in_box(box, kinds, limit=limit, cursor=cursor)
        live = forgotten.only_live(graph, [n["id"] for n in nodes])
        nodes = [n for n in nodes if n["id"] in live]
        salt = graph.sidecar.id_salt()
        # What a dot needs and nothing else: an opaque id and no label, link or
        # record, so the whole-store read that paints the picture carries no memory text.
        # Places to 1/100 and weights to 1/1000 of a unit: below a pixel at the
        # deepest zoom, and most of a page's bytes.
        out = [
            {
                "id": _graph_id(n["id"], salt),
                "kind": n["kind"],
                "x": round(n["x"], 2),
                "y": round(n["y"], 2),
                "cluster": n["cluster"],
                "weight": round(n["weight"], 3),
            }
            for n in nodes
        ]
        return {"status": STATUS_READY, "nodes": out, "cursor": nxt}

    def read() -> dict:
        nodes, nxt = graph.sidecar.nodes_in_box(box, kinds, limit=limit, cursor=cursor)
        from kiro_crew.memory_graph_service import node_labels

        labels = node_labels(graph.db_path, nodes)
        # A node whose memory was forgotten since the layout's last catch-up is
        # left out: node_labels reads live rows only, and its id (a fact's key is
        # words) and label must not come back. The tab takes such a dot away.
        nodes = [n for n in nodes if n["id"] in labels]
        links = graph.sidecar.links([n["id"] for n in nodes])
        # The exit, last: a row or a link to a memory the store forgot, even one
        # forgotten while the page was read, is left out.
        live = forgotten.only_live(
            graph, {n["id"] for n in nodes} | {o for ls in links.values() for o, _sim in ls}
        )
        nodes = [n for n in nodes if n["id"] in live]
        links = {a: [(o, sim) for o, sim in ls if o in live] for a, ls in links.items()}
        salt = graph.sidecar.id_salt()
        # Every string in the reply is redacted on its own, in one batch through the
        # process cache and the layout file's: the numbers, the kind and the cursor
        # (weights:weight:rowid) carry no memory text.
        raws = [n["id"] for n in nodes]
        store = graph.sidecar.redaction_store
        shown_ids = graph_redact.redact_many(
            [(i, None) for i in raws], store, [(i, "id") for i in raws]
        )
        shown_labels = graph_redact.redact_many(
            [(labels.get(r, ""), LABEL_CHARS) for r in raws], store, [(r, "label") for r in raws]
        )
        for n, shown, label in zip(nodes, shown_ids, shown_labels):
            raw = n["id"]
            n["id"] = _graph_id(raw, salt)
            # Its related memories, ``[other id, cosine]``: the canvas joins the ones it holds.
            n["links"] = [[_graph_id(o, salt), sim] for o, sim in links.get(raw, [])]
            n["label"] = label
            # The Memories list's identity of the row, so a click opens it there:
            # redacted, as the list redacts ids, and never kept by the browser.
            kind = _RECORD_KIND[n["kind"]]
            n["record"] = {"kind": kind, "id": shown}
            n["ref"] = record_ref(kind, raw)
        return {"status": STATUS_READY, "nodes": nodes, "cursor": nxt}

    # ``fields=dots``: the graph's own whole-store read; any other value (or none)
    # the full page, which the tab reads for a view's titles, links and records.
    reader = read_dots if request.query.get("fields") == "dots" else read
    try:
        response = web.json_response(await asyncio.to_thread(_read_at_one_layout, graph, reader))
    except ValueError:
        return _bad("cursor is not one this route returned")
    # A page is up to 2,000 nodes, about 1.3 MB of JSON that gzip takes to a quarter:
    # a whole 23,000-memory store is 15 MB to a phone over a tunnel without it.
    response.enable_compression()
    return response


async def api_memory_graph_search(request: web.Request) -> web.Response:
    """The live records the list lists for ``q`` in ``mode``, each with its place and cluster."""
    q = request.query.get("q", "")
    mode = request.query.get("mode", "words")
    if mode not in ("words", "meaning"):
        return _bad("mode is words or meaning")
    try:
        kinds = _kinds(request)
    except ValueError as exc:
        return _bad(str(exc))
    graph, tier, status, refusal = await _ready_graph(request)
    if refusal is not None:
        return refusal
    if status != STATUS_READY:
        return web.json_response({"status": status, "matches": [], "total": 0})
    try:
        scores, meaning = await asyncio.to_thread(
            memory_edit.matching_scores, tier, {"q": q}, meaning=mode == "meaning"
        )
    except memory_edit.MemoryEditError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)

    def read() -> dict:
        ranked, at = selection.placed_matches(graph, scores, kinds)
        # The exit, last: a match forgotten since the store was scored is left out.
        live = forgotten.only_live(graph, ranked)
        ranked = [i for i in ranked if i in live]
        matches = [
            {"id": i, "x": at[i][0], "y": at[i][1], "cluster": at[i][2], "score": scores[i]}
            for i in ranked
        ]
        # Only the id is text; the numbers and the cluster index carry none.
        salt = graph.sidecar.id_salt()
        # ``total`` still counts every match; one reply carries the first SEARCH_CAP.
        for m in matches[: selection.SEARCH_CAP]:
            m["id"] = _graph_id(m["id"], salt)
        return {
            "status": STATUS_READY,
            "matches": matches[: selection.SEARCH_CAP],
            "total": len(matches),
            "meaning": meaning,
        }

    return web.json_response(await asyncio.to_thread(_read_at_one_layout, graph, read))


#: Largest select body read: a box per disc of the largest store the graph draws.
SELECT_BODY_BYTES = 256 * 1024


async def api_memory_graph_select(request: web.Request) -> web.Response:
    # The store is named in the query, as on every graph route; the boxes, one
    # per disc the person's box covers (``[disc, x0, y0, x1, y1]`` in the
    # layout's build frame), the kinds, the words and the mode in the body.
    body, refusal = await read_bounded_json(request, max_bytes=SELECT_BODY_BYTES)
    if refusal is not None:
        return refusal
    assert body is not None
    # Every refusal below is a text these routes already answered with: the page
    # shows it as it is.
    if set(body) - {"boxes", "kinds", "q", "mode"}:
        return _bad(BAD_FILTER)
    try:
        boxes = [tuple(b) for b in parse_disc_boxes(body.get("boxes"))]
    except FacetError as exc:
        return _bad(str(exc))
    # Absent is every kind; null is not absent, and is refused as any other non-list.
    kinds = body.get("kinds")
    if "kinds" in body and (
        not isinstance(kinds, list)
        or any(not isinstance(k, str) or k not in BOX_KINDS for k in kinds)
    ):
        return _bad("kind is episode, fact or lesson")
    # Each kind once, none for every kind.
    kinds = sorted(set(kinds)) if kinds else None
    q = body.get("q", "")
    # The count is of what the canvas lights, so it reads the search's own mode.
    mode = body.get("mode", "words")
    if not isinstance(q, str) or len(q) > 2000:
        return _bad("Use a valid kind and a query up to 2000 characters.")
    q = q.strip()
    if mode not in ("words", "meaning"):
        return _bad("mode is words or meaning")
    graph, tier, status, refusal = await _ready_graph(request)
    if refusal is not None:
        return refusal
    if status != STATUS_READY:
        return web.json_response({"status": status, "count": 0})
    # A catch-up pass that is due moves the layout the box is handed off under:
    # the count waits for it (at most SELECT_WAIT_SECS), so its layout is the one
    # the list and Copy to read next, as when the request ran the pass itself.
    await asyncio.to_thread(graph.wait_for_due_pass, SELECT_WAIT_SECS)

    def read() -> dict:
        # The box as every other reader resolves it (``memory_edit._with_box``): the
        # list it hands off to and a Copy of it take this same set.
        for attempt in range(_SELECT_TRIES):
            filters = {
                "box": [list(b) for b in boxes],
                "box_layout": graph.sidecar.revision(),
                "box_kinds": kinds or [],
            }
            try:
                ids = memory_edit._with_box(tier, filters, q, meaning=mode == "meaning")
            except memory_edit.MemoryEditError as exc:
                # More boxes than this build has discs: the box was drawn on another
                # build. The reply names this one, so the page takes its other-build
                # path (clear the box, draw anew) instead of a refusal Retry cannot clear.
                if exc.code == memory_edit.BOX_MORE_THAN_DISCS:
                    return {"status": STATUS_READY, "count": 0, "layout": filters["box_layout"]}
                # A batch of the catch-up placed rows between the two reads: the box
                # is read again at the newer revision.
                if exc.code != "stale_memory_box" or attempt == _SELECT_TRIES - 1:
                    raise
                continue
            # The count names the revision it was counted at: the hand-off reads the
            # box at exactly that one, and refuses it once a placement moved it.
            # The exit, last: a memory forgotten since the box was read is not counted.
            return {
                "status": STATUS_READY,
                "count": len(forgotten.only_live(graph, ids[BOX_IDS])),
                "layout": filters["box_layout"],
            }
        raise AssertionError("unreachable")

    from kiro_crew.memory_graph_sidecar import TooManyDiscs

    try:
        return web.json_response(await asyncio.to_thread(_read_at_one_layout, graph, read))
    except TooManyDiscs:
        return _bad(BAD_FILTER)
    except memory_edit.MemoryEditError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)
