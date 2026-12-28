"""Session work-ledger tools — durable loop state on disk, not in context.

``schemas()`` returns the advertisement half of each tool; ``HANDLERS`` maps
names to behavior (see ``learn.py`` — this module follows the same template,
including reaching shared plumbing as ``mcp_core`` attributes so tests that
rebind them still intercept the handlers).

The tools carry NO session/slot argument: the backend resolves the calling
session's identity from the request and each session can only touch its own
ledger. Raw HTTP without a recognized session identity is refused (403).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.constants import env_file_display
from kiro_crew.mcp_tools.catalog.ledger import (  # noqa: F401
    schemas,
)
from kiro_crew.validation import MAX_RESPONSE_LEN, sanitize_string

# The read's own ceiling, because the GET does real work rather than serving a
# stored document: ``/api/session-ledger`` folds the slot's crew log, which is
# O(the log) and streams every unit on a cold fold -- the cost model stated in
# ``crew_log.projection.fold_slot_warm``. ``mcp_core._get``'s 10s default is
# sized for a telemetry read and its docstring asks a route like this one to
# raise it.
#
# The value is the write path's: ``session_ledger_record`` reaches the SAME fold
# through ``mcp_core._post``, whose default is 30s, and it pays an append on top.
# A read failing where that write succeeds is the asymmetry this removes, so the
# two budgets are deliberately equal rather than merely both large.
_LEDGER_READ_TIMEOUT_S = 30.0


def _strict_session_key() -> tuple[str, str]:
    """Resolve the calling session strictly, refusing PID-walked identities.

    Returns ``(key, "")`` or ``("", error)``. The lenient default resolver
    includes a ``/proc`` ancestor walk, and a subagent lives under its parent
    slot's process tree — the walk would silently resolve to the PARENT
    session, disclosing or overwriting the parent's ledger. Resolution is
    delegated to :func:`mcp_core.require_strict_session_key`, the shared
    fail-closed gate for reflexive tools (this helper is where that gate was
    promoted from), and the verified key is passed explicitly to the transport
    so the value that was checked is the value that is used.
    """
    return mcp_core.require_strict_session_key(
        "Error: this session's identity could not be verified strictly, "
        "so the ledger is not reachable from here. Subagents inherit no "
        "session identity of their own — record ledger updates from the "
        "parent session instead."
    )


def session_ledger_read(name: str, args: dict[str, Any]) -> str:
    sk, err = _strict_session_key()
    if err:
        return err
    d = mcp_core._get("/api/session-ledger", session_key=sk, timeout=_LEDGER_READ_TIMEOUT_S)
    api_err = d.get("error")
    if api_err:
        return f"Error: {api_err}"
    state = d.get("state") or {}
    events = d.get("events") or []
    if not events and not any(
        state.get(k) for k in ("goal", "phase", "next", "tried", "artifacts")
    ):
        return (
            "This session has no work ledger yet. Use session_ledger_record "
            "to start one when doing long-horizon work. If recording answers "
            "crew_log_unavailable, the ledger is kept in this session's crew log "
            "and that log is off because KIROCREW_CREW_LOG is set to 0, false, no, "
            "off or an unrecognised value: "
            f"unset it (or remove it from {env_file_display()}) and restart "
            "the gateway (the env var is the only setting; there is no config key)."
        )
    return _fit_read(state, events, d.get("read_budget"))


#: The most characters a trimmed ``session_ledger_read`` reply may be. The write
#: caps (50 tried pairs, 32 artifacts, a 20-event tail, 2,000 characters a field)
#: admit a record several times the tool-reply cut, and the cut keeps the head:
#: ``events`` is serialized last, so a cut reply is torn JSON missing its newest
#: events. The same budget as ``work_ledger_read``'s, for the same reason. A caller
#: on KAS, whose cut is smaller, gets a smaller ``read_budget`` from the read route.
_READ_BUDGET_CHARS = 90_000


def _fit_read(state: dict[str, Any], events: list[Any], budget: object = None) -> str:
    """The read as indented JSON the tool-reply cut leaves whole.

    A reply that fits under ``MAX_RESPONSE_LEN`` is rendered exactly as before. One
    that does not is trimmed until :func:`_arrives_whole` accepts it: the longer of
    ``tried`` and ``events`` loses its oldest entry, one at a time, until each holds
    only its newest; then the oldest artifacts go the same way. A leading
    ``truncated`` key counts what each list left out, and is absent when nothing was.

    Each candidate is tried with non-ASCII characters unescaped first, because an
    escaped emoji costs twelve characters of the budget, and escaped when the reply
    sanitizer would change that text's JSON. If even the newest entries overflow,
    they go too, the newest event last: goal, phase and next fit on their own,
    under 60,000 characters escaped.

    *budget* is the read route's ``read_budget``, named for a caller whose engine
    cuts a tool result shorter. It stands in for both figures: a reply longer than
    it is trimmed in the same order until it fits under it. A goal and a next step
    at the text cap can pass that smaller bound once escaped, so after every list
    is empty the goal is halved until the reply fits, and ``omitted_goal_chars``
    counts what it lost: the next step is what a resumed cycle acts on.
    """
    ceiling, limit = MAX_RESPONSE_LEN, _READ_BUDGET_CHARS
    if isinstance(budget, int) and not isinstance(budget, bool) and 0 < budget < limit:
        ceiling = limit = budget
    text = json.dumps({"state": state, "events": events}, indent=2)
    if len(text) <= ceiling:
        return text
    events = list(events)
    tried = list(state.get("tried") or [])
    artifacts = dict(state.get("artifacts") or {})
    goal = state.get("goal")
    counts = {"events": len(events), "tried": len(tried), "artifacts": len(artifacts)}

    def render(ensure_ascii: bool) -> str:
        doc: dict[str, Any] = {
            "state": {**state, "tried": tried, "artifacts": artifacts},
            "events": events,
        }
        omitted = {
            "omitted_oldest_events": counts["events"] - len(events),
            "omitted_oldest_tried": counts["tried"] - len(tried),
            "omitted_oldest_artifacts": counts["artifacts"] - len(artifacts),
        }
        if isinstance(goal, str) and goal != state.get("goal"):
            doc["state"]["goal"] = goal
            omitted["omitted_goal_chars"] = len(state["goal"]) - len(goal)
        if any(omitted.values()):
            note = {**omitted, "reason": "the full record is larger than one tool reply"}
            doc = {"truncated": note, **doc}
        return json.dumps(doc, indent=2, ensure_ascii=ensure_ascii)

    while True:
        for ensure_ascii in (False, True):
            text = render(ensure_ascii)
            if _arrives_whole(text, limit):
                return text
        if len(tried) > 1 or len(events) > 1:
            (tried if len(tried) >= len(events) else events).pop(0)
        elif len(artifacts) > 1:
            del artifacts[next(iter(artifacts))]
        elif tried:
            tried.clear()
        elif artifacts:
            artifacts.clear()
        elif events:
            events.clear()
        elif isinstance(goal, str) and len(goal) > 1:
            # Only a caller's smaller budget reaches here: under the default one
            # goal, phase and next fit on their own.
            goal = goal[: len(goal) // 2]
        else:
            # shortcut: unreachable within the write caps (phase and next are under
            # 26,000 characters escaped); clip fields if the caps ever grow.
            return text


def _arrives_whole(text: str, limit: int = _READ_BUDGET_CHARS) -> bool:
    """Whether *text* reaches the reader as the trimmed read it encodes.

    ``build_tool_response`` runs every reply through ``sanitize_string`` before the
    cut, and on unescaped JSON that pass changes more than whitespace: NFC composes a
    combining mark into the ``n`` of a ``\\n`` escape, merges two artifact keys, and
    rewrites a decomposed file name in an artifact pointer. So the candidate must
    fit *limit* and decode, as it will be sent, to exactly the document it encodes.
    The raw length is checked first, because the sanitizer costs a pass over the
    whole text.
    """
    # shortcut: text the sanitizer would shrink (zero-width characters in an
    # artifact) is trimmed by its raw length; sanitize first if one ever matters.
    if len(text) > limit:
        return False
    sent = sanitize_string(text)
    if len(sent) > limit:
        return False
    try:
        return bool(json.loads(sent) == json.loads(text))
    except ValueError:
        return False


def session_ledger_record(name: str, args: dict[str, Any]) -> str:
    payload = {
        k: v
        for k, v in args.items()
        if k
        in (
            "goal",
            "phase",
            "next",
            "tried_approach",
            "tried_rejected_because",
            "artifacts",
            "event",
            "event_kind",
        )
        and v is not None
    }
    if not payload:
        return "Error: nothing to record — pass at least one field"
    sk, err = _strict_session_key()
    if err:
        return err
    d = mcp_core._post("/api/session-ledger/record", payload, session_key=sk)
    api_err = d.get("error")
    if api_err:
        return f"Error: {api_err}"
    state = d.get("state") or {}
    phase = state.get("phase") or "(unset)"
    line = f"Recorded. phase={phase} next={state.get('next') or '(unset)'}"
    if d.get("durable") is False:
        # The route answers this when the crew log's writer had not taken the append by
        # the time the call returned. The record is correct and the next update
        # supersedes it, but the caller is usually about to rely on surviving a restart,
        # so it is told rather than left to assume the write is on disk.
        line += (
            " (NOT yet on disk: the log writer was still busy, so this update may not "
            "survive a restart -- record it again if that matters)"
        )
    return line


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "session_ledger_read": session_ledger_read,
    "session_ledger_record": session_ledger_record,
}
