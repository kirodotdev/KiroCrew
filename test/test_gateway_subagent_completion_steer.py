"""A completion that finds its parent in a completion turn is steered into that turn.

Driven through the real ``on_done`` with the ``gateway_subagent_wiring_helpers``
harness. The parent tab's turn is a task the test ends; its client is a fake whose
``steer`` either echoes the steer back as consumed (``completion_steer.settle``, as
the turn's steer-consumed handler does) or does not. A steer the running turn
consumed adds no turn and no queue entry; anything else keeps today's path.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from gateway_subagent_wiring_helpers import _LOST_RUN_SECS, _Done, harness, make_info

from kiro_crew.agent_sdk.backends_turns import wrap_user_message
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.dashboard import completion_steer
from kiro_crew.dashboard import state as dashboard_state


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Done]:
    yield from harness(monkeypatch)


class _Client:
    """A kiro or KAS client: takes a steer, and echoes it back when ``echo`` says so."""

    def __init__(
        self, slot: Any, *, echo: bool, refusal_steer: bool = True, write: Any = True
    ) -> None:
        self.slot = slot
        self.echo = echo
        #: What the write answers: True, False, or an exception it raises.
        self.write = write
        self.supports_refusal_steer = refusal_steer
        self.steers: list[tuple[str, str]] = []
        self.steered = asyncio.Event()

    async def steer(self, text: str, *, origin: str) -> bool:
        self.steers.append((text, origin))
        self.steered.set()
        if isinstance(self.write, BaseException):
            raise self.write
        if self.echo:
            completion_steer.settle(self.slot, wrap_user_message(text))
        return bool(self.write)


def _record(**fields: Any) -> SimpleNamespace:
    """A run of the dashboard chat ``main``: persistent memory, no job's report."""
    base: dict[str, Any] = {
        "_spawned_under": None,
        "memory_mode": "persistent",
        "parent_agent": "",
        "parent_session_key": "dashboard:main",
    }
    return SimpleNamespace(**{**base, **fields})


def _remove_by_id(slot: Any) -> list[str]:
    """Give the fake tab the queue's ``queue_remove_by_id``; the ids it removed."""
    removed: list[str] = []

    def _remove(queue_id: str) -> Any:
        for entry in slot._queue:
            if entry["id"] == queue_id:
                slot._queue.remove(entry)
                removed.append(queue_id)
                return entry
        return None

    slot.queue_remove_by_id = _remove
    return removed


def _deadline_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each wait on the steer ends as if the shared deadline passed, the turn still running."""

    async def _passed(ticket: Any, _turn: Any, _timeout: float) -> bool:
        return ticket.consumed.is_set()

    monkeypatch.setattr(completion_steer, "wait_consumed_or_turn_end", _passed)


def _busy_completion_turn(
    done: _Done, monkeypatch: pytest.MonkeyPatch, *, echo: bool, refusal_steer: bool = True
) -> tuple[Any, _Client, asyncio.Event, list[dict[str, Any]]]:
    """The tab ``main`` running a completion turn that ends when the event is set."""
    slot = done.tab("main")
    done.bound_slot = slot
    end = asyncio.Event()
    turn = asyncio.ensure_future(end.wait())
    done.state._background_tasks.add(turn)
    turn.add_done_callback(done.state._background_tasks.discard)

    def _clear(t: Any) -> None:
        if slot.task is t:
            slot.task = None
            slot.running = False

    turn.add_done_callback(_clear)
    slot.task = turn
    slot.running = True
    client = _Client(slot, echo=echo, refusal_steer=refusal_steer)
    slot._acp_client = client
    slot.executor = "local"
    slot.linked_session_key = ""
    slot._active_turn_session_key = "dashboard:main"
    slot._turn_takes_completion_steer = True
    slot._turn_steered = False
    slot._turn_foreign_steered = False
    slot._pending_steers = []
    slot._completion_steers = []
    slot._turn_took_final_completion_steer = False
    slot._turn_out_of_memory = False
    done.mgr.get = lambda _aid: _record()
    # Another run is still going: no synthesis is armed unless a test says so.
    done.mgr.running_agents_for.return_value = ["still-running"]
    done.state.subagents = done.mgr
    done.state.sessions.turn_token = lambda _key, *, open_attempt: None
    done.state.sessions.turn_prompt_in_flight = lambda _key: True
    rows: list[dict[str, Any]] = []

    def _append(_state: Any, _slot: Any, role: str, content: str, cls: str = "", **kw: Any) -> Any:
        rows.append({"role": role, "content": content, "meta": kw.get("meta")})
        return rows[-1]

    monkeypatch.setattr(dashboard_state, "append_and_surface", _append)
    return slot, client, end, rows


@pytest.mark.asyncio
async def test_a_consumed_steer_adds_no_turn_and_draws_the_card(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=True)

    info = make_info("a1", result="the result")
    await asyncio.wait_for(done.done(info), _LOST_RUN_SECS)

    assert [origin for _text, origin in client.steers] == [STEER_ORIGIN_AUTOMATION]
    # Delivered: acknowledged, its marks owed to that consumption, one more
    # result-bearing turn for the synthesis gate, and no final note here.
    assert info._report_delivered is True
    assert [content for content, _owed in slot.owed] == [client.steers[0][0]]
    assert slot._synthesis_completion_turns == 1
    assert slot._turn_took_final_completion_steer is False
    assert slot.queued == [] and slot._queue == []
    assert [r["role"] for r in rows] == ["subagent"]
    assert rows[0]["content"] == client.steers[0][0]
    assert slot._subagent_deliveries_inflight == 0
    assert slot._completion_steers == []
    end.set()
    await done.drain()
    assert done.chats == []


@pytest.mark.asyncio
async def test_a_consumed_steer_settles_the_marks_it_owes(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)

    def _take(contents: list[str]) -> list[Any]:
        # The tab's own claim: the marks owed under each consumed text, in order.
        taken = [marks for content, marks in slot.owed if content in contents]
        slot.owed = [(c, m) for c, m in slot.owed if c not in contents]
        return [mark for marks in taken for mark in marks]

    slot.take_pending_subagent_deliveries = _take
    done.mgr.settle_queued_delivery = AsyncMock()

    await asyncio.wait_for(done.done(make_info("a1")), _LOST_RUN_SECS)
    end.set()
    await done.drain()

    done.mgr.settle_queued_delivery.assert_awaited_once()
    assert done.mgr.settle_queued_delivery.await_args.args[0] != []
    assert slot.owed == []


@pytest.mark.asyncio
async def test_an_unconsumed_steer_keeps_todays_path_once_the_turn_ends(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)

    delivery = asyncio.ensure_future(done.on_done(make_info("a1")))
    await asyncio.wait_for(client.steered.wait(), _LOST_RUN_SECS)
    end.set()
    await asyncio.wait_for(delivery, _LOST_RUN_SECS)
    await done.drain()

    assert rows == []
    assert [kind for _t, kind, _m in slot.queued] == ["subagent_completion"]
    assert len(done.chats) == 1
    assert slot._completion_steers == []
    assert slot._subagent_deliveries_inflight == 0


@pytest.mark.asyncio
async def test_a_late_echo_after_the_fallback_delivers_nothing_twice(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)
    delivery = asyncio.ensure_future(done.on_done(make_info("a1")))
    await asyncio.wait_for(client.steered.wait(), _LOST_RUN_SECS)
    end.set()
    await asyncio.wait_for(delivery, _LOST_RUN_SECS)

    completion_steer.settle(slot, wrap_user_message(client.steers[0][0]))

    assert rows == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("_turn_takes_completion_steer", False),
        ("_turn_steered", True),
        ("_turn_foreign_steered", True),
        ("_pending_steers", ["a person's steer"]),
        ("_active_turn_session_key", "dashboard:other"),
        ("executor", "remote"),
        ("_reports_held", True),
        ("_turn_out_of_memory", True),
    ],
)
@pytest.mark.asyncio
async def test_a_turn_that_is_not_only_a_completion_turn_takes_no_steer(
    done: _Done, monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    slot, client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    setattr(slot, field, value)

    assert not completion_steer.turn_takes_completion_steer(
        done.state, slot, "dashboard:main", ("a1",)
    )
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_a_harness_without_a_mid_turn_echo_takes_no_steer(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, client, end, _rows = _busy_completion_turn(
        done, monkeypatch, echo=True, refusal_steer=False
    )
    deadline = asyncio.get_running_loop().time() + 5.0

    # The capability is read at the write: nothing is written, no ticket stays.
    ticket = await completion_steer.steer_completion(slot, "result", lambda: None, deadline)

    assert ticket is None
    assert client.steers == []
    assert slot._completion_steers == []
    end.set()
    await done.drain()


@pytest.mark.parametrize("known", [True, False], ids=["spawned-here", "unknown-run"])
@pytest.mark.asyncio
async def test_a_run_the_running_turn_spawned_takes_no_steer(
    done: _Done, monkeypatch: pytest.MonkeyPatch, known: bool
) -> None:
    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    done.mgr.get = lambda _aid: _record(_spawned_under="TOKEN") if known else None
    done.state.sessions.turn_token = lambda _key, *, open_attempt: (
        "TOKEN" if open_attempt is False else None
    )

    assert not completion_steer.turn_takes_completion_steer(
        done.state, slot, "dashboard:main", ("a1",)
    )
    end.set()
    await done.drain()


@pytest.mark.parametrize("token", [None, "THIS-TURN"], ids=["no-attempt-open", "other-attempt"])
@pytest.mark.asyncio
async def test_a_run_an_earlier_turn_spawned_takes_the_steer(
    done: _Done, monkeypatch: pytest.MonkeyPatch, token: Any
) -> None:
    # A spawn opens its turn's attempt, so a turn with none open spawned nothing.
    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    done.mgr.get = lambda _aid: _record(_spawned_under="EARLIER-TURN")
    done.state.sessions.turn_token = lambda _key, *, open_attempt: token

    assert completion_steer.turn_takes_completion_steer(done.state, slot, "dashboard:main", ("a1",))
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_a_turn_whose_prompt_is_not_in_flight_takes_no_steer(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Before the prompt is written, or in the turn's tail, no tool boundary is left.
    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    done.state.sessions.turn_prompt_in_flight = lambda _key: False

    assert not completion_steer.turn_takes_completion_steer(
        done.state, slot, "dashboard:main", ("a1",)
    )
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_a_failed_card_write_still_settles_the_delivery(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)

    def _broken(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError("transcript write failed")

    monkeypatch.setattr(dashboard_state, "append_and_surface", _broken)
    info = make_info("a1")
    await asyncio.wait_for(done.done(info), _LOST_RUN_SECS)

    assert info._report_delivered is True
    assert slot._synthesis_completion_turns == 1
    assert slot._subagent_deliveries_inflight == 0
    assert slot.queued == [] and slot._queue == []
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_an_echo_settles_only_its_own_turns_steer() -> None:
    old_turn = asyncio.get_running_loop().create_future()
    old_turn.set_result(None)
    live_turn = asyncio.ensure_future(asyncio.Event().wait())
    settled: list[str] = []
    slot = SimpleNamespace(task=live_turn, _completion_steers=[])
    for text, task in (("old", old_turn), ("live", live_turn), ("other", live_turn)):
        slot._completion_steers.append(
            completion_steer.CompletionSteer(
                text=text, task=task, on_consumed=lambda t=text: settled.append(t)
            )
        )

    completion_steer.settle(slot, wrap_user_message("live") + wrap_user_message("old"))
    completion_steer.settle(slot, "")

    assert settled == ["live"]
    assert [t.text for t in slot._completion_steers] == ["old", "other"]
    live_turn.cancel()


@pytest.mark.parametrize(
    "runtime_global,quiet_end,settles",
    [(False, False, True), (True, False, False), (False, True, False)],
    ids=["own-echo", "runtime-global", "after-a-quiet-end"],
)
@pytest.mark.asyncio
async def test_the_turns_steer_consumed_handler_settles_a_completion_steer(
    tmp_path: Any, runtime_global: bool, quiet_end: bool, settles: bool
) -> None:
    from chat_test_helpers import _make_state

    from kiro_crew.acp.types import EVENT_STEER_CONSUMED, AcpEvent
    from kiro_crew.dashboard.chat_turn import steer_queue

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-completion-steer")
    live_turn = asyncio.ensure_future(asyncio.Event().wait())
    slot.task = live_turn
    settled: list[str] = []
    slot._completion_steers.append(
        completion_steer.CompletionSteer(
            text="[Subagent completion event]\nresult",
            task=live_turn,
            on_consumed=lambda: settled.append("done"),
        )
    )
    turn = SimpleNamespace(
        slot=slot,
        state=state,
        _person_steered_turn=False,
        _refusal_notices=[],
        _refusal_notices_settled=0,
        _user_authority_text="",
        _wake_cycle=None,
        _echo_held=[],
        _held_after_terminal=[],
        _steer_break_owed=None,
        # A turn that already ended quietly (`nothing_to_do`) answers nothing more.
        _terminal_directive_applied=quiet_end,
    )
    event = AcpEvent(
        kind=EVENT_STEER_CONSUMED,
        text=wrap_user_message("[Subagent completion event]\nresult"),
        runtime_global=runtime_global,
    )

    await steer_queue._on_steer_consumed(turn, event)

    assert settled == (["done"] if settles else [])
    live_turn.cancel()


@pytest.mark.asyncio
async def test_a_steered_final_result_marks_the_turn_the_synthesis_gate_judges(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.state import SUBAGENT_FINAL_COMPLETION_NOTE

    slot, client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    # The running turn already carried one result of this batch.
    slot._synthesis_completion_turns = 1
    done.mgr.running_agents_for.return_value = []

    await asyncio.wait_for(done.done(make_info("a2")), _LOST_RUN_SECS)

    assert client.steers[0][0].rstrip().endswith(SUBAGENT_FINAL_COMPLETION_NOTE)
    assert slot._turn_took_final_completion_steer is True
    # Two results in one turn: the drop now needs that turn's consolidated reply.
    assert slot._synthesis_completion_turns == 2
    end.set()
    await done.drain()


@pytest.mark.parametrize("write", [False, RuntimeError("pipe closed")], ids=["refused", "raised"])
@pytest.mark.asyncio
async def test_a_steer_that_was_not_written_keeps_todays_path(
    done: _Done, monkeypatch: pytest.MonkeyPatch, write: Any
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)
    client.write = write

    delivery = asyncio.ensure_future(done.on_done(make_info("a1")))
    await asyncio.wait_for(client.steered.wait(), _LOST_RUN_SECS)
    end.set()
    await asyncio.wait_for(delivery, _LOST_RUN_SECS)
    await done.drain()

    assert rows == []
    assert [kind for _t, kind, _m in slot.queued] == ["subagent_completion"]
    assert slot._completion_steers == []


@pytest.mark.parametrize(
    "record",
    [
        _record(memory_mode="incognito"),
        _record(parent_agent="job-agent", parent_session_key="cron:job"),
    ],
    ids=["out-of-memory-report", "job-report"],
)
@pytest.mark.asyncio
async def test_a_run_whose_report_has_its_own_turn_takes_no_steer(
    done: _Done, monkeypatch: pytest.MonkeyPatch, record: Any
) -> None:
    # Its own turn carries the out-of-memory mark or the job's agent and Trust.
    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    done.mgr.get = lambda _aid: record

    assert not completion_steer.turn_takes_completion_steer(
        done.state, slot, "dashboard:main", ("a1",)
    )
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_an_older_queued_completion_keeps_the_order(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    assert completion_steer.turn_takes_completion_steer(done.state, slot, "dashboard:main", ("a1",))
    slot.queue_append("an older result", kind="subagent_completion")

    assert not completion_steer.turn_takes_completion_steer(
        done.state, slot, "dashboard:main", ("a1",)
    )
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_a_job_report_turn_in_the_tab_takes_no_steer(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import cron_turn_agents

    slot, _client, end, _rows = _busy_completion_turn(done, monkeypatch, echo=True)
    monkeypatch.setattr(cron_turn_agents, "report_runs", lambda key: key == slot.key)

    assert not completion_steer.turn_takes_completion_steer(
        done.state, slot, "dashboard:main", ("a1",)
    )
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_one_deadline_covers_the_write_and_the_wait(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.slack.gateway as gw_mod
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)

    # The deadline is already spent at entry, and the write cap is past the test's
    # bound: only the shared deadline can end the hung write in time.
    monkeypatch.setattr(gw_mod, "INJECTION_TIMEOUT", 0)
    monkeypatch.setattr(completion_steer, "COMPLETION_STEER_WRITE_SECS", FALLBACK_TIMEOUT_SECS)
    assert FALLBACK_TIMEOUT_SECS > _LOST_RUN_SECS  # else an uncapped write ends in time too
    hung = asyncio.Event()

    async def _hangs(text: str, *, origin: str) -> bool:
        client.steers.append((text, origin))
        await hung.wait()
        return True

    client.steer = _hangs  # type: ignore[method-assign]

    await asyncio.wait_for(done.on_done(make_info("a1")), _LOST_RUN_SECS)

    # The turn still runs, so today's path queued it.
    assert [kind for _t, kind, _m in slot.queued] == ["subagent_completion"]
    assert rows == []
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_a_late_echo_removes_the_queued_copy_once(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)
    removed = _remove_by_id(slot)
    _deadline_passes(monkeypatch)
    info = make_info("a1")

    await asyncio.wait_for(done.on_done(info), _LOST_RUN_SECS)
    assert [e["id"] for e in slot._queue] == ["q1"]
    assert slot._synthesis_completion_turns == 1

    # Later in the same turn, the model takes the steer.
    completion_steer.settle(slot, wrap_user_message(client.steers[0][0]))
    completion_steer.settle(slot, wrap_user_message(client.steers[0][0]))

    assert removed == ["q1"] and slot._queue == []
    assert [r["role"] for r in rows] == ["subagent"]
    assert rows[0]["meta"]["steer"] is True
    assert info._report_delivered is True
    # The queued path counted it already.
    assert slot._synthesis_completion_turns == 1
    assert slot._completion_steers == []
    end.set()
    await done.drain()
    assert done.chats == []


@pytest.mark.asyncio
async def test_a_late_echo_after_the_copy_drained_delivers_nothing_more(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)
    _remove_by_id(slot)
    _deadline_passes(monkeypatch)

    await asyncio.wait_for(done.on_done(make_info("a1")), _LOST_RUN_SECS)
    slot._queue.clear()  # Its own turn took it, or the person deleted it.

    completion_steer.settle(slot, wrap_user_message(client.steers[0][0]))

    assert rows == []
    assert slot._synthesis_completion_turns == 1
    end.set()
    await done.drain()


@pytest.mark.parametrize("restored", [False, True], ids=["edited", "edited-then-restored"])
@pytest.mark.asyncio
async def test_a_late_echo_keeps_a_copy_the_person_edited(
    done: _Done, monkeypatch: pytest.MonkeyPatch, restored: bool
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)
    removed = _remove_by_id(slot)
    _deadline_passes(monkeypatch)

    await asyncio.wait_for(done.on_done(make_info("a1")), _LOST_RUN_SECS)
    # A saved edit, as `queue_edit_by_id` records it; the text may be put back as it was.
    slot._queue[0]["edit_rev"] = 1
    if not restored:
        slot._queue[0]["content"] += "\n\nAlso check the logs."

    completion_steer.settle(slot, wrap_user_message(client.steers[0][0]))

    assert removed == [] and [e["id"] for e in slot._queue] == ["q1"]
    assert rows == []
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_an_echo_during_the_busy_wait_delivers_once(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, client, end, rows = _busy_completion_turn(done, monkeypatch, echo=False)
    waits: list[str] = []

    async def _waits(ticket: Any, _turn: Any, _timeout: float) -> bool:
        waits.append("wait")
        if len(waits) == 2:
            # The busy wait: the model takes the steer now.
            completion_steer.settle(slot, wrap_user_message(client.steers[0][0]))
        return ticket.consumed.is_set()

    monkeypatch.setattr(completion_steer, "wait_consumed_or_turn_end", _waits)
    await asyncio.wait_for(done.on_done(make_info("a1")), _LOST_RUN_SECS)

    assert waits == ["wait", "wait"]
    assert [r["role"] for r in rows] == ["subagent"]
    assert slot.queued == [] and slot._queue == []
    assert slot._synthesis_completion_turns == 1
    assert slot._subagent_deliveries_inflight == 0
    end.set()
    await done.drain()
    assert done.chats == []
