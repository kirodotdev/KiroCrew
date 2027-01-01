"""The scopes a card's own ``mcp.json`` entry names, for the sign-in Kiro Crew runs.

:func:`entry_scopes` is what :mod:`kiro_crew.connections.crew_oauth` asks before it
builds a consent URL. It also tells a damaged config file that may hold the entry from
one whose damage is other servers'.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

#: The list an earlier registry had the Atlassian card write into its entry. Today's
#: endpoint refuses those scopes, so no sign-in could work with them. A list that
#: still works (GitHub's with ``public_repo``) is asked for as it stands: nothing says
#: whether the card or the user wrote it, and today's would be wider.
_RETIRED_CARD_SCOPES: dict[str, frozenset[str]] = {
    "atlassian": frozenset({"read:jira-work", "read:confluence-content.all", "offline_access"}),
}


def _own_scopes(slug: str, entry: Any) -> list[str] | None:
    """The scopes *entry* names instead of *slug*'s card's, else ``None``."""
    from kiro_crew.connections.crew_oauth import _registry_url_key  # circular import
    from kiro_crew.connections.registry import get_provider

    provider = get_provider(slug)
    url = entry.get("url") if isinstance(entry, dict) else None
    if provider is None or not isinstance(url, str):
        return None
    if _registry_url_key(url) != _registry_url_key(str(provider["mcp_url"])):
        return None
    return _own_list(slug, entry)


def _own_list(slug: str, entry: dict[str, Any]) -> list[str] | None:
    """*entry*'s scopes, or ``None`` for no list or one the card wrote; any address."""
    from kiro_crew.connections.registry import get_provider
    from kiro_crew.mcp_utils import kiro_entry_scopes

    provider = get_provider(slug)
    if provider is None:
        return None
    scopes = kiro_entry_scopes(entry, server=slug)
    card_wrote = (frozenset(provider["recommended_scopes"]), _RETIRED_CARD_SCOPES.get(slug))
    return scopes if scopes and frozenset(scopes) not in card_wrote else None


#: A JSON string that ends on its line, or a mark that shapes the document.
_JSON_TOKEN = re.compile(r'"(?:[^"\\\n]|\\.)*"|[{}\[\]:,]')


def _damaged_entry(path: Path, slug: str) -> str:
    """What the damaged MCP config at *path* says of an entry *slug*. Blocking.

    ``held``: it has one. ``none``: its server map is whole and has none, so the damage
    is elsewhere. ``cut``: the map has no end, so it may have had one. ``closed``: it
    does not open, by the reader discovery uses too.

    An entry is a key with an object as its value, at any depth, since a lost brace
    moves the entries after it; or a key the file ends on.
    """
    from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes
    from kiro_crew.user_json import loads_user_jsonc, strip_json_comments, wide_text_codec

    try:
        raw = safe_read_file_bytes(str(path))
    except BlockingIOError:
        # Another program is saving it: nothing to repair, and its entry is not known.
        return "cut"
    except (OSError, FileTooLargeError):
        raw = None
    if raw is None:
        return "closed"
    text = raw.decode(wide_text_codec(raw) or "utf-8", errors="replace")
    try:
        doc = loads_user_jsonc(text)
    except (ValueError, RecursionError):
        pass
    else:
        # Whole JSON that discovery skipped: it has no map of servers, or is repaired.
        servers = doc.get("mcpServers") if isinstance(doc, dict) else None
        return "held" if isinstance(servers, dict) and slug in servers else "none"
    tokens = _JSON_TOKEN.findall(strip_json_comments(text))
    name, map_depth, whole = f'"{slug}"', 0, False
    open_marks: list[str] = []
    for at, token in enumerate(tokens):
        after = tokens[at + 1 : at + 3]
        if token in ("{", "["):
            open_marks.append(token)
            if tokens[max(at - 2, 0) : at] == ['"mcpServers"', ":"] and not map_depth:
                map_depth = len(open_marks)
        elif token in ("}", "]"):
            whole = whole or (map_depth > 0 and len(open_marks) == map_depth)
            del open_marks[-1:]
        elif token == name and open_marks[-1:] == ["{"]:
            # A lost comma may come before a key, a lost colon after it; the last text of
            # a file is a key only where one can stand.
            opens = after[:1] == ["{"] or after == [":", "{"]
            if opens or (after in ([], [":"]) and tokens[at - 1] in ("{", ",")):
                return "held"
    return "none" if whole else "cut"


def entry_scopes(slug: str) -> list[str] | None:
    """The scopes *slug*'s ``mcp.json`` entry names instead of its card's. Blocking.

    ``None`` when the entry names none, is at another url, or holds only a list a
    card wrote: the sign-in then asks for what the registry and the provider say.

    A file that cannot be read and outranks the entry found may hold the entry that
    counts. ``config_unreadable`` names it when it has an entry for the server or does
    not open at all, or when it is cut short and the entry chats last got asks for
    something else than what was found. Otherwise the damage is other servers' and the
    sign-in goes on.
    """
    from kiro_crew.connections.crew_oauth import CrewOAuthError  # circular import
    from kiro_crew.mcp_discovery import (
        _extra_scope_sources,
        _load_agent_config,
        _load_mcp_json_by_source,
        _mcp_sources,
        _scope_priority,
    )
    from kiro_crew.mcp_discovery_server_info import SCOPE_KIROCREW
    from kiro_crew.mcp_utils import mcp_server_alias

    skipped: list[tuple[Path, str]] = []
    sources = _load_mcp_json_by_source(skipped)
    unread = {path for path, _reason in skipped}
    entry: Any = None
    outranking: list[Path] = []
    for scope in _scope_priority(sources):
        files = (*_mcp_sources(), *_extra_scope_sources())
        outranking += [path for path, held in files if held == scope and path in unread]
        here = sources.get(scope, {}).get(slug)
        if not isinstance(here, dict):
            continue
        if entry is not None:
            # The address of the one entry below. The list stays Kiro Crew's own, as the
            # rebuild reads it from the store entry (``kiro_oauth_wire_entry``).
            entry = {**entry, "url": here.get("url")}
            break
        entry = here
        # An empty url still replaces the one below; an empty command starts nothing.
        whole = scope != SCOPE_KIROCREW or "url" in entry or entry.get("command")
        if whole or _own_list(slug, entry) is None:
            break
    scopes = _own_scopes(slug, entry)
    said = {path: _damaged_entry(path, slug) for path in outranking}
    stops = [path for path in outranking if said[path] in ("held", "closed")]
    cut = [path for path in outranking if said[path] == "cut"]
    if cut and not stops:
        last = _load_agent_config().get("mcpServers", {}).get(mcp_server_alias(slug))
        if last is not None and set(_own_scopes(slug, last) or ()) != set(scopes or ()):
            stops = cut
    if stops:
        raise CrewOAuthError("config_unreadable", file=stops[0])
    return scopes
