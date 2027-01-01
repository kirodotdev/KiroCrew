"""The ``restart.gateway`` change card: write the settings that need a restart, then restart once.

Raised by the gateway, never by an agent: the kind is gateway-resolved, so
``propose_change`` refuses it. A ``setting.change`` on a path the config schema
marks ``restart=True`` joins the one pending restart card instead of making a card
of its own (``dashboard.pending_restart``), so nothing is written before the press.
The card lists every joined change, which chat asked for each (``asked_by``, and on
each row ``asked_in``), and the chats that asked, each with the note its agent left
for after the restart and the reason it gave (``reasons``). An agent reads it as its
own chat sees it (:func:`agent_view`): only its own note, and a sentence naming its
own lines among the other chats'. A Decline in one asking chat takes only that chat's
lines off the card (``pending_restart.leave``). Apply writes each change through the
Settings page's own route, then ``POST /api/restart`` with ``{"force": true}``: a
person's press restarts under running work, as the overnight update does. Where
this gateway cannot restart in place, the card says why and its plan is empty, so
it offers no Apply.

The chats and jobs the restart cuts are not in the record: their names reach only
an owner-gated answer (``quiescence.Census.named_holders``), so the card reads them
live from ``GET /api/restart``.

Pure: validates the parameters and builds the preview from the snapshot
``pending_restart.snapshot`` takes. No Undo (``offers_no_undo``): each setting goes
back on its own card or in Settings.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

KIND_RESTART_GATEWAY = "restart.gateway"
#: The plan's last step, the dashboard's own Restart.
RESTART_ROUTE = ("POST", "/api/restart")
#: The ``field`` of the card's last row, the restart itself: the dashboard words it.
RESTART_ROW_FIELD = "restart"
#: The key on each joined change's row naming the chat that asked for it.
ASKED_IN_FIELD = "asked_in"

#: The most changes and asking chats one card joins, and the longest note.
MAX_CHANGES = 20
MAX_ASKING = 20
NOTE_MAX = 1000
_SLOT_KEY_MAX = 512
#: Private record key: the joined chats whose ask came on a turn carrying a person's
#: request. The chat that raised the card keeps ``raised_on_person_turn`` as any card does.
PERSON_ASKS_KEY = "person_asked_in"
#: Private record key: the chats that declined their own lines of a joined card, each
#: with the title of those lines. Each hears its own Decline as a cancelled card of that
#: title (``change_cards_records.outcome_of``).
DECLINED_IN_KEY = "declined_in"
#: The longest reason one asking chat gives (``catalog.REASON_MAX_CHARS``).
_REASON_MAX = 500

#: A badge for the card: the strongest of its changes', in this order.
_RISK_ORDER = ("widen", "code_exec", "tighten", "normal")


def params_schema() -> dict[str, Any]:
    """The card's ``params`` schema."""
    return {
        "type": "object",
        "properties": {
            "changes": {"type": "array", "items": {"type": "object"}, "maxItems": MAX_CHANGES},
            "asked_by": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_CHANGES},
            "asking": {"type": "object", "additionalProperties": {"type": "string"}},
            "reasons": {"type": "object", "additionalProperties": {"type": "string"}},
        },
        "required": ["changes", "asked_by", "asking"],
        "additionalProperties": False,
    }


def clean_params(p: dict[str, Any]) -> dict[str, Any]:
    """Normalize the card's parameters. Raises ``CardCatalogError``.

    Each change is cleaned exactly as a ``setting.change`` card's params are,
    ``asked_by[i]`` names the asking chat that asked for ``changes[i]``, and
    ``reasons`` (kept only when one is given) holds each asking chat's own reason.
    """
    from kiro_crew.change_card_catalog_kinds import KIND_SETTING_CHANGE, _fail, _only
    from kiro_crew.change_card_catalog_params import validate_params

    _only(p, {"changes", "asked_by", "asking", "reasons"})
    changes, asked_by, asking = p.get("changes"), p.get("asked_by"), p.get("asking")
    if not isinstance(changes, list) or not 1 <= len(changes) <= MAX_CHANGES:
        raise _fail("invalid_param", f"'changes' must list 1 to {MAX_CHANGES} setting changes")
    if not isinstance(asking, dict) or not 1 <= len(asking) <= MAX_ASKING:
        raise _fail("invalid_param", f"'asking' must name 1 to {MAX_ASKING} chats")
    if not isinstance(asked_by, list) or len(asked_by) != len(changes):
        raise _fail("invalid_param", "'asked_by' must name one asking chat per change")
    if any(not isinstance(key, str) or key not in asking for key in asked_by):
        raise _fail("invalid_param", "'asked_by' must name chats in 'asking'")
    notes: dict[str, str] = {}
    for key, note in asking.items():
        if not isinstance(key, str) or not key or len(key) > _SLOT_KEY_MAX:
            raise _fail("invalid_param", "'asking' must be keyed by chat")
        if not isinstance(note, str) or len(note) > NOTE_MAX:
            raise _fail(
                "invalid_param", f"a note after the restart is at most {NOTE_MAX} characters"
            )
        notes[key] = note
    reasons = p.get("reasons", {})
    if not isinstance(reasons, dict) or any(key not in asking for key in reasons):
        raise _fail("invalid_param", "'reasons' must be keyed by chats in 'asking'")
    if any(not isinstance(r, str) or len(r) > _REASON_MAX for r in reasons.values()):
        raise _fail("invalid_param", f"a reason is at most {_REASON_MAX} characters")
    out: dict[str, Any] = {
        "changes": [validate_params(KIND_SETTING_CHANGE, c) for c in changes],
        "asked_by": list(asked_by),
        "asking": notes,
    }
    given = {key: r for key, r in reasons.items() if r}
    if given:
        out["reasons"] = given
    return out


def shown_in(rec: Mapping[str, Any]) -> set[str]:
    """The chats whose card list carries *rec*: its own, and for a restart card each asker."""
    slots = {str(rec.get("slot_key") or "")}
    if rec.get("kind") == KIND_RESTART_GATEWAY:
        slots.update(str(k) for k in (rec.get("params") or {}).get("asking") or {})
    return slots


def asked_on_persons_turn(rec: Mapping[str, Any], slot_key: str) -> bool:
    """Whether *slot_key* raised *rec*, or for a restart card joined it, on a turn that
    carried a person's request (``guide_turn_origin``)."""
    if rec.get("slot_key") == slot_key and rec.get("raised_on_person_turn") is True:
        return True
    if rec.get("kind") != KIND_RESTART_GATEWAY:
        return False
    # A chat that declined its own lines asked for them still: its Decline's turn is
    # its continuation.
    if slot_key not in shown_in(rec) and slot_key not in (rec.get(DECLINED_IN_KEY) or ()):
        return False
    return slot_key in (rec.get(PERSON_ASKS_KEY) or ())


def same_setting(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two ``setting.change`` params name the same setting (a later one replaces)."""
    return (a.get("setting_id"), a.get("path"), a.get("item")) == (
        b.get("setting_id"),
        b.get("path"),
        b.get("item"),
    )


def agent_view(card: dict[str, Any], slot_key: str) -> dict[str, Any]:
    """*card* as the agent of *slot_key* reads it. Any other kind comes back as it is.

    A restart card carries every asking chat's note and reason, and which chat asked
    each change. An agent reads only its own chat's note, the card under its own
    chat's key with no other chat's key or reason on it, and,
    when the card also holds a change another chat asked for, ``shared_card``: the
    sentence that says so and names this chat's own lines, so the agent does not read
    the other chat's change as one nobody asked for.
    """
    if card.get("kind") != KIND_RESTART_GATEWAY:
        return card
    params = card.get("params") or {}
    asked_by = list(params.get("asked_by") or [])
    rows = list(card.get("changes") or [])
    view = {
        **card,
        "slot_key": slot_key,
        "params": {
            "changes": params.get("changes") or [],
            "asking": {slot_key: str((params.get("asking") or {}).get(slot_key) or "")},
        },
        "changes": [{k: v for k, v in r.items() if k != ASKED_IN_FIELD} for r in rows],
    }
    # Each joined change's rows name the chat that asked for it (``build_preview``).
    own = [
        str(r.get("label") or "")
        for r in rows
        if r.get("field") != RESTART_ROW_FIELD and r.get(ASKED_IN_FIELD) == slot_key
    ]
    others = sum(1 for key in asked_by if key != slot_key)
    if others:
        view["shared_card"] = shared_sentence(own, others)
    return view


def reason_of(rec: Mapping[str, Any]) -> str:
    """The reason a restart card shows on its own: its one asking chat's. A card more
    than one chat asked shows each chat's reason beside that chat's rows instead."""
    params = rec.get("params") or {}
    asking = params.get("asking") or {}
    if len(asking) != 1:
        return ""
    return str((params.get("reasons") or {}).get(rec.get("slot_key")) or "")


def shared_sentence(own: list[str] | None, others: int) -> str:
    """What an asking chat's agent is told when the card holds *others* changes it did
    not ask for; *own* names its own lines, by label (``None``: not known)."""
    return (
        f"This restart card also holds {held_by_others(others)} asked for. That is "
        "expected: one card holds every change that waits for a restart, and one press "
        "applies them all and restarts Kiro Crew once." + own_lines(own)
    )


def held_by_others(others: int) -> str:
    """How many of a shared card's changes other chats asked for, as words."""
    return "1 change another chat" if others == 1 else f"{others} changes other chats"


def own_lines(own: list[str] | None) -> str:
    """The sentence naming a chat's own lines of a shared restart card, by label, with
    its leading space; ``""`` when they are not known."""
    if own is None:
        return ""
    if not own:
        # Another chat's later ask of the same setting replaced this chat's, or the
        # setting already had its value at a later join.
        return (
            " None of its lines is this chat's own now: another chat asked for the same "
            "setting later, or the setting already has the value it asked for."
        )
    return f" This chat's own line{'s' if len(own) > 1 else ''}: {', '.join(own)}."


def restart_title(titles: list[str]) -> str:
    """The card's title for the changes titled *titles*, in the card's order."""
    if len(titles) == 1 and titles[0]:
        return f"{titles[0]}, then restart Kiro Crew"
    return f"Apply {len(titles)} changes and restart Kiro Crew"


def own_title(rec: Mapping[str, Any], slot_key: str) -> str:
    """The title of *slot_key*'s own lines of the restart card *rec*, from the reads its
    last build kept (``before``); ``""`` when none of its lines is on the card."""
    from kiro_crew.change_card_catalog_kinds import KIND_SETTING_CHANGE
    from kiro_crew.change_card_catalog_plans import build_preview as _preview

    params = rec.get("params") or {}
    reads = (rec.get("before") or {}).get("changes") or []
    titles = []
    for change, by, read in zip(params.get("changes") or [], params.get("asked_by") or [], reads):
        if by != slot_key:
            continue
        try:
            titles.append(str(_preview(KIND_SETTING_CHANGE, change, read, {}).get("title") or ""))
        except Exception:  # noqa: BLE001 - an unreadable line keeps the counted title
            titles.append("")
    return restart_title(titles) if titles else ""


def build_preview(p: dict[str, Any], snapshot: dict[str, Any], out: dict[str, Any]) -> None:
    """Fill *out* with the title, rows, risk and plan. Raises ``CardCatalogError``."""
    from kiro_crew.change_card_catalog_kinds import KIND_SETTING_CHANGE, _fail
    from kiro_crew.change_card_catalog_plans import build_preview as _preview
    from kiro_crew.change_card_catalog_plans import step

    reads = snapshot.get("changes")
    if not isinstance(reads, list) or len(reads) != len(p["changes"]):
        raise _fail("stale_preview", "the settings on this card could not be read")
    rows: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    risks: list[str] = []
    titles: list[str] = []
    for change, by, read in zip(p["changes"], p["asked_by"], reads):
        one = _preview(KIND_SETTING_CHANGE, change, read, {})
        rows += [{**r, ASKED_IN_FIELD: by} for r in one["changes"]]
        steps += one["apply"]
        risks.append(str(one["risk"]))
        out["widen"] = bool(out.get("widen")) or bool(one.get("widen"))
        titles.append(str(one.get("title") or ""))
    restart = snapshot.get("restart") or {}
    can = restart.get("ok") is True
    row: dict[str, Any] = {"field": RESTART_ROW_FIELD, "label": "Restart"}
    if can:
        rows.append(
            {**row, "after": "Kiro Crew restarts once; each chat picks up where it left off"}
        )
        steps.append(step(*RESTART_ROUTE, {"force": True}))
    else:
        why = str(restart.get("sentence") or "this gateway cannot restart itself")
        rows.append({**row, "after": f"Can't restart here: {why}", "refusal": why})
        # No Apply: a write that needs the restart would sit unserved.
        steps = []
    out["title"] = restart_title(titles)
    out["changes"] = rows
    out["apply"] = steps
    out["risk"] = next((r for r in _RISK_ORDER if r in risks), risks[0] if risks else "normal")
