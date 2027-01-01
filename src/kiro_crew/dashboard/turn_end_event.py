"""``chat.turn.completed``: the frame a dashboard chat sends when one of its turns ends.

The gateway sends it once for every turn that STARTED, and for no other. A turn
started when its crew-log turn opened (``turn/started``, in ``_turn_dispatch_gates``
just before the stream). It carries ids only: the chat's slot key, the turn, and a
result word. Never message text, a title, a tool or a model.

A message the gateway refused, expired, cancelled or dropped before its turn started
sends none: the sender learns that from its own send call, and ``chat_done`` still
ends the cycle. Neither does a local slash command, nor an agent-started turn that
ran nothing.

``turn`` is the slot's turn generation, the number ``chat_done`` and the slot read
(``GET /api/chat/slots/{slot}``) already call ``turn``. ``result`` is one of
:data:`RESULTS`, the words the Crew API's ``turn.completed`` uses.

Who receives it is the slot-scoped event gate's decision
(``ws_event_scope._SLOT_SCOPED_EVENTS``): an App sees it for exactly the chats whose
``chat_done`` it already sees. It is sent from ``_end_turn_tail``, after the turn's
rows are in the slot and before the queue hand-off starts the next turn, so a read
made on the frame returns the turn's reply, and turn N's frame precedes every frame
of turn N+1. ``chat_done`` is unchanged: it still says the chat went idle, once per
queue cycle.

``_turn_close_crew_log`` records the result (:func:`note_turn_closed`), from the
turn's stop reason and whether a terminal event arrived (:func:`ran_result`), the
only place every started turn passes once; if the finally is cut short before the
closer runs, the tail still sends one frame for a turn that opened
(``turn_exit.reached_provider``): ``cancelled`` when ``asyncio.CancelledError``
cut it short, or ``failed`` when another exception did. A turn a gateway shutdown cuts off
before it lands sends none: the shutdown skips that turn's transcript save, so a
read on the frame could miss the reply, and after the restart the turn reads as
interrupted.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final

from kiro_crew.agent_sdk import TURN_STOP_REASON_END_TURN
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    LIMIT_STOP_REASONS,
    STOP_CLASS_CANCELLED,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_CANCELLED,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TIMEOUT,
    classify_stop_reason,
)
from kiro_crew.llm_helpers import usage_has_billing
from kiro_crew.model_registry import CLAUDE_CODE_PASSTHROUGH_ALIASES, catalog_key
from kiro_crew.session import process_shutdown_requested

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import _ChatTurn, _TurnExit
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The longest model id or version :func:`served_by` gives (``turn_stats._MAX_MODEL_ID_LEN``).
MAX_NAME_CHARS: Final = 256

# A plain module-level string, so the broadcast-classification test resolves it.
CHAT_TURN_COMPLETED = "chat.turn.completed"

RESULT_COMPLETED = "completed"
RESULT_CANCELLED = "cancelled"
RESULT_FAILED = "failed"
RESULT_INCOMPLETE = "incomplete"
RESULTS = frozenset({RESULT_COMPLETED, RESULT_CANCELLED, RESULT_FAILED, RESULT_INCOMPLETE})

#: What ``turn_exit.ended`` holds once the frame was decided, so a second call sends nothing.
_ANNOUNCED = "announced"


def ran_result(stop_reason: str, *, terminal: bool) -> str:
    """The result of a turn that ran, from its stop reason and whether it ended cleanly.

    *terminal* says the engine sent the turn's terminal event. A cancel wins over
    everything (a Stop can land without one); then a turn with no terminal event
    failed; then a limit stop is ``incomplete``; then the shared stop-reason mapping
    (``classify_stop_reason``) says ``completed`` for a normal end and ``failed``
    for the rest.
    """
    if stop_reason == STOP_REASON_CANCEL_UNACKED:
        # A person asked to stop and the engine did not answer the cancel.
        return RESULT_CANCELLED
    stop_class = classify_stop_reason(stop_reason)
    if stop_class.name == STOP_CLASS_CANCELLED:
        return RESULT_CANCELLED
    if not terminal:
        return RESULT_FAILED
    if stop_reason in LIMIT_STOP_REASONS:
        # The turn's steps ran and its reply was cut short.
        return RESULT_INCOMPLETE
    return RESULT_COMPLETED if stop_class.is_success else RESULT_FAILED


def _engine_ended(event: Any) -> bool:
    """Whether the engine itself ended the prompt with *event*, the turn's terminal, so its
    figures and model are whole.

    The gateway ends one it gave up on with a stop reason of its own, with none, or with
    ``end_turn`` marked synthetic.
    """
    if event.synthetic_completion:
        return False
    reason = str(event.stop_reason or "")
    if reason in ("", STOP_REASON_STALE_RECOVER, STOP_REASON_TIMEOUT):
        return False
    return not reason.startswith("error:")


def _one_claude_model(a: str, b: str) -> bool:
    """Whether the ``catalog_key`` forms *a* and *b* name one model: they are equal, or one adds
    only a release date or a revision, which the other leaves open."""
    short, long = sorted((a, b), key=len)
    if not long.startswith(short):
        return False
    glue, *tail = long[len(short) :].split("-")
    return not glue and all(
        (len(part) == 8 and part.isdigit())
        or (part[:1] == "v" and part[1:].replace(":", "").isdigit())
        for part in tail
    )


def _claude_model(setting: str | None, answered: object) -> str | None:
    """The model of a Claude Code turn: *setting* while it names the model that
    *answered*, else the one that answered. *setting* alone when none was told,
    and None when what was told is no usable name."""
    if not isinstance(answered, str):
        return setting
    if not answered:
        return None
    if setting:
        wanted, got = catalog_key(setting), catalog_key(answered)
        if _one_claude_model(wanted, got) or (
            wanted in CLAUDE_CODE_PASSTHROUGH_ALIASES and wanted in got.split("-")
        ):
            return setting
    return answered


def served_by(client: object) -> dict[str, str]:
    """The ``model``, ``engine`` and ``engine_version`` *client*'s last prompt ran on, each
    left out when it is not known. Never raises.

    The model is one the engine confirmed: the one it moved the prompt onto, else the one
    its session serves (for Claude Code, see ``_claude_model``). Never the one that was only
    asked for, and not ``auto``. A name the redactor changed, or one too long to be real, is
    left out whole: part of it is not a name.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, config_option_value
    from kiro_crew.agent_sdk.kas_engine import reported_version
    from kiro_crew.dashboard.engine_fallback import hook_session_model
    from kiro_crew.metrics.harness import (
        HARNESS_CLAUDE_CODE,
        HARNESS_OTHER,
        HARNESS_UNKNOWN,
        harness_of,
    )
    from kiro_crew.platform.context import redact_via_context

    try:
        harness = harness_of(client)
        model = hook_session_model(client, in_prompt=True)
        held = client if hasattr(client, "acp_config_options") else getattr(client, "client", None)
        chosen = config_option_value(getattr(held, "acp_config_options", None), "model")
        listed = getattr(client, "available_models", None)
        if not chosen and not (listed() if callable(listed) else listed):
            # The session told of no model, in its ``model`` option (all KAS sends) or in a
            # list. ``served_model`` is then what Crew gave the engine as it started
            # (Strands), which the engine never confirms.
            model = None
        if harness in (ACP_BACKEND_CLAUDE, HARNESS_CLAUDE_CODE):
            # Claude Code can move a session to another model by itself. Its adapter then
            # changes the session's ``model`` option, and ``served_model`` keeps the old one.
            if model and chosen and chosen.lower() != model.lower():
                model = None
            # Its name for "no model was set", which says as little as ``auto``.
            if model and model.lower() == "default":
                model = None
            told = client if hasattr(client, "last_prompt_stats") else held
            stats = getattr(told, "last_prompt_stats", None)
            model = _claude_model(model, getattr(stats, "answered_by", None))
        found = {
            "model": model,
            "engine": "" if harness in (HARNESS_UNKNOWN, HARNESS_OTHER) else harness,
            "engine_version": reported_version(client),
        }
        return {
            name: value
            for name, value in found.items()
            if isinstance(value, str)
            and 0 < len(value) <= MAX_NAME_CHARS
            and redact_via_context(value) == value
        }
    except Exception:  # noqa: BLE001 - what served a turn never fails its end
        logger.debug("what served the turn was not read", exc_info=True)
        return {}


def note_engine_end(turn: _ChatTurn, event: Any) -> None:
    """Keep what *event*, the turn's terminal, says the prompt used and what served it, when
    the engine itself ended it.

    The turn's stream loop calls it as *event* arrives, before any await: a cancel that lands
    while the turn's usage is saved then loses neither.
    """
    if not _engine_ended(event):
        return
    turn.turn_exit.engine_ended = True
    turn.turn_exit.billed = event.usage if usage_has_billing(event.usage) else None
    turn.turn_exit.ran_on = served_by(turn.client)


def dashboard_stop_reason(turn: _ChatTurn, reason: str) -> str:
    """The applied quiet end completes the work even if its prompt cancel goes unanswered.

    History and billing still read the engine's own terminal.
    """
    if reason == STOP_REASON_CANCELLED and getattr(turn, "_quiet_repeat", False):
        return TURN_STOP_REASON_END_TURN
    return reason


def note_turn_closed(turn: _ChatTurn) -> None:
    """Record how a turn that ran ended and what served it; a turn that never opened
    records nothing.

    Called from ``_turn_close_crew_log`` before it consumes the terminal payload.
    """
    terminal = turn._crew_log_terminal
    if terminal is None and not turn._crew_log_turn_open:
        # It never started: no crew-log turn opened.
        return
    reason = turn._stop_reason or str((terminal or {}).get("stop_reason") or "")
    if terminal is not None:
        reason = dashboard_stop_reason(turn, reason)
    turn.turn_exit.ended = ran_result(reason, terminal=terminal is not None)
    if turn.turn_exit.engine_ended:
        # ``note_engine_end`` read it as the prompt ended.
        return
    ran_on = served_by(getattr(turn, "client", None))
    # What then recovers the session may have put it on another model already: that one did
    # not serve this turn.
    ran_on.pop("model", None)
    turn.turn_exit.ran_on = ran_on


def announce_turn_end(state: DashboardState, slot: _ChatSlot, turn_exit: _TurnExit) -> str | None:
    """Send the turn's ``chat.turn.completed`` frame, once, if it started; the result
    word it sent, else ``None``. The Crew API's event follows exactly these frames
    (``crew_api_chat_turn_events``)."""
    result = turn_exit.ended
    if result == _ANNOUNCED:
        return None
    turn_exit.ended = _ANNOUNCED
    if process_shutdown_requested(state.sessions) and not turn_exit.landed:
        # The shutdown ended it and skips its transcript save, so a read on the
        # frame could miss the reply; the restart reads it as interrupted.
        return None
    if result is None and turn_exit.reached_provider:
        # It started (``_turn_dispatch_gates`` set this as it opened the crew-log
        # turn), but ``_run_chat``'s finally was cut short before the closer ran,
        # by CancelledError (cancelled) or another exception (failed).
        result = RESULT_FAILED if turn_exit.failed else RESULT_CANCELLED
    if result is None:
        return None
    payload: dict[str, Any] = {"slot": slot.key, "turn": slot._turn_generation, "result": result}
    state.broadcast_ws(CHAT_TURN_COMPLETED, payload)
    return result
