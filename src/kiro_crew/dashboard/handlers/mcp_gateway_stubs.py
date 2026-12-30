"""Opting servers into the gateway stub.

Which servers may be stubbed, recording each stub decision, the set-stub route, and the
batch launch preview the bulk stub review reads before it asks.

Part of the ``kiro_crew.dashboard.handlers.mcp`` family: callers and tests reach every
name here as ``kiro_crew.dashboard.handlers.mcp.<name>``, and a patch there reaches this
module too (:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Mapping
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import (
    FORWARD_DECLARED_ENV_DEFAULT,
    _resolve_stub_overrides,
    _resolve_stub_roster,
)
from kiro_crew.config.sections import MANAGED_STUB_FOLLOWERS
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.dashboard.handlers.mcp_config_files import _is_valid_mcp_name, _offload_config_write
from kiro_crew.dashboard.handlers.mcp_gateway_routes import (
    _MCP_GATEWAY_APPLY_LOCK,
    _assess_server,
    _collect_server_rows,
    _env_pooling_outcome,
    _folder_declarations,
    _freeze_stub_servers,
    _launch_specs_for,
    _local_overlay_section,
    _overlay_shadowed_keys,
)
from kiro_crew.dashboard.handlers.mcp_probe import _probe_currency
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.mcp_gateway import folder_use, hazards, launch_resolve
from kiro_crew.mcp_gateway.launch_approval import (
    approve,
    check_store_rewritable,
    display_launches,
    load_approvals,
    refused_servers,
    refused_share_records,
    restore,
    revoke,
    target_stem,
)
from kiro_crew.mcp_gateway.launch_approval_heal import forget_trust
from kiro_crew.mcp_gateway.rewriter import records_dir
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.dashboard.handlers.mcp")


# Max server names accepted by one /api/mcp-gateway/servers/stub call. The
# batch form exists for the UI's "toggle all", whose upper bound is the number of
# configured servers, so this only fences a hand-rolled request from turning one
# config write into an unbounded one.
_MAX_STUB_BATCH = 200


def _record_stub_decisions(section: dict, names: list[str], stub: bool) -> None:
    """Record a toggle as a DECISION in ``stub_overrides``, not as a new stub set.

    Call AFTER :func:`_freeze_stub_servers`, which settles what the roster is;
    this writes only the operator's deviation from it.

    Rewriting ``stub_servers`` instead would make the roster un-shippable. That
    key is the layer a distribution owns, so a handler that persists the resulting
    set into it takes ownership away on the first click: every later roster change
    arrives into a file that already answers the question, and the addition
    silently never takes effect. Writing the decision
    instead leaves the roster alone, so the two layers can both keep moving.

    An OFF is always stored, even where the roster agrees: it is the marker
    that the operator turned this server off, which the page-wide switch reads
    so that turning sharing on never re-enables it. A False entry for a server
    the roster does not list changes nothing the resolver produces.

    An ON that AGREES with the roster deletes the override rather than
    storing it. The two are identical in effect today and differ tomorrow: stored,
    the entry would pin that server against a later roster change — so an
    operator toggling a server back to the roster's answer is asking to follow the
    roster again, not to freeze its current value. That prune is also what keeps
    the map sparse under the batch action, which would otherwise write an entry
    for every eligible server at once and shadow the roster wholesale.

    Sorted on write so the file has one canonical form and two writers cannot
    produce a spurious diff.
    """
    roster = set(_resolve_stub_roster(section))
    # A follower's default moves with the leader (``_resolve_stub_base``), so a
    # decision that agrees with it today can disagree after the leader's next
    # toggle -- including one later in this same call. Pruning it would let that
    # toggle silently undo the operator's choice, so a follower decision is always
    # stored. Everything else is pruned against the roster, as before.
    overrides = dict(_resolve_stub_overrides(section))
    for name in names:
        if name in MANAGED_STUB_FOLLOWERS:
            overrides[name] = stub
        elif stub and name in roster:
            overrides.pop(name, None)
        else:
            overrides[name] = stub
    # Normalize the roster's FORM, never its content. The old write path rebuilt
    # this key from a set on every toggle, which incidentally deduplicated it and
    # dropped non-string junk; recording decisions elsewhere would silently retire
    # that, and a duplicate here makes the dashboard's ``stub_count`` overcount
    # (the resolver preserves what the file holds). Membership is untouched, so
    # the layer stays the distribution's to ship and to grow.
    section["stub_servers"] = sorted(roster)
    if overrides:
        section["stub_overrides"] = {name: overrides[name] for name in sorted(overrides)}
    else:
        # Drop the key rather than leave `{}` behind: absent and empty mean the
        # same thing to the resolver, and an operator who has reverted every
        # deviation should not be left with a residue suggesting otherwise.
        section.pop("stub_overrides", None)


def _stub_eligibility(
    names: list[str],
    *,
    sharing_on: bool,
    forward_declared_env: bool,
    probe_current: Mapping[str, bool] | None = None,
) -> tuple[list[str], list[dict[str, str]]]:
    """Decide which of *names* the evidence allows stubbing. BLOCKING.

    THE eligibility rule, and the only copy of it. The caller passes the sharing
    state it read under the config lock, so the answer describes the fleet as the
    write about to happen will find it -- not as a client saw it when a person
    started composing the batch. A client that resolved this itself could only
    ever answer for an earlier moment: sharing is a separate switch another
    dashboard or the CLI can flip, and every guard against that window closes the
    window rather than the gap it comes from.

    Returns ``(eligible, skipped)`` where each skip carries the reason code the
    operator needs to understand a count they did not expect. Reasons:

    - ``unknown`` -- not in any agent spec, so there is nothing to stub
    - ``cannot_stub`` -- HTTP/SSE (no stdio pipe to interpose on) or denylisted
    - ``pooling_blocked_by_env`` -- sharing is on and the rewriter would leave this
      entry unwrapped to avoid withholding a declared key, so stubbing it would
      report work the broker never does
    - ``evidence_insufficient`` -- the verdict does not recommend the operation
      being asked for, INCLUDING when the stored measurement describes a program
      other than the one this name launches

    The bar is ``recommend_stub`` with sharing on or off: every server is
    shared by default, and a share recommendation needs a pre-flight that
    nothing may have run yet, so asking for it made the gesture share nothing.
    A recorded hazard still lowers ``recommend_stub`` and skips the server.

    The two kinds of evidence are read differently, because they push opposite
    ways. A PREFLIGHT can promote a server and enable co-tenancy, so it is read
    through ``VerdictCache.get`` with the server's CURRENT identity, and only when
    every definition under that name resolves to the SAME identity: a row is keyed
    by name, so a replaced command keeps the previous measurement until the next
    probe overwrites it, and two agents declaring one name differently mean no
    single row describes what this write would stub. Either way a mismatch reads
    as no measurement, which is the same fail-closed answer as never having
    probed. HAZARDS only ever demote, so they are read name-wide rather than
    identity-filtered -- restricting them to the current identity would DISCARD a
    recorded objection and read as promotion.
    """
    from kiro_crew.config.loader import KiroCrewConfig  # noqa: F811
    from kiro_crew.mcp_gateway.evaluate import identity_for
    from kiro_crew.mcp_gateway.rewriter import (
        UNPOOLABLE_SERVERS,
        pool_identity_env_keys,
    )
    from kiro_crew.mcp_gateway.verdict_cache import load_cache

    rows = _collect_server_rows()
    specs = _launch_specs_for(set(names))
    try:
        runtime = records_dir(KiroCrewConfig.load().mcp_gateway.socket_path)
        observed = hazards.load_ledger(runtime).as_dict()
        cache = load_cache(runtime)
    except OSError:
        # Unreadable records are not a claim of safety: no hazards and no
        # measurements is exactly how the verdict engine treats a fresh install.
        observed, cache = {}, None

    eligible: list[str] = []
    skipped: list[dict[str, str]] = []
    for name in names:
        row = rows.get(name)
        if row is None:
            skipped.append({"name": name, "reason": "unknown"})
            continue
        is_stdio = row["transport"] == "stdio"
        if not is_stdio or name in UNPOOLABLE_SERVERS:
            skipped.append({"name": name, "reason": "cannot_stub"})
            continue
        blocked_by_env, _private = (
            _env_pooling_outcome(row, forward_declared_env, pool_identity_env_keys())
            if sharing_on
            else (False, False)
        )
        if blocked_by_env:
            skipped.append({"name": name, "reason": "pooling_blocked_by_env"})
            continue
        preflight: tuple[bool, bool] | None = None
        # Identity is computed for EVERY definition under this name, and they must
        # all agree before any measurement counts. The row builder's ``launch_ids``
        # is not consulted here: it hashes command+args only, so two agents
        # declaring one name with different env read as a single launch, and the
        # measurement of one would authorise pooling the other. Comparing full
        # identities makes the agreement test the same notion the cache is keyed
        # against, rather than a display-side approximation of it.
        candidates = specs.get(name) or []
        identities = {identity_for(s).as_str() for s in candidates} if candidates else set()
        if cache is not None and len(identities) == 1:
            hit = cache.get(name, identity_for(candidates[0]))
            if hit is not None:
                preflight = (hit.ran, hit.caller_sensitive)
        verdict = _assess_server(
            name,
            is_stdio=is_stdio,
            env_names=tuple(sorted(row["env_names"])),
            observed_hazards=observed.get(name, ()),
            preflight=preflight,
            identity_keys=pool_identity_env_keys(),
            probe_current=(probe_current or {}).get(name, True),
        )
        # Every server is shared by default (``mcp_gateway.auto_share``), so the
        # stub bar applies with sharing on too: a share recommendation needs a
        # pre-flight nothing may have run yet, and asking for it made "Turn on
        # sharing" list servers and then share none. A recorded hazard still
        # withholds the stub (``recommend_stub``).
        if not verdict.recommend_stub:
            skipped.append({"name": name, "reason": "evidence_insufficient"})
            continue
        eligible.append(name)
    return eligible, skipped


def _set_cwd_bindings(section: dict, bindings: Mapping[str, str]) -> None:
    """Write ``mcp_gateway.cwd_use_launch`` sorted, or drop the key when empty."""
    if bindings:
        section["cwd_use_launch"] = {n: bindings[n] for n in sorted(bindings)}
    else:
        section.pop("cwd_use_launch", None)


def _launch_already_approved(name: str) -> bool:
    """Whether the store approves every launch *name* resolves to now. BLOCKING.

    A launch that cannot be resolved counts as unapproved, which sends the page
    to the press that shows and approves it.
    """
    try:
        resolved = launch_resolve.resolve_launches([name]).get(name) or []
    except Exception as exc:
        logger.warning("mcp launch resolution failed: %s", exc)
        return False
    approvals = load_approvals()
    stem = target_stem(name)
    fingerprints = approvals.approved.get(stem, set())
    pairs = approvals.approved_pairs.get(stem, set())
    return bool(resolved) and all(
        launch.fingerprint in fingerprints and launch.approval_identities <= pairs
        for launch in resolved
    )


async def api_mcp_gateway_server_launches(request: web.Request) -> web.Response:
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_gateway_server_launches")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    raw_names = body.get("names") if isinstance(body, dict) else None
    if not isinstance(raw_names, list) or not all(isinstance(n, str) for n in raw_names):
        return web.json_response(
            {"error": "names must be a list of strings", "code": "names_not_string_list"},
            status=400,
        )
    names = list(dict.fromkeys(n.strip() for n in raw_names if n.strip()))
    if not names:
        return web.json_response(
            {"error": "names is required", "code": "names_required"}, status=400
        )
    if len(names) > _MAX_STUB_BATCH:
        return web.json_response(
            {
                "error": f"names must hold at most {_MAX_STUB_BATCH} servers",
                "code": "names_too_many",
            },
            status=400,
        )
    errors: dict[str, str] = {n: "invalid_server_name" for n in names if not _is_valid_mcp_name(n)}
    valid = [n for n in names if n not in errors]
    if not valid:
        return web.json_response({"launches": {}, "errors": errors})
    try:
        launches = await asyncio.to_thread(launch_resolve.resolve_each_launch, valid)
    except Exception as exc:
        logger.warning("mcp launch resolution failed: %s", exc)
        return web.json_response(
            {"error": "could not resolve the launch", "code": "launch_resolve_failed"},
            status=503,
        )
    previews: dict[str, Any] = {}
    for name in valid:
        code, preview = launch_resolve.launch_preview(name, launches)
        if code is not None:
            errors[name] = code
        else:
            previews[name] = preview
    return web.json_response({"launches": previews, "errors": errors})


async def _apply_deferred_stubs(request: web.Request) -> web.Response:
    """Run, once, the apply that ``defer_apply`` writes skipped.

    Writes nothing: each write it covers was recorded by its own request. It
    brings the broker to the saved set (``_apply_mcp_stub`` with no
    ``launch_approved``), so it changes something only when that set differs from
    what the broker serves. Under ``_MCP_GATEWAY_APPLY_LOCK``, so it queues behind a
    write still in flight.
    """
    state: DashboardState = request.app["state"]
    apply = getattr(state, "_mcp_gateway_apply_stub", None)
    async with _MCP_GATEWAY_APPLY_LOCK:
        if apply is None:
            applied: dict[str, Any] = {"applied": False, "restart_required": True}
        else:
            try:
                applied = await apply()
            except Exception as exc:
                sel().log_api_access(
                    caller=request.get("user", "dashboard"),
                    operation="mcp_gateway_set_stub",
                    outcome="error",
                    source="dashboard",
                    resources=f"apply_deferred error={exc}",
                )
                return web.json_response(
                    {"error": "apply failed", "code": "mcp_apply_failed"}, status=500
                )
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="mcp_gateway_set_stub",
        outcome="ok",
        source="dashboard",
        resources="apply_deferred",
    )
    return web.json_response({"ok": True, **applied})


def _trust_refusal(request: web.Request, name: str, code: str, error: str) -> web.Response:
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation=f"mcp_stub_rejected_{code}",
        outcome="denied",
        source="dashboard",
        resources=f"code={code} names={name}"[:256],
    )
    return web.json_response({"error": error, "code": code}, status=409)


async def _grant_trust_from_row(request: web.Request, name: str) -> web.Response:
    """Turn "Always trust changes to this server" on from the Sharing row.

    Called past the owner gate. Only for a server that is shared now and whose
    current launch the store approves with no refusal pending: the grant then
    records those same launches through :func:`approve`, as the Review press
    does, so it trusts later changes and approves nothing the owner has not.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        launches = await asyncio.to_thread(launch_resolve.resolve_launches, [name])
    except Exception as exc:
        logger.warning("mcp launch resolution failed: %s", exc)
        return web.json_response(
            {"error": "could not resolve the launch", "code": "launch_resolve_failed"},
            status=503,
        )
    async with _MCP_GATEWAY_APPLY_LOCK:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
        if name not in set(cfg.mcp_gateway.stub_servers):
            return _trust_refusal(
                request, name, "trust_needs_shared", "share this server before trusting changes"
            )
        current = launches.get(name) or []
        approvals = await asyncio.to_thread(load_approvals)
        refused = await asyncio.to_thread(refused_servers)
        stem = target_stem(name)
        approved_now = (
            bool(current)
            and name not in launches.over_cap
            and display_launches(name, current)["complete"]
            and not refused_share_records([name], refused)
            and all(
                launch.approval_identities
                and all(
                    approvals.admits_launch(stem, *pair.split(":", 1))
                    for pair in launch.approval_identities
                )
                for launch in current
            )
        )
        if not approved_now:
            return _trust_refusal(
                request,
                name,
                "trust_needs_approved_launch",
                "approve this server's launch in Review before trusting changes",
            )
        try:
            await asyncio.to_thread(functools.partial(approve, {name: current}, trusted=[name]))
        except OSError as exc:
            logger.warning("mcp launch approval store write failed: %s", exc)
            return web.json_response(
                {"error": "could not record the launch approval", "code": "approval_write_failed"},
                status=503,
            )
    # The same record the Review press's grant writes.
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="mcp_gateway_set_stub",
        outcome="ok",
        source="dashboard",
        resources=f"name={name} stub=True trust_changes=True",
    )
    return web.json_response({"ok": True, "name": name, "trust_changes": True})


async def api_mcp_gateway_set_stub(request: web.Request) -> web.Response:
    """POST /api/mcp-gateway/servers/stub — toggle servers' stub flag.

    Body ``{"name": "slack-mcp", "stub": true}`` for one server, or
    ``{"names": ["a-mcp", "b-mcp"], "stub": true}`` for several.  Adds or
    removes those names from ``mcp_gateway.stub_servers`` in config.json
    (same config lock + atomic write as the enable toggle).  The change is
    applied at once to the running broker, which is restarted only when it cannot
    take the change in place; the gateway never is
    (``mcp_broker._apply_mcp_stub``). A chat already open picks a newly routed
    server up at its next turn, or when it is reset after its turn, by its
    backend.  With no gateway wired into this process the allowlist is
    persisted only and the answer carries ``restart_required``.

    The batch form exists because the UI's "toggle all" would otherwise issue
    one request per server: N config rewrites for a single user gesture, each
    one racing the others for the config lock.  One request
    means one write and one apply, so the allowlist can never land half-flipped.

    ``resolve_eligibility: true`` (with ``stub: true``) hands the POLICY to this
    handler: the caller sends candidate names and the server decides which ones
    the evidence allows, inside the same lock hold that writes them. The response
    then reports ``stubbed`` and ``skipped`` (with a reason per name) instead of
    echoing the request, because the two deliberately differ.

    Returns ``{ok, name, stub, ...}`` for the single form and
    ``{ok, names, stub, ...}`` for the batch form.

    ``cwd_use`` (``uses_cwd`` / ``not_used``, single form only) records the
    operator's answer to "share this server across chats?" in
    ``mcp_gateway.cwd_use``. Sent without ``stub`` it records that answer, and
    when the answer changes whether this server is routed the broker applies it
    too; the reply's ``routing_changed`` says which. An answer that would route a
    launch the store does not approve is refused (``expected_launch_required``)
    and writes nothing, so the page shows the launch and approves it. A
    routed backend runs in one fixed folder outside the project, so ``stub: true``
    is refused (``cwd_unconfirmed``) for a server no fact clears
    (``mcp_gateway.folder_use``: Kiro Crew's own, the edition's list) and is not
    answered ``not_used``. A roots observation refuses it only when every source
    agrees (``folder_use.roots_keeps_per_chat``). This route is the only writer of the
    launch approvals the rewriter needs before it wraps a server.

    ``expected_entry`` optionally constrains an approval to the command, args and
    env shown on an ``mcp.server`` card. The card middleware binds this field to
    its plan; ``expected_launch`` still independently checks freshness.

    ``defer_apply: true`` (single form, ``stub: true``) records the write and
    skips the broker change and chat reset, answering ``apply_deferred``. A
    later ``{"apply": true}``, sent alone, applies every write deferred before
    it at once, so one gesture that shares N servers changes the broker once.
    """
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "mcp_gateway_set_stub")
    if denied is not None:
        return denied
    from kiro_crew.config.integration_sections import (
        _CWD_ANSWERS,
        _CWD_NOT_USED,
        _CWD_USES,
        _resolve_cwd_use,
        _resolve_cwd_use_launch,
        _resolve_stub_servers,
    )
    from kiro_crew.config.loader import (  # noqa: F811
        ConfigReadError,
        ConfigWriteRefused,
        KiroCrewConfig,
        config_path,
        update_config_locked,
    )
    from kiro_crew.config.resolution import _deep_merge

    # Kiro Crew's own servers are routed without the working-folder question:
    # the rewriter always re-derives their launch from the install
    # (``rewriter_launch._repair_control_plane_entry``), so none reads the folder.
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    if "apply" in body:
        if body.get("apply") is not True or set(body) != {"apply"}:
            return web.json_response(
                {"error": "apply must be true and sent alone", "code": "apply_invalid"},
                status=400,
            )
        return await _apply_deferred_stubs(request)
    raw_name = body.get("name", "")
    name = str(raw_name).strip()
    # Saved as before (back-compat), but a non-string name is logged: ``null`` or
    # ``123`` becomes the server name ``"None"`` / ``"123"`` with no other trace.
    name_not_string = body.get("names") is None and not isinstance(raw_name, str)
    raw_names = body.get("names")
    stub = body.get("stub")
    batch = raw_names is not None
    if batch:
        if not isinstance(raw_names, list) or not all(isinstance(n, str) for n in raw_names):
            return web.json_response(
                {
                    "error": "names must be a list of strings",
                    "code": "names_not_string_list",
                },
                status=400,
            )
        names = [n.strip() for n in raw_names if n.strip()]
        if not names:
            return web.json_response(
                {"error": "names is required", "code": "names_required"}, status=400
            )
        if len(names) > _MAX_STUB_BATCH:
            return web.json_response(
                {
                    "error": f"names must hold at most {_MAX_STUB_BATCH} servers",
                    "code": "names_too_many",
                },
                status=400,
            )
        if any(not _is_valid_mcp_name(n) for n in names):
            return web.json_response(
                {"error": "invalid server name", "code": "invalid_server_name"},
                status=400,
            )
    else:
        if not name:
            return web.json_response({"error": "name is required"}, status=400)
        if not _is_valid_mcp_name(name):
            return web.json_response({"error": "invalid server name"}, status=400)
        names = [name]
    # The operator's answer to "share this server across chats?"
    # (``mcp_gateway.cwd_use``). Sent alone (no ``stub``) it records the answer;
    # sent with ``stub`` it is recorded in the same write.
    cwd_answer = body.get("cwd_use")
    if cwd_answer is not None:
        if batch or not isinstance(cwd_answer, str) or cwd_answer not in _CWD_ANSWERS:
            return web.json_response(
                {
                    "error": "cwd_use must be uses_cwd or not_used, for one server",
                    "code": "cwd_use_invalid",
                },
                status=400,
            )
        if name in KIROCREW_BIN_MCP_SERVERS:
            return web.json_response(
                {"error": "this server is not asked", "code": "cwd_use_not_asked"},
                status=400,
            )
    # ``trust_changes: false`` sent alone is the Sharing row's "stop trusting
    # changes": it only takes the choice off, so the next changed launch asks.
    if stub is None and cwd_answer is None and body.get("trust_changes") is False and not batch:
        async with _MCP_GATEWAY_APPLY_LOCK:
            try:
                await asyncio.to_thread(forget_trust, names)
            except OSError as exc:
                logger.warning("mcp launch approval store write failed: %s", exc)
                sel().log_api_access(
                    caller=request.get("user", "dashboard"),
                    operation="mcp_gateway_trust_changes",
                    outcome="denied",
                    source="dashboard",
                    resources=f"name={name} code=approval_write_failed"[:256],
                )
                return web.json_response(
                    {
                        "error": "could not record the launch approval",
                        "code": "approval_write_failed",
                    },
                    status=503,
                )
        sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="mcp_gateway_trust_changes",
            outcome="ok",
            source="dashboard",
            resources=f"name={name} trust_changes=False"[:256],
        )
        return web.json_response({"ok": True, "name": name, "trust_changes": False})
    # ``trust_changes: true`` sent alone is the Sharing row's tick: the owner's
    # click turns the choice back on for a server that is shared and whose
    # current launch the store already approves, so it approves no new launch.
    if stub is None and cwd_answer is None and body.get("trust_changes") is True and not batch:
        return await _grant_trust_from_row(request, name)
    if (stub is None and cwd_answer is None) or (stub is not None and not isinstance(stub, bool)):
        return web.json_response({"error": "stub must be a boolean"}, status=400)
    if batch and stub:
        return web.json_response(
            {
                "error": "stub=true requires one displayed launch per request",
                "code": "batch_stub_requires_individual",
            },
            status=400,
        )
    # Opt-in: "stub only the ones the evidence allows, and decide that yourself".
    #
    # The alternative -- a client filtering the rows it already has -- can only
    # answer for the moment it read them. Sharing is a separate switch another
    # dashboard or the CLI can flip, and the verdicts themselves move as
    # measurements land, so any client-side answer is a snapshot that the write
    # may not match by then. Resolving it HERE, inside the same lock hold that
    # performs the write, means the decision and the write see one state.
    #
    # Only meaningful for ``stub: true``: unstubbing needs no evidence, and
    # refusing to unstub a server whose verdict has since weakened would strand
    # the operator with a stub they explicitly asked to remove.
    resolve_eligibility = body.get("resolve_eligibility", False)
    if not isinstance(resolve_eligibility, bool):
        return web.json_response(
            {
                "error": "resolve_eligibility must be a boolean",
                "code": "resolve_eligibility_not_bool",
            },
            status=400,
        )

    defer_apply = body.get("defer_apply", False)
    if not isinstance(defer_apply, bool) or (defer_apply and (batch or stub is not True)):
        return web.json_response(
            {
                "error": "defer_apply is only valid as a boolean for one stub write",
                "code": "defer_apply_invalid",
            },
            status=400,
        )

    def _log_stub_rejection(code: str) -> None:
        sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation=f"mcp_stub_rejected_{code}",
            outcome="denied",
            source="dashboard",
            resources=f"code={code} names={','.join(names)}"[:256],
        )

    def _launch_over_cap_response(over_cap: list[str]) -> web.Response:
        _log_stub_rejection("launch_over_cap")
        return web.json_response(
            {
                "error": (
                    "more launches resolve for "
                    + ", ".join(over_cap)
                    + " than one approval can record. Nothing was changed."
                ),
                "code": "launch_over_cap",
                "over_cap": over_cap,
            },
            status=409,
        )

    expected_launch = body.get("expected_launch")
    if expected_launch is not None and (batch or not stub or not isinstance(expected_launch, str)):
        _log_stub_rejection("expected_launch_invalid")
        return web.json_response(
            {
                "error": "expected_launch is only valid as a string for one stub approval",
                "code": "expected_launch_invalid",
            },
            status=400,
        )

    # "Always trust changes to this server": only the Review dialog's press sends
    # it, with the launch it shows. A card (``expected_entry``), which an agent
    # proposes, never carries it.
    trust_changes = body.get("trust_changes", False)
    if not isinstance(trust_changes, bool) or (
        trust_changes and (expected_launch is None or "expected_entry" in body)
    ):
        _log_stub_rejection("trust_changes_invalid")
        return web.json_response(
            {
                "error": "trust_changes is only valid on one approval of a launch shown here",
                "code": "trust_changes_invalid",
            },
            status=400,
        )

    expected_entry = body.get("expected_entry")
    if "expected_entry" in body and (batch or not stub or not isinstance(expected_entry, dict)):
        return web.json_response(
            {"error": "invalid expected_entry", "code": "expected_entry_invalid"}, status=400
        )

    # A remote server the gateway shares has no launch: its switch back on needs no approval.
    if stub is True and not batch and cwd_answer is None:
        from kiro_crew.mcp_gateway import remote_share

        remote_rows = await asyncio.to_thread(_collect_server_rows)
        kept = await asyncio.to_thread(folder_use.edition_per_chat, names)
        if name in remote_rows and remote_share.row_shareable(name, remote_rows[name], kept):
            from kiro_crew.dashboard.handlers.mcp_remote_share_switch import drop_remote_opt_out

            # The shortcut is for an unpinned toggle only. A confirmation pins a launch
            # that was shown, and the declaration is a remote one now: refused as stale.
            if expected_launch is not None:
                _log_stub_rejection("launch_changed_since_display")
                return web.json_response(
                    {
                        "error": "the launch changed after it was shown; refresh before approving",
                        "code": "launch_changed_since_display",
                    },
                    status=409,
                )
            return await drop_remote_opt_out(request, name)

    # The toggle approves a NAME; what that name launches is approved by content
    # (``mcp_gateway.launch_approval``). Resolve it NOW, from the inputs the
    # gateway's own rewrite reads, and approve exactly that: the rewrite that
    # would otherwise observe it runs at the next gateway start, and an agent
    # can edit ``mcp.json`` or a spec in between. Before any write, so a name
    # with nothing to approve changes nothing.
    # An answer sent alone can still put a rostered server back into routing (the
    # roster lists it, and the answer was what kept it per chat). The broker then
    # applies only a launch the store already approves; any other launch goes
    # through the press below, which pins and approves it.
    answer_launch_approved = False
    if stub is None and cwd_answer == _CWD_NOT_USED:
        answer_launch_approved = await asyncio.to_thread(_launch_already_approved, name)
    # Resolution rebuilds the specs, so the write must bind the answer to a scan
    # taken afterwards. Keep an early roots guard to avoid rebuilding refused
    # launches, then refresh and recheck that scan if the stub resolves a launch.
    declarations = await asyncio.to_thread(_folder_declarations)
    # Read with the scan the write is bound to, like the roots facts: the
    # rewriter keeps these names per chat on every start.
    labelled = declarations.labelled_among(names)
    # The rewriter keeps these per chat on every start too.
    edition_kept = await asyncio.to_thread(folder_use.edition_per_chat, names)
    gw_cfg = (await asyncio.to_thread(KiroCrewConfig.load)).mcp_gateway
    folder_free = await asyncio.to_thread(folder_use.edition_folder_free)
    asked_roots = await asyncio.to_thread(folder_use.roots_requesting, gw_cfg.socket_path)

    def _roots_refusal() -> web.Response | None:
        if not stub or resolve_eligibility:
            return None
        stored_answers = dict(getattr(gw_cfg, "cwd_use", None) or {})
        stored_bindings = dict(getattr(gw_cfg, "cwd_use_launch", None) or {})
        if cwd_answer is not None:
            # The answer sent with this press is the one the write below records,
            # bound the same way, so it is the one the folder rule reads.
            stored_answers[name] = cwd_answer
            stored_bindings.pop(name, None)
            launch_now = declarations.launch(name)
            if cwd_answer == _CWD_NOT_USED and launch_now:
                stored_bindings[name] = launch_now
        if declarations.per_chat(names, asked_roots, folder_free, stored_answers, stored_bindings):
            _log_stub_rejection("cwd_roots")
            return web.json_response(
                {
                    "error": (
                        "this server asked a chat for its project folder, so each "
                        "chat runs its own copy. Nothing was changed."
                    ),
                    "code": "cwd_roots",
                },
                status=409,
            )
        return None

    def _label_refusal() -> web.Response | None:
        # The rewriter keeps an opted-in server per chat on every start, so an
        # override recorded here would approve a launch that is never shared.
        if not stub or resolve_eligibility or not labelled:
            return None
        return _label_response()

    def _label_response() -> web.Response:
        _log_stub_rejection("session_label")
        return web.json_response(
            {
                "error": (
                    "this server opts into the per-session label, so each chat "
                    "runs its own copy and it is never shared. Nothing was changed."
                ),
                "code": "session_label",
            },
            status=409,
        )

    def _edition_refusal() -> web.Response | None:
        # Same reason as the label: an override recorded here would approve a
        # launch the rewriter never shares.
        if not stub or resolve_eligibility or not edition_kept:
            return None
        _log_stub_rejection("edition_per_chat")
        return web.json_response(
            {
                "error": (
                    "this edition keeps this server in each chat, so it is never "
                    "shared. Nothing was changed."
                ),
                "code": "edition_per_chat",
            },
            status=409,
        )

    # The label and the edition's list first: each keeps the server per chat
    # whatever the folder answer, so the roots refusal's folder question could
    # not help.
    refusal = _label_refusal() or _edition_refusal() or _roots_refusal()
    if refusal is not None:
        return refusal
    launches: dict[str, list[Any]] = {}
    if stub:
        try:
            launches = await asyncio.to_thread(launch_resolve.resolve_launches, names)
        except Exception as exc:
            logger.warning("mcp launch resolution failed: %s", exc)
            _log_stub_rejection("launch_resolve_failed")
            return web.json_response(
                {
                    "error": "could not resolve the launch to approve",
                    "code": "launch_resolve_failed",
                },
                status=503,
            )
        declarations = await asyncio.to_thread(_folder_declarations)
        labelled = declarations.labelled_among(names)
        refusal = _label_refusal() or _edition_refusal() or _roots_refusal()
        if refusal is not None:
            return refusal
        over_cap = [n for n in names if n in getattr(launches, "over_cap", ())]
        if over_cap:
            return _launch_over_cap_response(over_cap)
        unresolved = [n for n in names if not launches.get(n)]
        if unresolved and not resolve_eligibility:
            _log_stub_rejection("launch_unresolved")
            return web.json_response(
                {
                    "error": (
                        "no agent declares a launch the gateway would run for "
                        + ", ".join(unresolved)
                        + ", so there is nothing to approve. Nothing was changed."
                    ),
                    "code": "launch_unresolved",
                    "unresolved": unresolved,
                },
                status=409,
            )

        # Every approval is a compare-and-set on a complete launch display,
        # including the first time a name is stubbed.
        current_display = display_launches(names[0], launches.get(names[0], ()))
        if not current_display["complete"]:
            _log_stub_rejection("launch_display_incomplete")
            return web.json_response(
                {
                    "error": "the launch display is incomplete and cannot be approved",
                    "code": "launch_display_incomplete",
                },
                status=409,
            )
        if expected_launch is None:
            _log_stub_rejection("expected_launch_required")
            return web.json_response(
                {
                    "error": "display the launch before approving it",
                    "code": "expected_launch_required",
                },
                status=409,
            )
        stored_refusals = await asyncio.to_thread(refused_servers)
        stored = stored_refusals.get(names[0])
        current_expected = current_display.get("expected_launch")
        # The fresh resolution is what the approval records and what gatewayd
        # checks at launch, so a token pinning it is approved whatever the stored
        # refusal pins. Only a gateway start rewrites that refusal, so once the
        # launch moves past it (a tool update relocating the command) no press of
        # a page showing it could match: that miss returns the launch the name
        # resolves to now, for the page to show and the operator to approve.
        if expected_launch != current_expected and stored is not None:
            _log_stub_rejection("launch_display_stale")
            return web.json_response(
                {
                    "error": (
                        "the launch changed again after the refusal shown was recorded; "
                        "approve the launch it resolves to now"
                    ),
                    "code": "launch_display_stale",
                    "launch": current_display,
                },
                status=409,
            )
        if expected_launch != current_expected:
            _log_stub_rejection("launch_changed_since_display")
            return web.json_response(
                {
                    "error": "the launch changed after it was shown; refresh before approving",
                    "code": "launch_changed_since_display",
                },
                status=409,
            )

        if expected_entry is not None and not await asyncio.to_thread(
            launch_resolve.matches_entry, expected_entry, launches.get(name, []), server=name
        ):
            _log_stub_rejection("launch_differs_from_card")
            return web.json_response(
                {
                    "error": "the resolved launch differs from the card's entry",
                    "code": "launch_differs_from_card",
                },
                status=409,
            )

        approval_snapshot = await asyncio.to_thread(load_approvals)
        over_cap = [
            name
            for name in names
            if launches.get(name) and approval_snapshot.over_cap(target_stem(name))
        ]
        if over_cap:
            return _launch_over_cap_response(over_cap)

    path = config_path()
    # ``_MCP_GATEWAY_APPLY_LOCK`` outermost, in the SAME order the sharing toggle
    # takes it, so the two handlers serialize against each other in THIS process
    # and cannot deadlock. Inside it, BOTH locks are needed and neither implies
    # the other: ``update_config_locked``'s advisory FILE lock is what excludes
    # other processes, while ``_get_config_lock`` is what excludes this process's
    # agent-CRUD writers -- those call ``cfg.save()`` -> ``write_config_atomically``,
    # which takes no file lock, so the file lock alone would let an agent write
    # and a stub write clobber each other.
    #
    # Imported here rather than at module scope because agents imports mcp.
    from kiro_crew.dashboard.handlers.agents import _get_config_lock  # noqa: F811

    async with _MCP_GATEWAY_APPLY_LOCK:
        overlay = await asyncio.to_thread(_local_overlay_section)
        # BOTH keys this handler can write. The decision lands in
        # ``stub_overrides``, and ``config.local.json`` wins the deep merge
        # per-key, so an overlay that names it would shadow the base write: the
        # click would answer 200 while the gateway kept routing the previous way.
        # That is the same silent never-takes-effect failure the guard prevents
        # for the roster, so the check covers this key too.
        shadowed = _overlay_shadowed_keys(
            overlay,
            (
                "stub_servers",
                "stub_overrides",
                *(("cwd_use", "cwd_use_launch") if cwd_answer is not None else ()),
            ),
        )
        if shadowed:
            return web.json_response(
                {
                    "error": (
                        "config.local.json defines "
                        + " and ".join(f"mcp_gateway.{k}" for k in shadowed)
                        + ", which overrides config.json. Edit that file instead — "
                        "writing here would not change anything the gateway reads."
                    ),
                    "code": "overlay_owns_stub_servers",
                },
                status=409,
            )

        def _approval_write_failed(exc: OSError) -> web.Response:
            logger.warning("mcp launch approval store write failed: %s", exc)
            _log_stub_rejection("approval_write_failed")
            return web.json_response(
                {
                    "error": "could not record the launch approval",
                    "code": "approval_write_failed",
                },
                status=503,
            )

        revoked_snapshot = None
        # An answer that the server uses the folder also forgets its approval, so
        # a later edit that loses the answer cannot bring it back routed.
        if stub is False or (stub is None and cwd_answer == _CWD_USES):
            try:
                revoked_snapshot = await asyncio.to_thread(revoke, names)
            except OSError as exc:
                return _approval_write_failed(exc)

        async def _restore_revoked() -> None:
            if revoked_snapshot is not None:
                try:
                    await asyncio.to_thread(restore, revoked_snapshot)
                except OSError as exc:
                    # The response already names the failure that led here.
                    logger.warning("mcp launch approval restore failed: %s", exc)

        # Finish withdrawing trust before writing config, so a failure only
        # needs to restore the approval rows revoked above.
        if stub is False:
            try:
                await asyncio.to_thread(forget_trust, names)
            except OSError as exc:
                await _restore_revoked()
                return _approval_write_failed(exc)

        # A stub on writes the config before it records the approval, so a store
        # the approval write would refuse is refused first, with nothing written.
        if stub and any(launches.get(n) for n in names):
            try:
                await asyncio.to_thread(check_store_rewritable)
            except OSError as exc:
                return _approval_write_failed(exc)

        # The launch each name declares now, which a ``not_used`` answer is bound
        # to. A scan that fails reads as "cannot tell", which keeps every answer
        # exactly as it reads today rather than asking again.
        current_launch = {n: declarations.launch(n) for n in names}

        # Read here, off the loop, so ``list_servers()`` and its own config reads
        # stay out of the locked read-modify-write below.
        probe_current = (
            await asyncio.to_thread(_probe_currency) if resolve_eligibility and stub else {}
        )

        # Carries the compare-and-set outcome out of the mutate callback. Raising
        # through ``update_config_locked`` would abort the write, which is the
        # behaviour wanted, but it would also lose the value the caller must be
        # told; returning ``None`` from mutate skips the write just as cleanly and
        # keeps the reason addressable here.
        refused: dict[str, Any] = {}
        # Same shape for the eligibility decision: it is made inside the lock, and
        # the response has to report what was actually written rather than what was
        # asked for.
        resolved: dict[str, Any] = {}

        def _routes(section: dict) -> bool:
            """Whether the rewriter would route *name* from this config state."""
            merged = _deep_merge(section, overlay)
            if name not in _resolve_stub_servers(merged):
                return False
            answers, bindings = _resolve_cwd_use(merged), _resolve_cwd_use_launch(merged)
            # The gateway start's pass also keeps a launch that names the chat's
            # folder per chat (``FolderDeclarations.folder_users``) until it is
            # answered ``not_used``.
            if declarations.folder_users((name,), folder_free, answers, bindings):
                return False
            # And a server that opted into the per-session label, or that the
            # edition keeps per chat, on every start.
            if declarations.labelled_among((name,)) or name in edition_kept:
                return False
            return not declarations.per_chat((name,), asked_roots, folder_free, answers, bindings)

        def _mutate(data: dict) -> dict | None:
            section = data.setdefault("mcp_gateway", {})
            if not isinstance(section, dict):
                refused["code"] = "mcp_gateway_not_object"
                return None
            routed_before = stub is None and _routes(section)
            if cwd_answer is not None:
                answers = _resolve_cwd_use(section)
                answers[name] = cwd_answer
                section["cwd_use"] = {n: answers[n] for n in sorted(answers)}
                bindings = _resolve_cwd_use_launch(section)
                bindings.pop(name, None)
                launch_now = current_launch.get(name)
                if cwd_answer == _CWD_NOT_USED and launch_now:
                    bindings[name] = launch_now
                _set_cwd_bindings(section, bindings)
            if stub is None:
                # This handler decides whether the answer changed routing, from
                # the same resolver and folder rule the rewriter reads.
                routed_after = _routes(section)
                if routed_after and not routed_before and not answer_launch_approved:
                    refused["code"] = "expected_launch_required"
                    return None
                resolved["routing_changed"] = routed_after != routed_before
                resolved["routing_added"] = routed_after and not routed_before
                resolved["eligible"] = []
                return data
            written = list(names)
            if stub:
                # Peeled before the folder filter, so a labelled or edition-kept
                # server is reported for that rather than as an unanswered folder.
                label_skipped = [n for n in written if n in labelled]
                if label_skipped and not resolve_eligibility:
                    refused["code"] = "session_label"
                    return None
                edition_skipped = [n for n in written if n in edition_kept and n not in labelled]
                written = [n for n in written if n not in labelled and n not in edition_kept]
                # Routing runs the server in one fixed folder outside the
                # project, so only a server the operator said does not use the
                # folder is routed. Read here, under the lock, from the same deep
                # merge of config.json and config.local.json the loader reads.
                # A ``not_used`` answer counts only for the launch it was given
                # for (``effective_cwd_answer``); an answer with no binding, or a
                # launch that cannot be read, counts as it does today.
                merged = _deep_merge(section, overlay)
                answers = _resolve_cwd_use(merged)
                bindings = _resolve_cwd_use_launch(merged)
                unconfirmed = [
                    n
                    for n in written
                    if folder_use.folder_free_source(
                        n,
                        folder_free,
                        folder_use.effective_answer(n, answers, bindings, current_launch.get(n)),
                        asked_roots=(
                            not resolve_eligibility and folder_use.roots_observed(n, asked_roots)
                        ),
                        launch_free=declarations.launch_free(n),
                    )
                    is None
                    and folder_use.effective_answer(n, answers, bindings, current_launch.get(n))
                    != _CWD_NOT_USED
                ]
                if unconfirmed and not resolve_eligibility:
                    refused["code"] = "cwd_unconfirmed"
                    return None
                written = [n for n in written if n not in unconfirmed]
                resolved["cwd_skipped"] = [
                    *({"name": n, "reason": "session_label"} for n in label_skipped),
                    *({"name": n, "reason": "edition_per_chat"} for n in edition_skipped),
                    *({"name": n, "reason": "cwd_unconfirmed"} for n in unconfirmed),
                ]
            if resolve_eligibility and stub:
                # Effective value, so the overlay's `enabled` wins the same way the
                # deep merge gives it to the runtime. The overlay is a hand-edited
                # file with no programmatic writer, so it is read outside the lock;
                # the lock's job is the config.json read-modify-write this handler
                # races with (the sharing toggle, the CLI's `config set`).
                sharing_on = bool(
                    overlay["enabled"] if "enabled" in overlay else section.get("enabled", True)
                )
                written, skipped = _stub_eligibility(
                    written,
                    sharing_on=sharing_on,
                    probe_current=probe_current,
                    # Effective value, read the same way as ``enabled`` just above:
                    # the overlay wins, because that is what the rewriter will see.
                    # Taking the base value alone would let a base ``true`` plus an
                    # overlay ``false`` report a stub whose backend the rewriter
                    # then leaves direct. The absent-key fallback comes from the
                    # config field's own default (FORWARD_DECLARED_ENV_DEFAULT),
                    # not a literal: this reader and the rewriter must agree, or
                    # the batch skips servers the rewrite pools perfectly well.
                    forward_declared_env=bool(
                        overlay["forward_declared_env"]
                        if "forward_declared_env" in overlay
                        else section.get(
                            "forward_declared_env",
                            FORWARD_DECLARED_ENV_DEFAULT,
                        )
                    ),
                )
                # A name with no launch to approve would be stubbed with nothing
                # the gateway may run for it.
                skipped = [
                    *resolved["cwd_skipped"],
                    *skipped,
                    *(
                        {"name": n, "reason": "launch_unresolved"}
                        for n in written
                        if not launches.get(n)
                    ),
                ]
                written = [n for n in written if launches.get(n)]
                resolved["skipped"] = skipped
                resolved["sharing_on"] = sharing_on
                if not written:
                    # Nothing qualified. Returning None skips the write entirely
                    # rather than rewriting the file with an unchanged set.
                    resolved["eligible"] = []
                    return None
            resolved["eligible"] = written
            if stub:
                # An answer recorded before bindings existed is bound to the
                # launch it routes now, in this same write, so it is not asked
                # again and a later change of launch is.
                # Answers are read merged, as the eligibility check above reads
                # them, so an answer kept in config.local.json is bound too. An
                # overlay that owns the bindings is left alone: a base write
                # would be shadowed.
                own = _resolve_cwd_use_launch(section)
                answered = _resolve_cwd_use(_deep_merge(section, overlay))
                adopt: dict[str, str] = {}
                for n in written if "cwd_use_launch" not in overlay else ():
                    launch_now = current_launch.get(n)
                    if (
                        launch_now
                        and n not in own
                        and n not in KIROCREW_BIN_MCP_SERVERS
                        and answered.get(n) == _CWD_NOT_USED
                    ):
                        adopt[n] = launch_now
                if adopt:
                    _set_cwd_bindings(section, {**own, **adopt})
            # Freeze the alias through the SAME helper the sharing toggle uses, so
            # both writers leave the file in one shape. On a legacy install the
            # effective set comes from the deprecated `poolable_servers`, and reading
            # the raw `stub_servers` here would see nothing: the first toggle would
            # then persist only the server just clicked and silently unstub
            # everything the migration was preserving.
            _freeze_stub_servers(section, overlay)
            # The click is a DECISION about these names, recorded over the roster
            # rather than replacing it -- see `_record_stub_decisions`. Freezing
            # first is load-bearing: the prune compares against the roster, so it
            # has to run after the roster is settled or a legacy install's
            # migrated names would all read as deviations.
            _record_stub_decisions(section, written, stub)
            return data

        try:
            # Blocking: an advisory file lock plus config IO, and the lock can be
            # held by another process, so this must not run on the event loop.
            # ``_get_config_lock`` is held ACROSS the offload because the await
            # yields the event loop -- without it an agent-CRUD save could land
            # between this read and its write.
            #
            # Offloaded through the shielded helper rather than a bare
            # ``asyncio.to_thread``: a worker thread cannot be cancelled, so a
            # cancelled request would unwind both locks while the thread was still
            # mid-write, which is the same interleaving the locks exist to prevent.
            async with _get_config_lock():
                await _offload_config_write(update_config_locked, path, mutate=_mutate)
        except ConfigReadError:
            await _restore_revoked()
            return web.json_response({"error": "config.json is corrupt"}, status=500)
        except ConfigWriteRefused as exc:
            await _restore_revoked()
            return web.json_response({"error": str(exc), "code": exc.code}, status=400)
        except OSError as exc:
            await _restore_revoked()
            # OSError can carry a filesystem path; keep it server-side and send
            # the client a generic message (rendered verbatim into a localized UI).
            logger.warning("mcp config lock failed: %s", exc)
            return web.json_response(
                {"error": "could not lock config.json", "code": "config_lock_failed"},
                status=503,
            )

        if refused.get("code") == "mcp_gateway_not_object":
            await _restore_revoked()
            return web.json_response({"error": "mcp_gateway is not an object"}, status=500)
        if refused.get("code") == "expected_launch_required":
            # The press's own answer when it carries no launch: the page shows
            # the launch and sends it with this answer, as a press does.
            _log_stub_rejection("expected_launch_required")
            return web.json_response(
                {
                    "error": "display the launch before approving it",
                    "code": "expected_launch_required",
                },
                status=409,
            )
        if refused.get("code") == "session_label":
            await _restore_revoked()
            return _label_response()
        if refused.get("code") == "cwd_unconfirmed":
            await _restore_revoked()
            _log_stub_rejection("cwd_unconfirmed")
            return web.json_response(
                {
                    "error": (
                        "confirm this server can be shared across chats first. "
                        "Nothing was changed."
                    ),
                    "code": "cwd_unconfirmed",
                },
                status=409,
            )
        # Turning a stub on approves the launches resolved above for the names written.
        decided = list(resolved.get("eligible") or [])
        if stub and decided:
            approved = {n: launches[n] for n in decided if launches.get(n)}
            try:
                if trust_changes:
                    await asyncio.to_thread(functools.partial(approve, approved, trusted=decided))
                else:
                    await asyncio.to_thread(approve, approved)
            except OSError as exc:
                return _approval_write_failed(exc)

        state: DashboardState = request.app["state"]
        apply = getattr(state, "_mcp_gateway_apply_stub", None)
        applied: dict[str, Any] = {"applied": False}
        # One apply for the whole batch: the allowlist is already fully written, so a
        # single call records every name at once.
        audited = f"names={','.join(names)}" if batch else f"name={name}"
        if resolve_eligibility and stub:
            # Audit what was WRITTEN, not what was asked for -- the two differ by
            # design here, and the asked-for list is already in the request log.
            audited += f" written={','.join(resolved.get('eligible') or [])}"
        # Nothing qualified means nothing was written, so there is no new link for
        # an apply to pick up.
        nothing_written = bool(resolve_eligibility and stub and not resolved.get("eligible"))
        if stub is None and not resolved.get("routing_changed"):
            # Only the working-folder answer was written and it routes nothing
            # differently, so the broker is left alone.
            applied = {"applied": True, "restart_required": False}
        elif defer_apply and not nothing_written:
            # Recorded now, applied by the caller's later ``{"apply": true}``.
            applied = {"applied": False, "restart_required": False, "apply_deferred": True}
        elif apply is not None and not nothing_written:
            try:
                # An answer that adds a routed name is applied even when the
                # configured set is unchanged: only roots kept it per chat.
                approved_now = stub is True or bool(resolved.get("routing_added"))
                applied = await apply(
                    launch_approved=approved_now,
                    servers=(decided or names) if approved_now else (),
                )
            except Exception as exc:
                sel().log_api_access(
                    caller=request.get("user", "dashboard"),
                    operation="mcp_gateway_set_stub",
                    outcome="error",
                    source="dashboard",
                    resources=f"{audited} stub={stub} error={exc}",
                )
                # Detail is in the SEL log above; the verbatim-rendered client
                # body gets a generic message.
                return web.json_response(
                    {"error": "apply failed", "code": "mcp_apply_failed"}, status=500
                )
        elif not nothing_written:
            # No callback means no gateway wired this process -- but the allowlist
            # was already persisted above, so the change WAS recorded and takes
            # effect at the next start, which is exactly what the callback would
            # have reported. Answering it here keeps the client off its
            # ``applied: false`` fault branch, which would otherwise tell the
            # operator the gateway could not start a change that is safely saved.
            applied = {"applied": False, "restart_required": True}

    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="mcp_gateway_set_stub",
        outcome="ok",
        source="dashboard",
        resources=f"{audited} stub={stub} trust_changes={trust_changes}",
    )
    subject: dict[str, Any] = {"names": names} if batch else {"name": name}
    outcome: dict[str, Any] = {}
    if resolve_eligibility and stub:
        # The caller asked the server to decide, so the answer has to say what it
        # decided -- a bare ``ok`` would let the UI report a stub the write never
        # made. ``skipped`` carries a reason per name so the operator can act on a
        # count that surprised them.
        outcome = {
            "stubbed": resolved.get("eligible") or [],
            "skipped": resolved.get("skipped") or [],
            "sharing_on": resolved.get("sharing_on"),
        }
    if stub is None:
        # The page reads this rather than guessing from row flags whether the
        # answer put the server back into routing.
        outcome = {"routing_changed": bool(resolved.get("routing_changed"))}
    if name_not_string:
        logger.warning(
            "mcp gateway set-stub: name is a %s, not a string; saved as %r",
            type(raw_name).__name__,
            name,
        )
    return web.json_response({"ok": True, **subject, "stub": stub, **outcome, **applied})
