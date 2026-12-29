# SPDX-License-Identifier: Apache-2.0
"""A sub-agent follows its chat's approval mode while the chat has no live session.

A chat's session is gone after a gateway restart, and does not exist before the chat's
first turn, but the open chat still holds its mode, and a chat whose mode asks keeps its
sub-agents asking. Every other run whose parent has no live session takes the global
``agent.approval_mode``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from test_crewmate_worker_approval import _set_mode, home  # noqa: F401
from test_mate_worker_dispatch import _create, _fresh_create_budget, crewmate  # noqa: F401
from test_subagent_parent_trust_revocation import (  # noqa: F401
    ROOT,
    _answers,
    _child,
    _quiet_sel,
    _run,
    _store,
)

OTHER = "dashboard:chat-2-b"
ASKS: tuple[list[int], list[int]] = ([], [1, 2])
RUNS: tuple[list[int], list[int]] = ([1, 2], [])


def _slot(key: str, *, trust: bool = False) -> Any:
    return SimpleNamespace(
        key=key.removeprefix("dashboard:"),
        linked_session_key="",
        running=False,
        _trust=trust,
        _member_approval_seeded=True,
    )


def _state(*slots: Any, yolo: bool = False) -> Any:
    """A dashboard with *slots* open."""
    return SimpleNamespace(
        _slots={slot.key: slot for slot in slots},
        is_yolo_active=lambda: yolo,
        yolo_reaches=lambda slot, **_kw: yolo,
    )


def _orphaned(store: Any, parent: str, state: Any, between: Any = lambda: None) -> Any:
    """A child of *parent*, which has no live session, with the global mode on ``auto``."""
    manager, info, provider = _child(store, parent, between)
    manager._sessions.has_session = store.has_session
    manager._global_approval_mode = "auto"
    manager.spawn_dashboard_state = state
    return manager, info, provider


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "expected"),
    [
        pytest.param(_state(_slot(ROOT)), ASKS, id="normal"),
        pytest.param(_state(_slot(ROOT, trust=True)), RUNS, id="trust"),
        pytest.param(_state(_slot(ROOT), yolo=True), RUNS, id="yolo"),
        # Another chat's Trust says nothing of this one.
        pytest.param(_state(_slot(ROOT), _slot(OTHER, trust=True)), ASKS, id="other_trusts"),
        # Closed or deleted: no open chat holds a mode, so the global one answers.
        pytest.param(_state(), RUNS, id="not_open"),
    ],
)
async def test_a_chat_with_no_live_session_keeps_its_mode(state: Any, expected: Any) -> None:
    manager, info, provider = _orphaned(_store(), ROOT, state)

    await _run(manager, info)

    assert _answers(provider) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", ["", "cron:job-1", "slack:1700000000.000100", "subagent:kid01"])
async def test_a_run_whose_parent_is_no_dashboard_chat_takes_the_global_mode(parent: str) -> None:
    manager, info, provider = _orphaned(_store(), parent, _state(_slot(ROOT)))

    await _run(manager, info)

    assert _answers(provider) == RUNS


ASKS_FOUNDER = ("", OTHER)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("founder", "live", "expected"),
    [
        pytest.param("trust", True, ("auto", ROOT), id="trust-live"),
        pytest.param("trust", False, ("auto", ""), id="trust-restarted"),
        pytest.param("normal", True, ASKS_FOUNDER, id="normal-live"),
        pytest.param("normal", False, ASKS_FOUNDER, id="normal-restarted"),
        # No open chat holds a mode for a closed founder, so the global one answers.
        pytest.param("closed", True, ASKS_FOUNDER, id="closed-live"),
        pytest.param("closed", False, ("auto", ""), id="closed-restarted"),
    ],
)
async def test_a_continuation_after_a_restart_asks_where_its_open_founder_does(
    founder: str, live: bool, expected: tuple[str, str]
) -> None:
    """The run goes on, in a chat on Trust, with a conversation that *founder* started."""
    from kiro_crew.subagent_manager import turn_session

    store = _store(*((ROOT,) if founder == "closed" else (ROOT, OTHER)) if live else ())
    if live and founder == "normal":
        store.set_approval_policy(OTHER, "")
    slots = [_slot(ROOT, trust=True)]
    if founder != "closed":
        slots.append(_slot(OTHER, trust=founder == "trust"))
    manager, info, _provider = _orphaned(store, ROOT, _state(*slots))
    info.conversation_key = "subagent:orig01"
    with (
        patch.object(turn_session, "_founding_session", return_value=OTHER),
        patch("kiro_crew.subagent.sel"),
    ):
        got = await turn_session.resolve_parent_policy(manager._run_events, info)

    assert got == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "policy"), [("trust", "auto"), ("normal", "")])
async def test_a_bots_worker_answers_with_its_profile_before_its_first_turn_back(
    home: Any, mode: str, policy: str  # noqa: F811
) -> None:
    """A restart drops the worker's in-memory grant until its next turn seeds it again;
    a sub-agent the restart cut comes back before that turn."""
    from kiro_crew.dashboard.slot_approval_seed import open_chat_policy

    state, caller, _execution, tmp_path = home
    await asyncio.to_thread(_set_mode, tmp_path, mode)
    worker = state.get_slot((await asyncio.to_thread(_create, state, caller))["target"])
    worker._trust = worker._trust_reads = worker._member_approval_seeded = False

    assert await open_chat_policy(state, f"dashboard:{worker.key}") == policy
    assert worker._trust is (policy == "auto")


def _nested(root: str, state: Any) -> Any:
    """A child of a sub-agent on a shared runtime, whose chain started from *root*."""
    store = _store()
    store.set_approval_policy(ROOT, "")  # the chat itself has a live session
    manager, info, provider = _orphaned(store, "subagent:kid01", state)
    info.root_session_key = root
    return manager, info, provider


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("root", "state", "expected"),
    [
        pytest.param(ROOT, _state(_slot(ROOT)), ASKS, id="normal"),
        pytest.param(ROOT, _state(_slot(ROOT, trust=True)), RUNS, id="trust"),
        pytest.param(ROOT, _state(_slot(ROOT), yolo=True), RUNS, id="yolo"),
        pytest.param(ROOT, _state(_slot(OTHER)), RUNS, id="not_open"),
        pytest.param("cron:job-1", _state(_slot(ROOT)), RUNS, id="job"),
        pytest.param("slack:1700000000.000100", _state(_slot(ROOT)), RUNS, id="channel"),
    ],
)
async def test_a_sub_agent_of_a_sub_agent_goes_by_the_chat_it_started_from(
    root: str, state: Any, expected: Any
) -> None:
    manager, info, provider = _nested(root, state)

    await _run(manager, info)

    assert _answers(provider) == expected


@pytest.mark.asyncio
async def test_a_nested_run_of_an_apps_chat_is_as_before() -> None:
    """Nobody sits at an app's chat."""
    apps = _slot(ROOT)
    apps._origin = "app"
    manager, info, provider = _nested(ROOT, _state(apps))

    await _run(manager, info)

    assert _answers(provider) == RUNS


@pytest.mark.asyncio
@pytest.mark.parametrize("founder", ["", ROOT, OTHER, "subagent:kid02"])
@pytest.mark.parametrize(
    ("trust", "expected"),
    [(False, ("", ROOT)), (True, ("auto", None))],
    ids=["normal", "trust"],
)
async def test_a_nested_run_is_asked_under_the_chat_whoever_started_its_conversation(
    founder: str, trust: bool, expected: tuple[str, str | None]
) -> None:
    """The card shows in the chat; under its Trust another open chat's mode adds none."""
    from kiro_crew.subagent_manager import turn_session

    manager, info, _provider = _nested(ROOT, _state(_slot(ROOT, trust=trust), _slot(OTHER)))
    info.conversation_key = "subagent:orig01" if founder else ""
    with (
        patch.object(turn_session, "_founding_session", return_value=founder),
        patch("kiro_crew.subagent.sel"),
    ):
        policy, ask_key = await turn_session.resolve_parent_policy(manager._run_events, info)

    assert policy == expected[0]
    assert expected[1] is None or ask_key == expected[1]


@pytest.mark.asyncio
async def test_an_expiring_trust_is_no_grant_for_a_whole_nested_run() -> None:
    """As for a direct sub-agent, each call reads whether it still lasts."""
    from kiro_crew.subagent_manager import turn_session

    slot = _slot(ROOT)
    slot._trust_scope = "s"
    manager, info, _provider = _nested(ROOT, _state(slot))
    with patch("kiro_crew.subagent.sel"):
        got = await turn_session.resolve_parent_policy(manager._run_events, info)

    assert got == ("", ROOT)
