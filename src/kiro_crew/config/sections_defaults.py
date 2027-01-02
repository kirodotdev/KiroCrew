"""How an omitted section key gets its value: ``SectionReader`` and the named defaults.

``SectionReader`` resolves a key a section omits, and a coercer's fallback, to the default
declared on the DTO field. The named defaults (``DEFAULT_MODEL``, ``DEFAULT_POOL_SIZE``, ...)
are the values a DTO field and a load fallback both read. Every other section owner sits
above this one.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from kiro_crew.config.fields import _declared_fields, field_default

logger = logging.getLogger("kiro_crew.config.loader")

_T = TypeVar("_T")
_ABSENT = object()
#: (DTO, key, stored value) of each bounded read logged as clamped since the last disk
#: read of the config files, which clears it. ``load()`` runs the builders on every call,
#: so a value warns once per read of the file, as its validation warnings do.
_REPORTED_CLAMPS: set[tuple[type, str, str]] = set()


class SectionReader:
    """Read one ``config.json`` section against its DTO's declared field defaults.

    The one rule it owns: a key the section OMITS resolves to the default declared on
    the DTO's field, and a coercer handed a value it cannot read falls back to that
    same default. A builder therefore states no default of its own. A second
    spelling of one default in a builder could drift from the field and answer the
    opposite value, silently, for exactly the installs whose ``config.json`` predates
    the key -- while a home with no config file builds the bare dataclass and gets the
    field's value.

    * A PRESENT key is returned as stored, ``None`` included: only absence takes the
      default.
    * A ``default_factory`` field yields a fresh value on every read, so a built
      section never shares a mutable default with another load.
    * A key that names no field of the DTO raises ``KeyError``: it has no default to
      fall back to.
    """

    __slots__ = ("_data", "_dto", "_fields")

    def __init__(self, dto: type, data: Mapping[str, Any]) -> None:
        self._data = data
        self._dto = dto
        self._fields = _declared_fields(dto)

    def default(self, key: str) -> Any:
        """The default declared on *key*'s field (a fresh one for a factory field)."""
        return field_default(self._dto, key)

    def get(self, key: str) -> Any:
        """The stored value of *key*, or its field's default when the section omits it."""
        if key not in self._fields:
            raise KeyError(key)
        value = self._data.get(key, _ABSENT)
        return self.default(key) if value is _ABSENT else value

    def read(
        self,
        key: str,
        coerce: Callable[..., _T],
        *bounds: Any,
        unclamped: Callable[..., Any] | None = None,
        **options: Any,
    ) -> _T:
        """``coerce(stored-or-default, default, *bounds, **options)`` for *key*.

        For the ``_safe_*`` coercer family, whose second argument is the fallback for
        a value they cannot read: the fallback is the field's default too. The extra
        arguments are the coercer's bounds, and a stored value they change is logged.
        A coercer that clamps on its own names *unclamped*, the same reading without
        its clamp, so a stored value its clamp changes is logged too.
        """
        default = self.default(key)
        stored = self._data.get(key, _ABSENT)
        value = default if stored is _ABSENT else stored
        result = coerce(value, default, *bounds, **options)
        plain = unclamped or (coerce if bounds or options else None)
        if plain is not None and stored is not _ABSENT and result != plain(value, default):
            _report_clamp(self._dto, key, value, result)
        return result


def _report_clamp(dto: type, key: str, stored: Any, used: Any) -> None:
    """Warn, once per disk read of the config files, that *stored* loads as *used*.

    The one wording of a clamp report, for ``SectionReader.read`` and for a value that
    is not a section key (an entry of a list) and so is clamped outside ``read``.
    """
    seen = (dto, key, repr(stored))
    if seen not in _REPORTED_CLAMPS:
        _REPORTED_CLAMPS.add(seen)
        logger.warning(
            "Config: %s.%s = %r is outside its allowed range; using %r",
            dto.__name__,
            key,
            stored,
            used,
        )


DEFAULT_MODEL = "auto"
DEFAULT_SESSION_TIMEOUT = 60 * 60
# ``session.harness_background_hold_secs``: how long after a harness launches
# background work the idle sweep and the RSS recycle still keep its session.
DEFAULT_HARNESS_BACKGROUND_HOLD_SECS = 3600
# Auto-compaction threshold, as a percentage of the context window. Named
# because two code paths need it — the dataclass field default (used only when
# there is no config file) and the dict-load fallback in ``load()`` (used when
# a config file omits the key). Restating the number in both lets them disagree
# with nothing on disk to show it, which is why ``pool_size`` is named the same
# way (``DEFAULT_POOL_SIZE``) rather than written twice.
DEFAULT_AUTOCOMPACT_PCT = 70.0
# Margin BELOW the configured compaction threshold at which the "context is
# getting large" warning fires. A margin rather than an absolute percentage
# because both consumers test compaction FIRST in an if/elif chain
# (``session.check_context_usage`` and the ``cli_chat`` REPL loop), so an
# absolute warn level at or above the configured threshold makes the warning arm
# unreachable and the early signal disappears for whoever did not change the
# default. Kept here rather than in either consumer so the two cannot drift.
#
# 10 points, so the warning carries one fixed meaning — "within 10 points of
# compaction" — whatever threshold the operator configures. Width is what makes
# the signal readable: at 20 the warning covers the top 20 of the 70 usable
# points on the default threshold and fires on every turn from half the context
# window onward, which is where an always-on warning stops being read.
# ``test_the_warning_stays_a_minority_of_the_usable_range`` holds the band under
# a quarter of the range so it cannot widen back into noise.
CONTEXT_WARN_MARGIN_PCT = 10.0
# session.pool_size — warm pool OFF by default. Each pooled slot is a full
# kiro-cli process plus every MCP stdio server and stub its agent spec spawns,
# which is hundreds of MB rather than one backend's ~109 MB (a slot carrying a
# typical operator's MCP set measured ~700 MB of macOS footprint, and the System
# page's memory breakdown shows the pool's live figure), and a non-zero value is
# also reserved out of the memory term that
# sizes the TaskRunner's auto parallel cap
# (subagent.compute_memory_sized_parallel_cap), so the cost is paid on every host
# whether or not the pool is ever claimed. Cold start is instead
# hidden by session.eager_spawn, which is on by default and pre-creates a slot's
# session behind user think-time.
#
# Read by BOTH the SessionConfig field default and load()'s file-parse fallback,
# because those are two independent paths to the same value: a home with no
# config.json takes the field default, and a config.json that omits the key takes
# the parse fallback. A literal in either place lets the two disagree, which is
# invisible on disk — this constant is the only place the value is written.
DEFAULT_POOL_SIZE = 0
# Per-session process-tree RSS ceiling (MiB) the cleanup watchdog recycles an
# idle session at; 0 disables it. An agent with six MCP servers measured ~1.4 GB
# of tree RSS thirteen seconds after start and workflow trees read 2.4-2.6 GB, so
# a 1536 ceiling recycles ordinary sessions after one heavy turn. 4096
# sits above those healthy sizes and still bounds a runaway tree, which with no
# ceiling at all grows until the host runs out of memory. A recycled session
# keeps its history and restarts on its next message. No fixed figure sits above
# every healthy tree: each local MCP server adds about 0.1 GB, so a fresh process
# with 57 of them reads 7 GB. A runtime the watchdog finds already over the
# ceiling is held at that footprint instead (``session_rss_rebound``).
DEFAULT_WATCHDOG_RSS_MAX_MB = 4096
# session.reconcile_max_kills — root candidates the runtime reconciler may signal
# the tree of in one pass. Defaults to the budget the arm ships with, so an
# unconfigured host keeps that budget; the field's ceiling equals that same
# value, which makes the knob purely SUBTRACTIVE -- it can withhold signals and
# cannot authorize any the product does not already authorize.
#
# Subtractive on purpose, because the value governs host-side signals and
# ``config.json`` is agent-writable and never passes the dashboard's write gate. A
# knob whose reachable range sat above the shipped default would let a write turn
# killing up; this one cannot.
#
# An operator needs to turn it DOWN because the arm's evidence of abandonment is
# "no record on this data home claims this pid", and that evidence is only as wide
# as the records one process can read. The agent slice is named from a hash of the
# config directory, so every install sharing a data home shares the slice, and a
# runtime whose owner is a different process is claimed only by records that
# process holds. Measured on such a host: 250-504 unowned pids per pass against 4
# genuine strays in 6.5 hours. Setting 0 takes the reading without the signal.
DEFAULT_RECONCILE_MAX_KILLS = 5
# session.compaction_method: which compaction the coordinator runs when the
# auto-compact threshold fires. ``native`` is the agent runtime's own in-place
# summarization (one model call over the whole window); ``soft`` recycles the
# session on purpose and seeds the successor from the transcript tail, no model
# call. The rotation needs a dashboard tab holding the transcript; when it cannot
# run, or would not free enough context, ``native`` runs. A name outside this
# tuple falls back to the default at load. Default is ``native``, so nothing
# changes for a config that never set the key.
COMPACTION_METHOD_NATIVE = "native"
COMPACTION_METHOD_SOFT = "soft"
COMPACTION_METHODS: tuple[str, ...] = (COMPACTION_METHOD_NATIVE, COMPACTION_METHOD_SOFT)
DEFAULT_COMPACTION_METHOD = COMPACTION_METHOD_NATIVE
# session.search_scan_window -- how many of the most recently changed transcripts
# a session search reads. The fold and snippet memos are
# capped in bytes, so the count bounds per-search I/O, not memory; this default
# keeps the default window of ordinary sessions inside the fold budget.
DEFAULT_SEARCH_SCAN_WINDOW = 2000
# session.max_per_creator -- how many live sessions one creator (a conductor, a
# Bot's own chat) may hold. What an install that never sets the key runs with, and
# what an unreadable value falls back to. Bounds: ``sections_limits``.
DEFAULT_MAX_PER_CREATOR = 50
#: What the runtime fabric reads when the owner stored no number: 256, so one conductor
#: can dispatch 100 workers at once. A session on a shared process costs megabytes,
#: and the 500-session ceiling still holds (``limits_off.unless_unshared``).
FABRIC_MAX_PER_CREATOR = 256
# agent.chat_runtime_sharing_max_sessions -- how many sessions one shared chat process
# serves.
DEFAULT_CHAT_RUNTIME_SHARING_MAX_SESSIONS = 10
#: What the runtime fabric reads when the owner stored no number.
FABRIC_CHAT_RUNTIME_SHARING_MAX_SESSIONS = 64
# agent.subagent_auto_max -- the auto sub-agent cap. Clamp: ``sections_limits``.
DEFAULT_SUBAGENT_AUTO_MAX = 32
#: What the runtime fabric reads when the owner stored no number: a fixed bound on
#: runaway fan-out, not a memory figure (the agent budget prices every start).
FABRIC_SUBAGENT_AUTO_MAX = 64
