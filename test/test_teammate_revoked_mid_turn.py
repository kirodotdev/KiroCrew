"""A teammate whose access is revoked during their turn loses the owner's turn rights.

A teammate's turn in a session holds the owner's turn rights only while the person
who sent it is still admitted: the turn carries who sent it
(``_turn_teammate_who``) and ``deny_override.turn_is_owners`` and
``turn_follows_chat_mode`` ask ``turn_sender.still_admitted`` at every call. After
a revoke the call gets what a teammate got before: the deny rule refuses it, with no
card. Queued messages, steers, retries and a sub-agent's calls of that turn answer
the same. The owner's own turns are never asked.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from teammate_caller import TEAMMATE_SUBJECT, enable_teammates

from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import deny_override
from kiro_crew.dashboard.deny_override import turn_follows_chat_mode, turn_is_owners
from kiro_crew.shared_crew import ssm_invites, turn_sender

WHO = (TEAMMATE_SUBJECT,)
_INVITE = TEAMMATE_SUBJECT.partition(":")[2]
_OTHER_INVITE = "c0ffee000001"
OTHER = (f"ssm:{_OTHER_INVITE}",)


@pytest.fixture(autouse=True)
def _two_teammates_admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(
        ssm_invites,
        "_cache",
        {_INVITE: {"secret_sha256": "x"}, _OTHER_INVITE: {"secret_sha256": "y"}},
    )


def _revoke(invite: str = _INVITE) -> None:
    """What ``ssm_invites.revoke`` leaves in memory: the invite gone from the copy."""
    ssm_invites._cache.pop(invite)  # type: ignore[union-attr]


def _rights(slot) -> tuple[bool, bool]:
    return turn_is_owners(slot), turn_follows_chat_mode(slot)


def _stream_records(state, slot, seen: list, *, revoke_between: bool = False):
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

    async def _stream(_msg):
        seen.append(_rights(slot))
        if revoke_between:
            _revoke()
            seen.append(_rights(slot))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))


def _session(tmp_path):
    from test_acp_tool_identity import _stub_state

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    return state, slot


@pytest.mark.asyncio
async def test_a_teammate_revoked_mid_turn_loses_the_rights_at_the_next_call(tmp_path) -> None:
    state, slot = _session(tmp_path)
    seen: list[tuple[bool, bool]] = []
    _stream_records(state, slot, seen, revoke_between=True)
    await cr._run_chat(
        state, slot, "hello", _directive_user_origin=True, _directive_teammate_origin=WHO
    )
    assert seen == [(True, True), (False, False)], "refused from the call after the revoke"


@pytest.mark.asyncio
async def test_a_message_a_revoked_teammate_queued_runs_with_no_rights(tmp_path) -> None:
    state, slot = _session(tmp_path)
    slot.queue_append("queued", directive_user_origin=True, directive_teammate_origin=WHO)
    _revoke()
    seen: list[tuple[bool, bool]] = []
    _stream_records(state, slot, seen)
    assert await cr._start_next_queued_turn(state, slot) is True
    await slot.task
    assert seen == [(False, False)]


@pytest.mark.asyncio
async def test_a_message_queued_by_an_admitted_teammate_keeps_the_rights(tmp_path) -> None:
    state, slot = _session(tmp_path)
    slot.queue_append("queued", directive_user_origin=True, directive_teammate_origin=WHO)
    seen: list[tuple[bool, bool]] = []
    _stream_records(state, slot, seen)
    assert await cr._start_next_queued_turn(state, slot) is True
    await slot.task
    assert seen == [(True, True)]


def _teammate_turn(who) -> SimpleNamespace:
    return SimpleNamespace(
        key="chat-1",
        mode="",
        _turn_owner_sent=False,
        _turn_teammate_sent=True,
        _turn_teammate_who=who,
        _turn_mode_opener=True,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _turn_foreign_steered=False,
    )


def test_a_sub_agents_call_in_that_turn_is_refused_after_the_revoke(monkeypatch) -> None:
    monkeypatch.setattr(deny_override, "call_may_override", lambda _event: True)
    monkeypatch.setattr(deny_override, "slot_is_apps", lambda _slot: False)
    slot = _teammate_turn(WHO)
    child_call = SimpleNamespace(sub_session_id="child-1", child_calls_marked=True)
    assert deny_override.slot_may_override(slot, child_call) is True
    _revoke()
    assert deny_override.slot_may_override(slot, child_call) is False


def test_another_teammate_still_admitted_keeps_the_rights() -> None:
    _revoke()
    assert _rights(_teammate_turn(OTHER)) == (True, True)
    assert _rights(_teammate_turn(turn_sender.merge(OTHER, WHO))) == (
        False,
        False,
    ), "a turn that runs a revoked person's words too is refused"


def test_the_owners_turn_is_never_asked(monkeypatch) -> None:
    monkeypatch.setattr(ssm_invites, "_cache", None)
    called: list[object] = []
    monkeypatch.setattr(turn_sender, "still_admitted", lambda s: called.append(s) or False)
    owner = SimpleNamespace(
        _turn_owner_sent=True,
        _turn_teammate_sent=False,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
    )
    assert turn_is_owners(owner) is True
    assert turn_follows_chat_mode(owner) is True
    assert called == []


def test_a_teammate_mark_with_nobody_named_gives_no_rights() -> None:
    assert _rights(_teammate_turn(())) == (False, False)


def test_a_check_that_cannot_answer_gives_no_rights(monkeypatch) -> None:
    def _boom(_key: str) -> bool:
        raise RuntimeError("store gone")

    monkeypatch.setattr(turn_sender, "_admitted", _boom)
    assert _rights(_teammate_turn(WHO)) == (False, False)


def test_a_tailscale_teammate_revoked_in_crew_is_no_longer_admitted() -> None:
    from kiro_crew.dashboard import tailnet_live_allowlist

    who = ("tailscale:sam@example.com",)
    try:
        assert turn_sender.still_admitted(who) is True
        tailnet_live_allowlist.revoke("Sam@example.com")
        assert turn_sender.still_admitted(who) is False
    finally:
        tailnet_live_allowlist.reset_for_tests()


@pytest.mark.asyncio
async def test_a_steer_by_a_teammate_revoked_later_loses_the_rights() -> None:
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    await chat_delivery.steer_into_running_turn(
        MagicMock(), slot, "go on", user_origin=True, owner_origin=False, teammate_origin=WHO
    )
    assert slot._turn_teammate_who == WHO
    assert turn_is_owners(slot) is True
    _revoke()
    assert turn_is_owners(slot) is False


@pytest.mark.asyncio
async def test_a_retry_of_a_teammates_turn_carries_who_sent_it(tmp_path, monkeypatch) -> None:
    from kiro_crew.acp.transport_errors import AcpProcessDied
    from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

    state, slot = _session(tmp_path)

    async def _die(_msg):
        raise AcpProcessDied("kiro-cli exited")
        yield  # pragma: no cover -- makes this an async generator

    client = MagicMock()
    client.stream = _die
    client.stream_command = _die
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.reset = AsyncMock()
    monkeypatch.setattr(cr, "_start_next_queued_turn", AsyncMock(return_value=False))
    with patch.object(cr, "_recovery_delay", new_callable=AsyncMock):
        await cr._run_chat(
            state, slot, "hello", _directive_user_origin=True, _directive_teammate_origin=WHO
        )
    (entry,) = [e for e in slot._queue if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    assert entry.get("_directive_teammate_origin") == WHO, "the retry names who sent it"
    assert slot._turn_teammate_who == (), "the dying turn's sender ends with it"


# -- the class: a teammate's words in a turn someone else opened --------------


def _conductor_turn(contributors) -> SimpleNamespace:
    """A turn a conductor opened in a session (no person's mark), mode from its opener."""
    return SimpleNamespace(
        key="chat-1",
        mode="",
        _turn_owner_sent=False,
        _turn_teammate_sent=False,
        _turn_teammate_who=(),
        _turn_contributors=contributors,
        _turn_mode_opener=True,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _turn_foreign_steered=False,
    )


@pytest.mark.asyncio
async def test_a_teammates_steer_into_a_conductors_turn_ends_its_mode_after_the_revoke() -> None:
    """GPT's finding: the steer kept no rights of its own, so the revoke went unseen."""
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_mode_opener = True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    with patch.object(deny_override, "_crew_is_owners_alone", return_value=False):
        await chat_delivery.steer_into_running_turn(
            MagicMock(), slot, "go on", user_origin=True, owner_origin=False, teammate_origin=WHO
        )
    assert slot._turn_teammate_sent is False, "a turn nobody typed stays nobody's"
    assert slot._turn_contributors == WHO
    assert turn_follows_chat_mode(slot) is True
    _revoke()
    assert turn_follows_chat_mode(slot) is False


def test_a_conductors_turn_with_no_teammate_words_is_never_asked(monkeypatch) -> None:
    called: list[object] = []
    monkeypatch.setattr(turn_sender, "still_admitted", lambda s: called.append(s) or False)
    assert turn_follows_chat_mode(_conductor_turn(())) is True
    assert called == []


@pytest.mark.asyncio
async def test_a_batch_that_holds_a_revoked_teammates_words_loses_the_mode(tmp_path) -> None:
    """A drained batch whose other entry is no person's: the teammate is still named."""
    from kiro_crew.config import KiroCrewConfig

    state, slot = _session(tmp_path)
    slot.queue_append("from the conductor")
    slot.queue_append(
        "from the teammate", directive_user_origin=True, directive_teammate_origin=WHO
    )
    seen: list[tuple[tuple[str, ...], bool]] = []

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

    async def _stream(_msg):
        slot._turn_mode_opener = True  # the conductor's own mode, whatever opened it
        seen.append((slot._turn_contributors, turn_follows_chat_mode(slot)))
        _revoke()
        seen.append((slot._turn_contributors, turn_follows_chat_mode(slot)))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    config = KiroCrewConfig()
    config.dashboard.merge_queued_messages = True
    with patch.object(KiroCrewConfig, "load", return_value=config):
        assert await cr._start_next_queued_turn(state, slot) is True
        await slot.task
    assert seen == [(WHO, True), (WHO, False)]
    assert slot._turn_contributors == (), "the names end with the turn"


@pytest.mark.asyncio
async def test_a_retry_of_a_conductors_turn_names_the_teammate_who_steered_it(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.acp.transport_errors import AcpProcessDied
    from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

    state, slot = _session(tmp_path)

    async def _die(_msg):
        slot._turn_contributors = WHO  # a teammate steered the conductor's turn
        raise AcpProcessDied("kiro-cli exited")
        yield  # pragma: no cover -- makes this an async generator

    client = MagicMock()
    client.stream = _die
    client.stream_command = _die
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.reset = AsyncMock()
    monkeypatch.setattr(cr, "_start_next_queued_turn", AsyncMock(return_value=False))
    with patch.object(cr, "_recovery_delay", new_callable=AsyncMock):
        await cr._run_chat(state, slot, "conductor's ask", _directive_user_origin=False)
    (entry,) = [e for e in slot._queue if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    assert entry.get("_directive_teammate_origin") == WHO, "the retry is checked against them"
    assert entry.get("_directive_user_origin", False) is False, "and is no person's turn"


def test_a_steer_taken_back_to_the_queue_keeps_who_sent_it(tmp_path) -> None:
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import steer_retract

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    text = "wait, do this instead"
    slot._pending_steers.append(text)
    slot._steer_user_origin[text] = True
    slot._steer_channel_origin[text] = False
    slot._steer_owner_origin[text] = False
    slot._steer_teammate_origin[text] = WHO
    record = steer_retract.SteerRetract(
        message=text, mid="m1", action=steer_retract.RETRACT_QUEUE, directive_user_origin=True
    )
    with patch.object(steer_retract, "_mark_retracted", lambda *_a: None):
        steer_retract.take_back(state, slot, record)
    (entry,) = slot._queue
    assert entry.get("_directive_teammate_origin") == WHO
    assert slot._steer_teammate_origin == {}


def test_a_spawned_child_of_a_teammates_turn_takes_no_mode_from_its_creator(tmp_path) -> None:
    """A teammate's turn marks the chat's job wake, so its own sub-agents are never
    vouched for and follow no mode, before or after a revoke."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import background_tasks
    from kiro_crew.dashboard.deny_override import note_turn_opener

    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("chat-1")
    child = state.get_or_create_slot("child-1")
    parent._wake_foreign_wrote = False
    note_turn_opener(parent, "user", True, teammate_sent=True)
    assert parent._wake_foreign_wrote is True
    with patch("kiro_crew.dashboard.approval_inheritance._verified_child", return_value=True):
        assert background_tasks.creator_vouches(state, child, "chat-1") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marks",
    [
        {"user_origin": True, "channel_origin": True},
        {"user_origin": False, "app_actor": True},
        {"user_origin": False},
    ],
    ids=["channel", "app", "automation"],
)
async def test_a_steer_no_teammate_sent_still_marks_the_chat_for_its_job_wakes(marks) -> None:
    """Naming teammates on the turn never skips the mark every other outside steer sets."""
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    slot._wake_foreign_wrote = False
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    with patch.object(deny_override, "_crew_is_owners_alone", return_value=False):
        await chat_delivery.steer_into_running_turn(
            MagicMock(), slot, "go on", owner_origin=False, **marks
        )
    assert slot._wake_foreign_wrote is True
    assert slot._turn_contributors == ()


@pytest.mark.asyncio
async def test_a_retry_of_the_owners_turn_names_a_teammate_whose_words_it_ran(
    tmp_path, monkeypatch
) -> None:
    """A teammate's workflow ended into the owner's turn: the retry is checked against them."""
    from kiro_crew.acp.transport_errors import AcpProcessDied
    from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

    state, slot = _session(tmp_path)

    async def _die(_msg):
        slot._turn_contributors = WHO  # the run's end named its teammate
        raise AcpProcessDied("kiro-cli exited")
        yield  # pragma: no cover -- makes this an async generator

    client = MagicMock()
    client.stream = _die
    client.stream_command = _die
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.reset = AsyncMock()
    monkeypatch.setattr(cr, "_start_next_queued_turn", AsyncMock(return_value=False))
    with patch.object(cr, "_recovery_delay", new_callable=AsyncMock):
        await cr._run_chat(
            state, slot, "owner's ask", _directive_user_origin=True, _directive_owner_origin=True
        )
    (entry,) = [e for e in slot._queue if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    assert entry.get("_directive_teammate_origin") == WHO
    assert entry.get("_directive_owner_origin") is True, "still the owner's retry"


@pytest.mark.asyncio
async def test_a_retry_of_a_teammates_turn_an_app_steered_names_no_sender(
    tmp_path, monkeypatch
) -> None:
    """The app's steer took the turn's rights away; its retry does not get them back."""
    from kiro_crew.acp.transport_errors import AcpProcessDied
    from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

    state, slot = _session(tmp_path)

    async def _die(_msg):
        # What an app's steer leaves (``chat_delivery.steer_into_running_turn``).
        slot._turn_teammate_sent = False
        slot._turn_teammate_who = ()
        raise AcpProcessDied("kiro-cli exited")
        yield  # pragma: no cover -- makes this an async generator

    client = MagicMock()
    client.stream = _die
    client.stream_command = _die
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.reset = AsyncMock()
    monkeypatch.setattr(cr, "_start_next_queued_turn", AsyncMock(return_value=False))
    with patch.object(cr, "_recovery_delay", new_callable=AsyncMock):
        await cr._run_chat(
            state, slot, "hello", _directive_user_origin=True, _directive_teammate_origin=WHO
        )
    (entry,) = [e for e in slot._queue if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    assert not entry.get("_directive_teammate_origin")
