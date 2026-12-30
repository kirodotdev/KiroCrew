"""The sources listing of :mod:`kiro_crew.events.mcp_source`: one server's entry and a page.

An owner of that module, which stays the import path: it reads the module's own names at
call time (``_facade()``), and a patch through it reaches the names defined here
(:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from types import ModuleType
from typing import Any, Optional

from kiro_crew.events.api import HEALTH_OK


def _facade() -> ModuleType:
    """The facade, read from ``sys.modules`` when called; it imports this module first."""
    return sys.modules["kiro_crew.events.mcp_source"]


#: A listing that was sent and not answered in time.
ASKED = object()


def event_names(listed: list[dict[str, Any]]) -> list[str]:
    """The names in *listed* a subscription can read (by poll or push), in the server's
    order, each once."""
    names: list[str] = []
    seen: set[str] = set()
    for entry in listed:
        name = _facade().listed_name(entry)
        if name is not None and name not in seen and _facade()._readable(entry):
            seen.add(name)
            names.append(name)
    return names


def _names_after(names: list[str], after: Optional[str]) -> Optional[list[str]]:
    """*names* past *after* (all of them with none); None when *after* is not among them."""
    if after is None:
        return names
    try:
        return names[names.index(after) + 1 :]
    except ValueError:
        return None


def enough_names(after: Optional[str]) -> Callable[[list[dict[str, Any]]], bool]:
    """Whether what a listing read so far holds more names past *after* than one entry
    shows, so reading on could add nothing to the entry."""

    def enough(listed: list[dict[str, Any]]) -> bool:
        rest = _names_after(event_names(listed), after)
        return rest is not None and len(rest) > _facade().NAMES_PER_SERVER

    return enough


def server_entry(
    server: str, listed: list[dict[str, Any]], whole: bool, after: Optional[str]
) -> dict[str, Any]:
    """One server's entry in a ``list(kind=sources)`` page. Pure.

    It shows at most :data:`NAMES_PER_SERVER` names past *after*, the event name this
    server's own continuation gave. When more remain, or the listing stopped before the
    server's end, ``events_next`` is the last name shown, and ``list(kind=sources, server,
    after=events_next)`` reads on from there. Nothing is left out without saying so: past
    what one listing reads (``FIND_PAGES_MAX`` pages of ``events/list``) the entry says
    ``more_events_unlisted``."""
    # ponytail: each continuation reads the server's events/list from its start again, up
    # to FIND_PAGES_MAX pages, the same pages describe and subscribe can find a name in;
    # past them the entry says more_events_unlisted.
    entry: dict[str, Any] = {"server": server, "health": HEALTH_OK, "events": []}
    rest = _names_after(event_names(listed), after)
    if rest is None:
        if whole:
            entry["note"] = "the event given as after is not listed now; ask without after"
        else:
            entry["more_events_unlisted"] = True
        return entry
    shown = rest[: _facade().NAMES_PER_SERVER]
    entry["events"] = shown
    if len(rest) > len(shown) or not whole:
        if shown:
            entry["events_next"] = shown[-1]
        else:
            entry["more_events_unlisted"] = True
    return entry


def sources_page(
    names: list[str],
    checks: dict[str, Optional[bool]],
    results: dict[str, Any],
    after: Optional[str],
) -> dict[str, Any]:
    """The only writer of server names in a ``list(kind=sources)`` page. Pure.

    *names* are this page's candidates in order; *checks* says per name whether both its
    checks came back yes (True), one said no (False), or one gave no answer (None);
    *results* holds a listing's entry (None: it turned out not to be this chat's), or
    :data:`ASKED` for one sent and not answered, and has no key for one never sent.

    Only a name whose checks were both yes is ever written, in an entry or in ``next``,
    and nothing on the page depends on any other name: a no, an error or a timeout leaves
    no entry, no note and no count, and only written entries count toward the page's
    size, so a server the chat may not see answers as one that does not exist. ``next``
    is the last name written (or the caller's own *after*)."""
    servers: list[dict[str, Any]] = []
    last, more = after, False
    shown = [name for name in names if checks.get(name) is True]
    for name in shown:
        if len(servers) == _facade().SERVERS_PER_PAGE or name not in results:
            more = True  # Not sent yet: it and the rest go to the next page.
            break
        result = results[name]
        if result is ASKED:
            servers.append(_facade()._unreachable(name, "did not answer in time"))
        elif result is not None:
            servers.append(result)
        else:
            continue
        last = name
    return {"servers": servers, "next": (last or "") if more else None}


def _cut(text: object, limit: int) -> str:
    text = text if isinstance(text, str) else ""
    return text if len(text) <= limit else text[: limit - 6] + " [cut]"


def _bounded_schema(schema: object) -> object:
    """The schema as the agent may read it: whole when it fits, else a note that says so."""
    try:
        size = len(json.dumps(schema, separators=(",", ":")))
    except (TypeError, ValueError):
        return {"note": "the server's inputSchema is not JSON"}
    if size <= _facade().SCHEMA_MAX_BYTES:
        return schema
    return {
        "note": f"the server's inputSchema is {size} bytes; only {_facade().SCHEMA_MAX_BYTES} are shown"
    }
