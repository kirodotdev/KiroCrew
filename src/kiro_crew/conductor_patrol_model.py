"""The patrol model: a conductor's routine patrol turns on a cheaper model, off by default.

``agent.role_models.patrol`` names the model. Empty, the shipped value, changes nothing:
every turn keeps the chat's own model. Set, a turn runs on it only when the fire
that starts it classes the wake as routine patrol BEFORE the turn starts
(:func:`routine_patrol_wake`): a work-ledger watch's cycle that names no item, or
one whose every named item reported ``done``. Every other turn -- a person's
message, a card, a worker's ``question`` or ``blocked``, a stall, a deliverable,
the board's last item closing, a recovery or a resumed or compacted session --
runs on the chat's own model, because only that fire sets the mark.

A patrol turn may read, run ``accept_eval``, record a ``pass`` and close that item. Any other write is refused at the gateway route the tool calls
(:func:`write_needs_main_model`, enforced by :func:`handoff_middleware`), the turn
is marked handed off, and when it ends the same wake is queued to run again on
the chat's own model (``dashboard.chat_turn.patrol_model``). The refusal is code,
not prompt words: the route answers 409 and the write never happens.

The table of running patrol turns is keyed by the session's ledger spelling
(:func:`kiro_crew.session_ledger_layout.ledger_key`), the same fold the work-ledger
routes use for ``X-Session-Key``. Every call runs on the event loop.

The route check fails closed: every gateway write but the reads it lists, a pass
and its close, and ``nothing_to_do`` hands off.

shortcut: a shell command, a file edit and the turn's own reply text do not reach a
gateway route, so they are not refused, and the check finds the patrol turn by the
request's ``X-Session-Key``, so it covers the tool calls that send it (every Kiro
Crew tool does), not a request made without one. Upgrade by moving the check into the
PreToolUse gate if patrol turns turn out to need it. Upgrade by moving the check
into the PreToolUse gate if patrol turns turn out to need it.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from kiro_crew.config.sections_agent_fields import PATROL_ROLE
from kiro_crew.session_ledger_layout import ledger_key

logger = logging.getLogger(__name__)

#: ``model/selected`` sources this feature writes to the crew log: the turn moved
#: onto the patrol model, the chat's own model came back after a turn that handed
#: off, and the chat's own model came back after a turn that finished on patrol.
SOURCE_PATROL = "patrol"
SOURCE_HANDOFF = "patrol_handoff"
SOURCE_RESTORE = "patrol_restore"

#: The refusal code a handed-off write answers with.
HANDOFF_CODE = "patrol_handoff"

#: A brief of an item that reported ``done`` (``ledger_wake.wake_brief``), or of a
#: ``pending`` verdict whose recheck time came (``ledger_wake.recheck_brief``).
_DONE_BRIEF = re.compile(r"\[work-ledger wake\] item=\S+ (?:reason=recheck_due )?status=done")
#: The read pointer under the briefs (``ledger_wake.WAKE_READ_POINTER``).
_POINTER_PREFIX = "[work-ledger] "
#: The footer the probe adds once per wake (``WorkLedgerProbe.wake_suffix``).
_FOOTER_PREFIX = "The work-ledger watch stays armed."


def configured_model() -> str:
    """``agent.role_models.patrol`` from the live config snapshot, or ``""``.

    The snapshot is a plain attribute read, so the turn path does no config I/O on
    the event loop. Before the watcher has started there is none: off.
    """
    try:
        from kiro_crew.config import live

        config = live.snapshot()
        if config is None:
            return ""
        return str(config.agent.role_models.get(PATROL_ROLE, "") or "")
    except Exception:
        logger.warning("patrol model: could not read agent.role_models.patrol", exc_info=True)
        return ""


def routine_patrol_wake(
    *, wake_text: str, terminal_line: str = "", floor_check_woke: bool = False
) -> bool:
    """Whether a work-ledger watch's wake is routine patrol, from its text alone.

    *wake_text* is the news the fire prefixes onto the cycle
    (``ledger_wake.wake_turn_text``): brief lines, then the read pointer. Empty
    means a cycle that names no item. Routine when it names none, or when every
    brief is a ``done`` one. Any other line -- a ``question`` or ``blocked``
    report, a stall, a deliverable, a host posture change, the board's last item
    closing, a truncated list -- makes it not routine. So does a final-wake line, and
    a quiet-floor turn whose code check found an item that needs the conductor
    (*floor_check_woke*: stale, orphaned, past its budget and the like), which carries
    no brief of its own.
    """
    if terminal_line or floor_check_woke:
        return False
    for line in (wake_text or "").splitlines():
        line = line.strip()
        if not line or line.startswith((_POINTER_PREFIX, _FOOTER_PREFIX)):
            continue
        if not _DONE_BRIEF.fullmatch(line):
            return False
    return True


@dataclass
class PatrolTurn:
    """One turn running on the patrol model, and what made it hand off."""

    keys: tuple[str, ...]
    model: str
    #: What the first refused write was (``"work_ledger_record create"``); ``""``
    #: while the turn has written nothing it may not.
    handoff: str = ""


#: Ledger-spelled session key -> the patrol turn running on it.
_ACTIVE: dict[str, PatrolTurn] = {}


def begin(session_keys: Any, model: str) -> PatrolTurn:
    """Note a turn on the patrol model for every spelling in *session_keys*."""
    keys = tuple(dict.fromkeys(ledger_key(str(k)) for k in session_keys if k))
    record = PatrolTurn(keys=keys, model=model)
    for key in keys:
        _ACTIVE[key] = record
    return record


def end(record: PatrolTurn | None) -> None:
    """Take *record* out of the table. Never raises."""
    if record is None:
        return
    for key in record.keys:
        if _ACTIVE.get(key) is record:
            del _ACTIVE[key]


def active(session_key: str) -> PatrolTurn | None:
    """The patrol turn running on *session_key*, if any."""
    if not session_key:
        return None
    return _ACTIVE.get(ledger_key(session_key))


#: Methods that never write. Every other method is a write unless allowed below.
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
#: Routes an agent tool or the turn's own plumbing sends with a writing method that
#: only read (or only prove the turn is alive). Fail closed: a route missing here
#: is refused, which costs a rerun on the chat's own model, never a write.
_ALLOWED_PATHS = frozenset(
    {
        "/api/session-keepalive",
        "/api/session-control/read",
        "/api/session-control/status",
        "/api/session-control/history",
        "/api/session-control/summary",
        "/api/session-control/crews",
        "/api/session-control/worker-capabilities",
        "/api/member/self/goals/read",
        "/api/member/self/memory/list",
        "/api/member/self/capabilities",
        "/api/search/segment",
        "/api/sessions/history-access",
        "/api/sessions/summarize",
        "/api/skills/-/discover",
        "/api/knowledge/remote-search",
        "/api/slack-history",
        "/api/slack-profile",
    }
)
_LEDGER_RECORD_PATH = "/api/work-ledger/record"
#: Routes shared by reads and writes, judged by one field of the body: the values
#: that only read pass.
_BODY_READS: dict[str, tuple[str, frozenset[str]]] = {
    "/api/session-control/queue": ("action", frozenset({"list"})),
    "/api/crons/tools": ("name", frozenset({"cron_list"})),
    "/api/slack/code-channel/tool": ("tool", frozenset({"code_channel_read_plan_canvas"})),
    "/api/session-directive": ("tool", frozenset({"nothing_to_do"})),
    "/api/pinned-memory": ("op", frozenset({"list"})),
}
#: Routes whose body the middleware reads to judge the request.
_JUDGED_BY_BODY = frozenset({_LEDGER_RECORD_PATH, *_BODY_READS})


def guarded_path(method: str, path: str) -> bool:
    """Whether a request is a write a patrol turn must be judged on."""
    return method not in _READ_METHODS and path not in _ALLOWED_PATHS


def write_needs_main_model(path: str, body: Any) -> str:
    """Name the write a patrol turn may not make, or ``""`` when it may.

    An allow list: everything a patrol turn writes is refused but a read on a shared
    route (:data:`_BODY_READS`) and, on the work-ledger record route, settling a
    pass: a ``pass`` verdict, and an ``accepted`` close, which the store itself
    refuses unless the item's recorded verdict is ``pass``. ``work_ledger_record``
    sends a close with a verdict as those two writes.
    """
    doc = body if isinstance(body, dict) else {}
    if path in _BODY_READS:
        field_name, reads = _BODY_READS[path]
        value = str(doc.get(field_name) or "")
        return "" if value in reads else f"{path} {value[:64]}".strip()
    if path != _LEDGER_RECORD_PATH:
        return path
    action = str(doc.get("action") or "")
    item_id = str(doc.get("item_id") or "")
    if action == "verdict" and doc.get("verdict") == "pass" and item_id:
        return ""
    if action == "close" and doc.get("state") == "accepted" and item_id:
        return ""
    return f"work_ledger_record {action[:64] or '(no action)'}".strip()


#: Session directives a patrol turn may issue: ending a quiet turn.
_ROUTINE_DIRECTIVES = frozenset({"nothing_to_do"})


def refuse_directive(session_key: str, kind: str) -> str:
    """The refusal for session directive *kind* on a patrol turn, or ``""``.

    ``monitor_stop``, ``monitor_update``, ``autonudge_stop``, ``reset_conversation``
    and the rest reach the gateway as directives, not routes, so their consumer asks
    here. A refusal marks the turn handed off, as a refused route does.
    """
    record = active(session_key)
    if record is None or kind in _ROUTINE_DIRECTIVES:
        return ""
    if not record.handoff:
        record.handoff = kind
        logger.info("patrol model: %s refused on %s; the wake hands off", kind, record.keys[0])
    return f"Error: {refusal_text(kind)}"


def refusal_text(what: str) -> str:
    """The error a handed-off write answers with."""
    return (
        f"{what} is not run on a patrol turn: this turn is on the patrol model, which "
        "only reads, runs accept_eval and closes passed items. Nothing was written. "
        "End this turn now with no further writes; the same wake runs again on the "
        "chat's own model, which makes this call."
    )


@web.middleware  # type: ignore[misc]
async def handoff_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Refuse a write a patrol turn may not make, and mark that turn handed off.

    Restricts only: a request that is not an agent tool's (no ``internal_auth``),
    one from a session that runs no patrol turn, a read, and an allowed write go on
    unchanged. Inner to token auth, which sets ``internal_auth``, as
    ``card_send.card_turn_delegation_middleware`` is. ``X-Session-Key`` is read as
    the work-ledger routes read it; a key naming another session can only cause a
    refusal for that session's patrol turn, never a grant.
    """
    if request.get("internal_auth") is not True or not guarded_path(request.method, request.path):
        return await handler(request)
    record = active(request.headers.get("X-Session-Key", ""))
    if record is None:
        return await handler(request)
    body: Any = None
    if request.path in _JUDGED_BY_BODY:
        try:
            body = json.loads(await request.read() or b"{}")
        except (ValueError, UnicodeDecodeError):
            body = None
    what = write_needs_main_model(request.path, body)
    if not what:
        return await handler(request)
    if not record.handoff:
        record.handoff = what
        logger.info("patrol model: %s refused on %s; the wake hands off", what, record.keys[0])
    return web.json_response(
        {"error": refusal_text(what), "code": HANDOFF_CODE},
        status=409,
    )
