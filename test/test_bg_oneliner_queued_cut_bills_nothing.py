"""A one-liner cut while it waits for the shared ``_bg`` conversation bills nothing.

On a backend outside ``_bg_runtime_backends()`` (claude, opencode, pi, goose,
deepseek) every one-liner gets a ``_ProviderBgSession`` over the ONE shared
``_bg`` provider, and its turns queue on that entry's ``Semaphore(1)``.
``run_bg_oneliner`` snapshots the provider's per-turn stats as soon as it holds
the handle, before it has the permit. When another queued one-liner's turn starts
after that snapshot, and this one is then cut (its ``timeout`` or a cancel) before
it ever got the permit, the teardown sees "new" stats and writes the OTHER
turn's spend as its own usage row and crew-log entry: that turn is billed twice.

The test counts usage rows per stats object; it waits on events, never a clock.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.llm_helpers import run_bg_oneliner
from kiro_crew.session_background import _ProviderBgSession
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_USAGE_TARGET = "kiro_crew.dashboard.handlers.usage.persist_token_record_async"
_BT = "kiro_crew.llm_helpers_parts.background_turns"


class _Stats:
    def __init__(self, credits: float, label: str) -> None:
        self.credits = credits
        self.label = label


class _SharedProvider:
    """The one ``_bg`` provider: each turn installs fresh stats once it is sent."""

    def __init__(self) -> None:
        self.last_prompt_stats = _Stats(0.0, "boot")
        self.started: dict[str, asyncio.Event] = {}
        self.finish: dict[str, asyncio.Event] = {}

    def gate(self, prompt: str) -> None:
        self.started[prompt] = asyncio.Event()
        self.finish[prompt] = asyncio.Event()

    async def stream(self, message: str, *, allow_image: bool = True):
        self.last_prompt_stats = _Stats(2.0, message)
        self.started[message].set()
        await self.finish[message].wait()
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=f"answer to {message}")
        yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def reject_tool(self, request_id):  # pragma: no cover - tool-free prompts
        return None


class _Sessions:
    """A non-runtime backend: every caller gets a handle over the same entry."""

    def __init__(self) -> None:
        self.provider = _SharedProvider()
        self.entry = SimpleNamespace(semaphore=asyncio.Semaphore(1), provider=self.provider)
        self.handed: list[asyncio.Event] = [asyncio.Event() for _ in range(3)]
        self._count = 0

    async def get_bg_session(self, start_priority=None):
        # Set before returning: the caller snapshots the stats in this same step.
        self.handed[self._count].set()
        self._count += 1
        return _ProviderBgSession(self.entry)

    async def recycle_background(self, **_kw) -> None:
        return None


@pytest.mark.asyncio
async def test_a_one_liner_cut_in_the_queue_does_not_bill_the_turn_ahead_of_it():
    sessions = _Sessions()
    provider = sessions.provider
    for prompt in ("first", "second", "third"):
        provider.gate(prompt)
    rows: list[tuple[str, str]] = []
    crew_log: list[tuple[str, str]] = []

    async def _persist(slot_key, model, usage, provider_label, **kw):
        rows.append((kw["surface"], provider.last_prompt_stats.label))

    def _record(owner, kind, usage, **kw):
        crew_log.append((owner, kind))

    with (
        patch(_USAGE_TARGET, side_effect=_persist),
        patch(f"{_BT}._background_crew_log_owner", side_effect=lambda s, k, kind: k),
        patch(f"{_BT}._record_background_crew_log", side_effect=_record),
    ):
        # "first" holds the permit; "second" and "third" queue behind it.
        first = asyncio.ensure_future(
            run_bg_oneliner(sessions, "first", sel_source="title", timeout=FALLBACK_TIMEOUT_SECS)
        )
        await await_until(provider.started["first"], what="first started its turn")
        second = asyncio.ensure_future(
            run_bg_oneliner(sessions, "second", sel_source="summary", timeout=FALLBACK_TIMEOUT_SECS)
        )
        await await_until(sessions.handed[1], what="handle 1 handed out")
        third = asyncio.ensure_future(
            run_bg_oneliner(
                sessions,
                "third",
                sel_source="auto_tag",
                timeout=FALLBACK_TIMEOUT_SECS,
                crew_log_kind="auto_tag",
                crew_log_session_key="chat-of-third",
            )
        )
        await await_until(sessions.handed[2], what="handle 2 handed out")
        # "third" took its snapshot while "first" ran. Now "second" starts its turn.
        provider.finish["first"].set()
        assert await await_until(first, what="first one-liner finished") == "answer to first"
        await await_until(provider.started["second"], what="second started its turn")
        # "third" is cut while still waiting for the permit (its caller's timeout).
        third.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(third, what="third one-liner finished")
        provider.finish["second"].set()
        assert await await_until(second, what="second one-liner finished") == "answer to second"

    billed_second = [surface for surface, label in rows if label == "second"]
    assert billed_second == [
        "bg:summary"
    ], f"the turn 'second' ran once but was billed {len(billed_second)} times: {rows}"
    assert (
        "chat-of-third",
        "auto_tag",
    ) not in crew_log, (
        f"a one-liner that never ran charged a crew-log entry to its chat: {crew_log}"
    )


@pytest.mark.asyncio
async def test_a_one_liner_whose_dispatch_fails_does_not_bill_the_turn_queued_ahead():
    """The same snapshot, met by a dispatch failure once the call holds the permit."""
    sessions = _Sessions()
    provider = sessions.provider
    for prompt in ("first", "second"):
        provider.gate(prompt)
    real_stream = provider.stream

    def _stream(message, *, allow_image=True):
        if message == "third":
            # Refused before the runner installs fresh stats (a dead process, a busy
            # prompt): the previous turn's stats are still the provider's.
            raise AcpError("backend boom", transient=False)
        return real_stream(message, allow_image=allow_image)

    provider.stream = _stream
    rows: list[tuple[str, str]] = []

    async def _persist(slot_key, model, usage, provider_label, **kw):
        rows.append((kw["surface"], provider.last_prompt_stats.label))

    with patch(_USAGE_TARGET, side_effect=_persist):
        first = asyncio.ensure_future(run_bg_oneliner(sessions, "first", sel_source="title"))
        await await_until(provider.started["first"], what="first started its turn")
        second = asyncio.ensure_future(run_bg_oneliner(sessions, "second", sel_source="summary"))
        await await_until(sessions.handed[1], what="handle 1 handed out")
        third = asyncio.ensure_future(run_bg_oneliner(sessions, "third", sel_source="auto_tag"))
        await await_until(sessions.handed[2], what="handle 2 handed out")
        provider.finish["first"].set()
        await await_until(provider.started["second"], what="second started its turn")
        provider.finish["second"].set()
        assert await await_until(first, what="first one-liner finished") == "answer to first"
        assert await await_until(second, what="second one-liner finished") == "answer to second"
        with pytest.raises(AcpError):
            await await_until(third, what="third one-liner finished")

    billed_second = [surface for surface, label in rows if label == "second"]
    assert billed_second == [
        "bg:summary"
    ], f"the turn 'second' ran once but was billed {len(billed_second)} times: {rows}"


@pytest.mark.asyncio
async def test_a_fallback_retry_cut_in_the_queue_does_not_bill_the_turn_ahead_of_it():
    """The retry after a rejected model queues again: cut there, it bills nothing.

    "third" holds the permit first, so the handle has a permit snapshot; its model is
    rejected, it releases, "second" takes the permit, and the retry is cut while it
    waits behind "second".
    """
    sessions = _Sessions()
    provider = sessions.provider
    for prompt in ("first", "second"):
        provider.gate(prompt)
    real_stream = provider.stream

    def _stream(message, *, allow_image=True):
        if message == "third":
            err = AcpError("model rejected", transient=False)
            err.rejected_model = "auto"
            err.advertised = ["served-model"]
            raise err
        return real_stream(message, allow_image=allow_image)

    provider.stream = _stream
    rows: list[tuple[str, str]] = []
    crew_log: list[tuple[str, str]] = []

    async def _persist(slot_key, model, usage, provider_label, **kw):
        rows.append((kw["surface"], provider.last_prompt_stats.label))

    def _record(owner, kind, usage, **kw):
        crew_log.append((owner, kind))

    with (
        patch(_USAGE_TARGET, side_effect=_persist),
        patch(f"{_BT}._background_crew_log_owner", side_effect=lambda s, k, kind: k),
        patch(f"{_BT}._record_background_crew_log", side_effect=_record),
    ):
        first = asyncio.ensure_future(
            run_bg_oneliner(sessions, "first", sel_source="title", timeout=FALLBACK_TIMEOUT_SECS)
        )
        await await_until(provider.started["first"], what="first started its turn")
        third = asyncio.ensure_future(
            run_bg_oneliner(
                sessions,
                "third",
                sel_source="auto_tag",
                timeout=FALLBACK_TIMEOUT_SECS,
                crew_log_kind="auto_tag",
                crew_log_session_key="chat-of-third",
            )
        )
        await await_until(sessions.handed[1], what="handle 1 handed out")
        second = asyncio.ensure_future(
            run_bg_oneliner(sessions, "second", sel_source="summary", timeout=FALLBACK_TIMEOUT_SECS)
        )
        await await_until(sessions.handed[2], what="handle 2 handed out")
        # "third" gets the permit next, is rejected, and "second" runs before its retry.
        provider.finish["first"].set()
        assert await await_until(first, what="first one-liner finished") == "answer to first"
        await await_until(provider.started["second"], what="second started its turn")
        third.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(third, what="third one-liner finished")
        provider.finish["second"].set()
        assert await await_until(second, what="second one-liner finished") == "answer to second"

    billed_second = [surface for surface, label in rows if label == "second"]
    assert billed_second == [
        "bg:summary"
    ], f"the turn 'second' ran once but was billed {len(billed_second)} times: {rows}"
    assert (
        "chat-of-third",
        "auto_tag",
    ) not in crew_log, f"a retry that never ran charged a crew-log entry to its chat: {crew_log}"
