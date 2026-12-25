"""Adding MCP servers to a narrowed session's record: the one fence and the one write.

``work_grant_mcp`` (a conductor's worker) and ``spawn_continue(mcp_servers=...)``
(a parent's sub-agent) both widen a running session's set through :func:`grant`.
The fence:

* each name must be one the session's own spec gives, narrowed by the granting
  session's own selection, so a child never gains a server its starter lacks
  (``unknown_mcp_server``, naming the valid ones);
* the session's backend must carry a per-session selection
  (``mcp_selection_unsupported``);
* a session whose record has no selection keeps every server already: nothing is
  written, and the caller says the list was not applied.

The write adds the names to ``mcp_granted`` on the session's execution record, with
the record read as the compare-and-set base. :func:`restore` puts it back when the
caller's next step fails. Blocking; call both off the event loop.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable


@dataclass(frozen=True)
class Grant:
    """What :func:`grant` did: the record before and after, and the names."""

    before: Any
    after: Any
    added: tuple[str, ...]
    held: tuple[str, ...]

    @property
    def applies(self) -> bool:
        """Whether the session is narrowed at all (``False``: every server already)."""
        from kiro_crew.worker_mcp_selection import selection_of

        return selection_of(self.before) is not None


def grant(
    session_key: str,
    names: tuple[str, ...],
    *,
    granter: str,
    backend: str,
    spec_of: Callable[[Any], Any],
    item: str = "",
) -> Grant:
    """Add *names* to *session_key*'s record, fenced by *granter*'s own selection.

    *spec_of* reads the session's own spec from its record. *item* is the work item the
    grant is for (``mcp_granted_for``); names granted for another one are replaced, not
    kept. The fence is
    *granter*'s selection without its own grants (``starter_scope``), the one dispatch,
    ``[WORKER MCP]`` and ``worker_capabilities`` read, since a grant never reaches a
    child by any route. Raises
    ``worker_mcp_selection.SelectionRefused`` for a missing record
    (``worker_record_unavailable``), a granter that may carry a selection whose record
    cannot be read (``SelectionUnreadable``: its fence is unknown; any other granter's
    is none), a backend or a name the fence
    refuses; nothing is written then.
    """
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.execution_context import bind_session_execution, read_session_execution

    execution = read_session_execution(session_key)
    if execution is None:
        raise sel.SelectionRefused(
            "that session has no execution record, so its servers are unknown",
            "worker_record_unavailable",
        )
    sel.check_backend(backend)
    granted_by, granter_bare = sel.starter_scope(granter)
    bare = sel.bare_of(execution)
    valid = sel.offer(spec_of(execution), granted_by, granter_bare, bare=bare)
    chosen = sel.validate(tuple(names), valid, execution.template_id, bare)
    kept = execution
    if item and execution.mcp_granted_for not in ("", item):
        kept = replace(execution, mcp_granted=())
    current = sel.selection_of(kept)
    held = tuple(chosen) if current is None else tuple(n for n in chosen if n in current)
    added = () if current is None else tuple(n for n in chosen if n not in current)
    if not added:
        return Grant(execution, execution, (), held)
    names_now = tuple(sorted({*kept.mcp_granted, *added}))
    after = replace(kept, mcp_granted=names_now, mcp_granted_for=item)
    bind_session_execution(
        session_key, after, replace_existing=True, expected=execution, vouch=False
    )
    return Grant(execution, after, added, held)


def restore(session_key: str, done: Grant) -> None:
    """Put back the record :func:`grant` wrote (a no-op when it wrote none)."""
    from kiro_crew.execution_context import bind_session_execution

    if done.after is done.before:
        return
    bind_session_execution(
        session_key, done.before, replace_existing=True, expected=done.after, vouch=False
    )
