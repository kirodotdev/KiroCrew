"""What a watch can look at: the source contract and its registry.

A source answers one question, "what is there now?", as :class:`WatchItem` rows. It keeps
no state of its own: what it needs to remember goes into the opaque ``cursor`` it returns,
which the engine stores with the watch and gives back on the next poll. Which items are
news is the engine's to decide (:mod:`.engine`).

An edition adds a source with :func:`register_watch_source`, once per process, when it
composes its platform. That loads no built-in source: those load when a source is first
looked up. A source may also have a ``choices`` attribute, ``{field name: (value, ...)}``, so the
dashboard draws a list for that field; the values are still checked by ``validate``.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

#: Why a poll failed. ``auth`` needs the owner (a sign-in, a permission) and so does
#: ``setup`` (a program the source runs is missing or cannot run); ``unavailable`` and ``rate_limited`` pass by themselves. ``webhooks_off`` answers only a check the owner
#: asks for while the switch is off.
ERROR_CODES = frozenset(
    {"auth", "setup", "not_found", "rate_limited", "unavailable", "invalid", "webhooks_off"}
)

#: Governance reads the caller from this key: a poll is an unattended run, as a cron is.
SESSION_KEY = "cron:event-watch"

_KIND_RE = re.compile(r"[a-z][a-z0-9_]{1,63}")


@dataclass(frozen=True)
class WatchItem:
    """One thing a source found. *title* is other people's text: data, never a comment body.

    The pair (*id*, *version*) says whether it is news, so *version* must change when the
    item changes in a way worth waking for, and only then.
    """

    id: str
    version: str
    title: str
    url: str = ""
    status: str = ""


@dataclass(frozen=True)
class WatchField:
    """One setting of a source, as the owner fills it in."""

    name: str
    label: str
    required: bool = True
    help: str = ""


@dataclass(frozen=True)
class PollResult:
    items: tuple[WatchItem, ...]
    #: Opaque to the engine, stored per watch and given back on the next poll.
    cursor: str = ""
    #: A first poll that could not record all there is, so the first change to an item it
    #: left out is recorded and wakes nobody.
    partial: bool = False


class WatchError(Exception):
    """A poll or a setting that failed; the message is shown to the owner."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code if code in ERROR_CODES else "unavailable"


@runtime_checkable
class WatchSource(Protocol):
    kind: str
    label: str
    fields: tuple[WatchField, ...]
    min_interval_seconds: int

    def validate(self, params: dict[str, str]) -> dict[str, str]:
        """*params* as they will be stored, or ``WatchError("invalid")``."""
        ...

    async def poll(self, params: dict[str, str], cursor: str) -> PollResult: ...


_SOURCES: dict[str, WatchSource] = {}  # process-cache-ok: stateless sources, no per-test data
_builtins_loaded = False
_builtins_lock = threading.Lock()
#: The kinds :func:`_load_builtins` adds, so a taken one is refused before they load.
BUILTIN_KINDS = ("github", "gitlab", "mcp_tool", "command", "file")


def register_watch_source(source: WatchSource) -> None:
    """Add *source*. Raises ``ValueError`` for a malformed or taken ``kind``.

    Every process of an edition calls this, most of which never run a watch, so it
    imports none of the built-in sources.
    """
    if getattr(source, "kind", None) in BUILTIN_KINDS:
        raise ValueError(f"watch source {source.kind!r} is built in")
    _add(source)


def _add(source: WatchSource) -> None:
    kind = getattr(source, "kind", None)
    if not isinstance(kind, str) or _KIND_RE.fullmatch(kind) is None:
        raise ValueError(f"watch source kind {kind!r} must be lowercase snake_case")
    if not callable(getattr(source, "poll", None)) or not callable(
        getattr(source, "validate", None)
    ):
        raise ValueError(f"watch source {kind!r} needs validate and poll")
    if kind in _SOURCES:
        raise ValueError(f"watch source {kind!r} is already registered")
    _SOURCES[kind] = source


def _load_builtins() -> None:
    """Register the built-in sources, on first use: nothing here runs at gateway boot."""
    global _builtins_loaded
    if _builtins_loaded:
        return
    from kiro_crew.event_watch import forges, local_sources, mcp_source

    # Two requests may be the first at once, each on a thread of its own.
    with _builtins_lock:
        if _builtins_loaded:
            return
        for source in (
            forges.GitHubSource(),
            forges.GitLabSource(),
            mcp_source.McpToolSource(),
            local_sources.CommandSource(),
            local_sources.FileSource(),
        ):
            _add(source)
        _builtins_loaded = True


def watch_source(kind: str) -> WatchSource | None:
    """The source called *kind*, or None in a build that has none of that name."""
    _load_builtins()
    return _SOURCES.get(kind)


def watch_sources() -> tuple[WatchSource, ...]:
    """Every source, the built-in ones first."""
    _load_builtins()
    return tuple(sorted(_SOURCES.values(), key=lambda source: source.kind not in BUILTIN_KINDS))


def required_text(params: dict[str, str], fields: tuple[WatchField, ...]) -> dict[str, str]:
    """*params* trimmed and held to *fields*: no unknown name, no missing required one."""
    known = {field.name for field in fields}
    unknown = sorted(set(params) - known)
    if unknown:
        raise WatchError("invalid", f"unknown setting: {unknown[0]}")
    clean = {name: str(value).strip() for name, value in params.items()}
    for field in fields:
        if field.required and not clean.get(field.name):
            raise WatchError("invalid", f"{field.label} is required")
    return {name: value for name, value in clean.items() if value}
