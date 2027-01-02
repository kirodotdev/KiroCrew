"""Tests for kiro_crew.imessage.transport_dispatch (IMessageDispatcher)."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.imessage import transport_dispatch
from kiro_crew.imessage.client import IMessageClient, IMessageInbound
from kiro_crew.imessage.rpc import RpcError, RpcTransportError
from kiro_crew.imessage.transport_dispatch import IMessageDispatcher
from kiro_crew.messaging.commands import COMPACT_ACCOUNT_CHANGED_TEXT
from kiro_crew.session_allocation import SessionClosingError
from kiro_crew.testing.wait import await_until

HANDLE = "+15551234567"


class FakeClient:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, to: str, text: str) -> str:
        assert to == HANDLE
        self.sent.append(text)
        return "GUID"

    async def send_typing(self, selector: dict[str, Any]) -> None:
        return None

    async def mark_read(self, selector: dict[str, Any]) -> None:
        return None


class FakeProvider:
    def __init__(self, *, steerable: bool = True, active: bool = True) -> None:
        self.supports_steer = steerable
        self.steered: list[str] = []
        self._active = active
        self.compacted = 0
        self.wait_timeouts: list[float] = []
        self.compact_result: dict[str, str] = {"type": "completed", "summary": ""}
        self.cancels: list[float] = []

    def has_active_turn(self) -> bool:
        return self._active

    async def steer(self, text: str, *, origin: str = "user") -> bool:
        self.steered.append(text)
        return True

    async def compact(self) -> None:
        self.compacted += 1

    async def wait_for_compaction(self, timeout: float = 300.0) -> dict[str, str]:
        self.wait_timeouts.append(timeout)
        return self.compact_result

    async def cancel(self, *, wait_ack_timeout: float) -> str:
        self.cancels.append(wait_ack_timeout)
        return "acked"


class FakeSessions:
    def __init__(self) -> None:
        self.busy: set[str] = set()
        # `closing` mirrors SessionManager._closing so begin_turn refuses the
        # dispatch the way the real gate does after close_all.
        self.closing = False
        self.begin_turns = 0
        self.providers: dict[str, Any] = {}
        self.sessions: set[str] = set()
        self.acquired: list[str] = []
        self.released: list[str] = []
        self.acquire_ok = True
        self.usage_pct = 0.0
        self.reserved_generations: list[str] = []
        self.compact_wait_secs = 300.0

    def compact_wait_budget_secs(self) -> float:
        """The real manager's resolved ``session.compact_wait_secs``."""
        return self.compact_wait_secs

    def is_busy(self, key: str) -> bool:
        return key in self.busy

    def get_provider(self, key: str) -> Any:
        return self.providers.get(key)

    def has_session(self, key: str) -> bool:
        return key in self.sessions

    async def try_acquire(self, key: str) -> bool:
        if not self.acquire_ok:
            return False
        self.acquired.append(key)
        return True

    #: True models a session the Kiro account check flagged: ``try_acquire``
    #: refuses it while it stays registered.
    retiring = False

    def is_retiring(self, key) -> bool:
        return self.retiring

    def begin_turn(self, key: str) -> None:
        """The real manager's synchronous pre-dispatch closing gate."""
        self.begin_turns += 1
        if self.closing:
            raise SessionClosingError("SessionManager is closing")

    def release(self, key: str) -> None:
        self.released.append(key)

    def check_context_usage(self, key: str, provider: Any) -> float:
        return self.usage_pct

    def list_sessions(self) -> list[str]:
        return sorted(self.sessions)

    def reserve_generation(self, session_key: str) -> None:
        self.reserved_generations.append(session_key)

    async def aflush(self) -> None:
        return None

    def max_generation(self, *_args: object, **_kwargs: object) -> int:
        """No prior generation to seed from — a fresh install starts at 0."""
        return 0


def _cfg() -> Any:
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig()


def _dispatcher(
    sessions: FakeSessions | None = None,
) -> tuple[IMessageDispatcher, FakeClient, FakeSessions]:
    sess = sessions or FakeSessions()
    dispatcher = IMessageDispatcher(
        sessions=sess,  # type: ignore[arg-type]
        ctx_builder=object(),  # type: ignore[arg-type]
        cfg=_cfg(),
        conv_log=None,
    )
    client = FakeClient()
    dispatcher.client = client  # type: ignore[assignment]
    return dispatcher, client, sess


def _inbound(text: str) -> IMessageInbound:
    return IMessageInbound(
        handle=HANDLE,
        text=text,
        guid="G1",
        rowid=1,
        chat_guid="iMessage;-;+15551234567",
        chat_identifier=HANDLE,
        chat_id=7,
    )


@pytest.fixture(autouse=True)
def _permit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default the per-message governance gate to permit."""

    async def _yes(_channel: str, **_kw: Any) -> bool:
        return True

    monkeypatch.setattr("kiro_crew.imessage.transport_dispatch.inbound_permitted", _yes)


class TestCommandIntercept:
    @pytest.mark.asyncio
    async def test_help_is_answered_without_a_session(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        await dispatcher.handle_message(_inbound("/help"))
        assert len(client.sent) == 1
        assert "/compact" in client.sent[0]
        assert sessions.acquired == []

    @pytest.mark.asyncio
    async def test_help_text_carries_no_markdown(self) -> None:
        # iMessage renders none, so asterisks and backticks would arrive literal.
        dispatcher, client, _ = _dispatcher()
        await dispatcher.handle_message(_inbound("/help"))
        assert "**" not in client.sent[0]
        assert "`" not in client.sent[0]

    @pytest.mark.asyncio
    async def test_new_bumps_the_generation_so_the_session_key_changes(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        before = dispatcher._session_key(HANDLE)
        await dispatcher.handle_message(_inbound("/new"))
        after = dispatcher._session_key(HANDLE)
        assert after != before
        assert sessions.reserved_generations == [after]
        assert "fresh conversation" in client.sent[0]

    @pytest.mark.asyncio
    async def test_start_is_an_alias_for_new(self) -> None:
        dispatcher, client, _ = _dispatcher()
        before = dispatcher._session_key(HANDLE)
        await dispatcher.handle_message(_inbound("/start"))
        assert dispatcher._session_key(HANDLE) != before

    @pytest.mark.asyncio
    async def test_a_governance_deny_drops_the_message_silently(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _no(_channel: str, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr("kiro_crew.imessage.transport_dispatch.inbound_permitted", _no)
        dispatcher, client, _ = _dispatcher()
        await dispatcher.handle_message(_inbound("/help"))
        assert client.sent == []


class TestStop:
    @pytest.mark.asyncio
    async def test_stop_cancels_the_running_reply_instead_of_steering_it(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        provider = FakeProvider()
        sessions.busy.add(key)
        sessions.providers[key] = provider
        await dispatcher.handle_message(_inbound("/stop"))
        assert provider.cancels == [0]
        assert provider.steered == []
        assert client.sent == ["⏹ Stopping the reply in progress…"]

    @pytest.mark.asyncio
    async def test_stop_with_nothing_running_says_so(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        await dispatcher.handle_message(_inbound("/cancel"))
        assert client.sent == ["ℹ️ No reply is running."]
        assert sessions.acquired == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("still_held", "reply"),
        [
            # A turn still building its prompt holds the session with no provider
            # turn; the recorded Stop ends it before the prompt goes out.
            (True, "⏹ Stopping the reply in progress…"),
            # The turn finished during the cancel and gave the session back.
            (False, "ℹ️ No reply is running."),
        ],
    )
    async def test_stop_on_a_no_turn_cancel_follows_whether_the_session_is_still_held(
        self, still_held: bool, reply: str
    ) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)

        class NoTurn(FakeProvider):
            async def cancel(self, *, wait_ack_timeout: float) -> str:
                self.cancels.append(wait_ack_timeout)
                if not still_held:
                    sessions.busy.discard(key)
                return "no_turn"

        sessions.busy.add(key)
        sessions.providers[key] = NoTurn(active=False)
        await dispatcher.handle_message(_inbound("/stop"))
        assert client.sent == [reply]

    def test_only_the_whole_message_is_a_stop(self) -> None:
        # "/cancel my 3pm meeting" is an instruction for the agent, not a stop.
        from kiro_crew.imessage.commands import parse_command

        assert parse_command("  /STOP ") == "stop"
        assert parse_command("/cancel my 3pm meeting") is None

    @pytest.mark.asyncio
    async def test_stop_during_automatic_compaction_is_declined_and_armed(self) -> None:
        from kiro_crew.session_lifecycle import STOP_DECLINED_COMPACTING_TEXT, consume_stop_declined

        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        provider = FakeProvider()
        sessions.busy.add(key)
        sessions.providers[key] = provider
        sessions.is_compacting = lambda _key: True  # type: ignore[attr-defined]
        try:
            await dispatcher.handle_message(_inbound("/stop"))
        finally:
            # Spent in every outcome so the module-level marker never outlives the test.
            armed = consume_stop_declined(key, HANDLE)
        assert provider.cancels == []
        assert client.sent == [STOP_DECLINED_COMPACTING_TEXT]
        assert armed is True

    @pytest.mark.asyncio
    async def test_a_typed_stop_survives_a_channels_governance_deny(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """iMessage has no buttons: a typed /stop is its only off-switch."""
        from kiro_crew.messaging import dispatch

        async def _denied(_channel: str) -> bool:
            return False

        monkeypatch.setattr(
            "kiro_crew.imessage.transport_dispatch.inbound_permitted", dispatch.inbound_permitted
        )
        monkeypatch.setattr(dispatch, "channel_inbound_permitted", _denied)
        dispatcher, client, _ = _dispatcher()
        stops: list[str] = []

        async def _stop(handle: str) -> None:
            stops.append(handle)

        monkeypatch.setattr(dispatcher, "_handle_stop", _stop)
        # A cancel word another channel spells is no stop here: it keeps the gate.
        await dispatcher.handle_message(_inbound("!stop"))
        assert stops == [] and client.sent == []
        await dispatcher.handle_message(_inbound("/stop"))
        assert stops == [HANDLE]


class TestCompact:
    @pytest.mark.asyncio
    async def test_compact_with_no_session_says_so(self) -> None:
        dispatcher, client, _ = _dispatcher()
        await dispatcher.handle_message(_inbound("/compact"))
        assert "no conversation to compact" in client.sent[0]

    @pytest.mark.asyncio
    async def test_compact_runs_and_releases_the_session(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        provider = FakeProvider()
        sessions.providers[key] = provider
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert provider.compacted == 1
        assert sessions.released == [key]
        assert "compacted" in client.sent[0]

    @pytest.mark.asyncio
    async def test_compact_waits_the_configured_budget(self) -> None:
        # A manual /compact waits the session manager's resolved
        # ``session.compact_wait_secs``, not the provider's built-in default.
        dispatcher, _client, sessions = _dispatcher()
        sessions.compact_wait_secs = 900.0
        key = dispatcher._session_key(HANDLE)
        provider = FakeProvider()
        sessions.providers[key] = provider
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert provider.wait_timeouts == [900.0]

    @pytest.mark.asyncio
    async def test_compact_declined_on_auto_managed_backend(self) -> None:
        # A backend that cannot serve /compact gets the informational reply and
        # compact() is NEVER dispatched.
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        provider = FakeProvider()
        provider.manual_compact_unsupported_backend = "kas"
        sessions.providers[key] = provider
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert provider.compacted == 0
        assert sessions.released == [key]
        assert "manages compaction automatically" in client.sent[0]
        assert "`" not in client.sent[0]  # iMessage speech carries no markdown

    @pytest.mark.asyncio
    async def test_compact_none_capability_preserves_dispatch(self) -> None:
        # The ABC's None (supported) default keeps the existing dispatch.
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        provider = FakeProvider()
        provider.manual_compact_unsupported_backend = None
        sessions.providers[key] = provider
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert provider.compacted == 1

    @pytest.mark.asyncio
    async def test_compact_on_a_busy_session_asks_the_user_to_retry(self) -> None:
        # Compacting while a turn is mutating the same session races the
        # transcript, so it must not proceed.
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.acquire_ok = False
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert "try /compact again" in client.sent[0]
        assert sessions.released == []

    @pytest.mark.asyncio
    async def test_compact_on_a_flagged_session_says_the_account_changed(self) -> None:
        # The Kiro account check flagged the session without retiring it: try_acquire
        # refuses it while has_session still answers True, and no reply is running.
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.acquire_ok = False
        sessions.retiring = True
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert client.sent == [f"ℹ️ {COMPACT_ACCOUNT_CHANGED_TEXT}"]
        assert sessions.released == []

    @pytest.mark.asyncio
    async def test_a_failing_compaction_is_reported_and_still_releases(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)

        class Boom(FakeProvider):
            async def compact(self) -> None:
                raise RuntimeError("nope")

        sessions.providers[key] = Boom()
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert "Compaction failed" in client.sent[0]
        assert sessions.released == [key]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kind", "reply"),
        [
            ("failed", "⚠️ Compaction failed — please try again."),
            ("timeout", "⚠️ Compaction timed out."),
        ],
    )
    async def test_an_unsuccessful_result_is_reported_not_announced_as_done(
        self, kind: str, reply: str
    ) -> None:
        # wait_for_compaction() reports these as a returned type, not an
        # exception, so the receipt must read the result.
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        provider = FakeProvider()
        provider.compact_result = {"type": kind, "summary": ""}
        sessions.providers[key] = provider
        sessions.sessions.add(key)
        await dispatcher.handle_message(_inbound("/compact"))
        assert client.sent == [reply]
        assert sessions.released == [key]


class TestBusyHandling:
    @pytest.mark.asyncio
    async def test_a_mid_turn_message_is_folded_in_via_steer(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.busy.add(key)
        provider = FakeProvider()
        sessions.providers[key] = provider
        await dispatcher.handle_message(_inbound("also check CI"))
        assert provider.steered == ["also check CI"]
        assert "Folded into" in client.sent[0]

    @pytest.mark.asyncio
    async def test_a_finished_turn_that_still_reads_busy_is_not_steered(self) -> None:
        # is_busy stays True through post-turn bookkeeping, so steering there
        # would falsely acknowledge a merge into a turn that already ended.
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.busy.add(key)
        provider = FakeProvider(active=False)
        sessions.providers[key] = provider
        await dispatcher.handle_message(_inbound("hello"))
        assert provider.steered == []
        assert "please resend" in client.sent[0]

    @pytest.mark.asyncio
    async def test_a_cold_provider_asks_the_user_to_resend(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.busy.add(key)
        await dispatcher.handle_message(_inbound("hello"))
        assert "please resend" in client.sent[0]

    @pytest.mark.asyncio
    async def test_busy_messages_carry_no_markdown(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.busy.add(key)
        await dispatcher.handle_message(_inbound("hello"))
        assert "`" not in client.sent[0]


class _Clock:
    """The dispatcher's monotonic clock, set by the test instead of read."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


#: The rule under test: each kind of busy notice at most once per session per this long.
INTERVAL = 30.0


class TestBusyNoticeLimit:
    """A burst of messages during a busy session is not a burst of notices.

    Each message is still steered or refused as before; only the notice is
    limited. One message in a burst of hundreds got 400 copies of the resend
    notice in about 3 minutes, and the bridge answered most sends ``Server busy``.
    """

    @pytest.fixture(autouse=True)
    def clock(self, _floor_monkeypatch: pytest.MonkeyPatch) -> _Clock:
        pinned = _Clock()
        _floor_monkeypatch.setattr(transport_dispatch, "_busy_now", pinned, raising=False)
        return pinned

    @pytest.mark.asyncio
    async def test_a_burst_of_refused_messages_sends_one_resend_notice(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        sessions.busy.add(dispatcher._session_key(HANDLE))
        for n in range(50):
            await dispatcher.handle_message(_inbound(f"message {n}"))
        assert len(client.sent) == 1
        assert "please resend" in client.sent[0]

    @pytest.mark.asyncio
    async def test_a_burst_of_steered_messages_sends_one_folded_notice_and_steers_all(
        self,
    ) -> None:
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.busy.add(key)
        provider = FakeProvider()
        sessions.providers[key] = provider
        for n in range(50):
            await dispatcher.handle_message(_inbound(f"message {n}"))
        assert len(provider.steered) == 50
        assert len(client.sent) == 1
        assert "Folded into" in client.sent[0]

    @pytest.mark.asyncio
    async def test_a_refusal_after_a_folded_notice_still_tells_the_person_to_resend(
        self,
    ) -> None:
        # The kinds are limited separately: a refused message is dropped, so the
        # person must hear it, whatever notice came before.
        dispatcher, client, sessions = _dispatcher()
        key = dispatcher._session_key(HANDLE)
        sessions.busy.add(key)
        provider = FakeProvider()
        sessions.providers[key] = provider
        await dispatcher.handle_message(_inbound("steered"))
        assert "Folded into" in client.sent[0]

        provider._active = False  # the turn is over but the session still reads busy
        for n in range(50):
            await dispatcher.handle_message(_inbound(f"refused {n}"))
        assert len(client.sent) == 2
        assert "please resend" in client.sent[1]

    @pytest.mark.asyncio
    async def test_after_the_interval_the_next_refused_message_is_noticed_again(
        self, clock: _Clock
    ) -> None:
        # Told to resend "in a minute", a person who resends a minute later while
        # the session is still busy must hear that again.
        dispatcher, client, sessions = _dispatcher()
        sessions.busy.add(dispatcher._session_key(HANDLE))
        await dispatcher.handle_message(_inbound("one"))
        clock.now += INTERVAL - 1
        await dispatcher.handle_message(_inbound("two"))
        assert len(client.sent) == 1
        clock.now += 1
        await dispatcher.handle_message(_inbound("three"))
        assert len(client.sent) == 2

    @pytest.mark.asyncio
    async def test_a_new_session_is_not_silenced_by_the_old_one(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        old_key = dispatcher._session_key(HANDLE)
        sessions.busy.add(old_key)
        await dispatcher.handle_message(_inbound("one"))
        dispatcher._conv.bump_gen(HANDLE)  # what /new does
        new_key = dispatcher._session_key(HANDLE)
        assert new_key != old_key
        sessions.busy.add(new_key)
        await dispatcher.handle_message(_inbound("two"))
        assert len(client.sent) == 2

    @pytest.mark.asyncio
    async def test_one_persons_notice_does_not_silence_another_person(self) -> None:
        # A unified ``dm_scope`` gives every handle one session key. The notice
        # goes to one handle, so the limit is kept for each handle.
        dispatcher, _, sessions = _dispatcher()
        dispatcher.cfg.messaging.dm_scope = "unified"
        other = "+15557654321"
        key = dispatcher._session_key(HANDLE)
        assert dispatcher._session_key(other) == key
        sessions.busy.add(key)
        told: list[str] = []

        class _Recorder(FakeClient):
            async def send(self, to: str, text: str) -> str:
                told.append(to)
                return "GUID"

        dispatcher.client = _Recorder()  # type: ignore[assignment]
        await dispatcher.handle_message(_inbound("from the first person"))
        second = dataclasses.replace(_inbound("from the second person"), handle=other)
        await dispatcher.handle_message(second)
        assert told == [HANDLE, other]
        await dispatcher.handle_message(second)
        assert told == [HANDLE, other]

    @pytest.mark.asyncio
    async def test_not_started_notice_rejection_does_not_silence_next_message(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        attempts: list[str] = []

        async def _reject_once(_to: str, text: str) -> str:
            attempts.append(text)
            if len(attempts) == 1:
                raise RpcError(
                    -32001,
                    "not dispatched",
                    {"retry_safe": True, "disposition": "not_started"},
                )
            return "GUID"

        client.send = _reject_once  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        await dispatcher.handle_message(_inbound("first"))
        await dispatcher.handle_message(_inbound("second"))
        await dispatcher.handle_message(_inbound("third"))
        assert len(attempts) == 2

    @pytest.mark.asyncio
    async def test_pending_duplicate_replaces_not_started_notice(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        started = asyncio.Event()
        release = asyncio.Event()
        attempts: list[str] = []
        landed: list[str] = []

        async def _hold_then_reject(_to: str, text: str) -> str:
            attempts.append(text)
            if len(attempts) == 1:
                started.set()
                await await_until(release, what="the held notice send to resume")
                raise RpcError(
                    -32001,
                    "not dispatched",
                    {"retry_safe": True, "disposition": "not_started"},
                )
            landed.append(text)
            return "GUID"

        client.send = _hold_then_reject  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        first = asyncio.create_task(dispatcher.handle_message(_inbound("first")))
        try:
            await await_until(started, what="the first notice send to start")
            await dispatcher.handle_message(_inbound("second"))
        finally:
            release.set()
            await await_until(first, what="the first busy-message dispatch to finish")
        assert len(attempts) == 2
        assert landed == [attempts[1]]

    @pytest.mark.asyncio
    async def test_pruned_inflight_notice_still_replaces_not_started_send(
        self, clock: _Clock
    ) -> None:
        dispatcher, client, sessions = _dispatcher()
        started = asyncio.Event()
        release = asyncio.Event()
        other = "+15557654321"
        attempts: list[str] = []
        landed: list[str] = []

        async def _hold_first_then_send(to: str, _text: str) -> str:
            attempts.append(to)
            if attempts == [HANDLE]:
                started.set()
                await await_until(release, what="the held notice send to resume")
                raise RpcError(
                    -32001,
                    "not dispatched",
                    {"retry_safe": True, "disposition": "not_started"},
                )
            landed.append(to)
            return "GUID"

        client.send = _hold_first_then_send  # type: ignore[method-assign]
        session_key = dispatcher._session_key(HANDLE)
        sessions.busy.add(session_key)
        first = asyncio.create_task(dispatcher.handle_message(_inbound("first")))
        try:
            await await_until(started, what="the first notice send to start")
            await dispatcher.handle_message(_inbound("second"))
            clock.now += INTERVAL
            other_inbound = dataclasses.replace(_inbound("other"), handle=other)
            sessions.busy.add(dispatcher._session_key(other))
            await dispatcher.handle_message(other_inbound)
            assert (session_key, HANDLE, "resend") not in dispatcher._busy_noticed
        finally:
            release.set()
            await await_until(first, what="the first busy-message dispatch to finish")

        assert attempts == [HANDLE, other, HANDLE]
        assert landed == [other, HANDLE]

    @pytest.mark.asyncio
    async def test_rejected_replacement_is_bounded_and_clears_record(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        started = asyncio.Event()
        release = asyncio.Event()
        attempts: list[str] = []

        async def _reject(_to: str, text: str) -> str:
            attempts.append(text)
            if len(attempts) == 1:
                started.set()
                await await_until(release, what="the held notice send to resume")
            raise RpcError(
                -32001,
                "not dispatched",
                {"retry_safe": True, "disposition": "not_started"},
            )

        client.send = _reject  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        first = asyncio.create_task(dispatcher.handle_message(_inbound("first")))
        try:
            await await_until(started, what="the first notice send to start")
            await dispatcher.handle_message(_inbound("second"))
        finally:
            release.set()
            await await_until(first, what="the first busy-message dispatch to finish")
        assert len(attempts) == 2
        assert dispatcher._busy_noticed == {}
        await dispatcher.handle_message(_inbound("third"))
        assert len(attempts) == 3

    @pytest.mark.asyncio
    async def test_pending_duplicate_does_not_replace_successful_notice(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        started = asyncio.Event()
        release = asyncio.Event()
        attempts: list[str] = []

        async def _hold_then_succeed(_to: str, text: str) -> str:
            attempts.append(text)
            if len(attempts) == 1:
                # Only the first send is held, so a second send cannot wait on a
                # release that comes after it.
                started.set()
                await await_until(release, what="the held notice send to resume")
            return "GUID"

        client.send = _hold_then_succeed  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        first = asyncio.create_task(dispatcher.handle_message(_inbound("first")))
        try:
            await await_until(started, what="the first notice send to start")
            await dispatcher.handle_message(_inbound("second"))
        finally:
            release.set()
            await await_until(first, what="the first busy-message dispatch to finish")
        assert len(attempts) == 1

    @pytest.mark.asyncio
    async def test_pre_write_transport_failure_retries_the_next_refusal(
        self, tmp_path: Path
    ) -> None:
        dispatcher, client, sessions = _dispatcher()
        attempts: list[str] = []
        key = dispatcher._session_key(HANDLE)
        notice_key = (key, HANDLE, "resend")

        async def _fail_before_write_once(to: str, text: str) -> str:
            attempts.append(text)
            if len(attempts) == 1:
                real_client = IMessageClient(cursor_path=tmp_path / "cursor.json")
                await real_client._call("send", {"to": to, "text": text})
                raise AssertionError("missing peer call returned")
            return "GUID"

        client.send = _fail_before_write_once  # type: ignore[method-assign]
        sessions.busy.add(key)
        await dispatcher.handle_message(_inbound("first"))
        assert notice_key not in dispatcher._busy_noticed
        await dispatcher.handle_message(_inbound("second"))
        assert len(attempts) == 2
        assert notice_key in dispatcher._busy_noticed
        await dispatcher.handle_message(_inbound("third"))
        assert len(attempts) == 2

    @pytest.mark.asyncio
    async def test_pending_duplicate_does_not_replace_unknown_outcome(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        started = asyncio.Event()
        release = asyncio.Event()
        attempts: list[str] = []

        async def _hold_then_fail(_to: str, text: str) -> str:
            attempts.append(text)
            if len(attempts) == 1:
                started.set()
                await await_until(release, what="the held notice send to resume")
            raise RpcTransportError("send timed out after 30s")

        client.send = _hold_then_fail  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        first = asyncio.create_task(dispatcher.handle_message(_inbound("first")))
        try:
            await await_until(started, what="the first notice send to start")
            await dispatcher.handle_message(_inbound("second"))
        finally:
            release.set()
            await await_until(first, what="the first busy-message dispatch to finish")
        assert len(attempts) == 1

    @pytest.mark.asyncio
    async def test_transport_failure_keeps_busy_notice_limit(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        attempts: list[str] = []

        async def _fail(_to: str, text: str) -> str:
            attempts.append(text)
            raise RpcTransportError("send timed out after 30s")

        client.send = _fail  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        await dispatcher.handle_message(_inbound("first"))
        await dispatcher.handle_message(_inbound("second"))
        assert len(attempts) == 1

    @pytest.mark.asyncio
    async def test_may_have_completed_failure_keeps_busy_notice_limit(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        attempts: list[str] = []

        async def _fail(_to: str, text: str) -> str:
            attempts.append(text)
            raise RpcError(
                -32001,
                "delivery unknown",
                {"retry_safe": False, "disposition": "may_have_completed"},
            )

        client.send = _fail  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        await dispatcher.handle_message(_inbound("first"))
        await dispatcher.handle_message(_inbound("second"))
        assert len(attempts) == 1

    @pytest.mark.asyncio
    async def test_not_started_rejection_burst_attempts_each_notice(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        attempts: list[str] = []

        async def _reject(_to: str, text: str) -> str:
            attempts.append(text)
            raise RpcError(
                -32001,
                "not dispatched",
                {"retry_safe": True, "disposition": "not_started"},
            )

        client.send = _reject  # type: ignore[method-assign]
        sessions.busy.add(dispatcher._session_key(HANDLE))
        for n in range(10):
            await dispatcher.handle_message(_inbound(f"message {n}"))
        assert len(attempts) == 10

    @pytest.mark.asyncio
    async def test_entries_older_than_the_interval_are_dropped_on_the_next_write(
        self, clock: _Clock
    ) -> None:
        dispatcher, client, sessions = _dispatcher()
        for _ in range(3):
            key = dispatcher._session_key(HANDLE)
            sessions.busy.add(key)
            await dispatcher.handle_message(_inbound("hello"))
            sessions.busy.discard(key)
            dispatcher._conv.bump_gen(HANDLE)
        assert len(dispatcher._busy_noticed) == 3
        clock.now += INTERVAL + 1
        key = dispatcher._session_key(HANDLE)
        sessions.busy.add(key)
        await dispatcher.handle_message(_inbound("hello"))
        assert len(dispatcher._busy_noticed) == 1
        assert all(clock.now - t < INTERVAL for t in dispatcher._busy_noticed.values())


def _notice(dispatcher: IMessageDispatcher, provider: Any) -> Awaitable[None]:
    """The end-of-turn notice for a turn on the handle's current conversation."""
    gen = dispatcher._conv.current_gen(HANDLE)
    return dispatcher._maybe_notice(_inbound("x"), "k", provider, gen=gen)


class TestThresholdNotices:
    @pytest.mark.asyncio
    async def test_below_the_soft_threshold_says_nothing(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        sessions.usage_pct = 10.0
        await _notice(dispatcher, FakeProvider())
        assert client.sent == []

    @pytest.mark.asyncio
    async def test_the_soft_threshold_nudges_once(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        sessions.usage_pct = 85.0
        await _notice(dispatcher, FakeProvider())
        await _notice(dispatcher, FakeProvider())
        assert len(client.sent) == 1
        assert "/compact" in client.sent[0]

    @pytest.mark.asyncio
    async def test_the_nudge_carries_no_markdown(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        sessions.usage_pct = 85.0
        await _notice(dispatcher, FakeProvider())
        assert "`" not in client.sent[0]

    @pytest.mark.asyncio
    async def test_the_hard_threshold_compacts_automatically(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        sessions.usage_pct = 99.0
        provider = FakeProvider()
        await _notice(dispatcher, provider)
        assert provider.compacted == 1
        assert "compacted automatically" in client.sent[0]

    @pytest.mark.asyncio
    async def test_thresholds_decline_silently_on_auto_managed_backend(self) -> None:
        # Hard: no forced compaction; soft: no /compact nudge — the backend
        # compacts on its own as context fills.
        dispatcher, client, sessions = _dispatcher()
        provider = FakeProvider()
        provider.manual_compact_unsupported_backend = "kas"
        sessions.usage_pct = 99.0
        await _notice(dispatcher, provider)
        assert provider.compacted == 0
        sessions.usage_pct = 85.0
        await _notice(dispatcher, provider)
        assert client.sent == []

    @pytest.mark.asyncio
    async def test_a_failed_auto_compaction_is_not_announced_as_success(self) -> None:
        dispatcher, client, sessions = _dispatcher()
        sessions.usage_pct = 99.0

        class Boom(FakeProvider):
            async def compact(self) -> None:
                raise RuntimeError("nope")

        await _notice(dispatcher, Boom())
        assert client.sent == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["failed", "timeout"])
    async def test_an_unsuccessful_auto_compaction_result_posts_no_notice(self, kind: str) -> None:
        dispatcher, client, sessions = _dispatcher()
        sessions.usage_pct = 99.0
        provider = FakeProvider()
        provider.compact_result = {"type": kind, "summary": ""}
        await _notice(dispatcher, provider)
        assert provider.compacted == 1
        assert client.sent == []


class TestSessionIdentity:
    def test_the_session_key_is_namespaced_to_the_channel(self) -> None:
        # The namespace is what makes these sessions visible to the sidebar and
        # attributable in the audit log.
        dispatcher, _, _ = _dispatcher()
        assert dispatcher._session_key(HANDLE).startswith("imessage:")

    def test_the_agent_falls_back_to_the_canonical_kirocrew_agent(self) -> None:
        # Otherwise the session loads kiro-cli's bare default and has no
        # spawn_run / cron tools.
        dispatcher, _, _ = _dispatcher()
        assert dispatcher._resolve_agent() == "kirocrew"


class TestSenderRecheck:
    @pytest.mark.asyncio
    async def test_the_turn_rechecks_the_live_handle_roster(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.imessage.transport import IMessageTransport

        turns: list[Any] = []

        async def _capture(turn: Any, **_kw: Any) -> None:
            turns.append(turn)

        monkeypatch.setattr("kiro_crew.imessage.transport_dispatch.drive_turn", _capture)
        dispatcher, client, _ = _dispatcher()
        transport = IMessageTransport(client, allowed_handles=[HANDLE])  # type: ignore[arg-type]
        dispatcher.transport = transport
        await dispatcher.handle_message(_inbound("hi"))
        assert turns[0].still_admitted() is True
        transport.reconfigure(SimpleNamespace(allowed_handles=[]))
        assert turns[0].still_admitted() is False
