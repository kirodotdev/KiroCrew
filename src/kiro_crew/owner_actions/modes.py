"""The chat's approval mode as an answer for the owner, by the repository's standing rule.

On an owner-sent dashboard turn a live YOLO or an owner-set "Trust all tools" answers a
confirm-only ask with no card and no limit (``AGENTS.md``, "YOLO and Trust stay unbound",
and the decisions it names). An owner action is such an ask, so both answer every kind that is an
approval, core's and an app's, ``low`` and ``high`` alike. Who they answer for is not
decided here: :func:`chat_mode` asks ``dashboard.grant_answers.owner_action_answered_by``,
the one decider deny-rule refusals use, so a later decision moves both:

* a live YOLO and the chat's owner-set "Trust all tools" answer on every turn that
  follows the chat's mode, a sub-agent's call and the chat's own background turns
  included (a sub-agent follows the session that started it);
* Normal, Reads and "Approve for me" answer nothing, as they answer no confirm-only ask;
* nothing answers on a card's turn, a Bot's job turn, a turn the owner did not send (a
  teammate's, a cron's, an app's), a chat no person drives, a channel conversation or a
  turn reading a channel run's end.

The class of a kind (:func:`risk_of`) is what the install card discloses:

* :data:`LOW` and :data:`HIGH`: an approval; the class tells the owner how much is at
  stake (a detach that deletes the host-pods folder, the first lend of this computer's
  sign-in, a cutover, an attach and a forget are ``high``), and no mode reads it;
* :data:`NO_QUESTION`: nobody is asked (``host.check`` without ``acknowledged``, which is
  :data:`HIGH` with it, ``host.sign_in_code``,
  ``host.attached_for_others``, and the ``ctx.hosts`` calls ``host.launch`` and
  ``host.remove``);
* :data:`OWNER_TYPES`: not an approval: the owner types a value (``pod_sign_in.set_key``),
  so no mode answers it.

Creating a standing grant is not an owner action at all: under a mode that answers, no
grant is needed, and under Normal it stays the owner's click on its card.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable

from kiro_crew.owner_actions import callers
from kiro_crew.owner_actions.model import VIA_MODE_PREFIX

LOW = "low"
HIGH = "high"
NO_QUESTION = "no_question"
OWNER_TYPES = "owner_types"
#: The classes of an approval, which a mode answers.
APPROVALS = (LOW, HIGH)

MODE_TRUST = "trust"
MODE_YOLO = "yolo"


def _detach(args: dict[str, Any], facts: dict[str, Any]) -> str:
    del facts
    return HIGH if args.get("clean") else LOW


def _set_mode(args: dict[str, Any], facts: dict[str, Any]) -> str:
    # The first lend of this computer's sign-in makes every pod act as the owner in Kiro:
    # more at stake than a switch between modes already set up, or away from the lend.
    first_lend = args.get("mode") == "host_login" and not facts.get("lend_allowed")
    return HIGH if first_lend else LOW


def _fixed(risk: str) -> Callable[[dict[str, Any], dict[str, Any]], str]:
    def read(args: dict[str, Any], facts: dict[str, Any]) -> str:
        del args, facts
        return risk

    return read


def _check(args: dict[str, Any], facts: dict[str, Any]) -> str:
    # ``acknowledged: true`` asks the owner to let the host receive the pods' Kiro API key:
    # an approval, and a high one. A plain check asks nobody.
    del facts
    return HIGH if args.get("acknowledged") is True else NO_QUESTION


#: The class of each core kind. A kind not listed here is :data:`HIGH`.
CORE_RISK: dict[str, Callable[[dict[str, Any], dict[str, Any]], str]] = {
    "host.check": _check,
    "host.sign_in_code": _fixed(NO_QUESTION),
    "host.attached_for_others": _fixed(NO_QUESTION),
    "host.launch": _fixed(NO_QUESTION),
    "host.remove": _fixed(NO_QUESTION),
    "host.attach": _fixed(HIGH),
    "host.forget": _fixed(HIGH),
    "host.detach": _detach,
    "pod_sign_in.set_mode": _set_mode,
    "pod_sign_in.set_key": _fixed(OWNER_TYPES),
    "pod_sign_in.remove_key": _fixed(HIGH),
    "gateway.restart": _fixed(LOW),
    "gateway.cutover": _fixed(HIGH),
}


def risk_of(kind: str, args: dict[str, Any], facts: dict[str, Any]) -> str:
    """The class of one request: :data:`LOW`, :data:`HIGH`, :data:`NO_QUESTION` or
    :data:`OWNER_TYPES`."""
    read = CORE_RISK.get(kind)
    return read(args, facts) if read is not None else HIGH


def answers(mode: str, risk: str) -> bool:
    """Whether a chat in *mode* (``"yolo"``, ``"trust"`` or ``""``) answers a *risk* kind:
    either mode answers every approval, and nothing else."""
    return mode in (MODE_YOLO, MODE_TRUST) and risk in APPROVALS


#: Whose call an ask is, as ``override_answered_by`` reads an event: the agent's own.
_OWN_CALL = SimpleNamespace(child_calls_marked=True, sub_session_id="", native_child_call=False)


def _run_mode(state: Any, chat: callers.AskingChat) -> str:
    """``"yolo"`` or ``"trust"`` when that mode answers now for the sub-agent run *chat*
    asks from, else ``""``. Never raises."""
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.deny_override import live_run_on

    try:
        info = live_run_on(state, chat.session_key)
        if info is None:
            return ""
        root = answering_mode.followed_session(info, state)
        mode = answering_mode.of_run(state, info, root).mode
    except Exception:  # noqa: BLE001 - a run that cannot be read takes no mode
        return ""
    return mode if mode in (MODE_YOLO, MODE_TRUST) else ""


def chat_mode(state: Any, chat: callers.AskingChat) -> str:
    """``"yolo"`` or ``"trust"`` when that mode answers for the owner in *chat*, else ``""``.

    ``dashboard.grant_answers.owner_action_answered_by`` decides, on the chat's running
    turn (``_running_turn``). A sub-agent's run must be one a mode may answer for
    (``callers.run_follows_owner``), and its mode is the run's own
    (``answering_mode.of_run``), read from the session it follows whether or not that
    chat runs a turn now. A channel conversation is asked on its channel instead.
    """
    from kiro_crew.dashboard.grant_answers import owner_action_answered_by

    if chat.kind in (callers.CHANNEL, callers.NOT_OWNER, callers.UNATTRIBUTABLE):
        return ""
    if chat.session_key.startswith("subagent:"):
        # The run's own origin first: a run a teammate's, a card's, an app's or a
        # channel's turn started takes no mode, whatever turn its chat runs now.
        return _run_mode(state, chat) if callers.run_follows_owner(state, chat) else ""
    slot = callers.asking_slot(state, chat)
    if slot is None:
        return ""
    mode = owner_action_answered_by(state, slot, getattr(slot, "_running_turn", None), _OWN_CALL)
    return mode if mode in (MODE_YOLO, MODE_TRUST) else ""


async def request_risk(req: Any) -> str:
    """The risk class of *req*: an app kind's declared class, else core's."""
    from kiro_crew.owner_actions.request_kinds import REQUEST_KINDS, spec_of

    if req.kind not in REQUEST_KINDS:
        spec = await spec_of(req.app, req.kind)
        return spec.risk if spec is not None and spec.risk in APPROVALS else HIGH
    return risk_of(req.kind, req.args, req.facts)


async def mode_decider(state: Any, req: Any, chat: callers.AskingChat) -> str:
    """The request flow's decider: ``mode:<mode>`` when the chat's mode answers *req*."""
    mode = chat_mode(state, chat)
    if mode and answers(mode, await request_risk(req)):
        return VIA_MODE_PREFIX + mode
    return ""


__all__ = [
    "APPROVALS",
    "CORE_RISK",
    "HIGH",
    "LOW",
    "MODE_TRUST",
    "MODE_YOLO",
    "NO_QUESTION",
    "OWNER_TYPES",
    "answers",
    "chat_mode",
    "mode_decider",
    "request_risk",
    "risk_of",
]
