"""A bound worker's turn that ended on a kinded error card is not re-sent, and is told.

With the runtime fabric on, a turn whose last error card carries a kind a re-send is
refused again on (a usage limit, a context overflow, ...) rings the person's bell once
and leaves its work item a ``blocked`` report that names the kind, with auto-resume on
or off. A plain card (a throttle, a 5xx, an untagged error) is re-sent as before, and
the other notes do not change.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_worker_recovery import _bound_item, _counting_harness, _patch_ring, _Slot, _turn
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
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
    "model_unentitled",
    "context_overflow",
    "image_repair",
    "app_agent_refused",
    "kiro_cli_missing",
    "sign_in_required",
]
_THROTTLE_META = {ERROR_KIND_META_KEY: THROTTLE_ERROR_KIND}
_AUTO = pytest.mark.parametrize("auto_resume", [True, False], ids=["auto on", "auto off"])


class _OpenSlot(_Slot):
    __slots__ = ("_dirty",)


async def _saved(_state: Any, _slot: Any) -> bool:
    return True


class _Death:
    """One death of the bound worker, through the real bell: what came of it."""

    def __init__(self, monkeypatch: Any, meta: Any, note: str, auto_resume: bool, **kw: Any):
        from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

        self.item_id = _bound_item()
        rec, _resumed, self.filed = _counting_harness(monkeypatch)
        self.rung: list[str] = []
        self.tracked: list[asyncio.Task[Any]] = []
        _patch_ring(monkeypatch, self.rung)
        monkeypatch.setattr(wr, "_track", lambda _s, task: self.tracked.append(task))
        monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
        monkeypatch.setattr(wr, "_conductor_live", lambda *_a, **_k: True)
        setattr(rec.state, wr._ATTR, rec)
        monkeypatch.setattr(wr, "save_now", _saved)
        rec.state._slots["w"] = _OpenSlot(rec.state._slots["w"].key)
        self.rec = rec
        self.turn = _turn(WORKER, state=rec.state, slot=rec.state._slots["w"], **kw)
        if meta is not False:
            self.turn.slot.messages.append({"role": "error", "content": "the card", "meta": meta})

        async def main() -> None:
            seams._notify_turn_died(self.turn, note)
            for task in list(self.tracked):
                await task
            if rec.task:
                rec.task.cancel()

        asyncio.run(main())

    @property
    def item(self) -> Any:
        return wl.read_work_item(CONDUCTOR, self.item_id)

    @property
    def scheduled(self) -> bool:
        return bool(self.rec.due)


def _words(kind: str) -> str:
    return kind.replace("_", " ")


@pytest.mark.usefixtures("runtime_fabric_on")
@_AUTO
@pytest.mark.parametrize("kind", _KINDED)
def test_on_a_kinded_card_rings_once_and_blocks_the_item(monkeypatch, kind, auto_resume) -> None:
    death = _Death(monkeypatch, {"kind": kind}, "chat_stopped_error", auto_resume)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert len(death.filed) == 1 and death.item.status == "blocked"
    assert _words(kind) in death.item.summary
    assert "Automatic resume is off" not in death.item.summary


@pytest.mark.usefixtures("runtime_fabric_on")
@_AUTO
def test_on_a_real_usage_limit_card_is_told_in_plain_words(monkeypatch, auto_resume) -> None:
    exc = AcpError("Your 5-hour limit is reached.")
    exc.usage_limit = True
    meta = _terminal_error_meta(exc)
    assert meta and meta["kind"] == "usage_limit"
    death = _Death(monkeypatch, meta, "chat_stopped_error", auto_resume)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert "usage limit" in death.item.summary and death.item.status == "blocked"


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("meta", [_THROTTLE_META, None], ids=["throttle", "plain_card"])
def test_on_a_throttle_or_plain_card_is_resent(monkeypatch, meta) -> None:
    death = _Death(monkeypatch, meta, "chat_stopped_error", True)
    assert death.rung == [] and death.scheduled and death.filed == []


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("meta", [_THROTTLE_META, None], ids=["throttle", "plain_card"])
def test_on_auto_resume_off_a_plain_card_keeps_the_off_report(monkeypatch, meta) -> None:
    death = _Death(monkeypatch, meta, "chat_stopped_error", False)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert death.item.summary.startswith(wr.STOPPED_PREFIX)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_an_untagged_error_is_resent_unlike_an_unbound_chat() -> None:
    """An error with no kind and no throttle or 5xx cause: a bound worker re-sends it
    (at most 6 tries, then blocked); an unbound chat does not."""
    turn = _turn("dashboard:a-person", _prompt_depth=0, _agent_started=False)
    assert transient_resume.ended_on_transient(turn, AcpError("boom", transient=False), None) == ""


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_an_unbound_chat_keeps_only_the_bell(monkeypatch) -> None:
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    turn = _turn("dashboard:a-person", ended_on_transient="")
    turn.slot.messages.append({"role": "error", "content": "x", "meta": {"kind": "usage_limit"}})
    seams._notify_turn_died(turn, "chat_stopped_error")
    assert rung == ["chat_stopped_error"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_start_that_failed_on_a_live_client_is_resent_as_before(monkeypatch) -> None:
    death = _Death(monkeypatch, {"kind": "session_start_failed"}, "chat_stopped_error", True)
    assert death.rung == [] and death.scheduled and death.filed == []


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "note", ["chat_stopped_connection_dropped", "chat_stopped_agent_restarting"]
)
def test_on_a_dead_engine_resumes_whatever_the_last_card(monkeypatch, note) -> None:
    death = _Death(monkeypatch, {"kind": "usage_limit"}, note, True)
    assert death.rung == [] and death.scheduled and death.filed == []


@pytest.mark.usefixtures("runtime_fabric_on")
@_AUTO
@pytest.mark.parametrize("kind", ["usage_limit", None])
def test_on_a_stop_is_reported_as_the_persons_with_no_stub(monkeypatch, kind, auto_resume) -> None:
    """The real ``_stop_pressed``: a session Stop count that moved since the turn began."""
    meta = {"kind": kind} if kind else _THROTTLE_META
    turn_kw = {
        "_session_stop_gen_at_entry": 0,
        "_stop_gen_at_entry": 0,
        "sessions": SimpleNamespace(stop_generation=lambda _k: 1),
        "_responsive_owner": object(),
        "_responsive_turn": SimpleNamespace(owner=None, interrupted=False),
    }
    death = _Death(monkeypatch, meta, "chat_stopped_error", auto_resume, **turn_kw)
    assert death.rung == ["chat_stopped_error"] and not death.scheduled
    assert len(death.filed) == 1 and death.item.summary.startswith(wr.RECOVERY_PERSON_STOPPED)


def _slot_with(*rows: tuple[str, Any]) -> Any:
    slot = _Slot("chat-w")
    slot.messages.extend({"role": r, "content": "x", "meta": m} for r, m in rows)
    return slot


def test_the_walk_stops_at_the_turns_own_rows() -> None:
    """An older turn's card is not this turn's: no error row after the last opener."""
    old = ("error", {"kind": "usage_limit"})
    assert wr._kinded_card(_slot_with(old, ("user", None), ("tool", None), ("tool", None))) == ""
    assert wr._kinded_card(_slot_with(old, ("assistant", None))) == ""
    assert wr._kinded_card(_slot_with(old, ("user", None), ("error", None))) == ""


def test_the_walk_reads_the_newest_error_row() -> None:
    old = ("error", {"kind": "usage_limit"})
    assert wr._kinded_card(_slot_with(old, ("user", None), ("error", _THROTTLE_META))) == ""
    assert wr._kinded_card(_slot_with(("user", None), old, ("tool", None))) == "usage_limit"
    assert (
        wr._kinded_card(_slot_with(("error", _THROTTLE_META), ("error", old[1]))) == "usage_limit"
    )
    assert wr._kinded_card(_slot_with()) == "" and wr._kinded_card(SimpleNamespace()) == ""


@pytest.mark.parametrize("kind", [*_KINDED, "session_start_failed", None])
def test_off_every_card_keeps_the_bell_and_files_nothing(monkeypatch, kind) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    death = _Death(monkeypatch, {"kind": kind} if kind else None, "chat_stopped_error", True)
    assert death.rung == ["chat_stopped_error"] and death.tracked == []
    assert death.filed == [] and death.item.status != "blocked"
