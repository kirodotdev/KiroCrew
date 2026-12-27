"""When an MCP page switch may write a server's whole-server grant, and dropping one.

The MCP page's enable paths (``dashboard.handlers.mcp_agent_sync``) grant a server
under the alias its row's name maps to. A grant is written only onto the row's own
copy: the entry the same enable copies in from the row's config key, or an earlier
copy of it that still launches the same server. Anything else is mounted without
one, so its tools ask until the next rebuild decides.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_provenance import (
    COPIED_KEY,
    DERIVED_KEY,
    MARKER_KEY,
    MISSING_KEY,
    SOURCE_KEY,
    WITHHELD_KEY,
)
from kiro_crew.mcp_utils import mcp_server_alias, without_mcp_refs


def row_maps_to_one_mount(name: str, mounts: Any, *scopes: Any) -> bool:
    """Whether the grant for row *name* lands on the row's own copy of its server.

    Yes only when every config file in *scopes* was read (``None`` is a failed read),
    exactly one key of them that installs a server (a per-tool or mute stub does
    not count) maps to the alias and every file holding it declares the same server
    (:func:`_one_launch`),
    and no other such config key or mount of the agent spec's *mounts* shares a
    ``<base>-<n>`` family with the alias (either way round). The mount under the alias
    must then be absent (this enable copies the entry in) or Kiro Crew's own copy of
    it: stamped :data:`~kiro_crew.mcp_provenance.COPIED_KEY`, carrying no app or
    provenance stamp, and the same server by the same :func:`_one_launch` test. A
    ``null`` or any other mount gets nothing.
    """
    from kiro_crew.agent import _is_alias_family  # the materialization's facade

    alias = mcp_server_alias(name)
    if any(scope is None for scope in scopes) or not isinstance(mounts, dict):
        return False
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server

    named = [
        (k, v)
        for scope in scopes
        if isinstance(scope, dict)
        for k, v in scope.items()
        if isinstance(k, str) and mcp_entry_installs_server(v)
    ]
    own = [(k, v) for k, v in named if mcp_server_alias(k) == alias]
    if len({k for k, _ in own}) != 1:
        return False
    # A second file may hold a rendered copy (an Apply seeds one from the spec).
    first = own[0][1]
    if not all(_one_launch(v, first, alias) or _one_launch(first, v, alias) for _, v in own):
        return False
    others = {mcp_server_alias(k) for k, _ in named} | set(mounts)
    if any(
        o != alias and (_is_alias_family(o, alias) or _is_alias_family(alias, o)) for o in others
    ):
        return False
    if alias not in mounts:
        return True
    mounted = mounts[alias]
    if not isinstance(mounted, dict):
        return False
    if mounted.get(COPIED_KEY) is not True or SOURCE_KEY in mounted or DERIVED_KEY in mounted:
        return False
    return _one_launch(mounted, first, alias, mount=True)


#: Keys the rebuild re-renders (resolved path, expanded home, ``emit_env``): these
#: alone may differ as written and still match through ``mcp_sources._same_launch``.
_RENDERED_KEYS = frozenset({"command", "args", "env"})

#: Keys that neither name the server nor widen what it may do, so they may differ.
#: Every other key, a new or unknown one included, must match as written.
_BOOKKEEPING_KEYS = frozenset(
    {
        COPIED_KEY,  # Kiro Crew's own copy stamp; the mount check reads it itself
        MARKER_KEY,  # Kiro Crew's ownership marker, dropped when the entry is copied
        MISSING_KEY,  # a mute stamp: the server is not started
        WITHHELD_KEY,  # a mute stamp: the server is not started
        "disabled",  # the switch's mute: whether it starts, not what starts
        "disabledTools",  # only takes tools away, never adds one
    }
)


#: The rebuild's two OAuth spellings (``mcp_utils.kiro_oauth_wire_entry``): an entry
#: that states one fact in both carries two answers, and only one reaches kiro-cli.
_OAUTH_SPELLINGS = (("scopes", "oauthScopes"), ("clientId", "oauth"))


def _one_launch(rendered: Any, entry: Any, alias: str, *, mount: bool = False) -> bool:
    """Whether *rendered* is the server *entry* declares, compared default-deny.

    Every key outside :data:`_BOOKKEEPING_KEYS` must match as written. Against a
    *mount* in the spelling the rebuild writes, the entry's OAuth hints are first
    put in that spelling (``mcp_utils.kiro_oauth_wire_entry``); a mount in the
    internal spelling is the enable's raw copy and is compared raw. An entry
    holding both spellings of one hint matches nothing. Only :data:`_RENDERED_KEYS` may instead match as the
    rebuild renders them: ``command`` as ``agent.resolve_mcp_command`` resolves it
    now, ``args`` and ``env`` as ``mcp_sources._same_launch`` expands them.
    ``disabledTools`` is equal between two files; a *mount* may switch off more
    tools than *entry*, never fewer. An entry that installs nothing never matches.
    """
    from kiro_crew.agent import mcp_sources, resolve_mcp_command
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
    if mount and not any(k in rendered for k, _ in _OAUTH_SPELLINGS):
        # A rebuilt mount holds the wire spelling, the one kiro-cli reads. A mount
        # with the internal spelling is the enable's own raw copy: compared raw,
        # it is exactly what this enable would copy in.
        b = kiro_oauth_wire_entry(entry, store_entry=None, server=alias)
    strict = (set(a) | set(b)) - _RENDERED_KEYS - _BOOKKEEPING_KEYS
    if any(a.get(k) != b.get(k) for k in strict):
        return False
    off, wanted = a.get("disabledTools") or [], b.get("disabledTools") or []
    if not all(isinstance(t, list) and all(isinstance(n, str) for n in t) for t in (off, wanted)):
        return False
    if (not set(wanted) <= set(off)) if mount else sorted(off) != sorted(wanted):
        return False
    # The launch keys are read off *entry* itself: the OAuth spelling change above
    # touches none of them, and the launch never passes through the OAuth hints.
    if all(rendered.get(k) == entry.get(k) for k in _RENDERED_KEYS):
        return True
    command, source = rendered.get("command"), entry.get("command")
    if command != source:
        resolved = None
        if isinstance(source, str) and source:
            resolved = mcp_sources._resolve_spec_command(
                source, entry.get("env"), resolve_mcp_command, server=alias
            )[0]
        if not resolved or command != resolved:
            return False
    return mcp_sources._same_launch({**rendered, "command": source}, entry, server=alias)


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
