"""A reconnect at scale must show each sub-agent card's streamed text exactly once.

Drives the real wiring, coalescer, ``DashboardState.subscribe_subagents`` and ``api_ws``
replay; the socket records every frame in delivery order, applied as the client reducers do.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import WSMsgType

import kiro_crew.dashboard.handlers  # noqa: F401  (import cycle: see test_subagent_snapshot_idle_secs)
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import ws as dashboard_ws
from kiro_crew.dashboard.state_parts import slots_push
from kiro_crew.slack import gateway as gw
from kiro_crew.subagent_parts.run_record import SubagentInfo
from kiro_crew.subagent_scale import _CHUNK_BUF_CAP, SubagentEventCoalescer

# The replay batches above this many frames; the coalescer holds above the same count.
THRESHOLD = dashboard_ws.SUBAGENT_REPLAY_BATCH_THRESHOLD

PARENT = "dashboard:chat-1"


class _Socket(dict):
    """A dashboard socket that yields ONE ``subscribe_subagents`` message."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = True
        self.sent: list[dict] = []
        self._yielded = False
        self.on_first_send = None  # an async hook run once, after the first frame

    __hash__ = object.__hash__

    async def prepare(self, request) -> None:
        return None

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)
        hook, self.on_first_send = self.on_first_send, None
        if hook is not None:
            await hook()

    async def send_str(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._yielded:
            raise StopAsyncIteration
        self._yielded = True
        return SimpleNamespace(type=WSMsgType.TEXT, data='{"type": "subscribe_subagents"}')


def _dashboard_state(sock: _Socket, runs: list[SubagentInfo]) -> MagicMock:
    state = MagicMock()
    state.owner_id = "U_OWNER"
    state.serialize_slots.side_effect = lambda **_kw: []
    state._yolo = False
    state._folders = []
    state._slots = {}
    state.folders_generation.return_value = 1
    state.tags_generation.return_value = 1
    state.native_subagent_snapshots.return_value = []
    state._owner_ws_clients = {sock}
    state._ws_client_allowed = lambda *_a, **_k: True
    state.subagents = SimpleNamespace(running=runs, all_agents=runs)
    return state


def _request(state):
    class Request(dict):
        def __init__(self) -> None:
            super().__init__({"app": "", "user": "U_OWNER"})
            self["is_dashboard_user"] = True
            self.app = {"state": state}

    return Request()


def _wire_orchestrator(state, n_running: int):
    """The real ``_init_subagents`` with the manager class swapped for a double."""
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch.dashboard_state = state
    orch.sessions = MagicMock()
    orch.ctx_builder = MagicMock()
    with patch.object(gw, "SubagentManager") as manager_cls:
        orch._init_subagents()
    on_event = manager_cls.call_args.kwargs["on_event"]
    orch.subagent_mgr.running_count = n_running
    return orch, on_event


def _drive(n_runs: int, *, chunks=10, held=3, size=10, ownerless=0, after=0, **on):
    """Stream *chunks* chunks per run, ticking before the last *held*; reconnect;
    stream *after* more; tick. *blank* appends a Stop-hook continuation's blank line
    to ``streaming_text`` only (as ``run_turn`` does) before the reconnect; *mid*
    streams and ticks right after the replay's first frame. Returns owned cards."""
    runs = [
        SubagentInfo(id=f"sa-{i}", task="t", parent_session_key="" if i < ownerless else PARENT)
        for i in range(n_runs)
    ]
    sock = _Socket()
    state = _dashboard_state(sock, runs)
    enrolled: list[object] = []

    def _subscribe(ws):
        slots_push.subscribe_subagents(state, ws)  # the real enrolment, its flush first
        enrolled.append(ws)

    state.subscribe_subagents.side_effect = _subscribe
    state.broadcast_ws_subagent_subscribers.side_effect = lambda t, d: (
        sock.sent.append({"type": t, "data": d}) if enrolled else None
    )

    async def scene():
        orch, on_event = _wire_orchestrator(state, n_running=n_runs)
        coalescer = orch._subagent_coalescer()
        assert coalescer._threshold == THRESHOLD
        coalescer._tick_secs = 3600.0  # only the explicit flushes below send a tick

        async def stream(k: int, tick: bool = False):
            for info in runs:
                text = f"{info.id}:{k:02d}|".ljust(size, ".")[:size]
                info.streaming_text += text  # as run_turn's _send_text does first
                await on_event("subagent_chunk", info, {"text": text})
                if on.get("think"):  # reasoning rides beside it; a snapshot carries none
                    await on_event("subagent_thinking", info, {"text": f"~{k}"})
            if tick:
                coalescer._flush_if_pending()

        try:
            for k in range(chunks):
                if k == chunks - held:
                    coalescer._flush_if_pending()  # one tick: what open cards got
                await stream(k)
            for info in runs if on.get("blank") else ():
                info.streaming_text += "\n\n"
            sock.on_first_send = (
                (lambda: stream(chunks + after, tick=True)) if on.get("mid") else None
            )
            with (
                patch.object(dashboard_ws, "_check_ws_origin", lambda request: None),
                patch.object(dashboard_ws, "LagTolerantWebSocketResponse", lambda **kw: sock),
                patch(
                    "kiro_crew.dashboard.handlers.source_providers.schedule_check_refresh",
                    MagicMock(),
                ),
                patch(
                    "kiro_crew.dashboard.handlers.source_providers.schedule_visibility_refresh",
                    MagicMock(),
                ),
            ):
                await dashboard_ws.api_ws(_request(state))  # type: ignore[arg-type]
            for k in range(chunks, chunks + after):
                await stream(k)
            coalescer._flush_if_pending()  # the next tick
        finally:
            coalescer.close()

    asyncio.run(scene())

    # Apply the frames the reconnected client got, in order, as its reducers do.
    cards: dict[str, str] = {}
    thoughts: dict[str, str] = {}
    for frame in sock.sent:
        if frame.get("type") == "subagent_batch_chunks":
            for c in frame["data"]["chunks"]:
                if c["id"] in cards:
                    cards[c["id"]] += c["text"]  # appends
                    thoughts[c["id"]] = thoughts.get(c["id"], "") + c.get("thinking", "")
            continue
        items = (
            frame["data"]["items"] if frame.get("type") == "subagent_snapshot_batch" else [frame]
        )
        for item in items:
            if item.get("type") == "subagent_snapshot":
                cards[item["data"]["id"]] = item["data"]["streaming"]  # replaces
    assert set(cards) == {r.id for r in runs[ownerless:]}, "every owned card must be replayed"
    return cards, runs[ownerless:], thoughts


@pytest.mark.parametrize("n_runs", [THRESHOLD + 1, 20])
def test_reconnect_card_text_equals_streamed_text(n_runs):
    cards, runs, _ = _drive(n_runs)
    assert all(cards[r.id] == r.streaming_text for r in runs), f"{n_runs} runs"


def test_below_threshold_reconnect_is_unchanged():
    cards, runs, _ = _drive(THRESHOLD)
    assert all(cards[r.id] == r.streaming_text for r in runs)


def test_a_held_buffer_cut_at_its_cap_after_the_reconnect_loses_nothing():
    """15,000 held at the reconnect, 5,000 more before the tick: both would pass the cap."""
    cards, runs, _ = _drive(THRESHOLD + 1, chunks=4, held=3, size=5_000, after=1)
    assert 3 * 5_000 < _CHUNK_BUF_CAP < 4 * 5_000
    assert all(cards[r.id] == r.streaming_text for r in runs)


def test_a_stop_hook_blank_line_before_the_reconnect_repeats_nothing():
    cards, runs, _ = _drive(THRESHOLD + 1, blank=True)
    assert all(r.streaming_text.endswith("\n\n") for r in runs)
    assert all(cards[r.id] == r.streaming_text for r in runs)


@pytest.mark.parametrize("mid", [False, True])
def test_a_replay_too_short_to_batch_by_count_shows_each_tick_once(mid):
    """With an ownerless run, too few frames to batch by count still go as one frame."""
    cards, runs, _ = _drive(THRESHOLD + 1, ownerless=1, mid=mid)
    assert all(cards[r.id] == r.streaming_text for r in runs)


def test_held_reasoning_still_reaches_the_reconnecting_socket_once():
    """The flush sends held text only: the tick brings the held reasoning, as on main."""
    cards, runs, thoughts = _drive(THRESHOLD + 1, think=True)
    assert all(cards[r.id] == r.streaming_text for r in runs)
    assert all(thoughts.get(r.id) == "".join(f"~{k}" for k in range(10 - 3, 10)) for r in runs)


def test_the_reconnect_flush_sends_held_updates_before_held_text():
    """As a tick does: a resumed run's chunk clears the ``retrying`` its update set."""
    sent: list[str] = []

    async def scene():
        c = SubagentEventCoalescer(*[lambda t, d: sent.append(t)] * 2, lambda: THRESHOLD + 1)
        c.handle("subagent_retrying", {"id": "a", "slot": "s", "attempt": 2})
        c.handle("subagent_chunk", {"id": "a", "slot": "s", "text": "resumed"})
        c.flush()
        c.close()

    asyncio.run(scene())
    assert sent == ["subagent_batch_update", "subagent_batch_chunks"]
