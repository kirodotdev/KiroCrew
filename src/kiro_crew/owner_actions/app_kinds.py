"""App-owned owner actions: kinds an app performs itself, asked for and answered as core's are.

An app declares such a kind in its manifest's ``ownerActions.own``
(``apps.owner_actions_manifest``): a fixed verb, the object it acts on, a risk class, the
route that does it, the arguments a tool may pass and the facts the card shows. Core
builds the kind's :class:`~kiro_crew.owner_actions.request_kinds.RequestKind` from that
declaration (:func:`app_request_kind`), so the request flow, the card, the channel prompt,
the standing grants and the approval modes treat it as one of core's:

* the arguments are only the declared names, small JSON values;
* the facts come from the app's route, phase ``check``, and are kept to the declared
  names: a string, or a list the card shows as at most 20 names and a count, with a
  digest of the whole list, so a late yes on a list that changed (a file that was not on
  the card) refuses ``facts_changed``;
* the line is core's: ``<App> asks to <verb words> <object>.``, then the facts; the facts
  also carry a digest of the declaration the line was worded from (:data:`DECLARATION`),
  so a yes after an update changed the kind refuses ``facts_changed`` and never runs the
  changed one;
* the owner's yes calls the route again, phase ``perform``, as the owner
  (:mod:`kiro_crew.apps.owner_action_calls`), for a timely and a late yes alike.

The route's answer to ``perform`` is the action's result: a 2xx body is ``done`` with that
body (at most 4096 bytes kept), any other is ``refused`` with its ``code``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Optional

from kiro_crew.change_card_owner_action import OUTCOME_UNKNOWN
from kiro_crew.owner_actions.model import Actor
from kiro_crew.owner_actions.request_kinds import (
    INVALID_ARGUMENT,
    BadRequest,
    RequestKind,
    shown,
    whole,
)

logger = logging.getLogger(__name__)

Answer = tuple[int, dict[str, Any]]

PHASE_CHECK = "check"
PHASE_PERFORM = "perform"
#: The most bytes a tool's arguments, or a route's kept result, may take.
MAX_ARGS_BYTES = 2048
MAX_RESULT_BYTES = 4096
#: The most names of a list fact the card shows; the rest is a count.
LIST_SHOWN = 20
OPERATION = "owner_action.app_kind"
#: The facts' key of the declaration digest: no declared fact can be named so.
DECLARATION = "@declaration"


def _size(value: Any) -> int:
    # Measured as the card measures its record (``change_cards``: ASCII escapes), so what
    # fits here fits there: a character past U+FFFF is 12 of them.
    return len(json.dumps(value, default=str))


def _declared(decl: Any) -> str:
    """The digest of *decl*'s declaration, as its grant entry has it."""
    from kiro_crew.apps.owner_actions_manifest import entry

    return entry(decl.name, decl).partition("@")[2][:16]


def _clean(decl: Any) -> Any:
    def clean(args: dict[str, Any]) -> dict[str, Any]:
        extra = sorted(set(args) - set(decl.args))
        if extra:
            raise BadRequest(INVALID_ARGUMENT, f"unknown argument {extra[0]!r}")
        try:
            out = json.loads(json.dumps(args))
        except (TypeError, ValueError):
            raise BadRequest(INVALID_ARGUMENT, "arguments must be JSON") from None
        if _size(out) > MAX_ARGS_BYTES:
            raise BadRequest(INVALID_ARGUMENT, f"arguments are over {MAX_ARGS_BYTES} bytes")
        return dict(out)

    return clean


def _list_fact(values: list[Any]) -> dict[str, Any]:
    # The digest is of the whole names, so a name that changed past what is shown still
    # changes it.
    full = sorted(whole(v) for v in values)
    digest = hashlib.sha256("\n".join(full).encode("utf-8", "surrogatepass")).hexdigest()
    names = sorted(shown(v) for v in values)
    return {"names": names[:LIST_SHOWN], "count": len(names), "digest": digest[:16]}


def facts_of(decl: Any, body: Any) -> dict[str, Any]:
    """The declared facts of a route's ``check`` answer, each shown or summed up.

    A declared value holding a key named like a secret, at any depth, or a credential in
    its complete text, before any value is cut to be shown, refuses ``invalid_argument``:
    the facts are shown to the owner and posted to a channel."""
    from kiro_crew.apps.owner_actions_sdk import check_secret_names
    from kiro_crew.dashboard.change_cards import CardError, check_param_text

    raw = body.get("facts") if isinstance(body, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    try:
        check_secret_names({name: raw.get(name) for name in decl.facts}, "facts")
    except ValueError as exc:
        raise BadRequest(INVALID_ARGUMENT, str(exc)) from None
    try:
        check_param_text({name: raw.get(name) for name in decl.facts}, _path="facts")
    except CardError as exc:
        raise BadRequest(INVALID_ARGUMENT, exc.message) from None
    out: dict[str, Any] = {}
    for name in decl.facts:
        value = raw.get(name)
        out[name] = _list_fact(value) if isinstance(value, list) else _scalar_fact(value)
    out[DECLARATION] = _declared(decl)
    return out


def _scalar_fact(value: Any) -> str:
    """*value* as shown; one cut to be shown ends in a digest of its whole text, so two
    values that differ past the cut compare unequal."""
    text, full = shown(value), whole(value)
    if text == full:
        return text
    digest = hashlib.sha256(full.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{text} ({digest[:12]})"


def _fact_words(value: Any) -> str:
    if isinstance(value, dict):
        names, count = list(value.get("names") or []), int(value.get("count") or 0)
        if not count:
            return "none"
        more = count - len(names)
        return ", ".join(names) + (f" and {more} more ({count} in all)" if more > 0 else "")
    return str(value) or "-"


def line_of(decl: Any, facts: dict[str, Any], app_label: str) -> str:
    """Core's sentence for an app kind: the fixed verb's words, the object, the facts."""
    from kiro_crew.apps.owner_actions_manifest import VERBS

    line = f"{app_label} asks to {VERBS[decl.verb]} {decl.object}."
    parts = [f"{name}: {_fact_words(facts.get(name, ''))}" for name in decl.facts]
    return line + (" " + "; ".join(parts) + "." if parts else "")


def _payload(phase: str, kind: str, args: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"owner_action": {"phase": phase, "kind": kind, "args": args, **extra}}


def _resolve(app: str, decl: Any) -> Any:
    async def resolve(state: Any, args: dict[str, Any], app_name: str) -> dict[str, Any]:
        from kiro_crew.apps.owner_action_calls import call

        del state
        status, body = await call(app_name, decl.route, _payload(PHASE_CHECK, decl.name, args))
        if not 200 <= status < 300:
            code = str(body.get("code") or "app_refused")
            raise BadRequest(code, shown(body.get("error") or "the app refused it"))
        return facts_of(decl, body)

    return resolve


def _line(decl: Any) -> Any:
    def line(facts: dict[str, Any], app_label: str) -> str:
        return line_of(decl, facts, app_label)

    return line


def _perform_args(args: dict[str, Any], facts: dict[str, Any], app: str) -> dict[str, Any]:
    del app
    return {"args": dict(args), "facts": dict(facts)}


def _audit(actor: Actor, app: str, kind: str, outcome: str, error: str = "") -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=actor.caller,
            operation=OPERATION,
            outcome=outcome,
            source="dashboard",
            resources=f"app={app} kind={kind} {actor.audit()}",
            error=error,
        )
    except Exception:  # noqa: BLE001 - the audit never changes the answer
        logger.debug("SEL audit for %s failed", OPERATION, exc_info=True)


def _run(decl: Any) -> Any:
    async def run(state: Any, req: Any, actor: Actor) -> Answer:
        from kiro_crew.apps.owner_action_calls import call
        from kiro_crew.owner_actions.requests import FACTS_CHANGED

        del state
        if req.facts.get(DECLARATION) != _declared(decl):
            # The owner said yes to the kind as it was declared then; this is another one.
            _audit(actor, req.app, decl.name, "denied", FACTS_CHANGED)
            return 409, {"code": FACTS_CHANGED}
        payload = _payload(
            PHASE_PERFORM,
            decl.name,
            dict(req.args),
            facts={k: v for k, v in req.facts.items() if k != DECLARATION},
            request_id=req.id,
            via=actor.via,
        )
        status, body = await call(req.app, decl.route, payload)
        ok = 200 <= status < 300
        ended = "success" if ok else "denied"
        if not ok and body.get("code") == OUTCOME_UNKNOWN:
            ended = "error"
        _audit(actor, req.app, decl.name, ended, "" if ok else str(status))
        if _size(body) > MAX_RESULT_BYTES:
            body = {"ok": ok, "truncated": True}
        return status, body

    return run


def app_request_kind(app: str, name: str) -> Optional[RequestKind]:
    """The request kind of app *app*'s own kind *name*, or ``None``. Blocking (manifest)."""
    from kiro_crew.apps.manager import get_app_manifest
    from kiro_crew.apps.owner_actions_manifest import block_of

    try:
        manifest = get_app_manifest(app)
    except Exception:  # noqa: BLE001 - an unreadable manifest declares nothing
        return None
    decl = block_of(manifest).app_kind(name) if manifest is not None else None
    if decl is None:
        return None
    return RequestKind(
        name,
        _clean(decl),
        _resolve(app, decl),
        _line(decl),
        _perform_args,
        risk=decl.risk,
        run=_run(decl),
    )


__all__ = [
    "DECLARATION",
    "LIST_SHOWN",
    "MAX_ARGS_BYTES",
    "OPERATION",
    "PHASE_CHECK",
    "PHASE_PERFORM",
    "app_request_kind",
    "facts_of",
    "line_of",
]
