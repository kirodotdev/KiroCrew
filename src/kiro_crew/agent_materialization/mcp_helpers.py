"""Which ``headersHelper`` a rebuilt agent-spec entry runs.

A url entry's ``headersHelper`` is the command whose stdout signs requests to that
url (the KAS header bridge runs it). It belongs to the declaration that supplied
the url, so a rebuild moves it with the url and never pairs it with another one.
:func:`update_from_store` is called by ``mcp_sources.merge_mcp_sources`` for each
store declaration, and :func:`reconcile_edition_helper` by it and by
``agent._refresh_dynamic_fields`` for an edition's own servers.
"""

from __future__ import annotations

import copy
from collections.abc import Collection, Mapping
from typing import Any

#: The launch keys a store-only declaration owns: one it no longer names is dropped.
STORE_LAUNCH_KEYS = frozenset({"command", "args", "env", "url", "headers", "headersHelper"})


def reconcile_edition_helper(
    entry: dict, shipped: Mapping[str, Any], *, own_helper: bool, url: Any = None
) -> None:
    """Give an edition server's *entry* the ``headersHelper`` its effective url earns.

    The effective url is *url* when given (the one the entry is about to take),
    else the entry's own. Unless the user's own store declaration names one
    (*own_helper*), the entry at
    the edition's url runs the edition's current helper (a newly shipped one
    included, a retired one removed) and at any other url (a store override the spec
    kept) runs none.

    The helper is part of the edition's invocation, as its ``command`` and ``args``
    are (``agent._refresh_dynamic_fields`` rewrites those on every entry, forks
    included): a fork's spec follows the edition's current helper the same way, so a
    replaced or retired one never lingers. A different helper for an edition server
    is declared in the store (*own_helper*), which the default spec's rebuild
    re-applies; a fork runs the edition's, as it does the edition's command.
    """
    if own_helper or not isinstance(shipped, Mapping):
        return
    helper = shipped.get("headersHelper")
    if (entry.get("url") if url is None else url) == shipped.get("url") and helper is not None:
        entry["headersHelper"] = copy.deepcopy(helper)
    else:
        entry.pop("headersHelper", None)


def update_from_store(
    entry: dict,
    own: Mapping[str, Any],
    name: str,
    edition_servers: Mapping[str, Any],
    edition_names: Collection[str],
) -> None:
    """Apply the store's *own* fields to *entry* (a private copy: globals were copied in
    before), its helper paired with its url first.

    For an edition server, :func:`reconcile_edition_helper` at the url the entry is
    about to take. For any other server, a store url that replaces the entry's drops
    the old url's helper unless the store names its own.
    """
    own_helper = "headersHelper" in own
    if name in edition_names:
        url = own.get("url", entry.get("url"))
        reconcile_edition_helper(entry, edition_servers[name], own_helper=own_helper, url=url)
    elif "url" in own and own["url"] != entry.get("url") and not own_helper:
        entry.pop("headersHelper", None)
    entry.update(own)
