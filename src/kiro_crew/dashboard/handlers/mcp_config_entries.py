"""Reading and editing one server's entry in each config scope.

Finding a server's spec in any scope, and setting, replacing or removing its entry in the
Kiro Crew file, a provider global file or an agent file, plus its per-tool overrides.

Part of the ``kiro_crew.dashboard.handlers.mcp`` family: callers and tests reach every
name here as ``kiro_crew.dashboard.handlers.mcp.<name>``, and a patch there reaches this
module too (:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew import agent as agent_mod
from kiro_crew.agent import _declares_server
from kiro_crew.agent_discovery import _read_agent_spec
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.dashboard.handlers.mcp_config_files import (
    AmbiguousServerKey,
    _atomic_write,
    _config_entry_for,
    _config_key_for,
    _extra_mcp_scopes,
    _global_mcp_json,
    _kirocrew_mcp_json,
    _load_config_for_update,
    _load_config_or_reason,
    _load_json_or_empty,
    _resolve_key_from_read,
)
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.dashboard.handlers.mcp")

#: The Kiro Crew store's record, beside ``mcpServers``, of each server the list's Apply
#: switched off while it ran: row name -> that entry's launch digest
#: (:func:`_switched_off_digest`, the entry together with every shared declaration under a
#: key for the row, so an edit in a shared file changes it too). All on turns a row back on
#: only while its entry keeps that launch. Outside the entries, so no rebuild, copy or
#: launch comparison ever reads it.
_SWITCHED_OFF_KEY = "x-kirocrew-switched-off"


#: The answers of a store write that wrote nothing because of what the file holds.
STORE_NOT_WRITTEN = frozenset({"unreadable", "corrupt", "ambiguous"})


def saved_a_part(actions: dict[str, Any]) -> bool:
    """Whether any of one change's *actions*, one per file, changed that file."""
    done = [a for a in actions.values() if isinstance(a, str)]
    return any(a != "noop" and a not in STORE_NOT_WRITTEN for a in done)


def _shared_mcp_servers() -> list[Any]:
    """Each shared scope's ``mcpServers``: the provider globals, then the Kiro global."""
    paths = (*[s.global_json for s in _extra_mcp_scopes()], _global_mcp_json())
    return [_load_json_or_empty(path).get("mcpServers") for path in paths]


def _switched_off_digest(name: str, entry: dict, shared: list[Any]) -> str:
    """The launch All on compares: the store *entry* and, per shared scope, every entry
    under a key that names the row, since the rebuild merges the store entry onto one."""
    from kiro_crew.project_mcp_approvals import launch_fingerprint

    alias = mcp_server_alias(name)
    declared = [
        sorted(
            (key, launch_fingerprint(spec))
            for key, spec in (servers if isinstance(servers, dict) else {}).items()
            if isinstance(spec, dict) and mcp_server_alias(key) == alias
        )
        for servers in shared
    ]
    return launch_fingerprint({"entry": launch_fingerprint(entry), "shared": declared})


def _for_another_file(entry: dict) -> dict:
    """A copy of *entry* to put in another config file.

    ``disabled`` is the target scope's to decide, and the provenance records describe
    the rendered agent spec they were written into. An entry kept while its program is
    missing gives the declared command, not the stale path the rebuild last wrote (the
    record proves which is which).
    """
    from kiro_crew.mcp_provenance import (  # noqa: PLC0415
        COPIED_KEY,
        DERIVED_KEY,
        EDITION_ENV_KEY,
        MISSING_KEY,
        SOURCE_KEY,
        WITHHELD_KEY,
        is_missing_mute,
        source_view,
    )

    spec = source_view(entry) if is_missing_mute(entry) else entry
    left_out = {
        "disabled",
        DERIVED_KEY,
        WITHHELD_KEY,
        MISSING_KEY,
        SOURCE_KEY,
        COPIED_KEY,
        EDITION_ENV_KEY,
    }
    return {k: v for k, v in spec.items() if k not in left_out}


def _find_server_spec_anywhere(name: str) -> dict | None:
    """Locate a server's full spec from any known source.

    Search order matches the Kiro Crew merge: agent config → <data home>/mcp.json
    (``config_dir()/mcp.json``, i.e. ~/.kiro/crew/mcp.json) → kiro global →
    edition-contributed provider scopes.  Returns a shallow copy with
    ``disabled`` stripped (the caller decides whether to disable in its target
    scope), and with the rendered spec's ``x-kirocrew-derived``,
    ``x-kirocrew-withheld``, ``x-kirocrew-missing``, ``x-kirocrew-app-source`` and
    ``x-kirocrew-copied`` records stripped too: they hold only in the file the rebuild wrote them into (a
    copy is not app-sourced), and a record of additions refuses them as unknown keys.

    The agents-dir candidate is an AGENT SPEC and is read through the hardened
    reader (size cap, sensitive-symlink screen, non-object rejection, SEL denial
    event) rather than the plain loader. It is statically first in merge order,
    so it is read before the loop instead of being tagged inside one -- a
    refused spec then degrades exactly as ``_load_json_or_empty``'s ``{}`` did,
    contributing nothing and falling through to the next scope. The remaining
    candidates are provider ``mcp.json`` files, not agent specs, so the
    agent-spec reader does not describe them.
    """

    def _usable(data: dict[str, Any]) -> dict | None:
        # By raw key or alias: a slash-named entry serves its canonical row.
        spec = _config_entry_for(data.get("mcpServers", {}), name)
        if spec and (spec.get("command") or spec.get("url")):
            return _for_another_file(spec)
        return None

    found = _usable(
        _read_agent_spec(
            kiro_agents_dir() / "kirocrew.json",
            operation="mcp_find_server_spec",
            source="dashboard",
        )
        or {}
    )
    if found is not None:
        # The rendered spec is a PROJECTION: for a pre-registered Connections
        # provider it carries the operator's OAuth client (secret included),
        # bound there at write time from the vault. A copy taken from it for a
        # source scope would be a second, unmanaged home for that secret --
        # one the client's removal or rotation never reaches. Strip the three
        # owned keys so the scope copy holds only what the sources hold; the
        # next rebuild re-projects the live client into the spec regardless.
        from kiro_crew.connections.oauth_clients import (  # noqa: PLC0415
            projected_provider_for_server,
            strip_preregistered_oauth_client,
        )

        if projected_provider_for_server(name, found) is not None:
            found = strip_preregistered_oauth_client(found)
        # The same for a stored access token: the copy gets the reference back.
        from kiro_crew.connections.access_token import unproject_entry  # noqa: PLC0415

        return unproject_entry(name, found)
    for path in (
        _kirocrew_mcp_json(),
        _global_mcp_json(),
        *[s.global_json for s in _extra_mcp_scopes()],
    ):
        found = _usable(_load_json_or_empty(path))
        if found is not None:
            return found
    return None


def _scope_has_entry(name: str, path: Path) -> bool:
    """Whether *path* holds an entry for the row *name* -- by the ONE key the row
    stands for (:func:`_config_entry_for`), so a raw ``npm:@...`` entry counts
    for its canonical row and an ambiguous name counts as absent."""
    return _config_entry_for(_load_json_or_empty(path).get("mcpServers", {}), name) is not None


def _kirocrew_entry_is_muted(name: str) -> bool:
    """Whether an enable of *name* would rewrite ``<data home>/mcp.json``.

    Read-only: True only when the store holds a mapping entry for the row that
    :func:`mcp_entry_is_muted` reads as muted, the one case
    :func:`_set_kirocrew_entry` writes on an enable. A missing, unreadable or
    ambiguous store answers False.
    """
    data = _load_config_for_update(_kirocrew_mcp_json())
    if data is None:
        return False
    servers = data["mcpServers"]
    try:
        key = _config_key_for(servers, name)
    except AmbiguousServerKey:
        return False
    if key is None:
        return False
    if _another_scope_declares(name):
        if _muted_raw_keys(servers, name):
            return True
        key = name
    entry = servers.get(key)
    return isinstance(entry, dict) and mcp_entry_is_muted(entry)


class _SharedEntry(NamedTuple):
    """What one shared file says about a server."""

    #: The file's field in an MCP apply change (``kiroGlobal``, ``<id>Global``).
    field: str
    entry: dict | None
    #: The file holds the name itself, not a raw key that aliases onto it.
    exact: bool


def _shared_entries(name: str) -> list[_SharedEntry]:
    """Each shared file's entry for *name*, in the order a rebuild reads the files."""
    files = [("kiroGlobal", _global_mcp_json())]
    files += [(f"{s.id}Global", s.global_json) for s in _extra_mcp_scopes()]
    found = []
    for field, path in files:
        servers = _load_json_or_empty(path).get("mcpServers", {})
        entry = _config_entry_for(servers, name)
        found.append(_SharedEntry(field, entry, entry is not None and name in servers))
    return found


def _mounted_shared_entry(held: list[_SharedEntry]) -> _SharedEntry | None:
    """The one of *held* that a rebuild lays the store's entry on: the first file that
    holds the server, whatever a later one says. A raw key that only aliases onto the
    name mounts beside an exact one, as another server."""
    entries = [e for e in held if e.entry is not None]
    return next((e for e in entries if e.exact), entries[0] if entries else None)


def _spec_for_another_scope(name: str) -> dict | None:
    """What a scope that does not hold *name* yet gets: its spec from any known source
    (:func:`_find_server_spec_anywhere`), or the store's or a shared file's pointer to
    the admin's catalog, which is a whole declaration without a launch."""
    from kiro_crew.mcp_cleanup import mcp_entry_is_registry_governed  # noqa: PLC0415

    if (spec := _find_server_spec_anywhere(name)) is not None:
        return spec
    mounted = _mounted_shared_entry(_shared_entries(name))
    for entry in (_get_kirocrew_entry(name), mounted.entry if mounted else None):
        if entry and mcp_entry_is_registry_governed(entry):
            return _for_another_file(entry)
    return None


class _SharedWrite(NamedTuple):
    """One shared file that an MCP apply change puts a server in or takes it out of."""

    field: str
    path: Path
    enabled: bool


def _plan_shared_files(
    name: str, change: dict
) -> tuple[dict[str, bool], list[_SharedWrite], dict | None]:
    """What *change* (one MCP apply change) means for the shared files.

    Which of them hold *name* once it is in (one it leaves out stays as it is), the
    writes it takes, and the spec for a file that does not hold the server yet, read
    while every source still has it. Adds come first: a server that moves is in its new
    file before it leaves the old one. Blocking file I/O.
    """
    files = [("kiroGlobal", _global_mcp_json())]
    files += [(f"{s.id}Global", s.global_json) for s in _extra_mcp_scopes()]
    holds = {f: bool(change[f]) if f in change else _scope_has_entry(name, p) for f, p in files}
    writes = [_SharedWrite(f, p, holds[f]) for f, p in files if f in change]
    writes.sort(key=lambda w: not w.enabled)
    spec = _spec_for_another_scope(name) if any(w.enabled for w in writes) else None
    return holds, writes, spec


def _plan_kirocrew(name: str, change: dict) -> tuple[bool, bool, dict | None]:
    """What *change* (one MCP apply change) means for Kiro Crew's side of *name*.

    Whether it is on once the change is in, whether the store has to be written for
    that to hold, and the spec to add when no file holds the server. Blocking file I/O.

    An explicit ``kirocrew`` decides whether it is on. A change that leaves it out
    keeps what the files say now, where one mute in any of them turns the server off:
    a mute that leaves with a shared entry this change rewrites moves to the store.
    """
    held = _shared_entries(name)
    keep = "kirocrew" not in change
    muted_in = [e.field for e in held if mcp_entry_is_muted(e.entry)]
    store_muted = _kirocrew_entry_is_muted(name)
    on = not (store_muted or muted_in) if keep else bool(change["kirocrew"])
    mute_leaves = bool(muted_in) and not store_muted and all(f in change for f in muted_in)

    spec: dict | None = None
    if (on or keep) and not any(change.get(e.field) or e.entry for e in held):
        spec = _find_server_spec_anywhere(name) if _get_kirocrew_entry(name) is None else None
    return on, not keep or spec is not None or mute_leaves, spec


def _keep_what_leaves(name: str, change: dict, preferred: str | None = None) -> str:
    """Put in the store what only the shared entry that *change* removes says about *name*.

    The rebuild lays the store's entry over the shared one, field by field, so the store
    can hold half a server: a ``command`` whose ``args`` only the shared entry has. Once
    no shared entry launches the server (one can hold a tool list and nothing else), the
    store needs every field it leaves out. The tools
    that only that entry switches off stay off too: the change takes the server out of
    one place and says nothing about its tools.

    Its own step, before any shared file is written, because the entry it reads is gone
    afterwards. Compared with the store as it is on disk. Answers ``"added"``,
    ``"kept"`` (tools only), ``"noop"``, or why nothing was written: ``"unreadable"``,
    ``"corrupt"`` or ``"ambiguous"``. Blocking file I/O.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_installs_server  # noqa: PLC0415

    held = _shared_entries(name)
    mounted = _mounted_shared_entry(held)
    if mounted is None or mounted.entry is None or change.get(mounted.field, True):
        return "noop"
    shared = mounted.entry
    data = _load_config_or_reason(_kirocrew_mcp_json())
    if not isinstance(data, dict):
        return data
    servers = data["mcpServers"]
    try:
        key = _resolve_key_from_read(servers, name, preferred)
    except AmbiguousServerKey:
        return "ambiguous"
    if key is None or (mounted.exact and mcp_entry_installs_server(shared)):
        key = name
    own = servers.get(key)
    own = own if isinstance(own, dict) else None

    entry = dict(own or {})
    staying = [e for e in held if change.get(e.field, e.entry is not None)]
    # What mounts next: an entry that stays, or one this change writes (no entry yet).
    after = next((e for e in staying if e.exact or e.entry is None), next(iter(staying), None))
    launches = after is not None and (after.entry is None or mcp_entry_installs_server(after.entry))
    if not launches and (own is not None or mcp_entry_installs_server(shared)):
        entry = _laid_over(entry, _for_another_file(shared))
    filled = entry != (own or {})
    tools = _tools_off_in(shared)
    # A session adds the Kiro global's list to the store's; a provider file's counts only
    # while the store has none.
    if tools and (mounted.field == "kiroGlobal" or "disabledTools" not in entry):
        listed = _tools_off_in(entry)
        if listed is None:
            # A list started here replaces the one of the entry that mounts next.
            listed = (_tools_off_in(after.entry) if after and after.entry else None) or []
        if missing := [tool for tool in tools if tool not in listed]:
            entry["disabledTools"] = [*listed, *missing]
    if entry == (own or {}):
        return "noop"
    servers[key] = entry
    _atomic_write(_kirocrew_mcp_json(), data)
    return "added" if filled else "kept"


def _laid_over(own: dict, shared: dict) -> dict:
    """*own* with every field that only *shared* has, except ``disabledTools``.

    A launch is a program or an address. The *shared* launch fields stay out when *own*
    names the other kind, or points at the admin's catalog.
    """
    from kiro_crew.mcp_cleanup import (  # noqa: PLC0415
        _LAUNCH_KEYS,
        mcp_entry_is_registry_governed,
        mcp_entry_is_remote,
        mcp_entry_names_launch,
    )

    left_out = {"disabledTools"}
    if mcp_entry_is_registry_governed(own) or (
        mcp_entry_names_launch(own) and mcp_entry_is_remote(own) != mcp_entry_is_remote(shared)
    ):
        left_out.update(_LAUNCH_KEYS)
    return {**{k: v for k, v in shared.items() if k not in left_out}, **own}


def _apply_kirocrew_change(
    name: str,
    change: dict,
    *,
    preferred: str | None = None,
    stays_on: bool = False,
    record_switch_off: bool = False,
) -> tuple[bool, str]:
    """Kiro Crew's side of one MCP apply *change*, before any shared file is written.

    Whether the server is on, and what the store write did. ``"unreadable"``,
    ``"corrupt"`` and ``"ambiguous"`` mean the store does not hold what the change needs
    it to, so the shared entries have to stay. *stays_on* is a built-in no change turns
    off. Blocking file I/O.
    """
    on, write, spec = _plan_kirocrew(name, change)
    on = on or stays_on
    kept = _keep_what_leaves(name, change, preferred)
    if kept in STORE_NOT_WRITTEN or not write:
        return on, kept
    done = _set_kirocrew_entry(
        name,
        enabled=on,
        spec=spec,
        preferred=preferred,
        record_switch_off=record_switch_off,
    )
    return on, kept if done == "noop" else done


def _muted_raw_keys(servers: dict, name: str) -> list[str]:
    """The muted store entries under a raw key that aliases onto *name*.

    When another scope declares *name*, the row still folds these into itself, so
    a mute on any of them (an earlier switch-off wrote one there) reads the row
    Disabled: an enable of the row lifts them alongside the exact-name stub.
    """
    return [
        k
        for k, v in servers.items()
        if k != name
        and mcp_server_alias(k) == name
        and isinstance(v, dict)
        and mcp_entry_is_muted(v)
    ]


def _another_scope_declares(name: str) -> bool:
    """Whether the Kiro global or a provider global holds *name* as an exact key.

    A store entry under a raw key (``npm:@playwright/mcp``) aliases onto
    ``playwright-mcp``, but when another scope declares ``playwright-mcp`` itself
    the rebuild mounts that one under the name and the raw entry beside it as
    ``playwright-mcp-2``: a store write for the row must then name the row exactly.

    Only an entry that launches something (the rebuild's own test,
    ``kiro_crew.agent._declares_server``) declares a server. A modifier-only stub,
    such as the ``disabledTools`` one a tool toggle writes, adjusts whatever server
    mounts under the name and declares nothing.
    """
    for path in (_global_mcp_json(), *[s.global_json for s in _extra_mcp_scopes()]):
        servers = _load_json_or_empty(path).get("mcpServers")
        entry = servers.get(name) if isinstance(servers, dict) else None
        if isinstance(entry, dict) and _declares_server(entry):
            return True
    return False


def _name_held_elsewhere(name: str) -> bool:
    """Whether the Kiro Crew store or a provider global holds *name* as a key.

    The rebuild then mounts that entry under *name*, and a Kiro global raw key whose
    alias is *name* beside it as ``<name>-2``
    (``mcp_aliases.raw_tools_project_onto_alias``), so the tool-off route keeps the
    row's list under *name* instead of putting it on that raw key.
    """
    for path in (_kirocrew_mcp_json(), *[s.global_json for s in _extra_mcp_scopes()]):
        servers = _load_json_or_empty(path).get("mcpServers")
        if isinstance(servers, dict) and name in servers:
            return True
    return False


class SwitchTargetAmbiguous(AmbiguousServerKey):
    """A provider global declares *name* and a Kiro global raw key aliases onto it:
    two servers, and the Kiro global has no entry that is the provider's alone."""

    def __init__(self, name: str, key: str) -> None:
        LookupError.__init__(
            self,
            f"server {name!r} is declared by a provider global and is also the alias of "
            f"the Kiro global's {key!r}; switch it in the file that declares it",
        )
        self.name = name
        self.count = 2


def _kiro_global_key_for_row(servers: Any, name: str, *, server: bool = False) -> str | None:
    """The Kiro global key a switch on the row *name* edits, or ``None``.

    The row's exact key, else the one raw key whose alias it is -- unless the Kiro
    Crew store or a provider global holds *name* itself: that entry is the mount and
    the raw key mounts beside it as ``<name>-2``. Raises :class:`AmbiguousServerKey`
    for an alias of several raw keys.

    A tool switch defers on any entry under *name* (:func:`_name_held_elsewhere`,
    the rule the session's ``disabledTools`` reader follows). A *server* switch
    defers only to a store entry that installs a server (a launch or a registry
    pointer), since a modifier-only one mounts nothing, and raises :class:`SwitchTargetAmbiguous` when a provider global
    declares *name* beside a raw key: a stub under *name* would sit in front of the
    provider's declaration in the rebuild.
    """
    if not isinstance(servers, dict) or name in servers:
        return _config_key_for(servers, name)
    if not server:
        return None if _name_held_elsewhere(name) else _config_key_for(servers, name)

    from kiro_crew.mcp_cleanup import mcp_entry_installs_server  # noqa: PLC0415

    def declared(paths: list[Path]) -> bool:
        for path in paths:
            held = _load_json_or_empty(path).get("mcpServers")
            entry = held.get(name) if isinstance(held, dict) else None
            if mcp_entry_installs_server(entry):
                return True
        return False

    if declared([_kirocrew_mcp_json()]):
        return None
    key = _config_key_for(servers, name)
    if key is not None and declared([s.global_json for s in _extra_mcp_scopes()]):
        raise SwitchTargetAmbiguous(name, key)
    return key


def _kiro_global_key_for_enable(servers: Any, name: str) -> str | None:
    """The Kiro global key a server switch-on edits, or ``None`` for the store alone.

    The switch-off's key (:func:`_kiro_global_key_for_row` with ``server=True``),
    so a mute the store holds is lifted in the store. It reaches past that to the
    one raw key whose alias is *name* when that key is muted, whatever the store
    entry says: one muted key keeps every server with its alias off
    (``mcp_scope_muted_aliases``), so the row stays off until both mutes go. A
    provider global beside a raw key resolves the raw key. Raises
    :class:`AmbiguousServerKey` as :func:`_config_key_for` does, and for an alias
    of several raw keys of which one is muted, since none of them is the row's.
    """
    try:
        key = _kiro_global_key_for_row(servers, name, server=True)
    except SwitchTargetAmbiguous:
        return _config_key_for(servers, name)
    if key is not None:
        return key
    try:
        raw = _config_key_for(servers, name)
    except AmbiguousServerKey:
        if _muted_raw_keys(servers, name):
            raise
        return None
    entry = servers.get(raw) if raw is not None else None
    return raw if isinstance(entry, dict) and mcp_entry_is_muted(entry) else None


def _launch_relation(a: Any, b: Any) -> str:
    """How the rebuild treats two entries under one alias, judged on what is launched.

    Each entry, apart from ``disabled``, is put in the form the rebuild compares:
    emitted as the rebuild emits it (``emit_mcp_entry``, with gatewayd's resolver,
    which applies the rebuild's rule: full command path, ``~`` and ``${HOME}``
    expanded), then ``_norm_mcp_spec``; a command that does not resolve stays as
    written. ``"different"`` when the launch fields (``STORE_LAUNCH_KEYS``: command,
    args and env, or url and headers) differ, or only ``disabledTools`` does, since
    the rebuild keeps that apart: two servers. ``"same"`` when the whole entries are
    equal: they mount once. ``"unsure"`` when the launch is the same and any other
    field differs: the rebuild may carry fields over (sign-in fields,
    ``autoApprove``, ``type``) and mount them once, so no switch is sure to land
    where the person meant. Blocking: the command lookup stats the filesystem.
    """
    from kiro_crew.agent_spec_mcp_helpers import STORE_LAUNCH_KEYS  # noqa: PLC0415
    from kiro_crew.mcp_gateway.rewriter_launch import _resolve_target_command  # noqa: PLC0415

    def form(entry: dict) -> dict:
        rest = {k: v for k, v in entry.items() if k != "disabled"}
        if isinstance(rest.get("command"), str) and rest["command"]:
            emitted, _ = agent_mod.emit_mcp_entry(
                rest, lambda cmd, env: (_resolve_target_command(cmd, env or {}, None), "")
            )
            rest = emitted if emitted is not None else rest
        normed = agent_mod._norm_mcp_spec(rest)
        return normed if isinstance(normed, dict) else {}

    if not isinstance(a, dict) or not isinstance(b, dict):
        return "different"
    fa, fb = form(a), form(b)
    if {k: fa.get(k) for k in STORE_LAUNCH_KEYS} != {k: fb.get(k) for k in STORE_LAUNCH_KEYS}:
        return "different"
    if fa == fb:
        return "same"
    differ = {k for k in fa.keys() | fb.keys() if fa.get(k) != fb.get(k)}
    return "different" if differ == {"disabledTools"} else "unsure"


def _kiro_global_switch_targets(servers: Any, name: str, enabled: bool) -> tuple[str | None, bool]:
    """The Kiro global key a server switch edits, and whether the store is switched too.

    A switch-on takes :func:`_kiro_global_key_for_enable` and lifts a store mute
    beside it. A switch-off takes :func:`_kiro_global_key_for_row`; when that leaves
    the switch to the store, a raw key that launches the store's server is muted
    with it, since two equal entries mount once and a mute on one alone makes them
    differ, so the rebuild would mount the raw key again as ``<name>-2``
    (:func:`_launch_relation`). A raw key with the same launch and any other field
    different raises :class:`AmbiguousServerKey`, as main refuses what it is not sure
    of. When a raw key that launches the store's server shares the alias with
    another raw key, the switch-off raises
    :class:`AmbiguousServerKey`, as on main: the switch-on of the muted pair would
    then be refused too, and the server could not come back from the dashboard.
    """
    if enabled:
        key = _kiro_global_key_for_enable(servers, name)
        return key, key is not None and _kirocrew_entry_is_muted(name)
    key = _kiro_global_key_for_row(servers, name, server=True)
    if key is not None or not isinstance(servers, dict):
        return key, False
    held = _load_json_or_empty(_kirocrew_mcp_json()).get("mcpServers")
    entry = held.get(name) if isinstance(held, dict) else None
    family = [k for k in servers if k != name and mcp_server_alias(k) == name]
    relation = {k: _launch_relation(servers[k], entry) for k in family}
    same = [k for k in family if relation[k] == "same"]
    if "unsure" in relation.values() or (same and len(family) > 1):
        raise AmbiguousServerKey(name, len(family) + 1)
    return (same[0], True) if same else (None, False)


def _audit_flag_write(operation: str, name: str, path: Path, was_on: bool, enabled: bool) -> None:
    """One security event for a server whose ``disabled`` flag *path* now holds."""
    sel().log_api_access(
        caller="dashboard",
        operation=operation,
        outcome="ok",
        resources=f"{name} file={path} enabled={str(was_on).lower()}->{str(enabled).lower()}",
    )


def _set_kirocrew_entry(
    name: str,
    *,
    enabled: bool,
    spec: dict | None = None,
    preferred: str | None = None,
    existing_only: bool = False,
    record_switch_off: bool = False,
) -> str:
    """Set the server's ``disabled`` state in ``<data home>/mcp.json``.

    ``existing_only`` flips only an entry the store already holds as a mapping
    and never adds one: no mapping entry answers ``"absent"`` with nothing
    written. The toggle uses it to tell a store-held server from one held
    elsewhere.

    A store that exists but cannot be read answers ``"unreadable"``, and one
    that does not parse as an MCP config answers ``"corrupt"``, in either mode;
    its bytes stay as they are. Read as empty, it would be written back holding
    this one entry, and every other server in it would be gone.

    When ``enabled`` is True and ``spec`` is provided, upserts the full spec
    (used for preservation copies).  When enabled is False, adds/updates the
    entry to carry ``disabled: true`` — preserves existing command/args/env
    if already present; otherwise uses ``spec`` as the seed.

    ONE read-modify-write: the entry acted on is resolved from the read this
    call is about to write back (:func:`_resolve_key_from_read`), never from an
    earlier look at the file; *preferred* is the preflight's key and only breaks
    a tie the read itself cannot. The consent step the table offers on a
    ``disabledIn: "kirocrew"`` row sends the canonical ``playwright-mcp`` while
    the store may hold ``npm:@playwright/mcp`` -- lifting that entry in place is
    the consent; a canonical twin beside it would leave the muted raw entry
    standing and the row Disabled. A read that stays ambiguous writes nothing and
    answers ``"ambiguous"``.

    Returns a short label describing what happened: ``"added"``, ``"enabled"``,
    ``"disabled"``, ``"ambiguous"``, ``"noop"``, ``"unreadable"`` or
    ``"corrupt"``, and with ``existing_only`` also ``"absent"``. A spec aimed at
    a ``"type": "registry"`` pointer writes nothing and answers ``"registry"``.

    ``record_switch_off`` (the list's Apply) also records, under
    :data:`_SWITCHED_OFF_KEY`, the launch of a server this call switches off while the
    store did not mute it, together with every shared declaration under a key for the row;
    an install passes a spec instead and is never recorded.
    Switching the server on drops its record.
    """
    data = _load_config_or_reason(_kirocrew_mcp_json())
    if not isinstance(data, dict):
        return data
    servers = data.setdefault("mcpServers", {})
    try:
        key = _resolve_key_from_read(servers, name, preferred)
    except AmbiguousServerKey:
        return "ambiguous"
    elsewhere = key is not None and (enabled or key != name) and _another_scope_declares(name)
    declared_elsewhere = elsewhere and key != name
    raw_lifted = False
    if elsewhere and enabled:
        for raw_key in _muted_raw_keys(servers, name):
            servers[raw_key].pop("disabled", None)
            raw_lifted = True
    if declared_elsewhere:
        # The row is the server another scope declares under this exact name; the
        # raw store key only aliases onto it and mounts as a separate server, so a
        # switch-off leaves it alone and a stub under the exact name carries the
        # switch.
        key = None
    existing = servers.get(key) if key is not None else None
    existing = existing if isinstance(existing, dict) else None
    if existing_only and existing is None:
        if raw_lifted:
            _atomic_write(_kirocrew_mcp_json(), data)
            return "enabled"
        return "absent"
    # A stub entry (``{"disabled": true}``, ``{"disabledTools": [...]}``, ``{}``)
    # has no command or url, so the spec lookup cannot see it and a caller with a
    # spec (a registry install) means to put one there. The spec owns how the
    # server is launched (the plan the user consented to); the stub keeps only its
    # own overrides. Otherwise the noop below kept the stub and the install
    # answered ok for a server that could never launch.
    # A registry pointer has no command either, but it is a whole entry the
    # admin's catalog launches, not a stub: a spec must not replace it.
    from kiro_crew.mcp_cleanup import mcp_entry_is_registry_governed

    if existing is not None and spec and mcp_entry_is_registry_governed(existing):
        return "registry"
    filled = False
    if existing is not None and spec and not (existing.get("command") or existing.get("url")):
        # The launch keys come from the spec as a set: one the spec leaves out
        # (a stale ``type: "sse"`` under a URL-only spec) would pick the wrong
        # transport, so it goes.
        launch_keys = ("command", "args", "url", "type")
        for k in launch_keys:
            existing.pop(k, None)
        for k, v in spec.items():
            if k in launch_keys:
                existing[k] = v
            elif k != "disabled":
                existing.setdefault(k, v)
        filled = True

    if enabled:
        if existing is None and spec is None:
            if not raw_lifted:
                return "noop"
            action = "enabled"
        elif existing is None:
            servers[name] = {k: v for k, v in (spec or {}).items() if k != "disabled"}
            action = "added"
        else:
            # Lift whatever MUTES the entry -- ``true`` or a non-boolean the
            # launch predicate reads fail-closed. Testing for the literal
            # ``True`` alone left ``"disabled": "false"`` in place as a "noop",
            # so the row stayed Disabled and the consent step could never land.
            if mcp_entry_is_muted(existing):
                existing.pop("disabled", None)
                action = "enabled"
            elif filled:
                action = "added"
            elif raw_lifted:
                action = "enabled"
            else:
                return "noop"
    else:
        if existing is None:
            # A seed copied from "anywhere" would read the raw store entry, which
            # is another server's launch spec; the declaring scope launches this one.
            base = spec or (None if declared_elsewhere else _find_server_spec_anywhere(name)) or {}
            entry = {k: v for k, v in base.items() if k != "disabled"}
            entry["disabled"] = True
            servers[name] = entry
            was_on = True
            action = "disabled"
        elif existing.get("disabled") is True and not filled:
            # The literal, not the predicate: a non-boolean already mutes the
            # entry, but the write below repairs it into the boolean the schema
            # wants, so only a real ``true`` is a no-op.
            return "noop"
        else:
            # A non-boolean ``disabled`` repaired to ``true`` was already off.
            was_on = not mcp_entry_is_muted(existing)
            existing["disabled"] = True
            entry = existing
            action = "disabled"
        if record_switch_off and spec is None and was_on:
            record = data.get(_SWITCHED_OFF_KEY)
            record = record if isinstance(record, dict) else {}
            digest = _switched_off_digest(name, entry, _shared_mcp_servers())
            data[_SWITCHED_OFF_KEY] = {**record, name: digest}

    if enabled and isinstance(data.get(_SWITCHED_OFF_KEY), dict):
        data[_SWITCHED_OFF_KEY].pop(name, None)
    _atomic_write(_kirocrew_mcp_json(), data)
    return action


def _kirocrew_switched_off_names() -> frozenset[str]:
    """The rows All on may switch back on, from the record :func:`_set_kirocrew_entry` keeps.

    A name counts while the store still mutes its entry and the entry's launch digest is
    the one recorded when it was switched off: an edited command, arguments, env or URL,
    in the store or any shared declaration under a key for the row, or a later install
    under the name, needs the row's own switch again. Blocking file I/O.
    """
    data = _load_json_or_empty(_kirocrew_mcp_json())
    record = data.get(_SWITCHED_OFF_KEY)
    servers = data.get("mcpServers")
    if not isinstance(record, dict) or not isinstance(servers, dict):
        return frozenset()
    shared = _shared_mcp_servers()
    return frozenset(
        name
        for name, digest in record.items()
        if isinstance(entry := _config_entry_for(servers, name), dict)
        and mcp_entry_is_muted(entry)
        and _switched_off_digest(name, entry, shared) == digest
    )


def _get_kirocrew_entry(name: str) -> dict | None:
    """The raw entry for ``name`` from ``<data home>/mcp.json`` (or None).

    By the ONE key the row stands for (:func:`_config_key_for`): the table's
    Edit action sends the canonical ``playwright-mcp`` while the store may hold
    ``npm:@playwright/mcp`` -- the same entry ``kirocrewManaged`` was stamped
    from, so the action it advertises resolves. An ambiguous name reads as
    absent, like an unknown one.
    """
    data = _load_json_or_empty(_kirocrew_mcp_json())
    entry = _config_entry_for(data.get("mcpServers", {}), name)
    return dict(entry) if isinstance(entry, dict) else None


def _replace_kirocrew_spec(name: str, spec: dict) -> bool:
    """Replace the full spec of an existing Kiro Crew-managed entry.

    Preserves the entry's ``disabled`` state -- editing a spec is not
    consent to run it (mirrors the discover-install consent stance).
    Returns False when the name is not in ``<data home>/mcp.json`` (the
    caller decides how to report servers managed elsewhere). The entry is
    replaced under its OWN key (:func:`_config_key_for`), so a raw-keyed
    ``npm:@...`` entry edited through its canonical row stays one entry.
    """
    data = _load_json_or_empty(_kirocrew_mcp_json())
    servers = data.setdefault("mcpServers", {})
    try:
        key = _config_key_for(servers, name)
    except AmbiguousServerKey:
        return False
    existing = servers.get(key) if key is not None else None
    if key is None or not isinstance(existing, dict):
        return False
    entry = {k: v for k, v in spec.items() if k != "disabled"}
    # The launch predicate: an entry a non-boolean mutes stays muted through an
    # edit -- and comes out as the boolean the schema wants. Keeping only a
    # literal ``True`` would have dropped ``"disabled": "false"`` and turned a
    # spec edit into the consent it is not.
    if mcp_entry_is_muted(existing):
        entry["disabled"] = True
    servers[key] = entry
    _atomic_write(_kirocrew_mcp_json(), data)
    return True


def _rmw_remove_entry(
    path: Path, name: str, *, preferred: str | None = None, record_key: str | None = None
) -> str:
    """Remove the server *name* from the ``mcpServers`` map at *path* in ONE
    read-modify-write, and say what happened.

    Read the file, compute the exact raw key to remove from THAT read
    (:func:`_resolve_key_from_read`), remove it, write -- one read and one write
    per store, nothing decided from an earlier look. Run under the MCP
    transaction lock (every uninstall caller holds it), so no dashboard writer
    can add, remove or re-alias an entry between the read and the write; the
    file's other entries go back exactly as read. ``"removed"`` on change,
    ``"noop"`` when the read holds nothing for the name, ``"ambiguous"`` when
    the read holds several raw keys for it and *preferred* is not one of them --
    then nothing is written, because one of them may be a distinct server.
    With *record_key*, the same write also drops *name* from that top-level map.
    """
    data = _load_json_or_empty(path)
    servers = data.get("mcpServers", {})
    try:
        key = _resolve_key_from_read(servers, name, preferred)
    except AmbiguousServerKey:
        return "ambiguous"
    if key is None or not isinstance(servers, dict) or key not in servers:
        return "noop"
    del servers[key]
    if record_key is not None and isinstance(data.get(record_key), dict):
        data[record_key].pop(name, None)
    _atomic_write(path, data)
    return "removed"


def _remove_kirocrew_entry(name: str, *, preferred: str | None = None) -> str:
    """Delete the server from ``<data home>/mcp.json`` -- :func:`_rmw_remove_entry`
    on the store. The row asks by its canonical alias, the file may hold the raw
    ``npm:@...`` spelling; the key comes from the read this call writes back.

    Its :data:`_SWITCHED_OFF_KEY` record goes with it, in the same write: a later
    install under the name is confirmed by its own switch, even with the same launch."""
    return _rmw_remove_entry(
        _kirocrew_mcp_json(), name, preferred=preferred, record_key=_SWITCHED_OFF_KEY
    )


def _remove_from_agent_file(path: Path, name: str, *, preferred: str | None = None) -> bool:
    """Delete a server entry from a rendered agent file.

    Used by the uninstall path so the entry doesn't linger in
    ``~/.kiro/agents/kirocrew.json`` / ``~/.claude/agents/kirocrew.mcp.json``
    — the rebuild uses the existing agent file as its merge base, so without
    this targeted delete, additive merging would keep the entry alive.
    Returns True when the file was modified.

    Read AND write under THIS FILE's own sidecar lock (``bridges._mcp_lock``,
    ``<path>.lock``), which the MCP transaction lock every caller already holds
    does NOT cover: that one guards ``~/.kiro/settings/mcp.lock``, while
    ``apps/bridges_mcp.py`` does whole-file read-modify-writes of this same rendered
    file under ``~/.kiro/agents/kirocrew.lock`` (app enable/disable, MCP
    (de)registration). Unlocked, an app registration that read the file BEFORE
    this delete and wrote its whole map back AFTER resurrects the entry — and a
    caller that pairs the purge with a grant revoke (Disconnect) has by then
    unlinked the artifacts, leaving a configured provider with a dead
    credential. Nothing heals it: ``rebuild_agent_config`` takes this same file
    as its merge base and reconciles only ``app:server`` keys under that lock.

    Order is transaction-lock-then-file-lock, the same order every other
    settings-lock holder uses when it reaches a kirocrew.json writer, and no
    path in the tree takes the file lock first — so there is no ABBA cycle. The
    flock is blocking, which is legal here because every caller of
    :func:`_purge_server_config` runs it in a worker thread
    (``_offload_config_write``, or the sweep's executor), never on the event loop.

    ``bridges._mcp_lock`` is imported lazily: ``apps.bridges`` imports back into
    the dashboard handlers, so a module-level import is circular.
    """
    if not path.is_file():
        return False
    from kiro_crew.apps.bridges import _mcp_lock as _agent_file_lock

    with _agent_file_lock(target=path):
        return _rmw_remove_entry(path, name, preferred=preferred) == "removed"


def _set_scope_entry(
    path: Path,
    name: str,
    *,
    enabled: bool,
    spec: dict | None = None,
    preferred: str | None = None,
) -> str:
    """Add/remove a server from a provider global file (kiro or CC).

    When enabled=True and the server is absent, adds the spec.  When
    enabled=False, removes the entry entirely (NOT soft-disable — the
    dashboard badge treats absent and disabled identically).

    ONE read-modify-write: "the server" is the key :func:`_resolve_key_from_read`
    computes from the read this call writes back -- the caller passes the row's
    canonical alias, the file may hold the raw slash-named key -- and *preferred*
    (the preflight's key) only breaks a tie the read itself cannot. Enabling
    clears the mute on that entry; removing deletes it; neither adds a second,
    alias-keyed copy beside a raw-keyed one. A read that stays ambiguous returns
    ``"ambiguous"`` and writes nothing: one of those keys may be a distinct
    server. A file that is not an MCP config document returns ``"corrupt"`` and
    writes nothing: treating it as empty would replace every server in it.
    """
    data = _load_config_for_update(path)
    if data is None:
        return "corrupt"
    servers = data["mcpServers"]
    try:
        key = _resolve_key_from_read(servers, name, preferred)
    except AmbiguousServerKey:
        return "ambiguous"
    entry = servers.get(key) if key is not None and isinstance(servers, dict) else None

    if enabled:
        if isinstance(entry, dict):
            # Already enabled; if the entry is muted (``true`` or a non-boolean
            # the launch predicate reads fail-closed), clear it.
            if mcp_entry_is_muted(entry):
                entry.pop("disabled", None)
                _atomic_write(path, data)
                return "enabled"
            return "noop"
        if spec is None:
            spec = _find_server_spec_anywhere(name)
        if spec is None:
            return "missing_spec"
        servers[name] = {k: v for k, v in spec.items() if k != "disabled"}
        _atomic_write(path, data)
        return "added"
    # enabled=False — hard remove.
    if key is None or not isinstance(entry, dict):
        return "noop"
    del servers[key]
    _atomic_write(path, data)
    return "removed"


def _tools_off_in(entry: dict) -> list[str] | None:
    """The tools *entry* switches off, or ``None`` when it has no list."""
    if "disabledTools" not in entry:
        return None
    tools = entry["disabledTools"]
    return [t for t in tools if isinstance(t, str)] if isinstance(tools, list) else []


def _inherited_disabled_tools(name: str) -> list[str]:
    """The tools a provider global switches off for *name* while the store lists none.

    Only from the shared entry the rebuild mounts: a store list replaces that one, and
    one further down never applies. Empty when that entry is the Kiro global's, whose
    list a session adds to whatever the store says.
    """
    mounted = _mounted_shared_entry(_shared_entries(name))
    if mounted is None or mounted.entry is None or mounted.field == "kiroGlobal":
        return []
    return _tools_off_in(mounted.entry) or []


def _set_tool_overrides(name: str, tool_overrides: dict[str, bool]) -> list[str]:
    """Apply per-tool enable/disable overrides to a server's entry in
    ``<data home>/mcp.json``.

    ``tool_overrides`` maps tool name → desired enabled state.  Disabled
    tools are added to the entry's ``disabledTools`` list; re-enabling
    removes them.  Creates the entry if absent (sourcing full spec from
    any scope so the server keeps loading).

    The entry is the one key :func:`_resolve_key_from_read` resolves from this
    call's own read, so the ``playwright-mcp`` row edits a raw
    ``npm:@playwright/mcp`` entry in place; a name that is the alias of several
    entries changes nothing. The raw entry is edited only while it is what the
    rebuild mounts under the row's name: when the Kiro global or a provider global
    declares ``playwright-mcp`` itself, that declaration is the mounted server and
    the raw key mounts beside it as ``playwright-mcp-2``, so the overrides go on a
    ``playwright-mcp`` store entry, seeded from that declaration, which the rebuild
    merges onto that mount.

    Returns a list of tool names whose state changed. A store that exists but is
    not a readable MCP config changes nothing and is not written, since writing
    back an empty read would drop every other server in it.
    """
    if not tool_overrides:
        return []
    data = _load_config_for_update(_kirocrew_mcp_json())
    if data is None:
        logger.warning("tool overrides for %r not applied: store mcp.json unreadable", name)
        return []
    servers = data.setdefault("mcpServers", {})
    try:
        key = _resolve_key_from_read(servers, name)
    except AmbiguousServerKey:
        return []
    declared: Any = None
    if key is not None and key != name:
        # The rebuild projects a raw key's list onto its alias only when no scope
        # declares the alias itself (``mcp_aliases.raw_tools_project_onto_alias``).
        shared = (_global_mcp_json(), *[s.global_json for s in _extra_mcp_scopes()])
        scopes = (_load_json_or_empty(path).get("mcpServers") for path in shared)
        declaring = [scope[name] for scope in scopes if isinstance(scope, dict) and name in scope]
        if declaring:
            key, declared = None, declaring[0]
    entry = servers.get(key) if key is not None else None
    if not isinstance(entry, dict):
        # Seed from the best-available spec so the server keeps its config. A
        # declaration the redirect above found is read from its own scope: until
        # the next rebuild the rendered spec may still mount the raw key's program
        # under the alias, and a store copy of that would outrank the declaration.
        if isinstance(declared, dict) and (declared.get("command") or declared.get("url")):
            base = declared
        else:
            base = _find_server_spec_anywhere(name) or {}
        entry = {k: v for k, v in base.items() if k != "disabled"}
        servers[name] = entry

    inherited = _inherited_disabled_tools(name)
    own = entry.get("disabledTools") if "disabledTools" in entry else inherited
    disabled = list(own or [])
    changed: list[str] = []
    for tool, tool_enabled in tool_overrides.items():
        if tool_enabled and tool in disabled:
            disabled.remove(tool)
            changed.append(tool)
        elif (not tool_enabled) and tool not in disabled:
            disabled.append(tool)
            changed.append(tool)

    # An empty list is written where dropping the key would bring the inherited one back.
    if disabled or inherited:
        entry["disabledTools"] = disabled
    else:
        entry.pop("disabledTools", None)

    if changed:
        _atomic_write(_kirocrew_mcp_json(), data)
    return changed
