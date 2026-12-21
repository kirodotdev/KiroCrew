"""Discover launch sources and stage an owner-authorized local memory restore.

Two routes, both the machine owner's own browser session and nobody else's:

* ``GET /api/memory/cloud-restore/instances`` lists the signed-in account's other
  instances (id, a label that is safe to show, last sync), or says why there is none.
* ``POST /api/memory/cloud-restore`` ``{instance_id}`` stages a verified generation
  and answers how many records are ready. The next exclusive boot activates it.
  A home that holds memory, or was loaded before, is refused.

**Who may call.** The terminal restore refuses agent shells, sandboxed launches,
workload identities and non-interactive callers, so that a crewmate or an app can never
pull another instance's memory into this one. These routes give the same guarantee
with the dashboard's own means (:func:`owner_browser_refusal`): an ``X-Internal-Secret``
or agent-socket caller (kiro-cli, an MCP server, a subagent, a cron), an app token, a
relayed pane, a Shared Crew teammate and any non-owner session are refused before
anything is read. The write also passes the gateway's cross-site Origin check like
every mutating route. Neither route takes a file, a URL or a token: the snapshot comes
from the fixed Files origin of the vault's own Kiro sign-in.

**What a response carries.** A fixed code and fixed wording. No upstream message,
snapshot text, path or credential reaches a response or a log line.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.app_token_refusal import app_token_refusal
from kiro_crew.memory_cloud_sync import cloud, control, restore_live
from kiro_crew.memory_cloud_sync.restore_snapshot import InvalidSnapshot

from ._shared import _audit, read_bounded_json, require_owner_dashboard_request

logger = logging.getLogger(__name__)

OPERATION_LIST = "memory.cloud_restore.list"
OPERATION_LOAD = "memory.cloud_restore.load"

#: Fixed wording and status per code. The page shows its own translated text by code.
_REFUSALS: dict[str, tuple[int, str]] = {
    restore_live.UNSUPPORTED: (409, "This Crew cannot load memory from the dashboard."),
    restore_live.SHARED_CREW: (409, "A Shared Crew cannot load one person's memory."),
    restore_live.NOT_SIGNED_IN: (409, "Sign in to Kiro first."),
    restore_live.SIGN_IN_CHANGED: (409, "The Kiro sign-in changed. Nothing was loaded."),
    restore_live.MIGRATION_RUNNING: (503, "Crew is still preparing its memory. Try again soon."),
    restore_live.PROVIDER_MANAGED: (409, "A memory provider replaces Crew's memory here."),
    restore_live.ALREADY_LOADED: (409, "Memory was already loaded into this Crew."),
    restore_live.NOT_EMPTY: (409, "This Crew already holds memory of its own."),
    restore_live.CREWMATE_CONFLICT: (
        409,
        "A crewmate here has the name of one in the other instance and no private memory.",
    ),
    restore_live.UNAVAILABLE: (503, "Crew's memory is not available right now."),
    restore_live.SYNC_PENDING: (503, "Memory sync is still registering this Crew. Try again soon."),
    restore_live.INVALID_INSTANCE: (400, "Choose an instance from the list."),
    restore_live.OWN_INSTANCE: (400, "Choose another instance, not this one."),
    restore_live.IN_PROGRESS: (409, "A load is already running."),
    restore_live.INTERRUPTED: (
        409,
        "An earlier live import is incomplete. Use a new home.",
    ),
    restore_live.SYNC_OFF: (
        409,
        "Memory sync with the Kiro account is turned off in this Crew's settings.",
    ),
    restore_live.SYNC_FORBIDDEN: (
        403,
        "Your administrator's security policy does not allow memory sync with the Kiro account.",
    ),
}

#: What a cloud failure reads as. Never the upstream's own message.
_CLOUD: dict[str, tuple[int, str, str]] = {
    cloud.KIND_SIGN_IN: (409, restore_live.NOT_SIGNED_IN, "Sign in to Kiro first."),
    "kiro_sign_in_unavailable": (409, restore_live.NOT_SIGNED_IN, "Sign in to Kiro first."),
    "kiro_region_unsupported": (
        409,
        "region_unsupported",
        "No verified Kiro Files endpoint for this sign-in region.",
    ),
    cloud.KIND_ACCOUNT_UNVERIFIED: (
        409,
        "account_unverified",
        "Could not verify that the instance belongs to this account. Nothing was loaded.",
    ),
    cloud.KIND_FORBIDDEN: (
        409,
        "forbidden",
        "This account may not read that instance. Nothing was loaded.",
    ),
    cloud.KIND_DISABLED: (409, "sync_disabled", "Memory sync is turned off for this account."),
    cloud.KIND_GONE: (409, "snapshot_expired", "The memory snapshot expired. Try again later."),
    cloud.KIND_CONFLICT: (
        409,
        "source_changed",
        "The instance changed while loading. Wait for its next snapshot and try again.",
    ),
    cloud.KIND_NOT_FOUND: (404, "not_found", "That instance is no longer available."),
}
_CLOUD_OTHER = (502, "cloud_unavailable", "Could not reach Kiro. Nothing was loaded.")

#: The load in flight, so the loop's weak reference is not the only one.
_RUNNING: set[asyncio.Future[Any]] = set()


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _refused(code: str) -> web.Response:
    status, message = _REFUSALS.get(code, (409, "The load was refused."))
    return _error(status, code, message)


async def owner_browser_refusal(request: web.Request, operation: str) -> web.Response | None:
    """Admit the machine owner's own dashboard session; refuse and audit everyone else.

    In order: the internal transport (the secret header or an agent-socket grant), an
    app token, a pane relayed for a capability holder, then every dashboard session
    that is not the owner's, a Shared Crew teammate's included.
    """
    from kiro_crew.dashboard.agent_ipc import GRANT_KEY as AGENT_IPC_GRANT_KEY
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    if (
        request.get("internal_auth") is True
        or request.headers.get("X-Internal-Secret") is not None
        or request.get(AGENT_IPC_GRANT_KEY) is not None
    ):
        await _audit(request, operation, "denied", "internal_caller")
        return _error(403, "owner_only", "owner authorization required")
    claim = request.get("app")
    if isinstance(claim, str) and claim:
        await _audit(request, operation, "denied", "app_token")
        return app_token_refusal(
            "load memory from another Crew instance",
            "Use the machine owner’s own dashboard session.",
        )
    if relayed_by_pane(request):
        await _audit(request, operation, "denied", "relayed_pane")
        return _error(403, "owner_only", "owner authorization required")
    denial = await require_owner_dashboard_request(request, operation)
    if denial is not None:
        return denial
    if not is_host_owner_dashboard_request(request):
        await _audit(request, operation, "denied", "teammate")
        return _error(403, "owner_only", "owner authorization required")
    return None


def _boot_migrating(request: web.Request) -> bool | None:
    """The gateway's answer about its boot migration; None before memory has started."""
    probe = getattr(request.app["state"], "_memory_boot_migrating", None)
    return bool(probe()) if callable(probe) else None


def _recorded() -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
    try:
        record = restore_live.read_record()
    except restore_live.LoadRefused:
        return None, "", {}
    state = record.get("state")
    status = {}
    if record.get("destination") and state in (
        restore_live.restore_record.STATE_PENDING,
        restore_live.STATE_LOADED,
    ):
        status = {
            "status": "completed" if state == restore_live.STATE_LOADED else "restart_required",
            "instanceId": record["source_id"],
            "importedRecords": record["count"],
        }
    failure = restore_live.activation_failure()
    if failure and (
        not record
        or (
            state == restore_live.restore_record.STATE_PENDING
            and record.get("source_id") == failure.get("instanceId")
        )
    ):
        # The code the activation refused with travels under its own name. In the
        # answer ``reason`` is the list's alone, and ``retry`` is derived from it.
        status = dict(failure)
        status["activation_reason"] = status.pop("reason")
    return (
        restore_live.loaded_summary(record),
        record["source_id"] if state == restore_live.restore_record.STATE_APPLYING else "",
        status,
    )


async def api_memory_cloud_restore_instances(request: web.Request) -> web.Response:
    """GET /api/memory/cloud-restore/instances — the account's other Crew instances.

    Always 200 for the owner: ``instances`` is empty with a ``reason`` when the home
    cannot take a load, nobody is signed in, or the account has no other instance.
    ``loaded`` is the finished load, if any; ``interrupted`` names the instance an
    unfinished load must be finished from.

    The page renders this answer and decides nothing itself. ``can_restore`` says
    whether this host can restore at all, and ``terminal_restore`` whether the
    terminal command is an option here, so a host that cannot restore is offered
    neither. ``retry`` says how the page comes back from ``reason``
    (:func:`.restore_live.retry_of`): ``"auto"`` while memory is still being prepared
    or the registration is in flight, so the page asks again by itself; ``"ask"`` when
    the owner can change it; ``""`` when there is nothing to retry.

    With ``?for_launch=1`` the destination is a new Crew. The list includes the
    parent if registered. No local restore status or terminal action is offered.

    ``reason`` is the list's own and nothing else. With ``status: "activation_failed"``
    the code the activation refused with is ``activation_reason``, a field of its own,
    so the page can still say why there is nothing to pick.
    """
    refusal = await owner_browser_refusal(request, OPERATION_LIST)
    if refusal is not None:
        return refusal
    # A launch only discovers account sources. Never inspect the parent as a destination.
    for_launch = request.query.get("for_launch") == "1"
    loaded, interrupted, status = (
        (None, "", {}) if for_launch else await asyncio.to_thread(_recorded)
    )
    try:
        if for_launch:
            instances, reason = await restore_live.launch_sources()
        else:
            instances, reason = await restore_live.sources(_boot_migrating(request))
    except cloud.CloudError as exc:
        instances, reason = [], _CLOUD.get(exc.kind, _CLOUD_OTHER)[1]
    except Exception as exc:  # noqa: BLE001 - the type only: a message can carry a URL
        logger.warning("memory load: the instance list failed (%s)", type(exc).__name__)
        instances, reason = [], _CLOUD_OTHER[1]
    return web.json_response(
        {
            "instances": instances,
            "reason": reason,
            "retry": restore_live.retry_of(reason),
            "can_restore": not for_launch and control.host_can_restore(),
            "terminal_restore": not for_launch and restore_live.terminal_restore_offered(reason),
            "loaded": loaded,
            "interrupted": interrupted,
            **status,
        }
    )


async def api_memory_cloud_restore(request: web.Request) -> web.Response:
    """POST /api/memory/cloud-restore — load one instance's memory into this home, once.

    On success every store is staged and a restart is required. Only the
    successor reports completion; the serving gateway keeps its current stores.
    """
    refusal = await owner_browser_refusal(request, OPERATION_LOAD)
    if refusal is not None:
        return refusal
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    instance_id = body.get("instance_id")
    if not isinstance(instance_id, str):
        return _refused(restore_live.INVALID_INSTANCE)
    # A page that goes away must not cancel an explicitly confirmed stage: it runs
    # as its own task, held here until it ends.
    work = asyncio.ensure_future(restore_live.load(instance_id, _boot_migrating(request)))
    _RUNNING.add(work)
    work.add_done_callback(_RUNNING.discard)
    try:
        result = await asyncio.shield(work)
    except restore_live.LoadRefused as exc:
        logger.info("memory load refused: %s (%s)", exc.code, restore_live.refusing_check(exc))
        await _audit(request, OPERATION_LOAD, "denied", exc.code)
        return _refused(exc.code)
    except InvalidSnapshot:
        # The exception names a line number only; the page gets neither.
        await _audit(request, OPERATION_LOAD, "error", "invalid_snapshot")
        return _error(
            422,
            "invalid_snapshot",
            "The memory snapshot is damaged or not supported. Nothing was loaded.",
        )
    except cloud.CloudError as exc:
        status, code, message = _CLOUD.get(exc.kind, _CLOUD_OTHER)
        await _audit(request, OPERATION_LOAD, "error", code)
        return _error(status, code, message)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the type only: a message can carry a path or URL
        logger.warning("memory load failed (%s)", type(exc).__name__)
        await _audit(request, OPERATION_LOAD, "error", "failed")
        return _error(500, "failed", "The load did not complete. Nothing was loaded.")
    await _audit(request, OPERATION_LOAD, "success", f"records={result['loaded']}")
    return web.json_response({"ok": True, **result})
