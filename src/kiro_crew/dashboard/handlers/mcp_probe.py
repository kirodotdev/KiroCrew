"""Probing the configured servers, and what the listing routes report about them.

The probe cache and its single-flight background run, quarantine verdicts and re-probe
arming, stamping each row with its config state, the shareability measurement, and the
``GET /api/mcp``, ``/api/mcp/active``, ``/api/mcp/probe``, ``/api/mcp/measure`` and
``/api/mcp/quarantine/clear`` routes.

Part of the ``kiro_crew.dashboard.handlers.mcp`` family: callers and tests reach every
name here as ``kiro_crew.dashboard.handlers.mcp.<name>``, and a patch there reaches this
module too (:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping
from typing import Any

from aiohttp import web

from kiro_crew import mcp_quarantine, mcp_server_policy
from kiro_crew.agent import gateway_routed_names, kiro_agents_dir_path
from kiro_crew.agent_discovery import _read_agent_spec
from kiro_crew.agent_spec_format import iter_agent_spec_files
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.dashboard.handlers.mcp_agent_sync import (
    _app_owned_mcp_servers,
    _builtin_mcp_server_names,
)
from kiro_crew.dashboard.handlers.mcp_config_entries import _kirocrew_switched_off_names
from kiro_crew.dashboard.handlers.mcp_config_files import (
    _KIRO_GLOBAL_SURFACE,
    AmbiguousServerKey,
    _config_entry_for,
    _config_key_for,
    _global_mcp_json,
    _kirocrew_mcp_json,
    _load_json_or_empty,
    _string_identifier,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.mcp_discovery import (
    McpServerInfo,
    cached_probe_is_current,
    probe_metadata,
    redact_mcp_error,
    redact_mcp_headers,
)
from kiro_crew.mcp_error_hint import hint_for
from kiro_crew.mcp_gateway.rewriter import records_dir
from kiro_crew.sel import sel
from kiro_crew.session import process_shutdown_requested
from kiro_crew.user_json import loads_mcp_config

logger = logging.getLogger("kiro_crew.dashboard.handlers.mcp")


# ── MCP Servers ──


_mcp_probe_cache: list[dict] = []
_mcp_probe_ts: float = 0.0
_MCP_PROBE_CACHE_SECS = 10 * 60
_mcp_probe_in_progress = False
# Handle on the one probe allowed to be in flight. `_mcp_probe_in_progress` is
# the flag the request handlers below consult to avoid STACKING a re-probe; this
# is the joinable object that makes `_bg_mcp_probe` single-flight, which the flag
# alone cannot do (a caller cannot await a bool).
_mcp_probe_task: asyncio.Task[None] | None = None


def _quarantine_verdicts(rows: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Extract ``(name, status, error)`` triples from probe rows.

    Every server is counted. An earlier revision filtered this to the servers an
    unmount could safely touch, so no badge could claim an unmount that did not
    happen -- but nothing is unmounted now, so the count is a plain diagnostic and
    withholding it from some servers would only hide information.

    A ``declared`` row is DROPPED, though, because its status is not a verdict.
    When a managed server cannot be probed under the sandbox, discovery lists the
    tools the package declares and reports ``ok`` with ``probeMode: "declared"``
    -- its own comment says "nothing verified the server can START". Passing that
    ``ok`` through would delete a real failure streak without a single successful
    handshake, so a server broken for a week would look healthy the moment the
    sandbox went unavailable. Dropping it also means such a round cannot ADD to
    the count: no handshake was attempted, so there is no outcome either way.
    This is the same rule that excludes ``needs_auth`` -- only a status that
    actually reports a handshake attempt may move the counter.

    A ``refused`` row is dropped too. The server started and answered the
    handshake with an error, such as an upstream sign-in that expired. The
    quarantine exists to stop re-spawning a server that wedges, and this one
    exits at once; counting it left a server excluded after its user signed in
    again, since an excluded server is never probed back to ``ok``. Its row still
    shows the error, and the next pass re-probes it.
    """
    return [
        (str(r.get("name") or ""), str(r.get("status") or ""), str(r.get("error") or ""))
        for r in rows
        if str(r.get("name") or "") and str(r.get("probeMode") or "") not in ("declared", "refused")
    ]


def _arm_reprobe(request: web.Request) -> None:
    """Create the background re-probe task and keep a strong reference to it.

    Call this LAST in a handler, after every ``await`` it performs. The task can
    finish quickly, and its done-callback removes itself from
    ``state._background_tasks`` -- so a handler that creates it and then awaits
    anything before returning can hand over the loop, let the task complete, and
    return having erased the only evidence that a reprobe was armed. The caller
    sets ``_mcp_probe_in_progress`` at its decision point instead, which is what
    actually prevents a second concurrent probe.
    """
    state: DashboardState = request.app["state"]
    task = asyncio.create_task(_bg_mcp_probe(state))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


# Server name -> the cached identity a config-edit re-probe was last armed
# against. See ``_edited_since_probe``.
_mcp_reprobe_armed_for: dict[str, str] = {}


def _edited_since_probe(servers: list[McpServerInfo]) -> dict[str, str]:
    """Rows whose cached probe predates a config edit, not yet re-probed for it.

    A config edit makes the discovery cache refuse its entry, so the row reads
    ``unknown`` with no tools, or ``outdated`` when only a key changed. The name is still in the handler cache, so the
    unseen-name check never fires, and without this the row stays empty until
    the handler TTL lapses.

    Returned rather than recorded: the caller records them only once it has
    actually armed a probe, so a request that finds one already in flight does
    not mark the edit handled by a probe that read the config before it.

    Keyed on what the CACHED entry was read with, so each edit arms at most once. Some rows are
    never re-probed by ``probe_all`` (one whose env names a ``secret://`` value is
    refused before any spawn and never cached), so their entry stays mismatched
    indefinitely; comparing against the current config instead would re-arm a
    full fan-out on every request for as long as that lasts.
    """
    live = {s.name for s in servers if not s.disabled}
    for name in [n for n in _mcp_reprobe_armed_for if n not in live]:
        del _mcp_reprobe_armed_for[name]
    targets: dict[str, str] = {}
    for srv in servers:
        if srv.disabled or cached_probe_is_current(srv, status=True):
            continue
        meta = probe_metadata(srv.name)
        if meta is None:
            continue
        read_with = f"{meta.identity}\0{meta.keys}"
        if _mcp_reprobe_armed_for.get(srv.name) != read_with:
            targets[srv.name] = read_with
    return targets


def _probe_currency() -> dict[str, bool]:
    """Name -> whether the discovery cache's entry fits the current config. BLOCKING.

    For readers that take probe metadata by NAME alone, such as
    ``_assess_server``: without it they ground a verdict about the configured
    target in a handshake with the previous one. A name absent here has no row
    in ``list_servers()`` to compare against, and callers keep reading it.
    """
    from kiro_crew.mcp_discovery import list_servers

    return {s.name: cached_probe_is_current(s) for s in list_servers()}


def _probe_view() -> tuple[dict[str, bool], frozenset[str]]:
    """``_probe_currency``, plus the names a measure pass can probe. BLOCKING.

    One ``list_servers()`` read for both. A row gets the handshake its verdict
    needs only from a probe of its exact name, and a pass never probes a row that
    is switched off, has no command, is left out by ``probe_all`` after repeated
    failures (a pre-flight does not fill the probe cache), or names a
    ``secret://`` value in its env (``probe_server`` refuses that one every time).
    """
    from kiro_crew.mcp_discovery import _spawn_excluded, list_servers
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys

    servers = list_servers()
    held = _spawn_excluded(servers)
    probeable = frozenset(
        s.name
        for s in servers
        if not s.disabled and s.command and s.name not in held and not secret_reference_keys(s.env)
    )
    return {s.name: cached_probe_is_current(s) for s in servers}, probeable


def _recheck_routed(rows: list[dict[str, Any]], servers: list[McpServerInfo]) -> None:
    """Re-ask the gateway routing for every ``routed`` row; blocking.

    A ``routed`` row reaches this table from ``_mcp_probe_cache``, which holds
    for ``_MCP_PROBE_CACHE_SECS``, while routing can be turned off at any time
    and nothing re-probes on that. So the answer is read again here, once per
    request and only when a row reads ``routed``: a server the gateway does not
    serve at read time goes back to the not-probed row (``outdated`` with its
    reason), the same row the probe gives it. Reads config and the overlay,
    never a secret.
    """
    from kiro_crew.mcp_discovery_probe import secret_reference_refusal
    from kiro_crew.mcp_gateway.secret_uri import (
        routed_for_secret_reference,
        secret_reference_keys,
    )

    try:
        routed = gateway_routed_names()
    except Exception:  # noqa: BLE001 -- cannot tell means not routed
        logger.debug("Could not read MCP gateway routing", exc_info=True)
        routed = frozenset()
    env_by_name = {s.name: s.env for s in servers}
    for d in rows:
        name = str(d.get("name") or "")
        if d.get("status") != "routed" or routed_for_secret_reference(name, routed):
            continue
        keys = secret_reference_keys(env_by_name.get(name))
        d["status"] = "outdated" if keys else "unknown"
        d["error"] = secret_reference_refusal(keys) if keys else ""


def _annotate_quarantine(rows: list[dict[str, Any]], servers: list[McpServerInfo]) -> None:
    """Stamp ``probeFailures`` / ``probeFailing`` onto rows that have a record.

    The same rows also get ``lastError`` and ``lastFailedAt`` from the record, and
    ``lastErrorHint`` (a catalog key from ``mcp_error_hint``) when the saved error
    has a known shape. A record exists only while the latest verdict is a failure,
    so a row whose probe later passes carries none of the three.

    Only a record whose launch is the row's configured one in *servers* counts,
    the rule ``mcp_discovery._spawn_excluded`` holds a server back by. Records are
    keyed by name, so a server removed and added again, or edited, would otherwise
    show the old launch's error, which no probe of the new launch ever clears when
    it answers ``needs_auth``. A record that names no launch matches nothing.

    Applied at RESPONSE time rather than baked into the cached rows, so
    resetting a server's count shows up on the next poll instead of waiting for a
    re-probe (a reset the UI cannot see reads as a broken button).

    Servers with no failures on file get neither key, so a healthy fleet's wire
    shape is byte-identical to before this feature.

    Reads the store, so every caller runs it OFF the event loop -- see the
    ``asyncio.to_thread`` at each call site, which callers skip entirely for an
    empty row list.
    """
    if not rows:
        return
    from kiro_crew.mcp_discovery import _probe_identity
    from kiro_crew.security import redact

    try:
        snap = mcp_quarantine.snapshot()
    except Exception:
        logger.debug("cannot read MCP quarantine state", exc_info=True)
        return
    launches = {s.name: _probe_identity(s) for s in servers}
    for row in rows:
        name = str(row.get("name") or "")
        state = snap.get(name)
        probed = probe_metadata(name)
        if probed and probed.identity != launches.get(name):
            probed = None
        if state and state.get("launch") == launches.get(name):
            row["probeFailures"] = state["fails"]
            row["probeFailing"] = state["failing"]
            # Only a probe round records its verdicts. A chat's sign-in check and an app's
            # probe answer into the probe cache alone, so that is read first. Its
            # `needs_auth` or `error` is the latest verdict and needs no time check: each
            # probe replaces the one before, and `probed_at_wall` is then the last good
            # tool list's. A `declared` ok is no answer.
            if probed and probed.status in ("needs_auth", "error"):
                row["answeredSinceFailure"] = probed.status == "needs_auth"
            else:
                row["answeredSinceFailure"] = state["answered"] or bool(
                    probed
                    and probed.status == "ok"
                    and probed.probe_mode == "handshake"
                    and probed.probed_at_wall > state["lastFailedAt"]
                )
            if state["lastError"]:
                # The store keeps the probe's text as written; the list's own `error`
                # goes through `redact` before it leaves, so this copy does too.
                row["lastError"] = redact(state["lastError"])
                row["lastErrorHint"] = hint_for(state["lastStatus"], state["lastError"])
            if state["lastFailedAt"]:
                row["lastFailedAt"] = state["lastFailedAt"]
        # The latest answer's own hint, when the store gave none: with the threshold
        # at 0 it keeps no record, and its copy of the text is the redacted one.
        if (
            not row.get("lastErrorHint")
            and probed
            and probed.status == "error"
            and probed.error_hint
        ):
            row["lastErrorHint"] = probed.error_hint


def _annotate_agent_drops(rows: list[dict[str, Any]]) -> None:
    """Stamp what the latest default-agent rebuild left out onto its rows.

    ``agentDropped`` on a server left out because its program was not found.
    Recorded keys may be raw spec names while rows use canonical aliases.
    Exact-name matches win over aliases; cached notes are refreshed each time.
    ``ownEntryUnused`` on an edition server's row whose name the user's own entry
    also declares for another server, which the agent therefore does not run.
    A row the user switched off gets neither note: the record may predate the switch,
    because a toggle runs no rebuild.
    """
    from kiro_crew.mcp_dropped_servers import load_dropped, load_unused_own
    from kiro_crew.mcp_utils import mcp_server_alias

    drops = load_dropped()
    aliased_drops = {mcp_server_alias(key): drop for key, drop in drops.items()}
    unused = load_unused_own()
    aliased_unused = {mcp_server_alias(key): rec for key, rec in unused.items()}
    for row in rows:
        row.pop("agentDropped", None)
        row.pop("ownEntryUnused", None)
        name = row.get("name")
        if not isinstance(name, str) or row.get("enabled") is False:
            continue
        drop = drops.get(name) or aliased_drops.get(mcp_server_alias(name))
        if drop is not None:
            row["agentDropped"] = drop
        own = unused.get(name) or aliased_unused.get(mcp_server_alias(name))
        if own is not None:
            row["ownEntryUnused"] = own


def _record_probe_verdicts(rows: list[dict[str, Any]], servers: list[McpServerInfo]) -> None:
    """Fold probe rows into the store, each under the launch *servers* probed.

    One function so ONE ``to_thread`` covers both halves. Passing
    ``_quarantine_verdicts(rows)`` as an argument to ``to_thread`` evaluated it on
    the event loop, and that filter reads up to three MCP scope files to decide
    eligibility -- so the loop paid for those reads on every probe round.

    *servers* are the probed objects the rows were built from; their launch is
    what lets a changed command leave the quarantine (``mcp_quarantine``).

    A round is recorded once its slowest server is done, so a check outside it can
    have reached a server after the round's own probe of it failed. Such a cached
    handshake is newer than the server's ``probed_at`` and marks its failure answered.
    """
    from kiro_crew.mcp_discovery import _probe_identity

    launches = {s.name: _probe_identity(s) for s in servers}
    answered = {
        s.name
        for s in servers
        if (probed := probe_metadata(s.name))
        and probed.identity == launches[s.name]
        and probed.status == "ok"
        and probed.probe_mode == "handshake"
        and probed.probed_at_wall > s.probed_at
    }
    mcp_quarantine.record_verdicts(_quarantine_verdicts(rows), launches, answered)


def _kirocrew_mcp_servers() -> dict[str, Any]:
    """The Kiro Crew store's ``mcpServers`` map, or ``{}`` when it is not a map.

    Blocking file I/O: the request handlers call it through ``asyncio.to_thread``.
    A hand-edited store can hold a list or a string under ``mcpServers``; the
    empty map keeps every reader on the ``.get`` path instead of raising.
    """
    servers = _load_json_or_empty(_kirocrew_mcp_json()).get("mcpServers", {})
    return servers if isinstance(servers, dict) else {}


def _rows_for_config_key(
    servers: list[Any], name: str, keys: Mapping[str, Any] | None = None
) -> list[Any]:
    """The listed row that the config key *name* is shown as, or ``[]``.

    The list shows a slash-named key under its alias (``rf-t4/slash`` as
    ``rf-t4-slash``), while a caller may name the key the file holds, as
    ``/api/mcp/toggle`` accepts. Only a key some scope file holds counts. The row
    must stand for that key (:func:`_config_key_for`): a row that folds several
    keys and holds none under its own name raises :class:`AmbiguousServerKey`, so
    the probe never runs an entry other than the one named. Only the keys of *keys*
    are read; the merged ``mcpServers`` map is read here when it is not given.

    Blocking file I/O: the handler calls it through ``asyncio.to_thread``.
    """
    from kiro_crew.mcp_discovery import _load_mcp_json
    from kiro_crew.mcp_utils import mcp_server_alias

    if keys is None:
        keys = _load_mcp_json()
    if name not in keys:
        return []
    alias = mcp_server_alias(name)
    if _config_key_for(keys, alias) != name:
        return []
    return [s for s in servers if s.name == alias]


def _read_global_mcps() -> Any:
    """The ``mcpServers`` value of ``~/.kiro/settings/mcp.json``, or ``{}``.

    Blocking file I/O: the probe and the listing handlers call it through
    ``asyncio.to_thread``, so a slow home directory stalls only a worker
    thread. A missing or unparsable file reads as ``{}``.

    The read retries the Windows window in which a writer's ``os.replace``
    makes the open fail with ``PermissionError``. A ``PermissionError`` that
    outlasts the retry propagates: the listing routes answer it with a
    retryable 503, because folding it into ``{}`` would show every server as
    enabled mid-write.
    """
    from kiro_crew.atomic_write import read_bytes_with_retry

    try:
        raw = read_bytes_with_retry(_global_mcp_json()).decode("utf-8")
        data = loads_mcp_config(raw, jsonc=True, blank_ok=True)
        return data.get("mcpServers", {})
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _stamp_config_state(
    d: dict[str, Any],
    global_mcps: Any,
    kirocrew_mcps: Any,
    builtin_names: frozenset[str] = frozenset(),
    app_owned: Mapping[str, str] | None = None,
    switched_off: frozenset[str] = frozenset(),
) -> None:
    """Stamp the config-derived fields onto one serialized server row.

    ``enabled`` folds every place a disable can live -- the Kiro-global
    ``mcp.json``, the Kiro Crew store, and the row's own aggregate ``disabled``
    flag (``list_servers`` sets it from every scope) -- and a disabled row reads
    ``status: "disabled"``; ``kirocrewManaged`` says whether the store holds the
    entry, which is what gates the table's Edit action.

    ``disabledIn`` says WHICH scope switched the row off, because the table's
    two disabled states need opposite controls and cannot be told apart from
    ``enabled`` + ``kirocrewManaged``: ``"kirocrew"`` is a disable in Kiro
    Crew's own store, which the Kiro Crew scope badge + Apply lifts (the consent
    step); ``"shared"`` is a disable in a config this panel does not write for
    enable -- the shared Kiro ``mcp.json`` the IDE edits, or a provider global
    -- so the row is inert here. A row disabled in BOTH reads ``"shared"``:
    lifting the store's flag would leave the shared flag standing, so offering
    the consent step would offer a re-enable that cannot land. The same rule
    holds when the shared flag sits in a provider global this helper never
    reads: ``list_servers`` records that verdict on the row (``disabledInShared``,
    consumed here), so a store disable never masks it. ``None`` when
    enabled. ``disabledInFile`` names the file to edit (``~/.kiro/settings/mcp.json``,
    the constant display form -- never resolved here) when the shared flag is
    the Kiro-global one; ``None`` otherwise, including a disable only the
    aggregate flag reports (a provider global), which the table words as "the
    shared MCP config".

    ``disabledToolsShared`` lists the tools the Kiro-global file switches off. They are
    in ``disabledTools`` too, whatever the store lists: a session adds the two together,
    so no edit of the store turns one of them on.

    ``switchedOffWhileOn`` marks a ``"kirocrew"`` row named in *switched_off*
    (:func:`_kirocrew_switched_off_names`): one All on may switch back on.

    Both maps are read by the ONE key the row stands for
    (:func:`_config_entry_for`): its exact key, else the single raw key whose
    alias it is (``npm:@playwright/mcp`` for the row ``playwright-mcp``). An
    ambiguous name stamps nothing from that map; the row's own aggregate flags
    still carry the disable.

    Pure: no filesystem call -- not a stat, not a home-directory resolution --
    because this runs on the event loop for every row of every listing and probe
    response. The pin is ``test_stamp_config_state_never_touches_the_filesystem``.

    Every "is it off" read here is :func:`mcp_entry_is_muted`, the launch
    predicate the gateway rewriter, the session projections and
    ``list_servers`` share -- FAIL-CLOSED, so ``"disabled": "false"`` (a string)
    is a disable, not a switch that failed to take. A row muted by such a value
    also carries ``disabledReason: "invalid"`` (``None`` otherwise): for the
    Kiro-global and store scopes it is read off the value in hand; for a disable
    only the aggregate flag reports, it is ``list_servers``' own verdict over
    the scopes it read. The table then says "invalid value in <file>", because
    the operator's fix is to repair the value, not to flip a switch.

    One helper for ``GET /api/mcp`` AND both probe paths, because the probe
    response REPLACES the table's list on the client rather than overlaying it.
    Stamped from the global file alone, a probe row for a store-disabled server
    came back ``enabled: true`` and flipped the row live until the next GET, and
    a row without ``kirocrewManaged`` lost its Edit action for the same interval.

    Either map may come from a hand-edited file whose ``mcpServers`` is not a
    mapping; a non-dict reads as an empty map rather than failing the whole
    response after the probe fan-out already ran.
    """
    if not isinstance(global_mcps, dict):
        global_mcps = {}
    if not isinstance(kirocrew_mcps, dict):
        kirocrew_mcps = {}
    name = str(d.get("name") or "")
    # By raw key OR alias: the row is canonical, the files are not.
    spec = _config_entry_for(global_mcps, name) or {}
    kc_spec = _config_entry_for(kirocrew_mcps, name)
    d["kirocrewManaged"] = kc_spec is not None
    # One of Kiro Crew's own servers: the table locks its off switch.
    d["builtin"] = name in builtin_names
    # An installed app's server: the table has no Uninstall for it, and names
    # the app whose removal is the one that removes the server.
    if app_owned and (app := app_owned.get(name)):
        d["app"] = app
    # A raw key's list is another server's when the store holds the row's name itself.
    listing = global_mcps.get(name) if name in kirocrew_mcps else spec
    tools_off = listing.get("disabledTools") if isinstance(listing, dict) else None
    shared_tools = (
        [t for t in tools_off if isinstance(t, str)] if isinstance(tools_off, list) else []
    )
    d["disabledToolsShared"] = shared_tools
    if shared_tools:
        have = d.get("disabledTools")
        have = [t for t in have if isinstance(t, str)] if isinstance(have, list) else []
        d["disabledTools"] = list(dict.fromkeys([*have, *shared_tools]))
    shared_off = mcp_entry_is_muted(spec)
    store_off = mcp_entry_is_muted(kc_spec)
    is_disabled = shared_off or store_off or d.get("disabled") is True
    # ``list_servers``' verdict for a disable neither map in hand explains.
    row_reason = d.get("disabledReason") if d.get("disabledReason") == "invalid" else None
    # ``list_servers``' verdict that a scope this panel does not write for enable
    # -- the Kiro-global file or a PROVIDER global -- mutes the row. Consumed
    # here: the table reads ``disabledIn``, and this is its one input the two
    # maps in hand cannot supply. Without it a server disabled in a provider
    # global AND the store read ``"kirocrew"``, so Apply lifted the store flag
    # and the provider-global flag stood: a re-enable that could not land.
    row_shared = d.pop("disabledInShared", None) is True
    d["enabled"] = not is_disabled
    d["disabledIn"] = None
    d["disabledInFile"] = None
    d["disabledReason"] = None
    d["switchedOffWhileOn"] = False
    if not is_disabled:
        return
    d["status"] = "disabled"
    if store_off and not shared_off and not row_shared:
        d["disabledIn"] = "kirocrew"
        d["switchedOffWhileOn"] = name in switched_off
        d["disabledReason"] = _invalid_flag_reason(kc_spec)
        return
    d["disabledIn"] = "shared"
    if shared_off:
        # The constant, not ``display_path(_global_mcp_json())``: this runs on the
        # event loop for every row of every listing and probe response, and the
        # resolver stats the home directory (``Path.home().resolve()``) -- a slow
        # home mount would stall the gateway and its heartbeat. The file is the
        # Kiro-global one by construction, so its display form is a constant.
        d["disabledInFile"] = _KIRO_GLOBAL_SURFACE
        d["disabledReason"] = _invalid_flag_reason(spec)
    else:
        d["disabledReason"] = row_reason


def _invalid_flag_reason(entry: Any) -> str | None:
    """``"invalid"`` when a MUTED *entry* is muted by a non-boolean ``disabled``.

    Only called for an entry :func:`mcp_entry_is_muted` already answered True
    for, so a boolean here can only be ``True`` -- a real switch, no reason to
    add -- and anything else (``"false"``, ``1``, ``null``) is the config error
    the row should name.
    """
    flag = entry.get("disabled") if isinstance(entry, dict) else None
    return None if isinstance(flag, bool) else "invalid"


async def _bg_mcp_probe(state: DashboardState | None) -> None:
    """Populate the MCP probe cache — SINGLE-FLIGHT.

    Two independent boot paths reach this: ``dashboard/server.py`` fires it as a
    background task once the port is bound, and ``slack/gateway_runtime/service_boot.py`` awaits it
    before warming sessions (kiro-cli reads mcp.json at spawn time). Without a
    join, boot spawns and handshakes EVERY enabled MCP server twice — doubling
    the subprocess churn, doubling occupancy of probe_all()'s concurrency
    semaphore (so the first URL waits longer), and giving each server two
    chances to trip a rate limit or an auth prompt.

    ``_mcp_probe_in_progress`` could not close this on its own: it was written
    but never read here, and a bool cannot be awaited, so the second caller had
    nothing to wait on. The task handle can be, so both callers get one fan-out
    and both still return only once the cache is populated.

    The join is SHIELDED so a caller giving up (gateway wraps this in
    ``wait_for`` with a timeout) abandons its own wait without cancelling the
    probe mid-handshake — the fan-out completes and the cache is populated for
    whoever asks next, which is what the boot path's
    "continuing without full probe" message already implies.

    *state* is the dashboard the result is for: its sessions decide whether the
    round overlapped a shutdown, and its open tabs are told when the cache is
    filled. ``None`` probes with neither.
    """
    global _mcp_probe_task

    inflight = _mcp_probe_task
    if inflight is not None and not inflight.done():
        await asyncio.shield(inflight)
        return

    task = asyncio.ensure_future(_run_mcp_probe(state))
    _mcp_probe_task = task
    await asyncio.shield(task)


async def _run_mcp_probe(state: DashboardState | None) -> None:
    """The probe fan-out itself. Reached only through `_bg_mcp_probe`.

    A round that fills the cache pushes an ``mcp_servers`` refresh frame, so an
    open MCP Servers tab re-reads ``GET /api/mcp`` and shows the verdicts without
    a reload. That re-read finds the cache fresh and arms no further probe. A
    round that fails pushes nothing: the cache it would announce did not change.
    """
    global _mcp_probe_ts, _mcp_probe_in_progress
    _mcp_probe_in_progress = True
    try:
        # circular import: mcp_discovery defers imports of kiro_crew.agent
        # which shares state with this module, so importing it at module top
        # would cycle. Kept in-function like the other function-local mcp_discovery
        # imports in this module; noqa: F811 for their same-named imports.
        # Local import: a module-level name would be served by this module's facade.
        from kiro_crew.apps.starting_servers import wait_for_starting_app_servers
        from kiro_crew.mcp_discovery import probe_all  # noqa: F811

        await wait_for_starting_app_servers()
        if process_shutdown_requested(state.sessions if state is not None else None):
            # A stop ends that wait too: a server started now would outlive the gateway.
            return
        global_mcps: dict[str, Any] = await asyncio.to_thread(_read_global_mcps)
        kirocrew_mcps = await asyncio.to_thread(_kirocrew_mcp_servers)
        switched_off = await asyncio.to_thread(_kirocrew_switched_off_names)
        builtin = await asyncio.to_thread(_builtin_mcp_server_names)
        app_owned = await asyncio.to_thread(_app_owned_mcp_servers)

        # Route through probe_all() so the fan-out is bounded by its
        # PROBE_MAX_CONCURRENCY semaphore. An
        # unbounded gather here floods the loop's default executor during a
        # network blip and can starve the heartbeat into a watchdog _exit.
        probed = await probe_all()
        overlapped_shutdown = process_shutdown_requested(
            state.sessions if state is not None else None
        )
        result: list[dict[str, Any]] = []
        for s in probed:
            d = s.to_dict()
            _stamp_config_state(d, global_mcps, kirocrew_mcps, builtin, app_owned, switched_off)
            result.append(d)
        if result:
            if not overlapped_shutdown:
                await asyncio.to_thread(_record_probe_verdicts, result, probed)
            await asyncio.to_thread(_annotate_quarantine, result, probed)
        _mcp_probe_cache[:] = result
        _mcp_probe_ts = time.time()
        logger.info("MCP probe complete: %d servers", len(result))
        if state is not None:
            state.push_refresh("mcp_servers")
            if not overlapped_shutdown:
                _start_first_sight_measure(state, probed)
    except Exception:
        logger.debug("Background MCP probe failed", exc_info=True)
    finally:
        _mcp_probe_in_progress = False


def _start_first_sight_measure(state: DashboardState, probed: list[Any]) -> None:
    """Measure, in the background, servers this probe round saw with no verdict yet.

    Runs after the round at gateway start and after the round a newly added
    server triggers, so the Sharing view's "Measure" press is needed only for
    what a budgeted pass has not reached. Its own task, so the probe's waiters
    (the boot path awaits the probe) never wait on the pre-flight.
    """
    task = asyncio.create_task(_measure_first_sight(state, list(probed)))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _measure_first_sight(state: DashboardState, probed: list[Any]) -> None:
    """One budgeted pre-flight pass over :func:`evaluate.first_sight` of *probed*."""
    # Deferred for the boot-path import cost named in ``_evaluate_shareability``.
    from kiro_crew.mcp_gateway.evaluate import evaluate_new_servers, first_sight

    try:
        due = first_sight(probed)
        if not due:
            return
        runtime = await asyncio.to_thread(
            lambda: records_dir(KiroCrewConfig.load().mcp_gateway.socket_path)
        )
        measured: list[int] = []
        await evaluate_new_servers(due, runtime, on_progress=lambda m, _a, _t: measured.append(m))
        # Only a pass that stored a verdict changes what the page shows.
        if measured and measured[-1]:
            state.push_refresh("mcp_servers")
    except Exception:
        logger.debug("first-sight shareability pass failed", exc_info=True)


async def api_mcp_servers(request: web.Request) -> web.Response:
    """GET /api/mcp — list configured MCP servers with enabled state.

    Inventory comes from ``list_servers()``, which merges the agent config's
    ``mcpServers``, the scope-tagged ``mcp.json`` files (Kiro Crew data home
    and ``~/.kiro/settings/mcp.json``), and provider-global entries. This
    handler describes what the DASHBOARD shows; it makes no claim about which
    of these sources kiro-cli itself loads at session time — that is backend
    behaviour this repo cannot verify: agent-level and disabled entries have
    been seen initializing there anyway.
    """
    global _mcp_probe_in_progress
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "mcp_servers")
    if denied is not None:
        return denied
    from kiro_crew.mcp_discovery import list_servers  # circular import

    # Off the loop: it reads every scope's config file, like the other reads here.
    servers = await asyncio.to_thread(list_servers)

    # Kick off a background re-probe if the handler cache is stale. When it
    # finishes, its refresh frame makes an open tab read this route again.
    now = time.time()
    stale = now - _mcp_probe_ts > _MCP_PROBE_CACHE_SECS

    # Overlay handler-level probe cache (last successful probe results)
    # so that "outdated" from the expired discovery cache is replaced with
    # the actual last-known status.  Without this, every page load after
    # 30 min shows "Outdated" even though the servers are healthy.
    cached_by_name: dict[str, dict] = {s["name"]: s for s in _mcp_probe_cache}

    # Also re-probe if a new server appeared (e.g. fresh install from AIM
    # Browse) so status transitions from "Unknown" to "ok"/"error" as soon as
    # that probe finishes, without waiting out the cache TTL.
    #
    # Only consider rows probe_all() would actually PROBE. It never spawns a
    # consent-disabled server, so a disabled row enters _mcp_probe_cache only
    # as an unprobed ``status: "disabled"`` placeholder (or not at all, from a
    # cache filled before the server was disabled) -- its presence says nothing
    # about freshness, and comparing the unfiltered list against the cache would
    # treat a disabled server as "new" on EVERY request, bypassing the cache TTL
    # and leaving a full spawn fan-out permanently in flight for anyone with one
    # disabled server. Applying probe_all's own spawn filter here keeps the
    # freshness check and the cache contents talking about the same set.
    if not stale:
        for srv in servers:
            if srv.disabled:
                continue
            cached = cached_by_name.get(srv.name)
            # A ``disabled`` placeholder is not a probe: the server was withheld
            # from the spawn set when the cache was filled. An enabled row behind
            # one -- the operator re-enabled the server inside the TTL -- has never
            # been probed, so it re-arms the fan-out exactly like an absent row.
            if cached is None or cached.get("status") == "disabled":
                stale = True
                break

    # NOTE: the reprobe is decided AND armed at the very end of this handler, not
    # here. See the block above the return.

    # Read global mcp.json for disabled state
    try:
        global_mcps: dict[str, Any] = await asyncio.to_thread(_read_global_mcps)
    except PermissionError:
        logger.warning("GET /api/mcp: mcp.json stayed unreadable after retries", exc_info=True)
        return web.json_response(
            {"error": "MCP config is busy; retry", "code": "mcp_config_busy"}, status=503
        )
    # Kiro Crew-scope entries: disabled state (consent-disabled installs and
    # custom adds live only here) + which rows the JSON editor can manage.
    # Off the loop, like the probe and probe-cache sites: the helper is blocking
    # file I/O (``read_text`` + ``json.loads``), and this handler runs for every
    # page load -- a slow data-home mount would stall the loop and its heartbeat.
    kirocrew_mcps = await asyncio.to_thread(_kirocrew_mcp_servers)
    switched_off = await asyncio.to_thread(_kirocrew_switched_off_names)
    builtin = await asyncio.to_thread(_builtin_mcp_server_names)
    app_owned = await asyncio.to_thread(_app_owned_mcp_servers)
    result: list[dict] = []
    for s in servers:
        d = s.to_dict()
        # Prefer handler cache status over discovery cache "outdated". A cached
        # ``disabled`` placeholder carries no observation, so it never overlays a
        # row that is enabled now; a row still disabled reads ``disabled`` from
        # its own config state below.
        #
        # Also gated on the discovery cache's own identity check. This cache is
        # keyed on the server NAME, same as that one, and it outlives the
        # discovery TTL on purpose — so on a config edit it is the path that would
        # put the PREVIOUS target's tools back onto the row, one layer above the
        # check that just refused them. "unknown" is exactly what a refused entry
        # reports, so without the gate the edit is invisible here for as long as
        # this cache holds, and the row renders "ok" with no probedAt: an undated
        # Online, which is the state ``probed_at`` exists to rule out.
        cached = cached_by_name.get(s.name)
        if (
            cached
            and cached.get("status") != "disabled"
            and d["status"] in ("outdated", "unknown")
            and cached_probe_is_current(s, status=True)
        ):
            d["status"] = cached.get("status", d["status"])
            d["tools"] = cached.get("tools", d["tools"])
            d["error"] = cached.get("error", d["error"])
        _stamp_config_state(d, global_mcps, kirocrew_mcps, builtin, app_owned, switched_off)
        err = d.get("error")
        if err:
            from kiro_crew.security import redact

            err = redact(err)
            d["error"] = err
        result.append(d)
    if any(d.get("status") == "routed" for d in result):
        await asyncio.to_thread(_recheck_routed, result, servers)
    # Annotated HERE too, not only on the probe endpoints. This is the endpoint
    # the MCP table loads from, so without it a quarantined server rendered as a
    # plain failing row until the user happened to press Probe -- the badge
    # reporting the failure streak, and the only control that resets it, were
    # both absent on the surface a user actually lands on.
    if result:
        await asyncio.to_thread(_annotate_quarantine, result, servers)
        await asyncio.to_thread(mcp_server_policy.annotate_rows, result, servers)
        await asyncio.to_thread(_annotate_owner_sign_in, result)
        await asyncio.to_thread(_annotate_unconfigured_connection, result)
        await asyncio.to_thread(_annotate_crew_sign_in_card, result)
        await _annotate_kas_chat_sign_in(result)
        await _annotate_harness_sign_in(result, servers)
        await asyncio.to_thread(_annotate_agent_drops, result)
        from kiro_crew.dashboard.handlers.mcp_client_secret import annotate_client_secret

        await asyncio.to_thread(annotate_client_secret, result, servers)

    # Decide AND arm the re-probe here, at the very end, all synchronously.
    #
    # Three constraints have to hold at once and this is the only ordering that
    # satisfies all three:
    #   * nothing may await between the flag TEST and the flag SET, or two
    #     concurrent requests both arm a probe and a full spawn fan-out runs
    #     twice,
    #   * nothing may await between the task being CREATED and the handler
    #     returning, or a fast probe completes and its done-callback drops it
    #     from ``_background_tasks`` before the caller can see it was armed,
    #   * the flag must not be set on a path that fails to create the task, or it
    #     stays True for the life of the process and no re-probe ever runs again.
    # Placing the whole decision after the last await makes the test/set/create
    # sequence atomic on a single-threaded loop, so all three hold by
    # construction rather than by bookkeeping.
    edited = _edited_since_probe(servers)
    if (stale or edited) and not _mcp_probe_in_progress:
        _mcp_probe_in_progress = True
        _arm_reprobe(request)
        _mcp_reprobe_armed_for.update(edited)
    return web.json_response(result)


def _live_backend_of_slot(request: web.Request) -> str:
    """The backend the live session of the ``?slot=`` chat runs on, else kiro-cli's.

    Read from the session itself (``capabilities_of(provider).backend``), never
    from a value the caller sends. The slot key only selects which session to ask:
    a missing or unknown slot, one with no live session, a backend this build does
    not know, and an app caller that does not own the slot and its session
    (``slot_ownership.app_owns_slot_session``, the rule the per-slot routes apply)
    all answer ``ACP_BACKEND_KIRO``, which is what this endpoint assumed before.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO, ACP_BACKENDS_KNOWN
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.slot_ownership import app_owns_slot_session

    name = (request.query.get("slot") or "").strip()
    state = request.app.get("state")
    slot = getattr(state, "_slots", {}).get(name) if name else None
    if slot is None:
        return ACP_BACKEND_KIRO
    request_app = request.get("app", "")
    if request_app and not app_owns_slot_session(request_app, slot):
        return ACP_BACKEND_KIRO
    try:
        provider = state.sessions.get_provider(effective_session_key(slot))
    except (AttributeError, KeyError):
        return ACP_BACKEND_KIRO
    backend = capabilities_of(provider).backend
    return backend if backend in ACP_BACKENDS_KNOWN else ACP_BACKEND_KIRO


def _agent_mcp_server_names(agent: str, backend: str) -> list[str] | None:
    """The sorted names of the servers *backend* mounts for the user-level spec *agent*.

    The spec's own ``mcpServers``, and the enabled servers of the global
    ``mcp.json`` that its ``includeMcpJson`` opt-in mounts beside them on a
    backend that reads that file (``agent_sdk.mcp_json_reach``). ``None`` when no
    spec declares that name. A thread-side read: it walks the agents directory and
    parses specs (both forms) until the first match, then reads the global file
    when the spec opts in.
    """
    from kiro_crew.agent_sdk.mcp_json_reach import mcp_json_server_names

    for f in iter_agent_spec_files(kiro_agents_dir_path(), ordered=False):
        spec = _read_agent_spec(
            f,
            operation="api_mcp_active",
            source="dashboard",
        )
        if spec is None:
            continue
        if spec.get("name") == agent:
            # ``mcpServers: null`` (or any non-mapping) declares no servers; it
            # must answer an empty list, not a 500 from ``sorted(None)``.
            servers = spec.get("mcpServers")
            names = set(servers) if isinstance(servers, dict) else set()
            return sorted(names.union(mcp_json_server_names(spec, backend)))
    return None


async def api_mcp_active(request: web.Request) -> web.Response:
    """GET /api/mcp/active — return MCP servers for the current agent.

    For non-kirocrew agents, reads ``mcpServers`` from the agent's config
    in ``~/.kiro/agents/``, plus the global ``~/.kiro/settings/mcp.json``
    servers when that config opts in with ``includeMcpJson`` and the chat's
    backend mounts that file. ``?slot=`` names the chat whose live session's
    backend is asked (:func:`_live_backend_of_slot`); without one the answer is
    kiro-cli's. For kirocrew (or no agent), reads every scope through the one
    launch predicate.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "mcp_active")
    if denied is not None:
        return denied
    agent = request.query.get("agent", "")

    # Resolve Kiro Crew agent name → kiro agent name so "default" → "kirocrew"
    if agent:
        try:
            from kiro_crew.config.loader import KiroCrewConfig, resolve_agent_bindings  # noqa: F811

            cfg = KiroCrewConfig.load()
            bindings = resolve_agent_bindings(cfg, agent)
            if bindings.kiro_agent:
                agent = bindings.kiro_agent
        except Exception:
            # Without a readable config, the agent name stays as given.
            pass

    # Non-kirocrew agent: read from agent config. The lookup walks the agents
    # directory and reads specs until the name matches, so it runs in a thread:
    # a large directory must not stall every other request on the loop.
    if agent and agent != "kirocrew":
        backend = _live_backend_of_slot(request)
        agent_mcps = await asyncio.to_thread(_agent_mcp_server_names, agent, backend)
        if agent_mcps is None:
            return web.json_response([])
        return web.json_response([{"name": n, "enabled": True} for n in agent_mcps])

    # Kiro Crew / default: every scope, through the one launch predicate.
    from kiro_crew.mcp_discovery import list_servers  # noqa: F811

    try:
        global_mcps: dict[str, Any] = await asyncio.to_thread(_read_global_mcps)
    except PermissionError:
        logger.warning(
            "GET /api/mcp/active: mcp.json stayed unreadable after retries", exc_info=True
        )
        return web.json_response(
            {"error": "MCP config is busy; retry", "code": "mcp_config_busy"}, status=503
        )
    kirocrew_mcps = await asyncio.to_thread(_kirocrew_mcp_servers)
    servers = await asyncio.to_thread(list_servers)
    result: list[dict] = []
    for s in servers:
        # The launch predicate (fail-closed) over the Kiro-global file AND the
        # Kiro Crew store, plus the row's own aggregate flag (every scope
        # ``list_servers`` read, provider globals included), so this listing and
        # the sessions agree on what is off. Read from the shared file alone, a
        # registry install awaiting consent -- ``disabled: true`` in the store,
        # absent from the shared file -- answered ``enabled: true``.
        enabled = not (
            s.disabled
            or mcp_entry_is_muted(_config_entry_for(global_mcps, s.name))
            or mcp_entry_is_muted(_config_entry_for(kirocrew_mcps, s.name))
        )
        result.append({"name": s.name, "enabled": enabled})
    # Also include the managed Kiro Crew servers (always enabled). NOTE for
    # ``kirocrew-computer``: "enabled" here means the SERVER is registered, not
    # that computer use is on — the feature's primary enable lives on the keystone
    # (Settings -> Computer Use) and its shim advertises zero tools while off.
    names = {r["name"] for r in result}
    for builtin in ("kirocrew-cron", "kirocrew-core", "kirocrew-computer"):
        if builtin not in names:
            result.insert(0, {"name": builtin, "enabled": True})
    return web.json_response(result)


async def _probed_rows(servers: list[Any], overlapped_shutdown: bool) -> list[dict[str, Any]]:
    """The rows a probe answers with: config state stamped, verdicts recorded, annotated.

    One sequence for ``POST /api/mcp/probe`` and ``POST /api/mcp/probe/{name}``, so
    a row a single-server Test swaps into the page carries every field the full
    probe gives it. Raises ``PermissionError`` when ``mcp.json`` stays held; each
    caller answers that as its own 503.
    """
    global_mcps: dict[str, Any] = await asyncio.to_thread(_read_global_mcps)
    kirocrew_mcps = await asyncio.to_thread(_kirocrew_mcp_servers)
    switched_off = await asyncio.to_thread(_kirocrew_switched_off_names)
    builtin = await asyncio.to_thread(_builtin_mcp_server_names)
    app_owned = await asyncio.to_thread(_app_owned_mcp_servers)
    result: list[dict[str, Any]] = []
    for s in servers:
        d = s.to_dict()
        _stamp_config_state(d, global_mcps, kirocrew_mcps, builtin, app_owned, switched_off)
        result.append(d)
    if result:
        if not overlapped_shutdown:
            await asyncio.to_thread(_record_probe_verdicts, result, servers)
        await asyncio.to_thread(_annotate_quarantine, result, servers)
        await asyncio.to_thread(mcp_server_policy.annotate_rows, result, servers)
        await asyncio.to_thread(_annotate_owner_sign_in, result)
        await asyncio.to_thread(_annotate_unconfigured_connection, result)
        await asyncio.to_thread(_annotate_crew_sign_in_card, result)
        await _annotate_kas_chat_sign_in(result)
        await _annotate_harness_sign_in(result, servers)
        await asyncio.to_thread(_annotate_agent_drops, result)
        from kiro_crew.dashboard.handlers.mcp_client_secret import annotate_client_secret

        await asyncio.to_thread(annotate_client_secret, result, servers)
    return result


async def api_mcp_probe(request: web.Request) -> web.Response:
    """POST /api/mcp/probe — probe all MCP servers and return live status.

    Merges ``enabled`` and ``disabledTools`` from global mcp.json so
    probe results don't reset user's previous enable/disable choices.
    """
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_probe")
    if denied is not None:
        return denied
    global _mcp_probe_ts
    from kiro_crew.mcp_discovery import probe_all  # noqa: F811

    servers = await probe_all()
    overlapped_shutdown = process_shutdown_requested(request.app["state"].sessions)
    # The operator just asked us to spawn every configured server, which is the
    # only moment the shareability pre-flight is affordable. Evaluate the ones
    # whose execution identity has no cached measurement; failures here must not
    # cost the probe its response, since status and tools are what was asked for.
    try:
        await _evaluate_shareability(servers)
    except Exception:
        logger.debug("shareability evaluation failed; probe result unaffected", exc_info=True)
    # Read global mcp.json for enabled/disabledTools state
    try:
        result = await _probed_rows(servers, overlapped_shutdown)
    except PermissionError:
        logger.warning(
            "POST /api/mcp/probe: mcp.json stayed unreadable after retries", exc_info=True
        )
        return web.json_response(
            {"error": "MCP config is busy; retry", "code": "mcp_config_busy"}, status=503
        )
    _mcp_probe_cache[:] = result
    _mcp_probe_ts = time.time()
    return web.json_response(result)


async def _evaluate_shareability(servers: list[Any]) -> None:
    """Pre-flight any server whose execution identity has no cached measurement.

    Separated from the endpoint so the probe's own contract — status and tools —
    cannot be changed by a shareability failure.
    """
    # Imported HERE, not at module scope, and not because of a cycle: this module
    # is on the gateway's boot path, and ``evaluate`` pulls in ``preflight`` ->
    # ``mcp_discovery`` and ``stub`` (the stub PROCESS entry point). Measured on
    # this tree, hoisting it put 8 extra modules on that path — enough to push a
    # startup loop-responsiveness ceiling over on Windows. Nothing needs it until
    # an operator explicitly probes.
    from kiro_crew.mcp_gateway.evaluate import evaluate_new_servers

    # Deliberately NOT gated on a configured broker: a machine that has never
    # enabled stubbing is exactly the one that needs to learn whether it could.
    await evaluate_new_servers(
        list(servers), records_dir(KiroCrewConfig.load().mcp_gateway.socket_path)
    )


#: Progress of the operator-requested measurement pass. One pass at a time per
#: gateway: the work is bounded by the configured server count, and a second
#: concurrent pass would double the spawn load for no new measurements, since
#: both would pick the same unmeasured set.
_measure_progress: dict[str, Any] = {
    "running": False,
    # ``done`` is servers ATTEMPTED, which is what a progress bar advances on.
    # ``measured`` is how many of those produced a verdict. They disagree whenever
    # a pre-flight could not run, and only ``measured`` can carry a claim about
    # the outcome: a pass that reached nothing must not report that it measured
    # everything it tried.
    "done": 0,
    "measured": 0,
    "total": 0,
    "error": "",
}


async def _bg_measure_all() -> None:
    """Measure every server that has no current verdict, reporting progress.

    Runs uncapped, which is safe here and is not on the request path: an operator
    asked for it and is watching a progress readout, so the cost is expected
    rather than paid by somebody loading a page. The per-pass fan-out ceiling
    still applies inside the evaluator, so this is a longer pass and not a
    heavier one.
    """
    from kiro_crew.mcp_discovery import probe_all  # noqa: F811
    from kiro_crew.mcp_gateway.evaluate import evaluate_new_servers

    def report(measured: int, attempted: int, total: int) -> None:
        _measure_progress["measured"] = measured
        _measure_progress["done"] = attempted
        _measure_progress["total"] = total

    try:
        servers = await probe_all()
        await evaluate_new_servers(
            list(servers),
            records_dir(KiroCrewConfig.load().mcp_gateway.socket_path),
            budget=None,
            on_progress=report,
        )
    except Exception as exc:
        # Surfaced in the progress payload rather than only logged: the operator
        # is watching this readout, and a pass that silently stops looks
        # identical to one that finished with nothing to do.
        logger.warning("shareability: measurement pass failed: %s", exc)
        _measure_progress["error"] = type(exc).__name__
    finally:
        _measure_progress["running"] = False


async def api_mcp_measure_start(request: web.Request) -> web.Response:
    """POST /api/mcp/measure — measure every server with no current verdict.

    Returns immediately. The pass spawns two processes per unmeasured server and
    can take minutes on a large configuration, so it must not be awaited by a
    request: poll ``GET /api/mcp/measure`` for progress.

    A second call while a pass is running is reported rather than queued, because
    both passes would select the same unmeasured set and simply double the spawns.
    """
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_measure")
    if denied is not None:
        return denied
    if _measure_progress["running"]:
        return web.json_response({"ok": False, "running": True, **_measure_progress})
    _measure_progress.update(running=True, done=0, measured=0, total=0, error="")
    state: DashboardState = request.app["state"]
    task = asyncio.create_task(_bg_measure_all())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return web.json_response({"ok": True, "running": True, **_measure_progress})


async def api_mcp_measure_progress(request: web.Request) -> web.Response:
    """GET /api/mcp/measure — where the current or last measurement pass got to."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "mcp_measure_progress")
    if denied is not None:
        return denied
    return web.json_response({"ok": True, **_measure_progress})


async def api_mcp_probe_cached(request: web.Request) -> web.Response:
    """GET /api/mcp/probe — return cached probe results (non-blocking)."""
    global _mcp_probe_in_progress
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "mcp_probe_cached")
    if denied is not None:
        return denied
    stale = time.time() - _mcp_probe_ts > _MCP_PROBE_CACHE_SECS

    # Read only when there is something to gate, so an empty cache adds no
    # yield point (see the quarantine read below).
    servers: list[McpServerInfo] = []
    if _mcp_probe_cache:
        from kiro_crew.mcp_discovery import list_servers

        servers = await asyncio.to_thread(list_servers)
    by_name = {s.name: s for s in servers}

    result: list[dict] = []
    for cached in _mcp_probe_cache:
        # Same name-keyed copy ``api_mcp_servers`` gates, served whole here. An
        # entry probed under a config other than its row's current one describes a
        # different target, so it is left out, which is how this endpoint
        # already reports a server with no probe result.
        srv = by_name.get(str(cached.get("name") or ""))
        if srv is not None and not cached_probe_is_current(srv, status=True):
            continue
        item = dict(cached)
        # The cache is populated from to_dict(), which already redacts headers
        # and errors — this pass is defense-in-depth for any future cache
        # population path that stores raw output, not the primary boundary.
        cached_headers = item.get("headers")
        if "error" in item:
            item["error"] = redact_mcp_error(item["error"], cached_headers)
        if "headers" in item:
            item["headers"] = redact_mcp_headers(cached_headers)
        result.append(item)
    # Skipped for an empty cache: the store read is not free, and the await it
    # would need is a yield point that lets a reprobe task armed just above run
    # to completion before this handler returns.
    if result:
        await asyncio.to_thread(_annotate_quarantine, result, servers)
        await asyncio.to_thread(mcp_server_policy.annotate_rows, result, servers)
        await asyncio.to_thread(_annotate_owner_sign_in, result)
        await asyncio.to_thread(_annotate_unconfigured_connection, result)
        await asyncio.to_thread(_annotate_crew_sign_in_card, result)
        await _annotate_kas_chat_sign_in(result)
        await _annotate_harness_sign_in(result, servers)
        await asyncio.to_thread(_annotate_agent_drops, result)
        from kiro_crew.dashboard.handlers.mcp_client_secret import annotate_client_secret

        await asyncio.to_thread(annotate_client_secret, result, servers)
    # Decided and armed after the last await -- same three constraints as the
    # servers endpoint.
    edited = _edited_since_probe(servers)
    if (stale or edited) and not _mcp_probe_in_progress:
        _mcp_probe_in_progress = True
        _arm_reprobe(request)
        _mcp_reprobe_armed_for.update(edited)
    return web.json_response(result)


async def api_mcp_quarantine_clear(request: web.Request) -> web.Response:
    """POST /api/mcp/quarantine/clear — release an auto-quarantined MCP server.

    Clears the consecutive-failure COUNTER as well as the quarantine flag.
    Releasing a server but leaving it one failure short of re-quarantine would
    make the button look broken -- the user would press it, the server would
    fail once, and it would vanish again.

    Deliberately does NOT touch ``disabled`` in any config file: this clears only
    the count Kiro Crew accumulated on its own, so a server the user had switched
    off by hand stays off. It does not mount or unmount anything either -- the
    server was never unmounted.
    """
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_quarantine_clear")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    name, err = _string_identifier(body, "name")
    if err is not None:
        return err
    if not name:
        return web.json_response({"error": "name is required", "code": "name_required"}, status=400)

    try:
        removed = await asyncio.to_thread(mcp_quarantine.clear, name)
    except (OSError, ValueError):
        # The store could not be read or could not be written, so nothing was
        # reset. Reporting success here would tell the user the count is clear
        # while it is still on disk. ValueError covers a payload ``json.dumps``
        # refuses; records are sanitized on read so that should be unreachable,
        # and a coded 500 beats an unhandled traceback if it is not.
        logger.warning("failure-count store unavailable resetting %s", name, exc_info=True)
        return web.json_response(
            {
                "error": "cannot update the probe-failure store",
                "code": "quarantine_store_write_failed",
            },
            status=500,
        )
    released = removed is not None
    if released:
        sel().log_api_access(
            caller="dashboard",
            operation="mcp_probe_failures_reset",
            outcome="ok",
            source="dashboard",
            resources=f"{name} consecutive probe-failure count reset",
        )
        # The cached probe rows carry the old annotation; drop the row's keys so
        # a poll that lands before the next probe does not re-render the badge or the
        # failure line.
        for row in _mcp_probe_cache:
            if row.get("name") == name:
                for key in (
                    "probeFailing",
                    "probeFailures",
                    "answeredSinceFailure",
                    "lastError",
                    "lastErrorHint",
                    "lastFailedAt",
                ):
                    row.pop(key, None)
    return web.json_response({"ok": True, "name": name, "released": released})


def _annotate_owner_sign_in(rows: list[dict]) -> None:
    """Stamp ``ownerSignIn`` on each row the owner recorded for the dashboard sign-in.

    True only when the row's URL equals the URL recorded for its name in the
    sealed owner record (:mod:`kiro_crew.connections.owner_servers`). The mint
    re-checks the same record against the agent spec, so this flag only decides
    which rows the table offers the control on. Every row with a URL gets an
    explicit boolean, so a row served from a cache never keeps a stale True. An
    unreadable record clears any flag already on a row and stamps nothing, which
    leaves every row on the chat guidance.
    """
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections.owner_servers import is_owner_server, is_signable_name

    for row in rows:
        if "ownerSignIn" in row:
            row["ownerSignIn"] = False
    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- no record read means no row is offered
        return
    for row in rows:
        name, url = row.get("name"), row.get("url")
        if not isinstance(url, str) or not url:
            continue
        row["ownerSignIn"] = (
            isinstance(name, str)
            and is_signable_name(name, {"url": url})
            and is_owner_server(config, name, {"url": url})
        )


def _annotate_unconfigured_connection(rows: list[dict]) -> None:
    """Stamp ``connectionUnconfigured`` on a row whose Connections card has no client yet.

    Only for a provider whose source entries hold the user's own client
    (``oauth_clients.keeps_user_client``, Slack). Until an OAuth Apps record
    resolves the card cannot sign in, so the table leaves the row to its own chat
    guidance, where the client the user wrote signs in on Kiro CLI (and on any
    backend while the ``crew_oauth`` preview is off). Every other row carries no
    key, so a row served from a cache never keeps a stale one. An unreadable
    record reads as not configured, which offers no sign-in control at all.

    The row is matched the way the card matches it (slug, and the registry URL
    without regard to a trailing slash or letter case), so every row the card
    would own gets the mark. This decides the mark only: binding a client stays
    with ``oauth_clients.provider_for_server``, which takes the exact URL.

    A marked row also gets ``connectionNeedsApp`` when its chat sign-in cannot
    start: the entry names no client of its own, or Crew's sign-in serves the
    entry and has no client to present. The table then names the missing OAuth
    app instead of sending the user to chat. A configured card whose Crew sign-in
    is unavailable gets ``connectionNeedsCrewSignIn`` instead, linking to setup,
    unless the row sends its own credential header and so signs in by itself.
    """
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.oauth_clients import keeps_user_client, provider_for_server
    from kiro_crew.connections.registry import get_provider, is_preregistered
    from kiro_crew.connections.status import _crew_sign_in_off_slugs, card_url
    from kiro_crew.dashboard.handlers.connections import _oauth_client_configured

    configured: dict[str, bool] = {}
    for row in rows:
        row.pop("connectionUnconfigured", None)
        row.pop("connectionNeedsApp", None)
        row.pop("connectionNeedsCrewSignIn", None)
        name, url = row.get("name"), row.get("url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        provider = get_provider(name)
        if provider is None or not is_preregistered(provider):
            continue
        if card_url(url) != card_url(provider["mcp_url"]):
            continue
        slug = str(provider["slug"])
        if not keeps_user_client(slug):
            continue
        if slug not in configured:
            configured[slug] = _oauth_client_configured(provider)
        entry = crew_oauth.discovered_entry(
            url, row.get("headers"), runs_helper=row.get("runsHeadersHelper")
        )
        # An entry that signs in by itself (a credential header, a helper the chat
        # backend runs) needs no Crew sign-in; one with such a helper needs no app.
        own = crew_oauth.signs_in_itself(entry)
        # Whether the chat backend runs the helper, whatever headers ride along.
        helper_own = crew_oauth.signs_in_itself({**entry, "headers": {}})
        if not configured[slug]:
            row["connectionUnconfigured"] = True
            if not helper_own and (
                not row.get("clientId") or crew_oauth.routed_slug(name, entry, provider_for_server)
            ):
                row["connectionNeedsApp"] = True
        elif not own and slug in _crew_sign_in_off_slugs([provider]):
            row["connectionNeedsCrewSignIn"] = True


def _annotate_crew_sign_in_card(rows: list[dict]) -> None:
    """Stamp ``connectionCrewSignIn`` on a card's row that Crew's own sign-in may hold.

    ``crew_oauth.manages``: the ``crew_oauth`` preview is on, Crew's sign-in serves
    the provider, and chats run on a bridged backend. It leaves out the configured
    entry's routing test the status feed's ``crewHeld`` adds, so it can mark a row
    that feed does not. The Connections page reads it only until that feed answers,
    to keep such a card off Connected on a probe that needs no grant. The row is
    matched the way the card matches it (slug and registry URL). Every other row
    carries no key, so a row served from a cache never keeps a stale one.
    """
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.registry import get_provider
    from kiro_crew.connections.status import card_url

    managed: dict[str, bool] = {}
    for row in rows:
        row.pop("connectionCrewSignIn", None)
        name, url = row.get("name"), row.get("url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        provider = get_provider(name)
        if provider is None or card_url(url) != card_url(provider["mcp_url"]):
            continue
        if name not in managed:
            managed[name] = crew_oauth.manages(name)
        if managed[name]:
            row["connectionCrewSignIn"] = True


def _sign_in_rows(rows: list[dict]) -> list[dict]:
    """The rows that asked for OAuth and whose sign-in Crew does not hold."""
    return [
        row
        for row in rows
        if row.get("authChallenge") is True
        and not row.get("authCrewHeld")
        and isinstance(row.get("name"), str)
        and isinstance(row.get("url"), str)
    ]


def _harness_sign_in_unused(
    bridgeable: bool = True, signed_in: bool = False
) -> dict[str, Any] | None:
    """The ``harnessSignInUnused`` value for ordinary chats, ``None`` for no claim. Blocking.

    A value only while ``agent.acp_backend`` names a backend whose capability
    record does not honour a remote MCP entry's OAuth and that is not KAS (KAS
    rows carry ``kasChatSignIn``). ``crewSignIn`` is true when that backend
    reaches Crew's own sign-in through the gateway bridge
    (``crew_oauth.serves_backend``) and this build lets the owner turn the
    ``crew_oauth`` preview on (not an LTS build). An unreadable config makes no
    claim. With that preview on, a bridged row not yet *signed_in* gets none (its
    Sign in runs through Crew); a *signed_in* one read a grant Crew does not hold,
    so it keeps the plain line. A *bridgeable* false row (an entry the bridge never
    serves) counts as unbridged, so it always gets the plain line.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.connections.crew_oauth import enabled, serves_backend
    from kiro_crew.edition_locks import local_enable_locked

    try:
        backend = str(KiroCrewConfig.load().agent.acp_backend)
    except Exception:  # noqa: BLE001 -- no proof, no claim
        return None
    if backend == ACP_BACKEND_KAS or capabilities_for(backend).honors_remote_mcp_oauth:
        return None
    bridged = bridgeable and serves_backend(backend)
    if bridged and enabled():
        return {"backend": backend, "crewSignIn": False} if signed_in else None
    return {
        "backend": backend,
        "crewSignIn": bridged and not local_enable_locked("feature_previews"),
    }


async def _annotate_harness_sign_in(rows: list[dict], servers: list[McpServerInfo]) -> None:
    """Stamp ``harnessSignInUnused`` on each sign-in row whose sign-in the chat harness skips.

    The row's Sign in runs on kiro-cli, and the grant it reads as Signed in is
    kiro-cli's or the KAS vault's, neither of which a chat on such a harness reads
    (:func:`_harness_sign_in_unused` decides the value). It says nothing about
    the chat's tools: a sign-in made inside the harness itself may still work.
    A row whose entry is a legacy SSE server (from *servers*), sends its own
    credential header, is one a Connections card claims under another name, or
    has a name an owner-added sign-in cannot carry is one the bridge never serves
    (``crew_oauth.bridge_serves_entry``), checked only on a backend that makes a
    claim at all. Every other row carries no key, so a row served from a cache
    never keeps a stale one.
    """
    from kiro_crew.connections.crew_oauth import bridge_serves_entry
    from kiro_crew.connections.oauth_clients import provider_for_server

    for row in rows:
        row.pop("harnessSignInUnused", None)
    candidates = _sign_in_rows(rows)
    if not candidates:
        return
    unserved = await asyncio.to_thread(_harness_sign_in_unused, False)
    if unserved is None:
        return
    types = {s.name: s.declared_type for s in servers}

    def _entry(row: dict) -> dict[str, Any]:
        from kiro_crew.connections.crew_oauth import discovered_entry

        return discovered_entry(
            row["url"],
            row.get("headers"),
            types.get(row["name"], ""),
            runs_helper=row.get("runsHeadersHelper"),
        )

    flags = await asyncio.to_thread(
        lambda: [bridge_serves_entry(r["name"], _entry(r), provider_for_server) for r in candidates]
    )
    signed_in = [row.get("authGrantPresent") is True for row in candidates]
    served = {
        state: await asyncio.to_thread(_harness_sign_in_unused, True, state)
        for state in {state for state, bridgeable in zip(signed_in, flags) if bridgeable}
    }
    for row, bridgeable, state in zip(candidates, flags, signed_in):
        note = served[state] if bridgeable else unserved
        if note is not None:
            row["harnessSignInUnused"] = dict(note)


async def _annotate_kas_chat_sign_in(rows: list[dict]) -> None:
    """Stamp ``kasChatSignIn`` on each sign-in row whose sign-in a KAS chat does not use.

    Only while ordinary chats run on KAS, and only on a row that asked for OAuth
    and whose sign-in Crew does not hold. ``"chat"``: a sign-in from the row is not
    saved where a KAS chat reads it
    (:func:`kiro_crew.connections.mint_kas.kas_sign_in_routes`): it runs on kiro-cli,
    whose cache no KAS chat reads, or on a KAS engine that keeps it in memory.
    ``"again"``: it would be saved for KAS chats, but the grant the
    row reads as Signed in is one the KAS grant vault does not hold. Every other row
    carries no key, so a row served from a cache never keeps a stale one.
    """
    for row in rows:
        row.pop("kasChatSignIn", None)
    candidates = _sign_in_rows(rows)
    if not candidates:
        return
    from kiro_crew.connections import mint_kas
    from kiro_crew.mcp_grant_kas import kas_grant_observed

    routes = await asyncio.to_thread(
        mint_kas.kas_sign_in_routes, [row["name"] for row in candidates]
    )
    if routes is None:
        return
    for row in candidates:
        if not routes.get(row["name"]):
            row["kasChatSignIn"] = mint_kas.KAS_CHAT_SIGN_IN_CHAT
        elif row.get("authGrantPresent") is True and await kas_grant_observed(row["url"]) is False:
            row["kasChatSignIn"] = mint_kas.KAS_CHAT_SIGN_IN_AGAIN


async def api_mcp_probe_one(request: web.Request) -> web.Response:
    """POST /api/mcp/probe/{name} — probe one MCP server and return its live status.

    Read-only for the config: it spawns that one server (or reports a disabled
    server without spawning it, which ``probe_server`` also enforces) and
    updates the one row in the probe cache. The returned row carries the same
    annotations the full probe gives a row, so a row that replaces the old one
    on the page shows no stale failure or sign-in note. Owner-only, like the
    full probe.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_probe_one")
    if denied is not None:
        return denied
    from kiro_crew.mcp_discovery import _note_denied_env, list_servers, same_process_lock
    from kiro_crew.mcp_discovery_probe import probe_server

    name = request.match_info["name"]
    # list_servers reads every scope's config from disk: off the event loop.
    servers = await asyncio.to_thread(list_servers)
    matches = [s for s in servers if s.name == name]
    if not matches:
        try:
            matches = await asyncio.to_thread(_rows_for_config_key, servers, name)
        except AmbiguousServerKey as exc:
            return web.json_response(
                {"error": str(exc), "code": "mcp_server_name_ambiguous"}, status=409
            )
    if not matches:
        return web.json_response(
            {"error": "unknown MCP server", "code": "unknown_mcp_server", "name": name}, status=404
        )
    server = matches[0]
    # probe_server refuses a consent-disabled server itself (no spawn, stale
    # refusals dropped), so every row takes the same path here. The lock waits
    # out a pass that is checking another name of the same process right now.
    async with same_process_lock(server):
        await probe_server(server)
    # The same post-probe note probe_all gives a failed row, so the row this
    # returns does not read as a broken server when a policy dropped its env.
    _note_denied_env(server)
    overlapped_shutdown = process_shutdown_requested(request.app["state"].sessions)
    try:
        rows = await _probed_rows([server], overlapped_shutdown)
    except PermissionError:
        logger.warning("POST /api/mcp/probe/%s: mcp.json stayed unreadable", name, exc_info=True)
        return web.json_response(
            {"error": "MCP config is busy; retry", "code": "mcp_config_busy"}, status=503
        )
    row = rows[0]
    for i, cached in enumerate(_mcp_probe_cache):
        if cached.get("name") == server.name:
            _mcp_probe_cache[i] = row
            break
    return web.json_response(row)
