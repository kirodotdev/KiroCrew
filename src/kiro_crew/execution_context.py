"""Immutable memory routing owned by each durable execution record.

These values route built-in operations. They are not a same-host confidentiality
boundary and do not grant transport, app, owner or governance permissions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections import OrderedDict
from dataclasses import asdict, dataclass, fields, replace
from threading import RLock
from typing import Any, Literal, Mapping, overload

from kiro_crew.constants import MAX_SHORT_STRING
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.history_metadata_line import (
    METADATA_LINE_CORRUPT,
    METADATA_LINE_READABLE,
    METADATA_LINE_TRANSIENT,
)

EXECUTION_CONTEXT_KEY = "execution_context"
MEMORY_MODES = ("persistent", "incognito", "temporary")
# Restricted sessions own their record in memory for their lifetime.
_LIVE_EXECUTIONS: dict[tuple[str, str], ExecutionContext] = {}
# What THIS process committed as a session's identity, for the one question the
# durable record cannot answer with authority: "which store does that OTHER
# session belong to?" The record is metadata on the session's own transcript, so
# the session being asked about is the party that writes it.
#
# Deliberately NOT consulted by `read_session_execution`. Several modules publish
# an execution record by its literal key without going through
# `bind_session_execution` (agent selection, the task runner, workflows,
# subagents, MCP control), so a map that shadowed that reader would serve a stale
# identity for the rest of the session after any of them wrote. Keeping this map
# off that path means it can only ever be consulted by a caller that has decided
# it wants THIS process's word rather than the record's.
#
# Insertion-ordered and BOUNDED, because the population is not the set of live
# sessions: every persistent `bind_session_execution` vouches, and several of its
# callers mint a fresh key per request rather than per session -- a webhook with
# no `sessionKey` gets `hook:default:<unix seconds>-<random hex>`, and a task runner refine run
# gets one per run. Those keys are released by their own turn's teardown where one
# exists, so the cap is the backstop for uptime, not the primary release: an entry
# whose producer has no teardown would otherwise live until the process restarts.
_VOUCHED_EXECUTIONS: "OrderedDict[tuple[str, str], ExecutionContext]" = OrderedDict()
# TWO named bounds, one per dimension this map adds: the COUNT of entries, and the
# length of each retained STRING (`MAX_SHORT_STRING`, the repository's own bound for
# names and ids, rather than a literal of this module's). A count cap alone does not
# bound memory, because 4096 rows of an unbounded field is unbounded.
#
# The retained KEY string needs no bound here and deliberately has none: `_vouch` runs
# strictly after the durable write that commits the identity, and that write names a
# file after the session key -- a key the filesystem cannot name raises before the
# vouch is reached (measured: OSError 36 out of `history.py`), so the map cannot hold a
# key longer than the record it corroborates. A second literal for it would be two
# bounds on one population.
#
# `_LIVE_EXECUTIONS` above is deliberately NOT bounded by these. It is main's map,
# written only on the restricted branch and released by that session's own close,
# and evicting a restricted session's carrier would drop the authority that path
# reads instead of merely withdrawing this process's word.
_MAX_VOUCHED_EXECUTIONS = 4096
_vouched_overflow_reported = False
_vouched_overflow_count = 0
_EXECUTION_LOCK = RLock()


def _oversized_retained_field(execution: ExecutionContext) -> str | None:
    """Name the first retained string over the bound, or None when all fit.

    Only the free-form fields are checked. ``selection_kind`` and ``memory_mode``
    are already bounded by ``__post_init__``, which admits them from a closed set,
    and ``store`` carries no string of its own that this map retains beyond
    ``member_id``, which ``__post_init__`` requires it to equal.

    ``MAX_SHORT_STRING`` rather than a literal of this module's own: it is the
    repository's bound for names, ids and categories, which is what every field
    here is, and one constant for the population is what keeps two stores from
    bounding the same ids differently.
    """
    for name in ("member_id", "template_id", "app", "selection_name", "selection_revision"):
        value = getattr(execution, name)
        if isinstance(value, str) and len(value) > MAX_SHORT_STRING:
            return name
    return None


def _vouch(key: tuple[str, str], execution: ExecutionContext) -> None:
    """Retain *execution* as this process's word on *key*, within the count bound.

    Called with ``_EXECUTION_LOCK`` held. Eviction here fails CLOSED and in
    exactly one direction: the entry is absent, `read_vouched_session_execution`
    answers None, and a caller asking whether that session may reach a private
    store must refuse. Nothing is granted by dropping an entry, and the durable
    record is never touched, so a refused session recovers at its next
    gate-verified admission -- the same deferral a restart already carries.
    """
    oversized = _oversized_retained_field(execution)
    if oversized is None and runtime_fabric_on():
        from kiro_crew.execution_context_fabric import oversized_servers  # noqa: PLC0415

        if oversized_servers(key, execution):
            return
    if oversized is not None:
        # A cap on the COUNT bounds memory only if each retained item is bounded
        # too, and these strings are not all config-derived: the provider-switch
        # path builds an execution from the session's OWN record with
        # `dataclass_replace(prior, ...)`, so a session that writes an oversized
        # field into its transcript can reach this line. Dropped rather than
        # truncated, the same policy `MAX_ACP_SESSION_ID_LEN` states for a
        # retained backend-authored id: a truncated identity would compare equal
        # to the honest session that owns the shortened form and vouch for it.
        _note_vouched_overflow(
            "an execution whose %s exceeds %d chars was not vouched",
            oversized,
            MAX_SHORT_STRING,
        )
        # Withdrawn, not left standing: this admission refused to vouch for the
        # execution, so any entry a previous admission left under the same key
        # must go with it rather than keep answering on its behalf.
        _withdraw_vouched(key)
        return
    _VOUCHED_EXECUTIONS[key] = execution
    _VOUCHED_EXECUTIONS.move_to_end(key)
    while len(_VOUCHED_EXECUTIONS) > _MAX_VOUCHED_EXECUTIONS:
        evicted, _ = _VOUCHED_EXECUTIONS.popitem(last=False)
        _note_vouched_overflow(
            "vouched identities hit the %d cap; oldest entry for %r was dropped "
            "and that session must be re-bound before it is vouched again",
            _MAX_VOUCHED_EXECUTIONS,
            evicted[1],
        )


def _rearm_vouched_overflow() -> None:
    """Allow the next overflow episode to be reported. The tally is cumulative."""
    global _vouched_overflow_reported

    _vouched_overflow_reported = False


def _rearm_overflow_if_below_cap() -> None:
    """Re-arm the throttle when the population genuinely dropped BELOW the cap.

    Called from `_withdraw_vouched` and nowhere else: a shrink that leaves the
    throttle armed silences the NEXT episode's line, which is the one thing the
    throttle must not do. The eviction `popitem` in `_vouch` is deliberately not a
    caller, because it shrinks and reports in the same breath, so it ARMS rather
    than owing a re-arm.

    Strictly below, not at it: `_vouch` trims to the cap on every insert and every
    other path only pops, so the length can never exceed the cap and an `<=` here
    would hold unconditionally -- every shrink would re-arm, and under sustained cap
    pressure the throttle would emit a line per evicting bind instead of one per
    episode.
    """
    if _vouched_overflow_reported and len(_VOUCHED_EXECUTIONS) < _MAX_VOUCHED_EXECUTIONS:
        _rearm_vouched_overflow()


def _withdraw_vouched(key: tuple[str, str]) -> None:
    """Withdraw one key from the vouched map, paying the throttle's re-arm with it.

    INVARIANT: this is the only statement outside `_vouch`'s eviction loop that
    shrinks `_VOUCHED_EXECUTIONS`. Holding the pop and the re-arm together leaves
    no bare pop for another withdrawal site to copy, so a shrink that leaves the
    next eviction episode silent cannot be written rather than having to be
    noticed. `test_only_the_withdraw_helper_may_shrink_the_vouched_map` enforces
    that.
    """
    _VOUCHED_EXECUTIONS.pop(key, None)
    _rearm_overflow_if_below_cap()


def _note_vouched_overflow(message: str, *args: Any) -> None:
    """Count every overflow, and say it out loud once per episode.

    Both halves are required, and for different readers. The COUNT is why a
    dropped entry is not silent: `read_vouched_session_execution` answers None for
    an evicted key exactly as it does for one never vouched, so without a tally
    the cap is indistinguishable from a session that was never bound. The log line
    names the key that went, so the two can be told apart at the moment it
    happens.

    Once per episode rather than once per eviction, because at the cap every
    further admission evicts and a line each would drown the one that explains
    them. `clear_session_execution` re-arms it when the map falls back under the
    cap, so a later episode is heard rather than swallowed by the first. The
    number in the line is the ALL-TIME tally, not this episode's: the re-arm
    resets only the reported flag, so a second episode's line continues the
    count rather than restarting it.
    """
    global _vouched_overflow_reported, _vouched_overflow_count

    _vouched_overflow_count += 1
    if _vouched_overflow_reported:
        return
    _vouched_overflow_reported = True
    logging.getLogger(__name__).warning(
        "vouched execution overflow (%d dropped in total): " + message,
        _vouched_overflow_count,
        *args,
    )


def _live_key(session_key: str) -> tuple[str, str]:
    from kiro_crew.config.paths import data_home

    return str(data_home()), session_key


def clear_session_execution(
    session_key: str, *, expected: ExecutionContext | None | object = ...
) -> None:
    with _EXECUTION_LOCK:
        key = _live_key(session_key)
        if expected is ... or _LIVE_EXECUTIONS.get(key) == expected:
            _LIVE_EXECUTIONS.pop(key, None)
        # The vouched entry is withdrawn under its OWN compare-and-set, not the
        # one above. A persistent session never had a live carrier, so keying
        # this withdrawal on `_LIVE_EXECUTIONS` would compare against None, never
        # fire, and leave the entry alive for the rest of the process.
        if expected is ... or _VOUCHED_EXECUTIONS.get(key) == expected:
            # Inside the branch, not after it: only a withdrawal whose
            # compare-and-set actually matched has shrunk anything, and a clear
            # whose key was absent must not re-arm on another episode's behalf.
            _withdraw_vouched(key)
    # The restart-surviving copy follows the same withdrawal, or every withdrawn
    # key (one per hook request, one per failed fork) leaves a file behind for good
    # and a later gate-verified re-vouch could restore what was just withdrawn.
    # Outside the lock: it is file IO, and its own compare keeps it exact.
    from kiro_crew._durable_vouch import forget_durable_vouch

    if expected is ...:
        forget_durable_vouch(session_key)
    elif isinstance(expected, ExecutionContext):
        forget_durable_vouch(session_key, only_if=expected.to_record())


_UNAVAILABLE_PREFIX = "Execution memory is unavailable: "
_UNAVAILABLE_SUFFIX = "; Global was not used"

#: The two refusals a crewmate's own memory binding produces. Callers that turn
#: a refusal into user-facing text key a remedy on these exact reasons.
MEMBER_ON_GLOBAL_REASON = "a member cannot use the Global store"
MEMBER_WITHOUT_IDENTITY_REASON = "member has no persisted identity"


def _unavailable(message: str):
    """An execution-context refusal. *message* is fixed text, never formatted
    from an exception or a path, so a caller may show it to the user."""
    from kiro_crew.memory_stores import UnknownMemoryStore

    return UnknownMemoryStore(f"{_UNAVAILABLE_PREFIX}{message}{_UNAVAILABLE_SUFFIX}")


def unavailable_reason(exc: BaseException | None) -> str:
    """The reason an execution-context refusal names, without its shared wrapper.

    Answers the text inside the "Execution memory is unavailable: ...; Global
    was not used" framing, so a caller can put the reason in its own sentence
    without the wording doubling up. Only this module's refusals carry that
    framing, and their reasons are fixed text, so the answer names no path or
    exception detail. Answers ``""`` for any other exception, including a
    memory-store refusal that formats an ``OSError`` into its own text, and for
    ``None``.
    """
    text = str(exc).strip()
    if not (text.startswith(_UNAVAILABLE_PREFIX) and text.endswith(_UNAVAILABLE_SUFFIX)):
        return ""
    return text[len(_UNAVAILABLE_PREFIX) : -len(_UNAVAILABLE_SUFFIX)].strip()


def canonical_memory_mode(mode: object) -> str:
    """Canonicalise a persisted privacy mode, defaulting unknown values safely."""
    canonical = str(mode or "persistent").lower()
    return canonical if canonical in MEMORY_MODES else "persistent"


def stricter_memory_mode(*modes: str) -> str:
    if not modes or any(mode not in MEMORY_MODES for mode in modes):
        raise _unavailable("invalid privacy mode")
    return max(modes, key=MEMORY_MODES.index)


#: The mode no line can be stricter than. A writer that must rewrite a metadata
#: line whose own ``memory_mode`` it cannot read (a corrupt first line) stamps
#: this, because the ratchet forbids relabelling a line looser than it was and
#: the strictest mode is the only value that is never looser than an unknown
#: one. Derived from the order above rather than spelled out twice.
STRICTEST_MEMORY_MODE = stricter_memory_mode(*MEMORY_MODES)


@dataclass(frozen=True)
class MemoryStoreRef:
    store_id: str
    member_id: str | None = None

    def __post_init__(self) -> None:
        from kiro_crew.memory_stores import validate_memory_store_name

        validate_memory_store_name(self.store_id)
        if self.member_id is not None:
            from kiro_crew.members import validate_slug

            validate_slug(self.member_id)
            if self.store_id == "default":
                raise _unavailable(MEMBER_ON_GLOBAL_REASON)

    @property
    def legacy_name(self) -> str:
        return "" if self.store_id == "default" else self.store_id


@dataclass(frozen=True)
class ExecutionContext:
    member_id: str | None
    store: MemoryStoreRef
    selection_kind: str
    template_id: str
    memory_mode: str = "persistent"
    app: str = ""
    selection_name: str = ""
    selection_revision: str = ""
    #: The MCP servers a conductor named for this session (``worker_mcp_selection``);
    #: ``None`` for none, which the record omits.
    mcp_selection: tuple[str, ...] | None = None
    #: Servers a conductor granted the running worker since (``work_grant_mcp``),
    #: dropped when its item closes; ``()`` for none, which the record omits.
    mcp_granted: tuple[str, ...] = ()
    #: The item ``mcp_granted`` is for (``fabric_work_ledger_grant.item_ref``); ``""`` for a
    #: sub-agent's grant and one recorded before this field, which the record omits.
    mcp_granted_for: str = ""
    #: A workflow or task step's record (``worker_mcp_selection.KIND_STEP``): the
    #: selection is all it keeps, Kiro Crew's own servers included. ``False``, the
    #: record omits it.
    mcp_bare: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.store, MemoryStoreRef) or self.store.member_id != self.member_id:
            raise _unavailable("member and store identity disagree")
        if self.selection_kind not in ("member", "template"):
            raise _unavailable("invalid agent namespace")
        if not isinstance(self.template_id, str) or (
            self.member_id is not None and not self.template_id
        ):
            raise _unavailable("missing execution template")
        if (
            not isinstance(self.app, str)
            or not isinstance(self.selection_name, str)
            or not isinstance(self.selection_revision, str)
        ):
            raise _unavailable("invalid execution attribution")
        for names in (self.mcp_selection, self.mcp_granted):
            if names is not None and not (
                isinstance(names, tuple) and all(isinstance(n, str) for n in names)
            ):
                raise _unavailable("invalid MCP selection")
        if not isinstance(self.mcp_bare, bool) or not isinstance(self.mcp_granted_for, str):
            raise _unavailable("invalid MCP selection")
        if not self.mcp_granted:  # cleared with its grant
            object.__setattr__(self, "mcp_granted_for", "")
        stricter_memory_mode(self.memory_mode)

    def to_record(self) -> dict[str, Any]:
        record = asdict(self)
        if self.mcp_selection is None:
            del record["mcp_selection"]
        else:
            record["mcp_selection"] = list(self.mcp_selection)
        if self.mcp_granted:
            record["mcp_granted"] = list(self.mcp_granted)
        else:
            del record["mcp_granted"]
        if not self.mcp_granted_for:
            del record["mcp_granted_for"]
        if not self.mcp_bare:
            del record["mcp_bare"]
        return record

    def _compared(self) -> tuple[Any, ...]:
        """The fields equality reads: with the Runtime Fabric off the MCP selection
        fields are baggage, carried as found and read by nothing, so not compared."""
        on = runtime_fabric_on()
        return tuple(getattr(self, f.name) for f in fields(self) if on or f.name[:4] != "mcp_")

    def __eq__(self, other: object) -> bool:
        if other.__class__ is not self.__class__:
            return NotImplemented
        return self._compared() == other._compared()  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash(tuple(getattr(self, f.name) for f in fields(self) if f.name[:4] != "mcp_"))

    def with_mode(self, mode: str) -> ExecutionContext:
        return replace(self, memory_mode=stricter_memory_mode(self.memory_mode, mode))

    def promoted_to_persistent(self) -> ExecutionContext:
        """The one way to loosen a record's mode: "Keep this chat" on an ephemeral session.

        ``with_mode`` only tightens. The sole caller is ``chat_fork._bind_fork_execution``,
        for a promotion the dashboard owner confirmed.
        """
        return replace(self, memory_mode="persistent")

    def with_template(self, template_id: str, selection_name: str) -> ExecutionContext:
        """Run this record's store under an explicitly selected TEMPLATE.

        The store, the identity bound to it and the memory mode stay; the selection
        namespace becomes the template's. A member with no persisted ``member_id``
        is named by ``selection_kind == "member"`` and ``selection_name`` alone, so
        this rewrite leaves such a record attributed to no member -- the shape the
        spawn gate mints for that caller. A caller that must keep that member
        instead (the ``session_create`` arm) does not call this.
        """
        return replace(
            self,
            selection_kind="template",
            template_id=template_id,
            selection_name=selection_name,
        )


@overload
def execution_from_record(
    record: Mapping[str, Any], *, required: Literal[True] = True
) -> ExecutionContext: ...


@overload
def execution_from_record(
    record: Mapping[str, Any], *, required: Literal[False]
) -> ExecutionContext | None: ...


@overload
def execution_from_record(
    record: Mapping[str, Any], *, required: bool
) -> ExecutionContext | None: ...


def execution_from_record(
    record: Mapping[str, Any], *, required: bool = True
) -> ExecutionContext | None:
    """Decode the owner's canonical field; never infer membership from a name."""
    if not isinstance(record, Mapping):
        raise _unavailable("execution record is not an object")
    payload = record.get(EXECUTION_CONTEXT_KEY)
    if payload is None and EXECUTION_CONTEXT_KEY not in record and not required:
        return None
    if not isinstance(payload, dict):
        raise _unavailable("missing or malformed execution context")
    try:
        store = payload["store"]
        if not isinstance(store, dict):
            raise ValueError("invalid store")
        execution = ExecutionContext(
            member_id=payload["member_id"],
            store=MemoryStoreRef(store_id=store["store_id"], member_id=store["member_id"]),
            selection_kind=payload["selection_kind"],
            template_id=payload["template_id"],
            memory_mode=payload["memory_mode"],
            app=payload["app"],
            selection_name=payload.get("selection_name", ""),
            selection_revision=payload.get("selection_revision", ""),
            mcp_selection=_selection_field(payload.get("mcp_selection")),
            mcp_granted=_selection_field(payload.get("mcp_granted")) or (),
            mcp_granted_for=payload.get("mcp_granted_for", ""),
            mcp_bare=payload.get("mcp_bare", False),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise _unavailable("malformed execution context") from exc
    return adopt_removed_synced_crewmate(execution)


#: Most entries a retained MCP server tuple (``mcp_selection``, ``mcp_granted``) may
#: hold: 16 times the selection writers' ``MAX_NAMES`` and above any grant union a real
#: spec can reach. Over it ``execution_context_fabric.oversized_servers`` vouches nothing.
MAX_RETAINED_SERVERS = 1024


def _selection_field(raw: Any) -> tuple[str, ...] | None:
    """A stored server list as a tuple, cut one past each bound: a record is a file its
    own session can write, and every process keeps what it decodes (``_vouch``), the
    switch off included. One past, so an oversized one still reads as oversized."""
    if not isinstance(raw, list):
        return raw  # type: ignore[no-any-return]  # None, or refused by __post_init__
    return tuple(
        name[: MAX_SHORT_STRING + 1] if isinstance(name, str) else name
        for name in raw[: MAX_RETAINED_SERVERS + 1]
    )


def _same_agent(name: str, template_id: str) -> bool:
    """Whether *name* and *template_id* name one agent, a skill view mapped back.

    A record written while the native skill projection was on can carry a
    ``kirocrew-skill-view-<digest>`` template; the projection's own record says
    which agent it was built from, even once the view file is gone.
    """
    if name == template_id:
        return True
    from kiro_crew.agent_spec_format import NATIVE_SKILL_ALIAS_PREFIX

    if not template_id.startswith(NATIVE_SKILL_ALIAS_PREFIX):
        return False
    from kiro_crew.agent_sdk.drivers import acp as acp_driver

    return acp_driver.skill_view_source_agent(template_id) == name


def is_removed_synced_crewmate(
    config: Any, execution: ExecutionContext, removed: frozenset[str] | set[str]
) -> bool:
    """Whether *execution* names an identity-less crewmate the prune deleted.

    ``crewmate_prune_migration`` removes the ``config.agents`` rows an older
    agent sync generated: no ``member_id``, the shared ``default`` store, and a
    name equal to its ``kiro_agent`` (a skill view counts as the agent it was
    built from). The agent itself stays installed. A record
    that picked one carries exactly that shape. Both halves must hold: the
    shape, and the name in *removed* (the prune's own record of what it
    deleted) while still absent from ``config.agents``. A member deleted by any
    other route keeps refusing, and so does one with an identity or its own
    store.
    """
    name = execution.selection_name
    return (
        execution.selection_kind == "member"
        and execution.member_id is None
        and execution.store.store_id == "default"
        and bool(name)
        and name in removed
        and name not in config.agents
        and _same_agent(name, execution.template_id)
    )


def adopt_removed_synced_crewmate(
    execution: ExecutionContext, config: Any = None
) -> ExecutionContext:
    """Re-read a record bound to a pruned synced crewmate as its template.

    The removed row had no identity and sat on the shared ``default`` store, so
    the installed agent of the same name on that same store is exactly the
    binding the row carried. :func:`execution_from_record` applies this to every
    record it decodes, so a resumed or forked chat, a continued subagent, a cron
    job and the prompt builder all see one answer instead of each one refusing a
    member whose row the prune deleted. Any other record is returned unchanged,
    including when the marker or the config cannot be read.
    """
    if (
        execution.selection_kind != "member"
        or execution.member_id is not None
        or execution.store.store_id != "default"
        or not execution.selection_name
    ):
        return execution
    try:
        from kiro_crew.crewmate_prune_migration import removed_crewmate_names

        removed = removed_crewmate_names()
        if execution.selection_name not in removed:
            return execution
        if config is None:
            from kiro_crew.config.loader import KiroCrewConfig

            config = KiroCrewConfig.load()
        adopt = is_removed_synced_crewmate(config, execution, removed)
    except Exception:
        logging.getLogger(__name__).warning(
            "prune record or config unreadable; keeping the member record as stored",
            exc_info=True,
        )
        return execution
    return replace(execution, selection_kind="template") if adopt else execution


def member_config_for_id(config: Any, member_id: str) -> tuple[str, Any]:
    """Find the unique persisted ID; names and slug candidates are never identity."""
    matches = [
        (name, member)
        for name, member in config.agents.items()
        if getattr(member, "member_id", "") == member_id
    ]
    if not member_id or len(matches) != 1:
        raise _unavailable("member identity is missing or ambiguous")
    return matches[0]


def resolve_member_execution(
    config: Any,
    member: str,
    *,
    memory_mode: str = "persistent",
    app: str = "",
    validate_memory_files: bool = False,
) -> ExecutionContext:
    """Capture an explicitly selected existing member and its store together."""
    from kiro_crew.config.loader import member_template_id
    from kiro_crew.memory_stores import require_member_memory_store

    alias, agent = (
        (member, config.agents[member])
        if member in config.agents
        else member_config_for_id(config, member)
    )
    store = require_member_memory_store(config, alias, require_directory=validate_memory_files)
    declaration = config.memory_stores.get(store)
    member_id = getattr(agent, "member_id", "") or None
    if getattr(declaration, "memory_version", 1) == 2 and not member_id:
        raise _unavailable(MEMBER_WITHOUT_IDENTITY_REASON)
    return ExecutionContext(
        member_id=member_id,
        store=MemoryStoreRef(store, member_id),
        selection_kind="member",
        template_id=member_template_id(agent),
        memory_mode=memory_mode,
        app=app,
        selection_name=alias,
    )


def execution_for_store(
    store: str, *, memory_mode: str = "persistent", app: str = "", template_id: str = ""
) -> ExecutionContext:
    """Admission adapter for a store already selected by trusted gateway code."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import require_memory_store

    if not isinstance(store, str):
        raise _unavailable("memory identity is malformed")
    config = KiroCrewConfig.load()
    name = require_memory_store(store or "default", config=config, require_directory=False)
    declaration = config.memory_stores.get(name)
    if getattr(declaration, "memory_version", 1) == 2:
        member_id = getattr(declaration, "owner_member_id", "")
        alias, _ = member_config_for_id(config, member_id)
        resolved = resolve_member_execution(config, alias, memory_mode=memory_mode, app=app)
        if resolved.store.store_id != name:
            raise _unavailable("member store binding changed")
        return resolved
    return ExecutionContext(
        None, MemoryStoreRef(name), "template", template_id, memory_mode, app, template_id
    )


def recordless_parent_execution(
    inherited: object, *, agent: str, memory_store: str, memory_mode: str, app: str
) -> ExecutionContext:
    """The execution a spawn inherits from a parent session with no execution record.

    A parent with no record yet (a channel conversation whose first turn is not
    saved) hands its child its live selection
    (``SessionManager.get_agent_selection``) instead: *inherited* is
    that ``(kind, name)`` pair, ``("template", "")`` when there is no parent or an
    explicit *agent* is named. The spawn gate (``resolve_spawn_execution``) and
    ``POST /api/spawn`` both build the child from it, so they agree on what such a
    parent hands down. Reads config, so an event-loop caller runs it off the loop.
    """
    from kiro_crew.config.loader import KiroCrewConfig, member_template_id

    if (
        not isinstance(inherited, tuple)
        or len(inherited) != 2
        or inherited[0] not in ("template", "member")
        or not isinstance(inherited[1], str)
    ):
        raise ValueError("effective agent template is invalid")
    execution = execution_for_store(
        memory_store, memory_mode=memory_mode, app=app, template_id=agent or inherited[1]
    )
    if inherited[0] == "member":
        from kiro_crew.crewmate_prune_migration import removed_crewmate_names

        selected = KiroCrewConfig.load().agents.get(inherited[1])
        if selected is not None:
            execution = replace(
                execution,
                selection_kind="member",
                selection_name=inherited[1],
                template_id=member_template_id(selected),
            )
        elif (
            execution.store.store_id != "default"
            or execution.member_id is not None
            or inherited[1] not in removed_crewmate_names()
        ):
            raise ValueError("selected member is unavailable")
        # Otherwise the member is a synced crewmate the startup prune removed:
        # same rule ``adopt_removed_synced_crewmate`` applies to records, so the
        # run keeps its template on the shared store.
    return execution


def validate_execution(
    execution: ExecutionContext, *, validate_memory_files: bool = True
) -> ExecutionContext:
    """Check only the captured store, never re-resolve a live member selection."""
    from kiro_crew.memory_stores import MEMORY_DB_FILE, _named_store_dir

    if execution.member_id is not None:
        path = _named_store_dir(execution.store.store_id) / MEMORY_DB_FILE
        if not validate_memory_files:
            return execution
        from kiro_crew.vector_memory import read_member_database_identity, sqlite3

        try:
            identity = read_member_database_identity(path)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise _unavailable("member database is unreadable") from exc
        if identity != (execution.member_id, execution.store.store_id):
            raise _unavailable("stored database identity changed")
    return execution


def is_bot_own_execution(execution: ExecutionContext | None, config: Any = None) -> bool:
    """Whether *execution* runs on what is a Bot's own: its memory store or its chat.

    A record bound to a store other than the shared one runs on a Bot's private
    store, whatever its selection kind and whether or not it carries the Bot's
    id: a Bot's worker (a ``template`` record with the Bot's id), a legacy Bot
    on a named store (a ``template`` record with no id). A ``member`` record on
    the shared store is a Bot's own when it carries a Bot's id or chats on the
    conductor (a Bot with its own file, ``mate_worker.is_conductor_execution``).
    A record of either kind whose template is a Bot's own file
    (``mate_worker.is_mate_owned_agent``) runs that Bot's prompt, servers and
    tools. A record on the shared store with a plain template (the reserved
    ``default`` row, a row the agent sync wrote) has nothing of its own. The rule
    an app is held to wherever it names an agent: it does not reach a Bot's own
    by naming the Bot (``apps.cron_sdk``, ``apps.spawn_sdk``, ``slot_ownership``).
    """
    if execution is None:
        return False
    from kiro_crew import mate_worker
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    if execution.member_id is not None or execution.store.store_id != DEFAULT_MEMORY_STORE:
        return True
    return mate_worker.is_mate_owned_agent(
        execution.template_id
    ) or mate_worker.is_conductor_execution(execution, config)


def is_same_bot(caller: ExecutionContext | None, target: ExecutionContext | None) -> bool:
    """Whether *caller* already runs as the Bot *target* names, so handing *target*
    work is the caller handing work to itself.

    Both records must be present and on the same store. A store other than the
    shared one belongs to one Bot, and :class:`MemoryStoreRef` equality also
    compares its ``member_id``, so the same named store is the same Bot. Every
    record on the shared store has the same ``MemoryStoreRef("default", None)``,
    so there the store says nothing: two such records are the same Bot only when
    both are ``member`` selections of the same non-empty ``selection_name``. A
    ``template`` record on the shared store names no Bot, so it is never one.
    """
    if caller is None or target is None or caller.store != target.store:
        return False
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    if caller.store.store_id != DEFAULT_MEMORY_STORE:
        return True
    return (
        caller.selection_kind == "member"
        and target.selection_kind == "member"
        and bool(caller.selection_name)
        and caller.selection_name == target.selection_name
    )


def derive_execution(
    parent: ExecutionContext,
    *,
    target_member: str | None = None,
    config: Any = None,
    requested_mode: str | None = None,
) -> ExecutionContext:
    """Inherit by default; an explicit target is resolved by the admitted caller."""
    mode = stricter_memory_mode(parent.memory_mode, requested_mode or parent.memory_mode)
    if target_member is None:
        return parent.with_mode(mode)
    if not target_member:
        raise _unavailable("target member must be explicit")
    if config is None:
        from kiro_crew.config.loader import KiroCrewConfig

        config = KiroCrewConfig.load()
    resolved = resolve_member_execution(config, target_member, memory_mode=mode, app=parent.app)
    return replace(
        resolved,
        mcp_selection=parent.mcp_selection,
        mcp_granted=parent.mcp_granted,
        mcp_granted_for=parent.mcp_granted_for,
        mcp_bare=parent.mcp_bare,
    )


def refresh_vouched_session_execution(session_key: str) -> None:
    """Mark *session_key*'s vouched entry as recently used, if one is still held.

    Eviction at the cap drops the OLDEST entry and `_vouch` orders by last BIND,
    so without this the order is birth order for a session's whole life: a member
    session that binds once and then dispatches all day stays at the head of the
    queue, while producers that mint a fresh key per request -- a webhook with no
    `sessionKey`, a task-runner refine run -- churn newer entries in behind it. At
    the cap that evicts the long-lived dispatcher first, which is backwards: it is
    the one still in use.

    Called on a SUCCESSFUL own-store admission, so recency follows use rather than
    birth. It grants nothing: the entry must already be present, its value is not
    touched, and an absent key is a no-op. The only thing it changes is WHICH
    entry a later overflow drops, and dropping only ever refuses.
    """
    key = _live_key(session_key)
    with _EXECUTION_LOCK:
        if key in _VOUCHED_EXECUTIONS:
            _VOUCHED_EXECUTIONS.move_to_end(key)


def read_vouched_session_execution(session_key: str) -> ExecutionContext | None:
    """This process's own word on *session_key*'s identity, or None.

    None is a real answer and the safe one: it means this process has not
    committed an identity for that session under the home in force, so a caller
    deciding whether the session may reach a private store has nothing to go on
    and must refuse. It is never a licence to fall back to the durable record --
    the record is what the subject session writes, so falling back would hand the
    subject the answer to a question about itself.
    """
    with _EXECUTION_LOCK:
        return _VOUCHED_EXECUTIONS.get(_live_key(session_key))


def revouch_at_verified_admission(
    verified_session_key: str, execution: ExecutionContext, config: Any
) -> bool:
    """Re-establish own-store authority for a rehydrated member session.

    The recovery this process cannot do from the durable record alone. A restart
    (or a cap eviction) empties `_VOUCHED_EXECUTIONS` while the durable record
    survives, so a rehydrated member session's own-store dispatch is refused --
    `read_vouched_session_execution` answers None. Picking the agent again does not
    vouch a chat that has messages, so nothing else on this chat restores it. This
    restores the vouch at the session's next gate-verified admission.

    The trust source is the VERIFIED session key AND config, never the durable
    record. The caller passes ``verified_session_key`` only after the admission
    gate has authenticated it (the HTTP gate's ``X-Session-Key``), and this
    function re-vouches ONLY when that key is a member DM key -- ``member-<slug>``,
    whose ``<slug>`` IS the member id, derived from the key itself and NOT from the
    record -- AND the store the vouch would grant is the one CONFIG says that
    member owns. Two shape checks the record alone cannot be trusted on: its
    ``member_id`` must equal the key's slug, and its ``store.store_id`` must equal
    the store ``resolve_member_execution`` derives for that slug from config. The
    second is load-bearing: ``MemoryStoreRef`` shape-checks the store NAME only and
    ``ExecutionContext`` requires just ``store.member_id == member_id``, so a member
    may leave both member-id fields as its own slug while pointing
    ``store.store_id`` at a PEER's store -- and only the config comparison catches
    that. A session whose key is NOT a member DM key takes the durable-record
    branch instead (:func:`_revouch_from_durable_record`): it is re-vouched only
    from a copy of its own earlier vouch that no session can write, so a forger's
    ordinary ``chat-`` slot with no such copy gets nothing.

    ``config`` is a ``KiroCrewConfig`` the caller has already loaded OFF the event
    loop and threads in, so this helper performs no blocking config read of its
    own; the caller runs it off the loop too, since the store resolution it does
    is filesystem-backed.

    Returns True when a vouch was (re-)established, False otherwise. Idempotent:
    an entry the record already agrees with is refreshed rather than duplicated.
    Callable only where the key is genuinely gate-verified; every other reader of
    the vouched map stays read-only.
    """
    from kiro_crew.members import _slot_part, is_member_session_key, slug_from_dm_slot_key

    if not verified_session_key:
        return False
    if execution.member_id is None or execution.store.member_id != execution.member_id:
        return False
    if not is_member_session_key(verified_session_key):
        return _revouch_from_durable_record(verified_session_key, execution, config)
    # The member id the VERIFIED key names, taken from the key's own slug rather
    # than from any field the session writes. `is_member_session_key` accepts the
    # `dashboard_`/`dashboard:` layer prefixes, so strip them with the same
    # `_slot_part` it reads before the canonical `slug_from_dm_slot_key`, which
    # drops the `.memory-<store>` slot suffix so a key that carries it still reads
    # the bare slug.
    verified_member_id = slug_from_dm_slot_key(_slot_part(verified_session_key))
    if not verified_member_id or verified_member_id != execution.member_id:
        # The record claims a member the verified key does not name -- the forgery
        # shape. Vouch for nothing.
        return False
    # The record's store is verified against CONFIG, not accepted from the record.
    # `ExecutionContext.__post_init__` requires only `store.member_id == member_id`
    # and `MemoryStoreRef` shape-checks the store NAME alone, so a member may leave
    # both member-id fields as its own slug while pointing `store.store_id` at a
    # PEER's store. Resolving the member's own execution from config -- the same
    # independent source the legacy-record backfill trusts -- and requiring the
    # record's `store_id` to equal it closes that: the store the vouch is for is
    # the one config says the verified member owns, never the one the record
    # asserts. A config that cannot resolve the member, or resolves it to a
    # different store, vouches for nothing. ``config`` is passed in already loaded
    # off the event loop by the caller, so no blocking read happens here.
    try:
        alias, _ = member_config_for_id(config, verified_member_id)
        canonical = resolve_member_execution(config, alias)
    except Exception:
        # Fail closed: any resolution or ambiguity failure withholds the vouch.
        # The session recovers on its owner's next agent re-select.
        return False
    if canonical.store.store_id != execution.store.store_id:
        return False
    with _EXECUTION_LOCK:
        _vouch(_live_key(verified_session_key), execution)
        return _VOUCHED_EXECUTIONS.get(_live_key(verified_session_key)) is not None


def _revouch_from_durable_record(
    verified_session_key: str, execution: ExecutionContext, config: Any
) -> bool:
    """Re-vouch a non-DM session from what this gateway committed before a restart.

    A session a member CREATED (the nested conductor's worker) has an ordinary
    ``chat-`` key that names no member, so the DM branch above has nothing to
    check its record against. Its second source is the durable copy of its own
    vouch, written by ``bind_session_execution`` when the gateway vouched for it
    and kept in a directory every sandbox masks and no agent file tool opens
    (see ``kiro_crew._durable_vouch``).

    Three agreements, each failing closed: the durable copy exists for this
    VERIFIED key; it names the same member and store as the session's record, so
    a record rewritten to a peer's store is refused; and config still gives that
    member that store, so a member deleted or re-pointed since is refused too.
    What is re-vouched is the durable copy, the gateway's own word, never the
    record.
    """
    from kiro_crew._durable_vouch import read_durable_vouch

    record = read_durable_vouch(verified_session_key)
    if record is None:
        return False
    try:
        durable = execution_from_record({EXECUTION_CONTEXT_KEY: record})
    except Exception:
        return False
    if (
        durable.member_id is None
        or durable.member_id != execution.member_id
        or durable.store != execution.store
        or durable.memory_mode != execution.memory_mode
    ):
        return False
    try:
        alias, _ = member_config_for_id(config, durable.member_id)
        canonical = resolve_member_execution(config, alias)
    except Exception:
        return False
    if canonical.store.store_id != durable.store.store_id:
        return False
    with _EXECUTION_LOCK:
        _vouch(_live_key(verified_session_key), durable)
        return _VOUCHED_EXECUTIONS.get(_live_key(verified_session_key)) is not None


def source_vouch_agrees(source_key: str, execution: ExecutionContext, config: Any = None) -> bool:
    """Whether this gateway already vouches *source_key* for *execution*'s member and store.

    Read-only: it vouches for nothing. A fork asks it before binding its child,
    because the identity a fork copies comes from the source session's own record,
    which that session writes, so the copy may only carry own-store authority the
    gateway itself already gave the source. Without it every fork of a member
    conversation is published unvouched, and its own-store ``session_create`` is
    refused for the child's whole life: no restart re-vouches it (its ``chat-`` key
    names no member and it has no durable copy) and no agent re-pick can reach it
    (a conversation with messages cannot be re-pinned).

    The gateway's word is the in-memory vouch, or after a restart or a cap eviction
    the durable copy ``bind_session_execution`` wrote when it vouched. A durable copy
    counts only while config still gives its member that store, the same check the
    restart self-heal applies, so a member deleted or re-pointed since carries
    nothing. *config* is loaded only for that fallback when the caller passes none.

    A source whose record was rewritten to name a peer's store copies that peer's
    store into *execution*, and neither source of the gateway's word names it, so
    the answer is False and the child is published unvouched, as before.
    """
    if execution.member_id is None:
        return False
    with _EXECUTION_LOCK:
        vouched = _VOUCHED_EXECUTIONS.get(_live_key(source_key))
    if vouched is None:
        from kiro_crew._durable_vouch import read_durable_vouch

        record = read_durable_vouch(source_key)
        if record is None:
            return False
        try:
            vouched = execution_from_record({EXECUTION_CONTEXT_KEY: record})
            if vouched.member_id is None:
                return False
            if config is None:
                from kiro_crew.config.loader import KiroCrewConfig

                config = KiroCrewConfig.load()
            alias, _ = member_config_for_id(config, vouched.member_id)
            canonical = resolve_member_execution(config, alias)
        except Exception:
            return False
        if canonical.store.store_id != vouched.store.store_id:
            return False
    # The memory mode is compared too, the way `_revouch_from_durable_record` does.
    # A restricted child never vouches anyway, so this only keeps the two rules alike.
    return (
        vouched.member_id == execution.member_id
        and vouched.store == execution.store
        and vouched.memory_mode == execution.memory_mode
    )


def read_live_session_execution(session_key: str) -> ExecutionContext | None:
    """Snapshot the live carrier for generation-safe restricted-session cleanup."""
    with _EXECUTION_LOCK:
        return _LIVE_EXECUTIONS.get(_live_key(session_key))


def tighten_live_session_execution(
    session_key: str,
    memory_mode: str,
    *,
    expected: ExecutionContext | None | object = ...,
) -> ExecutionContext | None:
    """Tighten an existing live carrier without reading or writing its transcript.

    Turn-start binding has already read the transcript off the event loop when it
    reaches this helper. Keeping the carrier update under ``_EXECUTION_LOCK`` makes
    that read-back generation-safe without making every synchronous
    :func:`read_session_execution` caller perform file I/O. A missing live carrier
    is a no-op; an unexpected replacement refuses rather than tightening another
    execution that took over the same key.
    """
    key = _live_key(session_key)
    with _EXECUTION_LOCK:
        current = _LIVE_EXECUTIONS.get(key)
        if expected is not ... and current != expected:
            raise _unavailable("session changed during privacy tightening")
        if current is None:
            return None
        tightened = current.with_mode(memory_mode)
        if tightened == current:
            return tightened
        _LIVE_EXECUTIONS[key] = tightened
        _withdraw_vouched(key)
    # A tightening withdraws authority for good (rollback never re-grants it),
    # so the restart-surviving copy goes too.
    from kiro_crew._durable_vouch import forget_durable_vouch

    forget_durable_vouch(session_key)
    return tightened


def rollback_live_session_tightening(
    session_key: str,
    previous: ExecutionContext | None,
    *,
    expected: ExecutionContext | None,
) -> bool:
    """Restore a live carrier only while the tightening generation still owns it.

    This is the rollback half of a pre-write privacy tightening. It never restores
    a vouched entry: tightening withdraws that authority, and rollback cannot safely
    re-grant it. A later binding can vouch again from independently established
    identity.
    """
    key = _live_key(session_key)
    with _EXECUTION_LOCK:
        if _LIVE_EXECUTIONS.get(key) != expected:
            return False
        if previous is None:
            _LIVE_EXECUTIONS.pop(key, None)
        else:
            _LIVE_EXECUTIONS[key] = previous
        return True


def _session_record_state(session_key: str) -> tuple[dict[str, Any], str]:
    """This session's metadata record, read fresh, and its ``METADATA_LINE_*`` state.

    Through ``kiro_crew.history`` when that module is loaded, so whatever stands in
    for its ``ConversationLog`` still answers. Where it is not loaded, the record is
    read by the rules the store itself uses (``history_metadata_line``,
    ``history_files.transcript_stems``) without loading the store: a stdio MCP server
    reads its session's record for a tool description before it has imported the
    code that runs its tools.
    """
    history = sys.modules.get("kiro_crew.history")
    if history is None:
        from kiro_crew.history_files import _sessions_dir, transcript_stems
        from kiro_crew.history_metadata_line import read_metadata_state

        return read_metadata_state(_sessions_dir(), transcript_stems(session_key))
    log = history.ConversationLog()
    record, readable = log.get_metadata_status(session_key)
    if readable:
        return record, METADATA_LINE_READABLE
    # The state comes from a second read. One that finds the line readable again does
    # not turn the failed read's empty record into a record, so it stays unreadable.
    state = log.metadata_line_state(session_key)
    return record, METADATA_LINE_TRANSIENT if state == METADATA_LINE_READABLE else state


@overload
def read_session_execution(
    session_key: str,
    *,
    required: Literal[True],
    repair_project: str | None | object = ...,
) -> ExecutionContext: ...


@overload
def read_session_execution(
    session_key: str,
    *,
    required: Literal[False] = False,
    repair_project: str | None | object = ...,
) -> ExecutionContext | None: ...


@overload
def read_session_execution(
    session_key: str, *, required: bool, repair_project: str | None | object = ...
) -> ExecutionContext | None: ...


def read_session_execution(
    session_key: str,
    *,
    required: bool = False,
    repair_project: str | None | object = ...,
) -> ExecutionContext | None:
    """Read the carrier; alias repair requires an explicit captured project."""
    with _EXECUTION_LOCK:
        live = _LIVE_EXECUTIONS.get(_live_key(session_key))
    if live is not None:
        return live
    if not session_key:
        if required:
            raise _unavailable("missing session")
        return None
    if session_key.startswith("subagent:"):
        from kiro_crew.subagent_persistence import read_run_execution, read_state

        record = read_state(session_key.split(":", 1)[1])
        if record is not None:
            return read_run_execution(session_key.split(":", 1)[1])
    record, line_state = _session_record_state(session_key)
    if line_state != METADATA_LINE_READABLE:
        reason = _unreadable_reason_for(line_state)
        raise _unavailable(reason)
    return _execution_of(session_key, record, required=required, repair_project=repair_project)


async def read_session_execution_off_loop(
    session_key: str, *, admitted: bool = False
) -> ExecutionContext | None:
    """:func:`read_session_execution` on a worker thread.

    *admitted*: what the turn that asks was admitted on will do.
    """
    if runtime_fabric_on():
        from kiro_crew.turn_facts_fabric import as_admitted, ask  # noqa: PLC0415 -- on only

        return await (as_admitted if admitted else ask)(read_session_execution, session_key)
    return await asyncio.to_thread(read_session_execution, session_key)


def read_session_execution_from(
    session_key: str, record: dict[str, Any]
) -> ExecutionContext | None:
    """:func:`read_session_execution`, for a caller that has just read the session's
    metadata line: *record* is that line, and the transcript is not opened again."""
    if session_key.startswith("subagent:"):
        # Its carrier is the run's own state, not a transcript's line.
        return read_session_execution(session_key)
    with _EXECUTION_LOCK:
        live = _LIVE_EXECUTIONS.get(_live_key(session_key))
    return live if live is not None else _execution_of(session_key, record)


def _execution_of(
    session_key: str,
    record: dict[str, Any],
    *,
    required: bool = False,
    repair_project: str | None | object = ...,
) -> ExecutionContext | None:
    """The execution the readable metadata line *record* carries for the session."""
    if runtime_fabric_on():
        from kiro_crew.execution_context_fabric import note_lost_mcp_fields

        note_lost_mcp_fields(session_key, record)
    execution = execution_from_record(record, required=required)
    if execution is not None:
        # Only contextual binding resolution can prove the active project. A
        # generic worker read must not repair from stale durable project data.
        if repair_project is None or isinstance(repair_project, str):
            repaired = _repair_alias_template_carrier(
                session_key, record, execution, repair_project
            )
            if repaired is not None:
                execution = repaired
        # The line's own ``memory_mode`` is the file's privacy contract and a
        # ratchet every writer folds; the record carried beside it holds a mode
        # of its own and can lag a tightening of the line (a hand-edited
        # ``Incognito`` header on a member chat, a line ratcheted by a save that
        # could not also rewrite the record). A reader that answers from the
        # record alone would hand back the looser mode, so the line is folded in
        # here, at the one seam every carrier-first reader and every binder goes
        # through. ``with_mode`` only ever tightens.
        return execution.with_mode(canonical_memory_mode(record.get("memory_mode")))
    if record.get("member_id") or record.get("selection_kind") == "member":
        raise _missing_identity(_OPEN_A_NEW_CHAT_REMEDY)
    store = record.get("memory_store")
    if store and store != "default":
        if _declared_store_version(store) == 2:
            backfilled = _backfill_legacy_member_record(session_key, record, store)
            if backfilled is not None:
                return backfilled
            raise _missing_identity(_legacy_store_remedy(store))
    return None


def _declared_store_version(store: str) -> int:
    """The declared memory version of a chat's recorded store, or a named refusal.

    The chat still fails closed: ``memory_store_version`` alone decides whether the
    store is usable. When it refuses, the refusal is re-raised naming the store and
    the step that brings the chat back: restore the entry, correct its version, or
    start a new chat. When a config file could not be read, the stores it declares
    are missing for that reason, so the refusal names that file instead.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import (
        UnknownMemoryStore,
        memory_store_version,
        validate_memory_store_name,
    )

    validate_memory_store_name(store)
    try:
        return memory_store_version(store)
    except UnknownMemoryStore as refused:
        config = KiroCrewConfig.load()
        raise UnknownMemoryStore(
            f"Memory store declaration is unavailable for {store!r}: "
            f"{_undeclared_store_remedy(config, store)}; Global was not used"
        ) from refused


def _undeclared_store_remedy(config: object, store: str) -> str:
    """The step that brings back a chat whose store has no usable declaration.

    A present entry is named first. The overlay is deep-merged, so an unreadable
    file may hold the rest of that entry; it is then named as well.
    """
    unreadable = [
        name
        for name, flag in (
            ("config.json", getattr(config, "_base_unreadable", False)),
            ("config.local.json", getattr(config, "_overlay_unreadable", False)),
        )
        if flag
    ]
    files = " and ".join(unreadable)
    if store in getattr(config, "memory_stores", {}):
        remedy = (
            "its entry under memory_stores has no valid memory_version (1 or 2); "
            "correct that entry, or open a new chat"
        )
        if unreadable:
            remedy += f"; {files} could not be read and may hold the rest of that entry"
        return remedy
    if unreadable:
        return (
            f"{files} could not be read, so no memory store declared "
            f"there is available; fix {'those files' if len(unreadable) > 1 else 'that file'}"
        )
    return (
        "this chat's store is no longer declared; restore its entry under "
        "memory_stores in config.json or config.local.json, or open a new chat"
    )


_OPEN_A_NEW_CHAT_REMEDY = (
    "open a new chat with the same member (its memory is intact) or archive this one"
)


#: The two refusals an unreadable session record answers with. Fixed text,
#: like every reason here, because a caller shows it to the user unredacted.
_UNREADABLE_RECORD_REASON = "session record is unreadable"
_DAMAGED_RECORD_REASON = (
    "session record is unreadable (its first line is damaged); start a new chat "
    "(memory is intact) or archive this one"
)


def _unreadable_record_reason(log: Any, session_key: str) -> str:
    """The refusal reason for a session record that could not be read.

    A DAMAGED first line (bytes that are not JSON or not UTF-8) is told apart
    from a read that failed this once: no retry reads damaged bytes, so its
    reason names the step that works instead of reading as "try again". The
    refusal itself is unchanged -- the member binding and privacy mode the line
    held are unknowable, so nothing runs as an ordinary or Global chat in its
    place.
    """
    return _unreadable_reason_for(log.metadata_line_state(session_key))


def _unreadable_reason_for(line_state: str) -> str:
    """The refusal reason for a metadata line in *line_state* (not readable)."""
    return (
        _DAMAGED_RECORD_REASON if line_state == METADATA_LINE_CORRUPT else _UNREADABLE_RECORD_REASON
    )


def _missing_identity(remedy: str):
    from kiro_crew.memory_stores import MissingExecutionIdentity

    return MissingExecutionIdentity(
        "Execution memory is unavailable: session has no canonical member identity "
        f"(this chat predates 0.7.0.6 and lacks a member binding); {remedy}; "
        "Global was not used"
    )


def _legacy_store_remedy(store: str) -> str:
    """The step that actually works for a refused legacy record on *store*.

    A store the start-of-process migration attributed has an owner, so a new chat
    with that member resolves and the old chat's memory is reachable there. A
    store it could NOT attribute has no owner at all: a new chat with the member
    fails the same way this one does, so the remedy is the store repair the boot
    log and ``kirocrew doctor`` already name -- after which the next read of this
    very chat backfills it.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import LEGACY_MEMBER_STORE_REMEDY

    declaration = KiroCrewConfig.load().memory_stores.get(store)
    if getattr(declaration, "owner_member_id", ""):
        return _OPEN_A_NEW_CHAT_REMEDY
    return (
        "its memory store has no attributed owner, so to repair it "
        f"{LEGACY_MEMBER_STORE_REMEDY}, then restart and reopen this chat"
    )


class LegacyMemberAttributionRefused(ValueError):
    """One attribution step of :func:`attribute_legacy_member` did not hold.

    The message is the step's reason, phrased for no particular caller; each
    subclass names the step so a caller can keep its own wording and remedy.
    Failures raised by the resolvers the steps call (``UnknownMemoryStore``, a
    slug error) are NOT wrapped: they propagate as they always did, so each
    caller's handling of them is unchanged.
    """


class LegacyStoreHasNoOwner(LegacyMemberAttributionRefused):
    """The store's declaration carries no ``owner_member_id``."""


class LegacyStoreOwnerDeleted(LegacyMemberAttributionRefused):
    """No configured member carries the store's ``owner_member_id``."""


class LegacyOwnerNotNamed(LegacyMemberAttributionRefused):
    """The record names neither the owner's alias nor its id."""


class LegacyOwnerBoundElsewhere(LegacyMemberAttributionRefused):
    """The owner resolves to a store other than the one the record names."""


def attribute_legacy_member(
    config: Any, store: str, named: str, *, memory_mode: str = "persistent", app: str = ""
) -> ExecutionContext:
    """Attribute a pre-identity record on V2 *store* that names *named* to the store's owner.

    The ONE spelling of the attribution a 0.7.0.5 member record admits, shared
    by the chat backfill (:func:`_backfill_legacy_member_record`) and the
    schedule capture (``cron_service.identity.legacy_member_cron_execution``)
    so the two cannot drift. Nothing here guesses a member: the store's declared
    ``owner_member_id`` must be exactly one configured member
    (:func:`member_config_for_id`), *named* must be that member's alias or id,
    and the member must still resolve (:func:`resolve_member_execution`) to this
    very store. Each step that does not hold raises its own
    :class:`LegacyMemberAttributionRefused` subclass; what the resolvers raise
    propagates unwrapped. The caller has already decided *store* is a declared
    V2 store.
    """
    declaration = config.memory_stores.get(store)
    owner_member_id = getattr(declaration, "owner_member_id", "")
    if not isinstance(owner_member_id, str) or not owner_member_id:
        raise LegacyStoreHasNoOwner("the memory store has no attributed owner")
    if not any(
        getattr(member, "member_id", "") == owner_member_id for member in config.agents.values()
    ):
        # The store outlives a deleted member on purpose (its id stays reserved).
        raise LegacyStoreOwnerDeleted("the store's member was deleted")
    alias, _ = member_config_for_id(config, owner_member_id)
    if named not in (alias, owner_member_id):
        raise LegacyOwnerNotNamed("the record does not name the store's owner")
    execution = resolve_member_execution(config, alias, memory_mode=memory_mode, app=app)
    if execution.store.store_id != store:
        raise LegacyOwnerBoundElsewhere("the member is bound to another store")
    return execution


def _backfill_legacy_member_record(
    session_key: str, record: Mapping[str, Any], store: str
) -> ExecutionContext | None:
    """Derive and persist the carrier a pre-``execution_context`` member record lacks.

    0.7.0.5 wrote a member chat as ``{agent, memory_store}``. The start-of-process
    store migration (``migrate_legacy_member_stores``) gives the config and the V2
    store their identity but never touches session records, so without this every
    such chat is refused at the read above. This is the missing half of that
    backfill, done once at first read: the derived carrier is written into the
    record, and every later read decodes it like any other session.

    Nothing here guesses a member. The derivation is admitted only when the
    attribution is unambiguous and mirrors what the store migration itself
    required -- the five steps of :func:`attribute_legacy_member`: the store is a
    declared V2 store whose ``owner_member_id`` names exactly one configured
    member (`member_config_for_id`), that member resolves to this store
    (`resolve_member_execution`), and the record's own ``agent`` names that
    member by alias or by id. The record's own ``app`` attribution is
    carried into the carrier. A record with no ``agent``, an ``agent`` naming
    anyone else, a template pick, a store the migration could not attribute, a
    restricted mode or a malformed ``app`` is left untouched and the caller keeps
    refusing. None of these conditions widens who may reach the store: they are
    the same facts a fresh member selection resolves through.

    The write is a compare-and-set against the exact legacy shape that was read,
    not `bind_session_execution`, which would re-enter this read. The store came
    from the session's own record, so the result is never vouched: the migrated
    session is on the same footing as a member session after a restart and
    re-establishes own-store authority the same way, at a gate-verified admission.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.history import ConversationLog
    from kiro_crew.memory_stores import UnknownMemoryStore

    agent = record.get("agent")
    if not isinstance(agent, str) or not agent:
        return None
    # A name-only pick writes no ``agent_kind``; only an explicit template pick
    # says this was never a member session.
    if record.get("agent_kind") not in (None, "", "member"):
        return None
    mode = record.get("memory_mode", "persistent")
    if mode != "persistent":
        return None
    # The record's own app attribution travels with the derived carrier. An
    # app-owned member chat wrote ``app`` beside ``agent``, and ``/api/spawn`` reads
    # app identity only from the carrier, where an empty value skips the per-app
    # profile half of governance -- so dropping it here would widen what the
    # migrated session may do, not merely mislabel it.
    app = record.get("app", "")
    if app is None:
        app = ""
    if not isinstance(app, str):
        return None
    try:
        execution = attribute_legacy_member(
            KiroCrewConfig.load(), store, agent, memory_mode=mode, app=app
        )
    except (LegacyMemberAttributionRefused, UnknownMemoryStore):
        return None
    committed = ConversationLog().update_metadata_if(
        session_key,
        {
            EXECUTION_CONTEXT_KEY: execution.to_record(),
            "memory_store": execution.store.legacy_name,
            "memory_mode": execution.memory_mode,
        },
        lambda meta: EXECUTION_CONTEXT_KEY not in meta
        and meta.get("memory_store") == store
        and meta.get("agent") == agent
        and (meta.get("app") or "") == app,
    )
    if committed:
        logging.getLogger(__name__).info(
            "Backfilled the member binding of session %r from its store's declared owner",
            session_key,
        )
        return execution
    # Another reader committed first: its record is the authority, not this derivation.
    current, readable = ConversationLog().get_metadata_status(session_key)
    if not readable:
        raise _unavailable("session record is unreadable")
    return execution_from_record(current, required=False)


def _template_absence_proven(template_id: str, project: str | None) -> bool:
    """A fresh, complete read of the template scopes proves the name absent.

    Dispatch caches tolerate incomplete reads; a permanent namespace rewrite
    cannot. Keep this proof local so resolver warm-ups cannot replace it.
    """
    from kiro_crew.agent_discovery import (
        apple_double_sidecar,
        plain_markdown_document,
        read_agent_spec_strict,
    )
    from kiro_crew.agent_spec_format import is_markdown_spec, iter_agent_spec_files_strict
    from kiro_crew.config.paths import kiro_agents_dir, project_agents_dir
    from kiro_crew.security import is_sensitive_path

    directories = [kiro_agents_dir()]
    if project:
        directories.append(project_agents_dir(project))
    for directory in directories:
        if is_sensitive_path(str(directory)):
            return False
        try:
            files = iter_agent_spec_files_strict(directory)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        for path in files:
            try:
                spec = read_agent_spec_strict(
                    path, operation="repair_session_execution", source="unknown"
                )
            except ValueError:
                if apple_double_sidecar(path) or (
                    is_markdown_spec(path) and plain_markdown_document(path)
                ):
                    continue
                return False
            except OSError:
                return False
            if isinstance(spec, dict):
                name = spec.get("name")
                if (name if isinstance(name, str) and name else path.stem) == template_id:
                    return False
    return True


def _repair_alias_template_carrier(
    session_key: str,
    record: Mapping[str, Any],
    carrier: ExecutionContext,
    active_project: str | None,
) -> ExecutionContext | None:
    """Rebind a fork only when its parent proves the intended namespace.

    A fork of a carrier-less member chat can carry the parent's alias in
    ``template_id``. kiro-cli is then asked for a template that does not exist
    and the child cannot run a turn, and the read above keeps answering from
    that carrier because it decodes, so the child stays frozen.

    The child's carrier alone is not enough evidence: a deliberately
    template-stamped parent yields the same child carrier, and a fork can reach
    this read without the parent's ``agent_kind`` on the child. The durable
    ``forked_from`` link is therefore the authority. Repair only while that
    parent is still readable, carries no execution carrier, names the same
    agent, and is not explicitly stamped ``template``. A missing ``agent_kind``
    is a member selection under ``_resolve_agent_selection`` when the name is a
    configured alias, the same rule the parent's own turns and the fork path
    apply.

    The alias must resolve to the store already named by the child, and V2 is
    refused rather than opened from inferred identity. Restricted records are
    also left alone. Every failed proof returns ``None`` and preserves the
    stored carrier. The successful write is a compare-and-set against both the
    carrier and the parent link, not ``bind_session_execution``, which would
    re-enter this read.
    """
    from kiro_crew.config.loader import KiroCrewConfig, resolve_agent_identity
    from kiro_crew.config.loader_snapshots import _materialized_kiro_agent
    from kiro_crew.history import ConversationLog
    from kiro_crew.memory_stores import UnknownMemoryStore
    from kiro_crew.session_agent_selection import _source_of_view

    if carrier.selection_kind != "template" or carrier.selection_name:
        return None
    if carrier.member_id is not None or not carrier.template_id:
        return None
    if (
        carrier.memory_mode != "persistent"
        or record.get("memory_mode", "persistent") != "persistent"
    ):
        return None
    agent = record.get("agent")
    if not isinstance(agent, str) or not agent:
        return None
    if _source_of_view(agent) != carrier.template_id:
        return None
    # Template discovery only reads caches on the event loop. A cache miss is
    # not proof that no same-named template exists, so defer the repair until
    # an off-loop read can check the user and project agent directories.
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return None
    parent_key = record.get("forked_from")
    if not isinstance(parent_key, str) or not parent_key:
        return None
    parent, readable = ConversationLog().get_metadata_status(parent_key)
    if not readable:
        return None
    if parent.get("agent_kind") == "template":
        return None
    parent_agent = parent.get("agent")
    if not isinstance(parent_agent, str) or _source_of_view(parent_agent) != carrier.template_id:
        return None
    try:
        if execution_from_record(parent, required=False) is not None:
            return None
    except ValueError:
        return None
    project = record.get("project")
    if project is not None and not isinstance(project, str):
        return None
    project_dir = project or None
    if (active_project or None) != project_dir:
        return None
    config = KiroCrewConfig.load()
    alias = resolve_agent_identity(config, carrier.template_id)[0]
    if not alias:
        return None
    # A name that also names a materialized kiro-cli template in the record's
    # project scope is ambiguous: a legitimate template fork of it writes the
    # same carrier and the same unstamped parent, so the alias lookup alone does
    # not prove the original selection was the member. Leave such a carrier
    # untouched rather than swap a valid template chat onto the member.
    if _materialized_kiro_agent(carrier.template_id, project_dir):
        return None
    if not _template_absence_proven(carrier.template_id, project_dir):
        return None
    try:
        repaired = resolve_member_execution(
            config,
            alias,
            memory_mode=carrier.memory_mode,
            app=carrier.app,
            validate_memory_files=False,
        )
    except UnknownMemoryStore:
        return None
    if repaired.store.store_id != carrier.store.store_id:
        return None
    # An explicit refusal, not an accident of store naming: a V2 crewmate's
    # private memory is never opened by a read that only inferred the identity.
    if getattr(config.memory_stores.get(repaired.store.store_id), "memory_version", 1) == 2:
        return None
    committed = ConversationLog().update_metadata_if(
        session_key,
        {EXECUTION_CONTEXT_KEY: repaired.to_record()},
        lambda meta: _carrier_still(meta, carrier)
        and meta.get("agent") == agent
        and meta.get("forked_from") == parent_key
        and meta.get("project") == project
        and meta.get("memory_mode", "persistent") == record.get("memory_mode", "persistent"),
    )
    if committed:
        logging.getLogger(__name__).info(
            "Rebound session %r from an alias stamped as a template id to crewmate %r",
            session_key,
            alias,
        )
        return repaired
    # Another reader committed first: its record is the authority, not this one.
    current, readable = ConversationLog().get_metadata_status(session_key)
    if not readable:
        raise _unavailable("session record is unreadable")
    current_execution = execution_from_record(current, required=False)
    if current_execution is not None:
        return current_execution.with_mode(canonical_memory_mode(current.get("memory_mode")))
    return None


def capture_session_execution(session_key: str, *, template_id: str = "") -> ExecutionContext:
    """Capture an existing carrier, or an explicitly ordinary V1 session."""
    existing = read_session_execution(session_key)
    if existing is not None:
        return existing
    from kiro_crew.history import ConversationLog

    metadata, readable = (
        ConversationLog().get_metadata_status(session_key) if session_key else ({}, True)
    )
    if not readable:
        raise _unavailable("session metadata is unreadable")
    mode = metadata.get("memory_mode", "persistent")
    store = metadata.get("memory_store", "")
    if not isinstance(store, str):
        raise _unavailable("invalid V1 store")
    if store and store != "default":
        return execution_for_store(store, memory_mode=mode, template_id=template_id)
    return ExecutionContext(None, MemoryStoreRef("default"), "template", template_id, mode)


def _carrier_still(meta: Mapping[str, Any], expected: ExecutionContext | None) -> bool:
    """Whether the carrier stored in *meta* still decodes to *expected*.

    *expected* is a DECODED record, and the decoder re-reads a record bound to a
    pruned synced crewmate as its template (:func:`adopt_removed_synced_crewmate`).
    Its ``to_record()`` therefore differs from the bytes still on disk, and a
    compare-and-set of one against the other refuses every such session as
    concurrently changed. So the stored side is decoded the same way: two values
    of one kind. Identical bytes are answered first, without the decode. A
    stored carrier that does not decode, or decodes to anything else, is a
    change.
    """
    payload = meta.get(EXECUTION_CONTEXT_KEY)
    if expected is None:
        return payload is None
    if payload == expected.to_record():
        return True
    try:
        return execution_from_record(meta) == expected
    except ValueError:
        return False


def bind_session_execution(
    session_key: str,
    execution: ExecutionContext,
    *,
    replace_existing: bool = False,
    expected: ExecutionContext | None | object = ...,
    vouch: bool = False,
    created_at: str = "",
    unless_bound: bool = False,
) -> None:
    """Publish inside the session's own record, preserving concurrent identity.

    ``created_at`` is the chat's own creation time. It is written only when this
    write creates the record's line (judged under the write's lock), so a new chat
    keeps one creation time and an existing line keeps its own, or its lack of one.

    ``vouch=True`` additionally claims own-store authority for the published
    identity, and ONLY a caller whose store was established independently of the
    session's own record may pass it. The vouched map is one of the two sources the
    own-store admission requires to agree, so vouching an execution whose store was
    taken from that record collapses both sources into one value the session
    controls -- the forgery the agreement requirement exists to refuse.

    The default is False because the consequences are asymmetric: a caller that
    should have vouched and did not loses a capability loudly, at a refused
    dispatch, while one that vouches a record-derived store grants access to
    another member's private memory silently. ``test_every_binder_declares_whether
    _it_vouches`` enumerates the call sites so a new binder has to answer this
    question rather than inherit an answer.

    Vouching does not withdraw an existing entry: a legitimate template switch
    republishes the store the owner already established, so leaving that entry keeps
    the capability while a forged store still disagrees with it.

    The metadata line's canonical ``memory_mode`` is also a ratchet: when no
    execution carrier exists, it is folded into the candidate before this function
    chooses a publication branch. A persistent replacement of a restricted record
    therefore takes the live-only restricted branch and writes no store identity.

    ``unless_bound=True`` skips the persistent merge when line 0 already holds every
    field it would write, after every check this bind makes. It runs none of the merge's
    row checks, so a bare ``\\r`` row stays as it is until a write rewrites the file,
    and a chat with a row that is not UTF-8 keeps its file. A metadata read finds the
    chat's last state line through ``history_state_places``, which searches the whole
    file once when the file does not match its note, as after a replacement without
    ``history_state_places.replaced``. A plain chat's turn reads the record without the
    lock first, in its admission and at the start of this bind
    (``read_session_execution``), so that search falls on the skip's read under the
    lock only when the mismatch arises between this bind's own read and the lock. Only
    a plain chat's turn, which binds on every admission, passes it; every other caller
    keeps the merge's row checks.
    """
    from kiro_crew.history import ConversationLog

    if not session_key:
        raise _unavailable("missing session")
    log = ConversationLog()
    current = read_session_execution(session_key)
    if expected is not ... and current != expected:
        raise _unavailable("session changed during admission")
    metadata: dict[str, Any] | None = None
    if current is not None:
        execution = execution.with_mode(current.memory_mode)
    if current is not None and not replace_existing:
        if replace(current, memory_mode=execution.memory_mode) != execution:
            raise _unavailable("session already belongs to another execution")
    if session_key.startswith("subagent:"):
        from kiro_crew.subagent_persistence import update_execution_context

        update_execution_context(session_key.split(":", 1)[1], execution, expected=current)
        return
    if current is None:
        metadata, readable = log.get_metadata_status(session_key)
        if not readable:
            raise _unavailable("session record is unreadable")
        retained_mode = stricter_memory_mode(
            canonical_memory_mode(metadata.get("memory_mode")), execution.memory_mode
        )
        if retained_mode != execution.memory_mode:
            execution = execution.with_mode(retained_mode)
    if execution.memory_mode != "persistent":
        if metadata is None:
            metadata, readable = log.get_metadata_status(session_key)
            if not readable:
                raise _unavailable("session record is unreadable")
        durable = execution_from_record(metadata, required=False)
        if durable is not None:
            # Only retained identity/mode metadata is tightened. Never write a
            # new restricted selection or body merely to keep routing alive.
            retained = durable.with_mode(execution.memory_mode)
            if retained != durable and not log.update_metadata_if(
                session_key,
                {EXECUTION_CONTEXT_KEY: retained.to_record(), "memory_mode": retained.memory_mode},
                lambda meta: _carrier_still(meta, durable),
            ):
                raise _unavailable("session changed during privacy tightening")
        elif metadata:
            retained_mode = stricter_memory_mode(
                canonical_memory_mode(metadata.get("memory_mode")), execution.memory_mode
            )
            if not log.update_metadata_if(
                session_key,
                {"memory_mode": retained_mode},
                lambda meta: meta == metadata,
            ):
                raise _unavailable("session changed during privacy tightening")
        with _EXECUTION_LOCK:
            latest = _LIVE_EXECUTIONS.get(_live_key(session_key))
            if latest is not None and latest != current:
                raise _unavailable("session changed during admission")
            _LIVE_EXECUTIONS[_live_key(session_key)] = execution
            # A session that has just become restricted stops being vouched for.
            # Nothing downstream would admit it anyway, since a restricted caller
            # is refused before the store question is reached, but leaving a
            # persistent-era entry behind would leave this map disagreeing with
            # the record it exists to corroborate.
            _withdraw_vouched(_live_key(session_key))
        from kiro_crew._durable_vouch import forget_durable_vouch

        forget_durable_vouch(session_key)
        return
    fields = {
        EXECUTION_CONTEXT_KEY: execution.to_record(),
        "memory_store": execution.store.legacy_name,
        "memory_mode": execution.memory_mode,
    }

    def still(meta: Mapping[str, Any]) -> bool:
        # Only when this write creates the record's line: a legacy line without
        # one keeps its first-message fallback, and a later writer's line its time.
        if created_at and metadata is not None and not meta:
            fields["created_at"] = created_at
        else:
            fields.pop("created_at", None)
        # A line that names no store already says ``""``: writing the key, which the
        # next slot save drops again, would copy the whole transcript every turn.
        fields["memory_store"] = execution.store.legacy_name
        if not (fields["memory_store"] or meta.get("memory_store")):
            del fields["memory_store"]
        return _carrier_still(meta, current)

    bound = False
    if unless_bound:
        # Under the lock the merge's compare-and-set takes, so a binding committed
        # just before this read lands before it.
        with log._locked(session_key):
            line, readable = log.get_metadata_status(session_key)
        # ``still`` first: it sets this line's creation-time and empty-store entries.
        bound = (
            readable
            and still(line)
            and all(
                name in line and json.dumps(line[name]) == json.dumps(value)
                for name, value in fields.items()
            )
        )
    if not bound and not log.update_metadata_if(session_key, fields, still):
        raise _unavailable("session changed during admission")
    # Vouch for what was just committed, AFTER the compare-and-set above, so this
    # process never vouches for an identity the durable record does not carry.
    #
    # Only when the store was independently established. A caller that rebuilt this
    # execution from the session's own record carries a store the session itself
    # chose, and vouching it would make the admission's two sources -- the durable
    # record and this map -- one value instead of two.
    #
    # No compare-and-set of its own, unlike the restricted branch above, and the
    # asymmetry is deliberate: that branch has no durable CAS to lean on, while
    # this path is already serialised by the one that just succeeded. Two
    # concurrent persistent admissions read the same `current`, so the loser's CAS
    # fails and it raises above without ever reaching this line. The winner
    # therefore owns the vouched entry.
    if vouch and execution.member_id:
        with _EXECUTION_LOCK:
            _vouch(_live_key(session_key), execution)
            held = _VOUCHED_EXECUTIONS.get(_live_key(session_key)) == execution
        if held:
            # The restart-surviving copy, written only when the in-memory vouch
            # took, so the two never disagree about what was committed.
            from kiro_crew._durable_vouch import record_durable_vouch

            record = execution.to_record()
            record_durable_vouch(session_key, record)
            # The write ran outside the lock, so a withdrawal may have landed
            # between the vouch and the file (its forget then found nothing to
            # remove). Re-check and take the file back if the vouch is gone.
            with _EXECUTION_LOCK:
                still_held = _VOUCHED_EXECUTIONS.get(_live_key(session_key)) == execution
            if not still_held:
                from kiro_crew._durable_vouch import forget_durable_vouch

                forget_durable_vouch(session_key, only_if=record)
    # A member-less execution is NOT vouched even when the caller asks. The own-store
    # admission identifies the caller by ``member_id`` and refuses before the store
    # question when there is none, so such an entry could never be admitted -- it
    # would only occupy a slot in a capped map and invite a later reader to treat
    # "vouched" as meaning more than it does. The template branch of
    # ``record_agent_selection`` reaches here with ``member_id=None`` whenever no
    # prior member is recorded, so this is a live shape, not a defensive one.


def restore_live_session_execution(session_key: str, prior, published) -> bool:
    """CAS rollback a restricted admission; False means use the durable owner."""
    from kiro_crew._durable_vouch import forget_durable_vouch

    # Same compare-and-set as the in-memory withdrawal below, and for the same
    # reason: a restart-surviving copy of an abandoned vouch would let the
    # gate-verified re-vouch restore it.
    forget_durable_vouch(session_key, only_if=published)
    with _EXECUTION_LOCK:
        key = _live_key(session_key)
        # The vouched entry rolls back on its OWN terms, before and regardless of
        # what the live carrier says. A persistent session has no live carrier, so
        # the `current is None` return below would otherwise leave this process
        # still vouching for an identity the rollback has just abandoned -- and a
        # session that can rewrite its own record could then move that record back
        # to the abandoned store and re-establish agreement, which is exactly the
        # forgery the agreement requirement exists to refuse.
        #
        # Same compare-and-set shape as the carrier: only withdraw what THIS
        # admission published, so a newer identity is never erased.
        vouched = _VOUCHED_EXECUTIONS.get(key)
        if vouched is not None and vouched.to_record() == published:
            # WITHDRAW, never restore. Re-vouching `prior` would manufacture
            # authority this process cannot verify: `prior` is the record the
            # SESSION writes, the publication above already overwrote whatever
            # entry existed before it, and nothing reachable here tells a prior
            # that WAS legitimately vouched from a forged one that never was. So
            # restoring it would let a publish-then-rollback hand a forged store
            # the vouched half of the agreement -- the same forgery this map
            # exists to refuse, and the one the paragraph above describes.
            #
            # Dropping it defers own-store dispatch until a gate-verified admission
            # re-vouches the session. That is the fail-closed direction and the
            # recovery the spec already documents.
            _withdraw_vouched(key)
        current = _LIVE_EXECUTIONS.get(key)
        if current is None:
            return False
        if current.to_record() == published:
            if prior is None:
                _LIVE_EXECUTIONS.pop(key, None)
            else:
                previous = execution_from_record({EXECUTION_CONTEXT_KEY: prior})
                _LIVE_EXECUTIONS[key] = previous.with_mode(current.memory_mode)
        return True
