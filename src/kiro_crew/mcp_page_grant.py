"""When an MCP page switch may write a server's whole-server grant, and dropping one.

The MCP page's enable paths (``dashboard.handlers.mcp_agent_sync``) grant a server
under the alias its row's name maps to. A grant is written only onto the row's own
copy: the entry the same enable copies in from the row's config key, or an earlier
copy of it that still launches the same server. Anything else is mounted without
one, so its tools ask until the next rebuild decides.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_cleanup import NOT_LAUNCH_KEYS
from kiro_crew.mcp_provenance import (
    COPIED_KEY,
    DERIVED_KEY,
    MARKER_KEY,
    MISSING_KEY,
    SOURCE_KEY,
    WITHHELD_KEY,
)
from kiro_crew.mcp_utils import KIRO_OAUTH_KEY, mcp_server_alias, without_mcp_refs


def row_maps_to_one_mount(name: str, mounts: Any, global_servers: Any, store: Any) -> bool:
    """Whether the grant for row *name* lands on the row's own copy of its server.

    Yes only when both config files (the person's global *global_servers* and the
    dashboard *store*) were read (``None`` is a failed read),
    exactly one key of them maps to the alias, a per-tool or mute stub included (the
    rebuild reconciles a stub's values onto the same mount), at least one file holding
    it installs a server, and every file installing it declares the same server
    (:func:`_one_launch`). No other key holding a ``/`` may map into the alias's
    ``<base>-<n>`` family (either way round): key normalization gives such a key the
    lowest free ``<base>-<n>`` (``mcp_aliases._is_alias_family``), so which mount is
    whose is not recoverable. A slash-free key is never renamed, so ``notes`` beside
    ``notes-2`` is two rows, each with its own mount. No name that Kiro Crew, the
    edition or a provider global supplies may map to the alias or, holding a ``/``,
    into that family (:func:`_names_supplied_elsewhere`). The mount under the alias
    must then be absent (this enable copies the entry in) or the row's own copy of it:
    no app or provenance stamp, and the same server by the same :func:`_one_launch`
    test. A ``null`` or any other mount gets nothing.
    """
    from kiro_crew.agent import _is_alias_family  # the materialization's facade
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server

    alias = mcp_server_alias(name)
    scopes = (global_servers, store)
    if any(scope is None for scope in scopes) or not isinstance(mounts, dict):
        return False
    keyed = [
        (k, v)
        for scope in scopes
        if isinstance(scope, dict)
        for k, v in scope.items()
        if isinstance(k, str)
    ]
    if len({k for k, _ in keyed if mcp_server_alias(k) == alias}) != 1:
        return False
    own = [v for k, v in keyed if mcp_server_alias(k) == alias and mcp_entry_installs_server(v)]
    if not own:
        return False
    # A second file may hold a rendered copy (an Apply seeds one from the spec).
    first = own[0]
    if not all(_one_launch(v, first, alias) or _one_launch(first, v, alias) for v in own):
        return False
    elsewhere = _names_supplied_elsewhere()
    if elsewhere is None or any(mcp_server_alias(n) == alias for n in elsewhere):
        return False
    renamed = {
        mcp_server_alias(k)
        for k in (*(k for k, _ in keyed), *elsewhere)
        if "/" in k and mcp_server_alias(k) != alias
    }
    if any(_is_alias_family(o, alias) or _is_alias_family(alias, o) for o in renamed):
        return False
    if alias not in mounts:
        return True
    mounted = mounts[alias]
    if not isinstance(mounted, dict) or SOURCE_KEY in mounted or DERIVED_KEY in mounted:
        return False
    # The rebuild projects the operator's OAuth client only onto a store-owned row,
    # found as ``mcp_sources`` finds it: the mount's own key, else exactly one store
    # entry of that alias at the mount's url (its collision-family search is left out).
    managed = isinstance(store, dict) and (
        isinstance(store.get(alias), dict)
        or [
            isinstance(v, dict) and v.get("url") == mounted.get("url")
            for k, v in store.items()
            if isinstance(k, str) and mcp_server_alias(k) == alias
        ].count(True)
        == 1
    )
    return _one_launch(mounted, first, alias, mount=True, managed=managed)


def _names_supplied_elsewhere() -> set[str] | None:
    """The server names Kiro Crew itself, the edition or an edition's provider global
    supplies, or ``None`` when such a provider global could not be read.

    The rebuild gives such a name its supplier's launch (``mcp_sources.merge_mcp_sources``),
    so no mount under it is the row's own copy. With none of them, a mount that is no
    app's and launches the row's server is the row's own: Kiro Crew's stamped copy, or
    one a build from before the copy stamp wrote.
    """
    import kiro_crew.agent as agent
    from kiro_crew.agent import mcp_sources

    # Asked of the edition directly: the rebuild's own lookups answer "none" when it
    # fails, and an unanswered edition must withhold, never pass as one that supplies
    # nothing.
    try:
        tooling = agent.current_context().mcp_tooling
        edition = tooling.extra_mcp_servers() or {}
        globals_ = [scope.global_json for scope in tooling.extra_mcp_scopes()]
    except Exception:  # noqa: BLE001 -- any failure is an unanswered edition
        return None
    names = set(agent._MANAGED_MCP_SERVERS) | set(edition)
    for path in globals_:
        servers, answered = mcp_sources._load_scope(path)
        if not answered:
            return None
        names.update(k for k in servers if isinstance(k, str))
    return names


#: Keys the rebuild re-renders (resolved path, expanded home, ``emit_env``): these
#: alone may differ as written and still match through ``mcp_sources._same_launch``.
_RENDERED_KEYS = frozenset({"command", "args", "env"})

#: Keys that do not change which server starts, so they may differ: Kiro Crew's own
#: stamps, and the settings ``mcp_cleanup.NOT_LAUNCH_KEYS`` names (a timeout, the
#: mute, switched-off tools, ``autoApprove``), but for the app stamp, which says the
#: server is an app's. Every other key, a new or unknown one included, must match.
_BOOKKEEPING_KEYS = frozenset({COPIED_KEY, MARKER_KEY, MISSING_KEY, WITHHELD_KEY}) | (
    NOT_LAUNCH_KEYS - {SOURCE_KEY}
)


#: The rebuild's two OAuth spellings (``mcp_utils.kiro_oauth_wire_entry``): an entry
#: that states one fact in both carries two answers, and only one reaches kiro-cli.
_OAUTH_SPELLINGS = (("scopes", "oauthScopes"), ("clientId", "oauth"))


def _one_launch(
    rendered: Any, entry: Any, alias: str, *, mount: bool = False, managed: bool = False
) -> bool:
    """Whether *rendered* is the server *entry* declares, compared default-deny.

    Every key outside :data:`_BOOKKEEPING_KEYS` must match as written. Against a
    *mount* in the spelling the rebuild writes, the entry's OAuth hints are first
    put in that spelling (``mcp_utils.kiro_oauth_wire_entry``); a mount in the
    internal spelling is the enable's raw copy and is compared raw. Two config
    files are both put in that spelling. An entry
    holding both spellings of one hint matches nothing. The OAuth client the
    rebuild writes into a *managed* (store-owned) mount is left out
    (:func:`_without_projected_client`).
    Only :data:`_RENDERED_KEYS`
    may instead match as the rebuild renders them, by the test the rebuild itself
    uses to keep a rendering (``mcp_sources._same_launch``: the same program by its
    resolved path, ``args`` and ``env`` expanded). An entry that installs nothing
    never matches.
    """
    from kiro_crew.agent import mcp_sources
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server
    from kiro_crew.mcp_utils import kiro_oauth_wire_entry

    if not (isinstance(rendered, dict) and isinstance(entry, dict)):
        return False
    if not mcp_entry_installs_server(entry):
        return False
    for side in (rendered, entry):
        if any(k in side and w in side for k, w in _OAUTH_SPELLINGS):
            return False
    a, b = rendered, entry
    if not mount:
        # The two files may hold one server in both spellings: the store keeps the
        # page's ``scopes``/``clientId`` (``_clean_spec``), and an Apply copies the
        # rendered ``oauthScopes``/``oauth.clientId`` into the global.
        a = kiro_oauth_wire_entry(rendered, store_entry=None, server="")
        b = kiro_oauth_wire_entry(entry, store_entry=None, server="")
    elif not any(k in rendered for k, _ in _OAUTH_SPELLINGS):
        # A rebuilt mount holds the wire spelling, the one kiro-cli reads. A mount
        # with the internal spelling is the enable's own raw copy: compared raw,
        # it is exactly what this enable would copy in.
        b = kiro_oauth_wire_entry(entry, store_entry=None, server="")
    if mount and managed:
        a = _without_projected_client(a, b, alias)
    strict = (set(a) | set(b)) - _RENDERED_KEYS - _BOOKKEEPING_KEYS
    if any(a.get(k) != b.get(k) for k in strict):
        return False
    # The launch keys are read off *entry* itself: the OAuth spelling change above
    # touches none of them, and the launch never passes through the OAuth hints.
    if all(rendered.get(k) == entry.get(k) for k in _RENDERED_KEYS):
        return True
    return bool(mcp_sources._same_launch(rendered, entry, server=alias))


#: The ``oauth`` keys the rebuild writes from the operator's client record
#: (``connections.oauth_clients.apply_preregistered_oauth_client``).
_PROJECTED_CLIENT_KEYS = ("clientId", "clientSecret", "redirectUri")


def _without_projected_client(mounted: dict, entry: dict, alias: str) -> dict:
    """*mounted* without the OAuth client the rebuild itself wrote into it.

    The rebuild binds the operator's client to a pre-registered Connections server
    (``_apply_operator_oauth_client``) when the store owns the row, so the person's
    entry never holds it. Only when *entry* names no client of its own: a client it
    names must still match.
    """
    from kiro_crew.connections.oauth_clients import (
        projected_provider_for_server,
        strip_preregistered_oauth_client,
    )

    own = entry.get(KIRO_OAUTH_KEY)
    if "clientId" in entry or (
        isinstance(own, dict) and any(k in own for k in _PROJECTED_CLIENT_KEYS)
    ):
        return mounted
    if projected_provider_for_server(alias, mounted) is None:
        return mounted
    return strip_preregistered_oauth_client(mounted)


def strip_whole_server_grant(cfg: dict, alias: str) -> bool:
    """Drop the bare ``@alias`` from *cfg*'s ``allowedTools``, keeping per-tool grants."""
    granted = cfg.get("allowedTools")
    if not isinstance(granted, list):
        return False
    kept = without_mcp_refs(granted, (alias,), per_tool=False)
    if len(kept) == len(granted):
        return False
    granted[:] = kept
    return True
