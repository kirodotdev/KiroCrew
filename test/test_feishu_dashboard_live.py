"""A Feishu-started turn shows on its dashboard tab while it runs.

A conversation started in Feishu has a dashboard tab bound to the same session,
but the turn runs on the shared channel pipeline: the user's row and the reply
used to be written together after the turn, so the tab had nothing for the whole
turn. These pin the live view: the user's row lands at receipt, a tool step and
the streamed text reach the tab while the turn runs, the reply follows the step,
the user's row is never written twice, Feishu's own output is the same with or
without a tab, and a restricted session writes and shows nothing.
"""

from __future__ import annotations

from typing import Any

import pytest
from chat_test_helpers import _make_state
from test_feishu_dispatch import (
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _dispatcher,
    _inbound,
)

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)
from kiro_crew.dashboard import channel_slots
from kiro_crew.feishu.transport_dispatch import FeishuDispatcher
from kiro_crew.testing.wait import async_wait_until

TCID = "tooluse_feishu_1"


def _script() -> list[AcpEvent]:
    return [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Let me check. "),
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id=TCID,
            title="Running: ls -la src",
            tool_kind="execute",
            tool_purpose="List the source files",
            tool_input='{"command": "ls -la src"}',
            is_shell=True,
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id=TCID,
            tool_output="main.py",
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Two files."),
        AcpEvent(kind=EVENT_COMPLETE),
    ]


class _PausingProvider(FakeProvider):
    """Runs a probe right after the tool call, while the turn is still streaming."""

    def __init__(self, events: list[AcpEvent], probe: Any) -> None:
        super().__init__(events)
        self._probe = probe

    async def stream(self, message: str):
        for ev in self._events:
            yield ev
            if ev.kind == EVENT_TOOL_CALL:
                await self._probe()


class _FailingProvider(FakeProvider):
    async def stream(self, message: str):
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="partial")
        raise RuntimeError("backend fault")


@pytest.fixture
def harness(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    state = _make_state(tmp_path)
    state.sessions.channel_key_for_stem = lambda stem: ""
    frames: list[tuple[str, dict]] = []
    state.broadcast_ws = lambda kind, data: frames.append((kind, dict(data)))
    state._broadcast = lambda note: None
    state.push_slots_update = lambda *a, **k: None

    async def surface(dispatcher: Any) -> None:
        # The production surfacing, minus its config read.
        await channel_slots.reconcile_channel_slots(state, 0)

    monkeypatch.setattr(channel_slots, "surface_dispatcher_session", surface)

    class H:
        pass

    h = H()
    h.state = state
    h.frames = frames
    h.log = state.conversation_log
    h.client = FakeClient()
    return h


def _dispatch(
    h: Any, provider: Any, *, dashboard: bool = True, open_id: str = "ou_abc123"
) -> tuple[FeishuDispatcher, str]:
    d = _dispatcher(FakeSessions(provider), FakeCtx(), h.client, conv_log=h.log)
    d.dashboard_state = h.state if dashboard else None
    return d, d._session_key(d._route(_inbound("what files?", open_id=open_id)))


def _surface_tab(h: Any, session_key: str) -> Any:
    """The tab of an earlier exchange in this conversation, as the reconciler built it."""
    h.log.append(session_key, "user", "earlier ask")
    h.log.append(session_key, "assistant", "earlier answer")
    slot = channel_slots.surface_channel_session(
        h.state,
        {"key": channel_slots.channel_slot_name(session_key), "title": "chat", "modified": 0},
        {},
        h.log.read_messages(session_key),
        session_key=session_key,
    )
    assert slot is not None and slot.linked_session_key == session_key
    return slot


def _turn_rows(h: Any, session_key: str) -> list[tuple[str, str]]:
    return [(r["role"], r["content"]) for r in h.log.read_messages(session_key)[2:]]


@pytest.mark.asyncio
async def test_the_tab_shows_the_question_and_the_step_while_the_turn_runs(harness: Any) -> None:
    h = harness
    seen: dict[str, Any] = {}
    holder: dict[str, Any] = {}

    async def probe() -> None:
        key = holder["key"]
        await async_wait_until(
            lambda: any(r["role"] == "tool" for r in h.log.read_messages(key)), timeout=5
        )
        seen["rows"] = [(r["role"], r["content"]) for r in h.log.read_messages(key)[2:]]
        seen["frames"] = list(h.frames)

    d, key = _dispatch(h, _PausingProvider(_script(), probe))
    holder["key"] = key
    slot = _surface_tab(h, key)

    await d.handle_message(_inbound("what files?"))

    # Mid-turn: the question and the step are on the transcript, the reply is not.
    assert seen["rows"] == [("user", "what files?"), ("tool", "Tool: Running: ls -la src")]
    calls = [x for k, x in seen["frames"] if k == "tool_call"]
    assert [(c["slot"], c["tool_call_id"]) for c in calls] == [(slot.key, TCID)]
    chunks = [x for k, x in seen["frames"] if k == "chat_chunk"]
    assert chunks and "".join(c["content"] for c in chunks).startswith("Let me check")
    # A tool's result is only visible through the driver's event tap.
    results = [x for k, x in h.frames if k == "tool_result"]
    assert [(r["tool_call_id"], r["output"]) for r in results] == [(TCID, "main.py")]
    # At the end the reply follows the step, and the question is there once.
    assert _turn_rows(h, key) == [
        ("user", "what files?"),
        ("tool", "Tool: Running: ls -la src"),
        ("assistant", "Let me check. Two files."),
    ]


@pytest.mark.asyncio
async def test_feishu_sends_the_same_replies_with_or_without_a_tab(harness: Any) -> None:
    h = harness
    d, key = _dispatch(h, FakeProvider(_script()), dashboard=False)
    await d.handle_message(_inbound("what files?"))
    without = list(h.client.replies)
    assert [r["role"] for r in h.log.read_messages(key)] == ["user", "assistant"]

    h2_client = FakeClient()
    h.client = h2_client
    d, key2 = _dispatch(h, FakeProvider(_script()), open_id="ou_other")
    _surface_tab(h, key2)
    await d.handle_message(_inbound("what files?", open_id="ou_other"))

    assert h2_client.replies == without
    assert any(k == "tool_call" for k, _ in h.frames), "the live view never ran"


@pytest.mark.asyncio
async def test_no_tab_means_no_step_is_written(harness: Any) -> None:
    h = harness
    d, key = _dispatch(h, FakeProvider(_script()))

    await d.handle_message(_inbound("what files?"))

    assert [(r["role"], r["content"]) for r in h.log.read_messages(key)] == [
        ("user", "what files?"),
        ("assistant", "Let me check. Two files."),
    ]


@pytest.mark.asyncio
async def test_a_restricted_session_writes_and_shows_nothing(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = harness
    d, key = _dispatch(h, FakeProvider(_script()))
    _surface_tab(h, key)
    before = h.log.read_messages(key)

    async def restricted(self: Any, session_key: str) -> bool:
        return True

    monkeypatch.setattr(FeishuDispatcher, "_session_restricted", restricted)

    await d.handle_message(_inbound("what files?"))

    assert h.log.read_messages(key) == before
    assert not [k for k, _ in h.frames if k in ("tool_call", "chat_chunk")]
    assert h.client.replies, "Feishu still answers"


@pytest.mark.asyncio
async def test_a_failed_turn_keeps_one_question_row_and_no_reply(harness: Any) -> None:
    h = harness
    d, key = _dispatch(h, _FailingProvider([]))
    _surface_tab(h, key)

    await d.handle_message(_inbound("what files?"))

    assert _turn_rows(h, key) == [("user", "what files?")]


@pytest.mark.asyncio
async def test_a_failed_receipt_write_falls_back_to_the_post_turn_pair(
    harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = harness
    d, key = _dispatch(h, FakeProvider(_script()))
    real_append = h.log.append
    calls: list[str] = []

    def flaky(session_key: str, role: str, *a: Any, **k: Any) -> Any:
        calls.append(role)
        if len(calls) == 1:
            raise OSError("disk full")
        return real_append(session_key, role, *a, **k)

    monkeypatch.setattr(h.log, "append", flaky)

    await d.handle_message(_inbound("what files?"))

    assert [(r["role"], r["content"]) for r in h.log.read_messages(key)] == [
        ("user", "what files?"),
        ("assistant", "Let me check. Two files."),
    ]
    assert not [k for k, _ in h.frames if k == "tool_call"], "no live view without the question"


def test_the_live_view_exists_only_with_a_dashboard(harness: Any) -> None:
    from kiro_crew.messaging.dashboard_live import DashboardLiveRenderer

    h = harness
    d, key = _dispatch(h, FakeProvider(_script()))
    live = d._dashboard_live_view(key, "kirocrew", "ou_abc123")
    assert isinstance(live, DashboardLiveRenderer)
    d.dashboard_state = None
    assert d._dashboard_live_view(key, "kirocrew", "ou_abc123") is None
