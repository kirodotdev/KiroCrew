"""The layout revision a graph reply names (``_read_at_one_layout``).

A placement under the same build (a memory placed by a reconcile) moves the
revision's placement counter; a rebuild moves its build. Helpers and the ``env``
fixture are the layout API tests' own (test_memory_graph_layout_api.py).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from test_memory_graph_layout_api import _ready, _seed, _tier

from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")


class _Sidecar:
    def __init__(self, revisions):
        self._revisions = iter(revisions)

    def revision(self):
        return next(self._revisions)


class _Graph:
    def __init__(self, revisions):
        self.sidecar = _Sidecar(revisions)


def _read():
    return {"status": "ready"}


def test_a_reply_read_across_a_placement_names_the_newer_placement():
    # A placement landed mid-read: the same build, where every other row kept its place.
    same = api._read_at_one_layout(_Graph(["123.5.7", "123.5.8"]), _read)
    assert same["layout"] == "123.5.8"
    # A rebuild adopted mid-read: another build.
    other = api._read_at_one_layout(_Graph(["123.5.7", "124.0.1"]), _read)
    assert other["layout"] == api.LAYOUT_CHANGED


@pytest.mark.asyncio
async def test_a_box_count_names_the_revision_it_counted_at(env, monkeypatch):
    """A placement that lands just after the box was counted does not relabel the
    count: the hand-off reads the box at the revision counted, so it never takes
    a row the count did not hold."""
    tier = _tier(env, "default")
    _seed(tier, 30)
    await _ready(env, "default")
    graph = memory_graph_service.graph_for(Path(tier._db_path))
    counted = graph.sidecar.revision()
    # The box read the hand-off shares: the check of the revision and the ids in one go.
    real = graph.sidecar.ids_at_revision

    def then_a_placement(*args, **kwargs):
        found = real(*args, **kwargs)
        db = sqlite3.connect(graph.sidecar.path)
        db.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'positions'")
        db.commit()
        db.close()
        return found

    monkeypatch.setattr(graph.sidecar, "ids_at_revision", then_a_placement)
    every = [[c["id"], -1e9, -1e9, 1e9, 1e9] for c in graph.sidecar.clusters()]
    response = await api.api_memory_graph_select(
        request(env, query={"store": "default"}, body={"boxes": every}, owner=True)
    )
    assert response.status == 200, response.text
    body = json.loads(response.text)
    assert graph.sidecar.revision() != counted
    assert body["layout"] == counted and body["count"] == 30
