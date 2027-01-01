"""What one change card record is: its limits, statuses and error codes, and its checks.

The card lifecycle's statuses and limits, the store's MAC purpose and error codes,
:class:`CardError`, the text checks a proposal's reason and parameters pass, the derived
fields a record carries and :func:`rebuild_record`, which rebuilds them from a record's
``kind`` and ``params`` before the store trusts it, plus the JSON-safe copy every reader
makes of a value. A new status, error code or record check goes here.

Served through :mod:`kiro_crew.dashboard.change_cards`, which callers import and tests
patch; its mirror (:mod:`kiro_crew._facade_mirror`) carries such a patch to this module,
and this module never imports it.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from kiro_crew import change_card_catalog as catalog
from kiro_crew.change_card_restart import DECLINED_IN_KEY, PERSON_ASKS_KEY, shown_in
from kiro_crew.dashboard.signed_json_store import canonical

CARD_TTL_SECONDS = 24 * 60 * 60
FINISHED_RETAIN_SECONDS = 7 * 24 * 60 * 60
INFLIGHT_STALE_SECONDS = 10 * 60
MAX_STORED_CARDS = 512
#: Largest store file read; bigger is refused unread, like an unreadable one.
STORE_FILE_MAX = 32 * 1024 * 1024
MAX_LIVE_CARDS_PER_SLOT = 16
STORE_FILENAME = "change_cards.json"

STATUS_PENDING = "pending"
STATUS_APPLYING = "applying"
STATUS_APPLIED = "applied"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_EXPIRED = "expired"
STATUS_UNDONE = "undone"

FINISHED_STATUSES = frozenset(
    {STATUS_APPLIED, STATUS_PARTIAL, STATUS_FAILED, STATUS_CANCELLED, STATUS_EXPIRED, STATUS_UNDONE}
)
#: Outcomes the proposing agent hears about on its next turn.
REPORTED_STATUSES = FINISHED_STATUSES
_ALL_STATUSES = FINISHED_STATUSES | {STATUS_PENDING, STATUS_APPLYING}
#: Statuses whose ``undo_unavailable_reason`` is still the preview's own.
_PRE_APPLY_STATUSES = frozenset(
    {STATUS_PENDING, STATUS_APPLYING, STATUS_FAILED, STATUS_CANCELLED, STATUS_EXPIRED}
)

#: The vault subkey purpose the persisted records are MACed under.
STORE_MAC_PURPOSE = "change-card-store"
#: ``error.code`` of a card whose step was cut off before it reported back.
CODE_INTERRUPTED = "interrupted"
#: ``error.code`` of a card whose step ran but whose result could not be saved.
CODE_CHECKPOINT_FAILED = "checkpoint_failed"
#: ``error.code`` of a multi-step apply that stopped between two recorded writes.
CODE_STOPPED = "stopped"
CODE_STORE_UNAVAILABLE = "store_unavailable"
_INTERRUPTED_MESSAGE = (
    "Kiro Crew stopped while this change was running, so it may or may not have "
    "taken effect. Check it before asking for it again."
)
_STOPPED_MESSAGE = (
    "This change stopped before its last step. The steps that finished are "
    "kept, but this card cannot undo them. Ask for the change again to finish it."
)
_NOTHING_APPLIED_MESSAGE = "This change stopped before it changed anything. Ask for it again."
#: The fields :func:`kiro_crew.change_card_catalog.build_preview` derives, as
#: :meth:`CardStore._apply_preview` stores them.
_DERIVED_KEYS = (
    "title",
    "risk",
    "widen",
    "changes",
    "scope",
    "undo_label",
    "next_run_at",
    "timezone",
    "once",
    "run_at_local",
)

_CARD_ID_RE = re.compile(r"^cc_[A-Za-z0-9_-]{8,40}$")
_MESSAGE_MAX = 300
#: Serialized size cap on one card record (params, snapshot, context, plan).
CARD_RECORD_MAX = 64 * 1024

#: Internal record keys that never leave the gateway.
_PRIVATE_KEYS = frozenset(
    {
        "session_key",
        "before",
        "after",
        "evidence",
        "undo_evidence",
        "inflight",
        "reported_status",
        "reported_outcome",
        "heard_in",
        "dismissed",
        "finished_at",
        "context",
        "applied_by",
        "raised_on_person_turn",
        PERSON_ASKS_KEY,
        DECLINED_IN_KEY,
    }
)


class CardError(Exception):
    """A refused card operation, carrying its HTTP status and stable code."""

    #: The card a ``duplicate_card`` refusal names: the open card that asks the same.
    card_id: str = ""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


CardError.__module__ = "kiro_crew.dashboard.change_cards"


def _proposal(kind: str, params: dict[str, Any]) -> Any:
    """*params* as one proposal compares to another: a ``memory.send`` card's ``nonce`` and
    an ``owner.action`` card's ``request_id`` are minted afresh for every proposal, so they
    never tell two of them apart. An owner action's arguments are an app's own values, so
    they compare as JSON, where ``true`` is not ``1``."""
    if kind == catalog.KIND_MEMORY_SEND:
        return {k: v for k, v in params.items() if k != "nonce"}
    if kind == catalog.KIND_OWNER_ACTION:
        return canonical({k: v for k, v in params.items() if k != "request_id"})
    return params


def clean_reason(reason: Any) -> str:
    if reason is None:
        return ""
    if not isinstance(reason, str):
        raise CardError(400, "invalid_reason", "reason must be a string")
    text = "".join(ch if ch >= " " or ch in "\n" else " " for ch in reason).strip()
    if len(text) > catalog.REASON_MAX_CHARS:
        raise CardError(400, "invalid_reason", "reason must be at most 500 characters")
    from kiro_crew.guide_catalog import needs_redaction

    if needs_redaction(text):
        # Shown on the card and sent to every owner tab as written, so a reason
        # the output redactors would change is refused rather than stored.
        raise CardError(
            400,
            "invalid_text",
            "reason: remove the credential or link; the card shows it as written",
        )
    return text


def check_param_text(params: Any, *, _path: str = "params") -> None:
    """Refuse agent-supplied card parameters any output redactor would change.

    A credential or exfiltration-shaped link in any nested string or key is
    refused with ``invalid_text`` before the card is stored, because the stored
    plan is what runs. An ordinary server URL passes.
    """
    from kiro_crew.guide_catalog import needs_redaction

    if isinstance(params, dict):
        for key, value in params.items():
            where = f"{_path}.{str(key)[:64]}"
            if isinstance(key, str) and needs_redaction(key):
                raise _param_text_refusal(where)
            check_param_text(value, _path=where)
    elif isinstance(params, list):
        for i, value in enumerate(params):
            check_param_text(value, _path=f"{_path}[{i}]")
    elif isinstance(params, str) and needs_redaction(params):
        raise _param_text_refusal(_path)


def _param_text_refusal(where: str) -> CardError:
    return CardError(
        400,
        "invalid_text",
        f"{where}: remove the credential or link; a card shows and sends it as written",
    )


def stored_route_text(text: str, limit: int, fallback: str) -> str:
    """A failed step's route text as the card stores it, or *fallback*.

    A route's text can quote a file's own content (a ``variables.json`` key), and
    the card and the agent's status show what is stored. Gate-side like
    :func:`check_param_text`: text any output redactor would change is replaced
    whole by *fallback*, never stored redacted. The UTF-8 pass keeps a lone
    surrogate from failing the store.
    """
    from kiro_crew.guide_catalog import needs_redaction

    text = text.encode("utf-8", "replace").decode("utf-8")
    return fallback if needs_redaction(text) else text[:limit]


def valid_card_id(card_id: object) -> bool:
    return isinstance(card_id, str) and bool(_CARD_ID_RE.fullmatch(card_id))


def unheard(rec: dict[str, Any], slot_key: str) -> bool:
    """Whether *rec* is an outcome *slot_key*'s agent has not heard yet.

    A restart card is also each other asking chat's (``shown_in``); each of those
    chats hears its outcome once, in ``heard_in``. A chat that declined its own lines
    of it hears that Decline (:func:`status_in`).
    """
    if slot_key in (rec.get(DECLINED_IN_KEY) or ()):
        return (rec.get("heard_in") or {}).get(slot_key) != STATUS_CANCELLED
    if slot_key not in shown_in(rec) or rec["status"] not in REPORTED_STATUSES:
        return False
    if slot_key != rec["slot_key"]:
        return (rec.get("heard_in") or {}).get(slot_key) != rec["status"]
    # A memory.send card can move partial -> undone -> partial in one press
    # with a different end each time: the end is part of what was heard.
    outcome = (rec.get("result") or {}).get("copy_outcome")
    return not (
        rec.get("reported_status") == rec["status"]
        and rec.get("reported_outcome") == (outcome if isinstance(outcome, dict) else None)
    )


def status_in(rec: dict[str, Any], slot_key: str) -> str:
    """*rec*'s status as *slot_key* sees it: cancelled for a chat that declined its
    own lines of a joined restart card, which goes on for the other chats."""
    if slot_key in (rec.get(DECLINED_IN_KEY) or ()):
        return STATUS_CANCELLED
    return str(rec["status"])


def outcome_of(rec: dict[str, Any], slot_key: str) -> dict[str, Any]:
    """*rec*'s outcome as *slot_key*'s agent is told it (``CardStore.take_unreported``)."""
    result = rec.get("result") or {}
    return {
        "id": rec["id"],
        "kind": rec["kind"],
        "title": (rec.get(DECLINED_IN_KEY) or {}).get(slot_key) or rec["title"],
        "status": status_in(rec, slot_key),
        "summary": result.get("summary", ""),
        "error": (rec.get("error") or {}).get("message", ""),
        # How a memory.send card's copy ended short (``mark_copy_short``).
        **(
            {"copy_outcome": result["copy_outcome"]}
            if isinstance(result.get("copy_outcome"), dict)
            else {}
        ),
    }


def mark_heard(rec: dict[str, Any], slot_key: str) -> None:
    """Record that *slot_key*'s agent heard *rec*'s outcome as it is now."""
    if slot_key != rec["slot_key"]:
        rec["heard_in"] = {**(rec.get("heard_in") or {}), slot_key: status_in(rec, slot_key)}
        return
    outcome = (rec.get("result") or {}).get("copy_outcome")
    rec["reported_status"] = rec["status"]
    rec["reported_outcome"] = copy.deepcopy(outcome) if isinstance(outcome, dict) else None


def derived_fields(kind: str, preview: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The record fields a preview determines (everything in :data:`_DERIVED_KEYS`)."""
    return {
        "title": preview["title"],
        "risk": preview["risk"],
        "widen": bool(preview.get("widen")),
        "changes": preview.get("changes") or [],
        "scope": preview.get("scope"),
        "undo_label": catalog.undo_label(kind),
        "next_run_at": context.get("next_run_at"),
        "timezone": context.get("timezone"),
        # A one-shot schedule: the dashboard shows "Runs once" with this local time.
        "once": bool(context.get("once")),
        "run_at_local": context.get("run_at_local"),
    }


def _same(a: Any, b: Any) -> bool:
    return canonical(a) == canonical(b)


def _without_pair_names(value: Any) -> Any:
    """*value* with every env and headers row's entry names (``PAIR_NAMES_KEY``) removed."""
    from kiro_crew.change_card_mcp_server import PAIR_NAMES_KEY

    if isinstance(value, dict):
        return {k: _without_pair_names(v) for k, v in value.items() if k != PAIR_NAMES_KEY}
    if isinstance(value, list):
        return [_without_pair_names(v) for v in value]
    return value


def _rows_match(rows: Any, stored: Any) -> bool:
    """Whether *stored* is *rows*, or *rows* as a build before ``PAIR_NAMES_KEY`` stored them."""
    return _same(rows, stored) or _same(_without_pair_names(rows), stored)


def _legacy_preview(
    kind: str,
    rec: dict[str, Any],
    params: dict[str, Any],
    before: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any] | None:
    """The preview of a finished project-server card on the rows it was shown with.

    ``None`` for any other card, one still awaiting its approval (it is shown the
    current rows), or one whose stored rows are not those legacy rows (as this build
    or one before ``PAIR_NAMES_KEY`` stored them: :func:`_rows_match`).
    """
    if kind != catalog.KIND_PROJECT_MCP_SERVER or rec.get("status") not in FINISHED_STATUSES:
        return None
    try:
        preview = catalog.build_preview(kind, params, before, context, legacy=True)
    except Exception:
        return None
    return preview if _rows_match(preview.get("changes"), rec.get("changes")) else None


def _legacy_no_undo(
    kind: str, params: dict[str, Any], preview: dict[str, Any], rec: dict[str, Any]
) -> bool:
    """A card stored when its kind offered no Undo, of a kind now reversed with a check.

    A schedule update, a denied-rule add, a trust grant, a workflow save and a hook
    were marked ``no_identity_check`` at preview; this build's preview marks none.
    """
    from kiro_crew import change_card_undo_plans

    return (
        rec.get("undo_unavailable_reason") == catalog.UNDO_NO_IDENTITY_CHECK
        and preview.get("undo_unavailable_reason") is None
        and change_card_undo_plans.reverses(kind, params)
    )


def rebuild_record(rec: dict[str, Any]) -> dict[str, Any] | None:
    """*rec* with every displayed and executed field rebuilt, or ``None`` to drop it.

    Kind and params are re-validated and the preview and undo plan rebuilt the
    way ``propose_change`` builds them; any stored field that differs drops the
    record. Execution reads only the rebuilt plan.
    """
    kind = rec.get("kind")
    if not isinstance(kind, str) or kind not in catalog.KINDS:
        return None
    if rec.get("status") not in _ALL_STATUSES or not isinstance(rec.get("revision"), int):
        return None
    before, context = rec.get("before"), rec.get("context")
    if not isinstance(before, dict) or not isinstance(context, dict):
        return None
    try:
        params = catalog.validate_params(kind, rec.get("params"))
    except Exception:
        return None
    try:
        preview = catalog.build_preview(kind, params, before, context)
    except Exception:
        # A finished project-server card that showed a redacted helper as an extra
        # field makes the current preview refuse; it is kept on its exact legacy rows.
        legacy = _legacy_preview(kind, rec, params, before, context)
        if legacy is None:
            return None
        preview = legacy
    if not _same(params, rec.get("params")):
        return None
    fields = derived_fields(kind, preview, context)
    if kind == catalog.KIND_PROJECT_MCP_SERVER and rec["status"] in FINISHED_STATUSES:
        # A finished project-server card stored before its launch rows named a
        # headersHelper shows it as an extra field: kept as it was shown. One still
        # awaiting its approval is shown the current rows, so it is dropped.
        from kiro_crew.change_card_project_mcp import legacy_changes

        if not _same(fields["changes"], rec.get("changes")) and _rows_match(
            legacy_changes(params, before), rec.get("changes")
        ):
            fields["changes"] = rec["changes"]
    if kind == catalog.KIND_MCP_INSTALL:
        # A card stored before it said the server lands switched off is the same
        # card without that row: it is kept, and shows the current rows.
        shown = [r for r in fields["changes"] if r.get("field") != "enabled"]
        if _rows_match(shown, rec.get("changes")):
            rec = {**rec, "changes": fields["changes"]}
    if kind == catalog.KIND_TRUST_APP:
        # A trust card stored before its repository row was the install card's "Code
        # from" row showed it as "Repository": kept as it was shown.
        from kiro_crew.change_card_app_plans import legacy_trust_changes

        if _rows_match(legacy_trust_changes(fields["changes"]), rec.get("changes")):
            fields["changes"] = rec["changes"]
    from kiro_crew.change_card_app_kinds import KIND_APP_INSTALL

    if kind == KIND_APP_INSTALL:
        # A card stored when it listed every family the manifest names, ``"network":
        # false`` as allowed too, is the same card without those rows, and one stored
        # when an object grant (``chatLaunch``) read as Python's text is the same card
        # with that text: each is kept, and shows the current rows. Its install step is
        # unchanged.
        from kiro_crew.change_card_app_plans import python_text_grants, without_unasked_grants

        stored = without_unasked_grants(rec.get("changes"), before)
        if _rows_match(fields["changes"], stored) or _rows_match(
            python_text_grants(fields["changes"], before), stored
        ):
            rec = {**rec, "changes": fields["changes"]}
    # A card stored before its env and headers rows named their entries is the
    # same card without ``PAIR_NAMES_KEY``: it is kept, and shows the current rows.
    if _rows_match(fields["changes"], rec.get("changes")):
        rec = {**rec, "changes": fields["changes"]}
    # ``risk`` is re-derived rather than compared: a build that reclassifies a
    # setting would otherwise drop every authentic card on it, with its history
    # and Undo, and the record then carries the risk this build derives. So is
    # ``undo_label``, which the kind alone names: a build that names an Undo
    # anew keeps every card, and each shows this build's name.
    if any(
        not _same(fields[k], rec.get(k))
        for k in _DERIVED_KEYS
        if k not in ("risk", "undo_label") and (k != "widen" or "widen" in rec)
    ):
        return None
    # A goal card stored before its Heartbeat checkbox has ["long_term"] and a
    # snapshot with no ``heartbeat``, so it rebuilds to its own plan and keeps
    # its history and Undo.
    legacy_goal = kind == catalog.KIND_CREWMATE_GOAL and _same(["long_term"], rec.get("editable"))
    if not _same(list(catalog.KINDS[kind].editable), rec.get("editable")) and not legacy_goal:
        return None
    plan = rec.get("plan")
    if not isinstance(plan, dict):
        return None
    status = rec["status"]
    apply_plan = preview["apply"]
    if not _same(apply_plan, plan.get("apply")):
        # A crewmate.create card stored before goal records: the same card with
        # the goal in description. An mcp.server add card stored before the add
        # passed mount_only: the same step without it. Still unrun, either runs
        # the current plan; once applied, its steps and evidence keep the shape
        # they ran with.
        legacy_create = kind == catalog.KIND_CREWMATE_CREATE and any(
            _same(catalog.legacy_create_apply(params, first_greeting=g), plan.get("apply"))
            for g in (True, False)
        )
        from kiro_crew.change_card_mcp_server import ACTION_ADD, legacy_add_apply

        legacy_mcp_add = (
            kind == catalog.KIND_MCP_SERVER
            and params.get("action") == ACTION_ADD
            and _same(legacy_add_apply(apply_plan), plan.get("apply"))
        )
        if not (legacy_create or legacy_mcp_add):
            return None
        if status == STATUS_APPLYING or status not in _PRE_APPLY_STATUSES:
            apply_plan = plan["apply"]
    if status in _PRE_APPLY_STATUSES and not _same(
        preview.get("undo_unavailable_reason"), rec.get("undo_unavailable_reason")
    ):
        if not _legacy_no_undo(kind, params, preview, rec):
            return None
        # Not applied yet, so it takes this build's reason and its press arms the Undo.
        rec = {**rec, "undo_unavailable_reason": preview.get("undo_unavailable_reason")}
    undo = plan.get("undo")
    if undo is not None:
        if status not in (STATUS_APPLIED, STATUS_PARTIAL, STATUS_UNDONE):
            return None
        evidence = rec.get("evidence")
        after = rec.get("after") or {}
        if not isinstance(evidence, list) or not isinstance(after, dict):
            return None
        try:
            rebuilt_undo, _reason = catalog.build_undo(
                kind,
                params,
                before,
                evidence,
                catalog.applied_write_count(apply_plan, len(evidence)),
                {"rule_id": after.get("id")},
            )
        except Exception:
            return None
        if rebuilt_undo is None:
            return None
        if not _same(rebuilt_undo, undo):
            # A goal card stored while its Undo turned the Heartbeat off before it took
            # the goal back: the same two steps. Not begun, it runs them in the current
            # order; begun, its evidence counts the steps in the order they ran.
            if kind != catalog.KIND_CREWMATE_GOAL or not _same(rebuilt_undo[::-1], undo):
                return None
            if rec.get("undo_evidence"):
                rebuilt_undo = rebuilt_undo[::-1]
        undo = rebuilt_undo
    return {**rec, "params": params, **fields, "plan": {"apply": apply_plan, "undo": undo}}


def _jsonable(value: Any) -> Any:
    import dataclasses

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _jsonable(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)
