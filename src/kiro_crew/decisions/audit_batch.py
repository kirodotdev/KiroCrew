"""One SEL ``governance_decision`` row per check when every item it asks permits.

Two of the decision seam's blocking checks ask the governance ceiling about
several items in one call: :func:`capability.is_decisions_denied` with a provider
(``capabilities.decisions``, ``capabilities.decisions_local``, ``providers:<id>``)
and :func:`capability.targets_denied` (``points:``, ``models:``, ``endpoints:``).
A row per item costs about 1 ms of caller and writer time on the turn path, so
when the send path (``gate``) runs one of those checks inside :func:`coalescing`,
the check collects its items' rows (:func:`collect`) and writes them before it
returns, in the same worker thread. Every other caller writes one row per item:

- every item permitted, and more than one: ONE row, ``outcome="allowed"``, whose
  ``resources`` names every item in evaluation order and whose ``scope``,
  ``rule``, ``layer`` and ``reason`` metadata carry each item's value in the same
  order, joined by :data:`JOIN`;
- otherwise (a denial, the fail-closed degrade, the edition lock, an exception):
  every row exactly as it would have been written without the batch, in order
  among the ``governance_decision`` rows (a ``governance_degraded`` event an item
  raises is written when it happens, so it lands before the batch's rows);
- a joined line longer than the ``kirocrew sel`` text view prints, one the SEL's
  redaction would rewrite, or a value that itself carries the separator: one row
  per item, so nothing is cut off the record or misread.

Nothing is held across an ``await``: a batch lives inside one blocking call, so
a cancel, a timeout or a shutdown between hops finds every row already handed to
the SEL, as it did before. The order of the rows and the policy-generation
bracket around them are those of the checks themselves.
"""

from __future__ import annotations

import contextvars
import logging
from contextlib import contextmanager
from typing import Any, Iterator

logger = logging.getLogger(__name__)

#: Separator between items, and between their per-item values, in a coalesced row.
JOIN = "; "

#: Longest coalesced ``resources`` written as one row: what the ``kirocrew sel``
#: text view prints of the field (``cli_commands_security``), so the CLI shows
#: every item of a coalesced row. Longer lines are written one row per item.
MAX_COALESCED_CHARS = 120

_CURRENT: contextvars.ContextVar["AuditBatch | None"] = contextvars.ContextVar(
    "decisions_audit_batch", default=None
)


def current() -> "AuditBatch | None":
    """The batch the running check collects into, or ``None`` (write at once)."""
    return _CURRENT.get()


#: Set by the send path (``gate``) around its two checks: only there are a
#: check's all-permitted rows coalesced. Every other caller writes one row per item.
_COALESCE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "decisions_audit_coalesce", default=False
)


@contextmanager
def coalescing() -> Iterator[None]:
    """Let the checks run inside this block coalesce their all-permitted rows."""
    token = _COALESCE.set(True)
    try:
        yield
    finally:
        _COALESCE.reset(token)


def enabled() -> bool:
    """Whether the running check may coalesce its rows (inside :func:`coalescing`)."""
    return _COALESCE.get()


@contextmanager
def collect(enabled: bool = True) -> Iterator["AuditBatch | None"]:
    """Collect this check's governance rows until the block ends, then write them.

    Blocking (the SEL write): use it inside a check that already runs off the
    event loop. A block that leaves by an exception writes every row by itself.
    With *enabled* false nothing is collected and each row is written at once.
    """
    if not enabled:
        yield None
        return
    batch = AuditBatch()
    token = _CURRENT.set(batch)
    ok = False
    try:
        yield batch
        ok = True
    finally:
        _CURRENT.reset(token)
        batch.flush(coalesce=ok)


class AuditBatch:
    """The ``log_governance_decision`` keyword sets one check produced, in order."""

    def __init__(self) -> None:
        self._rows: list[dict[str, Any]] = []
        self._closed = False

    def add(self, **row: Any) -> None:
        """Hold one row (the keywords ``log_governance_decision`` takes). Never raises."""
        if self._closed:
            _write(row)
            return
        self._rows.append(row)

    def flush(self, *, coalesce: bool = True) -> None:
        """Write what was held: one row when every item permitted, else each row. Never raises."""
        if self._closed:
            return
        self._closed = True
        rows, self._rows = self._rows, []
        coalesced = _coalesce(rows) if coalesce else None
        if coalesced is None:
            for row in rows:
                _write(row)
            return
        _write(coalesced)


def _coalesce(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one row for *rows*, or ``None`` when they must be written one by one."""
    if len(rows) < 2 or any(row.get("outcome") != "allowed" for row in rows):
        return None
    first = rows[0]
    if any(
        row.get(key) != first.get(key)
        for row in rows
        for key in ("session_key", "agent", "tool_name")
    ):
        return None
    columns = {
        key: [str(row.get(key) or "") for row in rows]
        for key in ("scope", "rule", "layer", "reason")
    }
    entries = [_entry(row) for row in rows]
    if any(JOIN in value for values in (entries, *columns.values()) for value in values):
        # A value carrying the separator would make the joined line undecodable.
        return None
    items = JOIN.join(entries)
    if len(items) > MAX_COALESCED_CHARS or not _redaction_leaves_unchanged(items):
        return None
    scopes = set(columns["scope"])
    return {
        "session_key": first.get("session_key", ""),
        "agent": first.get("agent", "kirocrew"),
        "tool_name": first.get("tool_name", ""),
        "scope": scopes.pop() if len(scopes) == 1 else JOIN.join(columns["scope"]),
        "item": items,
        "outcome": "allowed",
        "rule": JOIN.join(columns["rule"]),
        "layer": JOIN.join(columns["layer"]),
        "reason": JOIN.join(columns["reason"]),
    }


def _redaction_leaves_unchanged(items: str) -> bool:
    """Whether the SEL's own passes leave *items* as it is, so its length is what is shown.

    A line the redactors would rewrite can grow past :data:`MAX_COALESCED_CHARS`
    after this check, so it is written one row per item instead.
    """
    try:
        from kiro_crew.platform.context import redact_via_context
        from kiro_crew.sel import _redact_text

        return _redact_text(redact_via_context(items)) == items
    except Exception:
        # No redaction to measure by: write the rows one by one rather than risk a cut.
        return False


def _entry(row: dict[str, Any]) -> str:
    """How one item reads inside a coalesced ``resources``: its item, else its scope."""
    return str(row.get("item") or row.get("scope") or "")


def _write(row: dict[str, Any]) -> None:
    """Write one row through the SEL's own helper. Never raises."""
    try:
        # Local import is DELIBERATE (matches the other SEL sites): the test suite
        # patches ``kiro_crew.sel.sel``, which a load-time binding would bypass.
        from kiro_crew.sel import sel

        sel().log_governance_decision(**row)
    except Exception:
        # SEL writes to a file, but an audit failure must never wedge a decision.
        logger.debug("decisions: could not write a governance row", exc_info=True)
