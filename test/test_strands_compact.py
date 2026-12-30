"""``/compact`` on the Strands harness: served by Crew's gate module, not by the CLI.

The Strands CLI's project-mode ACP parses no slash command: left to the CLI,
``/compact`` reaches the model as text. The gate module is the project the CLI
runs; its stream wrapper serves the command for the agent the CLI serves, and that
is what puts Strands in ``ACP_BACKENDS_COMPACT``. Four things are pinned here:

* the gate module's own behaviour, against stand-in ``strands`` modules (the SDK is
  not a Kiro Crew dependency): what is a command and what is text, what a compaction
  changes, and that a failed or cancelled one changes nothing;
* the two memberships and every answer the rest of Crew reads off them;
* what an automatic ``/compact`` that does not help is answered with. One that
  fails, and one that works but frees too little at a critical reading: on Strands
  the session is kept and the cooldown retried, where every other member Crew
  compacts is restarted or reset;
* the drive the membership rests on, ``test/fixtures/acp_frames/strands/compact-live.jsonl``
  and its reload in a second process, taken on the real CLI with a scripted model by
  ``scripts/capture_strands_frames.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_strands_gate_module as gate_tests

from kiro_crew.acp.prompt_blocks import command_drops_pictures
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp_backends import (
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_COMPACT,
    ACP_BACKENDS_CONTEXT_RECYCLE,
    ACP_BACKENDS_HARNESS_MANAGED_COMPACTION,
    ACP_BACKENDS_INLINE_COMPACTION,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_LOCAL_HARNESS_COMMANDS,
)
from kiro_crew.agent_sdk import backend_cards as cards_mod
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION
from kiro_crew.agent_sdk.capabilities import UNKNOWN_BACKEND_CAPABILITIES, capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.messaging import commands as messaging_commands
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until

gated = gate_tests.gated
FIXTURES = Path(__file__).parent / "fixtures" / "acp_frames" / "strands"

# ── the gate module ──────────────────────────────────────────────────────────


class _Metrics:
    projected_context_size = None
    latest_context_size = 1000


class _Model:
    """Counts a token per message, so the size after a compaction can be read."""

    async def count_tokens(self, messages: list, **_kwargs: Any) -> int:
        return 100 * len(messages)


class _Sessions:
    """Stands in for ``SnapshotSessionManager``: records what was saved."""

    def __init__(self) -> None:
        self.saved: list[list] = []
        self.fail = False

    async def save_snapshot(self, agent: Any, *, is_latest: bool) -> None:
        assert is_latest is True
        if self.fail:
            raise OSError("disk full")
        self.saved.append(list(agent.messages))


def _summarizer(monkeypatch: pytest.MonkeyPatch, *, outcome: str = "ok") -> dict[str, Any]:
    """Install the SDK names ``_compact`` imports; return what the summarizer saw.

    The stand-in keeps the two rules of the real ``reduce_context`` the gate relies
    on: it replaces ``messages`` in place on what it is handed, and with no error to
    recover from it returns without raising when the summary fails.
    """
    seen: dict[str, Any] = {"calls": 0, "release": threading.Event(), "done": threading.Event()}

    class SummarizingConversationManager:
        def __init__(self, **options: Any) -> None:
            seen["options"] = options

        def reduce_context(self, agent: Any) -> None:
            seen["calls"] += 1
            seen["handed_the_agent_itself"] = isinstance(agent, gate_tests_agent())
            if outcome == "slow":
                # Parked until the test has cancelled the turn; the answer is kept so
                # an expiry reads as an expiry.
                seen["released"] = seen["release"].wait(5)
            if outcome != "fail":
                keep = seen["options"]["preserve_recent_messages"]
                agent.messages[:] = [{"role": "user", "content": [{"text": "SUMMARY"}]}] + (
                    agent.messages[-keep:]
                )
            seen["done"].set()

    @dataclasses.dataclass
    class AgentResult:
        stop_reason: str
        message: dict
        metrics: Any
        state: dict

        @property
        def context_size(self) -> int | None:
            return 999_999

        @property
        def projected_context_size(self) -> int | None:
            return 999_999

    for name, attrs in (
        (
            "strands.agent.conversation_manager.summarizing_conversation_manager",
            {
                "SummarizingConversationManager": SummarizingConversationManager,
                "DEFAULT_SUMMARIZATION_PROMPT": "SUMMARIZE.",
            },
        ),
        ("strands.agent.conversation_manager", {}),
        ("strands.agent.agent_result", {"AgentResult": AgentResult}),
        ("strands.agent", {}),
    ):
        module = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        monkeypatch.setitem(sys.modules, name, module)
    return seen


_AGENT_CLASS: list[type] = []


def gate_tests_agent() -> type:
    return _AGENT_CLASS[0]


def _served(gated: type, turns: int = 3) -> Any:
    """The agent the CLI serves, *turns* exchanges into a conversation."""
    _AGENT_CLASS[:] = [gated]
    agent = gated()
    agent.messages = []
    for n in range(1, turns + 1):
        agent.messages.append({"role": "user", "content": [{"text": f"question {n}"}]})
        agent.messages.append({"role": "assistant", "content": [{"text": f"answer {n}"}]})
    agent.model = _Model()
    agent.tool_registry = types.SimpleNamespace(get_all_tool_specs=lambda: [])
    agent.system_prompt = "system"
    agent.system_prompt_content = None
    agent.event_loop_metrics = _Metrics()
    agent._session_manager = _Sessions()
    agent._kirocrew_served = True
    return agent


def _turn(agent: Any, prompt: Any) -> list[dict]:
    async def drive() -> list[dict]:
        return [event async for event in agent.stream_async(prompt)]

    return asyncio.run(drive())


@pytest.mark.parametrize(
    ("prompt", "context"),
    [
        ("/compact", ""),
        ("  /compact\n", ""),
        ([{"text": "/compact"}], ""),
        ("/compact keep the plan", "keep the plan"),
        (
            [{"text": "/compact Preserve this session context in the summary:\nthe plan"}],
            "Preserve this session context in the summary:\nthe plan",
        ),
    ],
)
def test_the_command_is_read_off_a_text_prompt(gated, prompt, context) -> None:
    assert gated.gate._compact_request(_served(gated), prompt) == context


@pytest.mark.parametrize(
    "prompt",
    [
        "/compacted",
        "/compactor now",
        "say /compact please",
        "/help",
        "",
        None,
        [],
        [{"text": "/compact"}, {"image": {"format": "png"}}],
        [{"interruptResponse": {"interruptId": "x", "response": True}}],
        [{"text": 7}],
    ],
)
def test_anything_else_is_not_the_command(gated, prompt) -> None:
    assert gated.gate._compact_request(_served(gated), prompt) is None


def test_a_prompt_that_is_not_the_command_reaches_the_model_unchanged(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch)
    agent = _served(gated)
    before = list(agent.messages)
    for prompt in ("/compacted", "say /compact please", [{"text": "hello"}]):
        _turn(agent, prompt)
    assert agent.prompts == ["/compacted", "say /compact please", [{"text": "hello"}]]
    assert seen["calls"] == 0 and agent.messages == before and agent._session_manager.saved == []


def test_only_the_agent_the_cli_serves_takes_the_command(gated, monkeypatch) -> None:
    """A helper agent the model hands ``/compact`` reads it as text, as before."""
    seen = _summarizer(monkeypatch)
    helper = _served(gated)
    helper._kirocrew_served = False
    _turn(helper, "/compact")
    assert helper.prompts == ["/compact"] and seen["calls"] == 0


def test_the_agent_create_agent_returns_is_the_served_one(gated, monkeypatch) -> None:
    monkeypatch.setattr(gated.gate, "_write_marker", lambda: None)
    agent = gated()
    assert getattr(agent, "_kirocrew_served", False) is False
    assert gated.gate._gated_and_marked(agent)._kirocrew_served is True


def test_compact_replaces_the_older_history_saves_and_ends_the_turn(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    kept = agent.messages[-2:]

    events = _turn(agent, [{"text": "/compact"}])

    # The model was never sent the prompt: only the summarizer ran.
    assert agent.prompts == [] and seen["calls"] == 1
    # It worked on a list of its own, never on the agent's.
    assert seen["handed_the_agent_itself"] is False
    assert seen["options"] == {
        "summary_ratio": 0.8,
        "preserve_recent_messages": 2,
        "summarization_system_prompt": None,
    }
    assert agent.messages == [{"role": "user", "content": [{"text": "SUMMARY"}]}, *kept]
    assert agent._session_manager.saved == [agent.messages]
    text = "Conversation compacted: 6 messages are now 3."
    assert events[0] == {"data": text}
    result = events[1]["result"]
    assert result.stop_reason == "end_turn"
    assert result.message == {"role": "assistant", "content": [{"text": text}]}
    # The size after the compaction, by the worker's own rule: the last reported
    # size (1000) less the estimated cut (600 -> 300), not the last model call's.
    assert result.context_size == result.projected_context_size == 700


def test_the_text_after_the_command_reaches_the_summarizer(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch)
    _turn(_served(gated), "/compact Preserve this session context in the summary:\nthe plan")
    assert seen["options"]["summarization_system_prompt"] == (
        "SUMMARIZE.\n\nPreserve this session context in the summary:\nthe plan"
    )


@pytest.mark.parametrize("turns", [0, 1])
def test_a_conversation_too_short_to_compact_says_so_and_calls_nothing(
    gated, monkeypatch, turns
) -> None:
    seen = _summarizer(monkeypatch)
    agent = _served(gated, turns=turns)
    before = list(agent.messages)

    events = _turn(agent, "/compact")

    assert events[0] == {"data": "Nothing to compact yet."}
    assert events[1]["result"].stop_reason == "end_turn"
    assert events[1]["result"].context_size is None
    assert seen["calls"] == 0 and agent.prompts == []
    assert agent.messages == before and agent._session_manager.saved == []


def test_a_summary_that_fails_leaves_the_history_and_saves_nothing(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch, outcome="fail")
    agent = _served(gated)
    before = list(agent.messages)

    with pytest.raises(RuntimeError, match="could not compact this conversation"):
        _turn(agent, "/compact")

    assert seen["calls"] == 1
    assert [id(m) for m in agent.messages] == [id(m) for m in before]
    assert agent._session_manager.saved == []


def test_a_save_that_fails_puts_the_history_back(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated)
    agent._session_manager.fail = True
    before = list(agent.messages)

    with pytest.raises(OSError, match="disk full"):
        _turn(agent, "/compact")

    assert [id(m) for m in agent.messages] == [id(m) for m in before]


def test_a_cancel_during_the_summary_leaves_the_history_even_when_it_finishes(
    gated, monkeypatch
) -> None:
    """The summarizer runs in a thread a cancel cannot stop. It finishes on its own
    list, so the history the cancelled turn left is the one before the command."""
    seen = _summarizer(monkeypatch, outcome="slow")
    agent = _served(gated)
    before = list(agent.messages)

    async def drive() -> None:
        async def turn() -> None:
            async for _event in agent.stream_async("/compact"):
                pass

        task = asyncio.create_task(turn())
        await async_wait_until(lambda: seen["calls"] > 0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        seen["release"].set()

    # ``asyncio.run`` joins the loop's worker threads before it returns, so the
    # summarizer has finished on its own list by the time the history is read.
    asyncio.run(drive())

    assert seen["released"] is True and seen["done"].is_set()
    assert [id(m) for m in agent.messages] == [id(m) for m in before]
    assert agent._session_manager.saved == []


# ── the memberships, and what the rest of Crew reads off them ────────────────


def test_strands_serves_a_manual_compact_inside_the_prompt_turn() -> None:
    """The capture is ``test/fixtures/acp_frames/strands/compact-live.jsonl``."""
    assert ACP_BACKEND_STRANDS in ACP_BACKENDS_COMPACT
    assert ACP_BACKEND_STRANDS in ACP_BACKENDS_INLINE_COMPACTION
    assert capabilities_for(ACP_BACKEND_STRANDS).compacts_inline is True
    # Crew compacts it; it is neither left to itself nor recycled.
    assert ACP_BACKEND_STRANDS not in ACP_BACKENDS_HARNESS_MANAGED_COMPACTION
    assert ACP_BACKEND_STRANDS not in ACP_BACKENDS_CONTEXT_RECYCLE


def test_every_surface_that_asks_may_send_strands_a_compact() -> None:
    """The one answer the dashboard gate, every channel's compact command and
    context notice, the Task Runner, the CLI chat and the auto-compaction gate read."""
    provider = AcpProvider(acp_backend=ACP_BACKEND_STRANDS)
    assert provider.manual_compact_unsupported_backend is None
    assert messaging_commands.compact_unsupported_backend(provider) is None
    assert messaging_commands.recycle_backend(provider) is None
    # Bounded by Crew, so the gate's "nothing bounds its context" warning is not owed.
    assert provider.compaction_self_managed is True
    assert provider.compaction_unmanaged_backend is None
    assert provider.harness_managed_compaction_backend is None


def test_the_other_harness_commands_are_still_answered_by_the_dashboard() -> None:
    """Joining the compact set moves ``/compact`` alone: the CLI still parses no
    slash, so ``/help`` and the rest never reach it."""
    assert ACP_BACKEND_STRANDS in ACP_BACKENDS_LOCAL_HARNESS_COMMANDS


def test_the_card_counts_compact_for_strands() -> None:
    card = cards_mod.card_for(ACP_BACKEND_STRANDS)
    lines = {line.id: line.available for line in card.capabilities}
    assert lines[cards_mod.LINE_MANUAL_COMPACT] is True
    assert sum(lines.values()) == 5


def test_a_compact_prompt_forgets_sent_pictures_as_on_every_inline_member() -> None:
    inline = capabilities_for(ACP_BACKEND_STRANDS).compacts_inline
    assert command_drops_pictures("compact", compacts_inline=inline) is True


# ── a failed automatic /compact ──────────────────────────────────────────────

_AUTO_KEY = "dashboard:strands-compact-failure"


def _failing_compact_factory(backend: str) -> Any:
    """A provider for *backend*, over the threshold, whose ``/compact`` turn fails.

    ``capabilities`` is the real record for the backend: it is what the coordinator
    reads to choose between the restart and the cooldown.
    """

    def factory(session_key: Any = None, **kwargs: Any) -> Any:
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.has_active_turn = lambda: False
        provider.capabilities = capabilities_for(backend)
        provider.manual_compact_unsupported_backend = None
        provider.harness_managed_compaction_backend = None
        provider.compaction_unmanaged_backend = None
        provider.context_usage_pct = lambda: 92.0
        provider.context_usage_unknown = lambda: False

        async def stream(_command: str) -> Any:
            raise AcpError("the model returned no usable summary")
            yield  # pragma: no cover - an async generator that fails before its first event

        provider.stream_command = MagicMock(side_effect=stream)
        return provider

    return factory


@contextlib.asynccontextmanager
async def _manager(factory: Any) -> Any:
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    mgr = SessionManager(cfg, provider_factory=factory)
    try:
        yield mgr
    finally:
        pending = [task for task in mgr._background_tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await mgr.close_all()


def test_strands_is_the_one_backend_an_unhelpful_compact_never_costs_its_session() -> None:
    assert ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION == frozenset({ACP_BACKEND_STRANDS})
    # Only a backend Crew compacts has a failed compaction to answer, and this is
    # not the harness-managed claim, which has an arm of its own.
    assert ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION <= ACP_BACKENDS_COMPACT
    assert (
        not ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION & ACP_BACKENDS_HARNESS_MANAGED_COMPACTION
    )
    for backend in sorted(ACP_BACKENDS_KNOWN):
        keeps = capabilities_for(backend).keeps_session_on_unhelpful_compaction
        assert keeps is (backend == ACP_BACKEND_STRANDS), backend
    # A backend this build does not know takes the restart everyone else takes.
    assert UNKNOWN_BACKEND_CAPABILITIES.keeps_session_on_unhelpful_compaction is False


@pytest.mark.asyncio
async def test_a_failed_automatic_compact_keeps_the_strands_session_and_retries() -> None:
    """The session, its process and its history stay; the failure is told once and
    tried again after the cooldown, not on every turn inside it."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    async with _manager(_failing_compact_factory(ACP_BACKEND_STRANDS)) as mgr:
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)
        sid = mgr._session_map.mapped_sid(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "failed"

        provider.stream_command.assert_called_once_with("/compact")
        provider.shutdown.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert mgr._session_map.mapped_sid(_AUTO_KEY) == sid
        assert [n["success"] for n in notices] == [False]

        # Inside the cooldown: nothing is sent and nothing more is said.
        assert await mgr.compact_if_needed(_AUTO_KEY) == "cooldown"
        assert provider.stream_command.call_count == 1 and len(notices) == 1

        # The clock moves past the cooldown: the same session is asked again.
        cooldowns = mgr._compaction_state.cooldown_until
        assert list(cooldowns) == [mgr._fold_key(_AUTO_KEY)]
        cooldowns[mgr._fold_key(_AUTO_KEY)] = time.monotonic() - 1
        assert await mgr.compact_if_needed(_AUTO_KEY) == "failed"
        assert provider.stream_command.call_count == 2
        assert mgr.get_provider(_AUTO_KEY) is provider
        provider.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_automatic_compact_still_restarts_every_other_member() -> None:
    """The arm is Strands's alone: opencode, an inline member like it, takes the
    restart it took before."""
    async with _manager(_failing_compact_factory(ACP_BACKEND_OPENCODE)) as mgr:
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "recycled"

        provider.stream_command.assert_called_once_with("/compact")
        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider


def _weak_compact_factory(backend: str) -> Any:
    """A provider for *backend* at 99% whose ``/compact`` works and frees half a point."""

    def factory(session_key: Any = None, **kwargs: Any) -> Any:
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.has_active_turn = lambda: False
        provider.capabilities = capabilities_for(backend)
        provider.manual_compact_unsupported_backend = None
        provider.harness_managed_compaction_backend = None
        provider.compaction_unmanaged_backend = None
        reading = {"pct": 99.0}
        provider.context_usage_pct = lambda: reading["pct"]
        provider.context_usage_unknown = lambda: False

        async def stream(_command: str) -> Any:
            reading["pct"] = 98.5
            return
            yield  # pragma: no cover - an async generator with no event to send

        provider.stream_command = MagicMock(side_effect=stream)
        provider.wait_for_compaction = AsyncMock(return_value={"type": "completed"})
        return provider

    return factory


@pytest.mark.asyncio
async def test_a_compact_that_frees_too_little_keeps_the_strands_session() -> None:
    """At 95% or more a compaction that frees under 5 points ends in a reset for
    every other backend. On Strands the conversation stays and the cooldown runs."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    async with _manager(_weak_compact_factory(ACP_BACKEND_STRANDS)) as mgr:
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)
        sid = mgr._session_map.mapped_sid(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "ok"

        provider.stream_command.assert_called_once_with("/compact")
        provider.shutdown.assert_not_awaited()
        # It ended inside the budget: Crew cancels nothing.
        provider.cancel.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert mgr._session_map.mapped_sid(_AUTO_KEY) == sid
        # Told once, as a compaction and never as a reset.
        assert [(n["success"], n["outcome"]) for n in notices] == [(True, "compacted")]

        # Still critical, and inside the cooldown: no second summary call, no notice.
        assert await mgr.compact_if_needed(_AUTO_KEY) == "cooldown"
        assert provider.stream_command.call_count == 1 and len(notices) == 1

        # After the cooldown the same session is asked again.
        mgr._compaction_state.cooldown_until[mgr._fold_key(_AUTO_KEY)] = time.monotonic() - 1
        assert await mgr.compact_if_needed(_AUTO_KEY) in ("ok", "cooldown")
        assert provider.stream_command.call_count == 2
        assert mgr.get_provider(_AUTO_KEY) is provider
        provider.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_compact_that_frees_too_little_still_resets_every_other_member() -> None:
    """The arm is Strands's alone: opencode keeps the reset it had."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    async with _manager(_weak_compact_factory(ACP_BACKEND_OPENCODE)) as mgr:
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "reset"

        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider
        assert [(n["success"], n["outcome"]) for n in notices] == [(True, "reset")]


def _slow_compact_factory(backend: str, *, cancel_answers: str, turn_ends_with: str) -> Any:
    """A provider for *backend*, over the threshold, whose ``/compact`` turn outlives
    the budget. Its ``cancel`` answers *cancel_answers*; when that is ``acked`` the
    turn then ends with the stop reason *turn_ends_with*.

    ``provider.order`` records what happened to the turn, in order.
    """

    def factory(session_key: Any = None, **kwargs: Any) -> Any:
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.has_active_turn = lambda: False
        provider.capabilities = capabilities_for(backend)
        provider.manual_compact_unsupported_backend = None
        provider.harness_managed_compaction_backend = None
        provider.compaction_unmanaged_backend = None
        reading = {"pct": 92.0}
        provider.context_usage_pct = lambda: reading["pct"]
        provider.context_usage_unknown = lambda: False
        provider.order = []
        ended = asyncio.Event()

        async def stream(_command: str) -> Any:
            try:
                await ended.wait()
            except BaseException:
                provider.order.append("stream closed")
                raise
            if turn_ends_with == "end_turn":
                reading["pct"] = 30.0
            provider.order.append(f"turn ended: {turn_ends_with}")
            yield types.SimpleNamespace(kind="complete", text="", stop_reason=turn_ends_with)

        async def cancel(*, wait_ack_timeout: float = 0.0) -> str:
            provider.order.append(f"cancel: {cancel_answers}")
            if cancel_answers == "acked":
                ended.set()
            return cancel_answers

        provider.stream_command = MagicMock(side_effect=stream)
        provider.cancel = AsyncMock(side_effect=cancel)
        # Never the inline answer: the coordinator must not ask it for a turn it cancelled.
        provider.wait_for_compaction = AsyncMock(return_value={"type": "failed"})
        return provider

    return factory


def _tiny_compact_budget(mgr: Any) -> None:
    coordinator = mgr._compaction
    coordinator._deps = dataclasses.replace(
        coordinator._deps,
        compact_wait_timeout_secs=lambda: 0.05,
        compact_result_wait_margin_secs=0.01,
    )


@pytest.mark.asyncio
async def test_a_compact_that_outlives_the_budget_is_cancelled_first() -> None:
    """A kept session keeps its process, and a worker still inside the ``/compact``
    turn answers the next prompt with an error. So Crew ends that turn first, while
    its stream is still open: a cancel after the stream closed reaches nothing."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    factory = _slow_compact_factory(
        ACP_BACKEND_STRANDS, cancel_answers="acked", turn_ends_with="cancelled"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)
        sid = mgr._session_map.mapped_sid(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "failed"

        assert provider.order == ["cancel: acked", "turn ended: cancelled"]
        provider.cancel.assert_awaited_once()
        assert provider.cancel.await_args.kwargs["wait_ack_timeout"] > 0
        provider.wait_for_compaction.assert_not_awaited()
        provider.shutdown.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert mgr._session_map.mapped_sid(_AUTO_KEY) == sid
        assert [n["success"] for n in notices] == [False]
        # The failure's cooldown, as for a /compact that failed on its own.
        assert await mgr.compact_if_needed(_AUTO_KEY) == "cooldown"
        assert provider.stream_command.call_count == 1


@pytest.mark.asyncio
async def test_a_compact_that_ended_as_the_budget_ran_out_is_counted_as_it_ended() -> None:
    """The turn can end on its own between the budget and the cancel. Its stop
    reason is ``end_turn`` then: the history was replaced and saved, and Crew
    counts a compaction, not a failure."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    factory = _slow_compact_factory(
        ACP_BACKEND_STRANDS, cancel_answers="acked", turn_ends_with="end_turn"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "ok"

        assert provider.order == ["cancel: acked", "turn ended: end_turn"]
        provider.shutdown.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert [(n["success"], n["outcome"]) for n in notices] == [(True, "compacted")]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["timeout", "error"])
async def test_a_cancel_that_does_not_end_the_turn_recycles_the_session(
    answer: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The one case Strands does not keep its session: a process still inside the
    ``/compact`` turn answers nothing, so it takes the restart every member takes."""
    factory = _slow_compact_factory(
        ACP_BACKEND_STRANDS, cancel_answers=answer, turn_ends_with="cancelled"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        with caplog.at_level("WARNING"):
            assert await mgr.compact_if_needed(_AUTO_KEY) == "recycled"

        assert provider.order == [f"cancel: {answer}", "stream closed"]
        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider
        assert "recycling instead of keeping the session" in caplog.text


@pytest.mark.asyncio
async def test_no_other_member_is_cancelled_at_the_budget() -> None:
    """opencode's wait is the one it had: the stream is closed at the budget and the
    session restarts. Nothing is cancelled while the stream is open."""
    factory = _slow_compact_factory(
        ACP_BACKEND_OPENCODE, cancel_answers="acked", turn_ends_with="cancelled"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "recycled"

        assert provider.order[0] == "stream closed"
        assert "turn ended: cancelled" not in provider.order
        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider


# ── the drive ────────────────────────────────────────────────────────────────


def _frames(name: str) -> list[dict]:
    lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[1:] if line.strip()]


def _updates(frames: list[dict], kind: str) -> list[dict]:
    return [
        frame["params"]["update"]
        for frame in frames
        if frame.get("method") == "session/update"
        and frame["params"]["update"].get("sessionUpdate") == kind
    ]


def _turns(frames: list[dict]) -> list[list[dict]]:
    """The frames of each ``session/prompt``, split at its answer."""
    turns: list[list[dict]] = [[]]
    for frame in frames:
        turns[-1].append(frame)
        if "stopReason" in (frame.get("result") or {}):
            turns.append([])
    return [turn for turn in turns if turn]


def test_the_drive_shows_the_context_fall_inside_the_compact_turn() -> None:
    frames = _frames("compact-live.jsonl")
    turns = _turns(frames)
    # initialize and session/new ride ahead of the first turn's frames.
    assert len(turns) == 6
    used = [_updates(turn, "usage_update")[-1]["used"] for turn in turns]
    ordinary, compact, after = used[:4], used[4], used[5]
    assert ordinary == sorted(ordinary) and ordinary[0] < ordinary[-1]
    assert compact < ordinary[-1] and after < ordinary[-1]

    compact_turn = turns[4]
    said = "".join(u["content"]["text"] for u in _updates(compact_turn, "agent_message_chunk"))
    assert said == "Conversation compacted: 8 messages are now 3."
    # The turn's own end is the done signal: end_turn, and nothing after it that
    # a waiter could be waiting for.
    assert compact_turn[-1]["result"]["stopReason"] == "end_turn"
    assert all(turn[-1]["result"]["stopReason"] == "end_turn" for turn in turns)
    assert not [f for f in frames if "compaction" in json.dumps(f.get("method", ""))]
    assert not _updates(frames, "compaction_update")
    # No tool ran and nothing was asked: the command is not a tool call.
    assert not [f for f in frames if f.get("method") == "session/request_permission"]


def test_the_compaction_survives_a_load_in_a_second_process() -> None:
    frames = _frames("compact-reload-live.jsonl")
    replayed = [u["content"]["text"] for u in _updates(frames, "user_message_chunk")]
    assert replayed == ["summary of 6 earlier messages", "turn 4", "turn 5"]
    peak = max(u["used"] for u in _updates(_frames("compact-live.jsonl"), "usage_update"))
    assert _updates(frames, "usage_update")[-1]["used"] < peak
