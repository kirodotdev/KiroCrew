"""Every place a Shared Crew teammate's rights are kept, against every way they end.

The table in ``docs/system-specs/modules/shared-crew.md`` ("Where a teammate's rights
are kept"): each row names what holds the teammate's words or rights and the reader
that answers for them; each revoke column is one way Crew learns the person lost
access. Rights end at the holder's next read. A restart keeps nothing in memory, so
what a restart leaves is pinned per row too. The owner's own mode change and Stop are
each row's existing behaviour, pinned where that code is tested.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Callable

import pytest
from teammate_caller import TEAMMATE_SUBJECT, enable_teammates

from kiro_crew.dashboard import answering_mode, deny_override, tailnet_live_allowlist
from kiro_crew.kas_workflows import router_gate
from kiro_crew.kas_workflows.router_base import HeldOrigin, RunOrigin
from kiro_crew.shared_crew import ssm_invites, turn_sender

_INVITE = TEAMMATE_SUBJECT.partition(":")[2]
_LOGIN = "sam@example.com"

#: One per way Crew learns a teammate lost access: who they are, and the revoke.
_SENDERS: dict[str, tuple[str, Callable[[], None]]] = {
    "ssm-removal": (TEAMMATE_SUBJECT, lambda: ssm_invites._cache.pop(_INVITE)),  # type: ignore[union-attr]
    "revoke-in-crew": (f"tailscale:{_LOGIN}", lambda: tailnet_live_allowlist.revoke(_LOGIN)),
}


@pytest.fixture(autouse=True)
def _admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {_INVITE: {"secret_sha256": "x"}})
    tailnet_live_allowlist.reset_for_tests()
    yield
    tailnet_live_allowlist.reset_for_tests()


def _turn_slot(who: tuple[str, ...], *, sender: bool) -> SimpleNamespace:
    """The running turn as ``turn_entry`` builds it from what carried the words."""
    return SimpleNamespace(
        key="chat-1",
        _turn_owner_sent=False,
        _turn_user_sent=sender,
        _turn_teammate_sent=sender,
        _turn_teammate_who=who if sender else (),
        _turn_contributors=who,
        _turn_mode_opener=True,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _turn_foreign_steered=False,
    )


def _turn(who):
    slot = _turn_slot(who, sender=True)
    return lambda: deny_override.turn_is_owners(slot)


def _queued_or_retried(who):
    # A queue entry and a retry carry ``_directive_teammate_origin``; the drained turn
    # names them (``turn_entry``), so its reader is the turn's.
    slot = _turn_slot(turn_sender.merge(who), sender=True)
    return lambda: deny_override.turn_follows_chat_mode(slot)


def _steer(who):
    # A steer into a turn nobody typed (a conductor's): contributors only.
    slot = _turn_slot(who, sender=False)
    return lambda: deny_override.turn_follows_chat_mode(slot)


def _sub_agent(who):
    info = SimpleNamespace(_deny_follows_chat_mode=True, _spawn_senders=who, app="")
    return lambda: answering_mode.run_follows(info)


def _sub_agent_follow_up(who):
    from kiro_crew.subagent_manager.continuation import QueuedFollowUp

    with deny_override.spawn_mode(None, True, who):
        queued = QueuedFollowUp.asked_now("and then")
    with deny_override.spawn_mode(None, True, queued.senders):
        senders = deny_override.SPAWN_SENDERS.get()
    info = SimpleNamespace(_deny_follows_chat_mode=True, _spawn_senders=senders, app="")
    return lambda: answering_mode.run_follows(info)


def _continued(who):
    # The owner's Continue of a turn the teammate's words reached: the new turn names
    # them (``continue_turn`` reads ``turn_sender.of_rows``), and ``turn_entry`` adopts it.
    from kiro_crew.dashboard.state import _ChatSlot

    done = _ChatSlot("chat-1")
    row = done.append("user", "go", "msg msg-u", broadcast=False)
    turn_sender.note_row(done, row, who)
    slot = _turn_slot((), sender=False)
    slot._turn_owner_sent = slot._turn_user_sent = True
    slot._turn_contributors = turn_sender.merge(turn_sender.of_rows(done, done.messages))
    return lambda: deny_override.turn_is_owners(slot)


def _sub_agent_continuation(who):
    # A continuation of a conversation a teammate's run started, asked by the owner.
    from kiro_crew.subagent_parts import admission_surface

    first = SimpleNamespace(id="r0", conversation_key="", _spawn_senders=who)
    manager = SimpleNamespace(_agents={"r0": first})
    with deny_override.spawn_mode(None, True, ()):
        senders = admission_surface._take_spawn_senders(manager, "r1", False, "subagent:r0")
    info = SimpleNamespace(_deny_follows_chat_mode=True, _spawn_senders=senders, app="")
    return lambda: answering_mode.run_follows(info)


def _kas_run(origin: RunOrigin):
    def build(who):
        from kiro_crew.dashboard.chat_turn.kas_step_mode import _kas_turn_channel_reader

        # The turn the run is first seen on, as the router reads it (``_note_first_sight``).
        slot = _turn_slot(who, sender=True)
        slot.turn_running = True
        slot._turn_channel_origin = origin is RunOrigin.CHANNEL
        slot._turn_run_from_channel = False
        slot._turn_row = {}
        held = _kas_turn_channel_reader(slot)()
        assert isinstance(held, HeldOrigin) and held.origin is origin
        router = SimpleNamespace(_run_origins={"w0": origin}, _run_holds={"w0": held})
        router._step_grants = {}
        router.mirror = SimpleNamespace(run_for_step_session=lambda _s: None)
        return lambda: router_gate._run_origin(router, "w0") is origin

    return build


def _dynamic_workflow(who):
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch

    launch = RunLaunch(None, "dashboard:chat-1", True, senders=who)
    return lambda: launch.follows_now


def _job_wake(who):
    # A teammate's turn marks the chat for its job wakes, so no wake takes the chat's
    # grants after it: there are no rights to end.
    from kiro_crew.dashboard.background_tasks import wake_withholds_grants

    slot = SimpleNamespace(key="chat-1", _wake_foreign_wrote=False, _others_wrote=False)
    deny_override.note_turn_opener(slot, "user", True, teammate_sent=True)
    return lambda: not wake_withholds_grants(slot)


#: row -> (what holds the rights, whether they hold while the teammate is admitted)
_ROWS: dict[str, tuple[Callable[[tuple[str, ...]], Callable[[], bool]], bool]] = {
    "turn": (_turn, True),
    "queue-entry": (_queued_or_retried, True),
    "retry": (_queued_or_retried, True),
    "steer": (_steer, True),
    "sub-agent": (_sub_agent, True),
    "sub-agent-follow-up": (_sub_agent_follow_up, True),
    "sub-agent-continuation": (_sub_agent_continuation, True),
    "continue-or-regenerate": (_continued, True),
    "workflow-run": (_kas_run(RunOrigin.CHAT), True),
    "channel-run": (_kas_run(RunOrigin.CHANNEL), True),
    "dynamic-workflow": (_dynamic_workflow, True),
    "job-wake": (_job_wake, False),
}


@pytest.mark.parametrize("ending", list(_SENDERS))
@pytest.mark.parametrize("row", list(_ROWS))
def test_a_revoke_ends_the_rights_at_the_holders_next_read(row: str, ending: str) -> None:
    sender, revoke = _SENDERS[ending]
    build, before = _ROWS[row]
    holds = build((sender,))
    assert holds() is before
    revoke()
    assert holds() is False


@pytest.mark.parametrize("ending", list(_SENDERS))
def test_a_revoke_ends_a_teammates_save_of_the_new_chat_default(ending: str, monkeypatch) -> None:
    """The default they saved stays the owner's setting; they save no more."""
    from kiro_crew.dashboard.default_mode_writer import teammate_default_writer

    sender, revoke = _SENDERS[ending]
    slot = SimpleNamespace(key="s1")
    request = SimpleNamespace(
        get=lambda key, default=None: {"user": sender}.get(key, default),
        app={"state": SimpleNamespace(_slots={"s1": slot})},
    )
    monkeypatch.setattr(turn_sender, "sender_of", lambda _r: (sender,))
    monkeypatch.setattr(deny_override, "teammate_in_session", lambda _r, s: s is slot)
    assert teammate_default_writer(request, {"slot": "s1"}) == sender
    revoke()
    assert teammate_default_writer(request, {"slot": "s1"}) == ""


def test_a_restart_keeps_no_teammates_rights_in_memory() -> None:
    """What each in-memory holder reads as after a gateway restart."""
    from kiro_crew.dashboard.workflow_step_mode import RunLaunches

    # A sub-agent's flag is never persisted: a resumed run follows nothing.
    assert answering_mode.run_follows(SimpleNamespace(_deny_follows_chat_mode=None)) is False
    # A dynamic workflow this process did not start follows nothing.
    assert RunLaunches(None).of_run("r1", "wf:r1:s1").follows_now is False
    # A queue entry read back from disk takes no chat mode.
    assert deny_override.opener_is_outside(SimpleNamespace(_turn_provenance_restored=True))
    # A row a teammate's words reached, with nobody named in memory: a Continue or a
    # Regenerate of it takes no chat mode.
    row = {"role": "user", "meta": {turn_sender.TEAMMATE_WORDS_META_KEY: True, "mid": "m1"}}
    assert turn_sender.of_rows(SimpleNamespace(_row_senders={}), [row]) is None
    # Words that row or a queued text ran rest on a sender never admitted.
    assert turn_sender.rights_hold(turn_sender.UNNAMED) is False
    # A run's record says only whether a teammate's words are in it; marked, work that
    # comes through a restart takes no chat mode.
    assert turn_sender.record_marked({turn_sender.RECORD_MARK_KEY: True}) is True
    assert turn_sender.record_marked({}) is False
    # A Kiro Workflows run with no record of its start counts as a channel's, as on main.
    router = SimpleNamespace(_run_origins={}, _run_holds={})
    assert router_gate._run_origin(router, "w0") is RunOrigin.CHANNEL
