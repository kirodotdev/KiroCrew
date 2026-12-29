"""``session_create(include_memory=..., include_lessons=...)``: one session's context scope.

The caller of ``session_create`` leaves stored memory, lessons or both out of the
session it opens. Each switch removes its own block and nothing else, a session
created without them is built with the arguments it always was, and the choice is
kept on the slot and its metadata line, so a restart keeps it.

The message cases run the real builder for a Bot's worker with both blocks populated,
since an "absent" check on an empty store passes with no gate.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import member_essential_context_helpers
import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from test_essential_delivery import build, provider

from kiro_crew import context as context_module
from kiro_crew import session_context_scope as scope
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.context import (
    CONTEXT_GROUP_LESSONS,
    CONTEXT_GROUP_MEMORY,
    CONTEXT_GROUP_PROJECT,
)
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

#: A test-owned home and a Bot whose worker session the builder renders.
env = member_essential_context_helpers.env

LESSON = "Split the pod before review"
MEMORY = "Preference anchor"
SCOPE_NOTE = "[CONTEXT SCOPE]"
BOTH = frozenset({CONTEXT_GROUP_MEMORY, CONTEXT_GROUP_LESSONS})


# ── the switches ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "withheld"),
    [
        ({}, frozenset()),
        ({"include_memory": True, "include_lessons": True}, frozenset()),
        ({"include_memory": None, "include_lessons": None}, frozenset()),
        ({"include_lessons": False}, frozenset({CONTEXT_GROUP_LESSONS})),
        ({"include_memory": False}, frozenset({CONTEXT_GROUP_MEMORY})),
        ({"include_memory": False, "include_lessons": False}, BOTH),
        ({"include_memory": False, "include_lessons": True}, frozenset({CONTEXT_GROUP_MEMORY})),
    ],
)
def test_only_a_false_switch_leaves_its_group_out(body, withheld):
    assert scope.withheld_from(body) == withheld


@pytest.mark.parametrize("switch", ["include_memory", "include_lessons"])
@pytest.mark.parametrize("value", ["false", 0, [], "no"])
def test_a_switch_that_is_not_a_boolean_is_refused_by_name(switch, value):
    with pytest.raises(scope.ContextScopeRefused, match=switch):
        scope.withheld_from({switch: value})


@pytest.mark.parametrize(
    ("line", "withheld"),
    [
        (["lessons"], frozenset({CONTEXT_GROUP_LESSONS})),
        (["lessons", "memory"], BOTH),
        # The project group is not one a session's creator can leave out.
        (["project", "lessons"], frozenset({CONTEXT_GROUP_LESSONS})),
        (None, frozenset()),
        ("lessons", frozenset()),
        ([1, "lessons"], frozenset()),
    ],
)
def test_a_metadata_line_restores_only_the_two_groups(line, withheld):
    assert scope.restored(line) == withheld


def test_a_slot_that_withholds_nothing_adds_no_argument():
    slot = SimpleNamespace(context_withheld=frozenset())
    assert scope.build_kwargs(slot) == {}
    assert scope.allocation_kwargs(slot) == {}
    # A slot built before the field existed reads the same.
    assert scope.build_kwargs(SimpleNamespace()) == {}
    assert scope.allocation_kwargs(SimpleNamespace()) == {}


def test_a_withheld_group_is_missing_from_the_groups_kept():
    slot = SimpleNamespace(context_withheld=frozenset({CONTEXT_GROUP_LESSONS}))
    assert scope.build_kwargs(slot) == {
        "context_groups": frozenset({CONTEXT_GROUP_MEMORY, CONTEXT_GROUP_PROJECT})
    }
    # Lessons alone leave the harness's own memory as it was.
    assert scope.allocation_kwargs(slot) == {}


def test_withheld_memory_keeps_the_harness_memory_out_too():
    slot = SimpleNamespace(context_withheld=frozenset({CONTEXT_GROUP_MEMORY}))
    assert scope.allocation_kwargs(slot) == {"include_memory": False}


@pytest.mark.parametrize(
    ("withheld", "applies"),
    [
        (frozenset(), True),
        (frozenset({CONTEXT_GROUP_LESSONS}), True),
        (frozenset({CONTEXT_GROUP_MEMORY}), False),
        (BOTH, False),
    ],
    ids=["defaults", "lessons-off", "memory-off", "both-off"],
)
def test_a_session_without_memory_reads_none_ahead_of_its_first_build(withheld, applies):
    """The early embed and memory read serve the memory block alone, so a session that
    is given none starts neither."""
    from kiro_crew.dashboard import chat_runner

    slot = SimpleNamespace(blocks_reads=False, context_withheld=withheld)
    assert chat_runner._startup_query_prewarm_applies(object(), slot, "hello", None) is applies


# ── what the worker's first message carries ──────────────────────────


def _message(env, monkeypatch, withheld: frozenset[str], *, after_compaction: bool = False) -> str:
    """A Bot worker's message, built as the chat turn builds it for its slot."""
    tier = context_module._vector_stores[env.store]
    monkeypatch.setattr(
        tier,
        "get_lessons_context",
        lambda **_kw: f"[Learned corrections]\n- {LESSON}\n[End of learned corrections]\n",
    )
    slot = SimpleNamespace(context_withheld=withheld)
    return build(
        env,
        provider(env.project, ACP_BACKEND_KAS),
        fresh=not after_compaction,
        needs_reinjection=after_compaction,
        project=str(env.project),
        **scope.build_kwargs(slot),
    )


@pytest.mark.parametrize(
    ("withheld", "has_lessons", "has_memory"),
    [
        (frozenset(), True, True),
        (frozenset({CONTEXT_GROUP_LESSONS}), False, True),
        (frozenset({CONTEXT_GROUP_MEMORY}), True, False),
        (BOTH, False, False),
    ],
    ids=["defaults", "lessons-off", "memory-off", "both-off"],
)
def test_each_switch_removes_its_own_block_and_no_other(
    env, monkeypatch, withheld, has_lessons, has_memory
):
    message = _message(env, monkeypatch, withheld)
    assert (LESSON in message) is has_lessons
    assert (MEMORY in message) is has_memory
    # The worker is told what its creator left out, and only then.
    assert (SCOPE_NOTE in message) is bool(withheld)
    # Neither switch touches the Bot's own rules.
    assert "Do not publish drafts." in message


@pytest.mark.parametrize(
    ("withheld", "has_lessons"),
    [(frozenset(), True), (frozenset({CONTEXT_GROUP_LESSONS}), False)],
    ids=["defaults", "lessons-off"],
)
def test_the_turn_after_a_compaction_keeps_the_scope(env, monkeypatch, withheld, has_lessons):
    """The re-injection brings lessons back only to a session that was given them."""
    message = _message(env, monkeypatch, withheld, after_compaction=True)
    assert (LESSON in message) is has_lessons
    # The notice went with the session start, so it comes back with it.
    assert (SCOPE_NOTE in message) is bool(withheld)


# ── the create route ─────────────────────────────────────────────────


def _create(state, caller, **kwargs):
    return asyncio.run(sc.create_session(state, caller_session_key=_key(caller), **kwargs))


def test_create_keeps_the_scope_on_the_slot_and_the_birth_line(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")

    created = _create(state, caller, context_withheld=BOTH)

    child = state.get_slot(created["target"])
    assert child is not None
    assert child.context_withheld == BOTH
    assert created["context_withheld"] == ["lessons", "memory"]
    line = state.conversation_log.get_metadata(slot_history_key(child))
    assert line.get(scope.META_KEY) == ["lessons", "memory"]


def test_create_without_a_switch_writes_none(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")

    created = _create(state, caller)

    child = state.get_slot(created["target"])
    assert child is not None and child.context_withheld == frozenset()
    assert "context_withheld" not in created
    assert scope.META_KEY not in state.conversation_log.get_metadata(slot_history_key(child))


def test_the_scope_survives_a_restart(tmp_path):
    """Restore reads the birth line back onto a fresh slot."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    created = _create(state, caller, context_withheld=frozenset({CONTEXT_GROUP_LESSONS}))
    line = state.conversation_log.get_metadata(slot_history_key(state.get_slot(created["target"])))

    fresh = _make_state(tmp_path).get_or_create_slot("restored")
    assert fresh.context_withheld == frozenset()
    codec._read_context_withheld(SimpleNamespace(meta=line, slot=fresh))

    assert fresh.context_withheld == frozenset({CONTEXT_GROUP_LESSONS})


def test_the_route_refuses_a_switch_that_is_not_a_boolean(tmp_path):
    """``"false"`` is truthy; a caller that asked for less must not get everything."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    request = MagicMock()
    request.app = {"state": state}
    request.path = "/api/session-control/create"
    request.method = "POST"
    request.headers = {"X-Session-Key": _key(caller)}
    request.get = lambda key, default=None: (
        True if key in ("internal_auth", "peer_verified") else default
    )

    async def _json() -> dict:
        return {"title": "w", "include_lessons": "false"}

    request.json = _json
    before = state.live_slot_count()
    resp = asyncio.run(handlers_sc.api_session_control_create(request))
    assert resp.status == 400
    assert state.live_slot_count() == before


# ── the MCP tool ─────────────────────────────────────────────────────


def _call(args: dict, reply: dict):
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    dash = InMemoryDashboardClient(
        {
            "GET /api/chat/slots": [{"key": "chat-1-100", "title": "Caller"}],
            "GET /api/chat/folders": [],
            "POST /api/session-control/create": lambda req: reply,
        }
    )
    out = TABLE.call(
        "session_create", args, ToolContext(dash, Caller.strict("dashboard:chat-1-100"))
    )
    creates = [r.body for r in dash.requests if r.path == "/api/session-control/create"]
    return out, creates


def test_session_create_sends_only_a_false_switch():
    reply = {"ok": True, "target": "chat-9", "title": "w", "context_withheld": ["lessons"]}

    _out, creates = _call({"title": "w", "include_lessons": False, "include_memory": True}, reply)

    assert creates[-1].get("include_lessons") is False
    assert "include_memory" not in creates[-1]


def test_session_create_without_a_switch_sends_the_body_it_always_sent():
    _out, creates = _call({"title": "w"}, {"ok": True, "target": "chat-9", "title": "w"})

    assert "include_lessons" not in creates[-1]
    assert "include_memory" not in creates[-1]


def test_session_create_with_crew_does_not_take_a_switch():
    _out, creates = _call(
        {"title": "w", "crew": "other-crew", "include_lessons": False},
        {"ok": True, "target": "chat-9", "title": "w"},
    )

    # Refused before anything is sent, never dropped.
    assert not creates
