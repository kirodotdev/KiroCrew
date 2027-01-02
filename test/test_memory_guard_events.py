"""The dashboard wiring of the host memory guard (rfc-host-memory-guard.md §4.4).

The notifier's trigger reaches ``session_memory_guard.request``; a stop posts one
notice in the chat that started the tree and, with a ledger summary, files the
guard report under the worker's ledger key; a key with no dashboard tab posts
nothing and still files the report, except a chat that lives on a channel, which gets
the notice in its channel conversation.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import session_memory_guard
from kiro_crew.dashboard import memory_guard_report
from kiro_crew.dashboard.memory_guard_events import wire_memory_guard


class Slot:
    def __init__(self, key: str) -> None:
        self.key = key
        self.rows: list[tuple[str, str, dict[str, Any]]] = []
        self.cuts: list[bool] = []

    def _steer_segment_cut(self, *, interrupted: bool) -> None:
        self.cuts.append(interrupted)

    def append(self, role: str, text: str, cls: str, *, meta: dict[str, Any]) -> None:
        self.rows.append((role, text, meta))


def _state(slots: dict[str, Slot]) -> SimpleNamespace:
    frames: list[tuple[str, dict[str, Any]]] = []
    return SimpleNamespace(
        sessions=SimpleNamespace(),
        resource_pressure_notifier=SimpleNamespace(memory_guard=None),
        get_slot=slots.get,
        broadcast_ws=lambda kind, data: frames.append((kind, data)),
        frames=frames,
    )


async def _drain() -> None:
    """Wait for every task the callback spawned: the deterministic barrier, not a sleep."""
    await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not asyncio.current_task()))


def _channel_state(slots: dict[str, Slot], posted: list[tuple[str, str, str]]) -> SimpleNamespace:
    """A state whose Slack session ``slack:111.1`` lives in thread ``111.1`` of ``C1``."""

    async def post_message(channel: str, text: str, thread_ts: str | None = None) -> str:
        posted.append((channel, text, thread_ts or ""))
        return "ts-posted"

    state = _state(slots)
    state.slack_client = SimpleNamespace(post_message=post_message)
    state.sessions.get_slack_link = lambda key: ("111.1", "C1")
    state.sessions.is_slack_paused = lambda key: False
    return state


@pytest.fixture
def permit_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard import chat_compaction_notice

    monkeypatch.setattr(
        chat_compaction_notice, "vet_and_audit", lambda *a, **k: SimpleNamespace(permitted=True)
    )
    _hold(monkeypatch, held=False)


def _hold(monkeypatch: pytest.MonkeyPatch, *, held: bool) -> None:
    async def hold_now(channel: str) -> bool:
        return held

    monkeypatch.setattr("kiro_crew.slack.wake_turns.hold_now", hold_now)


@pytest.fixture
def filed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def record(
        state: Any, worker_key: str, summary: str, *, expect_item: str | None = None
    ) -> str:
        calls.append((worker_key, summary))
        return "it_1"

    monkeypatch.setattr(memory_guard_report, "record_guard_report", record)
    return calls


def test_the_notifier_trigger_reaches_the_guard_request(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _state({})
    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(session_memory_guard, "request", lambda *args: seen.append(args))
    wire_memory_guard(state)
    state.resource_pressure_notifier.memory_guard("status", 12.0, "psi")
    assert seen == [(state.sessions, "status", 12.0, "psi")]


def test_the_guard_reads_the_notifiers_fall_watch() -> None:
    state = _state({})
    state.sessions._memory_guard = session_memory_guard.MemoryGuardState()

    def fall_continues(_last: bool = True) -> bool:
        return False

    state.resource_pressure_notifier.fall_continues = fall_continues
    wire_memory_guard(state)
    assert state.sessions._memory_guard.fall_continues is fall_continues


def test_a_stop_posts_one_notice_and_files_the_report(filed: list[tuple[str, str]]) -> None:
    slot = Slot("chat-2-worker")
    state = _state({"chat-2-worker": slot})
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("dashboard:chat-2-worker", "stopped it", "summary")
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert slot.rows == [
        ("assistant", "stopped it", {"kind": "compaction", "notice": "memory_guard"})
    ]
    assert slot.cuts == [False]
    assert state.frames == [("chat_segment", {"slot": "chat-2-worker"})]
    assert filed == [("chat-2-worker", "summary")]


def test_no_summary_files_no_report(filed: list[tuple[str, str]]) -> None:
    slot = Slot("chat-2-worker")
    state = _state({"chat-2-worker": slot})
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("dashboard:chat-2-worker", "could not stop", None)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert [text for _, text, _ in slot.rows] == ["could not stop"]
    assert filed == []


def test_a_key_with_no_tab_posts_nothing_and_still_files(filed: list[tuple[str, str]]) -> None:
    state = _state({})
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("chat-9-unsurfaced", "stopped it", "summary")
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert filed == [("chat-9-unsurfaced", "summary")]


def test_a_failing_append_is_logged_and_the_report_still_files(
    filed: list[tuple[str, str]], caplog: pytest.LogCaptureFixture
) -> None:
    class Broken(Slot):
        def append(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("transcript closed")

    state = _state({"chat-2-worker": Broken("chat-2-worker")})
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("dashboard:chat-2-worker", "stopped it", "summary")
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert "Failed to append memory-guard notice" in caplog.text
    assert filed == [("chat-2-worker", "summary")]


def test_a_channel_only_chat_gets_the_notice_in_its_channel(
    filed: list[tuple[str, str]], permit_channels: None
) -> None:
    posted: list[tuple[str, str, str]] = []
    state = _channel_state({}, posted)
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("slack:111.1", "stopped it", "summary")
        await _drain()

    asyncio.run(scenario())
    assert posted == [("C1", "stopped it", "111.1")]
    assert len(filed) == 1


@pytest.mark.parametrize("muted", ["thread disconnected", "channel held"])
def test_a_muted_slack_thread_gets_no_notice(
    filed: list[tuple[str, str]],
    permit_channels: None,
    monkeypatch: pytest.MonkeyPatch,
    muted: str,
) -> None:
    posted: list[tuple[str, str, str]] = []
    state = _channel_state({}, posted)
    if muted == "thread disconnected":
        state.sessions.is_slack_paused = lambda key: True
    else:
        _hold(monkeypatch, held=True)
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("slack:111.1", "stopped it", "summary")
        await _drain()

    asyncio.run(scenario())
    assert posted == []
    assert len(filed) == 1


def test_a_channel_chat_with_a_tab_gets_the_notice_in_the_tab_only(
    filed: list[tuple[str, str]], permit_channels: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_utils

    posted: list[tuple[str, str, str]] = []
    slot = Slot("tab-1")
    state = _channel_state({"tab-1": slot}, posted)
    monkeypatch.setattr(chat_utils, "dashboard_slot_key", lambda key: "tab-1")
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("slack:111.1", "stopped it", None)
        await _drain()

    asyncio.run(scenario())
    assert [text for _, text, _ in slot.rows] == ["stopped it"]
    assert posted == []


def test_a_failing_channel_post_is_logged_and_the_report_still_files(
    filed: list[tuple[str, str]], permit_channels: None, caplog: pytest.LogCaptureFixture
) -> None:
    state = _channel_state({}, [])

    async def broken(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("slack down")

    state.slack_client = SimpleNamespace(post_message=broken)
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("slack:111.1", "stopped it", "summary")
        await _drain()

    asyncio.run(scenario())
    assert len(filed) == 1


def test_the_notifier_kernel_oom_reaches_the_oom_request(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import session_memory_guard_oom

    state = _state({})
    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(session_memory_guard_oom, "request", lambda *args: seen.append(args))
    wire_memory_guard(state)
    state.resource_pressure_notifier.kernel_oom(["kill"], 1)
    assert seen == [(state.sessions, ["kill"], 1)]


def test_a_kernel_kill_report_is_fenced_to_its_item(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str | None]] = []

    async def record(
        state: Any, worker_key: str, summary: str, *, expect_item: str | None = None
    ) -> str:
        seen.append((worker_key, expect_item))
        return ""

    monkeypatch.setattr(memory_guard_report, "record_guard_report", record)
    state = _state({})
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.on_memory_guard_stop("dashboard:chat-2-worker", "killed", "s", "it_9")
        await _drain()

    asyncio.run(scenario())
    assert seen == [("chat-2-worker", "it_9")]


def test_the_binding_reader_names_the_bound_item(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import work_ledger

    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda key: ("chat-c", "it_3") if key == "chat-2-worker" else None,
    )
    state = _state({})
    wire_memory_guard(state)
    assert state.sessions.memory_guard_binding("dashboard:chat-2-worker") == "it_3"


def test_a_guard_stop_note_goes_to_that_sessions_own_engine() -> None:
    from kiro_crew.agent_sdk import background_tasks as bt

    steers: list[dict[str, Any]] = []

    async def kas_job_call(method: str, params: dict[str, Any], _timeout: float) -> Any:
        steers.append({"method": method, **params})
        return {"queued": True}

    def engine(acp_id: str) -> SimpleNamespace:
        return SimpleNamespace(kas_job_call=kas_job_call, client=SimpleNamespace(session_id=acp_id))

    # chat-r was reset during the pass: its engine now runs another ACP session.
    engines = {"chat-a": engine("acp-a"), "chat-r": engine("acp-r2")}
    state = _state({})
    state.sessions.get_provider = engines.get
    wire_memory_guard(state)

    async def scenario() -> None:
        state.sessions.memory_guard_tell_model("chat-a", "acp-a", "Crew stopped `cc1plus`.")
        state.sessions.memory_guard_tell_model("chat-gone", "acp-g", "Crew stopped `ld`.")
        state.sessions.memory_guard_tell_model("chat-r", "acp-r1", "Crew stopped `make`.")
        await _drain()

    asyncio.run(scenario())
    assert [s["method"] for s in steers] == [bt.METHOD_STEER]
    assert steers[0]["message"].startswith("[notification/warning] Crew stopped `cc1plus`.")
