"""A work-ledger read asks nothing about the worker of an item that is already closed.

``_row_with_flags`` derives ``stale`` from the worker's liveness (running, closed,
looping, loop held, pending work). A terminal item is never stale (``is_stale``), and
its ``orphaned`` and ``unpatrolled`` flags are False whatever its worker is doing, so
none of those reads can change its row. A conductor's board keeps every closed item,
and the reads run on the event loop for every row, so a read must skip them for a
closed item and keep them for an open one.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew import ledger_wake
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_ledger_read as read_route

CONDUCTOR = "chat-1-conductor"


def _open_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """Session recognition and the channel probe are their own suites' subject."""

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)


def _board(closed: int, open_items: int) -> None:
    """*closed* accepted items and *open_items* done-and-waiting ones, each with its worker."""
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    for index in range(closed + open_items):
        item_id = wl.apply_conductor_action(
            CONDUCTOR,
            "create",
            title=f"item {index}",
            acceptance={"kind": "file", "path": f"/srv/out/{index}.md"},
        )["item"].item_id
        wl.apply_conductor_action(
            CONDUCTOR, "bind", item_id=item_id, worker_session_key=f"chat-w{index}"
        )
        wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="done", artifacts={})
        if index < closed:
            wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict="pass")
            wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="accepted")


def _read(state: Any, query: str) -> dict[str, Any]:
    app = web.Application()
    app["state"] = state
    request = make_mocked_request(
        "GET", "/api/work-ledger" + query, app=app, headers={"X-Session-Key": CONDUCTOR}
    )
    request["internal_auth"] = True
    return json.loads(asyncio.run(routes.api_work_ledger_get(request)).text)


@pytest.mark.parametrize("closed", [20, 100])
@pytest.mark.parametrize("query", ["?compact=true", ""])
def test_a_closed_items_worker_is_not_looked_up(tmp_path, monkeypatch, closed, query):
    _open_route(monkeypatch)
    open_items = 5
    _board(closed, open_items)
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)
    lookups: Counter = Counter()
    for owner, name in (
        (read_route, "session_activity_for_key"),
        (ledger_wake, "worker_closed"),
        (ledger_wake, "worker_looping"),
        (ledger_wake, "worker_loop_held"),
    ):
        real = getattr(owner, name)

        def counted(*args, _real=real, **kwargs):
            lookups[args[-1]] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(owner, name, counted)

    doc = _read(state, query)

    closed_workers = {row["worker_session_key"] for row in doc["items"] if row["state"] != "open"}
    open_workers = {row["worker_session_key"] for row in doc["items"] if row["state"] == "open"}
    assert (len(closed_workers), len(open_workers)) == (closed, open_items)
    wasted = sum(count for key, count in lookups.items() if key in closed_workers)
    assert wasted == 0, (
        f"one work_ledger_read{query or ' (full)'} made {sum(lookups.values())} slot and loop "
        f"lookups, {wasted} of them for the workers of its {closed} closed items, whose "
        "flags cannot depend on them"
    )
    assert all(lookups[key] for key in open_workers), "an open item's worker must still be read"
    for row in doc["items"]:
        if row["state"] != "open":
            assert (row["stale"], row["orphaned"], row["unpatrolled"]) == (False, False, False)
