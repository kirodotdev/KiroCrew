"""Owner-only capability editor; all disk work runs outside the event loop."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Generic, TypeVar, cast

from aiohttp import web

from kiro_crew.agent_capabilities import CapabilityError, CapabilityService
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import agent_folders
from kiro_crew.dashboard.agent_name_segment import agent_route_name, invalid_agent_name_response
from kiro_crew.dashboard.chat_utils import drained_to_thread
from kiro_crew.dashboard.handlers._bounded_read import TIMED_OUT, bounded_read, shown_bot_file
from kiro_crew.dashboard.handlers._shared import (
    SkillCatalogSnapshot,
    _skill_key_roots,
    require_owner_dashboard_request,
    skill_uri_for_key,
    walk_skill_catalog,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.mcp_gateway.secret_uri import routed_for_secret_reference, secret_reference_keys

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_SERVICE = web.AppKey("member_capability_service", CapabilityService)

#: The skill catalogs the change-card step running in this context has walked, by
#: project, in ``walked`` (:func:`one_catalog_walk`); ``None`` outside a step.
_STEP_WALKS: ContextVar[SimpleNamespace | None] = ContextVar("capability_step_walks", default=None)

_CatalogEntry = tuple[list[tuple[str, Path]], SkillCatalogSnapshot, dict[str, str]]

_CATALOG_LOCK = threading.Lock()
# Per project: the skill roots it walked, the walk, and the rendered mapping.
# Oldest first: a publish past the count bound drops the least recently used one.
_CATALOG_CACHE: dict[str, _CatalogEntry] = {}
#: How many projects' catalogs the cache keeps.
_CATALOG_CACHE_PROJECTS = 16
#: The most skill roots, skills, or directories a walk read, one cached catalog may hold. A
#: larger walk is answered as is and not cached, so its reads walk every time.
_CATALOG_CACHE_MAX_PATHS = 4096
#: The longest project path the cache keys; a longer one is answered uncached.
_CATALOG_CACHE_MAX_KEY = 4096


def _cacheable(
    project: str,
    roots: list[tuple[str, Path]],
    snapshot: SkillCatalogSnapshot,
    rendered: dict[str, str],
) -> bool:
    # A walk that skipped a path it could not verify is never cached:
    # ``changed()`` would miss that path, so the short catalog would stick.
    return (
        snapshot.complete
        and len(project) <= _CATALOG_CACHE_MAX_KEY
        and len(roots) <= _CATALOG_CACHE_MAX_PATHS
        and len(snapshot.dir_mtimes) <= _CATALOG_CACHE_MAX_PATHS
        and len(rendered) <= _CATALOG_CACHE_MAX_PATHS
    )


def _publish(project: str, entry: _CatalogEntry) -> None:
    """Store *entry* as the newest; evict past :data:`_CATALOG_CACHE_PROJECTS`. Caller holds the lock."""
    _CATALOG_CACHE.pop(project, None)
    _CATALOG_CACHE[project] = entry
    while len(_CATALOG_CACHE) > _CATALOG_CACHE_PROJECTS:
        del _CATALOG_CACHE[next(iter(_CATALOG_CACHE))]


def _still_fresh(entry: _CatalogEntry | None, roots: list[tuple[str, Path]]) -> bool:
    # A different root list (``skills.extra_paths`` edited) is a miss: ``changed()``
    # only stats directories the earlier walk read, so it cannot see a new root.
    return entry is not None and entry[0] == roots and not entry[1].changed()


def _remember(walked: dict | None, project: str, found: dict[str, str]) -> dict[str, str]:
    if walked is not None:
        walked[project] = dict(found)
    return dict(found)


def _catalog(project: str) -> dict[str, str]:
    step = _STEP_WALKS.get()
    walked = step.walked if step is not None else None
    if walked is not None and project in walked:
        return dict(walked[project])
    # The catalog's project is the member's cwd, not an unrelated open chat.
    view = cast(
        DashboardState, SimpleNamespace(_slots={"member": SimpleNamespace(project=project)})
    )
    roots = _skill_key_roots(view, "member")
    # Catalog validation and walking can outlive a request. Hold the lock only
    # while reading or publishing cache state so filesystem I/O cannot poison later reads.
    while True:
        with _CATALOG_LOCK:
            cached = _CATALOG_CACHE.get(project)
        if cached is None:
            break
        fresh = _still_fresh(cached, roots)
        with _CATALOG_LOCK:
            if _CATALOG_CACHE.get(project) is not cached:
                continue
            if fresh:
                _publish(project, cached)
                return _remember(walked, project, cached[2])
            break

    snapshot = walk_skill_catalog(view, "member", roots)
    catalog = snapshot.entries
    rendered = {key: uri for key in catalog if (uri := skill_uri_for_key(key, view, catalog))}
    while True:
        with _CATALOG_LOCK:
            current = _CATALOG_CACHE.get(project)
        current_fresh = _still_fresh(current, roots)
        with _CATALOG_LOCK:
            if _CATALOG_CACHE.get(project) is not current:
                continue
            if current is not None and current_fresh:
                return _remember(walked, project, current[2])
            if _cacheable(project, roots, snapshot, rendered):
                _publish(project, (roots, snapshot, rendered))
            return _remember(walked, project, rendered)


@contextmanager
def one_catalog_walk() -> Iterator[None]:
    """Walk each project's skill catalog at most once in this block: one change-card step.

    The card hook opens it around every step, and only a Bot tools card step
    reads the catalog. Its preview step reads the Bot's tools for the card's check
    and again in the route; its save step reads them in the route and, on Apply,
    again for the card's read after the write. The walk is most of what each read
    costs (thousands of file calls), and that step writes the Bot's own file,
    never a skill folder, so its reads share one walk. The rest of each read (the
    Bot's file, its rows, the revision) still runs every time. A step that writes
    a skill folder must not read the catalog in this block after its write, nor
    start a task that does. The block ends with the step, so the next step, each
    Undo step and every other request walk again, and so does a task started in
    the block once it has ended.
    """
    step = SimpleNamespace(walked={})
    token = _STEP_WALKS.set(step)
    try:
        yield
    finally:
        step.walked = None
        _STEP_WALKS.reset(token)


def _connections() -> dict[str, dict]:
    from kiro_crew.mcp_discovery import (
        _load_agent_config,
        _load_mcp_json_by_source,
        _scope_priority,
    )
    from kiro_crew.mcp_utils import kiro_oauth_wire_entry

    # Select one whole configured definition. Do not reconstruct a transport
    # from display metadata, which omits timeout and native OAuth options.
    sources = _load_mcp_json_by_source()
    result = dict(_load_agent_config().get("mcpServers", {}))
    for scope in _scope_priority(sources):
        for name, spec in sources.get(scope, {}).items():
            result.setdefault(name, spec)
    return {
        name: kiro_oauth_wire_entry(spec, store_entry=None, server=name)
        for name, spec in result.items()
        if isinstance(spec, dict)
    }


def _routes(name: str, entry: object, routed: Collection[str]) -> bool:
    """Whether the overlay rewriter wraps this spec server for *routed* (its own rule)."""
    env = entry.get("env") if isinstance(entry, dict) else None
    return name in routed or bool(
        secret_reference_keys(env) and routed_for_secret_reference(name, routed)
    )


def _put_routed(service: CapabilityService, name: str, body: object) -> tuple[dict, dict]:
    """Save, and name the gateway-routed servers it gave a Bot's own file.

    Routed: a ``set`` of an ``mcpServers`` entry the current
    ``mcp_gateway.stub_servers`` routes (``_routes``), on a Bot that owns its
    file. Only such a save changes what the Bot's overlay must carry. Answers
    each routed id with its saved entry. Blocking.
    """
    from kiro_crew.mate_capabilities import _load_spec

    result = service.put(name, body)
    if result.get("mode") != "mate" or not isinstance(body, dict):
        return result, {}
    ids: set[str] = {
        op["id"]
        for op in body.get("operations") or []
        if isinstance(op, dict)
        and isinstance(op.get("id"), str)
        and op.get("section") == "mcpServers"
        and op.get("action") == "set"
    }
    if not ids:
        return result, {}
    try:
        servers = _load_spec(name)[1].get("mcpServers") or {}
    except Exception:  # noqa: BLE001 - the save is done; it only skips the refresh
        logger.warning("Could not read the routing after a Bot save", exc_info=True)
        return result, {}
    return result, routed_entries({i: servers.get(i) for i in ids})


def routed_entries(servers: dict[str, object]) -> dict[str, object]:
    """The *servers* just saved in a Bot's own file that the current
    ``mcp_gateway.stub_servers`` routes (``_routes``), each with its entry. Blocking."""
    if not servers:
        return {}
    try:
        stubs = frozenset(KiroCrewConfig.load().mcp_gateway.stub_servers)
    except Exception:  # noqa: BLE001 - the save is done; it only skips the refresh
        logger.warning("Could not read the routing after a Bot save", exc_info=True)
        return {}
    return {i: entry for i, entry in servers.items() if _routes(i, entry, stubs)}


def broker_restart_rows(routed: dict[str, object]) -> list[dict[str, str]]:
    """The preview rows for the broker restart a save giving *routed* would run, if any.

    *routed* as :func:`routed_entries` answers it for the entries the save would
    write. Only a routed launch the running broker cannot take in place restarts it
    (``launches_restarting_broker``), and that restart reaches every chat, so the
    rows say so. Blocking.
    """
    from kiro_crew.config.component_restart import part_rows
    from kiro_crew.mcp_gateway.overlay_refresh import launches_restarting_broker

    if not routed or not launches_restarting_broker(routed):
        return []
    return part_rows("mcp_broker", gateway_wide=True)


def proposed_routed(name: str, body: object) -> dict[str, object]:
    """The routed servers a capabilities *body* would set in Bot *name*'s own file.

    Each ``set`` of an ``mcpServers`` entry, as the save writes it: the sent value
    over the entry the file holds (a kept transport field is not sent again).
    Blocking.
    """
    from kiro_crew.mate_capabilities import _load_spec

    ops = [
        op
        for op in (body.get("operations") or [] if isinstance(body, dict) else [])
        if isinstance(op, dict)
        and op.get("section") == "mcpServers"
        and op.get("action") == "set"
        and isinstance(op.get("id"), str)
        and isinstance(op.get("value"), dict)
    ]
    if not ops:
        return {}
    try:
        stored = _load_spec(name)[1].get("mcpServers") or {}
    except Exception:  # noqa: BLE001 - the preview already read the file
        stored = {}
    return routed_entries(
        {
            op["id"]: {**(stored.get(op["id"]) or {}), **op["value"]}
            for op in ops
            if isinstance(stored.get(op["id"]) or {}, dict)
        }
    )


async def save_and_refresh_overlays(
    save: Callable[[], tuple[dict, dict]],
    *,
    before: Callable[[], None] | None = None,
    may_restart_broker: bool = True,
) -> dict:
    """Run *save* under the overlay refresh, so the Bot's worker gets its new routed stub.

    *save* writes the Bot's file and answers ``(result, routed)``: what the
    route returns, and the gateway-routed servers the write gave the file
    (:func:`routed_entries`). It runs as the refresh's ``register`` step, under the
    broker's refresh lock: a write landing between the refresh's probe and its
    publish would publish a stub for a target the daemon does not hold. With no
    broker (or a refresh that failed before registering) it runs here instead.
    A routed server the refresh did not publish as a stub (it asked for a
    restart, raised, or the running broker does not serve that server yet) is taken
    by the running broker in place (``restart_broker_after_agent_change``), so every
    other server keeps running. Only a launch it cannot take in place restarts the
    broker, and only when the save's preview named that restart
    (:func:`broker_restart_rows`, the same rule): the gateway keeps running and every
    open chat keeps its conversation. With *may_restart_broker* off (a save that
    showed no preview: an app's ``members.create``) the broker never restarts.
    A server neither brought up, or one with no broker, is surfaced as
    ``gateway_restart_required`` on the result: the change card and **Add
    abilities** say so. *before* is run on the event loop, with the config lock
    held, right before *save*.
    """
    from kiro_crew.dashboard.handlers.agents import _get_config_lock
    from kiro_crew.mcp_gateway.overlay_refresh import (
        refresh_after_agent_change,
        restart_broker_after_agent_change,
    )

    box: list = []

    async def _locked_save() -> None:
        async with _get_config_lock():
            if before is not None:
                before()
            box.append(await drained_to_thread(save))

    async def _register() -> bool:
        try:
            await _locked_save()
        except Exception as exc:  # noqa: BLE001 - re-raised below, after the refresh
            # A refused save wrote nothing, so there is nothing to rewrite.
            box.append(exc)
            return False
        except BaseException as exc:
            box.append(exc)
            raise
        return bool(box[0][1])

    refreshed = await refresh_after_agent_change(_register)
    if not box:  # no broker serves, or the refresh failed before registering
        await _locked_save()
    if isinstance(box[0], BaseException):
        raise box[0]
    result, routed = box[0]
    applied = isinstance(refreshed, dict) and refreshed.get("applied") is True
    served = refreshed.get("serving_stub_servers", ()) if applied else ()
    pending = {i: entry for i, entry in routed.items() if not _routes(i, entry, served)}
    if pending:
        restart = may_restart_broker and bool(await asyncio.to_thread(broker_restart_rows, pending))
        restarted = await restart_broker_after_agent_change(pending, in_place_only=not restart)
        if isinstance(restarted, dict) and restarted.get("applied") is True:
            served = restarted.get("stub_servers", ())
    if any(not _routes(i, entry, served) for i, entry in routed.items()):
        result["gateway_restart_required"] = True
    return result


def capability_service(request: web.Request) -> CapabilityService:
    """The one service behind the Capabilities page, made on first use."""
    service = request.app.get(_SERVICE)
    if service is None:
        service = CapabilityService(_catalog, _connections)
        request.app[_SERVICE] = service
    return service


@dataclass
class SavedCapabilities(Generic[_T]):
    """What :func:`save_capabilities` did."""

    #: The page's answer.
    result: dict
    #: The reload of the Bot's running workers, or ``None`` when none was started.
    reload: asyncio.Task[dict[str, str]] | None
    #: What *read_back* read, or ``None`` when it was not given or could not read.
    seen: _T | None = None


async def _record_done(audit: dict[str, str]) -> None:
    """Record a change that has been made. Its loss must not make the answer a failure.

    A log whose start failed retries it, with file reads, on the first write, so that
    write goes through a thread.
    """
    from kiro_crew.sel import sel, sel_is_warm

    def _write() -> None:
        sel().log_api_access(
            caller=audit["caller"],
            operation=audit["operation"],
            outcome="success",
            source=audit["source"],
            resources=audit["resources"],
        )

    try:
        if sel_is_warm():
            _write()
        else:
            await asyncio.to_thread(_write)
    except (OSError, RuntimeError) as exc:
        logger.warning("%s was not recorded: %s", audit["operation"], type(exc).__name__)


async def save_capabilities(
    request: web.Request,
    service: CapabilityService,
    name: str,
    body: object,
    *,
    audit: dict[str, str],
    before: Callable[[], None] | None = None,
    read_back: Callable[[], _T] | None = None,
) -> SavedCapabilities[_T]:
    """The page's save of *body* for *name*, with everything that follows it.

    The file is written (with the overlay refresh for a gateway-routed server), the
    folder watchers are told, a Bot's running workers are reloaded onto the new file
    (an idle one now, a busy one when its turn ends) and the save is audited with
    *audit* (``caller``, ``operation``, ``source``, ``resources``). Any other writer of
    a member's capabilities calls this, so a save means the same thing from everywhere.

    *before* is run on the event loop once the save holds the config lock, right before
    it writes. *read_back* is run in the save's own hold of the config lock, so no other save here
    is between the two. A failed one is ``None``: the save has happened either way.
    """
    seen: list[_T] = []

    def _save() -> tuple[dict, dict]:
        saved = _put_routed(service, name, body)
        if read_back is not None:
            try:
                seen.append(read_back())
            except Exception as exc:  # noqa: BLE001 - the write is done; its text may quote it
                logger.warning("A Bot save was not read back: %s", type(exc).__name__)
        return saved

    result = await save_and_refresh_overlays(_save, before=before)
    await agent_folders.announce_written(request.app["state"])
    reload = None
    if result.get("mode") == "mate":
        # A crewmate that owns its file: its running workers mount
        # what it approves, so they are reloaded onto the new file
        # (``crewmate_worker_reload``; a busy one at its turn end).
        from kiro_crew.dashboard.crewmate_worker_reload import schedule_reload_workers

        reload = schedule_reload_workers(request.app["state"], name)
    await _record_done(audit)
    return SavedCapabilities(result, reload, seen[0] if seen else None)


async def api_member_capabilities(request: web.Request) -> web.Response:
    operation = "member_capabilities." + request.method.lower()
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    service = capability_service(request)
    name = agent_route_name(request)
    if name is None:
        return invalid_agent_name_response()
    try:
        if request.method == "GET":
            # Not ``drained_to_thread``: a GET mutates nothing, so a read still
            # blocked at the deadline is left to its thread instead of holding
            # the request open until the mount answers.
            result = await bounded_read(service.get, name, what="Capabilities")
        else:
            try:
                body = await request.json()
            except ValueError:
                raise CapabilityError("invalid_json", 400) from None
            if request.method == "POST":
                result = await drained_to_thread(service.preview, name, body)
                if result.get("mode") == "mate":
                    # What pressing Save restarts beyond this Bot, before the press.
                    result["restarts"] = await drained_to_thread(
                        lambda: broker_restart_rows(proposed_routed(name, body))
                    )
            else:
                saved: SavedCapabilities[None] = await save_capabilities(
                    request,
                    service,
                    name,
                    body,
                    audit={
                        "caller": "owner",
                        "operation": operation,
                        "source": "dashboard",
                        "resources": "member_capabilities",
                    },
                )
                result = saved.result
        # A preview is proposed state, not a runtime adoption receipt. Disk
        # validation failures must also survive a still-live older provider.
        manager = getattr(request.app.get("state"), "sessions", None)
        if (
            request.method != "POST"
            and manager is not None
            and result["mode"] == "inherited"
            and result["runtime"]["status"] != "failed"
        ):
            result["runtime"] = manager.capability_runtime_view(
                name, result["runtime"]["saved_revision"]
            )
        return web.json_response(result)
    except CapabilityError as exc:
        if exc.file:
            # A basename only, never a directory: the member's own agent file,
            # or the project file that shadows it. The pane points at the file
            # a refusal is about. Literal bodies keep `code` visible
            # to the error-code contract scan.
            return web.json_response(
                {"error": exc.code, "code": exc.code, "file": exc.file},
                status=exc.status,
            )
        if exc.ref:
            # The owner's own draft reference, never file bytes: the pane names
            # the entry instead of re-deriving the shape rule client-side.
            return web.json_response(
                {"error": exc.code, "code": exc.code, "ref": exc.ref}, status=exc.status
            )
        detail = getattr(exc, "detail", "")
        if detail:
            # The file's field the refusal is about (``mcpServers.x.autoApprove``),
            # a key name and never a value, and where a Bot's file is, so the
            # pane says what to fix and where.
            if where := await shown_bot_file(name):
                return web.json_response(
                    {"error": exc.code, "code": exc.code, "detail": detail, "file": where},
                    status=exc.status,
                )
            return web.json_response(
                {"error": exc.code, "code": exc.code, "detail": detail}, status=exc.status
            )
        return web.json_response({"error": exc.code, "code": exc.code}, status=exc.status)
    except TimeoutError:
        # Before OSError, which TimeoutError is: the pane says why for this one.
        return web.json_response(
            {
                "error": "capabilities_unavailable",
                "code": "capabilities_unavailable",
                "reason": TIMED_OUT,
            },
            status=503,
        )
    except (OSError, ValueError) as exc:
        # Source/sidecar/parser errors may quote secret-bearing bytes or paths,
        # so the log names the error's type only.
        logger.warning("Capabilities %s for Bot %r failed: %s", operation, name, type(exc).__name__)
        return web.json_response(
            {"error": "capabilities_unavailable", "code": "capabilities_unavailable"}, status=503
        )


async def api_member_capabilities_detach(request: web.Request) -> web.Response:
    """Stop following the Parent; the member keeps its saved values as its own."""
    operation = "member_capabilities.detach"
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    service = capability_service(request)
    name = agent_route_name(request)
    if name is None:
        return invalid_agent_name_response()
    try:
        try:
            body = await request.json()
        except ValueError:
            raise CapabilityError("invalid_json", 400) from None
        from kiro_crew.dashboard.handlers.agents import _get_config_lock

        async with _get_config_lock():
            result = await drained_to_thread(service.detach, name, body)
        request.app["state"].push_refresh("agents")
        await _record_done(
            {
                "caller": "owner",
                "operation": operation,
                "source": "dashboard",
                "resources": "member_capabilities",
            }
        )
        return web.json_response(result)
    except CapabilityError as exc:
        return web.json_response({"error": exc.code, "code": exc.code}, status=exc.status)
    except (OSError, ValueError):
        return web.json_response(
            {"error": "capabilities_unavailable", "code": "capabilities_unavailable"}, status=503
        )


async def inherited_template_action(
    request: web.Request, member: str, action: str, publish_name: str = ""
) -> web.Response | None:
    """Adapt owner-authorized legacy buttons without discarding inheritance intent."""
    from kiro_crew import agent_state
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    target = request.match_info["name"]
    try:
        inherited = await drained_to_thread(agent_state.get_capabilities, target)
        publication = (
            await drained_to_thread(agent_state.get_publish_info, publish_name)
            if action == "publish"
            else None
        )
        if inherited is None and publication is None:
            return None
        service = capability_service(request)
        async with _get_config_lock():
            if action == "reset":
                await drained_to_thread(service.reset, member, target)
                prepared = await drained_to_thread(KiroCrewConfig.load)
                result = {"ok": True, "template": prepared.agents[member].kiro_agent}
            else:
                result = await drained_to_thread(service.publish, member, target, publish_name)
        await agent_folders.announce_written(request.app["state"])
        return web.json_response(result)
    except CapabilityError as exc:
        return web.json_response({"error": exc.code, "code": exc.code}, status=exc.status)
    except (OSError, ValueError):
        return web.json_response(
            {"error": "capabilities_unavailable", "code": "capabilities_unavailable"}, status=503
        )
