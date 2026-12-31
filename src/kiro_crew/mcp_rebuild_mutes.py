"""The two mutes the default-agent rebuild writes into an entry itself.

``mcp_sources.resolve_mcp_servers`` keeps an entry declared ONLY in the agent spec
rather than dropping it when the entry cannot run as written: the spec is the one
copy of that declaration, and a rebuild that leaves it out deletes it for good.
Each mute is stamped with its own record, so a later pass can tell it apart from
a ``disabled`` the user wrote, lift it and decide afresh:

- :data:`~kiro_crew.mcp_provenance.WITHHELD_KEY`: the env holds a ``secret://``
  reference and the MCP gateway, the one place it is resolved, does not start the
  server. The same key with the value
  :data:`~kiro_crew.mcp_provenance.WITHHELD_BY_POLICY`: the organization's policy
  refuses the server (``mcp_server_policy``).
- :data:`~kiro_crew.mcp_provenance.MISSING_KEY`: the declared program was not
  found on this pass. The entry keeps its ``args``, ``env`` and
  ``disabledTools``, and mounts again the first pass the program resolves.

A ``disabled`` the user wrote is left as found and gains no record, so it is never
lifted.
"""

from __future__ import annotations

import logging
from pathlib import Path

from kiro_crew.env import expand_spec_args, spec_path_key
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.mcp_provenance import (
    COPIED_KEY,
    MISSING_KEY,
    SOURCE_KEY,
    WITHHELD_BY_POLICY,
    WITHHELD_KEY,
    is_missing_mute,
)

logger = logging.getLogger(__name__)


def _is_ours(entry: dict, key: str) -> bool:
    # As the provenance readers test it: any other value is not our record.
    value = entry.get(key)
    return value is True or (key == WITHHELD_KEY and value == WITHHELD_BY_POLICY)


def _mute(entry: dict, key: str, record: bool | str = True) -> dict:
    if mcp_entry_is_muted(entry) and not _is_ours(entry, key):
        # The user's mute, written as the boolean kiro-cli reads (a ``"false"`` mutes too).
        return entry if entry.get("disabled") is True else {**entry, "disabled": True}
    muted = dict(entry)
    muted["disabled"] = True
    muted[key] = record
    return muted


def _lift(entry: dict, key: str) -> dict:
    if not _is_ours(entry, key):
        return entry
    lifted = {k: v for k, v in entry.items() if k != key}
    if lifted.get("disabled") is True:
        lifted.pop("disabled")
    return lifted


def mute_withheld(entry: dict, reason: bool | str = True) -> dict:
    """*entry* muted in place, with the record that this rebuild withheld it.

    *reason* is the record's value: ``True`` for an unresolved vault reference, or
    :data:`~kiro_crew.mcp_provenance.WITHHELD_BY_POLICY`.

    Used for a server declared ONLY in the agent spec: this file is its one copy,
    so dropping it would lose the declaration, while emitting it live would start
    it with the literal reference.
    """
    return _mute(entry, WITHHELD_KEY, reason)


def lift_withheld_mute(entry: dict) -> dict:
    """*entry* without a mute :func:`mute_withheld` wrote; unchanged otherwise."""
    return _lift(entry, WITHHELD_KEY)


def mute_missing(entry: dict) -> dict:
    """*entry* muted in place, with the record that its program was not found."""
    return _mute(entry, MISSING_KEY)


def lift_missing_mute(entry: dict) -> dict:
    """*entry* without a mute :func:`mute_missing` wrote; unchanged otherwise."""
    return _lift(entry, MISSING_KEY)


def lift_rebuild_mutes(entry: dict) -> dict:
    """*entry* without either mute; unchanged when neither is on it."""
    return lift_withheld_mute(lift_missing_mute(entry))


def mute_refused(servers: dict, *, audit_as: str) -> bool:
    """Mute each entry of *servers* the organization's policy refuses; True when one was.

    The entry stays, so the server comes back by itself once the policy allows it. One
    that is off for another reason (the user's, or its program is missing) keeps that
    reason and is judged again by the pass that lifts it.
    """
    from kiro_crew import mcp_server_policy  # circular import

    refused = mcp_server_policy.refusals(servers, audit_as=audit_as)
    for name in refused:
        servers[name] = mute_withheld(servers[name], WITHHELD_BY_POLICY)
        logger.warning(
            "Not starting MCP server %r: the organization's policy (mcp_servers) refuses it", name
        )
    return bool(refused)


def keeps_declaration(entry: dict, *, scope_owned: bool, managed: bool) -> bool:
    """True when a pass that cannot find *entry*'s program must keep it, muted.

    Only an entry whose one copy is the agent spec: no MCP config file declares
    a command under this exact key (*scope_owned* False; a same-alias server in a
    scope mounts under its own collision key, so it is no copy of this one), it is not one of Kiro Crew's own servers
    (*managed*, re-seeded every pass), and neither an app's mount
    (:data:`~kiro_crew.mcp_provenance.SOURCE_KEY`, re-derived from its manifest)
    nor a copy of a global file's server
    (:data:`~kiro_crew.mcp_provenance.COPIED_KEY`, which leaves with its source;
    see docs/architecture/mcp.md, "Merge order").
    """
    return not (scope_owned or managed or SOURCE_KEY in entry or entry.get(COPIED_KEY) is True)


def missing_entry_paths(agent_file: Path) -> dict[str, tuple[str, str]]:
    """``{name: (env PATH, command)}`` of each entry *agent_file* keeps under the missing mute.

    The rebuild resolves a command against the entry's own ``env.PATH`` too, and
    also tries the path it last wrote, so the spawn-time check
    (``ensure_agent_materialized``) does both: a program back in a directory only
    that PATH names, or back at its old path, is found there. Read through the
    guarded agent-spec reader; a spec it refuses answers nothing, which leaves that
    search as it was.
    """
    # Deferred: the discovery reader is heavy, and this runs only when a drop is recorded.
    from kiro_crew.agent_discovery import _read_agent_spec

    spec = _read_agent_spec(agent_file, operation="mcp_missing_program_paths", source="unknown")
    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    out: dict[str, tuple[str, str]] = {}
    for name, entry in servers.items() if isinstance(servers, dict) else ():
        if not isinstance(name, str) or not is_missing_mute(entry):
            continue
        env = entry.get("env")
        key = spec_path_key(env) if isinstance(env, dict) else None
        value = env.get(key) if key and isinstance(env, dict) else None
        command = entry.get("command")
        out[name] = (
            expand_spec_args([value], server=name)[0] if isinstance(value, str) else "",
            command if isinstance(command, str) else "",
        )
    return out


def scope_declares(name: str, scopes) -> bool:
    """True when a scope declares a command under *name* itself.

    A same-alias scope server under another key is a collision sibling, mounted
    under its own suffixed key: it owns neither this entry's command nor its
    switch-off. An unstamped entry that an older build rendered from such a server
    is the user's from here on (docs/decisions: a copy an older build made carries
    no stamp, so it stays until it is deleted by hand).
    """
    return any(
        isinstance(scope.get(name), dict) and bool(scope[name].get("command"))
        for _label, scope in scopes
    )
