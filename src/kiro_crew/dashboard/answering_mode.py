"""Which approval mode answers for a session now, and what that mode passes with no card.

The one place every surface that judges a call outside a chat's own turn asks: a
sub-agent's calls, a workflow step's, a scheduled job's run, the browser's own card. A
chat's own turn asks ``grant_answers``, which adds that turn's marks and reads the chat's
mode here (:func:`chat_mode`).

Whose mode it is (docs/decisions/, "what Trust and YOLO answer"):

* a chat's: its YOLO, its own or the whole gateway's, else its Trust;
* a scheduled job's run: the gateway's YOLO, else the job's Trust;
* a sub-agent's and a workflow step's: the session that started it, or nothing when who
  started it lends none (:func:`run_takes_mode`, ``workflow_step_mode.RunLaunch.lender``);
* any other unattended session's: the gateway's YOLO.

:class:`Answer` carries the mode with the chat whose session keeps what the owner already
said yes to, and answers what a surface asks of the two: does this deny rule pass, which
rules pass, which held Bot limits still ask.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.dashboard import session_approvals
from kiro_crew.security import deny_scope

logger = logging.getLogger(__name__)

YOLO = "yolo"
TRUST = "trust"
#: What passed a call when no mode did: an earlier yes of the owner's in the chat.
SESSION = "session"


@dataclass(frozen=True)
class Answer:
    """The *mode* that answers a session's calls now (``"yolo"``, ``"trust"`` or ``""``).

    With no mode an earlier yes of the owner's counts for nothing either."""

    mode: str = ""
    #: The chat whose session keeps the kinds the owner allowed; ``None`` with no chat.
    chat: Any = None
    #: Whether the mode passes a deny rule too: a messaging channel's run gets no such pass.
    passes_rules: bool = True

    @property
    def with_no_chat(self) -> bool:
        """Whether a mode answers and no chat is behind it: a scheduled job's Trust or the
        gateway's YOLO. A chat's own is its stored policy's and its approver's to answer."""
        return bool(self.mode) and self.chat is None

    def passes(self, key: str | None) -> str:
        """What passes the unlocked deny rule *key* with no card: the mode, when the rule's
        stop is below it, :data:`SESSION`, or ``""``. Blocking: it reads config and the
        keystone."""
        from kiro_crew.dashboard.deny_override import deny_override_enabled

        if not key or not self.mode or not self.passes_rules or not deny_override_enabled():
            return ""
        if not deny_scope.applies_in(deny_scope.rule_stop(key), self.mode):
            return self.mode
        kind = session_approvals.deny_kind(key)
        return SESSION if session_approvals.covers(self.chat, kind) else ""

    def waivers(self) -> frozenset[str]:
        """The refusal key of every rule that is on and that :meth:`passes`, for a surface
        that names its waivers before the gate judges. Blocking.

        With a mode on that is also a rule the owner allowed in the chat, by its kind or by
        name (``_deny_waivers``), whatever its stop. Never a rule held for a person.
        """
        if not self.mode or not self.passes_rules:
            return frozenset()
        by_name = frozenset(getattr(self.chat, "_deny_waivers", None) or ())
        kinds = session_approvals.kinds_of(self.chat)

        def _passed(key: str, stop: str) -> bool:
            if not deny_scope.applies_in(stop, self.mode):
                return True
            # No kind: a rule held for a person, whose yes covers one call.
            kind = session_approvals.deny_kind(key) if by_name or kinds else ""
            return bool(kind) and (key in by_name or kind in kinds)

        return _rules_on(_passed)

    def limits_left(self, held: list[str]) -> list[str]:
        """The held Bot limits *held* that still ask: none under YOLO but a sub-agent
        start's backend guard, else those the owner has not allowed in the chat."""
        from kiro_crew import mate_held_rules
        from kiro_crew.subagent_backend_guards import BackendGuardHold

        if self.mode == YOLO:
            return mate_held_rules.past_yolo(held)
        if not self.mode:
            return held
        return [
            limit
            for limit in held
            if isinstance(limit, BackendGuardHold)
            or not session_approvals.covers(self.chat, session_approvals.limit_kind(limit))
        ]


#: No mode answers.
NOTHING = Answer()


def _rules_on(passes: Callable[[str, str], bool]) -> frozenset[str]:
    """The refusal key of every rule that is on and that ``passes(key, its stop)``.

    Each rule under its id and its pattern: the gate names either. Without a self-guard
    rule, a governance pin or a companion overlay pattern. Blocking; empty when anything
    cannot be read.
    """
    from kiro_crew.dashboard.deny_override import request_waivers
    from kiro_crew.hooks import effective_denied_regexes_from_config
    from kiro_crew.security.denied_rules import _rule_id_for_pattern
    from kiro_crew.security.deny_waiver import deny_key_is_self_guard

    try:
        patterns = set(effective_denied_regexes_from_config())
        keys = patterns | {rid for p in patterns if (rid := _rule_id_for_pattern(p))}
        stop_of = deny_scope.rule_stops_now()
        return request_waivers(
            frozenset(
                key for key in keys if not deny_key_is_self_guard(key) and passes(key, stop_of(key))
            )
        )
    except Exception:
        logger.warning("deny rules unreadable; no mode passes one", exc_info=True)
        return frozenset()


def chat_mode(state: Any, slot: Any, *, channel_origin: bool = False, granted: bool = False) -> str:
    """The mode *slot*'s chat is on: ``"yolo"``, ``"trust"`` or ``""``. A memory read.

    *channel_origin* says a channel message opened or reached the turn that asks. An app's
    expiring grant is no Trust (``grant_answers.on_trust``). *granted* asks for work the
    chat started earlier, which its own start judged (``_slot_is_trusted``,
    ``yolo_reaches``'s *any_turn*): a turn that runs in the chat now says nothing of it.
    """
    earlier = {"any_turn": True} if granted else {}
    if state.is_yolo_active() and state.yolo_reaches(
        slot, channel_origin=channel_origin, **earlier
    ):
        return YOLO
    return TRUST if chat_trusts(slot, granted=granted) else ""


def chat_trusts(slot: Any, *, granted: bool = False) -> bool:
    """Whether *slot*'s chat is on a Trust that is live now, YOLO aside (:func:`chat_mode`)."""
    # circular import: both reach the chat runner, which imports this.
    from kiro_crew.dashboard.chat_runner import _slot_is_trusted
    from kiro_crew.dashboard.grant_answers import on_trust

    return on_trust(slot) and _slot_is_trusted(slot, granted=granted)


def owners_chat(session_key: str, state: Any = None) -> tuple[Any, Any]:
    """``(state, slot)`` of the chat *session_key* names, or ``(None, None)``.

    The slot must be a person's chat (``deny_override.slot_takes_chat_mode``) that no
    teammate may steer (``deny_override.others_may_steer``).
    """
    if not session_key.startswith("dashboard:"):
        return None, None
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
    from kiro_crew.dashboard.deny_override import (
        live_dashboard_state,
        others_may_steer,
        slot_takes_chat_mode,
    )

    state = live_dashboard_state(state)
    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(session_key)) if callable(get_slot) else None
    if slot is None or not slot_takes_chat_mode(slot) or others_may_steer(slot):
        return None, None
    return state, slot


def _gateway_yolo(state: Any) -> bool:
    """Whether the whole gateway's YOLO is live, where no chat is behind the call: as
    *state* reads it for the dashboard's own turns, else the grant itself."""
    from kiro_crew.safety_override import safety_override

    if state is None:
        return safety_override().is_active() is True
    return state.is_yolo_active() is True and state.yolo_reaches(None) is True


def of_session(
    state: Any, session_key: str, *, auto: bool = False, started: bool | None = None
) -> Answer:
    """What answers for the session *session_key* now. A memory read.

    *auto* says a run still holds the ``"auto"`` this session stored for what it starts,
    which is its Trust where neither a chat nor a scheduled job is behind it. *started* says whether a turn that
    follows the session's mode started the work that asks; ``None`` when a turn of the
    session asks itself. A scheduled job's Trust needs it: other people's turns run on the
    job's session too, a Slack reply under its post for one.
    """
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.workflow_step_mode import step_launch
    from kiro_crew.messaging.link import is_channel_session_key
    from kiro_crew.safety_override import safety_override

    if session_key.startswith("dashboard:"):
        state, slot = owners_chat(session_key, state)
        return NOTHING if slot is None else Answer(chat_mode(state, slot, granted=True), slot)
    launch = step_launch(session_key, state)
    if launch is not None:
        return launch.answer()
    crews = not is_channel_session_key(session_key)
    if session_key.startswith("cron:"):
        crews = run_mode.own_turn(session_key) if started is None else started
        # The job's live mode alone, for its own work: a stored "auto" outlives an edit.
        auto = run_mode.trusts(session_key) if crews else auto
    # ``gateway --approval yolo``'s grant is not a channel conversation's, a reply under a
    # scheduled job's post included.
    if _gateway_yolo(state) and (crews or safety_override().is_cli_launch is not True):
        return Answer(YOLO, passes_rules=crews)
    return Answer(TRUST if auto else "", passes_rules=crews)


async def refresh_job(session_key: str, state: Any = None) -> None:
    """Before a call is judged: read the scheduled job whose mode :func:`of_session` answers
    with for *session_key* from the store (``run_mode.refresh``). A workflow's step is
    answered by what started its run, which can be another run's step, and a sub-agent by
    what its spawn tree started from."""
    from kiro_crew.cron_service import run_mode
    from kiro_crew.dashboard.deny_override import live_dashboard_state, live_run_on
    from kiro_crew.dashboard.workflow_step_mode import step_launch

    if session_key.startswith("subagent:"):
        session_key = (
            followed_session(live_run_on(live_dashboard_state(state), session_key), state) or ""
        )
    while (launch := step_launch(session_key, state)) is not None:
        session_key, state = launch.lender or "", launch.state
    await run_mode.refresh(session_key)


def followed_session(info: Any, state: Any = None) -> str | None:
    """The session the sub-agent run *info* follows: the one its spawn tree started from,
    and for a tree a workflow's step started, the one whose mode answers that step
    (``None`` when none does)."""
    from kiro_crew.dashboard.workflow_step_mode import step_launch

    root = getattr(info, "root_session_key", "") or getattr(info, "parent_session_key", "") or ""
    launch = step_launch(root, state)
    return root if launch is None else launch.lender


def run_takes_mode(info: Any, root: str | None) -> bool:
    """Whether what a mode answers, or an earlier yes in the chat, may reach the run *info*.

    Under a chat, only a run whose spawn tree started from a turn that follows the chat's
    mode (``info._deny_follows_chat_mode``): never one a card's, an app's, a channel's or a
    teammate's turn started. Never a run an app started itself; one under a scheduled job
    follows the job, whoever made it. Nor one a non-owner's channel turn reached
    (``messaging.owner_grants``). *root* is the session it follows
    (:func:`followed_session`).
    """
    from kiro_crew.messaging import owner_grants

    if getattr(info, "app", "") or owner_grants.withheld_of(info):
        return False
    if root is None or not root.startswith("dashboard:"):
        return root is not None
    return run_follows(info)


def run_follows(info: Any) -> bool:
    """Whether the sub-agent run *info* follows its chat's mode now: its flag
    (``SubagentInfo._deny_follows_chat_mode``), while every teammate whose words started
    or direct it is admitted (:func:`run_senders_admitted`). Every reader of the flag asks
    this, so a revoke reaches each at its next read."""
    return getattr(info, "_deny_follows_chat_mode", False) is True and run_senders_admitted(info)


def run_senders_admitted(info: Any) -> bool:
    """Whether every teammate whose words started the sub-agent run *info* is still
    admitted (``SubagentInfo._spawn_senders``): True when there are none. Never raises."""
    from kiro_crew.shared_crew.turn_sender import rights_hold

    return rights_hold(getattr(info, "_spawn_senders", ()))


def of_run(state: Any, info: Any, root: str | None, *, auto: bool = False) -> Answer:
    """What answers now for the sub-agent run *info*, which follows the session *root*
    (:func:`followed_session`; *auto*: :func:`of_session`). A memory read; never raises."""
    try:
        if root is None or not run_takes_mode(info, root):
            return NOTHING
        started = run_follows(info)
        return of_session(state, root, auto=auto, started=started)
    except Exception:
        logger.debug("Could not read a sub-agent run's mode", exc_info=True)
        return NOTHING


__all__ = [
    "refresh_job",
    "NOTHING",
    "SESSION",
    "TRUST",
    "YOLO",
    "Answer",
    "chat_mode",
    "run_follows",
    "run_senders_admitted",
    "followed_session",
    "of_run",
    "of_session",
    "owners_chat",
    "run_takes_mode",
]
