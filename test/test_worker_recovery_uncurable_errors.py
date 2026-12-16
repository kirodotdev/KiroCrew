"""A bound worker's turn that ended on a kinded error card is not re-sent.

``takes_dead_turn`` hands the ``chat_stopped_error`` note to the recovery unless the
turn's error card carries a kind a re-send repeats (``transient_resume.kinded_card``,
the rule an unbound chat reads too). A plain card (a throttle, a 5xx, an untagged
error) is re-sent as before, and the other notes do not change.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_worker_recovery import _bound_item, _patch_ring, _Slot, _turn
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.dashboard import transient_resume
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta
from kiro_crew.dashboard.chat_utils import ERROR_KIND_META_KEY, THROTTLE_ERROR_KIND

_isolated_home = work_ledger_helpers._isolated_home

#: The row kinds a re-send cannot cure: the same prompt is refused again.
_KINDED = [
    "usage_limit",
    "model_unavailable",
    "context_overflow",
    "image_repair",
    "app_agent_refused",
    "kiro_cli_missing",
]
_THROTTLE_META = {ERROR_KIND_META_KEY: THROTTLE_ERROR_KIND}


def _die(monkeypatch: Any, meta: Any, note: str = "chat_stopped_error", **kw: Any):
    """Ring the bell for a worker whose last row is an error card with *meta*."""
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    _bound_item()
    rung: list[str] = []
    tracked: list[asyncio.Task[Any]] = []
    _patch_ring(monkeypatch, rung)
    monkeypatch.setattr(wr, "_track", lambda _s, task: tracked.append(task))
    turn = _turn(WORKER, state=SimpleNamespace(_slots={"c": _Slot(CONDUCTOR.split(":")[-1])}), **kw)
    turn.slot.messages.append({"role": "error", "content": "the card", "meta": meta})

    async def main() -> None:
        seams._notify_turn_died(turn, note)
        if tracked:
            await tracked[0]
        rec = getattr(turn.state, "_worker_recovery", None)
        if rec is not None and rec.task:
            rec.task.cancel()

    asyncio.run(main())
    return rung, tracked, getattr(turn.state, "_worker_recovery", None)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("kind", _KINDED)
def test_on_a_kinded_card_is_not_resent_and_rings_the_bell(monkeypatch, kind) -> None:
    rung, tracked, rec = _die(monkeypatch, {"kind": kind})
    assert rung == ["chat_stopped_error"] and tracked == [] and rec is None


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_real_usage_limit_card_is_not_resent(monkeypatch) -> None:
    exc = AcpError("Your 5-hour limit is reached.")
    exc.usage_limit = True
    meta = _terminal_error_meta(exc)
    assert meta and meta["kind"] == "usage_limit"
    rung, tracked, _ = _die(monkeypatch, meta)
    assert rung == ["chat_stopped_error"] and tracked == []


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("meta", [_THROTTLE_META, None], ids=["throttle", "plain_card"])
def test_on_a_throttle_or_plain_card_is_resent(monkeypatch, meta) -> None:
    rung, tracked, rec = _die(monkeypatch, meta)
    assert rung == [] and tracked and "chat-w" in rec.due


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_an_untagged_error_is_resent_unlike_an_unbound_chat(monkeypatch) -> None:
    """An error with no kind and no throttle or 5xx cause: a bound worker re-sends it
    (at most 6 tries, then blocked); an unbound chat does not."""
    turn = _turn("dashboard:a-person", _prompt_depth=0, _agent_started=False)
    assert transient_resume.ended_on_transient(turn, AcpError("boom", transient=False), None) == ""
    rung, tracked, rec = _die(monkeypatch, None)
    assert rung == [] and tracked and "chat-w" in rec.due


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "note", ["chat_stopped_connection_dropped", "chat_stopped_agent_restarting"]
)
def test_on_a_dead_engine_resumes_whatever_the_last_card(monkeypatch, note) -> None:
    rung, tracked, _ = _die(monkeypatch, {"kind": "usage_limit"}, note)
    assert rung == [] and tracked


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_stop_is_still_reported(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda _t: True)
    rung, tracked, _ = _die(monkeypatch, {"kind": "usage_limit"}, _session_stop_gen_at_entry=0)
    assert rung == [] and tracked


@pytest.mark.parametrize("kind", [*_KINDED, "session_start_failed", None])
def test_off_every_card_keeps_the_bell(monkeypatch, kind) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    rung, tracked, rec = _die(monkeypatch, {"kind": kind} if kind else None)
    assert rung == ["chat_stopped_error"] and tracked == [] and rec is None


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_start_that_failed_on_a_live_client_is_resent_as_before(monkeypatch) -> None:
    rung, tracked, rec = _die(monkeypatch, {"kind": "session_start_failed"})
    assert rung == [] and tracked and "chat-w" in rec.due
