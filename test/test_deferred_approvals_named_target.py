"""A ``browser`` step is asked about under what its page shows, and keeps its card open."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_browser_ops_route import _install, _no_stream, _request, _Supervisor
from test_deferred_approvals import (
    _DONE,
    _answered,
    _cards,
    _click,
    _own_turn,
    _screen_ask,
    prompts,
)
from turn_harness import Do, Wait, run_turn

from kiro_crew.acp.types import AcpEvent
from kiro_crew.browser_harness import live_hub
from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.dashboard import deferred_approvals
from kiro_crew.dashboard.handlers import browser_ops
from kiro_crew.providers.acp_turns import _to_llm_event

__all__ = ["prompts"]

_CHAT = "dashboard:chat-1"


@pytest.fixture(autouse=True)
def hub() -> Iterator[live_hub.LiveHub]:
    live_hub.reset_live_hub()
    shown = live_hub.get_live_hub()
    shown.bind_target("chat-1", "T1")
    yield shown
    live_hub.reset_live_hub()


def _step(request_id: str = "req-1", op: str = "click", **args: Any) -> AcpEvent:
    raw = {"op": op, "args": args or {"ref": "e5"}}
    ask = _screen_ask("kirocrew-core", "browser", raw, request_id)
    return _to_llm_event(dataclasses.replace(ask, asking_session=_CHAT))


@pytest.mark.asyncio
@pytest.mark.parametrize("moved", [False, True])
async def test_a_late_yes_to_a_click_is_for_the_page_it_was_asked_on(
    prompts: list, hub: live_hub.LiveHub, moved: bool
) -> None:
    slots: list[Any] = []

    def meanwhile(ctx: Any) -> None:
        slots.append(ctx.slot)
        if moved:
            hub.page_used("chat-1")

    record = await run_turn(
        _own_turn(events=[_step(), Do(meanwhile), _click(), Wait(1), _step("req-2"), _DONE])
    )
    assert _answered(record, "reject_tool")[0][0] == "req-1"
    approved = [request for request, _ in _answered(record, "approve_tool")]
    assert approved == ([] if moved else ["req-2"])
    first, second = _cards(slots[0])
    assert first["outlives_turn"] == "1" and first["resolved"] == "approved"
    # The kept yes settles the row of the call made again; without it a person is asked.
    assert (second.get("resolved") == "approved") is not moved


def test_a_step_is_named_by_its_own_sessions_page(hub: live_hub.LiveHub) -> None:
    asked = deferred_approvals.call_key(_step())
    assert asked and asked == deferred_approvals.call_key(_step("req-2"))
    assert asked != deferred_approvals.call_key(_step(ref="e6"))
    assert deferred_approvals.call_key(_step(op="type", ref="e5", text="a")) not in ("", asked)
    hub.bind_target("chat-2", "T2")
    other = dataclasses.replace(_step(), asking_session="dashboard:chat-2")
    assert deferred_approvals.call_key(other) not in ("", asked)
    for nowhere in ("", "dashboard:chat-3"):
        ask = dataclasses.replace(_step(), asking_session=nowhere)
        assert deferred_approvals.call_key(ask) == ""
    hub.get("chat-1").url = "https://example.com/next"
    assert deferred_approvals.call_key(_step()) != asked, "the page went on by itself"
    hub.bind_target("chat-1", "T9")
    assert deferred_approvals.call_key(_step()) != asked


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("click", {"x": 10, "y": 20}),
        ("click", {"ref": "e5", "x": 10, "y": 20}),
        ("press_key", {"key": "Enter", "ref": "e5"}),
        ("drag", {"ref": "e5", "to_x": 10, "to_y": 20}),
        ("type", {"ref": "e5", "text": "a", "submit": True}),
        ("type", {"text": "a"}),
        ("scroll", {"dy": 100}),
    ],
)
def test_a_step_that_acts_on_more_than_its_ref_names_nothing_the_person_saw(
    op: str, args: dict
) -> None:
    """The page can put another button under that point while the card is open."""
    assert deferred_approvals.call_key(_step(op=op, **args)) == ""


def test_a_browser_that_is_not_kiro_crews_own_has_no_named_page() -> None:
    ask = _screen_ask("playwright", "browser", {"op": "click", "args": {"ref": "e5"}})
    ask = dataclasses.replace(ask, asking_session=_CHAT)
    assert deferred_approvals.call_key(ask) == ""


@pytest.mark.asyncio
async def test_a_page_the_person_drove_is_another_one(hub: live_hub.LiveHub) -> None:
    asked = deferred_approvals.call_key(_step())
    assert await hub.claim("chat-1")
    assert deferred_approvals.call_key(_step()) == "", "the page changes under the card"
    await hub.release("chat-1")
    assert deferred_approvals.call_key(_step()) not in ("", asked)


def test_a_chat_reopened_on_its_key_has_another_page(hub: live_hub.LiveHub) -> None:
    asked = deferred_approvals.call_key(_step())
    hub.forget("chat-1")
    assert deferred_approvals.call_key(_step()) == ""
    hub.bind_target("chat-1", "T1")
    assert deferred_approvals.call_key(_step()) != asked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "args"),
    [
        # A new document starts its refs over, and a snapshot of it hands them out again.
        ("snapshot", {}),
        ("click", {"ref": "e5"}),
        ("navigate", {"url": "https://example.com"}),
    ],
)
async def test_every_step_of_the_op_route_makes_it_another_page(
    monkeypatch: pytest.MonkeyPatch,
    hub: live_hub.LiveHub,
    op: str,
    args: dict[str, Any],
) -> None:
    monkeypatch.setattr(browser_ops, "_sel", lambda: MagicMock())
    monkeypatch.setattr(harness_ops, "run_op", AsyncMock(return_value={"ok": True}))
    _install(monkeypatch, _Supervisor())
    _no_stream(monkeypatch)
    before = hub.get("chat-1").acts
    answer = await browser_ops.api_browser_op(
        _request({"session_key": _CHAT, "op": op, "args": args})
    )
    assert answer.status == 200 and harness_ops.run_op.await_count == 1
    assert hub.get("chat-1").acts != before
