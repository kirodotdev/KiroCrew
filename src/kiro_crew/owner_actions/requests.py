"""An app tool's request for an owner action: decide, ask the owner where the chat is, wait.

The flow for one request (``POST /api/owner-actions/agent/request``):

1. The app is the one that declares the calling tool; the kind must be one its manifest
   lists under ``ownerActions`` (``kind_not_declared``); the arguments must pass the kind's
   check (``invalid_argument``).
2. The asking chat is read from the attested session (:mod:`~kiro_crew.owner_actions.callers`).
   An app's own chat or a teammate's turn is ``not_owner_chat``; a named but unattested
   session is ``caller_unattributable``.
3. A read the calling app may make on its own host (``host.check``, ``host.sign_in_code``)
   runs at once, with no question (``via=tool``).
4. The facts the owner needs are resolved now (a refusal here asks no one).
5. A standing grant may answer for the owner (:mod:`~kiro_crew.owner_actions.grants`), or
   the chat's approval mode, as it answers a confirm-only ask
   (:mod:`~kiro_crew.owner_actions.modes`).
6. With no owner to ask (a sub-agent, a scheduled run, a background turn), the answer is
   ``owner_absent``, naming the grant that would cover it.
7. Otherwise a carrier asks the owner in the asking chat: a card in a dashboard chat, the
   channel's own prompt in a channel conversation. None that can: ``no_approval_surface``.
8. The request waits for the answer up to its wait (the tool's own timeout less a margin,
   never more than the tool approval timeout), then answers ``owner_no_answer``; the
   question stays, and a later yes still acts (on the facts the owner saw, or not at all).
   The same question asked again while its card is open is that card's: no second one.

An action that outlasts the wait goes on, and the tool hears ``approved``: the owner said
yes and the end is not known yet. The asking chat's next turn reads how it ended.

Every answer is one :func:`outcome`: ``{"state", "kind", "request_id", ...}``.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional, Protocol

from kiro_crew.change_card_owner_action import OUTCOME_UNKNOWN
from kiro_crew.owner_actions import callers
from kiro_crew.owner_actions.model import SYSTEM, VIA_TOOL, Actor, Answerer, session_digest
from kiro_crew.owner_actions.request_kinds import BadRequest, RequestKind, spec_of

logger = logging.getLogger(__name__)

# Result states.
DONE = "done"
APPROVED = "approved"
ASKED = "asked"
DECLINED = "declined"
OWNER_NO_ANSWER = "owner_no_answer"
OWNER_ABSENT = "owner_absent"
REFUSED = "refused"
STATES = (DONE, APPROVED, ASKED, DECLINED, OWNER_NO_ANSWER, OWNER_ABSENT, REFUSED)

# Refusal codes the flow itself gives (an action's own codes pass through unchanged).
UNKNOWN_KIND = "unknown_kind"
KIND_NOT_DECLARED = "kind_not_declared"
NOT_OWNER_CHAT = "not_owner_chat"
CALLER_UNATTRIBUTABLE = "caller_unattributable"
NO_APPROVAL_SURFACE = "no_approval_surface"
FACTS_CHANGED = "facts_changed"
NEEDS_DASHBOARD = "needs_dashboard"
INVALID_ARGUMENT = "invalid_argument"
APP_NOT_ENABLED = "app_not_enabled"
#: The facts were still being read when the asking tool's time ran out: nobody was asked.
FACTS_NOT_IN_TIME = "facts_not_in_time"

#: How long a question stays answerable after it was asked.
REQUEST_TTL_SECS = 3600.0
#: The most requests kept at once; the oldest finished ones go first.
MAX_REQUESTS = 256
#: The least an action that needs no question gets before its tool stops waiting: the relay
#: waits longer than this past the tool's own wait.
MIN_ACT_SECS = 5.0

_SENTENCES = {
    APPROVED: (
        "This was allowed and is still being done. This chat's next turn reads how it "
        "ended; if nothing comes, check before you ask again."
    ),
    OUTCOME_UNKNOWN: (
        "This was allowed, but whether it was done is not known; check before asking again."
    ),
    DECLINED: "The owner said no; do not ask again in this turn.",
    OWNER_NO_ANSWER: (
        "The owner did not answer in time. The question stays in the chat for an hour, and "
        "a yes then still does it."
    ),
    UNKNOWN_KIND: "There is no owner action of that kind.",
    KIND_NOT_DECLARED: "This app did not declare that owner action, or the owner did not approve it.",
    NOT_OWNER_CHAT: "Only the owner's own chat can ask for this.",
    CALLER_UNATTRIBUTABLE: "The calling chat could not be verified.",
    NO_APPROVAL_SURFACE: "This chat cannot ask the owner; ask in the owner's dashboard chat.",
    FACTS_CHANGED: "What the owner saw has changed since, so nothing was done; ask again.",
    NEEDS_DASHBOARD: "The owner types this in their dashboard chat; ask from there.",
    APP_NOT_ENABLED: "The app is not enabled, so nothing was done.",
    FACTS_NOT_IN_TIME: (
        "What the owner would see could not be read in time, so nobody was asked and "
        "nothing was done."
    ),
}


def sentence(code: str) -> str:
    return _SENTENCES.get(code, "")


def outcome(
    state: str,
    kind: str,
    request_id: str = "",
    *,
    via: str = "",
    result: Optional[dict[str, Any]] = None,
    code: str = "",
    error: str = "",
    **extra: Any,
) -> dict[str, Any]:
    """One answer to the asking tool. Only the keys that apply are present."""
    out: dict[str, Any] = {"state": state, "kind": kind}
    if request_id:
        out["request_id"] = request_id
    if via:
        out["via"] = via
    if result is not None:
        out["result"] = result
    if code:
        out["code"] = code
    text = error or sentence(code) or sentence(state)
    if text:
        out["error" if state == REFUSED else "message"] = text
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


@dataclass
class OwnerRequest:
    """One question to the owner: what is asked, for whom, where, and how it ended."""

    id: str
    kind: str
    app: str
    tool: str
    args: dict[str, Any]
    facts: dict[str, Any]
    line: str
    session_key: str
    slot_key: str
    app_label: str = ""
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    carrier: str = ""
    card_id: str = ""
    answer: Optional[dict[str, Any]] = None
    waiter: Optional[asyncio.Future] = None
    #: How many tools wait on :attr:`waiter`: the same question asked twice is one request.
    waiting: int = 0
    #: Whether the owner's yes is being acted on now.
    acting: bool = False
    #: A carrier's own task that waits for the owner's press (a channel prompt).
    pending: Any = None
    #: Who sent the asking turn (``callers.turn_sender``): the answerer of a yes no person
    #: gave (a grant, the chat's mode, a question-free read).
    turn_by: Answerer = SYSTEM
    #: Whether :func:`run_now` already told the asking chat how the yes ended (a restart).
    told: bool = False

    @property
    def session(self) -> str:
        return session_digest(self.session_key)

    def actor(self, via: str, by: Optional[Answerer] = None) -> Actor:
        """The actor for a yes that came *via*, given by *by* (the asking turn's sender for
        none)."""
        who = by or self.turn_by
        return Actor(
            via=via,
            caller=who.caller,
            host_owner=who.host_owner,
            app=self.app,
            tool=self.tool,
            session=self.session,
        )


def _registry(state: Any) -> dict[str, OwnerRequest]:
    reg = getattr(state, "owner_action_requests", None)
    if not isinstance(reg, dict):
        reg = {}
        state.owner_action_requests = reg
    return reg


def find(state: Any, request_id: str) -> Optional[OwnerRequest]:
    return _registry(state).get(request_id)


def remember(state: Any, req: OwnerRequest) -> bool:
    """Keep *req*, or answer ``False`` when :data:`MAX_REQUESTS` are kept and none may
    go. A request a tool waits on, or whose yes is being acted on, is never dropped for
    it: a tool that asks the same meanwhile waits on that one."""
    reg = _registry(state)
    now = time.time()
    idle = [r for r in reg.values() if not r.acting and not r.waiting]
    for old in idle:
        if old.expires_at and old.expires_at < now:
            reg.pop(old.id, None)
    # Room is made from the answered ones first, then the oldest nobody waits on.
    for old in sorted(idle, key=lambda r: r.answer is None):
        if len(reg) < MAX_REQUESTS:
            break
        reg.pop(old.id, None)
    if len(reg) >= MAX_REQUESTS and req.id not in reg:
        return False
    reg[req.id] = req
    return True


def settle(state: Any, request_id: str, answer: dict[str, Any]) -> bool:
    """Record *answer* for a request; ``True`` when a tool was still waiting for it."""
    req = find(state, request_id)
    if req is None or req.answer is not None:
        return False
    req.answer = answer
    waiter = req.waiter
    if waiter is not None and not waiter.done():
        waiter.set_result(answer)
        return True
    return False


class Carrier(Protocol):
    """Asks the owner one request where the asking chat is; ``True`` once it is shown."""

    name: str

    def serves(self, chat: callers.AskingChat) -> bool: ...

    async def ask(self, state: Any, req: OwnerRequest) -> bool: ...

    async def standing(self, state: Any, req: OwnerRequest) -> Optional[OwnerRequest]:
        """The open question that asks exactly what *req* does, or ``None``: what an
        :meth:`ask` that was refused may have repeated."""
        ...

    async def still_open(self, state: Any, req: OwnerRequest) -> Optional[dict[str, Any]]:
        """``None`` while the question stands, else the answer it ended with."""
        ...


#: The carriers, in the order they are tried. A later step registers each one.
CARRIERS: list[Carrier] = []


def register_carrier(carrier: Carrier) -> None:
    if all(c.name != carrier.name for c in CARRIERS):
        CARRIERS.append(carrier)


def ensure_carriers() -> None:
    """Register core's own deciders and carriers: standing grants, then the chat's approval
    mode; the card, then the channel."""
    from kiro_crew.owner_actions import cards, channel_carrier, grants, modes

    for decider in (grants.grant_decider, modes.mode_decider):
        if decider not in DECIDERS:
            DECIDERS.append(decider)
    register_carrier(cards.CARRIER)
    register_carrier(channel_carrier.CARRIER)


#: A decider that may answer for the owner before anyone is asked (a standing grant, the
#: chat's approval mode): it returns the ``via`` to perform with, or ``""`` to go on.
Decider = Callable[[Any, OwnerRequest, callers.AskingChat], Awaitable[str]]
DECIDERS: list[Decider] = []


def _declared_kinds(app: str) -> frozenset[str]:
    """The kinds *app*'s manifest lists under ``ownerActions`` that the owner approved:
    the install card's, or the app page's for a kind an update added. Blocking."""
    from kiro_crew.apps.owner_actions_manifest import approved_kinds

    try:
        return approved_kinds(app)
    except Exception:  # noqa: BLE001 - an unreadable manifest or set declares nothing
        logger.warning("owner action kinds of %s unreadable; none apply", app, exc_info=True)
        return frozenset()


#: The kinds a tool may ask for on another app's behalf (``for_app``), and the one entry
#: that lets it: the attach lane's own cross-app entry, on the calling app's install card.
CROSS_APP_KINDS = frozenset({"host.attach", "host.detach", "host.check"})
CROSS_APP_ENTRY = "/api/hosts/attached"
#: The read of the hosts an app attached for another app: the same one approval allows it.
CROSS_APP_READS = frozenset({"host.attached_for_others"})


async def _may_ask(app: str, kind: str, args: Any) -> bool:
    """Whether *app*'s tools may ask for *kind* with *args*.

    For the app's own: the kind is in its approved ``ownerActions``. For another app's
    host (``for_app``): the one thing the owner approved for that is the calling app's
    exact ``=/api/hosts/attached`` entry, as the attach lane's cross-app rule reads it
    (``core_route_grants.app_holds_exact_entry``); its ``ownerActions`` need not list it.
    ``for_app`` names another app only for core's kinds: an app's own kind may take an
    argument of that name, which its own route reads.
    """
    from kiro_crew.apps.owner_actions_manifest import is_core_kind

    target = args.get("for_app") if isinstance(args, dict) else None
    if target is not None and target != app and is_core_kind(kind):
        if kind not in CROSS_APP_KINDS:
            return False
        from kiro_crew.apps.core_route_grants import app_holds_exact_entry

        return await asyncio.to_thread(app_holds_exact_entry, app, CROSS_APP_ENTRY)
    if kind in CROSS_APP_READS:
        from kiro_crew.apps.core_route_grants import app_holds_exact_entry

        if await asyncio.to_thread(app_holds_exact_entry, app, CROSS_APP_ENTRY):
            return True
    return kind in await asyncio.to_thread(_declared_kinds, app)


def _app_enabled(app: str) -> bool:
    """Whether *app* is still enabled. Blocking."""
    from kiro_crew.apps.manager import is_app_enabled

    return is_app_enabled(app)


def _app_label(app: str) -> str:
    from kiro_crew.apps.manager import get_app_manifest
    from kiro_crew.owner_actions.request_kinds import shown

    try:
        manifest = get_app_manifest(app)
        label = str(getattr(manifest, "displayName", "") or "") if manifest else ""
    except Exception:  # noqa: BLE001 - a name the owner knows is enough
        label = ""
    return shown(label or app)


def grant_needed(kind: str, app_label: str, args: dict[str, Any]) -> str:
    """The one sentence a parent chat can act on when no owner is present to ask."""
    from kiro_crew.owner_actions.grants import GRANTABLE

    if kind not in GRANTABLE:
        return (
            f"No owner is present here to ask, and no standing grant can allow {kind}. "
            "Ask from the owner's own dashboard chat."
        )
    scope = ""
    if kind == "host.attach":
        scope = f" machines matching {args.get('destination') or '<pattern>'}"
    if args.get("for_app"):
        scope += f" for {args['for_app']}"
    return (
        f"No owner is present here to ask. Ask the owner in the dashboard chat to allow "
        f"{app_label} to {kind}{scope} without asking, or ask from the owner's own chat."
    )


async def run_now(
    state: Any, req: OwnerRequest, via: str, secret: str = "", *, by: Optional[Answerer] = None
) -> dict[str, Any]:
    """Perform *req* on the yes that came *via* and turn the action's answer into an outcome.

    *by* is who gave the yes: the person who pressed the card, the machine owner on a
    channel; for none, the asking turn's sender (``req.turn_by``). Every audit row and
    notice of the action names them. *secret* is the value typed into the card of a secret
    kind: it reaches the action's arguments here and nothing else, and the outcome says only
    whether it saved.
    """
    from kiro_crew.owner_actions import notes
    from kiro_crew.owner_actions.executor import perform

    kind = await spec_of(req.app, req.kind)
    if kind is None:
        return outcome(REFUSED, req.kind, req.id, via=via, code=UNKNOWN_KIND)
    if not await _may_ask(req.app, req.kind, req.args):
        # Read again at the yes: an update that changed the kind's declaration holds it
        # back until the owner approves it, so a late yes never runs the changed one.
        return outcome(REFUSED, req.kind, req.id, via=via, code=KIND_NOT_DECLARED)
    if not await asyncio.to_thread(_app_enabled, req.app):
        # Read after the facts were read again: an app disabled meanwhile acts on nothing.
        return outcome(REFUSED, req.kind, req.id, via=via, code=APP_NOT_ENABLED)
    actor = req.actor(via, by)
    if kind.secret:
        return await _run_secret(state, kind, req, actor, secret)
    ends_turn = req.kind in notes.ENDS_TURN
    told = notes.restart_text(req, actor) if ends_turn else ""
    if ends_turn:
        # The restart can end this process before the answer reaches anyone: the line
        # the asking chat's resumed turn reads is on disk first.
        await asyncio.to_thread(notes.keep, req, told)
    if kind.run is not None:
        # An app's own kind: core calls the app's declared route as the owner.
        status, body = await _ended(req, kind.run(state, req, actor))
    else:
        args = kind.perform_args(req.args, req.facts, req.app)
        status, body = await _ended(req, perform(state, req.kind, args, actor))
    if ends_turn:
        # A cutover that could only stage the new checkout (``staged_only``) restarted
        # nothing: its answer carries the manual restart, and no restart line is told.
        # Nor did the cancel of a staged cutover (``cancelled``).
        staged = isinstance(body, dict) and (
            body.get("staged_only") is True or body.get("cancelled") is True
        )
        if 200 <= status < 300 and not staged:
            notes.leave(state, req, told)
            req.told = True
        else:
            await asyncio.to_thread(notes.forget_kept, req.id)
    if _not_known(status, body):
        return outcome(APPROVED, req.kind, req.id, via=via, code=OUTCOME_UNKNOWN)
    if req.kind == "host.sign_in_code":
        body = _sign_in_view(body)
    if 200 <= status < 300:
        return outcome(DONE, req.kind, req.id, via=via, result=body)
    code = str(body.get("code") or "action_failed")
    return outcome(
        REFUSED,
        req.kind,
        req.id,
        via=via,
        code=code,
        error=str(body.get("error") or ""),
        result=body,
    )


async def _ended(
    req: OwnerRequest, action: Awaitable[tuple[int, dict[str, Any]]]
) -> tuple[int, dict[str, Any]]:
    """*action*'s answer; one that raised may have been done, so its end is not known."""
    try:
        return await action
    except Exception as exc:  # noqa: BLE001 - the owner said yes: every end is answered
        # The type alone: an exception's text can quote the value of a secret kind.
        logger.warning("owner action %s (%s) raised %s", req.id, req.kind, type(exc).__name__)
        return 500, {"code": OUTCOME_UNKNOWN}


def _not_known(status: int, body: dict[str, Any]) -> bool:
    return status >= 300 and body.get("code") == OUTCOME_UNKNOWN


async def _run_secret(
    state: Any, kind: RequestKind, req: OwnerRequest, actor: Actor, secret: str
) -> dict[str, Any]:
    from kiro_crew.owner_actions.executor import perform

    via = actor.via
    if not isinstance(secret, str) or not secret.strip():
        return outcome(
            REFUSED, req.kind, req.id, via=via, code=INVALID_ARGUMENT, error="nothing was typed"
        )
    args = kind.perform_args(req.args, req.facts, req.app)
    args[kind.secret] = secret
    status, body = await _ended(req, perform(state, req.kind, args, actor))
    if _not_known(status, body):
        return outcome(APPROVED, req.kind, req.id, via=via, code=OUTCOME_UNKNOWN)
    if 200 <= status < 300:
        return outcome(DONE, req.kind, req.id, via=via, result={"saved": True})
    # The action's own words only: its code and its sentence, never its body.
    return outcome(
        REFUSED,
        req.kind,
        req.id,
        via=via,
        code=str(body.get("code") or "action_failed"),
        error=str(body.get("error") or ""),
        result={"saved": False},
    )


def _sign_in_view(body: dict[str, Any]) -> dict[str, Any]:
    """Only the URL, the user code and when it was shown, and whether it was renewed: never
    a token or the job record."""
    renewed = {"renewed": True} if body.get("renewed") is True else {}
    signin = body.get("signin")
    if isinstance(signin, dict):
        shown = {k: signin.get(k) for k in ("url", "code", "shown_at") if k in signin}
        return {"signin": shown, **renewed}
    return {**{k: body[k] for k in ("code", "error") if k in body}, **renewed}


async def _act(state: Any, req: OwnerRequest, via: str, wait_secs: float) -> dict[str, Any]:
    """:func:`run_now` for a yes no person gave (a grant, the chat's mode, a read with no
    question). It goes on past *wait_secs*, and the asking chat is then told how it ended."""
    from kiro_crew.owner_actions import notes

    task = asyncio.ensure_future(run_now(state, req, via))
    running = getattr(state, "owner_action_tasks", None)
    if not isinstance(running, set):
        running = state.owner_action_tasks = set()
    running.add(task)
    waiting = True

    def ended(finished: asyncio.Task) -> None:
        running.discard(finished)
        if waiting or finished.cancelled():
            return
        error = finished.exception()
        if error is not None:
            logger.warning("owner action %s failed after its tool's wait", req.id, exc_info=error)
            answer = outcome(APPROVED, req.kind, req.id, via=via, code=OUTCOME_UNKNOWN)
        else:
            answer = finished.result()
        if not req.told:
            notes.leave(state, req, notes.text_for(req, answer, req.actor(via)))

    task.add_done_callback(ended)
    try:
        await asyncio.wait({task}, timeout=max(wait_secs, MIN_ACT_SECS))
    finally:
        waiting = False
    if task.done():
        return task.result()
    return outcome(APPROVED, req.kind, req.id, via=via)


async def ask_owner(state: Any, carrier: Carrier, req: OwnerRequest) -> Optional[OwnerRequest]:
    """Ask *req* and return the request to wait on: *req*, or the one whose open question
    asks exactly the same. ``None`` when nobody could be asked, a full registry included."""
    if remember(state, req) and await carrier.ask(state, req):
        return req
    _registry(state).pop(req.id, None)
    # Read only now: two tools may ask the same at one moment, and one card is raised.
    return await carrier.standing(state, req)


async def _wait(
    state: Any, req: OwnerRequest, carrier: Carrier, wait_secs: float
) -> dict[str, Any]:
    if req.answer is not None:
        return req.answer
    loop = asyncio.get_running_loop()
    if req.waiter is None:
        req.waiter = loop.create_future()
    waiter = req.waiter
    req.waiting += 1
    deadline = loop.time() + max(0.0, wait_secs)
    try:
        while True:
            left = deadline - loop.time()
            if left <= 0:
                if req.acting:
                    return outcome(APPROVED, req.kind, req.id, card_id=req.card_id or None)
                return _no_answer(req, carrier)
            try:
                return await asyncio.wait_for(asyncio.shield(waiter), min(left, 1.0))
            except asyncio.TimeoutError:
                ended = await carrier.still_open(state, req)
                if ended is not None:
                    settle(state, req.id, ended)
                    return ended
    finally:
        req.waiting -= 1
        if req.waiting <= 0:
            req.waiter = None


def _no_answer(req: OwnerRequest, carrier: Carrier) -> dict[str, Any]:
    """``owner_no_answer`` in the words of *carrier*: how long its question stays is its own
    (a card an hour, a channel's prompt only as long as that prompt lasts)."""
    message = getattr(carrier, "no_answer", None)
    return outcome(
        OWNER_NO_ANSWER, req.kind, req.id, card_id=req.card_id or None, message=message or None
    )


async def _in_time(end: Optional[float], step: Awaitable[Any]) -> Any:
    """*step*, cut at *end* (a loop time; ``None`` for no end) with ``asyncio.TimeoutError``."""
    if end is None:
        return await step
    return await asyncio.wait_for(step, max(0.0, end - asyncio.get_running_loop().time()))


def _secret_names_refusal(args: Any) -> str:
    """Why *args* is refused for a key named like a secret, else ``""``; whatever wrote the
    request's JSON, the owner types a secret into core's own field."""
    from kiro_crew.apps.owner_actions_sdk import check_secret_names

    try:
        check_secret_names(args, "args")
    except ValueError as exc:
        return str(exc)
    return ""


def _credential_refusal(args: dict[str, Any], facts: dict[str, Any]) -> str:
    """Why the request is refused for a credential in its arguments or facts, else ``""``:
    the card's own filter (``change_cards.check_param_text``), for every carrier
    and every answer no person gives. The refusal names the field, never its value."""
    from kiro_crew.dashboard import change_cards

    try:
        change_cards.check_param_text({"args": args, "facts": facts})
    except change_cards.CardError as exc:
        return exc.message
    return ""


async def handle(
    state: Any,
    *,
    app: str,
    tool: str,
    kind: str,
    args: Any,
    chat: callers.AskingChat,
    wait_secs: float,
    act_secs: float = 0.0,
    turn_by: Optional[Answerer] = None,
    waits: bool = False,
    deadline: Optional[float] = None,
) -> dict[str, Any]:
    """The whole flow for one request; the module docstring says each step.

    *wait_secs* is how long the owner's answer is waited for, *act_secs* how long an action
    that needs no answer may take before the tool stops waiting for it.
    *turn_by* is who sent the asking turn, when the caller read it already
    (``callers.turn_sender``).

    *waits* says the tool waits for the answer: with no wait left it hears
    ``owner_no_answer``, and ``asked`` is only what a tool that does not wait hears.
    *deadline* is the loop time (``loop.time()``) the asking tool stops listening at. Every
    step before the question shares it: facts still being read then are refused
    ``facts_not_in_time`` and nothing is asked, and the reading and the action of a yes no
    person gave together end by it (or :data:`MIN_ACT_SECS` after the request came, when
    that is later). The answer is then waited only until then too.
    """
    end = None
    if deadline is not None:
        end = max(deadline, asyncio.get_running_loop().time() + MIN_ACT_SECS)
    spec = await spec_of(app, kind)
    if spec is None:
        return outcome(REFUSED, kind, code=UNKNOWN_KIND)
    if not await _may_ask(app, kind, args):
        return outcome(REFUSED, kind, code=KIND_NOT_DECLARED)
    if chat.kind == callers.NOT_OWNER:
        return outcome(REFUSED, kind, code=NOT_OWNER_CHAT)
    if chat.kind == callers.UNATTRIBUTABLE:
        return outcome(REFUSED, kind, code=CALLER_UNATTRIBUTABLE)
    args = dict(args) if isinstance(args, dict) else {}
    refusal = _secret_names_refusal(args) or _credential_refusal(args, {})
    if refusal:
        # Before the kind's check and resolver: neither sees, runs or quotes a credential.
        return outcome(REFUSED, kind, code=INVALID_ARGUMENT, error=refusal)
    try:
        cleaned = spec.clean(args)
        facts = await _in_time(end, spec.resolve(state, cleaned, app))
    except BadRequest as exc:
        return outcome(REFUSED, kind, code=exc.code, error=exc.error, **exc.extra)
    except asyncio.TimeoutError:
        # Before any question: the late facts are dropped and nothing is published.
        return outcome(REFUSED, kind, code=FACTS_NOT_IN_TIME)
    refusal = _credential_refusal(cleaned, facts)
    if refusal:
        # Before any decider, carrier or action: no surface shows or keeps a credential.
        return outcome(REFUSED, kind, code=INVALID_ARGUMENT, error=refusal)
    label = await asyncio.to_thread(_app_label, app)
    req = OwnerRequest(
        id=secrets.token_hex(6),
        kind=kind,
        app=app,
        tool=tool,
        args=cleaned,
        facts=facts,
        line=spec.line(facts, label),
        session_key=chat.session_key,
        slot_key=chat.slot_key,
        app_label=label,
        turn_by=turn_by or callers.turn_sender(state, chat),
    )
    req.expires_at = req.created_at + REQUEST_TTL_SECS

    def left(secs: float) -> float:
        """*secs*, or less: what is left until *end*."""
        return secs if end is None else min(secs, end - asyncio.get_running_loop().time())

    if not spec.needs_answer(cleaned):
        return await _act(state, req, VIA_TOOL, left(act_secs if end is None else float("inf")))
    for decide in DECIDERS:
        via = await decide(state, req, chat)
        if via:
            return await _act(state, req, via, left(act_secs if end is None else float("inf")))
    if spec.secret and chat.kind == callers.CHANNEL:
        # A secret is typed into the owner's dashboard card, never into a channel.
        return outcome(REFUSED, kind, code=NEEDS_DASHBOARD)
    if chat.kind == callers.ABSENT:
        return outcome(OWNER_ABSENT, kind, message=grant_needed(kind, label, cleaned))
    carrier = next((c for c in CARRIERS if c.serves(chat)), None)
    if carrier is None:
        return outcome(REFUSED, kind, code=NO_APPROVAL_SURFACE)
    req.carrier = carrier.name
    asked = await ask_owner(state, carrier, req)
    if asked is None:
        return outcome(REFUSED, kind, code=NO_APPROVAL_SURFACE)
    req = asked
    wait = left(wait_secs)
    if wait <= 0:
        if waits:
            return _no_answer(req, carrier)
        return outcome(ASKED, kind, req.id, card_id=req.card_id or None)
    return await _wait(state, req, carrier, wait)


__all__ = [
    "APPROVED",
    "APP_NOT_ENABLED",
    "ASKED",
    "CALLER_UNATTRIBUTABLE",
    "CARRIERS",
    "CROSS_APP_ENTRY",
    "CROSS_APP_KINDS",
    "CROSS_APP_READS",
    "DECIDERS",
    "DECLINED",
    "DONE",
    "FACTS_CHANGED",
    "FACTS_NOT_IN_TIME",
    "KIND_NOT_DECLARED",
    "INVALID_ARGUMENT",
    "NEEDS_DASHBOARD",
    "NOT_OWNER_CHAT",
    "NO_APPROVAL_SURFACE",
    "OWNER_ABSENT",
    "OUTCOME_UNKNOWN",
    "OWNER_NO_ANSWER",
    "OwnerRequest",
    "REFUSED",
    "REQUEST_TTL_SECS",
    "STATES",
    "UNKNOWN_KIND",
    "ask_owner",
    "find",
    "grant_needed",
    "handle",
    "outcome",
    "register_carrier",
    "remember",
    "ensure_carriers",
    "run_now",
    "sentence",
    "settle",
]
