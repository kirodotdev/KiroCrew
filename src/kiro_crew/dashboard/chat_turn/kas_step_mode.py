"""How a Kiro Workflows step reads its parent chat's approval mode, agent, app and session key."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.background_tasks import running_wake_takes_no_grant
from kiro_crew.dashboard.deny_override import (
    contributors_admitted,
    slot_is_apps,
    teammate_turn_admitted,
    turn_follows_chat_mode,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_runner import effective_session_key
    from kiro_crew.dashboard.chat_turn.tool_approval import (
        _auto_approve_reason,
        _slot_is_trusted,
    )
    from kiro_crew.kas_workflows.router_base import HeldOrigin, RunOrigin


def _kas_step_mode_reader(state: Any, slot: Any) -> Callable[[bool], tuple[str, str]]:
    """How a KAS workflow step reads its parent chat's approval mode, when it asks.

    The same flags this chat's own tool calls consult, in the same precedence
    (:func:`_auto_approve_reason`), with the same channel scoping of the CLI
    launch grant (``yolo_reaches``): the process-wide override where it reaches
    this chat, or this chat's trust (session or scoped), is ``trust``;
    ``_trust_reads`` alone is ``trust_reads``; anything else is ``normal``. The
    router passes whether the step's run is a channel's, which it keeps
    from the run's first sighting (:func:`_kas_turn_channel_reader`), as the
    chat's turn passes its own ``_directive_channel_origin``. Read at request
    time, not captured, so the picker's change reaches the next step. The reader carries
    the chat, whose session keeps what its owner already allowed.

    The chat's own run was judged when it started, so a turn that runs in the chat when
    the step asks changes nothing (``answering_mode.chat_mode``'s *granted*).
    """

    from kiro_crew.dashboard import answering_mode
    from kiro_crew.kas_workflows.router_base import ChatModeReader

    def read(from_channel: bool) -> tuple[str, str]:
        granted = not from_channel
        mode = answering_mode.chat_mode(state, slot, channel_origin=from_channel, granted=granted)
        yolo = mode == answering_mode.YOLO
        if yolo or _slot_is_trusted(slot, granted=granted):
            return "trust", _auto_approve_reason(slot, yolo)
        if getattr(slot, "_trust_reads", False):
            return "trust_reads", "trust_reads"
        return "normal", ""

    return ChatModeReader(read, slot)


def _turn_works_for_another(slot: Any) -> bool:
    """Whether *slot*'s running turn does the work of someone its mode never answers for.

    A Dashboard card's turn, an untrusted channel sender's, an app's, a dashboard user's who
    is not the owner, a job's wake one of those may stand behind, and a turn that took such
    text after it opened. Not a listed channel sender's own message, whose turn takes the
    chat's tool grants. An app's own chat has only its own grants to take, so there only a
    card's turn counts. The opener's mark answers only while every teammate whose words the
    turn runs is still admitted, and for a teammate's turn its sender too
    (``deny_override.turn_follows_chat_mode``); else the turn is read as its sender's.
    """
    from kiro_crew.dashboard import card_send
    from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY

    if card_send.card_turn_running(effective_session_key(slot)):
        return True
    if slot_is_apps(slot):
        return False
    if getattr(slot, "_turn_foreign_steered", False) is True:
        return True
    if (
        getattr(slot, "_turn_mode_opener", False) is True
        and contributors_admitted(slot)
        and (
            getattr(slot, "_turn_teammate_sent", False) is not True or teammate_turn_admitted(slot)
        )
    ):
        return False
    row = getattr(slot, "_turn_row", None) or {}
    return (
        getattr(slot, "_turn_user_sent", False) is True
        or (row.get("meta") or {}).get(TURN_ACTOR_META_KEY) == "app"
        or running_wake_takes_no_grant(slot)
    )


def _kas_turn_channel_reader(slot: Any) -> Callable[[], RunOrigin | HeldOrigin]:
    """Whose work a run does that the chat's model starts now, read when it is first seen.

    The router keeps the answer with the run for its whole life
    (``router_base.RunOrigin``). Another's on a turn that works for one
    (:func:`_turn_works_for_another`). A channel's while a channel message opened the
    running turn or was steered into it, or the turn reads the end of a channel's run (the
    flags ``yolo_reaches`` reads during a turn), on any other turn that does not follow the
    chat's mode, and when no turn runs: a run first seen then cannot be put on a dashboard
    turn. Else the chat's own, held on the teammates whose words the turn runs
    (``router_base.HeldOrigin``), so a revoke reaches the run's next step.
    """
    from kiro_crew.kas_workflows.router_base import HeldOrigin, RunOrigin
    from kiro_crew.shared_crew.turn_sender import merge, still_admitted

    def read() -> RunOrigin | HeldOrigin:
        if getattr(slot, "turn_running", False) is not True:
            return RunOrigin.CHANNEL
        if _turn_works_for_another(slot):
            return RunOrigin.OUTSIDE
        from_channel = any(
            getattr(slot, name, False) is True
            for name in ("_turn_channel_origin", "_turn_channel_narrowed", "_turn_run_from_channel")
        )
        own = slot_is_apps(slot) or turn_follows_chat_mode(slot)
        if not own or from_channel:
            return RunOrigin.CHANNEL
        senders = merge(
            (
                getattr(slot, "_turn_teammate_who", ())
                if getattr(slot, "_turn_teammate_sent", False) is True
                else ()
            ),
            getattr(slot, "_turn_contributors", ()),
        )
        if not senders:
            return RunOrigin.CHAT
        return HeldOrigin(RunOrigin.CHAT, senders, lambda: still_admitted(senders))

    return read


def _kas_step_identity_reader(slot: Any) -> Callable[[], tuple[str, str, str]]:
    """How a KAS workflow step reads its parent chat's ``(agent, app, session key)``, when it asks.

    What this chat's own tool calls hand the tool gate (``tool_approval``'s
    ``on_tool_call``), its held rules and its PreToolUse hooks: ``slot.agent`` and
    ``slot._app``, each ``""`` when unset, and the key its turns run on
    (``effective_session_key``: ``dashboard:<slot>``, or a linked channel's own key).
    Read at request time, not captured, so a chat moved to another agent, app or
    channel after its turn has its next step judged where it is then.
    """

    def read() -> tuple[str, str, str]:
        return slot.agent or "", slot._app or "", effective_session_key(slot)

    return read
