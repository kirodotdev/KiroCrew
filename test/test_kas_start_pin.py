"""A config-option write takes its answer off the session queue, so a start can send it early.

KAS answers every request late while it connects a new session's MCP servers. A
configured model sent once the start's MCP wait was over could outlast its 10 s
bound, so the start paid the bound and recorded the session on the wrong model.
The start now sends the pin when the mode is set (``create_session``'s
``on_mode_set``), and ``set_config_option`` reads its answer straight from the
runtime: the MCP wait drains the session queue and throws every response on it
away. Its wait lasts the bound from the send, or until the start's MCP wait ends
when that is later. A pin's write still unanswered then lets the start go on, and
the pin's task keeps waiting for the answer (``kas_start_late_answer``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _feed, _make_runtime, _start_reader, _stop_reader

from kiro_crew.acp import session_handle_model_selection as model_selection
from kiro_crew.acp.client import AcpError, AcpTimeoutError
from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SET_CONFIG_OPTION
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import async_wait_until, finished

PIN = "claude-opus-5.5"
#: A model KAS serves somewhere, but not on this session's select.
UNLISTED = "claude-sonnet-4.5"
#: The model a session the account does not serve ``auto`` is switched to.
SERVED = "claude-haiku-4.5"
SESSION = "sess-b"
LEVELS = ["low", "medium", "high", "xhigh", "max"]

#: The options KAS answers a concrete model write with: it serves ``effortLevel`` now.
OPTIONS_WITH_MODEL = [
    {
        "type": "select",
        "id": "model",
        "currentValue": PIN,
        "options": [{"value": v, "name": v} for v in ("auto", PIN)],
    },
    {
        "type": "select",
        "id": "effortLevel",
        "currentValue": "medium",
        "options": [{"value": v, "name": v} for v in LEVELS],
    },
]
#: A new session's ``model`` select: on ``auto``, which the account is served.
AUTO_SELECT = dict(OPTIONS_WITH_MODEL[0], currentValue="auto")


def _rig(backend: str = ACP_BACKEND_KAS, *, select: bool = True):
    """A handle on a real ``AcpRuntime`` whose fake process the test answers for.

    ``select=False`` is an engine whose ``session/new`` answer carries no ``model``
    select (KAS 0.66.117 and later send it in a ``config_option_update``).
    """
    rt, reader, proc = _make_runtime()
    rt._acp_backend = backend
    queue: asyncio.Queue = asyncio.Queue()
    rt._session_queues[SESSION] = queue
    handle = AcpSessionHandle(
        session_id=SESSION, queue=queue, runtime=rt, watchdog=WatchdogSettings()
    )
    if select:
        handle.store_session_config({"sessionId": SESSION, "configOptions": [AUTO_SELECT]})
    return rt, reader, proc, handle


def _model_frames(proc) -> list[dict]:
    return [
        w
        for w in _written(proc)
        if w.get("method") == METHOD_SET_CONFIG_OPTION
        and (w.get("params") or {}).get("configId") == "model"
    ]


def _model_writes(proc) -> list[str]:
    return [w["params"]["value"] for w in _model_frames(proc)]


async def _model_write(proc, index: int) -> dict:
    """The session's *index*-th model write, once it is out."""
    await async_wait_until(
        lambda: len(_model_frames(proc)) > index,
        describe=lambda: f"no model write #{index} in {_written(proc)}",
    )
    return _model_frames(proc)[index]


def _written(proc) -> list[dict]:
    return [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]


async def _written_write(proc, config_id: str) -> dict:
    """The config-option request the session wrote for *config_id*, once it is out."""

    def frame() -> dict | None:
        for sent in _written(proc):
            params = sent.get("params") or {}
            if (
                sent.get("method") == METHOD_SET_CONFIG_OPTION
                and params.get("configId") == config_id
            ):
                return sent
        return None

    await async_wait_until(frame, describe=lambda: f"no {config_id} write in {_written(proc)}")
    found = frame()
    assert found is not None
    return found


def _answer(reader, request: dict, result: dict | None = None, error: dict | None = None) -> None:
    body = {"error": error} if error is not None else {"result": result or {}}
    _feed(reader, {"jsonrpc": "2.0", "id": request["id"], **body})


def _as_on_mode_set(drain_done: asyncio.Event, start, *args):
    """Call *start* as ``create_session`` calls ``on_mode_set``: the tasks it starts see *drain_done*."""
    previous = model_selection.START_WAIT_END.get()
    model_selection.START_WAIT_END.set(drain_done)
    try:
        return start(*args)
    finally:
        model_selection.START_WAIT_END.set(previous)


@pytest.mark.asyncio
async def test_a_drain_running_alongside_no_longer_loses_the_reply() -> None:
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    # A start's drain reads the session queue and discards every response on it.
    drain = asyncio.ensure_future(
        handle.drain_init(duration=60.0, idle_exit=60.0, no_report_ceiling=0.0)
    )
    write = asyncio.ensure_future(handle.set_config_option("model", PIN))
    try:
        _answer(reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL})
        await finished(write, "the model write, answered while the drain reads the queue")
        assert handle.supports_config_option("effortLevel")
    finally:
        drain.cancel()
        write.cancel()
        await asyncio.wait({drain, write})
        await _stop_reader(reader_task)


@pytest.mark.asyncio
async def test_an_answer_after_the_bound_counts_while_the_start_still_waits(monkeypatch) -> None:
    # The bound is spent at once, so only the start's own wait keeps the write open.
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    write = _as_on_mode_set(
        asyncio.Event(), asyncio.ensure_future, handle.set_config_option("model", PIN)
    )
    try:
        _answer(reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL})
        await finished(write, "the model write, answered during the start's MCP wait")
        assert handle.supports_config_option("effortLevel")
    finally:
        await _stop_reader(reader_task)


@pytest.mark.asyncio
async def test_no_answer_by_the_end_of_the_start_wait_times_out(monkeypatch) -> None:
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    drain_done = asyncio.Event()
    write = _as_on_mode_set(
        drain_done, asyncio.ensure_future, handle.set_config_option("model", PIN)
    )
    try:
        await _written_write(proc, "model")
        assert not write.done()
        drain_done.set()
        with pytest.raises(AcpTimeoutError):
            await finished(write, "the model write after the start's MCP wait ended")
        assert rt._pending_requests == {}
    finally:
        await _stop_reader(reader_task)


@pytest.mark.asyncio
async def test_without_a_start_wait_the_bound_is_unchanged(monkeypatch) -> None:
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    try:
        assert model_selection.START_WAIT_END.get() is None
        with pytest.raises(AcpTimeoutError):
            await finished(handle.set_config_option("model", PIN), "the unanswered model write")
        assert rt._pending_requests == {}
    finally:
        await _stop_reader(reader_task)


@pytest.mark.asyncio
async def test_an_error_answer_keeps_the_mapping_and_its_code() -> None:
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    write = asyncio.ensure_future(handle.set_config_option("model", PIN))
    try:
        _answer(
            reader,
            await _written_write(proc, "model"),
            error={"code": -32602, "message": "Invalid params"},
        )
        with pytest.raises(AcpError) as refused:
            await finished(write, "the refused model write")
        assert refused.value.code == -32602
    finally:
        await _stop_reader(reader_task)


# create_session sends the caller's early writes before its MCP wait.


@pytest.mark.asyncio
async def test_a_write_sent_when_the_mode_is_set_is_answered_inside_the_mcp_wait(
    monkeypatch,
) -> None:
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc = _make_runtime()
    rt._finish_session_init = MagicMock(return_value=[])  # type: ignore[method-assign]
    rt._send_and_await = AsyncMock(  # type: ignore[method-assign]
        side_effect=[
            {
                "sessionId": SESSION,
                "modes": {
                    "currentModeId": "kirocrew",
                    "availableModes": [{"id": "kirocrew"}, {"id": "ops"}],
                },
            },
            {},
        ]
    )
    reader_task = await _start_reader(rt)
    mcp_ready = asyncio.Event()
    in_wait = asyncio.Event()

    async def _mcp_wait(*_args, **_kwargs) -> None:
        # The start's MCP wait, which ends only when the test says so.
        in_wait.set()
        await mcp_ready.wait()

    writes: list[asyncio.Task[None]] = []

    def _on_mode_set(handle: AcpSessionHandle) -> None:
        writes.append(asyncio.ensure_future(handle.set_config_option("model", PIN)))

    with patch.object(AcpSessionHandle, "drain_init", _mcp_wait):
        start = asyncio.ensure_future(
            rt.create_session(agent="ops", mcp_servers=[], on_mode_set=_on_mode_set)
        )
        try:
            _answer(
                reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL}
            )
            await finished(writes[0], "the early model write")
            assert in_wait.is_set() and not start.done()
            mcp_ready.set()
            handle = await finished(start, "create_session")
        finally:
            mcp_ready.set()
            await _stop_reader(reader_task)
    assert handle.supports_config_option("effortLevel")
    assert model_selection.START_WAIT_END.get() is None


@pytest.mark.asyncio
async def test_a_write_the_mcp_wait_sends_itself_keeps_its_own_bound(monkeypatch) -> None:
    # The served-default switch writes from inside the wait: were it to wait for the
    # wait's end, it would wait for itself, and an engine that never answers would
    # hold the start for good.
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, _reader, _proc = _make_runtime()
    rt._finish_session_init = MagicMock(return_value=[])  # type: ignore[method-assign]
    rt._send_and_await = AsyncMock(  # type: ignore[method-assign]
        side_effect=[
            {
                "sessionId": SESSION,
                "modes": {
                    "currentModeId": "kirocrew",
                    "availableModes": [{"id": "kirocrew"}, {"id": "ops"}],
                },
            },
            {},
        ]
    )
    reader_task = await _start_reader(rt)
    own_write: list[BaseException] = []

    async def _mcp_wait(handle: AcpSessionHandle, *_args, **_kwargs) -> None:
        try:
            await handle.set_config_option("model", PIN)
        except AcpTimeoutError as exc:
            own_write.append(exc)

    with patch.object(AcpSessionHandle, "drain_init", _mcp_wait):
        try:
            await finished(
                rt.create_session(agent="ops", mcp_servers=[], on_mode_set=lambda _handle: None),
                "create_session, whose MCP wait writes and gets no answer",
            )
        finally:
            await _stop_reader(reader_task)
    assert len(own_write) == 1


# The provider's early pin: model first, then the effort the model's answer offers.


def _pin_module():
    """``kas_start_pin``, imported in the test body so the handle tests above still run without it."""
    from kiro_crew.providers import kas_start_pin

    return kas_start_pin


def _provider(effort: str = "xhigh") -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    client = MagicMock()
    client.backend = ACP_BACKEND_KAS
    client._model = PIN
    provider._client = client
    provider._effort_per_model = {PIN: effort} if effort else {}
    provider._effort_defaults = {}
    return provider


@pytest.mark.asyncio
async def test_the_pin_and_its_effort_land_while_the_mcp_wait_runs(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        assert slot.task is not None
        _answer(reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL})
        effort = await _written_write(proc, "effortLevel")
        assert effort["params"]["value"] == "xhigh"
        _answer(reader, effort, {"configOptions": OPTIONS_WITH_MODEL})
        await finished(asyncio.wait({slot.task}), "the early pin and its effort")
        drain_done.set()
        sent, waited_ms = await kas_start_pin.finish_early_pin(slot)
    finally:
        await _stop_reader(reader_task)
    assert sent is True and waited_ms is not None
    assert handle.served_model == PIN
    assert provider._start_effort_applied is True


@pytest.mark.asyncio
async def test_the_early_effort_uses_the_model_the_session_serves() -> None:
    rt, reader, proc, handle = _rig()
    handle.store_session_config(
        {
            "sessionId": SESSION,
            "configOptions": [
                dict(OPTIONS_WITH_MODEL[0], currentValue="auto"),
                OPTIONS_WITH_MODEL[1],
            ],
        }
    )
    handle._model = ""
    handle._resolved_model_id = UNLISTED
    reader_task = await _start_reader(rt)
    provider = _provider()
    provider._effort_per_model = {PIN: "xhigh", UNLISTED: "low"}
    write = asyncio.ensure_future(provider._apply_initial_effort(client=handle))
    try:
        assert handle.model == ""
        assert handle.served_model == UNLISTED
        effort = await _written_write(proc, "effortLevel")
        assert effort["params"]["value"] == "low"
        _answer(reader, effort, {"configOptions": OPTIONS_WITH_MODEL})
        await finished(write, "the early effort keyed on the model the session serves")
    finally:
        write.cancel()
        await asyncio.wait({write})
        await _stop_reader(reader_task)


@pytest.mark.asyncio
async def test_the_set_model_phase_counts_the_pin_write_and_not_the_effort(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    clock = [100.0]
    monkeypatch.setattr(kas_start_pin, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    try:
        _as_on_mode_set(asyncio.Event(), kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        # ``create_session`` has returned and the start waits for the pin from t=100.
        finish = asyncio.ensure_future(kas_start_pin.finish_early_pin(slot))
        model = await _written_write(proc, "model")
        clock[0] = 102.0
        _answer(reader, model, {"configOptions": OPTIONS_WITH_MODEL})
        effort = await _written_write(proc, "effortLevel")
        clock[0] = 107.0
        _answer(reader, effort, {"configOptions": OPTIONS_WITH_MODEL})
        sent, waited_ms = await finished(finish, "the start's wait for the early pin")
    finally:
        await _stop_reader(reader_task)
    assert sent is True
    assert waited_ms == 2000.0


@pytest.mark.asyncio
async def test_a_refused_pin_is_still_recorded_and_pushes_no_effort(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        # A pin the session's own select does not list is refused before the wire.
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, UNLISTED, slot, handle)
        await finished(asyncio.wait({slot.task}), "the refused early pin")
        assert handle.model_pin_refused == UNLISTED
        # An engine that refuses a listed pin leaves the session on its default.
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        _answer(
            reader, await _written_write(proc, "model"), error={"code": -32603, "message": "boom"}
        )
        await finished(asyncio.wait({slot.task}), "the early pin the engine refused")
    finally:
        await _stop_reader(reader_task)
    assert handle.served_model != PIN
    assert [
        w for w in _written(proc) if (w.get("params") or {}).get("configId") == "effortLevel"
    ] == []


@pytest.mark.asyncio
async def test_an_unpinned_start_sends_no_early_model() -> None:
    kas_start_pin = _pin_module()
    _rt, _reader, _proc, handle = _rig()
    slot = kas_start_pin.EarlyPinSlot()
    kas_start_pin.start_pin_early(_provider(), "", slot, handle)
    kas_start_pin.start_pin_early(_provider(), "auto", slot, handle)
    assert slot.task is None
    assert handle.served_default_after_pin is False


@pytest.mark.asyncio
async def test_a_select_that_comes_after_session_new_still_sends_the_pin_in_the_wait(
    monkeypatch,
) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig(select=False)
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, _provider(), PIN, slot, handle)
        # The engine's late config_option_update, as the MCP wait's drain stores it.
        handle.absorb_config_options([AUTO_SELECT])
        _answer(reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL})
        _answer(
            reader, await _written_write(proc, "effortLevel"), {"configOptions": OPTIONS_WITH_MODEL}
        )
        await finished(asyncio.wait({slot.task}), "the early pin, once the late select came")
        assert not drain_done.is_set()
        drain_done.set()
        handled, _waited_ms = await kas_start_pin.finish_early_pin(slot)
    finally:
        await _stop_reader(reader_task)
    assert handled is True
    assert handle.served_model == PIN


@pytest.mark.asyncio
async def test_a_select_that_never_comes_sends_nothing_early() -> None:
    kas_start_pin = _pin_module()
    _rt, _reader, proc, handle = _rig(select=False)
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, _provider(), PIN, slot, handle)
    drain_done.set()
    handled, waited_ms = await finished(
        kas_start_pin.finish_early_pin(slot), "the early pin whose select never came"
    )
    # The start sends the pin itself after the wait, as it does with no early pin.
    assert (handled, waited_ms) == (False, None)
    assert handle.served_default_after_pin is False
    assert _model_writes(proc) == []


def _absorb_select_without_auto(handle: AcpSessionHandle) -> None:
    """A select on ``auto`` that this account is not served: the default needs a switch."""
    handle.absorb_config_options(
        [
            {
                "type": "select",
                "id": "model",
                "currentValue": "auto",
                "options": [{"value": v, "name": v} for v in (SERVED, PIN)],
            }
        ]
    )
    assert handle._kas_auto_fallback == SERVED


@pytest.mark.asyncio
async def test_the_served_default_switch_never_lands_on_the_early_pin(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig(select=False)
    _absorb_select_without_auto(handle)
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    try:
        _as_on_mode_set(
            asyncio.Event(), kas_start_pin.start_pin_early, _provider(effort=""), PIN, slot, handle
        )
        pin = await _written_write(proc, "model")
        # The MCP wait's own check, while the pin is out.
        await finished(handle.ensure_served_default(), "the check inside the MCP wait")
        _answer(reader, pin, {"configOptions": OPTIONS_WITH_MODEL})
        await finished(asyncio.wait({slot.task}), "the early pin")
        # The same check once the pin has landed, as the MCP wait's settle makes it.
        await finished(handle.ensure_served_default(), "the check after the pin landed")
    finally:
        await _stop_reader(reader_task)
    assert _model_writes(proc) == [PIN]
    assert handle.served_model == PIN


@pytest.mark.asyncio
async def test_a_pin_that_does_not_land_gets_the_served_default_switch_after_it(
    monkeypatch,
) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig(select=False)
    _absorb_select_without_auto(handle)
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    try:
        _as_on_mode_set(
            asyncio.Event(), kas_start_pin.start_pin_early, _provider(effort=""), PIN, slot, handle
        )
        await finished(handle.ensure_served_default(), "the check inside the MCP wait")
        _answer(reader, await _model_write(proc, 0), error={"code": -32603, "message": "boom"})
        _answer(
            reader,
            await _model_write(proc, 1),
            {"configOptions": [dict(AUTO_SELECT, currentValue=SERVED)]},
        )
        await finished(asyncio.wait({slot.task}), "the refused early pin and the switch after it")
    finally:
        await _stop_reader(reader_task)
    assert _model_writes(proc) == [PIN, SERVED]
    assert handle.served_model == SERVED


@pytest.mark.asyncio
async def test_a_withheld_pin_stays_recorded_after_the_switch(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig(select=False)
    _absorb_select_without_auto(handle)
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    try:
        # A pin the select does not list is withheld; the switch follows it.
        _as_on_mode_set(
            asyncio.Event(),
            kas_start_pin.start_pin_early,
            _provider(effort=""),
            UNLISTED,
            slot,
            handle,
        )
        switch = await _model_write(proc, 0)
        # The MCP wait's own check, while the task's switch is still out.
        await finished(handle.ensure_served_default(), "the check inside the MCP wait")
        _answer(reader, switch, {"configOptions": [dict(AUTO_SELECT, currentValue=SERVED)]})
        await finished(asyncio.wait({slot.task}), "the withheld pin and the switch after it")
    finally:
        await _stop_reader(reader_task)
    # One switch, sent by the pin's task, and the refusal survives it.
    assert _model_writes(proc) == [SERVED]
    assert handle.served_model == SERVED
    assert handle.model_pin_refused == UNLISTED


@pytest.mark.asyncio
async def test_an_unanswered_pin_does_not_hold_the_mcp_wait(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, _reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, _provider(), PIN, slot, handle)
        await _written_write(proc, "model")
        # The pin's answer waits for the MCP wait's end, so the wait's own check
        # must not wait for the pin.
        await finished(handle.ensure_served_default(), "the check inside the MCP wait")
        assert slot.task is not None and not slot.task.done()
        drain_done.set()
        handled, _waited_ms = await finished(
            kas_start_pin.finish_early_pin(slot), "the unanswered early pin"
        )
        # The start went on; the pin's task still waits for its answer.
        assert not slot.task.done()
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert handled is True
    assert handle.served_model != PIN


# A write still unanswered at the start's deadline: the start goes on, and the pin's
# task keeps waiting for the answer, then ends the write as an on-time one would.

#: A model this session serves besides the pin, for a write that replaces the pin's.
OTHER = "claude-sonnet-5.5"


async def _cancel_pin(slot) -> None:
    if slot.task is not None:
        slot.task.cancel()
        await asyncio.wait({slot.task})


async def _released_start(proc, slot, drain_done: asyncio.Event) -> dict:
    """End the start's MCP wait with the model write unanswered; return that write."""
    kas_start_pin = _pin_module()
    model = await _written_write(proc, "model")
    drain_done.set()
    handled, _waited_ms = await finished(
        kas_start_pin.finish_early_pin(slot), "the start, which goes on at its deadline"
    )
    assert handled is True
    assert slot.task is not None and not slot.task.done()
    return model


def _effort_writes(proc) -> list[str]:
    return [
        w["params"]["value"]
        for w in _written(proc)
        if (w.get("params") or {}).get("configId") == "effortLevel"
    ]


@pytest.mark.asyncio
async def test_a_model_answer_after_the_start_went_on_records_the_model_and_its_effort(
    monkeypatch, caplog
) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    caplog.set_level(logging.DEBUG)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        model = await _released_start(proc, slot, drain_done)
        # The start leaves the effort to the pin's task, which has not sent it yet.
        assert handle.served_model != PIN
        assert provider._start_effort_applied is True
        assert _effort_writes(proc) == []
        _answer(reader, model, {"configOptions": OPTIONS_WITH_MODEL})
        effort = await _written_write(proc, "effortLevel")
        _answer(reader, effort, {"configOptions": OPTIONS_WITH_MODEL})
        await finished(asyncio.wait({slot.task}), "the late pin and its effort")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert (handle.model, handle.served_model) == (PIN, PIN)
    assert effort["params"]["value"] == "xhigh"
    assert provider._start_effort_applied is True
    assert rt._pending_requests == {}
    assert "Failed to set model" not in caplog.text
    assert "Unmatched response" not in caplog.text


@pytest.mark.asyncio
async def test_an_effort_answer_after_the_start_went_on_still_counts(monkeypatch, caplog) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    effort_set = [
        OPTIONS_WITH_MODEL[0],
        dict(OPTIONS_WITH_MODEL[1], currentValue="xhigh"),
    ]
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        _answer(reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL})
        effort = await _written_write(proc, "effortLevel")
        drain_done.set()
        await finished(kas_start_pin.finish_early_pin(slot), "the start, at its deadline")
        assert not slot.task.done()
        _answer(reader, effort, {"configOptions": effort_set})
        await finished(asyncio.wait({slot.task}), "the late effort")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert handle._config_options == effort_set
    assert provider._start_effort_applied is True
    assert "ACP initial effort apply failed" not in caplog.text


@pytest.mark.asyncio
async def test_a_late_answer_behind_a_later_model_write_changes_nothing(
    monkeypatch, caplog
) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    caplog.set_level(logging.INFO)
    rt, reader, proc, handle = _rig()
    select = dict(AUTO_SELECT, options=[{"value": v, "name": v} for v in ("auto", PIN, OTHER)])
    handle.absorb_config_options([select])
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    on_other = [dict(select, currentValue=OTHER), OPTIONS_WITH_MODEL[1]]
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        pin = await _released_start(proc, slot, drain_done)
        # Someone picks another model while the pin's answer is still out.
        monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 30.0)
        pick = asyncio.ensure_future(handle.set_model(OTHER))
        _answer(reader, await _model_write(proc, 1), {"configOptions": on_other})
        await finished(pick, "the later pick")
        _answer(reader, pin, {"configOptions": OPTIONS_WITH_MODEL})
        await finished(asyncio.wait({slot.task}), "the pin, answered behind the pick")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert handle.model == OTHER
    assert handle._config_options == on_other
    assert _model_writes(proc) == [PIN, OTHER]
    assert _effort_writes(proc) == []
    assert "Failed to set model" not in caplog.text
    assert "the later write stands" in caplog.text


@pytest.mark.asyncio
async def test_a_late_answer_behind_another_option_write_still_counts(monkeypatch, caplog) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    caplog.set_level(logging.INFO)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        pin = await _released_start(proc, slot, drain_done)
        # The first prompt settles an option the model's offer does not depend on.
        monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 30.0)
        other = asyncio.ensure_future(handle.set_config_option("approveForMe", "on"))
        _answer(reader, await _written_write(proc, "approveForMe"))
        await finished(other, "the unrelated option write")
        _answer(reader, pin, {"configOptions": OPTIONS_WITH_MODEL})
        _answer(
            reader, await _written_write(proc, "effortLevel"), {"configOptions": OPTIONS_WITH_MODEL}
        )
        await finished(asyncio.wait({slot.task}), "the late pin and its effort")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert handle.model == PIN
    assert _effort_writes(proc) == ["xhigh"]
    assert "the later write stands" not in caplog.text


@pytest.mark.asyncio
async def test_a_late_refusal_behind_a_later_effort_write_steps_no_further(
    monkeypatch, caplog
) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    caplog.set_level(logging.INFO)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        _answer(reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL})
        effort = await _written_write(proc, "effortLevel")
        drain_done.set()
        await finished(kas_start_pin.finish_early_pin(slot), "the start, at its deadline")
        # Someone picks another level while the start's effort is still out.
        monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 30.0)
        pick = asyncio.ensure_future(handle.set_config_option("effortLevel", "low"))
        await async_wait_until(lambda: len(_effort_writes(proc)) == 2, describe=lambda: "no pick")
        _answer(reader, _written(proc)[-1], {"configOptions": OPTIONS_WITH_MODEL})
        await finished(pick, "the later pick")
        # The engine refuses the start's level only now: a step down would land on the pick.
        refusal = {"code": -32602, "message": "Invalid value for config option effortLevel: xhigh"}
        _answer(reader, effort, error=refusal)
        await finished(asyncio.wait({slot.task}), "the start's effort, refused behind the pick")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert _effort_writes(proc) == ["xhigh", "low"]
    assert "the later write stands" in caplog.text
    assert "ACP initial effort apply failed" not in caplog.text


@pytest.mark.asyncio
async def test_the_set_model_phase_leaves_out_a_late_effort(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    clock = [100.0]
    monkeypatch.setattr(kas_start_pin, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, _provider(), PIN, slot, handle)
        finish = asyncio.ensure_future(kas_start_pin.finish_early_pin(slot))
        model = await _written_write(proc, "model")
        clock[0] = 102.0
        _answer(reader, model, {"configOptions": OPTIONS_WITH_MODEL})
        await _written_write(proc, "effortLevel")
        clock[0] = 107.0
        drain_done.set()
        sent, waited_ms = await finished(finish, "the start, released by its late effort")
        assert not slot.task.done()
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert (sent, waited_ms) == (True, 2000.0)


@pytest.mark.asyncio
async def test_a_task_that_fails_after_its_start_went_on_is_logged(monkeypatch, caplog) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    provider._apply_initial_effort = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        pin = await _released_start(proc, slot, drain_done)
        _answer(reader, pin, {"configOptions": OPTIONS_WITH_MODEL})
        await finished(asyncio.wait({slot.task}), "the late pin, whose effort push fails")
        await async_wait_until(
            lambda: "failed after the start went on" in caplog.text,
            describe=lambda: f"no failure line in {caplog.text!r}",
        )
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)


@pytest.mark.asyncio
async def test_a_late_served_default_switch_leaves_the_effort_to_the_start(monkeypatch) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    # The account cannot run the pin, so nothing is written for it.
    monkeypatch.setattr(kas_start_pin, "apply_configured_model", AsyncMock(return_value=None))
    rt, _reader, proc, handle = _rig(select=False)
    _absorb_select_without_auto(handle)
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        assert (await _model_write(proc, 0))["params"]["value"] == SERVED
        drain_done.set()
        await finished(kas_start_pin.finish_early_pin(slot), "the start, its switch unanswered")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    # The switch timed out on its own deadline and released nothing, so ``start()``
    # pushes the effort itself.
    assert not slot.progress.released.is_set()
    assert slot.task is not None and slot.task.done() and not slot.task.cancelled()
    assert provider._start_effort_applied is False
    assert _effort_writes(proc) == []


@pytest.mark.asyncio
async def test_an_on_time_refusal_after_the_start_went_on_steps_no_further(
    monkeypatch, caplog
) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    caplog.set_level(logging.INFO)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    provider = _provider()
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, provider, PIN, slot, handle)
        pin = await _released_start(proc, slot, drain_done)
        # From here every write gets its full deadline, so the effort is answered on time.
        monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 30.0)
        _answer(reader, pin, {"configOptions": OPTIONS_WITH_MODEL})
        effort = await _written_write(proc, "effortLevel")
        # The session is in use now: someone picks another level first.
        pick = asyncio.ensure_future(handle.set_config_option("effortLevel", "low"))
        await async_wait_until(lambda: len(_effort_writes(proc)) == 2, describe=lambda: "no pick")
        _answer(reader, _written(proc)[-1], {"configOptions": OPTIONS_WITH_MODEL})
        await finished(pick, "the pick")
        # The start's level is refused, still within its deadline: no step down follows.
        refusal = {"code": -32602, "message": "Invalid value for config option effortLevel: xhigh"}
        _answer(reader, effort, error=refusal)
        # The task ends, or a step-down write goes out over the pick.
        await async_wait_until(
            lambda: slot.task.done() or len(_effort_writes(proc)) > 2,
            describe=lambda: f"neither an end nor a step down: {_effort_writes(proc)}",
        )
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert _effort_writes(proc) == ["xhigh", "low"]
    assert "the later write stands" in caplog.text


@pytest.mark.asyncio
async def test_a_write_is_counted_before_its_frame_goes_out() -> None:
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    counted: list[dict[str, int]] = []
    send = rt.send_request_for_answer

    async def _send(*args, **kwargs):
        counted.append(dict(handle.config_writes_sent))
        return await send(*args, **kwargs)

    rt.send_request_for_answer = _send  # type: ignore[method-assign]
    write = asyncio.ensure_future(handle.set_config_option("model", PIN))
    try:
        _answer(reader, await _written_write(proc, "model"), {"configOptions": OPTIONS_WITH_MODEL})
        await finished(write, "the model write")
    finally:
        await _stop_reader(reader_task)
    # An older answer the reader resolves while this frame drains already sees it.
    assert counted == [{"model": 1}]


@pytest.mark.asyncio
async def test_a_pin_never_answered_fails_at_the_late_bound(monkeypatch, caplog) -> None:
    from kiro_crew.acp import kas_start_late_answer as late_answer

    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    monkeypatch.setattr(late_answer, "LATE_ANSWER_BOUND", 0.0)
    rt, _reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, _provider(), PIN, slot, handle)
        await _written_write(proc, "model")
        drain_done.set()
        handled, _waited_ms = await finished(
            kas_start_pin.finish_early_pin(slot), "the start, at its deadline"
        )
        await finished(asyncio.wait({slot.task}), "the pin, out of time")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert handled is True
    assert handle.served_model != PIN
    assert rt._pending_requests == {}
    assert _effort_writes(proc) == []
    assert caplog.text.count("Failed to set model") == 1


@pytest.mark.asyncio
async def test_an_error_answer_after_the_start_went_on_is_a_failed_pin(monkeypatch, caplog) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, reader, proc, handle = _rig()
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, _provider(), PIN, slot, handle)
        pin = await _released_start(proc, slot, drain_done)
        _answer(reader, pin, error={"code": -32603, "message": "boom"})
        await finished(asyncio.wait({slot.task}), "the pin, refused late")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert handle.served_model != PIN
    assert _effort_writes(proc) == []
    assert caplog.text.count("Failed to set model") == 1


@pytest.mark.asyncio
async def test_a_session_that_ends_stops_waiting_for_its_pin(monkeypatch, caplog) -> None:
    kas_start_pin = _pin_module()
    monkeypatch.setattr(model_selection, "_CONFIG_OPTION_REPLY_TIMEOUT", 0.0)
    rt, _reader, proc, handle = _rig()
    rt.terminate_session = AsyncMock()  # type: ignore[method-assign]
    handle.memory_mode = "persistent"
    handle.keep_transcript = True
    reader_task = await _start_reader(rt)
    slot = kas_start_pin.EarlyPinSlot()
    drain_done = asyncio.Event()
    try:
        _as_on_mode_set(drain_done, kas_start_pin.start_pin_early, _provider(), PIN, slot, handle)
        await _released_start(proc, slot, drain_done)
        assert handle.start_pin_task is slot.task
        await finished(handle.destroy(), "the session's teardown")
        await finished(asyncio.wait({slot.task}), "the pin, cancelled with its session")
    finally:
        await _cancel_pin(slot)
        await _stop_reader(reader_task)
    assert slot.task.cancelled()
    assert rt._pending_requests == {}
    assert _effort_writes(proc) == []
    assert "Failed to set model" not in caplog.text
