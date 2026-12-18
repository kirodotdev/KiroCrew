"""The memory graph's live activity frame: ids only, to owner sockets only."""

import asyncio
import json
import re
import threading
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_graph_activity as activity
from kiro_crew.dashboard.handlers import memory_member

env = _member_env


class _Socket:
    def __init__(self, closed: bool = False) -> None:
        self.closed = closed


class _Sockets:
    """An owner socket set and the frames ``broadcast_ws_owners`` was handed."""

    def __init__(self, *, open_sockets: int = 1) -> None:
        self.clients = {_Socket() for _ in range(open_sockets)}
        self.frames: list[tuple[str, dict]] = []
        self.sent = asyncio.Event()

    def attach(self, state) -> None:
        state._owner_ws_clients = self.clients

        def send(kind, data):
            self.frames.append((kind, data))
            self.sent.set()

        state.broadcast_ws_owners = send


def test_a_frame_names_ids_kind_store_and_time_and_nothing_else():
    frame = activity.activity_frame(
        "member-alice", activity.RECALL, ["user.a", "", None, "user.a", "lesson.b"], now=12.5
    )
    assert frame == {
        "store": "member-alice",
        "kind": "recall",
        "ids": ["user.a", "lesson.b"],
        "ts": 12.5,
    }
    assert activity.activity_frame("", activity.SESSION_START, []) is None
    assert activity.activity_frame("default", activity.RECALL, ["user.a"])["store"] == ""
    with pytest.raises(ValueError):
        activity.activity_frame("", "search", ["user.a"])


def test_a_frame_keeps_every_id_it_is_given():
    frame = activity.activity_frame("", activity.RECALL, [f"user.n{i}" for i in range(500)])
    assert frame is not None and len(frame["ids"]) == 500


def test_a_frame_names_every_placed_memory_in_its_order(monkeypatch, tmp_path):
    from kiro_crew import memory_graph_service, memory_stores
    from kiro_crew.dashboard.handlers import memory_graph_layout_api

    keys = [f"lesson.n{i}" for i in range(100)]
    # 100 read memories over 70 topics: the last 30 share a topic with an earlier
    # one, and all go out, since a kind filter can hide the earlier one.
    topic = {key: (float(i), 0.0, i % 70) for i, key in enumerate(keys)}
    sidecar = SimpleNamespace(
        placed=lambda ids: {i: topic[i] for i in ids if i in topic},
        revision=lambda: "L1",
        meta=lambda: {},
        id_salt=lambda: b"k" * 16,
    )
    monkeypatch.setattr(memory_stores, "resolve_store_path", lambda store: tmp_path / "memory.db")
    monkeypatch.setattr(
        memory_graph_service, "graph_for", lambda db: SimpleNamespace(sidecar=sidecar)
    )
    frame = activity._located_frame(
        "", activity.SESSION_START, [keys[0], "user.unplaced", *keys[1:]]
    )
    gid = memory_graph_layout_api._graph_id
    assert frame is not None
    assert frame["ids"] == [gid(k, b"k" * 16) for k in keys]
    assert frame["clusters"] == {gid(k, b"k" * 16): i % 70 for i, k in enumerate(keys)}
    # A read the layout places none of would light nothing: no frame.
    assert activity._located_frame("", activity.RECALL, ["user.unplaced"]) is None


def test_nothing_is_sent_without_an_open_owner_socket():
    state = SimpleNamespace()
    sockets = _Sockets(open_sockets=0)
    sockets.attach(state)
    state._owner_ws_clients = {_Socket(closed=True)}
    activity.announce(state, "", activity.RECALL, ["user.a"])
    assert sockets.frames == []
    # A state with no owner socket set at all is the same.
    activity.announce(SimpleNamespace(), "", activity.RECALL, ["user.a"])


def test_recalled_ids_take_lessons_facts_and_experiences_by_their_graph_ids():
    payload = {
        "retrieval": {
            "facts": [{"key": "user.a", "snippet": "x"}, {"id": "markdown:notes.md"}],
            "episodes": [{"id": "ep-1", "text": "y"}],
        }
    }
    assert activity.recalled_ids(payload, ["lesson.z"]) == ["lesson.z", "user.a", "ep-1"]
    assert activity.recalled_ids(None) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "member-alice"])
async def test_a_recall_tells_the_owner_graph_which_memories_it_read_and_no_text(env, name):
    tier = env.tiers[name]
    secret = "PostgreSQL database decision PRIVATE_TEXT_SENTINEL"
    assert tier.write_episodic(secret, importance=1.0, defer_embedding=True)
    episode = tier.get_episodic_list()[0]["id"]
    # A frame needs the layout: the graph names memories by its keyed digests.
    from kiro_crew import memory_graph_service
    from kiro_crew.dashboard.handlers import memory_graph_layout_api

    graph = memory_graph_service.graph_for(Path(tier._db_path))
    for _ in range(3):
        overview = await memory_graph_layout_api.api_memory_graph_overview(
            request(env, query={"store": name or "default"}, owner=True)
        )
        if json.loads(overview.text)["status"] == memory_graph_service.STATUS_READY:
            break
        await asyncio.to_thread(graph.wait_for_build, 50)
    else:
        raise AssertionError("the layout never became ready")
    sockets = _Sockets()
    sockets.attach(env.state)

    response = await memory_member.api_memory_recall(
        request(env, query={"q": "PostgreSQL database", "store": name or "default"}, owner=True)
    )

    assert response.status == 200
    await asyncio.wait_for(sockets.sent.wait(), timeout=30)
    assert [kind for kind, _ in sockets.frames] == [activity.FRAME]
    frame = sockets.frames[0][1]
    assert frame["kind"] == "recall" and frame["store"] == name
    assert memory_graph_layout_api._graph_id(episode, graph.sidecar.id_salt()) in frame["ids"]
    assert episode not in json.dumps(frame)
    # Only ids and numeric layout identities are added, never memory text.
    assert set(frame) <= {"store", "kind", "ids", "ts", "layout", "clusters"}
    assert {"store", "kind", "ids", "ts"} <= set(frame)
    assert "PRIVATE_TEXT_SENTINEL" not in json.dumps(frame)


@pytest.mark.asyncio
async def test_a_recall_announces_the_stored_id_of_a_key_that_redaction_changes(env, monkeypatch):
    from kiro_crew.testing import synthetic_credentials

    tier = env.tiers[""]
    token = synthetic_credentials.github_classic()
    key = f"user.{token}"
    assert tier.set_semantic("user.secret", "zebra stripes", 0.9, "user_explicit") is None
    with tier._db_lock:
        tier.db.execute("UPDATE semantic_memory SET key = ? WHERE key = ?", (key, "user.secret"))
        tier.db.commit()
    announced: list[list[str]] = []
    monkeypatch.setattr(
        activity, "announce", lambda state, store, kind, ids: announced.append(list(ids))
    )
    sockets = _Sockets()
    sockets.attach(env.state)

    response = await memory_member.api_memory_recall(
        request(env, query={"q": "zebra stripes", "store": "default"}, owner=True)
    )

    assert response.status == 200
    assert token[4:] not in response.text
    # The node route salts the stored key, so only the stored key can light its node.
    assert announced and key in announced[0]


@pytest.mark.asyncio
async def test_a_recall_lights_only_the_rows_its_reply_kept_when_two_keys_redact_alike(
    env, monkeypatch
):
    from kiro_crew.testing import synthetic_credentials

    kept_key = "user." + synthetic_credentials.github_classic(seed=1)
    dropped_key = "user." + synthetic_credentials.github_classic(seed=2)
    keys = [kept_key, *(f"user.filler{i}" for i in range(12)), dropped_key]

    async def recall(fn, *args, **kwargs):
        # Ranked best first; the reply's budget drops whole rows off the tail.
        rows = [
            {"id": f"fact-{i}", "key": key, "snippet": "zebra stripes " + "x" * 240}
            for i, key in enumerate(keys)
        ]
        return {"retrieval": {"facts": rows, "episodes": []}}

    monkeypatch.setattr(memory_member, "run_in_embed_pool", recall)
    announced: list[list[str]] = []
    monkeypatch.setattr(
        activity, "announce", lambda state, store, kind, ids: announced.append(list(ids))
    )
    _Sockets().attach(env.state)

    response = await memory_member.api_memory_recall(
        request(env, query={"q": "zebra stripes", "store": "default"}, owner=True)
    )

    assert response.status == 200
    returned = {row["id"] for row in json.loads(response.text)["retrieval"]["facts"]}
    assert "fact-0" in returned and f"fact-{len(keys) - 1}" not in returned
    # Both keys redact to one text; only the row the reply carried may light.
    assert announced and kept_key in announced[0] and dropped_key not in announced[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("lessons_kept", [True, False])
async def test_a_recall_lights_its_lessons_only_when_the_reply_still_carries_them(
    env, monkeypatch, lessons_kept
):
    from kiro_crew import injection_receipts

    async def recall_with_a_lesson(fn, *args, **kwargs):
        injection_receipts.note_recalled_lessons([({"key": "lesson.a"}, "use rg")])
        return {"lessons_context": "use rg", "retrieval": {"facts": [], "episodes": []}}

    real_bound = memory_member.bound_recall_payload

    def bound(payload, **kwargs):
        out = real_bound(payload, **kwargs)
        # The transport budget can drop the whole lesson block from the reply.
        return out if lessons_kept else {**out, "lessons_context": ""}

    monkeypatch.setattr(memory_member, "run_in_embed_pool", recall_with_a_lesson)
    monkeypatch.setattr(memory_member, "bound_recall_payload", bound)
    announced: list[list[str]] = []
    monkeypatch.setattr(
        activity, "announce", lambda state, store, kind, ids: announced.append(list(ids))
    )
    _Sockets().attach(env.state)

    response = await memory_member.api_memory_recall(
        request(env, query={"q": "search tool", "store": "default"}, owner=True)
    )

    assert response.status == 200
    assert len(announced) == 1
    assert ("lesson.a" in announced[0]) is lessons_kept


@pytest.mark.asyncio
async def test_a_recall_with_no_owner_dashboard_open_sends_nothing(env):
    tier = env.tiers[""]
    assert tier.write_episodic("PostgreSQL database decision", importance=1.0, defer_embedding=True)
    sockets = _Sockets(open_sockets=0)
    sockets.attach(env.state)

    response = await memory_member.api_memory_recall(
        request(env, query={"q": "PostgreSQL database", "store": "default"}, owner=True)
    )

    assert response.status == 200
    assert sockets.frames == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", activity.KINDS)
async def test_announcement_locates_both_read_kinds_without_node_tiles(monkeypatch, tmp_path, kind):
    from kiro_crew import memory_graph_service, memory_stores
    from kiro_crew.dashboard.handlers import memory_graph_layout_api

    loop_thread = threading.get_ident()
    context = ContextVar("activity_request", default=False)
    context.set(True)
    queried = []
    path = tmp_path / "memory.db"
    monkeypatch.setattr(memory_stores, "resolve_store_path", lambda store: path)

    def placed(ids):
        assert threading.get_ident() != loop_thread
        assert context.get() is True
        queried.append(ids)
        return {ids[0]: (0.0, 0.0, 7), ids[-1]: (1.0, 1.0, 9)}

    sidecar = SimpleNamespace(
        placed=placed, revision=lambda: "L1", meta=lambda: {}, id_salt=lambda: b"k" * 16
    )
    monkeypatch.setattr(
        memory_graph_service, "graph_for", lambda db: SimpleNamespace(sidecar=sidecar)
    )
    state = SimpleNamespace()
    sockets = _Sockets()
    sockets.attach(state)
    activity.announce(state, "member-alice", kind, [f"user.n{i}" for i in range(500)])
    await asyncio.wait_for(sockets.sent.wait(), timeout=30)
    frame = sockets.frames[0][1]
    assert queried == [[f"user.n{i}" for i in range(500)]]
    assert frame["layout"] == "L1"
    gid = memory_graph_layout_api._graph_id
    assert frame["ids"] == [gid("user.n0", b"k" * 16), gid("user.n499", b"k" * 16)]
    assert frame["clusters"] == {gid("user.n0", b"k" * 16): 7, gid("user.n499", b"k" * 16): 9}
    assert "user.n" not in json.dumps(frame)
    assert set(frame) == {"store", "kind", "ids", "ts", "layout", "clusters"}
    assert frame["kind"] == kind and frame["store"] == "member-alice"


def test_activity_clusters_use_opaque_ids_and_detect_a_layout_change(monkeypatch, tmp_path):
    from kiro_crew import memory_graph_service, memory_stores
    from kiro_crew.dashboard.handlers import memory_graph_layout_api

    revisions = iter(["L1", "L2"])
    sidecar = SimpleNamespace(
        placed=lambda ids: {ids[0]: (0.0, 0.0, 7)},
        revision=lambda: next(revisions),
        meta=lambda: {},
        id_salt=lambda: b"k" * 16,
    )
    monkeypatch.setattr(memory_stores, "resolve_store_path", lambda store: tmp_path / "memory.db")
    monkeypatch.setattr(
        memory_graph_service, "graph_for", lambda db: SimpleNamespace(sidecar=sidecar)
    )
    monkeypatch.setattr(memory_graph_layout_api, "_redacted", lambda value: "redacted-id")
    frame = activity._located_frame("", activity.RECALL, ["private-id"])
    # The id the node route drew for this memory: a keyed digest, no text.
    drawn = memory_graph_layout_api._graph_id("private-id", b"k" * 16)
    assert re.fullmatch(r"m[0-9a-f]{16}", drawn)
    assert frame["ids"] == [drawn]
    assert frame["clusters"] == {drawn: 7}
    assert frame["layout"] == memory_graph_layout_api.LAYOUT_CHANGED
    assert "private-id" not in json.dumps(frame)


def test_activity_sends_nothing_if_layout_lookup_fails(monkeypatch):
    from kiro_crew import memory_stores

    def unavailable(store):
        raise OSError("layout unavailable")

    monkeypatch.setattr(memory_stores, "resolve_store_path", unavailable)
    # The graph names memories only by the layout's digests: a raw key lights nothing.
    assert activity._located_frame("", activity.RECALL, ["user.a"]) is None
