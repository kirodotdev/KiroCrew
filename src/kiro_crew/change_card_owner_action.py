"""The ``owner.action`` change card: the owner's yes, in the chat that asked, to one owner action.

Raised by core alone, never by an agent (the kind is gateway-resolved, so ``propose_change``
refuses it): an app's tool asked for an owner action (``owner_actions.requests``) and the
asking chat is the owner's own dashboard chat. The card's title is core's line for the
action, rebuilt from the kind and the facts the request resolved, so neither the app nor the
model words it. Apply is one step, ``POST /api/owner-actions/perform`` with the request id (and, for a
secret kind, the value the owner types into the card's field, a ``user`` fill);
that route answers only a card step (``card_required``), resolves the facts again and refuses
``facts_changed`` when they differ from the ones the card showed. No Undo. The card expires
an hour after it was raised (:data:`TTL_SECONDS`).
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

KIND_OWNER_ACTION = "owner.action"
PERFORM_ROUTE = "/api/owner-actions/perform"
#: Seconds an owner action card stays answerable.
TTL_SECONDS = 3600
#: The key under the card's ``result`` naming who pressed it (an admitted press writes
#: ``{"caller", "owner"}``), which :func:`summary` reads.
ANSWERED_BY = "answered_by"
#: The key under a cancelled card's ``result`` that says the owner pressed Decline, which a
#: card cancelled because its chat closed does not carry.
DECLINED_KEY = "declined"
#: The card's result naming what its status cannot: ``{"staged_only": true,
#: "manual_restart"}`` when a cutover staged the new checkout and restarted nothing.
OUTCOME = "outcome"
STAGED_ONLY = "staged_only"
#: The code of a press whose end nobody knows: the card is settled for a person to check.
OUTCOME_UNKNOWN = "outcome_unknown"

_PARAMS = ("request_id", "kind", "app", "app_label", "tool", "args", "facts")
_REQUEST_ID_RE = re.compile(r"^[0-9a-f]{12}\Z")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")
_MAX_PART_BYTES = 4096


def params_schema() -> dict[str, Any]:
    """The card's ``params`` schema."""
    return {
        "type": "object",
        "properties": {
            "request_id": {"type": "string"},
            "kind": {"type": "string"},
            "app": {"type": "string"},
            "app_label": {"type": "string"},
            "tool": {"type": "string"},
            "args": {"type": "object"},
            "facts": {"type": "object"},
        },
        "required": list(_PARAMS),
        "additionalProperties": False,
    }


def _small(value: Any, name: str) -> dict[str, Any]:
    from kiro_crew.change_card_catalog_kinds import _fail

    if not isinstance(value, dict):
        raise _fail("invalid_param", f"'{name}' must be an object")
    try:
        # ASCII escapes, as the card's record is measured (``change_cards``): what fits
        # here fits there, whatever characters it holds.
        size = len(json.dumps(value))
    except (TypeError, ValueError):
        raise _fail("invalid_param", f"'{name}' must be JSON") from None
    if size > _MAX_PART_BYTES:
        raise _fail("invalid_param", f"'{name}' is too large")
    return dict(value)


def clean_params(p: dict[str, Any]) -> dict[str, Any]:
    """Normalize the card's parameters. Raises ``CardCatalogError``."""
    from kiro_crew.change_card_catalog_kinds import _fail, _only
    from kiro_crew.owner_actions.request_kinds import kind_for

    _only(p, set(_PARAMS))
    rid, kind, app, label, tool = (p.get(k) for k in _PARAMS[:5])
    if not isinstance(rid, str) or not _REQUEST_ID_RE.match(rid):
        raise _fail("invalid_param", "'request_id' must name a request")
    for name, value in (("app", app), ("tool", tool)):
        if not isinstance(value, str) or not _NAME_RE.match(value):
            raise _fail("invalid_param", f"'{name}' must be a name")
    spec = kind_for(str(app), kind) if isinstance(kind, str) else None
    args = _small(p.get("args"), "args")
    if spec is None or not spec.needs_answer(args):
        raise _fail("invalid_param", "'kind' must be an owner action that asks")
    if not isinstance(label, str) or not label or len(label) > 120:
        raise _fail("invalid_param", "'app_label' must be a short name")
    return {
        "request_id": rid,
        "kind": kind,
        "app": app,
        "app_label": label,
        "tool": tool,
        "args": args,
        "facts": _small(p.get("facts"), "facts"),
    }


def line(p: Mapping[str, Any]) -> str:
    """Core's line for the card's action, from its kind and facts alone."""
    from kiro_crew.owner_actions.request_kinds import kind_for

    spec = kind_for(str(p["app"]), str(p["kind"]))
    if spec is None:
        return f"{p['app_label']} asked for {p['kind']}, which it no longer declares."
    return spec.line(dict(p["facts"]), str(p["app_label"]))


def build_preview(p: dict[str, Any], snapshot: dict[str, Any], out: dict[str, Any]) -> None:
    """Fill *out* (title, changes, risk, apply)."""
    from kiro_crew.change_card_catalog_kinds import RISK_CODE_EXEC, RISK_NORMAL
    from kiro_crew.change_card_catalog_plans import _display, _user_fill, _with_fills, step
    from kiro_crew.owner_actions.request_kinds import (
        attach_rows,
        attach_title,
        kind_for,
        machines_that_get_the_key,
    )

    del snapshot
    spec = kind_for(str(p["app"]), str(p["kind"]))
    out["title"] = _display(line(p))
    out["changes"] = [{"label": "App", "after": _display(str(p["app_label"]))}]
    if p["kind"] == "host.attach":
        # The title says what attaching does; the ssh facts are rows, and the body the
        # risk sentence in the owner's language, so the card says it once.
        facts = dict(p["facts"])
        out["title"] = _display(attach_title(facts, str(p["app_label"])))
        rows = attach_rows(facts)
        for label, value in rows:
            label = label.replace("ssh", "SSH")
            out["changes"].append(
                {"label": label[:1].upper() + label[1:], "after": _display(value)}
            )
    if machines := machines_that_get_the_key(dict(p["facts"])):
        out["changes"].append(
            {"label": "Machines that get a copy of the key", "after": _display(machines)}
        )
    out["risk"] = RISK_CODE_EXEC if p["kind"] == "host.attach" else RISK_NORMAL
    body = {"request_id": p["request_id"]}
    if spec is not None and spec.secret:
        # The owner types the value into the card; it goes only into this step's body.
        fills = [_user_fill(spec.secret)]
        saved = "saved" if p["facts"].get("has_key") else "not saved"
        out["changes"].append(
            {"label": spec.secret_label, "before": saved, "after": "the value you type"}
        )
        out["apply"] = [step("POST", PERFORM_ROUTE, _with_fills(body, fills), fill=fills)]
        return
    out["apply"] = [step("POST", PERFORM_ROUTE, body)]


def is_outcome_unknown(answer: Any) -> bool:
    """Whether a press's *answer* is core's word that the end is not known. An app may put
    the same code into a refusal of its own; that one was not done."""
    outcome = answer.get("owner_action") if isinstance(answer, Mapping) else None
    return (
        isinstance(outcome, Mapping)
        and outcome.get("state") == "approved"
        and outcome.get("code") == OUTCOME_UNKNOWN
    )


def summary(
    p: Mapping[str, Any], status: str, answered_by: Any = None, title: str = "", outcome: Any = ""
) -> str:
    """The one line the asking chat's next turn reads about how the card ended.

    *answered_by* is the card's :data:`ANSWERED_BY` result: who pressed it, named as the
    Security Event Log names them. *title* is the line the card showed, as saved: the
    summary names that action, never one the app declared since, and reads no manifest
    (it runs on the event loop). With no title the line is rebuilt from the kind.
    """
    shown = title or line(p)
    if status in ("cancelled", "expired") and answered_by is None:
        return f"The owner did not say yes, so nothing was done: {shown}"
    who = "The owner"
    if isinstance(answered_by, Mapping) and isinstance(answered_by.get("caller"), str):
        from kiro_crew.owner_actions.model import Answerer

        who = Answerer(
            caller=answered_by["caller"][:128], host_owner=answered_by.get("owner") is True
        ).said_yes()
    if status == "applied" and isinstance(outcome, Mapping) and outcome.get(STAGED_ONLY) is True:
        restart = str(outcome.get("manual_restart") or "")
        return (
            f"{who} said yes: the new checkout was staged and the gateway was not restarted, "
            f"so restart it by hand ({restart}): {shown}"
        )
    if status == "applied":
        return f"{who} said yes, and it was done: {shown}"
    if status == "partial":
        return f"{who} said yes, but whether it was done is not known, so check it: {shown}"
    return f"{who} said yes, but it was not done: {shown}"


__all__ = [
    "ANSWERED_BY",
    "DECLINED_KEY",
    "OUTCOME",
    "OUTCOME_UNKNOWN",
    "is_outcome_unknown",
    "KIND_OWNER_ACTION",
    "STAGED_ONLY",
    "PERFORM_ROUTE",
    "TTL_SECONDS",
    "build_preview",
    "clean_params",
    "line",
    "params_schema",
    "summary",
]
