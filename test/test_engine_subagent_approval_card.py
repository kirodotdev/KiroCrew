"""What an approval card of a KAS engine turn shows beyond any other card. Display only.

A dispatch's approval request names the call and not the task, so the card is given
the task the dispatch frame named. A child's call request names the sub-agent that
asked (``_meta.kiro.requester.subagent``) when the engine reports it, and the card
is given that name. Neither field is read by a gate, a grant or the audit, and
outside an engine turn, or when the engine reports neither, the card is as it was.

The request frames below are the shapes kiro-cli 3.5.0 sent in a real run, cut to
the fields read.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp import session_handle_native_children as children
from kiro_crew.dashboard import engine_subagent_cards as cards

CALL = "invoke_subagent_toolu_bdrk_019Hyz9XEeDzAmxkRpDxDj4q"
SUBTASK = "31c14746-6447-4300-8ee9-074e74540ae3"
PROMPT = "Run this exact shell command: sleep 20; echo one"

DISPATCH_REQUEST = {
    "sessionId": "sess_c08ed9e2",
    "toolCall": {"toolCallId": CALL, "status": "pending", "title": "Sub-agent: kirocrew-helper"},
    "_meta": {"kiro": {"toolId": "invoke_sub_agent", "requester": {"sessionId": "sess_c08ed9e2"}}},
}
CHILD_REQUEST = {
    "sessionId": "sess_c08ed9e2",
    "toolCall": {
        "toolCallId": "run_command_toolu_1",
        "status": "pending",
        "title": "sleep 20; echo one",
    },
    "_meta": {
        "kiro": {
            "toolId": "run_command",
            "requester": {
                "sessionId": "sess_c08ed9e2",
                "subagent": {"agentSubtaskId": SUBTASK, "agentName": "kirocrew-helper", "depth": 1},
            },
        }
    },
}


def _roster(status: str = "pending", prompt: Any = PROMPT) -> list[dict[str, Any]]:
    handle = SimpleNamespace(
        _prompt_or_tool_seen=False, _kas_subagent_roster={}, _note_native_child=lambda sid: True
    )
    frame = {
        "sessionUpdate": "tool_call",
        "toolCallId": CALL,
        "title": "Sub-agent: kirocrew-helper",
        "status": status,
        "rawInput": {"name": "kirocrew-helper", "prompt": prompt},
        "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": SUBTASK}},
    }
    [event] = children._handle_kas_subagent(handle, frame) or []
    return event.subagents


def _turn(*, engine: bool) -> Any:
    return SimpleNamespace(_engine_children=engine, _engine_dispatch_tasks={})


def _event(call: str = CALL, asker: str = "") -> Any:
    return SimpleNamespace(tool_call_id=call, requesting_subagent=asker)


def test_a_child_request_names_its_asker_and_a_dispatch_request_names_none() -> None:
    assert children.kas_requesting_subagent(CHILD_REQUEST) == "kirocrew-helper"
    assert children.kas_requesting_subagent(DISPATCH_REQUEST) == ""


def test_an_engine_that_does_not_report_the_asker_gives_nothing() -> None:
    for params in (
        {},
        {"_meta": {"kiro": {}}},
        {"_meta": {"kiro": {"requester": "x"}}},
        {"_meta": {"kiro": {"requester": {"subagent": {"agentName": 7}}}}},
        "not a mapping",
    ):
        assert children.kas_requesting_subagent(params) == ""


def test_the_asker_name_is_bounded() -> None:
    params = {"_meta": {"kiro": {"requester": {"subagent": {"agentName": "a" * 50_000}}}}}
    # Kept to what the card shows of it plus the reach of the card's own cut.
    held = children.kas_requesting_subagent(params)
    assert len(held) == children.REQUESTER_NAME_CAP + children.NATIVE_CHILD_SHOWN_LOOKAHEAD
    shown = cards.approval_card_fields(_turn(engine=True), _event("run_command_toolu_1", held))
    assert len(shown["asked_by_subagent"]) == cards.ASKER_MAX == children.REQUESTER_NAME_CAP


def test_the_roster_row_keeps_the_dispatch_call_id() -> None:
    [row] = _roster()
    assert row["dispatch_call"] == CALL


def test_a_dispatch_card_of_an_engine_turn_shows_the_task() -> None:
    turn = _turn(engine=True)
    cards.remember_dispatch_tasks(turn._engine_dispatch_tasks, _roster())
    assert cards.approval_card_fields(turn, _event()) == {"subagent_task": PROMPT}


def test_a_child_call_card_of_an_engine_turn_names_the_asker() -> None:
    turn = _turn(engine=True)
    assert cards.approval_card_fields(turn, _event("run_command_toolu_1", "kirocrew-helper")) == {
        "asked_by_subagent": "kirocrew-helper"
    }
    # The engine did not name the asker: the card is as it was.
    assert cards.approval_card_fields(turn, _event("run_command_toolu_1", "")) == {}


def test_a_kas_turn_without_the_preview_still_shows_the_task_and_the_asker() -> None:
    """Every KAS chat names a sub-agent's dispatch ``Sub-agent: <name>`` and keeps its
    task on the roster row, preview or not. A card that dropped them had nothing to
    show under its title (Slack report, 0.13.1.2)."""
    turn = _turn(engine=False)
    cards.remember_dispatch_tasks(turn._engine_dispatch_tasks, _roster())
    assert cards.approval_card_fields(turn, _event()) == {"subagent_task": PROMPT}
    assert cards.approval_card_fields(turn, _event("run_command_toolu_1", "kirocrew-helper")) == {
        "asked_by_subagent": "kirocrew-helper"
    }


def test_a_card_with_no_dispatch_row_and_no_asker_gains_no_field() -> None:
    """Only KAS writes either input (``dispatch_call`` on a roster row, the asker on a
    permission event), so every other harness's card is as it was."""
    turn = _turn(engine=False)
    cards.remember_dispatch_tasks(turn._engine_dispatch_tasks, [{"sessionId": "s", "prompt": "p"}])
    assert cards.approval_card_fields(turn, _event()) == {}
    assert cards.approval_card_fields(turn, _event("run_command_toolu_1", "")) == {}


def test_the_card_builder_redacts_and_bounds_the_task() -> None:
    """The fields come back as the engine gave them; the card's own builder, its
    output boundary, redacts and cuts each before it lands on the row."""
    from kiro_crew.security import redact_and_truncate
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic(seed=7)
    turn = _turn(engine=True)
    cards.remember_dispatch_tasks(
        turn._engine_dispatch_tasks, _roster(prompt=f"push {token} " + "x" * 5000)
    )
    raw = cards.approval_card_fields(turn, _event())["subagent_task"]
    shown = redact_and_truncate(raw, cards.APPROVAL_TASK_MAX)
    assert token not in shown
    assert len(shown) == cards.APPROVAL_TASK_MAX


@pytest.mark.asyncio
async def test_the_approval_card_a_turn_shows_carries_the_task_redacted_and_cut() -> None:
    """Through a real dashboard turn: a KAS engine dispatch waits on its approval in a
    session that mounted the engine's tool (the ``kas_subagents`` preview on), and the
    card frame the turn sends carries the dispatch's task with the credential redacted
    and the text cut to ``APPROVAL_TASK_MAX``. Redaction is on here because this test
    publishes the owner's setting as on (``redaction_seams.publish(False)``)."""
    from engine_turn_helpers import registered, session
    from turn_harness import APPROVED, TurnScript, run_turn

    from kiro_crew import redaction_seams
    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        EVENT_SUBAGENT_LIST,
        STOP_REASON_END_TURN,
        AcpEvent,
    )
    from kiro_crew.testing.synthetic_credentials import github_classic

    redaction_seams.publish(False)
    token = github_classic(seed=7)
    events = [
        AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=_roster(prompt=f"push {token} " + "x" * 5000)),
        AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="req-1",
            tool_call_id=CALL,
            title="Sub-agent: kirocrew-helper",
            tool_kind="other",
        ),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    record = await run_turn(
        TurnScript(events=events, answers={"req-1": APPROVED}, provider=session(registered())),
        config={"dashboard": {"feature_previews": {"kas_subagents": True}}},
    )

    [card] = record.approval_cards
    task = card["meta"]["subagent_task"]
    assert token not in task
    assert len(task) == cards.APPROVAL_TASK_MAX


@pytest.mark.asyncio
async def test_a_kas_chat_without_the_preview_carries_the_task_on_its_card() -> None:
    """Through a real dashboard turn with the ``kas_subagents`` preview off: the
    dispatch's approval card still carries the task it was given."""
    from engine_turn_helpers import registered, session
    from turn_harness import APPROVED, TurnScript, run_turn

    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        EVENT_SUBAGENT_LIST,
        STOP_REASON_END_TURN,
        AcpEvent,
    )

    events = [
        AcpEvent(kind=EVENT_SUBAGENT_LIST, subagents=_roster()),
        AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="req-1",
            tool_call_id=CALL,
            title="Sub-agent: kirocrew-helper",
            tool_kind="other",
        ),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    record = await run_turn(
        TurnScript(
            events=events, answers={"req-1": APPROVED}, provider=session(registered(mounted_for=""))
        ),
    )

    [card] = record.approval_cards
    assert card["meta"]["subagent_task"] == PROMPT


def test_the_remembered_tasks_are_bounded() -> None:
    tasks: dict[str, str] = {}
    rows = [
        {"dispatch_call": f"c{n}", "prompt": "p"} for n in range(cards.DISPATCH_TASKS_KEPT + 10)
    ]
    cards.remember_dispatch_tasks(tasks, rows)
    assert len(tasks) == cards.DISPATCH_TASKS_KEPT
    # A known call's task can still change; rows without both fields are skipped.
    cards.remember_dispatch_tasks(
        tasks, [{"dispatch_call": "c0", "prompt": "q"}, {"prompt": "z"}, 7]
    )
    assert tasks["c0"] == "q"


def test_a_turn_keeps_a_task_for_every_dispatch_the_roster_admits() -> None:
    """The bound is the roster's own: the 257th dispatch's card still shows its task."""
    turn = _turn(engine=True)
    rows = [{"dispatch_call": f"c{n}", "prompt": f"task {n}"} for n in range(257)]
    cards.remember_dispatch_tasks(turn._engine_dispatch_tasks, rows)
    assert cards.approval_card_fields(turn, _event("c256")) == {"subagent_task": "task 256"}
    # The row's own string is kept, not a copy cut at store.
    assert turn._engine_dispatch_tasks["c256"] is rows[256]["prompt"]
    assert cards.DISPATCH_TASKS_KEPT == children.NATIVE_CHILD_ROSTER_CAP


def test_the_card_fields_are_only_the_two_display_keys() -> None:
    """``perm_meta.update`` takes these, so they must never name a key a decide reads."""
    turn = _turn(engine=True)
    cards.remember_dispatch_tasks(turn._engine_dispatch_tasks, _roster())
    got = cards.approval_card_fields(turn, _event(CALL, "kirocrew-helper"))
    assert set(got) == {"subagent_task", "asked_by_subagent"}


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_request_without_a_requester_names_its_asker_through_the_call_id() -> None:
    """KAS 0.66.117 sends no ``requester`` on a child's approval request; the call id
    matches the child's earlier ``tool_call``, which named its ``agentSubtaskId``."""
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    sid = "sess_c08ed9e2"
    roster_handle = SimpleNamespace(
        _prompt_or_tool_seen=False, _kas_subagent_roster={}, _note_native_child=lambda s: True
    )
    children._handle_kas_subagent(
        roster_handle,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": CALL,
            "title": "Sub-agent: kirocrew-helper",
            "status": "pending",
            "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": SUBTASK}},
        },
    )
    handle = SimpleNamespace(
        _session_id=sid,
        _kas_subagent_roster=roster_handle._kas_subagent_roster,
        _native_child_call_subtask={scoped_tool_cache_key(sid, "run_command_toolu_1"): SUBTASK},
    )
    bare = {
        "sessionId": sid,
        "toolCall": {"toolCallId": "run_command_toolu_1", "status": "pending"},
        "_meta": {"kiro": {"toolId": "run_command"}},
    }
    assert children.kas_asking_subagent(handle, bare, "run_command_toolu_1") == "kirocrew-helper"
    # The parent's own call matches no child call: no asker.
    assert children.kas_asking_subagent(handle, bare, "parent_call") == ""
    # The engine's own requester still wins when it sends one.
    assert children.kas_asking_subagent(handle, CHILD_REQUEST, "x") == "kirocrew-helper"


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_dispatch_update_with_no_title_keeps_the_asker_s_name() -> None:
    """On a test host (KAS 0.66.117), the dispatch's ``tool_call_update``
    frames carry no title, and each rewrote the roster row with an empty name, so a
    child's shell card found its sub-agent and still named nobody. Replays the
    recorded turn (``two-helpers-turn.jsonl``) in order."""
    import json
    from pathlib import Path

    from kiro_crew.acp import kas_wire
    from kiro_crew.acp._dispatch import scoped_tool_cache_key

    sid = "sess_b2732ec0-3a25-4b84-a8fb-83afd1461747"
    fixture = Path(__file__).parent / "fixtures" / "kas_native_subagents" / "two-helpers-turn.jsonl"
    lines = fixture.read_text(encoding="utf-8").splitlines()[1:]
    updates = [json.loads(line)["params"]["update"] for line in lines]
    roster_handle = SimpleNamespace(
        _prompt_or_tool_seen=False, _kas_subagent_roster={}, _note_native_child=lambda s: True
    )
    call = "run_command_toolu_bdrk_01LP12DFuVXtgJ8Av5yepuup"
    calls: dict[str, str] = {}
    # Up to the child's own tool_call: its approval request arrives right after it.
    for update in updates:
        children._handle_kas_subagent(roster_handle, update)
        kiro = kas_wire.kiro_meta(update) or {}
        if update.get("sessionUpdate") == "tool_call" and kiro.get("kind") != "agent-subtask":
            calls[scoped_tool_cache_key(sid, update["toolCallId"])] = kiro["agentSubtaskId"]
        if update.get("toolCallId") == call:
            break
    handle = SimpleNamespace(
        _session_id=sid,
        _kas_subagent_roster=roster_handle._kas_subagent_roster,
        _native_child_call_subtask=calls,
    )
    bare = {
        "sessionId": sid,
        "toolCall": {"toolCallId": call},
        "_meta": {"kiro": {"command": "echo one", "consent": {}, "consentRound": 1, "toolId": "x"}},
    }
    assert children.kas_asking_subagent(handle, bare, call) == "kirocrew-helper"


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "meta,tool_call_meta",
    [
        ({"requester": {"subagent": {"agentSubtaskId": SUBTASK}}}, {}),
        ({}, {"kiro": {"agentSubtaskId": SUBTASK}}),
    ],
    ids=["requester-without-name", "tool-call-meta"],
)
def test_a_request_naming_only_the_subtask_id_names_its_asker(meta, tool_call_meta, caplog) -> None:
    """A request that carries the sub-agent's id but not its name, and whose call id
    matches no child ``tool_call`` seen first, is named from the roster (on a test
    host, no card of a ``use_subagent`` child named its asker)."""
    roster_handle = SimpleNamespace(
        _prompt_or_tool_seen=False, _kas_subagent_roster={}, _note_native_child=lambda s: True
    )
    children._handle_kas_subagent(
        roster_handle,
        {
            "sessionUpdate": "tool_call",
            "toolCallId": CALL,
            "title": "Sub-agent: s1-child",
            "status": "pending",
            "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": SUBTASK}},
        },
    )
    handle = SimpleNamespace(
        _session_id="sess_a",
        _kas_subagent_roster=roster_handle._kas_subagent_roster,
        _native_child_call_subtask={},
    )
    request = {
        "sessionId": "sess_a",
        "toolCall": {"toolCallId": "run_command_toolu_9", "_meta": tool_call_meta},
        "_meta": {"kiro": {"toolId": "run_command", **meta}},
    }
    assert children.kas_asking_subagent(handle, request, "run_command_toolu_9") == "s1-child"
    # A request naming nothing while sub-agents run says which fields it carried.
    bare = {
        "sessionId": "sess_a",
        "toolCall": {"toolCallId": "x"},
        "_meta": {"kiro": {"toolId": "t"}},
    }
    with caplog.at_level("INFO", logger="kiro_crew.acp.session_handle"):
        assert children.kas_asking_subagent(handle, bare, "x") == ""
    assert "names no sub-agent: meta=['toolId']" in caplog.text


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_live_handle_names_the_asker_of_a_request_with_no_requester() -> None:
    """The same, through a real handle: the frames KAS 0.66.117 sends, in order."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import ACP_BACKEND_KAS, JsonRpcMessage

    sid = "sess_c08ed9e2"
    rt = MagicMock()
    rt.acp_backend = ACP_BACKEND_KAS
    rt.pid = None
    rt._remote_workspace = None
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    handle = AcpSessionHandle(sid, asyncio.Queue(), rt)
    frames = [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": CALL,
            "title": "Sub-agent: kirocrew-helper",
            "status": "in_progress",
            "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": SUBTASK}},
        },
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "run_command_toolu_1",
            "title": "echo one",
            "kind": "execute",
            "status": "pending",
            "rawInput": {"command": "echo one"},
            "_meta": {"kiro": {"agentSubtaskId": SUBTASK, "toolOrigin": "builtin"}},
        },
    ]
    for frame in frames:
        handle._handle_update(
            JsonRpcMessage(method="session/update", params={"sessionId": sid, "update": frame})
        )
    event = handle._build_permission_event(
        JsonRpcMessage(
            id=7,
            method="session/request_permission",
            params={
                "sessionId": sid,
                "toolCall": {"toolCallId": "run_command_toolu_1", "status": "pending"},
                "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow"}],
                "_meta": {"kiro": {"toolId": "run_command"}},
            },
        )
    )
    assert event is not None
    assert event.requesting_subagent == "kirocrew-helper"


# ── With the runtime fabric off: main's label (a run of 1626585a402 on the same frames) ──
_MAIN_ASKER_LABELS = {
    "engine_names_the_requester": "named-by-engine",
    "one_of_two_subagents": "",
    "one_subagent": "",
    "parent_own_request": "",
    "unknown_call_with_subagents_running": "",
}

_OFF_SID = "sess_c08ed9e2"


def _off_dispatch(call, sub, name):
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call,
        "title": f"Sub-agent: {name}",
        "status": "in_progress",
        "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": sub}},
    }


def _off_child_call(call, sub):
    f = {
        "sessionUpdate": "tool_call",
        "toolCallId": call,
        "title": "echo",
        "kind": "execute",
        "status": "pending",
        "rawInput": {"command": "echo"},
    }
    if sub:
        f["_meta"] = {"kiro": {"agentSubtaskId": sub, "toolOrigin": "builtin"}}
    return f


def _off_request(call, requester=None):
    params = {
        "sessionId": _OFF_SID,
        "toolCall": {"toolCallId": call, "status": "pending"},
        "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow"}],
        "_meta": {"kiro": {"toolId": "run_command"}},
    }
    if requester:
        params["_meta"]["kiro"]["requester"] = {"subagent": {"agentName": requester}}
    return params


_OFF_ASKER_CASES = {
    "parent_own_request": (
        [_off_child_call("run_command_p1", None)],
        _off_request("run_command_p1"),
    ),
    "one_subagent": (
        [
            _off_dispatch("disp_1", "S1", "kirocrew-helper"),
            _off_child_call("run_command_toolu_1", "S1"),
        ],
        _off_request("run_command_toolu_1"),
    ),
    "one_of_two_subagents": (
        [
            _off_dispatch("disp_1", "S1", "helper-a"),
            _off_dispatch("disp_2", "S2", "helper-b"),
            _off_child_call("run_command_toolu_1", "S1"),
            _off_child_call("run_command_toolu_2", "S2"),
        ],
        _off_request("run_command_toolu_2"),
    ),
    "unknown_call_with_subagents_running": (
        [_off_dispatch("disp_1", "S1", "helper-a")],
        _off_request("run_command_unknown"),
    ),
    "engine_names_the_requester": (
        [_off_dispatch("disp_1", "S1", "helper-a"), _off_child_call("run_command_toolu_1", "S1")],
        _off_request("run_command_toolu_1", "named-by-engine"),
    ),
}


@pytest.mark.parametrize("case", list(_OFF_ASKER_CASES))
def test_with_the_fabric_off_a_request_is_labelled_as_on_main(case, monkeypatch):
    """Off, main's label: only the sub-agent the engine itself names as the requester."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import ACP_BACKEND_KAS, JsonRpcMessage

    frames, params = _OFF_ASKER_CASES[case]
    rt = MagicMock()
    rt.acp_backend = ACP_BACKEND_KAS
    rt.pid = None
    rt._remote_workspace = None
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    handle = AcpSessionHandle(_OFF_SID, asyncio.Queue(), rt)
    for f in frames:
        handle._handle_update(
            JsonRpcMessage(method="session/update", params={"sessionId": _OFF_SID, "update": f})
        )
    event = handle._build_permission_event(
        JsonRpcMessage(id=7, method="session/request_permission", params=params)
    )
    assert event is not None
    assert event.requesting_subagent == _MAIN_ASKER_LABELS[case]
