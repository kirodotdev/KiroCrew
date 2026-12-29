"""Remote-dispatch headroom: ``GET /api/chat/headroom`` and the ``crew_busy`` gate.

The peer half of placement in ``docs/request-for-change/rfc-conductor-remote-dispatch.md``
§2b (wave 3). A conductor on another machine reads this crew's headroom before it
places a work item here, and ``POST /api/chat/slots`` with a ``work_item`` asks
:func:`create_admission` first: a short resource refuses the create as
``crew_busy`` before anything is minted. A create without ``work_item`` is never
gated; it only gains the ``headroom`` field on its reply.

Everything here is behind the ``work_ledger.remote_dispatch`` preview switch,
read on every request. Off (the default), the route answers 404 and the create
handler sees ``(None, None)``: no gate, no new reply field.

Apart from the names below, the snapshot carries numbers and status words
only. Every field is rebuilt from a typed reading here, never copied from a
probe's text, so no path, user name or credential can reach it. ``tags`` are the operator's own
``work_ledger.remote_dispatch_tags`` words, and ``logins`` (on the GET route
only) maps a tool to one word from the git proxy's readiness probe:
``valid``, ``expired`` (which also covers a ``gh`` that is not installed or
timed out, as ``login_status`` reports it), or ``unknown`` while a first check
runs; anything else is absent (RFC §4). A ``crew_list`` read adds the names of
the user's own skills and MCP servers, and on request each server's state word
(:func:`setup_names`): names only, never a server's command, URL or settings,
and a name the redactors would change is dropped.
"""

from __future__ import annotations

import asyncio
import logging
import math
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.remote_dispatch import (
    LOGIN_EXPIRED,
    LOGIN_UNKNOWN,
    LOGIN_VALID,
    MCP_CONNECTED,
    MCP_FAILED,
    MCP_UNKNOWN,
)
from kiro_crew.work_vocab import coerce_dispatch_tags

logger = logging.getLogger(__name__)

#: The ``short`` words a ``crew_busy`` refusal names.
SHORT_MEMORY = "memory"
SHORT_CPU = "cpu"
SHORT_DISK = "disk"

#: ``load_per_cpu`` at or above which the CPU is short. Nothing on main turns CPU
#: into a posture, so the gate needs its own threshold (RFC §2b).
CPU_LOAD_THRESHOLD = 1.0

_GB = 1024**3


@dataclass(frozen=True)
class RemoteDispatchSettings:
    """The ``work_ledger.remote_dispatch*`` keys as one read."""

    enabled: bool
    memory_gb: float
    disk_gb: float
    #: Minutes a bound crew may stay unreachable before the hub retires its binding.
    retire_minutes: float = 30.0
    #: ``work_ledger.remote_dispatch_tags``, already held to the tag shape.
    tags: tuple[str, ...] = ()


_DISABLED = RemoteDispatchSettings(enabled=False, memory_gb=0.0, disk_gb=0.0)


def remote_dispatch_settings() -> RemoteDispatchSettings:
    """The preview switch and the two estimates. Blocking: call off the loop.

    A config that cannot load reads as OFF, so a broken config leaves every
    create exactly as it is without the preview.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        section = KiroCrewConfig.load().work_ledger
    except Exception:
        logger.warning("remote dispatch: config unreadable; preview treated as off", exc_info=True)
        return _DISABLED
    if section.remote_dispatch is not True:
        return _DISABLED
    return RemoteDispatchSettings(
        enabled=True,
        memory_gb=float(section.remote_dispatch_memory_gb),
        disk_gb=float(section.remote_dispatch_disk_gb),
        retire_minutes=float(section.remote_dispatch_retire_minutes),
        tags=_shareable_tags(section.remote_dispatch_tags),
    )


def _shareable_tags(raw: object) -> tuple[str, ...]:
    """The configured tags that may leave this machine.

    Held to the tag shape first, then a tag the exfiltration-URL and credential
    redactors would change (a lower-case secret such as a GitLab PAT) is
    dropped, so a secret pasted into the list never reaches another crew. Words
    the redactors cannot know (a user name, a short host name) stay the
    operator's choice, as the setting's help says.
    """
    from kiro_crew.security import redact

    tags = coerce_dispatch_tags(list(raw) if isinstance(raw, (list, tuple)) else raw)
    return tuple(t for t in tags if redact(t) == t)


def _reading(value: object) -> float | None:
    """*value* as a non-negative finite number, else None. Not rounded: the gate
    compares this, so a reading just under an estimate stays under it."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:  # an integer past float range, from a peer's payload
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _shown(value: float | None) -> float | None:
    """A reading as the snapshot shows it, rounded to 2 places."""
    return None if value is None else round(value, 2)


def _disk_free_gb() -> float | None:
    """Free GB on the filesystem holding the scratch root, unrounded, or None.

    The scratch root is created lazily, so a crew that has not allocated scratch
    yet measures the nearest existing ancestor: the same filesystem a worker's
    clone would land on.
    """
    try:
        from kiro_crew.agent_scratch import scratch_root

        path: Path = scratch_root()
        while not path.exists() and path.parent != path:
            path = path.parent
        return _reading(shutil.disk_usage(path).free / _GB)
    except Exception:
        logger.debug("remote dispatch: scratch disk unreadable", exc_info=True)
        return None


def _running_agents() -> int | None:
    """Running agents at the busiest admission point, or None outside the gateway.

    The controller's ``saturating`` figure: each admission point (subagents, the
    runner lane) is bounded by the execution cap on its own, so the cap is full
    when one point fills it, not when the two together reach it.

    None while the controller is disabled: it stops sampling then, so its last
    sample is stale and must not refuse dispatch for as long as it stays off.
    """
    from kiro_crew.resource_status import adaptive_state

    state = adaptive_state() or {}
    if state.get("enabled") is not True:
        return None
    sample = state.get("last_sample") or {}
    running = sample.get("saturating") if isinstance(sample, dict) else None
    if not isinstance(running, int) or isinstance(running, bool) or running < 0:
        return None
    return running


def _open_workers() -> int | None:
    """Peer slots bound to a ``hub:`` mailbox item and not closed, or None.

    None when the work-ledger store cannot be read: the gate then reserves
    nothing, as an unknown reading never refuses.
    """
    from kiro_crew.remote_dispatch_mailbox import open_mailbox_workers

    try:
        return open_mailbox_workers()
    except Exception:
        logger.warning("remote dispatch: open hub workers unreadable", exc_info=True)
        return None


#: Serialises the final admission: the count, the gate and the binding write
#: read as one step, so two concurrent creates cannot both take the last room.
_admission_lock = threading.Lock()


def bind_if_room(
    settings: RemoteDispatchSettings, request: Any, worker_slot_key: str
) -> tuple[dict[str, Any], str]:
    """Measure, and store *request*'s mailbox item bound to the worker when nothing
    is short, as one step. BLOCKING. ``(headroom, short)``; ``short`` is "" when
    the item was stored.

    The early gate in :func:`create_admission` runs before the slot is minted and
    sees no create still in flight. This one runs at the bind, under one lock:
    a create that bound first is in the binding count by the time the next one
    measures, and a create that never binds reserves nothing. Raises what
    ``open_mailbox`` raises.
    """
    from kiro_crew.remote_dispatch_mailbox import open_mailbox

    with _admission_lock:
        headroom, short = measure(settings)
        if not short:
            open_mailbox(request, worker_slot_key)
        return headroom, short


def busy_detail(short: str, headroom: object) -> str:
    """What a ``crew_busy`` refusal measured, for its message and the peer's log.

    The gate refuses ``memory`` or ``disk`` when the free reading minus one estimate
    per open hub worker leaves no room for one more, so a host with ample memory is
    refused as soon as enough workers are open; "short on memory" alone sends the
    operator to look at the wrong thing. Reads only the snapshot's typed readings
    (``mem_free_gb``, ``disk_free_gb``, ``load_per_cpu``, ``open_workers``), so a
    peer's payload puts nothing but numbers into the hub's message; a field that is
    missing or not a reading is left out, and with none readable the detail is "".
    """
    if not isinstance(headroom, dict):
        return ""
    parts: list[str] = []
    if short == SHORT_MEMORY:
        mem = _reading(headroom.get("mem_free_gb"))
        if mem is not None:
            parts.append(f"{mem:.1f} GB available")
    elif short == SHORT_DISK:
        disk = _reading(headroom.get("disk_free_gb"))
        if disk is not None:
            parts.append(f"{disk:.1f} GB free")
    elif short == SHORT_CPU:
        # A load under the threshold did not cause the refusal (the execution cap
        # did, and the snapshot does not carry it), so naming it would mislead.
        load = _reading(headroom.get("load_per_cpu"))
        if load is not None and load >= CPU_LOAD_THRESHOLD:
            parts.append(f"load {load:.2f} per cpu")
    raw = headroom.get("open_workers")
    counted = _reading(raw) if isinstance(raw, int) else None
    if counted is not None:
        open_workers = int(counted)
        line = f"{open_workers} open hub {'worker' if open_workers == 1 else 'workers'}"
        if open_workers and short in (SHORT_MEMORY, SHORT_DISK):
            line += " each holding one estimate" if open_workers > 1 else " holding one estimate"
        parts.append(line)
    return ", ".join(parts)


def crew_busy_response(short: str, headroom: dict[str, Any]) -> web.Response:
    """The typed ``crew_busy`` refusal naming the short resource.

    Logged here too: the refusal otherwise leaves only an audit event, and the
    operator reading the peer's gateway log for "why was my crew refused" finds
    nothing. The snapshot holds numbers and status words only, so the line can
    carry it.
    """
    detail = busy_detail(short, headroom)
    logger.info(
        "remote dispatch: work-item create refused crew_busy, short on %s%s",
        short,
        f" ({detail})" if detail else "",
    )
    return web.json_response(
        {"error": "crew_busy", "code": "crew_busy", "short": short, "headroom": headroom},
        status=503,
    )


def measure(settings: RemoteDispatchSettings) -> tuple[dict[str, Any], str]:
    """Take the headroom snapshot and name the first short resource ("" for none).

    Blocking: call off the loop. Never raises. A reading that cannot be taken is
    ``None`` in the snapshot and is never the reason for a refusal, as
    ``resource_status.admission_check`` fails open on an unknown posture.
    """
    from kiro_crew import resource_status

    try:
        status = resource_status.probe()
        mem_free, cpu_count = _reading(status.available_gb), status.cpu_count
        load, posture = status.load_per_cpu, status.posture
    except Exception:
        logger.warning("remote dispatch: resource probe failed", exc_info=True)
        mem_free, cpu_count, load, posture = None, None, None, resource_status.POSTURE_UNKNOWN
    if posture not in (
        resource_status.POSTURE_AMPLE,
        resource_status.POSTURE_TIGHT,
        resource_status.POSTURE_CRITICAL,
    ):
        posture = resource_status.POSTURE_UNKNOWN
    load_per_cpu = _reading(load)
    disk_free = _disk_free_gb()
    open_workers = _open_workers()
    headroom: dict[str, Any] = {
        "mem_free_gb": _shown(mem_free),
        "cpu_count": cpu_count if isinstance(cpu_count, int) and cpu_count > 0 else None,
        "load_per_cpu": _shown(load_per_cpu),
        "posture": posture,
        "disk_free_gb": _shown(disk_free),
        "open_workers": open_workers,
        "tags": list(settings.tags),
        "measured_at": round(time.time(), 3),
    }
    return headroom, _short_resource(settings, posture, load_per_cpu, disk_free, open_workers or 0)


def _short_resource(
    settings: RemoteDispatchSettings,
    posture: str,
    load_per_cpu: float | None,
    disk_free: float | None,
    open_workers: int = 0,
) -> str:
    """The first short resource, or "".

    Each open hub worker reserves one estimate of memory and disk, so a worker
    admitted but not yet using either still counts: free memory or disk minus
    ``open_workers`` estimates must hold one more estimate. A running worker is
    counted in the free reading and again here, the same deliberate overcount
    the hub's reservations make (RFC §2b).
    """
    from kiro_crew import resource_status
    from kiro_crew.subagent import check_memory_available

    wanted = open_workers + 1
    try:
        memory_ok, _ = check_memory_available(settings.memory_gb * wanted)
    except Exception:
        logger.warning("remote dispatch: memory check failed", exc_info=True)
        memory_ok = True
    if not memory_ok or posture == resource_status.POSTURE_CRITICAL:
        return SHORT_MEMORY
    if load_per_cpu is not None and load_per_cpu >= CPU_LOAD_THRESHOLD:
        return SHORT_CPU
    try:
        cap = resource_status.adaptive_exec_cap()
        running = _running_agents()
    except Exception:
        logger.warning("remote dispatch: execution cap unreadable", exc_info=True)
        cap, running = 0, None
    if cap > 0 and running is not None and running >= cap:
        return SHORT_CPU
    if disk_free is not None and disk_free < settings.disk_gb * wanted:
        return SHORT_DISK
    return ""


#: Seconds one host's login reading stays fresh. ``gh auth status`` asks GitHub,
#: so it is not run on every headroom read. A sign-in or sign-out can therefore
#: show up to this late.
LOGINS_TTL_S = 120.0

#: Most seconds a headroom read waits on stale readings; past it each check still
#: running is shown as ``unknown``, so a slow status command never stalls the
#: hub's 5 s placement probe or hides another tool's finished reading.
LOGINS_WAIT_S = 3.0

#: ``git_gateway.login_status`` word -> the headroom word; anything else is absent.
_LOGIN_WORDS = {"signed_in": LOGIN_VALID, "not_signed_in": LOGIN_EXPIRED}

#: Per host: (monotonic stamp, ``login_status`` word), and the check in flight.
_login_cache: dict[str, tuple[float, str]] = {}
_login_tasks: "dict[str, asyncio.Task[None]]" = {}


async def _refresh_login(host: str) -> None:
    """Run ``login_status`` for *host* and store its word. Never raises."""
    from kiro_crew.remote_session import git_gateway

    try:
        state = await git_gateway.login_status(host)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("remote dispatch: %s login check failed", host, exc_info=True)
        state = "unchecked"
    _login_cache[host] = (time.monotonic(), state)


async def peer_logins() -> dict[str, str]:
    """This crew's login words, one per tool ``git_gateway`` checks. Never raises.

    The words come from ``git_gateway.login_status``, the same probe the git
    proxy's readiness runs, keyed by its tool (``readiness_tool``): ``valid``,
    ``expired``, or ``unknown`` while a first check is still running; a tool
    whose check cannot tell is absent. The lending gate
    (``git_gateway.lending_refusal``) is read on every call and never cached,
    so a switch to the strict sandbox reports no login at once. Each host's
    reading is reused for :data:`LOGINS_TTL_S`; stale ones are refreshed, each
    on its own, and waited on for at most :data:`LOGINS_WAIT_S`.
    """
    from kiro_crew.remote_session import git_gateway

    try:
        if await git_gateway.lending_refusal():
            return {}
        tools = {h: t for h in git_gateway.HOSTS if (t := git_gateway.readiness_tool(h))}
        loop = asyncio.get_running_loop()
        now = time.monotonic()
        pending = []
        for host in tools:
            cached = _login_cache.get(host)
            if cached is not None and now - cached[0] < LOGINS_TTL_S:
                continue
            task = _login_tasks.get(host)
            if task is None or task.done() or task.get_loop() is not loop:
                task = _login_tasks[host] = asyncio.ensure_future(_refresh_login(host))
            pending.append(task)
        if pending:
            # ``wait`` never cancels: a check past the deadline finishes for the next read.
            await asyncio.wait(pending, timeout=LOGINS_WAIT_S)
    except Exception:  # noqa: BLE001 - a login reading must not fail the headroom read
        logger.debug("remote dispatch: login readings unavailable", exc_info=True)
        return {}
    out: dict[str, str] = {}
    for host, tool in tools.items():
        cached = _login_cache.get(host)
        word = LOGIN_UNKNOWN if cached is None else _LOGIN_WORDS.get(cached[1])
        if word:
            out[tool] = word
    return out


#: Most seconds a read asking for MCP states waits on the check it starts; past
#: it each server reads as its last check left it.
MCP_WAIT_S = 3.0

#: ``McpServerInfo.status`` -> the headroom word; any other status is ``unknown``.
_MCP_WORDS = {"ok": MCP_CONNECTED, "error": MCP_FAILED, "needs_auth": MCP_FAILED}


def _shareable_names(names: Any) -> list[str]:
    """*names* sorted, once each, less any the redactors (``redact``) would change."""
    from kiro_crew.security import redact

    return sorted({n for n in names if isinstance(n, str) and n and redact(n) == n})


def _user_skills(state: Any) -> list[str] | None:
    """Keys of the skills this crew's user added, or ``None`` when they cannot be told.

    The set ``skill_search`` serves with no project, less what
    ``SkillsLoader._is_user_authored`` calls shipped (a built-in, an app's or an
    edition's skill). ``None`` while the catalog is still building, where a
    partial list would read a skill the crew has as missing. Blocking.
    """
    from kiro_crew.dashboard.handlers._shared import _get_skills

    try:
        skills = _get_skills(state)
        rows = skills.scoped_skills()
        if skills.catalog_status() == "building":
            return None
        return _shareable_names(r["key"] for r in rows if skills._is_user_authored(r))
    except Exception:
        logger.warning("remote dispatch: skill catalog unreadable", exc_info=True)
        return None


def _user_mcp(*, mcp: bool = False) -> dict[str, Any]:
    """``mcp_servers``, and with *mcp* their ``mcp`` words; ``{}`` when unreadable.

    The switched-on servers that are neither Kiro Crew's own
    (``crew_owned_mcp_servers``, a granted opt-in one included) nor an app's, and
    each one's word from its last probe, as the MCP Servers page reads it. Blocking.
    """
    from kiro_crew.agent import crew_owned_mcp_servers
    from kiro_crew.dashboard.handlers import mcp as mcp_handlers
    from kiro_crew.mcp_discovery import list_servers

    try:
        shipped = crew_owned_mcp_servers() | set(mcp_handlers._app_owned_mcp_servers())
        servers = [s for s in list_servers() if not s.disabled and s.name not in shipped]
    except Exception:
        logger.warning("remote dispatch: MCP servers unreadable", exc_info=True)
        return {}
    out: dict[str, Any] = {"mcp_servers": _shareable_names(s.name for s in servers)}
    if mcp:
        shown = set(out["mcp_servers"])
        out["mcp"] = {
            s.name: _MCP_WORDS.get(s.status, MCP_UNKNOWN) for s in servers if s.name in shown
        }
    return out


def _names(skills: list[str] | None, servers: dict[str, Any]) -> dict[str, Any]:
    return {**({"skills": skills} if skills is not None else {}), **servers}


def setup_names(state: Any, *, mcp: bool = False) -> dict[str, Any]:
    """``skills`` and ``mcp_servers``: the user's own, by name; with *mcp*, ``mcp`` too.

    A list that cannot be read is absent, never empty. Blocking.
    """
    return _names(_user_skills(state), _user_mcp(mcp=mcp))


async def peer_setup(state: Any, *, mcp: bool = False) -> dict[str, Any]:
    """:func:`setup_names` off the loop. Never raises.

    With *mcp*, a probe older than the MCP Servers page's own freshness
    (``_MCP_PROBE_CACHE_SECS``) starts that page's check first
    (``_bg_mcp_probe``, single-flight), waited on for at most :data:`MCP_WAIT_S`.
    The skills are read during that wait, so the whole read stays near the
    wait, inside the hub's probe bound.
    """
    from kiro_crew.dashboard.handlers import mcp as mcp_handlers

    try:
        skills = asyncio.ensure_future(asyncio.to_thread(_user_skills, state))
        if mcp and time.time() - mcp_handlers._mcp_probe_ts > mcp_handlers._MCP_PROBE_CACHE_SECS:
            try:
                # The probe is shielded, so the timeout ends this wait, not the check.
                await asyncio.wait_for(mcp_handlers._bg_mcp_probe(state), MCP_WAIT_S)
            except asyncio.TimeoutError:
                pass
        servers = await asyncio.to_thread(_user_mcp, mcp=mcp)
        return _names(await skills, servers)
    except Exception:  # noqa: BLE001 - a name reading must not fail the headroom read
        logger.warning("remote dispatch: skill and MCP names unavailable", exc_info=True)
        return {}


#: ``GET api/chat/headroom`` queries: a hub sends :data:`WITH_LOGINS_QUERY` for
#: an item whose ``requires.logins`` is set and :data:`NO_LOGINS_QUERY` for any
#: other read. Only ``NO_LOGINS_QUERY`` skips the login checks, so a hub that
#: predates the query still gets ``logins``, and a peer that predates it ignores it.
WITH_LOGINS_QUERY = {"logins": "1"}
NO_LOGINS_QUERY = {"logins": "0"}

#: Added by a ``crew_list`` read only, so placement never reads the names:
#: :data:`SETUP_QUERY` for :func:`setup_names`, :data:`MCP_QUERY` beside it for
#: the MCP states.
SETUP_QUERY = {"setup": "1"}
MCP_QUERY = {"mcp": "1"}


async def snapshot(
    settings: RemoteDispatchSettings,
    *,
    logins: bool = False,
    setup_state: Any = None,
    mcp: bool = False,
) -> tuple[dict[str, Any], str]:
    """:func:`measure` off the loop, with ``logins`` added when asked. Never raises.

    For ``GET api/chat/headroom`` only, the read placement ranks from: a create
    reply carries :func:`measure`'s snapshot alone, so no create waits on a
    login check, and a headroom read with :data:`NO_LOGINS_QUERY` waits on none.
    *setup_state*, the dashboard state, adds :func:`peer_setup`'s names, read
    alongside the logins so the two waits overlap.
    """
    headroom, short = await asyncio.to_thread(measure, settings)
    found, names = await asyncio.gather(
        peer_logins() if logins else asyncio.sleep(0),
        peer_setup(setup_state, mcp=mcp) if setup_state is not None else asyncio.sleep(0),
    )
    if logins:
        headroom["logins"] = found
    if names:
        headroom.update(names)
    return headroom, short


async def create_admission(
    request: web.Request, body: dict[str, Any]
) -> tuple[web.Response | None, dict[str, Any] | None]:
    """The create handler's one hook: ``(refusal, headroom)``.

    ``(None, None)`` when the preview is off or the caller is not the owner, so
    the create runs and answers as without it: the snapshot is the owner's, as
    on ``GET /api/chat/headroom``, and only the owner dispatches (RFC §4).
    Otherwise the snapshot to put on the reply, and a ``crew_busy`` refusal when
    the body carries a ``work_item`` and a resource is short.
    """
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    if not is_owner_dashboard_request(request):
        return None, None
    settings = await asyncio.to_thread(remote_dispatch_settings)
    if not settings.enabled:
        return None, None
    headroom, short = await asyncio.to_thread(measure, settings)
    if body.get("work_item") is not None and short:
        return crew_busy_response(short, headroom), headroom
    return None, headroom


async def api_chat_headroom(request: web.Request) -> web.Response:
    """GET /api/chat/headroom — this crew's headroom snapshot, owner only.

    Preview off: 404, the answer for a route that does not exist.
    """
    settings = await asyncio.to_thread(remote_dispatch_settings)
    if not settings.enabled:
        raise web.HTTPNotFound()
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "chat.headroom.read")
    if denied is not None:
        return denied
    wants_logins = request.query.get("logins") != NO_LOGINS_QUERY["logins"]
    wants_setup = request.query.get("setup") == SETUP_QUERY["setup"]
    headroom, _ = await snapshot(
        settings,
        logins=wants_logins,
        setup_state=request.app["state"] if wants_setup else None,
        mcp=request.query.get("mcp") == MCP_QUERY["mcp"],
    )
    return web.json_response(headroom)
