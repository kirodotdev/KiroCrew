"""Search what was said in one root's sessions, closed ones included.

``GET /api/chat/slots/{slot}/crew-workers/search?q=`` answers the Bot page's
Sessions tab when the person types a word the session list's own filter (title and
summary line) cannot see: a PR number, a ticket id, an error string. It is the
transcript search ``GET /api/sessions/search`` runs, narrowed to the sessions the
root's list and recap name: the live sessions stamped with the root
(``crew_workers._tree_workers``) and the closed ones the session tree says it
dispatched at any depth (``crew_workers._closed_workers``). Each row carries
``worker``, the session's slot key, which the tab opens.

Scoped by that tree rather than by the Bot's home folder: a folder holds what is
filed in it now, so a session moved out of it is missed, and the Bot's own thread
or a session the person filed there is found although the list does not show it
and its recap refuses it. The scope is applied before the scan window
(``session.search_scan_window``) is taken, as a folder scope is, so an old closed
session is still read however many newer sessions other chats hold.

The route takes the Crew panel's gate (``crew_workers._gate``): owner only, app
tokens refused.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.handlers import crew_workers
from kiro_crew.dashboard.handlers._shared import SESSION_SEARCH_TEXT_FIELDS
from kiro_crew.history import SEARCH_MIN_CHARS
from kiro_crew.security import redact
from kiro_crew.validation import sanitize_string

#: The most rows one answer carries, best match first.
SEARCH_LIMIT = 20
#: The one folder of the tree's scope: no folder id holds a NUL.
_TREE_FOLDER: Final = "\0crew-tree"


def _search(
    state: Any, root: str, q: str, live: list[str], live_keys: frozenset[str]
) -> dict[str, Any]:
    """BLOCKING. The reply body: *q* ranked over the transcripts of *root*'s tree, each
    row naming its worker, and ``scan`` when the tree holds more sessions than the scan
    window read. *live* is the root's live sessions; the closed ones come from the walk
    the list route keeps per root and session-tree epoch, so a query typed key by key
    does not walk the tree again."""
    from kiro_crew.history import transcript_stems
    from kiro_crew.search_coverage import search_scan
    from kiro_crew.search_folder_scope import FolderScope
    from kiro_crew.search_marks import mark_rows
    from kiro_crew.search_shown_text import installed_text, rules_added

    closed, _parents = crew_workers._closed_and_parents(
        crew_workers._root_cache(root), root, live_keys
    )
    workers = [w for w in dict.fromkeys([*live, *closed]) if w and w != root]
    if not workers:
        return {"sessions": []}
    log = state.conversation_log
    # A worker's transcript is ``dashboard:<slot>``, as the list and the recap read it,
    # under every file stem that key could occupy.
    files = {stem: worker for worker in workers for stem in transcript_stems(f"dashboard:{worker}")}
    scope = FolderScope.with_open_tabs(
        {_TREE_FOLDER}, list(files), lambda name: (name,), lambda _name: _TREE_FOLDER
    )
    rows: list[dict[str, Any]] = []
    # shortcut: only the newest ``session.search_scan_window`` sessions of the tree are
    # read, and ``scan`` says so; offer the older windows (``window=``, as the session
    # search does) if one Bot's tree outgrowing the window turns out to be common.
    found = log.search_sessions(q, SEARCH_LIMIT, folders=scope)
    for row in found:
        # The scope also admits a file whose name only folds to one of the tree's (a
        # stacked ``dashboard_`` prefix a resume left): the same conversation.
        worker = files.get(log._canonical_key(str(row.get("key") or "")))
        if worker is None:
            continue
        for field in SESSION_SEARCH_TEXT_FIELDS:
            value = row.get(field)
            if value:
                row[field] = installed_text(value) if rules_added() else redact(value)
        row["worker"] = worker
        rows.append(row)
    mark_rows(rows, q)
    body: dict[str, Any] = {"sessions": rows}
    scan = search_scan(found)
    if scan is not None:
        body["scan"] = scan
    return body


async def api_crew_worker_search(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/crew-workers/search -- the root's sessions holding ``q``.

    ``q`` is the search string (2 characters at least, else no rows). Answers
    ``{sessions}``, at most :data:`SEARCH_LIMIT` rows of ``GET /api/sessions/search``
    with ``worker`` added, best match first, and that route's ``scan``
    (``{start, searched, total}``) when the tree holds more sessions than the scan
    window read.
    """
    refused = await crew_workers._gate(request, "crew_mode.search")
    if refused is not None:
        return refused
    state = request.app["state"]
    root = request.match_info.get("slot", "")
    rows = await crew_workers._stamped_rows(state)
    if not (crew_workers._live_root(rows, root)[0] or crew_workers._closed_root_kind(state, root)):
        return crew_workers._not_root()
    q = sanitize_string(request.query.get("q", "")).strip()[:256]
    if len(q) < SEARCH_MIN_CHARS or not getattr(state, "conversation_log", None):
        return web.json_response({"sessions": []})
    live = [str(r.get("key")) for r in crew_workers._tree_workers(rows, root)]
    live_keys = frozenset(str(r.get("key")) for r in rows)
    body = await asyncio.to_thread(_search, state, root, q, live, live_keys)
    return web.json_response(body)
