"""``memory_recall`` ``open``: the stored span position and the source checks."""

from __future__ import annotations

import json

import pytest
from member_memory_helpers import declare_v2_store
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import context, memory_record_position
from kiro_crew.dashboard.handlers import memory_member
from kiro_crew.history_derivation import TranscriptWithheld
from kiro_crew.memory_recall_open import (
    NOTICE_MEMBER_ONLY,
    NOTICE_NO_POSITION,
    NOTICE_UNAVAILABLE,
    open_memory,
)
from kiro_crew.memory_recall_open_render import EXCERPT_OPEN, render_open
from kiro_crew.vector_memory import open_member_database

env = _member_env

STORE = "member-alice"


def _rows(n: int) -> list[dict]:
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"turn {i}",
            "ts": f"2026-12-01T10:00:{i:02d}.000000+00:00",
            "meta": {"mid": f"m-{i:016x}"},
        }
        for i in range(n)
    ]


class _Log:
    """The four reads ``open_memory`` makes of a conversation log."""

    def __init__(self, rows: list[dict], meta: dict | None = None, exists: bool = True):
        self.rows, self.meta, self.exists = rows, meta or {}, exists
        self.withheld = False

    def has_log(self, key: str) -> bool:
        return self.exists

    def get_metadata(self, key: str) -> dict:
        return dict(self.meta) if key == "s1" else {}

    def derive_messages_chained_full_with_keys(self, key: str):
        if self.withheld:
            raise TranscriptWithheld(key)
        return list(self.rows), (key,)


@pytest.fixture
def store(tmp_path, monkeypatch):
    from kiro_crew import memory_stores

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    monkeypatch.setattr(context, "store_of_session", lambda _log, key: STORE)
    directory = declare_v2_store(tmp_path, STORE)
    tier = open_member_database(
        directory / "memory.db", member_id="alice", store_id=STORE, embedding_dim=4
    )
    yield tier
    tier.close()


def _consolidate(tier, rows: list[dict], quote: str) -> None:
    tier.apply_consolidation(
        source_id="span-1",
        session_key="s1",
        source_total=len(rows),
        result={
            "semantic": [
                {
                    "key": "project.choice",
                    "value": "use sqlite",
                    "confidence": 0.9,
                    "metadata": {"source_ref": quote},
                }
            ]
        },
        snapshot={},
        messages=rows,
        generation=3,
    )


def test_position_is_stored_beside_the_model_quote(store) -> None:
    rows = _rows(40)
    _consolidate(store, rows[10:16], "USER: 'use sqlite'")
    position = memory_record_position.read(store.db, "key:project.choice")
    assert position is not None
    assert (position.session_key, position.generation) == ("s1", 3)
    assert (position.first_ts, position.last_ts) == (rows[10]["ts"], rows[15]["ts"])
    assert (position.first_mid, position.last_mid) == ("m-000000000000000a", "m-000000000000000f")
    answer = open_memory(_Log(rows), store, STORE, "key:project.choice", "s1")
    assert answer["memory"]["quote"] == "USER: 'use sqlite'"
    shown = [turn["text"] for turn in answer["turns"]]
    assert shown == [f"turn {i}" for i in range(8, 18)]
    assert [t["in_span"] for t in answer["turns"]] == [False] * 2 + [True] * 6 + [False] * 2
    assert EXCERPT_OPEN in render_open(answer)


def test_rotation_moves_indices_but_ts_still_finds_the_span(store) -> None:
    rows = _rows(40)
    _consolidate(store, rows[10:16], "q")
    # A rotation renumbers every kept row; the reader serves archive + live in order.
    answer = open_memory(_Log(rows[5:]), store, STORE, "key:project.choice", "s1")
    assert [t["text"] for t in answer["turns"] if t["in_span"]][0] == "turn 10"


@pytest.mark.parametrize(
    "case",
    ["deleted", "temporary", "incognito", "rewritten", "withheld", "other_store", "workspace"],
)
def test_restricted_sources_show_only_the_quote(store, monkeypatch, case) -> None:
    rows = _rows(40)
    _consolidate(store, rows[10:16], "USER: 'use sqlite'")
    log = _Log(rows)
    if case == "deleted":
        log.exists = False
    elif case in ("temporary", "incognito"):
        log.meta = {"memory_mode": case}
    elif case == "rewritten":
        log.rows = rows[:12] + rows[16:]
    elif case == "withheld":
        log.withheld = True
    elif case == "other_store":
        monkeypatch.setattr(context, "store_of_session", lambda _log, key: "member-bob")
    elif case == "workspace":
        log.meta = {"workspace": "other"}
    answer = open_memory(log, store, STORE, "key:project.choice", "caller")
    assert "turns" not in answer
    assert answer["notice"] == NOTICE_UNAVAILABLE
    assert answer["memory"]["quote"] == "USER: 'use sqlite'"


def test_a_memory_without_a_position_says_so(store) -> None:
    store.set_semantic("project.legacy", "kept", 0.9, "manual")
    answer = open_memory(_Log(_rows(4)), store, STORE, "key:project.legacy", "s1")
    assert answer["notice"] == NOTICE_NO_POSITION
    assert open_memory(_Log([]), store, STORE, "key:missing", "s1")["code"] == "memory_not_found"


def test_a_long_span_keeps_its_ends_and_counts_the_gap(store) -> None:
    rows = _rows(80)
    _consolidate(store, rows[5:70], "q")
    answer = open_memory(_Log(rows), store, STORE, "key:project.choice", "s1")
    assert len(answer["turns"]) == 20
    assert answer["omitted_turns"] == 65 - 16
    span = [t["text"] for t in answer["turns"] if t["in_span"]]
    assert span[0] == "turn 5" and span[-1] == "turn 69"
    assert f"… {65 - 16} turns omitted …" in render_open(answer)


@pytest.mark.asyncio
async def test_a_global_memory_shows_its_text_and_quote_but_no_turns(
    env, _floor_monkeypatch
) -> None:
    tier = env.tiers[""]
    tier._faiss_index = None
    tier.set_semantic(
        "pref.weekend",
        "plan on Thursdays",
        0.9,
        "manual",
        metadata={"source_ref": "USER: 'Thursday evenings'"},
    )

    async def opened(record_id: str):
        query = {"mode": "open", "id": record_id, "store": "default"}
        return await memory_member.api_memory_recall(request(env, query=query, owner=True))

    response = await opened("key:pref.weekend")
    assert response.status == 200
    answer = json.loads(response.text)
    assert "turns" not in answer and answer["notice"] == NOTICE_MEMBER_ONLY
    assert render_open(answer).splitlines() == [
        '[memory:key:pref.weekend] pref.weekend: "plan on Thursdays"',
        "Quote: USER: 'Thursday evenings'",
        NOTICE_MEMBER_ONLY,
    ]
    assert (await opened("key:missing")).status == 404
