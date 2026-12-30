"""An abandoned entitlement probe's late ``session/new`` answer is torn down.

``probe_advertised_models`` opens a throwaway session on the SHARED runtime and
promises to end it. When its ``session/new`` outlives the probe's budget,
``_send_and_await`` keeps the request registered (the ``adopted_future`` it hands
a start collector), and the host may later answer with a session it created.
Nothing else owns that answer on the probe path, so without a teardown the
session stays in the shared process for the runtime's whole life. The same holds
for a probe whose caller is cancelled while the request is outstanding.

The test drives the real wire (``_send_and_await``, the reader loop) on a fake
process. The loop's clock is a value the test moves past the probe's budget, so
the wait takes its timeout branch with no wall time spent. It counts the
teardowns issued for the late session.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from acp_runtime_helpers import (
    _bounded,
    _drain,
    _feed,
    _make_runtime,
    _start_reader,
    _stop_reader,
)

from kiro_crew.acp import runtime_session_create as create
from kiro_crew.acp.runtime_session_create import _ENTITLEMENT_PROBE_TIMEOUT
from kiro_crew.acp.types import METHOD_SESSION_NEW
from kiro_crew.testing.wait import async_wait_until

_LATE_ID = "probe-late"


def _sent_new(proc) -> bool:
    return any(f.get("method") == METHOD_SESSION_NEW for f in _written_requests(proc))


def _written_requests(proc) -> list[dict]:
    frames = []
    for call in proc.stdin.write.call_args_list:
        raw = call.args[0]
        for line in (raw.decode() if isinstance(raw, bytes) else str(raw)).splitlines():
            if line.strip():
                frames.append(json.loads(line))
    return frames


async def _probe_then_answer_late(monkeypatch, late, *, cancel=False, expire=True):
    """Run a probe that gives up, then let *late* happen to its request.

    With *cancel* the probe's caller is cancelled first, and *expire* says whether
    the request's own budget runs out after that. *late* is
    ``(rt, reader, req_id) -> None``. Returns ``(torn_down, unclaimed)``: the session ids handed to ``terminate_session``, and whether each was in
    ``_unclaimed_new_sessions`` then (a host-side teardown, not a local unregister).
    """
    rt, reader, proc = _make_runtime()
    reading = await _start_reader(rt)
    torn_down: list[str] = []
    unclaimed: list[bool] = []

    async def _count_teardown(session_id: str) -> None:
        torn_down.append(session_id)
        unclaimed.append(session_id in rt._unclaimed_new_sessions)
        rt._unclaimed_new_sessions.discard(session_id)

    monkeypatch.setattr(rt, "terminate_session", _count_teardown)
    loop = asyncio.get_running_loop()
    try:
        probe = asyncio.ensure_future(rt.probe_advertised_models())
        await async_wait_until(
            lambda: probe.done() or _sent_new(proc), describe=lambda: "no session/new was sent"
        )
        (request,) = [f for f in _written_requests(proc) if f.get("method") == METHOD_SESSION_NEW]
        if cancel:
            probe.cancel()
            with pytest.raises(asyncio.CancelledError):
                await _bounded(probe, what="the cancelled probe to end")
            assert not rt._entitlement_probe_lock.locked()
        if expire:
            # Move the loop's clock past the probe's budget until its wait gives up,
            # however many loop turns arming that deadline takes. The clock keeps
            # running after the jump, so the bounded waits below still time out.
            real_time = loop.time
            skipped = [0.0]
            monkeypatch.setattr(loop, "time", lambda: real_time() + skipped[0])
            for _ in range(50):
                if request["id"] in rt._pending_requests.adopted and probe.done():
                    break
                skipped[0] += _ENTITLEMENT_PROBE_TIMEOUT + 1.0
                await asyncio.sleep(0)
            assert probe.done(), "the probe's session/new wait never timed out"
            assert request["id"] in rt._pending_requests.adopted, "the request never timed out"
        if not cancel:
            # The probe gives up: no evidence.
            assert await probe == []
        assert torn_down == []
        pending = rt._pending_requests.get(request["id"])
        assert pending is not None, "the abandoned session/new should stay registered"
        assert not pending.done(), "the abandoned session/new was given up on"

        late(rt, reader, request["id"])
        await _drain(reader)
        assert pending.done(), "the late answer was never read"
        # Let the done-callbacks and any teardown task they start finish.
        for _ in range(10):
            await asyncio.sleep(0)
        await asyncio.gather(*list(create._ABANDONED_NEW_CLOSES), return_exceptions=True)
        return torn_down, unclaimed
    finally:
        await _stop_reader(reading)


def _answer(reader, req_id, **body) -> None:
    _feed(reader, {"jsonrpc": "2.0", "id": req_id, **body})


@pytest.mark.asyncio
async def test_a_probe_session_new_answered_after_its_budget_is_torn_down(monkeypatch):
    torn_down, unclaimed = await _probe_then_answer_late(
        monkeypatch,
        lambda rt, reader, req_id: _answer(reader, req_id, result={"sessionId": _LATE_ID}),
    )
    assert torn_down == [_LATE_ID], (
        "the probe's late session stays resident on the shared runtime: "
        f"teardowns issued {torn_down!r}"
    )
    assert unclaimed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("expire", [False, True], ids=["within_budget", "past_budget"])
async def test_a_cancelled_probes_session_is_torn_down_when_its_answer_lands(monkeypatch, expire):
    torn_down, unclaimed = await _probe_then_answer_late(
        monkeypatch,
        lambda rt, reader, req_id: _answer(reader, req_id, result={"sessionId": _LATE_ID}),
        cancel=True,
        expire=expire,
    )
    assert torn_down == [_LATE_ID]
    assert unclaimed == [True]


@pytest.mark.asyncio
async def test_a_cancelled_probe_whose_runtime_dies_tears_nothing_down(monkeypatch):
    torn_down, _ = await _probe_then_answer_late(
        monkeypatch,
        lambda rt, reader, req_id: rt._mark_dead("test: the process went away"),
        cancel=True,
        expire=False,
    )
    assert torn_down == []


@pytest.mark.asyncio
async def test_a_late_probe_id_a_real_session_registered_meanwhile_is_left_alone(monkeypatch):
    def _registered_then_answered(rt, reader, req_id):
        rt._session_queues[_LATE_ID] = asyncio.Queue()
        _answer(reader, req_id, result={"sessionId": _LATE_ID})

    torn_down, _ = await _probe_then_answer_late(monkeypatch, _registered_then_answered)
    assert torn_down == []


@pytest.mark.asyncio
async def test_a_late_probe_id_registered_after_the_answer_landed_is_left_alone(monkeypatch):
    """The id is checked when the teardown runs, not only when the answer lands."""

    def _answered_then_registered(rt, reader, req_id):
        rt._pending_requests[req_id].add_done_callback(
            lambda _done: rt._session_queues.setdefault(_LATE_ID, asyncio.Queue())
        )
        _answer(reader, req_id, result={"sessionId": _LATE_ID})

    torn_down, _ = await _probe_then_answer_late(monkeypatch, _answered_then_registered)
    assert torn_down == []


@pytest.mark.asyncio
async def test_a_late_probe_error_answer_tears_nothing_down(monkeypatch):
    torn_down, _ = await _probe_then_answer_late(
        monkeypatch,
        lambda rt, reader, req_id: _answer(
            reader, req_id, error={"code": -32000, "message": "refused"}
        ),
    )
    assert torn_down == []


@pytest.mark.asyncio
async def test_a_runtime_death_after_the_probe_gave_up_tears_nothing_down(monkeypatch):
    torn_down, _ = await _probe_then_answer_late(
        monkeypatch, lambda rt, reader, req_id: rt._mark_dead("test: the process went away")
    )
    assert torn_down == []
