"""A conductor names the MCP servers a dispatched worker gets (``mcp_servers``).

``session_create`` and ``work_dispatch`` take an optional ``mcp_servers`` list. The
child session then carries only the named servers plus what it needs to talk to its
conductor (:data:`CONDUCTOR_CHANNEL_SERVERS`), in every
place a server reaches a session. Rules this module holds:

* **Only narrows.** The names are checked against the servers the child's spec
  already gives (``mate_capability_catalog.callable_servers``, which leaves out a
  server the spec switches off), less any server an MCP config scope switches off.
  An unknown name is refused before any session exists, naming the valid ones.
  Nothing is ever added.
* **Only what a worker needs to talk to its conductor is always kept**
  (:data:`CONDUCTOR_CHANNEL_SERVERS`: ``kirocrew-core`` and ``kirocrew-work``). They
  are not names ``mcp_servers`` takes, and ``[WORKER MCP]`` leaves them out. Kiro
  Crew's other servers are named or granted like any other.
* **A positive backend set** (:data:`SELECTION_BACKENDS`). Anywhere else a call that
  names ``mcp_servers`` is refused ``mcp_selection_unsupported`` before spawn.
* **Stateless.** The selection lives on the child's execution record
  (``ExecutionContext.mcp_selection``); nothing here keeps per-caller data. The one
  thing held in memory is which sessions' records were read carrying a selection
  (:func:`may_carry_selection`), a copy of the record's own word that tells a record
  that cannot be read from one with no selection. A record with no selection
  (``None``) leaves every reader below returning its input as is.
* **Inherited.** A sub-agent run, or a worker a narrowed worker dispatches, takes
  the record's selection with it (``execution_context.derive_execution``), so a
  narrowed worker's children never get a withheld server.

Narrowing is a memory and start-time measure, not a permission fence: a worker that
rewrites its own record gets at most what every worker has on main today. A missing
record reads as no selection. A record that exists but cannot be read is no selection
too for a session not known to carry one (:func:`may_carry_selection`), such as a
person's own chat, because only automation gives a session one. For a session that may
carry one it raises :class:`SelectionUnreadable` from :func:`session_scope` and
:func:`starter_scope`,
because what the session was given is unknown, and each reader refuses what it would
judge against a selection: the tool gate refuses the call (:func:`gate_refusal`), a
start, a grant or a ``worker_capabilities`` read is refused, and a turn shows no
``[WORKER MCP]`` block. The same selection sets the agent
budget's price of a claim (:func:`record_price`, read through
:func:`selection_of`, which the KAS start mounts from by :func:`session_scope`, and
:func:`engine_shares_now`): an empty one with no grant is charged
``agent_budget.LEAN_SESSION_COST_MB``, and each server given adds
``agent_budget.SERVER_COST_MB``.

How a withheld server is removed from a spec (:func:`narrowed_spec`): its entry is
kept switched off (``disabled: true``) and every ``@server`` ref leaves ``tools`` and
``allowedTools`` (``worker_agent._drop_servers``). The switch-off is what every
projection already honours for a person's own switch-off: the KAS agent block and
its session-level stubs (``kas_spec_projection.muted_stubs``), the array hosts'
``session/new`` array and allowlist (``session_mcp.session_mcp_projection``). No
grant, allowed tool or auto-approve is added, and ``permissions`` stays derived from
the narrowed ``allowedTools``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from kiro_crew.agent_files import MATE_WORKER_AGENT_FILENAME
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MATE_WORKER_KIT
from kiro_crew.config import paths
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

logger = logging.getLogger(__name__)

#: The backends a selection runs on: the ones whose per-session worker spec is
#: captured live for a Bot's worker (``test/fixtures/acp_frames/*/worker-kit-live.jsonl``,
#: kas, claude, codex, pi), because a selection rides the same per-session seam
#: (``session_mcp_crewmate._crewmate_worker_spec`` and KAS's projection).
SELECTION_BACKENDS = ACP_BACKENDS_MATE_WORKER_KIT

#: What a worker another session opens gets when it names no ``mcp_servers``:
#: :data:`CONDUCTOR_CHANNEL_SERVERS` and nothing else (``()``). ``None`` here would be
#: every server, as before. It applies to :data:`DEFAULT_TEMPLATES` and to a Bot's
#: own worker (:func:`takes_default`), and only on :data:`SELECTION_BACKENDS`.
DEFAULT_SELECTION: tuple[str, ...] | None = ()

#: The agent a conductor's default applies to: the dispatched worker template.
DEFAULT_TEMPLATES = frozenset({"kirocrew-worker"})
#: The agents a lean record runs: the template, and a Bot's own worker (same default).
LEAN_TEMPLATES = DEFAULT_TEMPLATES | {MATE_WORKER_AGENT_FILENAME.removesuffix(".json")}

#: Most names one call may give, and the longest name taken.
MAX_NAMES = 64
MAX_NAME_CHARS = 128

UNKNOWN_CODE = "unknown_mcp_server"
UNSUPPORTED_CODE = "mcp_selection_unsupported"
INVALID_CODE = "invalid_field_type"
NOT_GIVEN_CODE = "mcp_server_not_given"
FIXED_CODE = "mcp_servers_fixed"
#: A named list on an agent whose derived spec cannot be verified
#: (``agent.DerivedSpecStale``): its servers are unknown, so nothing is checked.
STALE_CODE = "worker_spec_stale"
STALE_TEXT = (
    "the agent's spec is out of date, so the MCP servers it can be given are unknown "
    "until the gateway rewrites it"
)


#: How a narrowed worker gets a server it was not given, said where it learns of one.
HOW_TO_GRANT = (
    "If the item needs one, report `question` with `artifacts` `mcp_request` naming it; "
    "your conductor grants it to this session and you keep your item"
)


#: How a sub-agent or a workflow or task step gets a server it was not given: it has
#: no item to ask on, so it says so in the reply its starter reads.
HOW_TO_ASK_IN_REPLY = (
    "If the work needs one, stop and say so in your reply, naming it: whoever started "
    "you can run you again with it named in `mcp_servers=[...]` on spawn_run, "
    "ctx.agent() or task_run"
)


def starter_words(session_key: str, bare: bool) -> tuple[str, str, str]:
    """``(what the session is, who started it, how it asks)`` for the not-given texts.

    A step's record is *bare* (:func:`bare_of`); a sub-agent run's key is its
    ``subagent:`` key, the one identity a run's session carries. Any other narrowed
    session is a worker, which asks its conductor through its item.
    """
    if bare:
        return "step", "script", HOW_TO_ASK_IN_REPLY
    if session_key.startswith("subagent:"):
        return "sub-agent", "parent", HOW_TO_ASK_IN_REPLY
    return "worker", "conductor", HOW_TO_GRANT


class SelectionRefused(ValueError):
    """A ``mcp_servers`` the dispatch cannot honour, with the refusal code."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


#: A session record that exists but cannot be read, so its selection is unknown.
UNREADABLE_CODE = "mcp_selection_unreadable"


class SelectionUnreadable(SelectionRefused):
    """*session_key*, a session that may carry a selection (:func:`may_carry_selection`),
    has an execution record that cannot be read, so the MCP servers it was given are
    unknown. Raised by :func:`session_scope` and :func:`starter_scope` instead of
    answering no selection, which is every server."""

    def __init__(self, session_key: str) -> None:
        super().__init__(
            f"the MCP servers session {session_key} was given are unknown, because its "
            "session record cannot be read right now",
            UNREADABLE_CODE,
        )


#: What every narrowed worker keeps, named or not: what it needs to talk to its
#: conductor. ``kirocrew-work`` carries ``work_brief`` and ``work_report``, its only
#: channel up; ``kirocrew-core`` carries ``skill_search``, ``wait`` and the rest its
#: prompt and briefs lean on. Every other Kiro Crew server (``kirocrew-cron``,
#: ``-guide``, ``-mate``, ``-computer`` and the opt-in ones) is named or granted like
#: any server of the person's.
CONDUCTOR_CHANNEL_SERVERS: tuple[str, ...] = ("kirocrew-core", "kirocrew-work")

#: What a CONDUCTOR child keeps beyond that: ``kirocrew-dashboard`` carries the
#: ``session_create`` and ``work_dispatch`` a conductor exists to call.
CONDUCTOR_KEPT_SERVERS: tuple[str, ...] = ("kirocrew-dashboard",)


def always_kept(agent: str = "", bare: bool = False) -> frozenset[str]:
    """The servers no selection withholds from a session running *agent*: the one
    place the kept set is decided, by kind. Every agent keeps
    :data:`CONDUCTOR_CHANNEL_SERVERS`; a goal conductor
    (``caller_access.CONDUCTOR_AGENTS``) also keeps :data:`CONDUCTOR_KEPT_SERVERS`.
    A *bare* record (a workflow or task step, :data:`KIND_STEP`) keeps nothing: it
    reports by its reply, so even Kiro Crew's own servers are named like any other."""
    from kiro_crew.dashboard.session_control_parts.caller_access import CONDUCTOR_AGENTS

    if bare:
        return frozenset()
    if agent in CONDUCTOR_AGENTS:
        return frozenset((*CONDUCTOR_CHANNEL_SERVERS, *CONDUCTOR_KEPT_SERVERS))
    return frozenset(CONDUCTOR_CHANNEL_SERVERS)


def _agent_of(spec: Any) -> str:
    name = spec.get("name") if isinstance(spec, dict) else None
    return name if isinstance(name, str) else ""


def parse(raw: object) -> tuple[str, ...] | None:
    """The ``mcp_servers`` argument as names, duplicates dropped; ``None`` when absent."""
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) > MAX_NAMES:
        raise SelectionRefused(
            f"mcp_servers must be a list of at most {MAX_NAMES} server names", INVALID_CODE
        )
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or len(item) > MAX_NAME_CHARS:
            raise SelectionRefused("each mcp_servers entry must be a server name", INVALID_CODE)
        if item not in names:
            names.append(item)
    return tuple(names)


#: Most left-out names a receipt spells out before it counts the rest.
RECEIPT_NAMES = 30


def shown_names(names: Iterable[str]) -> tuple[list[str], int]:
    """``(the names a model may be shown, how many more there are)``.

    A name is shown only exactly as it is: in the catalog's plain character set, at
    most :data:`MAX_NAME_CHARS` long, and not reading as an instruction. So every
    shown name is one ``mcp_servers`` takes back verbatim, and any other is counted,
    never shown altered.
    """
    from kiro_crew.mate_capability_catalog import is_plain_name
    from kiro_crew.security.helpers import contains_injection

    shown: list[str] = []
    hidden = 0
    for name in names:
        if is_plain_name(name) and len(name) <= MAX_NAME_CHARS and not contains_injection(name):
            shown.append(name)
        else:
            hidden += 1
    return shown, hidden


def lookup_names(key: str, names: list[str]) -> dict[str, Any]:
    """``mate_capability_catalog._lookup_names`` with the Runtime Fabric on: ``{key:
    [names]}`` capped, with ``key_more`` counting the rest, a name listed only as
    :func:`shown_names` allows and any other counted, never shown cut."""
    from kiro_crew.mate_capability_catalog import LOOKUP_NAMES

    shown, hidden = shown_names(names)
    out: dict[str, Any] = {key: shown[:LOOKUP_NAMES]}
    more = max(0, len(shown) - LOOKUP_NAMES) + hidden
    if more:
        out[f"{key}_more"] = more
    return out


def mcp_config_unread() -> bool:
    """Whether an MCP config file this gateway reads its servers from exists but cannot be
    used. Discovery skips such a file with a log line, so its servers read as absent.
    Blocking."""
    from kiro_crew.apps.mcp_inventory_sdk import _scope_server_maps

    try:
        _scope_server_maps()
    except Exception:  # noqa: BLE001 - any file it cannot use may hold a server
        return True
    return False


def left_out(valid: Iterable[str], chosen: tuple[str, ...]) -> tuple[list[str], int]:
    """:func:`shown_names` of the names *valid* holds that *chosen* leaves out, sorted."""
    return shown_names(sorted(n for n in set(valid) if n not in chosen))


def left_out_receipt(valid: Iterable[str], chosen: tuple[str, ...]) -> dict[str, Any]:
    """The reply keys naming what *chosen* leaves out of *valid*: ``mcp_servers_left_out``
    (the names that may be shown) and ``mcp_servers_left_out_more`` (the rest, counted)."""
    names, hidden = left_out(valid, chosen)
    out: dict[str, Any] = {"mcp_servers_left_out": names} if names else {}
    if hidden:
        out["mcp_servers_left_out_more"] = hidden
    return out


def left_out_words(resp: Mapping[str, Any], cap: int) -> tuple[str, int]:
    """``(text, more)``: the left-out names of a reply's keys spelled out to *cap* and
    the count of the rest in words, and that count; ``("", 0)`` for none."""
    raw = resp.get("mcp_servers_left_out")
    names = [str(n) for n in raw] if isinstance(raw, list) else []
    hidden = resp.get("mcp_servers_left_out_more")
    more = max(0, len(names) - cap) + (hidden if isinstance(hidden, int) and hidden > 0 else 0)
    shown = ", ".join(names[:cap])
    if not shown:
        return (f"{more} not shown here", more) if more else ("", 0)
    return (f"{shown} and {more} more", more) if more else (shown, 0)


#: How a conductor finds a server a list counted instead of naming.
LOOK_UP = "worker_capabilities with a query word finds one"


def receipt_line(resp: Mapping[str, Any]) -> str:
    """What a create reply's MCP keys say, as the dispatching tool's reply line."""
    note = resp.get("mcp_servers_note")
    if isinstance(note, str) and note:
        return f" MCP servers: {note}."
    words, more = left_out_words(resp, RECEIPT_NAMES)
    if not words:
        return ""
    look = f" ({LOOK_UP})" if more else ""
    return (
        f" MCP servers left out of this worker: {words}{look}; name any it needs in "
        f"mcp_servers."
    )


def step_receipt_line(resp: Mapping[str, Any], where: str) -> str:
    """The line a ``workflow_run`` or ``task_run`` reply carries about what its steps
    are not given, ``""`` for none. *where* says where a step names one."""
    words, _more = left_out_words(resp, RECEIPT_NAMES)
    if not words:
        return ""
    return f" MCP servers its steps are not given: {words}; name any a step calls in {where}."


def takes_default(caller_agent: str, template: str, crew: str | None) -> bool:
    """Whether a child with no list takes :data:`DEFAULT_SELECTION`: the one place
    that decides who gets the default.

    A Bot's own worker (*crew*), and any session's :data:`DEFAULT_TEMPLATES` child:
    a goal conductor's worker, a Bot conductor's worker on the
    template, and a worker any other agent opens. Every ``session_create`` caller is
    an agent's session, so no person's chat reaches this. *caller_agent* is kept for
    the callers that name it. None with the Runtime Fabric off: every server, as on main.
    """
    del caller_agent
    return runtime_fabric_on() and (bool(crew) or template in DEFAULT_TEMPLATES)


def default_note(backend: str) -> str:
    """The receipt line for a start that names nothing and *backend* does not narrow."""
    from kiro_crew.agent_sdk.backends import backend_to_stored

    return (
        f"every MCP server kept: on the {backend_to_stored(backend)} backend a start that "
        f"names no mcp_servers is not narrowed"
    )


def inherited_note(spec: Any, selection: tuple[str, ...], bare: bool) -> str:
    """The receipt line for a start that names nothing on a backend that does not narrow
    by default, when its starter is narrowed: the child keeps the starter's *selection*
    (and *bare*), so it names what :func:`offer` gives a child of *spec* then, cut as
    :func:`left_out_words` cuts a list. Crew's servers only: a harness's own config is
    not Crew's to list. True for every starter kind: nothing at this call can widen the
    list, and the record does not tell a dispatched worker from its fork. Blocking (the
    MCP scope read :func:`offer` makes); a spec it cannot read says so, never raises."""
    known = isinstance(spec, dict)
    try:
        listed = offer(spec, selection, bare, keep=True) if known else []
    except Exception:  # noqa: BLE001 - a receipt never fails a start
        known, listed = False, []
    names, hidden = shown_names(listed)
    resp = {"mcp_servers_left_out": names, "mcp_servers_left_out_more": hidden}
    words = left_out_words(resp, RECEIPT_NAMES)[0]
    carried = f"only {words}" if words else "none" if known else "only what it keeps"
    return (
        f"it keeps this session's narrowing, so of Crew's MCP servers it carries "
        f"{carried}; mcp_servers only narrows that list, so a server outside it cannot "
        f"be given to it"
    )


def check_backend(backend: str) -> None:
    """Refuse a selection on *backend* (a runtime id) unless it is in the positive set."""
    from kiro_crew.agent_sdk.backends import backend_to_stored, selectable_backends

    if backend in SELECTION_BACKENDS:
        return
    able = sorted(backend_to_stored(b) for b in SELECTION_BACKENDS & selectable_backends())
    raise SelectionRefused(
        f"mcp_servers cannot be honoured on the {backend_to_stored(backend)} backend: it "
        f"reads the worker's servers from disk, so the worker would get every server. "
        f"Dispatch it on one that can ({', '.join(able) or 'none selectable here'}), "
        f"or leave mcp_servers out",
        UNSUPPORTED_CODE,
    )


def offer(
    spec: Any,
    starter: tuple[str, ...] | None = None,
    starter_bare: bool = False,
    *,
    bare: bool = False,
    keep: bool = False,
) -> list[str]:
    """The servers a child running *spec* can be given by a starter whose own
    selection is *starter* (:func:`starter_scope`): the one list ``mcp_servers`` and a
    grant are checked against, and the one every list a model is shown is cut from
    (``[WORKER MCP]``, the not-given block, a receipt's ``mcp_servers_left_out``,
    ``worker_capabilities``).

    *spec* narrowed by *starter*, so a child never gets more than its starter; its
    callable servers, less any an MCP config scope switches off and, unless *keep*,
    the ones a child of *bare* kind always keeps. Raw names, sorted: cut them for
    display with :func:`shown_names`, never by rewriting a name.
    """
    from kiro_crew.mate_capability_catalog import callable_servers
    from kiro_crew.mcp_cleanup import mcp_scope_muted_aliases
    from kiro_crew.mcp_utils import mcp_server_alias

    ceiling = narrowed_spec(spec, starter, starter_bare)
    if not isinstance(ceiling, dict):
        return []
    muted = mcp_scope_muted_aliases()
    kept = frozenset() if keep else always_kept(_agent_of(spec), bare)
    return [
        n for n in callable_servers(ceiling) if n not in kept and mcp_server_alias(n) not in muted
    ]


def validate(
    names: tuple[str, ...], valid: Iterable[str], agent: str = "", bare: bool = False
) -> tuple[str, ...]:
    """*names* checked against *valid*; a name *agent* always keeps passes and is dropped."""
    allowed = set(valid)
    kept = always_kept(agent, bare)
    unknown = [n for n in names if n not in allowed and n not in kept]
    if unknown:
        listed = ", ".join(sorted(allowed)) or "none: it has only the servers every worker keeps"
        raise SelectionRefused(
            f"this worker has no MCP server named {', '.join(unknown)} (or it is switched "
            f"off). mcp_servers only narrows; the names it takes: {listed}",
            UNKNOWN_CODE,
        )
    return tuple(sorted(n for n in names if n not in kept))


def selection_of(execution: Any) -> tuple[str, ...] | None:
    """The servers an execution record keeps: its selection plus any grant since,
    ``None`` for no selection (every server), and with the Runtime Fabric off, where the
    MCP fields are carried as found and ignored."""
    value = getattr(execution, "mcp_selection", None)
    if not isinstance(value, tuple) or not runtime_fabric_on():
        return None
    granted = getattr(execution, "mcp_granted", ())
    if not isinstance(granted, tuple) or not granted:
        return value
    return tuple(sorted({*value, *granted}))


def bare_of(execution: Any) -> bool:
    """Whether an execution record keeps nothing beyond its selection (a step's)."""
    return getattr(execution, "mcp_bare", False) is True and runtime_fabric_on()


def session_scope(session_key: str) -> tuple[tuple[str, ...] | None, bool]:
    """``(selection, bare)`` on *session_key*'s execution record; ``(None, False)``
    for none, a missing record included. Blocking.

    A record that cannot be read is no selection for a session not known to carry one,
    and raises :class:`SelectionUnreadable` for one that may (:func:`_read_record`,
    logged): its selection is unknown, and no selection would be every server. With
    the Runtime Fabric off nothing is read: the answer is ``(None, False)``.
    """
    if not session_key or not runtime_fabric_on():
        return None, False
    execution = _read_record(session_key)
    selection = selection_of(execution)
    if selection != getattr(execution, "mcp_selection", None):
        if not _grant_stands(session_key, execution.mcp_granted_for):
            selection = execution.mcp_selection
    from kiro_crew import crewmate_harness_notice, members
    from kiro_crew.messaging.link import canonical_key as ck

    # Kept while this start mounted it (a live switch-off waits for the reload) or the switch is on.
    live = getattr(crewmate_harness_notice.bound_state(), "sessions", None)
    born = live is not None and members.is_thread_born_crewmate_worker(session_key)
    provider = live.get_provider(ck(session_key)) if live is not None and born else None
    mounted = getattr(provider, "member_dispatch_mounted", None) is True
    if selection is not None and (mounted or members.conducting_worker_session(session_key)):
        selection = tuple(sorted({*selection, *CONDUCTOR_KEPT_SERVERS}))
    return selection, selection is not None and bare_of(execution)


def _grant_stands(session_key: str, granted_for: str = "") -> bool:
    """Whether the grant on *session_key*'s record still gives its servers. Blocking.

    A sub-agent's (``spawn_continue``) lasts for its conversation. A worker's is for the
    item it is bound to and ends with it, also when the names could not be taken off the
    record then: an item that is closed, gone or cannot be read gives nothing, and nor
    does a grant recorded for another item (*granted_for*; ``""`` on an older record).
    """
    if session_key.startswith("subagent:"):
        return True
    from kiro_crew import crewmate_harness_notice
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.handlers.fabric_work_ledger_grant import holds_open_item

    slots = getattr(crewmate_harness_notice.bound_state(), "_slots", None)
    # A chat linked after its bind runs on another key than the one its item names.
    named = [s.key for s in list((slots or {}).values()) if slot_history_key(s) == session_key]
    return any(holds_open_item(key, granted_for) for key in named or [session_key])


def _read_record(session_key: str) -> Any:
    """*session_key*'s execution record, ``None`` when it has none. Blocking.

    A record read carrying a selection is remembered (:func:`may_carry_selection`). A
    record that cannot be read is ``None`` too (no selection) for a session not known
    to carry one, since only automation gives a session a selection
    (``automated_mcp_scope``), and raises :class:`SelectionUnreadable` for one that may.
    Both are logged.
    """
    from kiro_crew.execution_context import read_session_execution

    try:
        execution = read_session_execution(session_key)
    except Exception as exc:  # noqa: BLE001 - any failed read leaves the selection unknown
        if not may_carry_selection(session_key):
            logger.warning(
                "execution record of %s unreadable; it is not known to carry an MCP "
                "selection, so it has none",
                session_key,
            )
            return None
        logger.warning("execution record of %s unreadable for its MCP selection", session_key)
        raise SelectionUnreadable(session_key) from exc
    _note_selected(session_key, execution)
    return execution


#: The session keys whose execution record this process read carrying a selection
#: (``mcp_selection`` or ``mcp_bare``), oldest first; :data:`_MAX_SEEN_SELECTED` at most.
_SEEN_SELECTED: OrderedDict[str, None] = OrderedDict()
_MAX_SEEN_SELECTED = 4096
_SEEN_LOCK = threading.Lock()


def _note_selected(session_key: str, execution: Any) -> None:
    """Remember *session_key* when *execution* carries a selection."""
    if getattr(execution, "mcp_selection", None) is None and not bare_of(execution):
        return
    with _SEEN_LOCK:
        _SEEN_SELECTED[session_key] = None
        _SEEN_SELECTED.move_to_end(session_key)
        while len(_SEEN_SELECTED) > _MAX_SEEN_SELECTED:
            _SEEN_SELECTED.popitem(last=False)


def may_carry_selection(session_key: str) -> bool:
    """Whether *session_key* may carry an MCP selection, told without its record: a
    sub-agent run, a workflow or task-runner step (only automation starts those), or a
    session whose record this process read carrying one (a worker another session
    opened, a fork of one, a run of a job a narrowed session made). Only automation
    gives a session a selection, so a person's own chat never does. Memory only, so it
    answers where the record cannot be read.

    shortcut: a session whose record has not been read in this process (none of the
    start paths or turns has run yet), or was read so long ago that newer ones pushed
    it out, is not known to carry one; a dashboard turn's admission fails on a record
    it cannot read.
    """
    if session_key.startswith(("subagent:", "taskrunner:", *WORKFLOW_SESSION_PREFIXES)):
        return True
    with _SEEN_LOCK:
        return session_key in _SEEN_SELECTED


def guard_scope(session_key: str) -> tuple[tuple[str, ...] | None, bool]:
    """:func:`session_scope` for the unresolved-ref guard, read where the array is composed.

    ``(None, False)`` with the Runtime Fabric off, and no read at all then. Claude's strict
    flag is read off it too, so a selection that cannot be read raises
    :class:`SelectionUnreadable`, as the projection beside it does. On any other error it is
    ``(None, False)``: the guard judges the disk spec, and one line is logged. Blocking.
    """
    try:
        return session_scope(session_key) if runtime_fabric_on() else (None, False)
    except SelectionUnreadable:
        raise
    except Exception:  # noqa: BLE001 - a diagnostic's input never fails a compose
        logger.warning("ref guard: the MCP selection of %r is unreadable", session_key)
        return None, False


def starter_scope(session_key: str) -> tuple[tuple[str, ...] | None, bool]:
    """``(selection, bare)`` a child *session_key* opens inherits: its record's
    selection without its grants, since a grant never reaches a child
    (``fabric_worker_mcp_servers.mcp_selection_for_child``). ``(None, False)`` for none,
    a missing record included, and with the Runtime Fabric off, where nothing is read.
    A record that cannot be read is no selection, or raises :class:`SelectionUnreadable`
    for a session that may carry one, as :func:`session_scope`. Blocking."""
    if not session_key or not runtime_fabric_on():
        return None, False
    execution = _read_record(session_key)
    value = getattr(execution, "mcp_selection", None)
    if not isinstance(value, tuple) or not runtime_fabric_on():
        return None, False
    return value, bare_of(execution)


#: Every key a workflow run mints for a session: a cold step (``workflows/agent_exec``),
#: a warm-pool worker and an unpooled step (``workflows/agent_pool``), a named session
#: (``WorkflowScope.worker_key``) and the author turn (``workflows/service``).
WORKFLOW_SESSION_PREFIXES = ("wf:", "wf-pool:", "wf-unpooled:", "wf-worker:", "wf-author:")


def starter_ceiling(session_key: str) -> tuple[tuple[str, ...] | None, bool] | None:
    """``(selection, bare)`` of the session that can give *session_key* a server, the
    scope a grant or a re-run is fenced by; ``None`` when no starter is recorded, so a
    caller lists what it would list without one. A starter that is recorded but cannot
    be read raises :class:`SelectionUnreadable`, so a caller lists nothing. Blocking.

    * a sub-agent run (``subagent:<id>``): its recorded parent (``parent_session`` in
      its ``state.json``), the one session ``spawn_continue`` lets add servers;
    * a workflow session (``wf:``, ``wf-pool:``, ``wf-unpooled:``, ``wf-worker:``,
      ``wf-author:<run>:...``): its run's caller record
      (``workflow_memory.read_binding``), the one each step is fenced by;
    * a task-runner session (``taskrunner:``): ``None``. The run persists the record
      after ``automated_mcp_scope.step_execution``, the step's own, not the caller's
      it was fenced by; as a ceiling it would offer only what the step holds. Known
      limit: a run started by a narrowed session lists servers that session cannot
      name, and a re-run naming one is refused with the reason;
    * any other session: the session that created it (``created_by`` in its session
      metadata, a slot key). After a handoff or an adopt the item's conductor is
      another session and this still names the creator: a known limit.
    """
    try:
        if session_key.startswith("subagent:"):
            from kiro_crew.subagent_persistence import read_state

            parent = (read_state(session_key.split(":", 1)[1]) or {}).get("parent_session")
            return starter_scope(parent) if isinstance(parent, str) and parent else None
        if session_key.startswith(WORKFLOW_SESSION_PREFIXES):
            from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY, execution_from_record
            from kiro_crew.workflow_memory import read_binding

            binding = read_binding(session_key.split(":", 2)[1])
            record = (
                execution_from_record({EXECUTION_CONTEXT_KEY: binding["execution_context"]})
                if binding
                else None
            )
            if record is None:
                return None
            value = getattr(record, "mcp_selection", None)
            on = isinstance(value, tuple) and runtime_fabric_on()
            return (value if on else None), bare_of(record)
        if session_key.startswith("taskrunner:"):
            return None
        from kiro_crew.history import ConversationLog

        meta, readable = ConversationLog().get_metadata_status(session_key)
        if not readable:
            raise SelectionUnreadable(session_key)
        creator = meta.get("created_by") if isinstance(meta, dict) else None
        if not isinstance(creator, str) or not creator:
            return None
        key = creator if ":" in creator else f"dashboard:{creator}"
        return starter_scope(key)
    except SelectionUnreadable:
        raise
    except Exception as exc:  # noqa: BLE001 - a starter read that fails is unknown, not none
        logger.debug("the starter of %s could not be read", session_key, exc_info=True)
        raise SelectionUnreadable(session_key) from exc


#: The claim prices :func:`record_price` reads; ``""`` is one slot.
PRICE_LEAN = "lean"
PRICE_OWN_ENGINE = "own_engine"
#: A KAS record that keeps every server of its spec (no selection): one launcher each.
PRICE_EVERY_SERVER = "every_server"


def lean_price(servers: int) -> str:
    """The price of a lean worker's record that keeps *servers* servers: what each adds is
    ``agent_budget_price.lean_weight``'s to say."""
    return f"{PRICE_LEAN}+{servers}" if servers else PRICE_LEAN


def record_price(session_key: str, backend_override: str | None = None) -> str:
    """The agent-budget price *session_key*'s record reads: :data:`PRICE_LEAN`, with what
    each server the worker was given adds (:func:`lean_price`),
    :data:`PRICE_OWN_ENGINE` for a KAS session the placement keeps on an engine of its
    own (a refusal in ``limits_off.OWN_ENGINE_REFUSALS``), :data:`PRICE_EVERY_SERVER`
    for a KAS record that keeps every server (no selection), else ``""``. The harness
    is the one the session runs on (:func:`runs_on`).

    The half of the lean price a claim carries for its whole wait: the record is a
    worker's (:data:`LEAN_TEMPLATES`, persistent memory, which may share an
    engine), as any session's worker child that names no server records it
    (:func:`takes_default`), whose selection names its servers, granted ones included, or
    none (:func:`selection_of`,
    the function the KAS start mounts from through :func:`session_scope`), and it
    starts on KAS (*backend_override*, else ``agent.acp_backend``). Whether the engine
    shares chats NOW is the other half, read by the budget each time it weighs the
    claim (:func:`engine_shares_now`), and only a claim bound to a work item asks this
    at all (``turn_class.classify_claim``). Anything unreadable is not lean. Blocking: a
    persistent session's record is its durable metadata line (one small read).
    """
    from kiro_crew import limits_off
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.config import live
    from kiro_crew.execution_context import read_session_execution

    if not session_key:
        return ""
    try:
        execution = read_session_execution(session_key)
    except Exception:  # noqa: BLE001 - an unreadable record is not lean
        return ""
    if execution is None:
        return ""
    try:
        cfg = live.snapshot()
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        backend = backend_override if backend_override is not None else runs_on(cfg, session_key)
        refusal = _placement_refuses(session_key, execution, cfg, backend)
        if refusal:  # an engine of its own, priced so on KAS
            own = backend == ACP_BACKEND_KAS and refusal in limits_off.OWN_ENGINE_REFUSALS
            return PRICE_OWN_ENGINE if own else ""
        # Not lean: no price of its own. Whether its pin's engine shares is asked when the
        # claim is granted (``turn_class.engine_price``), in one place.
        if backend == ACP_BACKEND_KAS and selection_of(execution) is None:
            return PRICE_EVERY_SERVER
        given = selection_of(execution)
        if execution.template_id not in LEAN_TEMPLATES or given is None:
            return ""
        lean = backend == ACP_BACKEND_KAS and crew_servers_shared(cfg, backend)
        return lean_price(len(given)) if lean else ""
    except Exception:  # noqa: BLE001 - an unreadable config is not lean
        return ""


def crew_servers_shared(cfg: Any, backend: str) -> bool:
    """Whether Kiro Crew's servers serve *backend* from the gateway, not a confined engine."""
    from kiro_crew.agent_sdk.tool_gate import harness_sandbox_mode
    from kiro_crew.mcp_gateway.crew_placement import crew_spec_side
    from kiro_crew.mcp_gateway.session_confinement import uses_shared_backends

    tier = harness_sandbox_mode(backend, cfg.agent.sandbox, cfg.agent.harness_sandbox)
    return not crew_spec_side(cfg.mcp_gateway, not uses_shared_backends(backend, tier))


def subagent_can_be_lean(host: Any, info: Any) -> bool:
    """Whether a sub-agent's claim may weigh lean: *host* (its parent's runtime) is KAS, it is
    planned onto it (``_admitted_shared``), keeps no server (:func:`selection_of` ``()``), and
    Kiro Crew's servers are the gateway's. Unknown or unreadable weighs a slot. Blocking."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.config import live

    try:
        return bool(
            (cfg := live.snapshot()) is not None
            and getattr(host, "acp_backend", None) == ACP_BACKEND_KAS
            and getattr(info, "_admitted_shared", None) is True
            and selection_of(info.execution_context) == ()
            and crew_servers_shared(cfg, ACP_BACKEND_KAS)
        )
    except Exception:  # noqa: BLE001 - an unreadable answer weighs a whole slot
        return False


def runs_on(cfg: Any, session_key: str) -> str:
    """The harness a claim with no override runs on: its Bot's own run's, else the gateway's."""
    from kiro_crew import crewmate_harness, mate_worker

    crew = crewmate_harness.crewmate_for_session(cfg, session_key)
    return mate_worker.crewmate_worker_backend(cfg, crew) if crew else cfg.agent.acp_backend


def arriving_as(key: str, picked: object = None) -> "contextlib.AbstractContextManager[None]":
    """``limits_off.arriving`` for a session that runs on *picked* (a slot's stored
    ``backend``; Kiro CLI's stored spelling is no sharing backend either), else where
    *key*'s Bot or the gateway runs it (:func:`runs_on`). Unknown keeps main's limits."""
    from kiro_crew.config import live
    from kiro_crew.limits_off import arriving

    try:
        backend = picked if picked and isinstance(picked, str) else runs_on(live.adopted(), key)
    except Exception:  # noqa: BLE001 - an unknown backend keeps main's limits
        backend = None
    return arriving(backend)


def arriving_as_child_of(
    source_key: str, picked: object = None
) -> "contextlib.AbstractContextManager[None]":
    """``limits_off.arriving`` for a session made from *source_key*'s record (a fork): the
    child starts on the source's *picked* harness when it has one (``chat_fork``), else a
    Bot's own worker's child is that Bot's worker too and runs on its pin
    (:func:`arriving_as`); any other child runs on the gateway's, which no arrival judges.
    Memory only: the worker registry."""
    from kiro_crew.members import crewmate_worker_member_id

    if picked and isinstance(picked, str):
        return arriving_as(source_key, picked)
    worker = crewmate_worker_member_id(source_key)
    return arriving_as(source_key) if worker else contextlib.nullcontext()


def slots_counted_by_main(slots: dict[str, Any], setting: str = "") -> dict[str, Any]:
    """The slots one of main's slot caps counts: *slots* itself, main's line, unless the
    gateway lifts that cap and the reading arrival does not (a claude or codex create or
    fork on a KAS gateway); then only the sessions main-capped themselves. The live cap
    by default; with *setting* (``session.max_per_creator``) the per-creator cap, gated
    on its own lift, an owner's number included (``limits_off.lifted_unless_set``)."""
    from kiro_crew import limits_off

    name = limits_off.SESSIONS_PER_CREATOR if setting else limits_off.LIVE_SLOTS
    here = limits_off.lifted_unless_set(name, setting) if setting else limits_off.lifted(name)
    if here or not limits_off.gateway_lifted(name, setting):
        return slots
    return {key: slot for key, slot in slots.items() if counts_against_main(key, name)}


def counts_against_main(key: str, name: str) -> bool:
    """Whether session *key* is main-capped itself under the limit *name*, by the arrival
    test every limit uses, judged where the create runs it: its own pick, else its Bot's
    or the gateway's (:func:`runs_on`). A lookup that raises counts the session."""
    from kiro_crew import limits_off, members
    from kiro_crew.config import live

    try:
        picked = members.session_backend_pick(key)
        backend = picked if picked is not None else runs_on(live.adopted(), key)
        with limits_off.arriving(backend):
            return not limits_off.lifted(name)
    except Exception:  # noqa: BLE001 - an unreadable session counts against the cap
        return True


def _placement_refuses(session_key: str, execution: Any, cfg: Any, backend: str) -> str:
    """Why the placement keeps *session_key* on an engine of its own, ``""`` when it may
    share: ``chat_sharing_ineligible_reason`` asked with this record's own inputs.
    Readiness is :func:`engine_shares_now`'s half. Blocking (reads the session's
    environment choice)."""
    from kiro_crew.agent_sdk.chat_runtime_sharing import chat_runtime_sharing_enabled
    from kiro_crew.agent_sdk.chat_runtime_sharing_fabric import (
        chat_runtime_sharing_harness_enabled,
        chat_sharing_ineligible_reason,
    )
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices
    from kiro_crew.session_environment import choices_path, session_environments_enabled

    remote = session_environments_enabled() and (
        SessionEnvironmentChoices(choices_path()).get(session_key) is not None
    )
    member = execution.member_id is not None
    return chat_sharing_ineligible_reason(
        session_key=session_key,
        memory_mode=execution.memory_mode,
        sharing_enabled=chat_runtime_sharing_enabled(cfg),
        backend=backend,
        member_context=member,
        remote_workspace=remote,
        kas_engine_ready=True,
        # Read from this same record, as the placement's ``member_scope_of`` reads
        # it, so a Bot's scope is known here as it is there; a record that cannot
        # be read never reaches this check.
        member_scope_known=member,
        harness_enabled=chat_runtime_sharing_harness_enabled(cfg, backend),
    )


def engine_shares_now() -> bool:
    """Whether a lean claim's engine shares chats now: chat sharing on for KAS in the
    live config snapshot, and the last KAS start found an engine that shares chats
    (``chat_runtime_sharing_fabric.last_kas_ready``, for the default pin; ``own_scope`` asks a
    Bot's pin), and Shared Crew's hard mode off. Memory only, never blocks: the agent budget reads it on the loop each time it
    weighs a lean claim. No snapshot, or no KAS start yet in this process, is False.
    """
    from kiro_crew import fabric_session_verdict
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.chat_runtime_sharing import chat_runtime_sharing_enabled
    from kiro_crew.agent_sdk.chat_runtime_sharing_fabric import (
        KAS_PER_SESSION_FIELDS,
        chat_runtime_sharing_harness_enabled,
        last_kas_ready,
    )
    from kiro_crew.config import live

    # shortcut: an engine keyed by work folder (macOS, Windows) may still share within one
    # folder; it is priced whole until the claim knows its folder's engine.
    if last_kas_ready("") is not True or "work_dir" not in KAS_PER_SESSION_FIELDS:
        return False
    cfg = live.snapshot()
    if cfg is None:
        return False
    try:
        return bool(
            not fabric_session_verdict.hard_limits_in_memory()
            and chat_runtime_sharing_enabled(cfg)
            and chat_runtime_sharing_harness_enabled(cfg, ACP_BACKEND_KAS)
        )
    except Exception:  # noqa: BLE001 - an unreadable config is not lean
        return False


def session_template(session_key: str) -> str:
    """The agent *session_key*'s record runs, ``""`` when it cannot be read. Blocking."""
    from kiro_crew.execution_context import read_session_execution

    try:
        execution = read_session_execution(session_key) if session_key else None
    except Exception:  # noqa: BLE001 - an unreadable record keeps the base set
        return ""
    return str(getattr(execution, "template_id", "") or "")


@functools.lru_cache(maxsize=64)
def _declared(agent: str, folder: str, _mtime_ns: int) -> frozenset[str] | None:
    """The servers a derived agent's spec declares and Crew's own, folded; ``None`` for
    any other agent, or a spec with no ``mcpServers`` object. Blocking.

    Only for a derived agent (``kirocrew-worker``, ``kirocrew-heartbeat``) is the spec
    the row can read the spec the session was narrowed from: every backend reads it
    from ``<folder>/<agent>.json`` (``require_fresh_derived_spec`` reads the same file),
    a checkout that declares the name is refused, and Crew owns the template, so no
    addition is merged at spawn. Any other session may run from a Bot's kit, a
    checkout's spec or merged additions the row cannot see, so it keeps every server.
    Read once per version of *folder*: Crew writes a derived spec into it with
    ``os.replace``, which moves the folder's mtime.
    shortcut: a hand edit in place is seen once the folder changes; key on the file's
    own stat too if that is ever reported.
    """
    from kiro_crew.agent import _DERIVED_AGENTS, _read_spec_capped

    if agent not in _DERIVED_AGENTS:
        return None
    servers = (_read_spec_capped(Path(folder) / f"{agent}.json") or {}).get("mcpServers")
    if not isinstance(servers, dict):
        return None
    return frozenset(map(_fold, (*KIROCREW_BIN_MCP_SERVERS, *servers)))


def _fold(name: str) -> str:
    from kiro_crew.mcp_utils import mcp_server_alias

    return re.sub(r"[^a-z0-9]", "_", mcp_server_alias(name).lower())


def _withheld(
    declared: Iterable[str], selection: tuple[str, ...], agent: str = "", bare: bool = False
) -> frozenset[str]:
    from kiro_crew.mcp_utils import mcp_server_alias

    kept = {mcp_server_alias(n) for n in (*selection, *always_kept(agent, bare))}
    return frozenset(n for n in declared if mcp_server_alias(n) not in kept)


def narrowed_spec(spec: Any, selection: tuple[str, ...] | None, bare: bool = False) -> Any:
    """*spec* with every server *selection* does not keep switched off and unreferenced.

    *spec* itself when there is no selection or no spec, so a session with no
    selection reads exactly the object it read before.
    """
    from kiro_crew.agent import _drop_servers

    if selection is None or not isinstance(spec, dict):
        return spec
    servers = spec.get("mcpServers")
    declared = servers if isinstance(servers, dict) else {}
    withheld = _withheld(declared, selection, _agent_of(spec), bare)
    if not withheld:
        return spec
    out = {**spec, "mcpServers": dict(declared)}
    for key in ("tools", "allowedTools"):
        if isinstance(spec.get(key), list):
            out[key] = list(spec[key])
    _drop_servers(out, withheld)
    out["mcpServers"].update(
        {n: {**declared[n], "disabled": True} for n in withheld if isinstance(declared[n], dict)}
    )
    return out


def without_withheld_elements(
    elements: list[dict[str, Any]], agent: str | None, session_key: str
) -> list[dict[str, Any]]:
    """A session's pooled stubs less each server its selection does not keep. Blocking.

    A list no selection narrows is returned as is, and so is one whose selection cannot
    be read: the projection that follows refuses that start.
    """
    try:
        selection, bare = session_scope(session_key)
    except SelectionUnreadable:
        return elements
    if selection is None:
        return elements
    withheld = _withheld((str(e.get("name") or "") for e in elements), selection, agent or "", bare)
    return [e for e in elements if e.get("name") not in withheld]


def without_selection_withheld(
    withheld: Iterable[tuple[Any, Any]], scope: tuple[tuple[str, ...] | None, bool], agent: str
) -> tuple[tuple[Any, Any], ...]:
    """*withheld* less each server *scope*'s selection did not keep: "not given" reports it."""
    selection, bare = scope
    if selection is None:
        return tuple(withheld)
    return tuple(w for w in withheld if not _withheld((str(w[0]),), selection, agent, bare))


def narrowed_for_session(spec: Any, session_key: str) -> Any:
    """:func:`narrowed_spec` for the selection on *session_key*'s record. Raises
    :class:`SelectionUnreadable` when the record of a session that may carry a selection
    cannot be read, so no spec is projected for the session. Blocking."""
    return narrowed_spec(spec, *session_scope(session_key))


def narrowed_batch_with(
    custom_agents: list[dict[str, Any]],
    selection: tuple[str, ...] | None,
    bare: bool,
    spec: Any,
) -> list[dict[str, Any]]:
    """KAS's agent batch with no agent in it given a withheld server, for a
    ``(selection, bare)`` already read (:func:`session_scope`; ``None``: none).

    The session's own agent is narrowed before projection (:func:`narrowed_spec`,
    *spec* is that narrowed spec); the engine sub-agent targets carry their own
    specs, so each entry here loses the withheld servers it declares and their ``@``
    refs, and gets ``@server`` in ``excludedTools`` for every withheld name (its own
    and *spec*'s), so a copy of the server that reaches it another way (a stub, an
    ``mcp.json`` server) gives it no tool either.
    """
    if selection is None or not custom_agents:
        return custom_agents
    from kiro_crew.agent import _drop_servers

    own = spec.get("mcpServers") if isinstance(spec, dict) else None
    session_withheld = _withheld(
        own if isinstance(own, dict) else (), selection, _agent_of(spec), bare
    )
    out: list[dict[str, Any]] = []
    for entry in custom_agents:
        if not isinstance(entry, dict):
            out.append(entry)
            continue
        servers = entry.get("mcpServers")
        declared = servers if isinstance(servers, dict) else {}
        raw_id = entry.get("id")
        entry_agent = raw_id if isinstance(raw_id, str) else ""
        withheld = _withheld(declared, selection, entry_agent, bare)
        copied = {**entry}
        if withheld:
            copied["mcpServers"] = dict(declared)
            for key in ("tools", "allowedTools"):
                if isinstance(entry.get(key), list):
                    copied[key] = list(entry[key])
            _drop_servers(copied, withheld)
        excluded = copied.get("excludedTools")
        kept = excluded if isinstance(excluded, list) else []
        refs = [f"@{n}" for n in sorted(withheld | session_withheld)]
        if refs:
            copied["excludedTools"] = list(dict.fromkeys([*kept, *refs]))
        out.append(copied)
    return out


def _serves_remote_workspace(session_key: str, server: str) -> bool:
    """Whether *server* is how *session_key* reaches the remote workspace it runs in now.

    The start adds these to the session after its selection is applied and takes the local
    file and shell tools away (``runtime_remote_workspace._remote_session_servers``), so no
    starter can name them and without them the session can do nothing.
    """
    from kiro_crew.session_environment import (
        CONNECTED_MCP_SERVER_PREFIX,
        WORKSPACE_SERVER_NAME,
        remote_workspace_for,
    )

    if server != WORKSPACE_SERVER_NAME and not server.startswith(CONNECTED_MCP_SERVER_PREFIX):
        return False
    return remote_workspace_for(session_key) is not None


def gate_refusal(session_key: str, server: str) -> str | None:
    """Why the gate refuses a call to *server* on *session_key*, or ``None``. Blocking.

    Only a call naming a server the session's selection withholds is refused; while
    the record reads, Kiro Crew's own servers never are. A session not known to carry a
    selection (:func:`may_carry_selection`), a person's own chat among them, has none
    when its record cannot be read, so nothing is refused; one that may carry one then
    has an unknown selection, so every call naming a server is refused, Kiro Crew's own
    included. A remote session's own workspace servers are never refused here
    (:func:`_serves_remote_workspace`).
    """
    if not server or _serves_remote_workspace(session_key, server):
        return None
    try:
        selection, bare = session_scope(session_key)
    except SelectionUnreadable as exc:
        return f"{exc.code}: {server} was refused: {exc}"
    if selection is None:
        return None
    agent = session_template(session_key)
    # Folded on both sides, so a harness that respells a name (codex turns whitespace
    # into ``_``; a ``mcp__<server>__<tool>`` title) never reads a kept server as
    # withheld. A withheld name that folds onto a kept one is left to the projection,
    # which never mounted it.
    if _fold(server) in {_fold(n) for n in (*selection, *always_kept(agent, bare))}:
        return None
    # A server the derived spec this session was narrowed from does not declare is the
    # harness's own (Claude's .mcp.json, a codex config.toml): Crew never offered it to
    # narrow, so the later tiers decide, as on main. Crew's own servers are always
    # Crew's; every other agent's session judges every server as before.
    # shortcut: a folder removed between the two calls raises, which the gate refuses.
    folder = paths.kiro_agents_dir()
    known = _declared(agent, str(folder), folder.stat().st_mtime_ns) if folder.is_dir() else None
    if known is not None and _fold(server) not in known:
        return None
    who, starter, how = starter_words(session_key, bare)
    return (
        f"{NOT_GIVEN_CODE}: {server} was not given to this {who} (its {starter} "
        f"named only: {', '.join(selection) or 'none'}). {how}."
    )


async def run_refusal(execution: Any, backend: str | None) -> str | None:
    """Why a sub-agent run of a narrowed session cannot start on its backend, else ``None``.

    *backend* is the run's own pick (``None`` for none). A run with no selection is
    answered at once; a narrowed one reads the config off the loop.
    """
    if selection_of(execution) is None:
        return None
    return await asyncio.to_thread(_run_backend_refusal, execution, backend)


def _run_backend_refusal(execution: Any, backend: str | None) -> str | None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mate_worker import subagent_start_backend

    try:
        check_backend(subagent_start_backend(KiroCrewConfig.load(), execution, backend))
    except SelectionRefused as exc:
        return f"{exc.code}: {exc}"
    return None
