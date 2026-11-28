"""The memory graph over every memory in a store, served from its layout file.

``GET /api/memory/graph/overview`` -- clusters, per-kind totals and bounds, and
the ``revision`` its node pages were read at, or ``{"status": "building"}``
while the first build runs, with ``progress``, how far that build is from 0
to below 1, and its ``phase``, ``rows`` and, in a counted phase,
``done``/``total``, once it wrote its status.
``GET /api/memory/graph/nodes`` -- the nodes inside a box, heaviest first, paged.
``GET /api/memory/graph/search`` -- id, position, cluster and score of every
record the Memories list lists for the same words and ``mode`` (words or meaning).
``GET /api/memory/graph/select`` -- how many nodes a box holds, loaded or not.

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
from kiro_crew import memory_graph_redact as graph_redact
from kiro_crew import memory_graph_selection as selection
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.dashboard.handlers._shared import (
    _redact_memory_field,
    resolve_requested_memory_store,
    vector_memory_for_store,
)

# The graph service imports numpy, so it loads on the first graph request or in
# the memory loop's build pass after boot, not with the dashboard
# (no-new-work-on-gateway-boot-path).
from kiro_crew.memory_graph_files import LABEL_CHARS, PAGE_CAP, STATUS_READY
from kiro_crew.memory_graph_progress import share
from kiro_crew.memory_record_facets import BOX_IDS, BOX_KINDS, FacetError, parse_box, record_ref

logger = logging.getLogger(__name__)

#: The ``layout`` a reply carries when a rebuilt file was adopted while it was
#: read: matching no revision, it tells the browser to read everything again.
LAYOUT_CHANGED = "changed"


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
    context's two exemption sets). A redacted label and the salted ids depend on
    those, so a rule that masks more moves it and the browser asks again."""
    return f"{graph.sidecar.nodes_revision()}.{_PROCESS}.{_exempt_digest()}"


def _exempt_digest() -> str:
    """A digest of the redaction chain's inputs besides the text: a change spells
    the salted ids differently."""
    return hashlib.blake2b(repr(graph_redact.exemptions()).encode(), digest_size=4).hexdigest()


def _gone(graph: Any, since: str | None) -> dict:
    """``gone_at``, the token a later overview names its removals from, and with
    *since* (an earlier ``gone_at``) ``gone``: the page ids, spelled as the nodes
    route spells them, of every row that left the layout after it, or None when
    that cannot be told (another build, process or redaction set, a token older
    than the kept removals, or one this route did not write). The page drops a
    gone row from every cached picture at once and reloads on None."""
    exempt = _exempt_digest()
    parts = (since or "").rsplit(".", 3)
    mine = len(parts) == 4 and parts[1].isdigit() and parts[2:] == [_PROCESS, exempt]
    built_at, removals, raws = graph.sidecar.removed_since(int(parts[1]) if mine else None)
    if mine and parts[0] != built_at:
        raws = None
    body: dict = {"gone_at": f"{built_at}.{removals}.{_PROCESS}.{exempt}"}
    if since is not None:
        salt = graph.sidecar.id_salt() if raws else b""
        # Through this process's redaction memory only: a forgotten row files nothing.
        body["gone"] = (
            None
            if raws is None
            else [
                _salted(r, s, salt)
                for r, s in zip(raws, graph_redact.redact_many([(r, None) for r in raws]))
            ]
        )
    return body


#: A graph node kind -> the Memories list's record kind for the same row.
_RECORD_KIND = {"episode": "episode", "fact": "fact", "lesson": "directive"}


def _redacted(text: str, cut: int | None = None) -> str:
    """*text* through the memory redaction chain, cut to *cut* characters after
    (remembered by :mod:`kiro_crew.memory_graph_redact`)."""
    return graph_redact.redact(text, cut)


def _salted(raw: str, shown: str, salt: bytes) -> str:
    """*shown* (the redacted *raw*), with the digest :func:`_graph_id` adds when they differ."""
    if shown == raw:
        return shown
    return f"{shown}#{hashlib.blake2b(raw.encode(), digest_size=4, key=salt).hexdigest()}"


def _graph_id(raw: str, salt: bytes) -> str:
    """The id the graph's browser side keys a memory by: *raw* redacted.

    Two ids that differ only inside a redacted secret would redact alike, and the
    browser keys nodes, links and lights by this id, so one memory would hide the
    other. A redacted id carries a short digest keyed with *salt*, the layout
    file's own random key (``id_salt``), which tells them apart; without the key
    the digest cannot be checked against a guessed id. An id the chain leaves
    alone is sent as it is.
    """
    return _salted(raw, _redacted(raw), salt)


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
    return kinds or None


async def _ready_graph(request: web.Request, force: bool = False):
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
    from kiro_crew.memory_graph_service import graph_for

    graph = graph_for(Path(db_path))
    try:
        status = await asyncio.to_thread(graph.refresh, tier, force=force)
    except (OSError, sqlite3.Error):
        logger.exception("memory graph: layout refresh failed for %s", db_path)
        return None, None, None, _unavailable()
    return graph, tier, status, None


async def api_memory_graph_overview(request: web.Request) -> web.Response:
    # ``reconcile=1`` (Refresh, and the tab's periodic full re-read) reconciles
    # the layout whatever the store's stamps say, rate-limited per store; any
    # other value is the plain poll.
    force = request.query.get("reconcile") == "1"
    graph, _tier, status, refusal = await _ready_graph(request, force=force)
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
        gone = _gone(graph, since)
        clusters = graph.sidecar.clusters()
        for c in clusters:
            if c["label"] is not None:
                c["label"] = _redact_memory_field(c["label"])
        # ``revision`` moves whenever a node page could differ, so the browser
        # reads its memories again only when it does.
        return {
            "status": STATUS_READY,
            "clusters": clusters,
            **graph.sidecar.summary(),
            "revision": _nodes_revision(graph),
            **gone,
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
    graph, _tier, status, refusal = await _ready_graph(request)
    if refusal is not None:
        return refusal
    if status != STATUS_READY:
        return web.json_response({"status": status, "nodes": [], "cursor": None})

    def read() -> dict:
        nodes, nxt = graph.sidecar.nodes_in_box(box, kinds, limit=limit, cursor=cursor)
        from kiro_crew.memory_graph_service import node_labels

        labels = node_labels(graph.db_path, nodes)
        links = graph.sidecar.links([n["id"] for n in nodes])
        salt = graph.sidecar.id_salt()
        # Every string in the reply is redacted on its own, in one batch through the
        # process cache and the layout file's: the numbers, the kind and the cursor
        # (weights:weight:rowid) carry no memory text.
        raws = [n["id"] for n in nodes]
        ids = sorted({*raws, *(o for r in raws for o, _sim in links.get(r, []))})
        store = graph.sidecar.redaction_store
        shown_ids = graph_redact.redact_many(
            [(i, None) for i in ids], store, [(i, "id") for i in ids]
        )
        shown = dict(zip(ids, shown_ids))
        shown_labels = graph_redact.redact_many(
            [(labels.get(r, ""), LABEL_CHARS) for r in raws], store, [(r, "label") for r in raws]
        )
        for n, label in zip(nodes, shown_labels):
            raw = n["id"]
            n["id"] = _salted(raw, shown[raw], salt)
            # Its related memories, ``[other id, cosine]``: the canvas joins the ones it holds.
            n["links"] = [[_salted(o, shown[o], salt), sim] for o, sim in links.get(raw, [])]
            n["label"] = label
            # The Memories list's identity of the row, so a click opens it there.
            kind = _RECORD_KIND[n["kind"]]
            # The list redacts ids on its own, without the digest the graph adds.
            n["record"] = {"kind": kind, "id": shown[raw]}
            n["ref"] = record_ref(kind, raw)
        return {"status": STATUS_READY, "nodes": nodes, "cursor": nxt}

    try:
        response = web.json_response(await asyncio.to_thread(_read_at_one_layout, graph, read))
    except ValueError:
        return _bad("cursor is not one this route returned")
    # A page is up to 2,000 nodes, about 1.3 MB of JSON that gzip takes to a quarter:
    # a whole 23,000-memory store is 15 MB to a phone over a tunnel without it.
    response.enable_compression()
    return response


async def api_memory_graph_search(request: web.Request) -> web.Response:
    """What the list lists for ``q`` in ``mode``, each with its place and cluster."""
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


async def api_memory_graph_select(request: web.Request) -> web.Response:
    try:
        box = tuple(parse_box(request.query.get("bbox", "")))
        kinds = _kinds(request)
    except (FacetError, ValueError) as exc:
        return _bad(str(exc))
    q = request.query.get("q", "").strip()
    # The count is of what the canvas lights, so it reads the search's own mode.
    mode = request.query.get("mode", "words")
    if mode not in ("words", "meaning"):
        return _bad("mode is words or meaning")
    graph, tier, status, refusal = await _ready_graph(request)
    if refusal is not None:
        return refusal
    if status != STATUS_READY:
        return web.json_response({"status": status, "count": 0})

    def read() -> dict:
        # The box as every other reader resolves it (``memory_edit._with_box``): the
        # list it hands off to and a Copy of it take this same set.
        filters = {
            "box": list(box),
            "box_layout": graph.sidecar.revision(),
            "box_kinds": kinds or [],
        }
        ids = memory_edit._with_box(tier, filters, q, meaning=mode == "meaning")[BOX_IDS]
        # The count names the revision it was counted at: its hand-off reads the
        # box at exactly that one, and refuses it once a placement moved it.
        return {"status": STATUS_READY, "count": len(ids), "layout": filters["box_layout"]}

    try:
        return web.json_response(await asyncio.to_thread(_read_at_one_layout, graph, read))
    except memory_edit.MemoryEditError as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)
