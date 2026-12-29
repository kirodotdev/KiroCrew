"""WhatsAppDispatcher tests: commands, turn construction, busy/steer, groups.

Drives the reply path end to end with fakes standing in for the ACP provider,
SessionManager, ContextBuilder and transport — an inbound message really does
produce an outbound WhatsApp send through the shared TurnDriver. neonize is
never imported: the client is a fake and the transport is a lightweight stand-in.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.messaging.commands import compact_refusal_plain_text
from kiro_crew.messaging.driver import APPROVAL_AUTO
from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.session_allocation import SessionClosingError
from kiro_crew.whatsapp.commands import (
    COMPACT_ACCOUNT_CHANGED_TEXT,
    COMPACT_AUTO_TEXT,
    COMPACT_BUSY_TEXT,
    COMPACT_FAILED_TEXT,
    COMPACT_NOTHING_TEXT,
    COMPACT_TIMED_OUT_TEXT,
    COMPACTED_TEXT,
    CONTEXT_LONG_TEXT,
)
from kiro_crew.whatsapp.group_gate import SILENCE_SENTINEL, GroupVerdict
from kiro_crew.whatsapp.transport_dispatch import (
    REACTION_DONE,
    REACTION_FAILED,
    REACTION_WORKING,
    WhatsAppDispatcher,
)
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer


# ── fakes ─────────────────────────────────────────────────────────────────────
class FakeEvent:
    def __init__(self, kind: str, text: str = "") -> None:
        self.kind = kind
        self.text = text
        self.title = ""
        self.tool_kind = ""
        self.tool_purpose = ""
        self.tool_call_id = ""
        self.options: list[dict] = []
        self.request_id = ""
        self.context_usage_pct = 0.0
        self.stop_reason = ""
        self.raw_tool_params = None
        self.shell_command = None
        self.is_shell = False


class FakeProvider:
    supports_steer = False

    def __init__(self, reply: str = "hello from the agent") -> None:
        self.reply = reply
        self.prompts: list[str] = []
        #: Compaction is what the threshold path and ``/compact`` must actually
        #: reach, so both halves are recorded separately: a compact that is never
        #: awaited to completion can still be reported as done.
        self.compacts = 0
        self.waits = 0
        self.compact_raises = False
        self.compact_result: dict[str, str] = {"type": "completed", "summary": ""}

    async def stream(self, message: str):
        self.prompts.append(message)
        yield FakeEvent(EVENT_TEXT_CHUNK, self.reply)
        yield FakeEvent(EVENT_COMPLETE)

    def has_active_turn(self) -> bool:
        return False

    async def compact(self, context: str = "") -> None:
        if self.compact_raises:
            raise RuntimeError("kiro-cli refused the compact")
        self.compacts += 1

    async def wait_for_compaction(self, *a: Any, **kw: Any) -> dict:
        self.waits += 1
        return self.compact_result


class FakeSessions:
    def __init__(
        self,
        provider: Any = None,
        busy: bool = False,
        context_pct: float = 0.0,
        acquirable: bool = True,
        session_exists: bool = True,
        persisted_generations: dict[str, int] | None = None,
    ) -> None:
        self.provider = provider or FakeProvider()
        # `closing` mirrors SessionManager._closing so begin_turn refuses the
        # dispatch the way the real gate does after close_all.
        self.closing = False
        self.begin_turns = 0
        #: What ``max_generation`` reports per durable bucket, standing in for the
        #: session map on disk. Empty means a machine that has never run this
        #: channel, which is the only case an unseeded counter gets right.
        self.persisted_generations = dict(persisted_generations or {})
        self.generation_lookups: list[str] = []
        self.reserved_generations: list[str] = []
        self._busy = busy
        self.released = 0
        self.successes = 0
        self.failures = 0
        self.channels: dict[str, str] = {}
        #: What ``check_context_usage`` reports. In production that call is also
        #: the sole trigger for the backend autocompactor, so the keys it was
        #: called with are what proves the channel reaches context accounting at
        #: all -- a threshold notice that never happens is indistinguishable from
        #: a channel with no compaction whatsoever.
        self.context_pct = context_pct
        self.context_checks: list[str] = []
        self._acquirable = acquirable
        self._session_exists = session_exists

    def is_busy(self, key: str) -> bool:
        return self._busy

    def check_context_usage(self, key: str, provider: Any) -> float:
        self.context_checks.append(key)
        return self.context_pct

    async def try_acquire(self, key: str) -> bool:
        return self._acquirable

    #: True models a session the Kiro account check flagged: ``try_acquire``
    #: refuses it while it stays registered.
    retiring = False

    def is_retiring(self, key) -> bool:
        return self.retiring

    def has_session(self, key: str) -> bool:
        return self._session_exists

    def reserve_generation(self, session_key: str) -> None:
        self.reserved_generations.append(session_key)

    async def aflush(self) -> None:
        return None

    def max_generation(self, bucket: str) -> int:
        self.generation_lookups.append(bucket)
        return self.persisted_generations.get(bucket, 0)

    async def get_or_create(self, key, agent=None, channel_id=None, start_priority=None):
        return self.provider, True, False

    def begin_turn(self, key: str) -> None:
        """The real manager's synchronous pre-dispatch closing gate."""
        self.begin_turns += 1
        if self.closing:
            raise SessionClosingError("SessionManager is closing")

    async def set_channel(self, key, channel_id):
        self.channels[key] = channel_id

    def record_success(self, key):
        self.successes += 1

    async def record_failure(self, key):
        self.failures += 1

    def release(self, key):
        self.released += 1

    def get_provider(self, key):
        return self.provider

    def get_pid(self, key):
        return None  # skip identity publication in tests

    def compact_wait_budget_secs(self) -> float:
        """The real manager's resolved ``session.compact_wait_secs`` (unset: 300 s)."""
        return 300.0


class FakeHooks:
    auto_approve_subagent_spawn = False

    def on_tool_call(self, *a, **kw):
        class R:
            action = ""

        return R()


class FakeCtxBuilder:
    def __init__(self) -> None:
        self.hooks = FakeHooks()

    def build_message(self, text, is_new, session_key, **kw):
        return (f"[ctx]{text}", {})


class FakeCfg:
    """Config stand-in whose sections are PER-INSTANCE.

    Nested classes would make ``d.cfg.messaging.dm_scope = "unified"`` a class
    mutation shared by every later test in the module, which is how a suite
    acquires an order dependency that only shows up when something else is added
    ahead of it. Sections are built per instance so a test that repoints one
    cannot reach any other.
    """

    def __init__(self) -> None:
        self.agent = SimpleNamespace(default_agent="kirocrew", approval_mode="auto")
        self.messaging = SimpleNamespace(idle_reset_minutes=0, daily_reset_hour=-1, dm_scope="user")
        # The shipped defaults. WhatsAppConfig.__post_init__ guarantees
        # soft <= hard, so a test never has to reason about an inverted pair.
        self.whatsapp = SimpleNamespace(soft_threshold_pct=80, hard_threshold_pct=95)


class FakeGroupGate:
    def __init__(self) -> None:
        self.recorded: list[str] = []

    def record_unprompted_reply(self, scope: str) -> None:
        self.recorded.append(scope)


class FakeTransport:
    def __init__(self, fail: bool = False, is_operator: bool = True) -> None:
        self.sent: list[tuple[str, str]] = []
        self.pending_verdicts: dict[int, GroupVerdict] = {}
        self.group_gate = FakeGroupGate()
        self.pending_message_id: dict[int, str] = {}
        self.pending_original: dict[int, tuple[str, tuple[str, ...]]] = {}
        self.pending_voice_note: set[int] = set()
        self.pending_images: dict[int, tuple[str, ...]] = {}
        #: Text and voice sends in order, so a test can see which landed first.
        self.outbound: list[str] = []
        self.voice: list[tuple[str, bytes, str]] = []
        #: Phase reactions go through the TRANSPORT, not the client: it owns the
        #: echo tracker, because a reaction is a message and echoes back.
        self.reactions: list[tuple[str, str]] = []
        self._fail = fail
        #: Mirrors the real operator-only predicate; a test flips it to stand in
        #: for a group member or a stranger, who must never resolve an approval.
        self._is_operator = is_operator

    async def send_message(self, jid: str, text: str) -> str:
        if self._fail:
            raise RuntimeError("wa send timeout")
        self.sent.append((jid, text))
        self.outbound.append("text")
        return "mid-1"

    # The real transport sends an already-converted chunk as it is; this fake
    # converts nothing either way.
    send_rendered = send_message

    async def send_voice(self, jid: str, data: bytes, mimetype: str) -> str:
        self.voice.append((jid, data, mimetype))
        self.outbound.append("voice")
        return "mid-voice"

    async def react(self, jid: str, sender: str, message_id: str, emoji: str) -> bool:
        self.reactions.append((message_id, emoji))
        return True

    def is_operator(self, msg) -> bool:
        return self._is_operator


class FakeClient:
    def __init__(self) -> None:
        self.typing: list[bool] = []
        self.reactions: list[tuple[str, str]] = []

    async def send_typing(self, jid: str, active: bool) -> None:
        self.typing.append(active)

    async def react(self, jid: str, sender: str, message_id: str, emoji: str) -> bool:
        self.reactions.append((message_id, emoji))
        return True


def _make(provider=None, busy=False, transport_fail=False, **session_kwargs):
    client = FakeClient()
    sessions = FakeSessions(provider=provider, busy=busy, **session_kwargs)
    transport = FakeTransport(fail=transport_fail)
    d = WhatsAppDispatcher(
        FakeCfg(),
        sessions,
        FakeCtxBuilder(),
        approval_mode=APPROVAL_AUTO,
    )
    d.client = client
    d.transport = transport
    return d, client, sessions, transport


_DM = "447700900000@s.whatsapp.net"


_GROUP = "12345-67890@g.us"


def _msg(text="hi", conv=_DM, user="447700900000"):
    return InboundMessage(channel_type="whatsapp", user_id=user, conversation_id=conv, text=text)


# ── dispatcher: DM happy path ───────────────────────────────────────────────
def test_dispatcher_drives_a_turn_and_replies():
    provider = FakeProvider("42 is the answer")
    d, _client, sessions, transport = _make(provider=provider)
    asyncio.run(d.handle_message(_msg("what is 6*7?")))

    assert [t for _, t in transport.sent] == ["42 is the answer"]
    assert provider.prompts == ["[ctx]what is 6*7?"]
    assert sessions.successes == 1
    assert sessions.released == 1


def test_dispatcher_sets_channel_id_for_a_new_session():
    d, _client, sessions, _transport = _make()
    asyncio.run(d.handle_message(_msg()))
    assert list(sessions.channels.values()) == [f"whatsapp:{_DM}"]


def test_session_key_is_namespaced_and_stable():
    d, _client, _sessions, _transport = _make()
    k1 = d._session_key(_DM)
    k2 = d._session_key(_DM)
    assert k1 == k2
    assert "whatsapp" in k1


def test_a_typed_trust_reply_grants_through_the_dispatchers_own_manager():
    """The reply grants before the request resolves, so it must reach the same
    manager the decider's ``trusted`` predicate reads, or the next tool asks."""
    from kiro_crew.messaging import approval, session_trust

    d, _client, sessions, _transport = _make()
    writes: list[tuple[str, str]] = []
    sessions.set_approval_policy = lambda key, policy: writes.append((key, policy))
    key = d._session_key(_DM, is_operator=True)

    async def reply() -> str:
        approval.open_approval(key, "r1", conversation_id=_DM)
        return d._consume_approval_reply(_msg("3"))

    try:
        assert asyncio.run(reply()) == approval.RECEIPT_TRUSTED
        assert writes == [(key, "auto")]
    finally:
        approval.reset_for_tests()
        session_trust.clear_trusted_sessions()


def test_group_scope_uses_forum_chat_type_in_session_key():
    d, _client, _sessions, _transport = _make()
    assert d._session_key(_GROUP) != d._session_key(_DM)


# ── dispatcher: commands ────────────────────────────────────────────────────
def test_new_command_starts_a_fresh_session_without_a_turn():
    provider = FakeProvider()
    d, _client, sessions, transport = _make(provider=provider)
    before = d._session_key(_DM)
    asyncio.run(d.handle_message(_msg("/new")))
    after = d._session_key(_DM)

    assert provider.prompts == []  # no LLM turn for a command
    assert before != after  # generation advanced
    assert sessions.reserved_generations == [after]
    assert any("fresh session" in t.lower() for _, t in transport.sent)


def test_update_pause_spools_dm_new_before_generation_side_effects(monkeypatch):
    import kiro_crew.messaging.dispatch as dispatch

    d, _client, sessions, transport = _make(provider=FakeProvider())
    sessions.reserve_inbound_callback = lambda: None
    inbound = _msg("/new")
    transport.pending_original[id(inbound)] = ("/new", ())
    spooled: list[tuple[str, Any]] = []

    async def capture(*, channel_type, route):
        spooled.append((channel_type, route))

    monkeypatch.setattr(dispatch, "spool_refused_turn", capture)
    before = d._session_key(_DM)

    asyncio.run(d.handle_message(inbound))

    assert d._session_key(_DM) == before
    assert sessions.reserved_generations == []
    assert transport.sent == []
    assert len(spooled) == 1
    channel_type, refused = spooled[0]
    assert channel_type == "whatsapp"
    assert refused is not None
    assert refused.conversation_id == _DM
    assert refused.text == "/new"


def test_compact_command_compacts_in_place_without_a_turn():
    provider = FakeProvider()
    d, _client, sessions, transport = _make(provider=provider)
    asyncio.run(d.handle_message(_msg("/compact")))
    assert provider.prompts == []  # no LLM turn for a command
    assert (provider.compacts, provider.waits) == (1, 1)
    assert [t for _, t in transport.sent] == [COMPACTED_TEXT]
    assert sessions.released == 1, "the turn semaphore must always be handed back"


def test_compact_command_declined_on_auto_managed_backend():
    # A backend that cannot serve /compact gets the informational reply and
    # compact() is NEVER dispatched.
    provider = FakeProvider()
    provider.manual_compact_unsupported_backend = "kas"
    d, _client, sessions, transport = _make(provider=provider)
    asyncio.run(d.handle_message(_msg("/compact")))
    assert (provider.compacts, provider.waits) == (0, 0)
    # The shared plain-text refusal, so this assertion follows the wording
    # wherever it lives rather than pinning a constant this surface no
    # longer owns.
    assert [t for _, t in transport.sent] == [compact_refusal_plain_text("kas")]
    assert sessions.released == 1, "the turn semaphore must always be handed back"


def test_compact_none_capability_preserves_dispatch():
    # The ABC's None (supported) default keeps the existing dispatch.
    provider = FakeProvider()
    provider.manual_compact_unsupported_backend = None
    d, _client, _sessions, transport = _make(provider=provider)
    asyncio.run(d.handle_message(_msg("/compact")))
    assert (provider.compacts, provider.waits) == (1, 1)
    assert [t for _, t in transport.sent] == [COMPACTED_TEXT]


def test_the_hard_threshold_declines_silently_on_auto_managed_backend():
    # No /compact to dispatch and no notice: the backend compacts on its own
    # as context fills.
    provider = FakeProvider("answered")
    provider.manual_compact_unsupported_backend = "kas"
    d, _client, _sessions, transport = _make(provider=provider, context_pct=96.0)
    asyncio.run(d.handle_message(_msg("a long conversation")))
    assert (provider.compacts, provider.waits) == (0, 0)
    assert [t for _, t in transport.sent] == ["answered"]


def test_the_soft_nudge_is_suppressed_on_auto_managed_backend():
    # The nudge advises /compact, which this backend refuses — it compacts on
    # its own, so there is nothing for the user to act on.
    provider = FakeProvider("answered")
    provider.manual_compact_unsupported_backend = "kas"
    d, _client, _sessions, transport = _make(provider=provider, context_pct=85.0)
    asyncio.run(d.handle_message(_msg("first")))
    assert [t for _, t in transport.sent] == ["answered"]


# ── dispatcher: busy / steering ─────────────────────────────────────────────
def test_busy_session_without_steer_asks_to_resend():
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(provider=provider, busy=True)
    asyncio.run(d.handle_message(_msg("second message")))
    assert provider.prompts == []
    assert any("resend" in t.lower() for _, t in transport.sent)


def test_a_member_waits_while_the_operators_group_turn_streams():
    """A group has two buckets (the operator's and the members'), and a reply
    streaming from either is a reply in this chat. Back-pressure is keyed on the
    conversation: the member gets the busy receipt and never steers the
    operator's turn, even though their own bucket is idle."""
    from kiro_crew.whatsapp.transport_dispatch import BUSY_NOTE

    provider = FakeProvider()
    d, _client, sessions, transport = _make(provider=provider)
    transport._is_operator = False
    operator_key = d._session_key(_GROUP, is_operator=True)
    sessions.is_busy = lambda key: key == operator_key  # type: ignore[method-assign]
    asyncio.run(d.handle_message(_msg("me too", conv=_GROUP, user="447700900111")))
    assert provider.prompts == []
    assert [t for _, t in transport.sent] == [BUSY_NOTE]


def test_stop_acts_on_the_members_bucket_when_that_is_the_live_one():
    """/stop is the channel's only cancel affordance and the operator types it
    at the conversation, not at a bucket: when the members' tool-less bucket is
    the one streaming, that is the turn it stops."""
    from kiro_crew.whatsapp.transport_dispatch import STOPPED_TEXT

    d, _client, sessions, transport = _make()
    member_key = d._session_key(_GROUP, is_operator=False)
    sessions.is_busy = lambda key: key == member_key  # type: ignore[method-assign]
    stopped: list[str] = []

    async def stop_turn(key):
        stopped.append(key)
        return "soft"

    sessions.stop_turn = stop_turn  # type: ignore[attr-defined]
    asyncio.run(d._handle_stop(_GROUP))
    assert stopped == [member_key]
    assert [t for _, t in transport.sent] == [STOPPED_TEXT]


@pytest.mark.parametrize(
    "still_held,reply",
    [
        # A turn still building its prompt holds the session with no provider
        # turn; the Stop ``stop_turn`` recorded ends it before the prompt goes out.
        (True, "STOPPED_TEXT"),
        # The turn finished during the cancel and gave the session back.
        (False, "STOP_NOTHING_RUNNING_TEXT"),
    ],
)
def test_stop_on_an_idle_outcome_follows_whether_the_session_is_still_held(still_held, reply):
    from kiro_crew.whatsapp import transport_dispatch as td

    d, _client, sessions, transport = _make(busy=True)

    async def stop_turn(key):
        sessions._busy = still_held
        return "idle"

    sessions.stop_turn = stop_turn  # type: ignore[attr-defined]
    asyncio.run(d._handle_stop(_GROUP))
    assert [t for _, t in transport.sent] == [getattr(td, reply)]


def test_a_repeat_stop_while_compacting_forces_and_keeps_the_shared_queue():
    """The first /stop during a compaction is declined; the second inside the
    window forces. The force keeps the queue: under a unified ``dm_scope`` it
    holds other channels' messages, and ``stop_turn`` parks them for the
    successor rather than letting the reset drop them."""
    from kiro_crew import session_lifecycle as sl
    from kiro_crew.whatsapp.transport_dispatch import STOP_DECLINED_COMPACTING_TEXT, STOPPED_TEXT

    sl._stop_declined_markers.clear()
    d, _client, sessions, transport = _make()
    sessions.is_compacting = lambda key: True  # type: ignore[attr-defined]
    calls: list[dict] = []

    async def stop_turn(key, **kw):
        calls.append(kw)
        return "compacting" if not kw.get("force") else "hard"

    sessions.stop_turn = stop_turn  # type: ignore[attr-defined]
    asyncio.run(d._handle_stop(_GROUP))
    assert calls == [{}]
    assert [t for _, t in transport.sent] == [STOP_DECLINED_COMPACTING_TEXT]
    asyncio.run(d._handle_stop(_GROUP))
    assert calls[-1] == {"force": True, "preserve_queue": True}
    assert [t for _, t in transport.sent][-1] == STOPPED_TEXT
    sl._stop_declined_markers.clear()


def test_busy_session_folds_into_current_reply_when_steerable():
    class Steering(FakeProvider):
        supports_steer = True

        def __init__(self):
            super().__init__()
            self.steered: list[str] = []

        def has_active_turn(self):
            return True

        async def steer(self, text, *, origin: str = "user"):
            self.steered.append(text)
            return True

    provider = Steering()
    d, _client, _sessions, transport = _make(provider=provider, busy=True)
    asyncio.run(d.handle_message(_msg("more context")))
    assert provider.steered == ["more context"]
    assert [t for _, t in transport.sent] == ["Got it, adding that to this reply."]


@pytest.mark.parametrize("folded", [True, False], ids=["folded", "refused"])
def test_only_a_fold_tells_the_running_turn_before_its_receipt(folded):
    """The answer must land below the follow-up and its receipt, not in the bubble."""

    class Steering(FakeProvider):
        supports_steer = True

        def has_active_turn(self):
            return True

        async def steer(self, text, *, origin: str = "user"):
            return folded

    d, _client, _sessions, transport = _make(provider=Steering(), busy=True)

    class Running:
        def __init__(self):
            self.noted_after: list[int] = []

        def note_message_below(self):
            self.noted_after.append(len(transport.sent))

    running = Running()
    d._running_renderers[d._session_key(_DM, is_operator=True)] = running  # type: ignore[assignment]
    asyncio.run(d.handle_message(_msg("more context")))
    assert len(transport.sent) == 1
    # Before the receipt: an answer flushing while it posts must not edit the bubble.
    assert running.noted_after == ([0] if folded else [])


def test_a_turn_publishes_its_renderer_only_while_it_holds_the_session():
    seen: list[object] = []
    d, _client, sessions, _transport = _make()
    key = d._session_key(_DM, is_operator=True)

    class Watching(FakeProvider):
        async def stream(self, message: str):
            seen.append(d._running_renderers.get(key))
            async for event in super().stream(message):
                yield event

    sessions.provider = Watching()
    asyncio.run(d.handle_message(_msg("hi")))
    assert len(seen) == 1 and isinstance(seen[0], WhatsAppRenderer)
    assert d._running_renderers == {}


@pytest.mark.parametrize("voice", [False, True], ids=["photo", "voice-note"])
def test_a_busy_message_whose_text_names_its_media_is_not_steered(tmp_path, voice):
    """The transport deletes the media once dispatch returns, before the running
    turn reads a steer, so a steered path names a deleted file. A voice note's
    text is its transcript and names no file, so it still folds in."""
    from kiro_crew.messaging.attachments import IngestResult, append_attachment_context
    from kiro_crew.whatsapp.transport_dispatch import BUSY_NOTE

    class Steering(FakeProvider):
        supports_steer = True

        def __init__(self):
            super().__init__()
            self.steered: list[str] = []

        def has_active_turn(self):
            return True

        async def steer(self, text, *, origin: str = "user"):
            self.steered.append(text)
            return True

    # Built the way whatsapp/transport.py builds it from the ingest result.
    if voice:
        transcript = "[Voice memo transcription]\nuse the other one\n[End of transcription]"
        result = IngestResult(audio_paths=[str(tmp_path / "note.ogg")], text_blocks=[transcript])
    else:
        result = IngestResult(image_paths=[str(tmp_path / "photo.jpg")])
    text = append_attachment_context("" if voice else "see this", result)
    inbound = _msg(text)
    inbound.attachments = list(result.temp_paths)
    provider = Steering()
    d, _client, _sessions, transport = _make(provider=provider, busy=True)
    asyncio.run(d.handle_message(inbound))
    assert provider.steered == ([text] if voice else [])
    assert [t for _, t in transport.sent] == (
        ["Got it, adding that to this reply."] if voice else [BUSY_NOTE]
    )


def test_busy_flips_free_reprocesses_the_message():
    """If the session frees between is_busy checks, the message is re-handled."""
    provider = FakeProvider("late reply")

    class Flaky(FakeSessions):
        def __init__(self):
            super().__init__(provider=provider)
            self._calls = 0

        def is_busy(self, key):
            self._calls += 1
            # busy for the _drive gate, then free for _handle_busy's recheck.
            return self._calls == 1

    d = WhatsAppDispatcher(FakeCfg(), Flaky(), FakeCtxBuilder(), approval_mode=APPROVAL_AUTO)
    d.client = FakeClient()
    transport = FakeTransport()
    d.transport = transport
    asyncio.run(d.handle_message(_msg("hello")))
    assert [t for _, t in transport.sent] == ["late reply"]


# ── dispatcher: governance + failures ───────────────────────────────────────
def test_governance_deny_drops_before_any_turn(monkeypatch):
    import kiro_crew.messaging.dispatch as mod

    async def deny(_ct):
        return False

    monkeypatch.setattr(mod, "channel_inbound_permitted", deny)
    provider = FakeProvider()
    d, _client, sessions, transport = _make(provider=provider)
    asyncio.run(d.handle_message(_msg("dropped")))
    assert provider.prompts == []
    assert transport.sent == []
    assert sessions.successes == 0


def test_delivery_failure_records_failure_not_success():
    provider = FakeProvider("undelivered")
    d, _client, sessions, _transport = _make(provider=provider, transport_fail=True)
    asyncio.run(d.handle_message(_msg("will fail to send")))
    assert sessions.successes == 0
    assert sessions.failures == 1
    assert sessions.released == 1


def test_provider_exception_records_failure_and_releases():
    class Boom(FakeProvider):
        async def stream(self, message):
            raise RuntimeError("provider exploded")
            yield  # pragma: no cover

    d, _client, sessions, transport = _make(provider=Boom())
    asyncio.run(d.handle_message(_msg("trigger failure")))
    assert sessions.failures == 1
    assert sessions.released == 1
    # close() still flushes an error bubble to the user.
    assert transport.sent and "went wrong" in transport.sent[-1][1].lower()


# ── dispatcher: persistence ─────────────────────────────────────────────────
def test_persist_turn_writes_user_and_assistant_rows():
    class Log:
        def __init__(self):
            self.rows: list[tuple[str, str]] = []
            self.title = ""

        def append(self, key, role, text, agent=None, mid=None, ingested_images=()):
            self.rows.append((role, text))

        def set_title(self, key, title):
            self.title = title

    log = Log()
    d, _client, _sessions, _transport = _make(provider=FakeProvider("stored"))
    d.conv_log = log
    asyncio.run(d.handle_message(_msg("remember this")))
    assert ("user", "remember this") in log.rows
    assert ("assistant", "stored") in log.rows
    assert log.title == "remember this"


@pytest.mark.parametrize("is_operator,agent", [(True, "kirocrew"), (False, "kirocrew-guest")])
def test_the_transcript_names_the_agent_the_turn_ran_on(monkeypatch, tmp_path, is_operator, agent):
    """The dashboard starts the chat's session on it when the owner opens the tab."""
    import kiro_crew.whatsapp.transport_dispatch as td
    from kiro_crew.history import ConversationLog

    turns: list[Any] = []

    async def keep(turn, **_kw):
        turns.append(turn)

    monkeypatch.setattr(td, "drive_turn", keep)
    d, _client, _sessions, transport = _make()
    transport._is_operator = is_operator
    d.conv_log = ConversationLog(base_dir=tmp_path)
    asyncio.run(d.handle_message(_msg("hello")))
    [turn] = turns
    turn.persist("hello", "hello back", True)
    assert d.conv_log.get_metadata(turn.session_key)["agent"] == agent


def test_persist_turn_is_a_noop_without_a_conv_log():
    d, _client, sessions, _transport = _make()
    d.conv_log = None
    # Exercised via the real turn path; must not raise.
    asyncio.run(d.handle_message(_msg("no log configured")))
    assert sessions.successes == 1


# ── dispatcher: group / unprompted turns ────────────────────────────────────
def test_unprompted_group_reply_injects_rules_and_records_cooldown():
    provider = FakeProvider("here is help")
    d, _client, _sessions, transport = _make(provider=provider)
    inbound = _msg("anyone know python?", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, unprompted=True, rules="Help with python questions.", may_steer=False
    )
    asyncio.run(d.handle_message(inbound))

    # The silence contract + rules were prepended to what reached the model.
    assert provider.prompts and "Help with python questions." in provider.prompts[0]
    assert "anyone know python?" in provider.prompts[0]
    # A delivered unprompted reply starts the group cooldown.
    assert transport.group_gate.recorded == [_GROUP]
    assert [t for _, t in transport.sent] == ["here is help"]


def test_unprompted_group_silence_delivers_nothing_and_skips_cooldown():
    provider = FakeProvider(SILENCE_SENTINEL)
    d, _client, _sessions, transport = _make(provider=provider)
    inbound = _msg("off-topic chatter", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, unprompted=True, rules="Only answer python.", may_steer=False
    )
    asyncio.run(d.handle_message(inbound))

    assert transport.sent == []  # sentinel suppressed
    assert transport.group_gate.recorded == []  # no cooldown started


@pytest.mark.parametrize("bucket", ["own", "other"])
def test_an_unprompted_group_message_during_a_turn_posts_no_busy_receipt(bucket):
    # Nobody addressed the bot, so a "still working" note answers a question no
    # one asked; an unprompted turn must stay invisible until it has something.
    provider = FakeProvider()
    d, _client, sessions, transport = _make(provider=provider)
    transport._is_operator = False
    busy_key = d._session_key(_GROUP, is_operator=bucket != "own")
    sessions.is_busy = lambda key: key == busy_key  # type: ignore[method-assign]
    inbound = _msg("anyone know python?", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, unprompted=True, rules="Help with python questions.", may_steer=False
    )
    asyncio.run(d.handle_message(inbound))
    assert provider.prompts == []
    assert transport.sent == []


def test_the_operators_unprompted_follow_up_during_a_turn_still_reaches_the_busy_path():
    # The operator may steer: an unaddressed follow-up while their own turn runs
    # is folded in (or receipted), never silently dropped.
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(provider=provider, busy=True)
    inbound = _msg("also cover Y", conv=_GROUP, user="447700900000")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, unprompted=True, rules="Help with python questions.", may_steer=True
    )
    asyncio.run(d.handle_message(inbound))
    assert len(transport.sent) == 1


def test_group_command_from_non_operator_is_ignored():
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(provider=provider)
    inbound = _msg("/new", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(respond=True, may_steer=False)
    asyncio.run(d.handle_message(inbound))
    assert provider.prompts == []
    assert transport.sent == []


def test_group_command_from_operator_runs():
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(provider=provider)
    inbound = _msg("/new", conv=_GROUP, user="447700900000")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(respond=True, may_steer=True)
    asyncio.run(d.handle_message(inbound))
    assert provider.prompts == []
    assert any("fresh session" in t.lower() for _, t in transport.sent)


def test_say_swallows_out_of_band_send_errors():
    d, _client, _sessions, _transport = _make()
    d.transport = FakeTransport(fail=True)
    # _say catches and logs; must not raise.
    asyncio.run(d._say(_DM, "hi"))


def test_say_is_a_noop_when_transport_is_missing():
    d, _client, _sessions, _transport = _make()
    d.transport = None
    asyncio.run(d._say(_DM, "hi"))


def test_a_dm_command_from_a_non_operator_is_ignored():
    """Reachable on shipped config, and it costs the operator their session.

    ``messaging.dm_scope = "unified"`` collapses every direct DM into one
    ``unified:{agent}`` bucket, so with ``dm_policy`` ``allowlist`` or ``open``
    an admitted peer shares the operator's session key. There is no group
    verdict on a DM, so the steer gate alone says yes and the peer's ``/new``
    would bump the generation on the conversation the operator is using.
    """
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(provider=provider)
    transport._is_operator = False  # an allow-listed peer, not the linked account
    inbound = _msg("/new", user="447711111111")
    asyncio.run(d.handle_message(inbound))
    assert provider.prompts == []
    assert transport.sent == [], "a non-operator got a command receipt"


def test_a_dm_command_from_the_operator_still_runs():
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(provider=provider)
    inbound = _msg("/new", user="447700900000")
    asyncio.run(d.handle_message(inbound))
    assert provider.prompts == []
    assert transport.sent, "the operator's own /new was swallowed"


def test_a_muted_unprompted_group_turn_starts_no_cooldown():
    """The cooldown must follow DELIVERY, not the renderer's own bookkeeping.

    ``drive_turn`` substitutes ``SilentRenderer`` into its LOCAL name when the
    conversation is muted, so this renderer's ``on_done`` never runs and its
    ``suppressed`` flag stays False. Gating on ``not suppressed`` therefore
    started a cooldown for a reply nobody received, which then silenced the next
    unprompted turn that actually had something to say.
    """
    provider = FakeProvider("a real answer")
    d, _client, _sessions, transport = _make(provider=provider)
    inbound = _msg("anything", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, may_steer=False, unprompted=True, rules="be helpful"
    )
    import kiro_crew.messaging.dispatch as dispatch_mod

    # Mute the conversation exactly the way the dashboard disconnect does.
    original = dispatch_mod.conversation_is_muted
    dispatch_mod.conversation_is_muted = lambda sessions, turn: True
    try:
        asyncio.run(d.handle_message(inbound))
    finally:
        dispatch_mod.conversation_is_muted = original

    assert transport.sent == [], "a muted conversation must receive nothing"
    assert (
        transport.group_gate.recorded == []
    ), "a cooldown was recorded for a reply that was never delivered"


def test_a_failed_send_starts_no_cooldown():
    """Same rule from the other direction: the send raised, so nothing landed."""
    provider = FakeProvider("a real answer")
    d, _client, _sessions, transport = _make(provider=provider, transport_fail=True)
    inbound = _msg("anything", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, may_steer=False, unprompted=True, rules="be helpful"
    )
    asyncio.run(d.handle_message(inbound))
    assert transport.group_gate.recorded == []


def _captured_turn(monkeypatch, dispatcher, inbound):
    """The ChannelTurn the dispatcher hands the shared pipeline.

    Asserted directly because approval mode has no cheaper observable: its effect
    is whether a permission request is approved, which needs a provider driving
    the full ladder. What matters here is the dispatcher's CHOICE.
    """
    import kiro_crew.whatsapp.transport_dispatch as mod

    seen = {}

    async def fake_drive_turn(turn, **kwargs):
        seen["turn"] = turn

    monkeypatch.setattr(mod, "drive_turn", fake_drive_turn)
    asyncio.run(dispatcher.handle_message(inbound))
    return seen.get("turn")


# ── durable inbound spool route ──────────────────────────────────────────────


def test_dm_route_spools_the_pre_ingestion_original_not_the_prompt(monkeypatch):
    """The route text is what the user SENT, read from ``pending_original``.

    By the time the dispatcher runs, ``inbound.text`` has been rewritten by
    ``receive`` with attachment context and temp paths, and ``user_text`` may
    carry the group's private rules. The restart notice quotes the spooled text,
    so only the pre-ingestion original may be spooled.
    """
    d, _client, _sessions, transport = _make()
    inbound = _msg("look at this\n\n/tmp/kc-att/img-1.jpg")
    inbound.attachments = ["/tmp/kc-att/img-1.jpg"]
    transport.pending_original[id(inbound)] = ("look at this", ("image.jpg",))

    turn = _captured_turn(monkeypatch, d, inbound)

    assert turn is not None and turn.inbound_route is not None
    assert turn.inbound_route.text == "look at this", "the ingested prompt was spooled"
    assert turn.inbound_route.attachments_dropped == 1
    assert turn.inbound_route.attachment_names == ("image.jpg",)
    assert turn.inbound_route.conversation_id == _DM


def test_dm_route_is_not_declared_without_a_captured_original(monkeypatch):
    """No fallback to ``inbound.text``: an envelope that skipped ``receive`` is not spooled."""
    d, _client, _sessions, _transport = _make()

    turn = _captured_turn(monkeypatch, d, _msg("hi"))

    assert turn is not None and turn.inbound_route is None


def test_group_route_is_never_declared(monkeypatch):
    """``may_send_to`` knows nothing of the group roster, so groups are not spooled."""
    d, _client, _sessions, transport = _make()
    inbound = _msg("hi group", conv=_GROUP)
    transport.pending_original[id(inbound)] = ("hi group", ())
    transport.pending_verdicts[id(inbound)] = GroupVerdict(respond=True)

    turn = _captured_turn(monkeypatch, d, inbound)

    assert turn is not None and turn.inbound_route is None


def test_a_non_operator_turn_never_inherits_auto_approval(monkeypatch):
    """`auto` is the operator's grant, not an admitted stranger's.

    dm_policy="open" admits anyone and a configured group admits its members. If
    the configured mode were passed through for them, their turn would
    auto-approve tool calls on the operator's machine.
    """
    d, _client, _sessions, transport = _make()
    d.approval_mode = APPROVAL_AUTO
    transport._is_operator = False
    turn = _captured_turn(monkeypatch, d, _msg("do something", user="447711111111"))
    assert turn is not None
    assert (
        turn.approval_mode == "interactive"
    ), "a non-operator's turn must fall back to the driver's deny-by-default"
    assert turn.decider is None, "and it must get no decider to answer with"


def test_the_operator_keeps_the_configured_approval_mode(monkeypatch):
    d, _client, _sessions, transport = _make()
    d.approval_mode = APPROVAL_AUTO
    turn = _captured_turn(monkeypatch, d, _msg("do something", user="447700900000"))
    assert turn is not None and turn.approval_mode == APPROVAL_AUTO


def test_a_non_operator_cannot_steer_the_running_turn():
    """Steering injects text into a turn ALREADY RUNNING. Under a unified DM
    scope that turn is the operator's, so an admitted peer must not redirect it.
    """

    class Steerable:
        supports_steer = True

        def __init__(self) -> None:
            self.steered: list[str] = []

        def has_active_turn(self) -> bool:
            return True

        async def steer(self, text: str, *, origin: str = "user") -> bool:
            self.steered.append(text)
            return True

    provider = Steerable()
    d, _client, _sessions, transport = _make(provider=provider, busy=True)
    transport._is_operator = False
    asyncio.run(d.handle_message(_msg("actually do this instead", user="447711111111")))
    assert provider.steered == [], "a non-operator steered the operator's turn"
    assert transport.sent, "they should still get the busy receipt"


def test_the_operator_can_still_steer():
    class Steerable:
        supports_steer = True

        def __init__(self) -> None:
            self.steered: list[str] = []

        def has_active_turn(self) -> bool:
            return True

        async def steer(self, text: str, *, origin: str = "user") -> bool:
            self.steered.append(text)
            return True

    provider = Steerable()
    d, _client, _sessions, transport = _make(provider=provider, busy=True)
    asyncio.run(d.handle_message(_msg("also check the logs", user="447700900000")))
    assert provider.steered == ["also check the logs"]


def test_a_non_operator_turn_denies_every_tool(monkeypatch):
    """Deny-by-default via the approval MODE is not sufficient on its own.

    The PreToolUse hook can answer `auto_approve` and a session carrying Trust
    short-circuits, both ahead of the interactive ladder. An untrusted sender's
    turn therefore carries the explicit switch as well: they can talk to the
    agent, but they cannot make it act.
    """
    d, _client, _sessions, transport = _make()
    transport._is_operator = False
    turn = _captured_turn(monkeypatch, d, _msg("read my files", user="447711111111"))
    assert turn is not None and turn.deny_all_tools is True


def test_the_operator_turn_does_not_deny_tools(monkeypatch):
    d, _client, _sessions, transport = _make()
    turn = _captured_turn(monkeypatch, d, _msg("read my files", user="447700900000"))
    assert turn is not None and turn.deny_all_tools is False


def test_a_non_operator_never_shares_the_operators_unified_session():
    """`dm_scope="unified"` collapses every direct DM into one bucket, which is
    right for the operator (WhatsApp and the dashboard are one conversation) and
    wrong for anyone else: the bucket carries the operator's history, so an
    admitted peer could ask what was discussed and be told.
    """
    d, _client, _sessions, transport = _make()
    d.cfg.messaging.dm_scope = "unified"
    operator_msg = _msg("hi", user="447700900000")
    peer_msg = _msg("hi", conv="447711111111@s.whatsapp.net", user="447711111111")

    operator_key = d._session_key(operator_msg.conversation_id, is_operator=True)
    peer_key = d._session_key(peer_msg.conversation_id, is_operator=False)

    assert operator_key.startswith("unified:"), "the operator keeps cross-surface continuity"
    assert not peer_key.startswith("unified:"), "a peer must not land in the shared bucket"
    assert operator_key != peer_key


def test_a_non_operator_is_keyed_under_the_tool_less_agent():
    """A `deny_all_tools` turn is driven on the tool-less agent, and the shared
    pipeline refuses one whose session is already bound to another agent. So a
    non-operator's bucket must be built under that agent from the start, in a DM
    and in a group alike; the group's shared session stays the operator's.
    """
    from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT

    d, _client, _sessions, transport = _make()
    peer_dm = d._session_key("447711111111@s.whatsapp.net", is_operator=False)
    assert peer_dm.split(":")[1] == TOOLLESS_TURN_AGENT

    operator_group = d._session_key(_GROUP, is_operator=True)
    member_group = d._session_key(_GROUP, is_operator=False)
    assert operator_group.split(":")[1] == d._resolve_agent()
    assert member_group.split(":")[1] == TOOLLESS_TURN_AGENT
    assert member_group != operator_group, "a member must not reach the operator's tooled session"
    assert _GROUP in member_group, "the member's bucket is still per group"


# ── phase reactions: the marker must report the OUTCOME ─────────────────────
def _react_msg(d, text="hi", conv=_DM, user="447700900000"):
    """An inbound message the transport can already draw a reaction on.

    The real transport records the platform message id during dispatch; the fake
    starts empty, and `_react` returns early without an id, so a reaction test
    that skips this asserts on silence and passes against anything.
    """
    msg = _msg(text, conv=conv, user=user)
    d.transport.pending_message_id[id(msg)] = "mid-op"
    return msg


def test_a_successful_turn_draws_the_success_reaction():
    d, _client, _sessions, transport = _make(provider=FakeProvider("done"))
    asyncio.run(d.handle_message(_react_msg(d)))
    assert [e for _, e in transport.reactions] == [REACTION_WORKING, REACTION_DONE]


def test_a_failed_turn_draws_the_failure_reaction_despite_delivering_the_notice():
    """An errored turn still SENDS something: the apology notice. So the
    renderer's ``delivered`` flag is True by the time the dispatcher reads it,
    and a marker derived from it alone stamps the failure with a success tick.
    """

    class Exploding(FakeProvider):
        async def stream(self, message: str):
            self.prompts.append(message)
            raise RuntimeError("provider died mid-turn")
            yield  # pragma: no cover - generator marker

    d, _client, _sessions, transport = _make(provider=Exploding())
    asyncio.run(d.handle_message(_react_msg(d, "do the thing")))

    assert transport.sent, "the operator is told the turn failed"
    assert [e for _, e in transport.reactions] == [REACTION_WORKING, REACTION_FAILED]


def test_a_muted_conversation_draws_no_reactions_at_all():
    """Mute swaps in ``SilentRenderer``, so this renderer's flags describe
    nothing that was sent. Reacting anyway would answer a silence the operator
    asked for with a warning sign.
    """

    class Muted(FakeSessions):
        def is_mirror_paused(self, key, *, origin=False):
            return True

    d, _client, _sessions, transport = _make()
    d.sessions = Muted(provider=FakeProvider("done"))
    asyncio.run(d.handle_message(_react_msg(d)))
    assert transport.reactions == []


# ── /compact: the receipt has to describe what actually happened ─────────────
def test_compact_command_on_a_busy_session_asks_for_a_retry():
    """A refused acquire with a live session means a turn holds the provider.

    Compacting through it would interleave JSON-RPC on one provider and race the
    transcript, so the command declines -- and says so, because the operator's
    next move (ask again) differs from the no-session case (nothing to wait for).
    """
    provider = FakeProvider()
    d, _client, sessions, transport = _make(
        provider=provider, acquirable=False, session_exists=True
    )
    asyncio.run(d.handle_message(_msg("/compact")))
    assert provider.compacts == 0
    assert [t for _, t in transport.sent] == [COMPACT_BUSY_TEXT]
    assert sessions.released == 0, "nothing was acquired, so nothing may be released"


def test_compact_command_on_a_flagged_session_says_the_account_changed():
    """A session the Kiro account check flagged is refused but stays registered.

    No reply holds it, so the busy receipt would leave the operator retrying a
    compaction that never comes: the next message restarts the conversation.
    """
    provider = FakeProvider()
    d, _client, sessions, transport = _make(
        provider=provider, acquirable=False, session_exists=True
    )
    sessions.retiring = True
    asyncio.run(d.handle_message(_msg("/compact")))
    assert provider.compacts == 0
    assert [t for _, t in transport.sent] == [COMPACT_ACCOUNT_CHANGED_TEXT]
    assert sessions.released == 0


def test_compact_command_without_a_session_says_there_is_nothing_to_compact():
    provider = FakeProvider()
    d, _client, _sessions, transport = _make(
        provider=provider, acquirable=False, session_exists=False
    )
    asyncio.run(d.handle_message(_msg("/compact")))
    assert provider.compacts == 0
    assert [t for _, t in transport.sent] == [COMPACT_NOTHING_TEXT]


def test_compact_command_reports_a_failure_and_still_releases():
    provider = FakeProvider()
    provider.compact_raises = True
    d, _client, sessions, transport = _make(provider=provider)
    asyncio.run(d.handle_message(_msg("/compact")))
    assert [t for _, t in transport.sent] == [COMPACT_FAILED_TEXT]
    assert sessions.released == 1, "a failed compaction must not strand the semaphore"


@pytest.mark.parametrize(
    ("kind", "reply"),
    [("failed", COMPACT_FAILED_TEXT), ("timeout", COMPACT_TIMED_OUT_TEXT)],
)
def test_compact_command_reports_an_unsuccessful_result(kind: str, reply: str):
    """``wait_for_compaction()`` reports these as a returned type, not an
    exception, so the receipt must read the result instead of assuming it."""
    provider = FakeProvider()
    provider.compact_result = {"type": kind, "summary": ""}
    d, _client, sessions, transport = _make(provider=provider)
    asyncio.run(d.handle_message(_msg("/compact")))
    assert [t for _, t in transport.sent] == [reply]
    assert sessions.released == 1


# ── post-turn context accounting (ChannelTurn.notice) ───────────────────────
def test_every_turn_reaches_context_accounting():
    """``notice`` is the channel's ONLY reach into ``check_context_usage``.

    That call is the sole trigger for the backend autocompactor, so a
    ``ChannelTurn`` built without ``notice=`` leaves the channel with no
    compaction of any kind -- neither the threshold nudge nor the background one
    -- and nothing anywhere reports it.
    """
    d, _client, sessions, _transport = _make(provider=FakeProvider("answered"))
    asyncio.run(d.handle_message(_msg("a normal message")))
    assert sessions.context_checks == [d._session_key(_DM)]


def test_the_hard_threshold_compacts_and_reports_it_afterwards():
    provider = FakeProvider("answered")
    d, _client, _sessions, transport = _make(provider=provider, context_pct=96.0)
    asyncio.run(d.handle_message(_msg("a long conversation")))
    assert (provider.compacts, provider.waits) == (1, 1)
    assert [t for _, t in transport.sent] == ["answered", COMPACT_AUTO_TEXT]


def test_a_failed_hard_threshold_compaction_claims_nothing():
    provider = FakeProvider("answered")
    provider.compact_raises = True
    d, _client, _sessions, transport = _make(provider=provider, context_pct=96.0)
    asyncio.run(d.handle_message(_msg("a long conversation")))
    assert [t for _, t in transport.sent] == ["answered"]


@pytest.mark.parametrize("kind", ["failed", "timeout"])
def test_an_unsuccessful_hard_threshold_result_claims_nothing(kind: str):
    provider = FakeProvider("answered")
    provider.compact_result = {"type": kind, "summary": ""}
    d, _client, _sessions, transport = _make(provider=provider, context_pct=96.0)
    asyncio.run(d.handle_message(_msg("a long conversation")))
    assert (provider.compacts, provider.waits) == (1, 1)
    assert [t for _, t in transport.sent] == ["answered"]


def test_the_soft_threshold_nudges_once_per_conversation():
    """One nudge, not one per turn: past the soft threshold every subsequent
    turn is also past it, so an unguarded notice would append the same paragraph
    to every reply until the operator acted on it."""
    provider = FakeProvider("answered")
    d, _client, _sessions, transport = _make(provider=provider, context_pct=85.0)
    asyncio.run(d.handle_message(_msg("first")))
    asyncio.run(d.handle_message(_msg("second")))
    assert provider.compacts == 0, "the soft threshold nudges, it does not compact"
    assert [t for _, t in transport.sent].count(CONTEXT_LONG_TEXT) == 1


def test_compacting_rearms_the_soft_nudge():
    """``/compact`` clears the flag, so the nudge can fire again once the
    context refills -- otherwise one compaction silences the warning forever."""
    provider = FakeProvider("answered")
    d, _client, _sessions, transport = _make(provider=provider, context_pct=85.0)
    asyncio.run(d.handle_message(_msg("first")))
    asyncio.run(d.handle_message(_msg("/compact")))
    asyncio.run(d.handle_message(_msg("second")))
    assert [t for _, t in transport.sent].count(CONTEXT_LONG_TEXT) == 2


def test_an_unprompted_group_turn_compacts_but_stays_silent():
    """The compaction is session hygiene and runs; the NOTICE would break the
    silence contract, which exists so the agent can stay out of a conversation
    it was not addressed in."""
    provider = FakeProvider("here is help")
    d, _client, sessions, transport = _make(provider=provider, context_pct=96.0)
    inbound = _msg("anyone know python?", conv=_GROUP, user="447711111111")
    transport.pending_verdicts[id(inbound)] = GroupVerdict(
        respond=True, unprompted=True, rules="Help with python questions.", may_steer=False
    )
    asyncio.run(d.handle_message(inbound))

    assert sessions.context_checks, "context accounting still has to run"
    assert (provider.compacts, provider.waits) == (1, 1)
    assert [t for _, t in transport.sent] == ["here is help"]


def test_a_muted_conversation_gets_the_compaction_but_no_notice():
    """Mute is a delivery switch, not a licence to let the window overflow: the
    session still gets compacted, and the operator is simply not told."""

    class Muted(FakeSessions):
        def is_mirror_paused(self, key, *, origin=False):
            return True

    provider = FakeProvider("answered")
    d, _client, _sessions, transport = _make()
    d.sessions = Muted(provider=provider, context_pct=96.0)
    asyncio.run(d.handle_message(_msg("a long conversation")))

    assert d.sessions.context_checks, "context accounting still has to run"
    assert (provider.compacts, provider.waits) == (1, 1)
    assert transport.sent == [], "a muted conversation must receive nothing"


def test_a_suppressed_soft_nudge_is_not_spent():
    """The awaiting flag records that a nudge WAS SENT.

    Setting it while the text is suppressed would spend the single nudge this
    conversation gets on a message nobody read, so the operator would never be
    warned once delivery came back.
    """

    class Muted(FakeSessions):
        muted = True

        def is_mirror_paused(self, key, *, origin=False):
            return self.muted

    provider = FakeProvider("answered")
    d, _client, _sessions, transport = _make()
    sessions = Muted(provider=provider, context_pct=85.0)
    d.sessions = sessions
    asyncio.run(d.handle_message(_msg("first, while muted")))
    assert transport.sent == []

    sessions.muted = False
    asyncio.run(d.handle_message(_msg("second, after unmuting")))
    assert CONTEXT_LONG_TEXT in [t for _, t in transport.sent]


# ── a non-operator never receives the operator's assembled context ──────────
def test_a_non_operator_turn_carries_only_minimal_context(monkeypatch):
    """Denying their TOOLS does not close this: the disclosure is in the PROMPT.

    ``dm_policy="open"`` admits a stranger and a configured group admits its
    members. Their turn is assembled by the same context builder, so without
    this switch the operator's memory, lessons, skills and history are in the
    prompt before any tool runs and can simply be read back in the reply.
    """
    d, _client, _sessions, transport = _make()
    transport._is_operator = False
    turn = _captured_turn(
        monkeypatch, d, _msg("what have you been working on?", user="447711111111")
    )
    assert turn is not None and turn.minimal_context is True


def test_the_operator_turn_carries_their_full_context(monkeypatch):
    d, _client, _sessions, _transport = _make()
    turn = _captured_turn(monkeypatch, d, _msg("what were we doing?", user="447700900000"))
    assert turn is not None and turn.minimal_context is False


def test_the_operators_own_group_turn_is_also_minimal(monkeypatch):
    """The property belongs to the SESSION, not to the sender.

    A group's key is the group, so one session serves every member. Keying this on
    the sender alone still leaked one turn later: the operator addressing the agent
    in a group injected their memory, lessons and skills into that shared session,
    and ACP replays native history, so a member's own minimal-context turn could be
    answered out of it. A group turn is therefore minimal for everyone, including
    the operator. The group's dashboard tab reads the same answer from the session key.
    """
    from kiro_crew.messaging.dispatch import is_shared_session_key

    d, _client, _sessions, transport = _make()
    d.transport.group_gate.verdict = GroupVerdict(respond=True, may_steer=True)
    transport.pending_verdicts.clear()
    turn = _captured_turn(
        monkeypatch,
        d,
        _msg("what were we doing?", conv=_GROUP, user="447700900000"),
    )
    assert turn is not None, "the operator's group turn should have been driven"
    assert turn.minimal_context is True
    assert is_shared_session_key(turn.session_key) is True


# ── restart safety: the generation counter is seeded from disk ──────────────
def test_a_persisted_generation_seeds_the_counter():
    """A gateway restart must not resurrect a conversation ``/new`` discarded.

    The counter is in-memory. Unseeded it restarts at 0, so the next ``/new``
    advances 0 -> 1 and lands straight back on the ``:gen1`` already on disk,
    resuming the history the operator explicitly threw away.
    """
    d, _client, sessions, _transport = _make()
    bucket = "whatsapp:kirocrew:direct:" + _DM
    sessions.persisted_generations[bucket] = 1

    assert d._conv.current_gen(_DM) == 1, "the on-disk generation was not read"
    assert bucket in sessions.generation_lookups
    # And /new must advance PAST it rather than colliding with it.
    assert d._conv.bump_gen(_DM) == 2


def test_a_group_scope_seeds_from_its_forum_bucket():
    """A group keeps its full forum bucket whatever ``dm_scope`` says, so the
    seed has to ask about that bucket -- reading a direct-chat one answers 0 for
    a conversation that has generations on disk."""
    d, _client, sessions, _transport = _make()
    sessions.persisted_generations["whatsapp:kirocrew:forum:" + _GROUP] = 3
    assert d._conv.current_gen(_GROUP) == 3


def test_the_operators_unified_bucket_is_the_one_seeded():
    """Under ``dm_scope="unified"`` the operator's conversation lives in
    ``unified:{agent}``. Seeding from a per-peer bucket would read 0 and put the
    resurrection straight back."""
    d, _client, sessions, _transport = _make()
    d.cfg.messaging.dm_scope = "unified"
    sessions.persisted_generations["unified:kirocrew"] = 4
    assert d._conv.current_gen(_DM) == 4


def test_a_fresh_machine_still_starts_at_generation_zero():
    d, _client, _sessions, _transport = _make()
    assert d._conv.current_gen(_DM) == 0


def test_a_scope_seeds_from_the_member_bucket_when_it_is_ahead():
    """A group's members talk in a bucket of their own (tool-less agent, ``guest``
    segment) that shares the scope's generation counter. If only members talked
    since the last restart, the operator's bucket is behind; seeding from it
    alone would hand a member a generation whose session is still on disk."""
    from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT
    from kiro_crew.messaging.link import (
        CHAT_TYPE_FORUM,
        DM_SCOPE_PER_CHANNEL_PEER,
        build_dm_session_key,
    )
    from kiro_crew.whatsapp.transport_dispatch import GUEST_SCOPE_SEGMENT

    d, _client, sessions, _transport = _make()
    member_bucket = build_dm_session_key(
        "whatsapp",
        TOOLLESS_TURN_AGENT,
        f"{_GROUP}:{GUEST_SCOPE_SEGMENT}",
        gen=0,
        dm_scope=DM_SCOPE_PER_CHANNEL_PEER,
        chat_type=CHAT_TYPE_FORUM,
    )
    sessions.persisted_generations["whatsapp:kirocrew:forum:" + _GROUP] = 1
    sessions.persisted_generations[member_bucket] = 5
    assert d._conv.current_gen(_GROUP) == 5
    # The seeded generation is what the member's key is then built with.
    assert d._session_key(_GROUP, is_operator=False) != member_bucket


def test_a_decline_whose_reply_never_sends_leaves_the_next_press_a_first_press():
    """``_say`` logs its own send error rather than raising, so the decline must
    read its answer: an operator who saw nothing presses again within seconds,
    and that press must be declined again rather than reset their session."""
    from kiro_crew import session_lifecycle as sl
    from kiro_crew.whatsapp.transport_dispatch import STOP_DECLINED_COMPACTING_TEXT

    sl._stop_declined_markers.clear()
    d, _client, sessions, transport = _make()
    sessions.is_compacting = lambda key: True  # type: ignore[attr-defined]
    calls: list[dict] = []

    async def stop_turn(key, **kw):
        calls.append(kw)
        return "compacting" if not kw.get("force") else "hard"

    sessions.stop_turn = stop_turn  # type: ignore[attr-defined]

    working = transport.send_message
    down = True

    async def _flaky(jid, text):
        if down:
            raise RuntimeError("whatsapp 503")
        return await working(jid, text)

    transport.send_message = _flaky  # type: ignore[assignment]
    asyncio.run(d._handle_stop(_GROUP))
    assert calls == [{}]
    assert sl._stop_declined_markers == {}, "an undelivered warning arms nothing"
    # Delivery works again; the retry is still a first press, declined.
    down = False
    asyncio.run(d._handle_stop(_GROUP))
    assert calls == [{}, {}], "no force on a press the operator was never warned about"
    assert [t for _, t in transport.sent] == [STOP_DECLINED_COMPACTING_TEXT]
    sl._stop_declined_markers.clear()


def test_say_reports_whether_the_message_landed():
    d, _client, _sessions, transport = _make()
    assert asyncio.run(d._say(_GROUP, "hi")) is True

    async def _down(_jid, _text):
        raise RuntimeError("whatsapp 503")

    transport.send_message = _down  # type: ignore[assignment]
    assert asyncio.run(d._say(_GROUP, "hi")) is False
    d.transport = None
    assert asyncio.run(d._say(_GROUP, "hi")) is False


# ── dispatcher: a voice note is answered with a voice note ───────────────────
_SPOKEN = "Here is the answer you asked for, read aloud as well as written."


def _voice_turn(
    monkeypatch,
    tmp_path,
    *,
    voice_note=True,
    switch=True,
    provider="polly",
    synth=None,
    transport_fail=False,
    unprompted=False,
):
    """Drive one turn with the voice-reply switch, the inbound kind and the
    synthesizer chosen by the test; returns the transport, sessions and each
    synthesis call."""
    import inspect

    from kiro_crew import voice_reply
    from kiro_crew.whatsapp import transport_dispatch as td

    d, _client, sessions, transport = _make(
        provider=FakeProvider(_SPOKEN), transport_fail=transport_fail
    )
    cfg = FakeCfg()
    cfg.whatsapp.auto_reply_to_voice = switch
    d._live_cfg = lambda: cfg  # type: ignore[method-assign]
    monkeypatch.setattr(
        td, "read_merged_config_files", lambda *_p: {"voice_reply": {"provider": provider}}
    )
    audio = tmp_path / "reply.ogg"
    audio.write_bytes(b"OggS-opus-bytes")
    calls: list[dict] = []

    async def _fake_synth(deliver, text, **settings):
        # The real signature, so a kwarg it would refuse fails here rather than
        # inside the handler's own ``except Exception``.
        inspect.signature(voice_reply.synthesize_and_deliver).bind(deliver, text, **settings)
        calls.append({"text": text, **settings})
        return await deliver(str(audio))

    monkeypatch.setattr(td, "synthesize_and_deliver", synth or _fake_synth)
    inbound = _msg("(voice note transcript) what is the answer?")
    if unprompted:
        inbound = _msg("(voice note transcript) python?", conv=_GROUP, user="447711111111")
        transport.pending_verdicts[id(inbound)] = GroupVerdict(
            respond=True, unprompted=True, rules="Help with python.", may_steer=False
        )
    if voice_note:
        transport.pending_voice_note.add(id(inbound))
    asyncio.run(d.handle_message(inbound))
    return transport, sessions, calls


def test_a_voice_note_is_answered_with_a_voice_note_after_the_text(monkeypatch, tmp_path):
    transport, _sessions, calls = _voice_turn(monkeypatch, tmp_path)
    assert [t for _, t in transport.sent] == [_SPOKEN]
    assert transport.outbound == ["text", "voice"], "the text answer must land first"
    assert transport.voice == [(_DM, b"OggS-opus-bytes", "audio/ogg; codecs=opus")]
    assert len(calls) == 1 and calls[0]["ogg_opus"] is True
    assert calls[0]["provider"] == "polly" and calls[0]["text"] == _SPOKEN


@pytest.mark.parametrize(
    "case",
    [
        {"voice_note": False},
        {"switch": False},
        {"provider": "system"},
        {"transport_fail": True},
        {"unprompted": True},
    ],
    ids=["text-inbound", "switch-off", "not-polly", "failed-turn", "unprompted-group"],
)
def test_no_voice_note_unless_an_answered_voice_note_with_the_switch_on_and_polly(
    monkeypatch, tmp_path, case
):
    transport, _sessions, calls = _voice_turn(monkeypatch, tmp_path, **case)
    assert transport.voice == [] and calls == []


def test_a_failed_synthesis_leaves_the_text_answer_and_the_turn(monkeypatch, tmp_path):
    async def _boom(*_a, **_k):
        raise RuntimeError("polly unreachable")

    transport, sessions, _calls = _voice_turn(monkeypatch, tmp_path, synth=_boom)
    assert [t for _, t in transport.sent] == [_SPOKEN]
    assert transport.voice == []
    assert sessions.successes == 1 and sessions.failures == 0


def test_a_hand_written_false_keeps_the_billed_voice_reply_off():
    from kiro_crew.config.section_builders import _build_whatsapp_config

    assert _build_whatsapp_config({"auto_reply_to_voice": "false"}).auto_reply_to_voice is False
    assert _build_whatsapp_config({"auto_reply_to_voice": True}).auto_reply_to_voice is True


@pytest.mark.parametrize("conv, warmed", [(_GROUP, [1]), (_DM, [])])
def test_a_group_message_starts_the_embedding_model_load_itself(monkeypatch, conv, warmed):
    """A group message is admitted with no route, so admission does not warm the model.

    The dispatcher does it instead (a DM's routed admission already did).
    """
    import kiro_crew.whatsapp.transport_dispatch as wa_dispatch

    calls: list[int] = []
    monkeypatch.setattr(wa_dispatch, "warm_embedder_for_person_soon", lambda: calls.append(1))
    d, _client, _sessions, transport = _make()
    inbound = _msg("hi", conv=conv)
    transport.pending_original[id(inbound)] = ("hi", ())
    transport.pending_verdicts[id(inbound)] = GroupVerdict(respond=True)

    _captured_turn(monkeypatch, d, inbound)

    assert calls == warmed
