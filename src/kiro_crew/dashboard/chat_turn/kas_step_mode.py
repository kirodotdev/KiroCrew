"""How a Kiro Workflows step reads its parent chat's approval mode, agent, app and session key."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_runner import effective_session_key
    from kiro_crew.dashboard.chat_turn.tool_approval import (
        _auto_approve_reason,
        _slot_is_trusted,
    )


def _kas_step_mode_reader(state: Any, slot: Any) -> Callable[[bool], tuple[str, str]]:
    """How a KAS workflow step reads its parent chat's approval mode, when it asks.

    The same flags this chat's own tool calls consult, in the same precedence
    (:func:`_auto_approve_reason`), with the same channel scoping of the CLI
    launch grant (``yolo_reaches``): the process-wide override where it reaches
    this chat, or this chat's trust (session or scoped), is ``trust``;
    ``_trust_reads`` alone is ``trust_reads``; anything else is ``normal``. The
    router passes whether channel content started the step's run, which it keeps
    from the run's first sighting (:func:`_kas_turn_channel_reader`), as the
    chat's turn passes its own ``_directive_channel_origin``. Read at request
    time, not captured, so the picker's change reaches the next step.
    """

    def read(from_channel: bool) -> tuple[str, str]:
        yolo = bool(
            state.is_yolo_active() and state.yolo_reaches(slot, channel_origin=from_channel)
        )
        if yolo or _slot_is_trusted(slot):
            return "trust", _auto_approve_reason(slot, yolo)
        if getattr(slot, "_trust_reads", False):
            return "trust_reads", "trust_reads"
        return "normal", ""

    return read


def _kas_turn_channel_reader(slot: Any) -> Callable[[], bool]:
    """Whether channel content reached the chat's running turn, read when a run is first seen.

    The router keeps the answer with each run its chat's model starts, for the
    run's whole life, and hands it to :func:`_kas_step_mode_reader`. True while a
    channel message opened the running turn or was steered into it, or the turn
    reads the end of a run channel content started (the flags ``yolo_reaches``
    reads during a turn), and when no turn runs: a run first seen then cannot be
    put on a dashboard turn.
    """

    def read() -> bool:
        if getattr(slot, "turn_running", False) is not True:
            return True
        return any(
            getattr(slot, name, False) is True
            for name in ("_turn_channel_origin", "_turn_channel_narrowed", "_turn_run_from_channel")
        )

    return read


def _kas_card_turn_reader(slot: Any) -> Callable[[], bool]:
    """Whether a Dashboard card's turn runs on the chat's session, read when a run is first seen.

    The mark the card's turn holds for its whole length (``card_send.card_turn``), on
    the key its turns run on. The router stops a run first seen while it is set.
    """
    from kiro_crew.dashboard import card_send

    def read() -> bool:
        return card_send.card_turn_running(effective_session_key(slot))

    return read


def _kas_step_unattended_reader(slot: Any) -> Callable[[], bool]:
    """Whether nobody drives the chat's turns, read when a KAS workflow step asks.

    ``slot.unattended``, as this chat's own tool calls read it (``tool_approval``'s
    soft confirm): an app's chat no person has opened runs a cloud command that
    cannot be undone with an audit row instead of asking, and so does its step.
    """

    def read() -> bool:
        return slot.unattended is True

    return read


def _kas_turn_self_wake_reader(slot: Any, *, self_wake: bool) -> Callable[[], bool]:
    """Whether the chat's running turn is a monitor's self-wake, read when a run is first seen.

    *self_wake* is the turn's ``_directive_self_wake``, which this chat's own tool calls
    read beside ``slot.unattended`` (``tool_approval``'s soft confirm). The router keeps
    the answer with each run the turn's model starts, and a step of such a run runs a
    cloud command that cannot be undone with an audit row instead of asking, as the
    turn does. False once no turn runs.
    """

    def read() -> bool:
        return self_wake and getattr(slot, "turn_running", False) is True

    return read


def _kas_turn_job_wake_reader(slot: Any) -> Callable[[str], bool]:
    """Whether a background job's wake with no Trust or YOLO runs on the chat's KAS session.

    The rule this chat's own tool calls follow in such a turn (``tool_approval``): a
    turn Kiro Agent started for a job takes neither unless
    ``background_tasks.wake_follows_chat_mode`` holds, read when this is. The router
    reads it on the reader loop when a run is first noted, usually at its
    ``run_workflow`` call's first frame, with the KAS session that frame names, keeps
    the answer with the run, and judges the run's steps as Normal.

    The wake runs from the ``turn_start`` the job store took as one
    (``kas_background_jobs.observe_frame``) to Kiro Agent's ``turn_end``
    (``BackgroundTaskStore.in_wake_turn``), so a run started before the chat's turn
    marks the wake, or after a Stop ended that turn while Kiro Agent's goes on, is
    read as the wake's. The turn's own mark (``slot._turn_kas_wake_sid``, while the
    turn runs) counts too, for a session the store no longer holds.
    """
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import background_tasks

    def read(session_id: str) -> bool:
        marked = getattr(slot, "turn_running", False) is True and bool(
            getattr(slot, "_turn_kas_wake_sid", "")
        )
        if not marked and not (session_id and bt.STORE.in_wake_turn(session_id)):
            return False
        return not background_tasks.wake_follows_chat_mode(slot)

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
