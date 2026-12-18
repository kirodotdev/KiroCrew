"""The mask a dashboard page's fold values cross: session keys removed, strings redacted.

:mod:`kiro_crew.dashboard.handlers.member_dashboard` re-exports every name here, and
that is the import path callers use.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from kiro_crew.platform.context import redact_via_context

#: Any key whose VALUE is a worker's session key, dropped from a value on its way to a
#: page. Named for the whole repository's rule rather than for one fold: the conductor
#: ledger's is that no reader but the conductor sees a session key, and
#: ``work_ledger_board._MASKED_ITEM_FIELDS`` masks exactly this on the Crew page.
#:
#: ``crew_key`` is the panel's ownership digest, which the panel read route withholds
#: from every client; a page that binds the ``panel`` fold must not carry it either.
_MASKED_VALUE_KEYS = frozenset({"worker_session_key", "crew_key"})

#: Event kinds whose ``text`` IS a session key, so masking the item field alone leaves
#: the key on the page inside the event log. The line is kept for its ``kind`` and
#: ``ts``, which a timeline needs and which the key is not required to express.
_KEY_BEARING_EVENT_KINDS = frozenset({"bind"})


def _page_safe(value: Any, _seen: "dict[str, str] | None" = None) -> Any:
    """*value* made safe to put on a page: session keys removed, strings redacted.

    ONE traversal doing both, because both are the same question asked of the same
    bytes -- what must not reach a browser -- and two passes are two places for the
    rule to drift.

    Every string here is AGENT-AUTHORED and nothing between the write and this read
    inspects it. A fold value is whatever a conductor put in the crew log: a
    `session_ledger_record(goal=...)` carrying a pasted private key is rendered by any
    template that binds that fold. Dropping the one field known to be a secret says
    nothing about prose that happens to contain one.

    A mapping's KEYS are agent-authored on the same terms as its values -- an artifact
    name is a free string -- so keys are redacted too, and a key that redacts onto one
    already present is suffixed rather than dropped, so two distinct rows do not
    collapse into one.

    `redact_via_context` rather than a named pair of redactors: it is the canonical
    egress shim, so a host with a loaded companion applies that companion's patterns
    too, and it is fail-closed on a composition error. `work_ledger_board._redact_deep`
    applies the same rule to the same data for the Crew page; this is that rule at the
    dashboard's own chokepoint.

    RECURSIVE and shape-agnostic on purpose. This page is served by
    ``GET /api/members/{slug}/dashboard``, which has no owner check, and a template
    declares its own fold paths -- so which fold reaches a page, and how deep the key
    sits in it, is a decision the TEMPLATE makes. A mask written against one fold's
    item shape covers the template that exists today and not the one adopted tomorrow,
    which is how the same key reached a page twice already: once on a task row and
    once on a board id.

    Applied to the resolved values rather than inside a fold, because the fold is also
    read by the conductor itself, which is the one reader allowed to see the key.

    Each distinct string is redacted ONCE per traversal (*_seen*). A work board repeats
    the same keys and words on every item and event (``status``, ``kind``, ``ts``, an
    item id), so a board of a few hundred items asked the redactor about some ten
    thousand strings, under three thousand of them distinct, and that was most of the
    read's CPU. The redactor is a function of the text alone, so the answer is the same.
    """
    seen: dict[str, str] = {} if _seen is None else _seen
    if isinstance(value, str):
        return _redacted_once(value, seen)
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        kind = value.get("kind")
        for key, item in value.items():
            if key in _MASKED_VALUE_KEYS:
                continue
            if key == "text" and isinstance(kind, str) and kind in _KEY_BEARING_EVENT_KINDS:
                out[key] = ""
                continue
            safe_key = _redacted_once(key, seen) if isinstance(key, str) else key
            if safe_key in out:
                suffix = 2
                while f"{safe_key} ({suffix})" in out:
                    suffix += 1
                safe_key = f"{safe_key} ({suffix})"
            out[safe_key] = _page_safe(item, seen)
        return out
    if isinstance(value, (list, tuple)):
        return [_page_safe(item, seen) for item in value]
    return value


def _redacted_once(text: str, seen: dict[str, str]) -> str:
    """``redact_via_context(text)``, asked once per *seen* traversal."""
    safe = seen.get(text)
    if safe is None:
        safe = seen[text] = redact_via_context(text)
    return safe


def page_safe_for(state: Any, slot: str = "") -> Callable[[Any], Any]:
    """:func:`_page_safe` for one gateway: work items get their worker facts first.

    *slot* is the slot the page's folds are read from, the board's conductor, so each
    item can say whether that main chat is still open (``orphaned``).
    """
    from kiro_crew.dashboard.handlers.work_ledger_board import with_worker_facts

    return lambda value: _page_safe(with_worker_facts(value, state, slot))
