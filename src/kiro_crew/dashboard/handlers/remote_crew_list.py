"""``crew_list``: the hub's read-only roster of connected crews (remote dispatch, audit D1).

``GET /api/session-control/crews`` answers one row per registered crew so a
conductor can see where it may dispatch before it calls ``session_create(crew=)``
or leaves the pick to placement. The route takes the ``crew=`` verbs' gates in their
order (switch, ``agent.session_control``, :func:`authorize_remote_dispatch`) and
makes only the peer reads two existing callers already make, per connected crew:

* placement's own probe, under its own bound: the version read
  (:func:`remote_dispatch_routes.check_version`, whose ``major.minor`` match is
  shown as ``version_match`` and never excludes the crew), then the headroom
  read placement ranks on (``GET api/chat/headroom``);
* the capability read the crew window's header uses
  (:func:`handlers_instances_peer.read_peer_capabilities`), for the version text,
  the agent and model names and the crew's default model settings, run alongside
  so a slow model catalog costs only the names.

A row carries ids, names, a state word, numbers, the peer's agent and model
names, each already clamped and redacted by those helpers, and the crew's
``tags`` and ``logins`` as placement's ``requires`` reads them: tags held to the
tag shape, logins as a known tool name mapped to one state word. It also names
the crew's own skills and MCP servers, which the same headroom read asks for
(``setup=1``, which placement never sends): names only, as the fenced peer
call's redaction leaves them, each one the clamp would change dropped. A peer
name or version text that is not printable on one line (``str.isprintable``) is
dropped too, so none can start a line of its own in the ``crew_list`` text. No
host, port, path, profile or token from the registry row is read into it.

Logins are opt-in (``?logins=1``): the peer then waits up to its own
``LOGINS_WAIT_S`` on its login checks, inside placement's probe bound, so a plain
roster read never waits on one. MCP states are opt-in the same way (``?mcp=1``,
the peer's ``MCP_WAIT_S``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import web

import kiro_crew
from kiro_crew.apps.version import versions_compatible
from kiro_crew.dashboard.handlers import remote_dispatch_routes as routes
from kiro_crew.dashboard.handlers.session_control import _counted, _require_internal

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: The audit verb: ``session_control_crew_list``.
VERB = "list"

#: Most crews one answer lists. A registry is the owner's own file; this bounds
#: the fan-out of peer reads one call can start.
MAX_CREWS = 32

#: Seconds the roster read may take: past the carrier's own models timeout
#: (``DEFAULT_MODELS_CAPABILITY_PROXY_TIMEOUT_SECS``, 20 s) and inside the MCP
#: body's 30 s wait (``mcp_crew_list.GET_TIMEOUT_S``).
ROSTER_TIMEOUT_S = 22.0

#: Largest ``open_workers`` shown; a peer reply past it reads as unknown.
_MAX_WORKERS = 10_000

#: Headroom fields shown, as placement and the peer gate read them.
_NUMBER_FIELDS = ("mem_free_gb", "disk_free_gb", "load_per_cpu", "measured_at")


def _headroom(payload: object) -> dict[str, Any] | None:
    """The peer snapshot re-typed to known fields, or ``None`` when it is not one."""
    from kiro_crew import resource_status
    from kiro_crew.dashboard.handlers.remote_placement import _number

    if not isinstance(payload, dict):
        return None
    out: dict[str, Any] = {key: _number(payload.get(key)) for key in _NUMBER_FIELDS}
    cpus = payload.get("cpu_count")
    out["cpu_count"] = cpus if isinstance(cpus, int) and not isinstance(cpus, bool) else None
    posture = payload.get("posture")
    known = (
        resource_status.POSTURE_AMPLE,
        resource_status.POSTURE_TIGHT,
        resource_status.POSTURE_CRITICAL,
    )
    out["posture"] = posture if posture in known else resource_status.POSTURE_UNKNOWN
    return out


def _tags(payload: object) -> list[str]:
    """The peer's tags held to the tag shape; any other entry is dropped."""
    from kiro_crew.work_vocab import coerce_dispatch_tags

    return list(coerce_dispatch_tags(payload.get("tags") if isinstance(payload, dict) else None))


def _logins(payload: object) -> dict[str, str] | None:
    """The peer's login states: a tool this hub knows -> ``valid``/``expired``/``unknown``.

    ``None`` when the peer sent no ``logins`` object. Any other key or word is
    dropped, so no account, host or token text a peer puts there is shown.
    """
    from kiro_crew.remote_dispatch import LOGIN_EXPIRED, LOGIN_UNKNOWN, LOGIN_VALID
    from kiro_crew.remote_session import git_gateway

    raw = payload.get("logins") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return None
    tools = {t for h in git_gateway.HOSTS if (t := git_gateway.readiness_tool(h))}
    words = (LOGIN_VALID, LOGIN_EXPIRED, LOGIN_UNKNOWN)
    return {tool: raw[tool] for tool in sorted(tools) if tool in raw and raw[tool] in words}


def _peer_names(payload: object, key: str) -> tuple[list[str] | None, int]:
    """``(names, omitted)``: the peer's *key* names, or ``None`` when its reply
    carries no such list, and how many entries past the cap were not read.

    The fenced peer call has already redacted the reply; a name ``_cap_str``
    would still change (a control character, or past 128 characters) or that
    is not printable (a line break, a tab) is dropped, not shown altered, and at
    most ``_CAP_MAX_ROWS`` entries are read; the rest are counted in *omitted*.
    """
    from kiro_crew.dashboard.handlers_instances_peer import _CAP_MAX_ROWS, _cap_str

    raw = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return None, 0
    out: list[str] = []
    for name in raw[:_CAP_MAX_ROWS]:
        if (
            isinstance(name, str)
            and name
            and name.isprintable()
            and _cap_str(name, 128) == name
            and name not in out
        ):
            out.append(name)
    return out, max(0, len(raw) - _CAP_MAX_ROWS)


def _mcp_states(payload: object, servers: list[str]) -> dict[str, str] | None:
    """Each of *servers* -> ``connected``, ``failed`` or ``unknown``.

    ``None`` when the peer sent no ``mcp`` object; a server it gave no known word
    reads ``unknown``. Keyed by the names :func:`_peer_names` already kept, so no
    other text a peer puts there is shown.
    """
    from kiro_crew.remote_dispatch import MCP_CONNECTED, MCP_FAILED, MCP_UNKNOWN

    raw = payload.get("mcp") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return None
    words = (MCP_CONNECTED, MCP_FAILED)
    return {name: raw[name] if raw.get(name) in words else MCP_UNKNOWN for name in servers}


def _open_workers(payload: object) -> int | None:
    """The peer's own count of open ``hub:`` workers (its ``crew_busy`` gate's figure)."""
    value = payload.get("open_workers") if isinstance(payload, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_WORKERS:
        return None
    return value


def _one_line(text: str) -> str:
    """*text*, or "" when it is not printable on one line of the ``crew_list`` text."""
    return text if text.isprintable() else ""


def _names(rows: object, key: str) -> list[str]:
    if not isinstance(rows, list):
        return []
    return [
        r[key]
        for r in rows
        if isinstance(r, dict) and isinstance(r.get(key), str) and r[key] and r[key].isprintable()
    ]


async def _row(
    mgr: Any, row: Any, bound: dict[str, int], logins: bool = False, mcp: bool = False
) -> dict[str, Any]:
    from kiro_crew.dashboard.handlers.remote_ingest import _crew_state

    instance_id = str(getattr(row, "id", "") or "")
    out: dict[str, Any] = {
        "id": instance_id,
        "name": str(getattr(row, "name", "") or instance_id),
        "crew_state": _crew_state(mgr, instance_id),
        "version": "",
        "version_match": None,
        "headroom": None,
        "open_workers": None,
        "tags": [],
        # ``None`` unless asked for and answered.
        "logins": None,
        # ``None`` until the crew answers with them.
        "skills": None,
        "mcp_servers": None,
        # Names past the cap, counted, not listed.
        "skills_omitted": 0,
        "mcp_servers_omitted": 0,
        # ``None`` unless asked for and answered.
        "mcp": None,
        # Open bindings this hub holds on the crew: placement's reservations.
        "bound_here": int(bound.get(instance_id, 0)),
        "agents": [],
        "default_agent": "",
        "models": [],
        # The model a session with no agent and no model starts on there, and the
        # crew's ``agent.fallback_model``; ``None`` until the crew answers with them.
        "default_model": None,
        "fallback_model": None,
        "unavailable": [],
    }
    if out["crew_state"] != "connected":
        return out
    await asyncio.gather(
        _placement_probe(mgr, instance_id, out, logins, mcp), _roster(mgr, instance_id, out)
    )
    return out


async def _placement_probe(
    mgr: Any, instance_id: str, out: dict[str, Any], logins: bool = False, mcp: bool = False
) -> None:
    """Placement's own probe (version read, then headroom), under its own bound.

    The headroom read also asks for the crew's skill and MCP server names.
    """
    from kiro_crew.dashboard.handlers.remote_placement import PROBE_TIMEOUT_S
    from kiro_crew.dashboard.remote_dispatch_headroom import (
        MCP_QUERY,
        NO_LOGINS_QUERY,
        SETUP_QUERY,
        WITH_LOGINS_QUERY,
    )

    query = {
        **(WITH_LOGINS_QUERY if logins else NO_LOGINS_QUERY),
        **SETUP_QUERY,
        **(MCP_QUERY if mcp else {}),
    }

    async def _probe() -> None:
        peer = await routes.check_version(mgr, instance_id)
        # Information only: a skewed crew is still listed, read and dispatchable.
        out["version_match"] = versions_compatible(kiro_crew.__version__, peer)
        status, payload = await routes.peer_call(
            mgr, instance_id, "GET", "api/chat/headroom", params=dict(query)
        )
        if 200 <= status < 300:
            out["headroom"] = _headroom(payload)
            out["open_workers"] = _open_workers(payload)
            out["tags"] = _tags(payload)
            if logins:
                out["logins"] = _logins(payload)
                if out["logins"] is None:
                    out["unavailable"].append("logins")
            for key in ("skills", "mcp_servers"):
                out[key], out[f"{key}_omitted"] = _peer_names(payload, key)
                if out[key] is None:
                    out["unavailable"].append(key)
            if mcp:
                out["mcp"] = _mcp_states(payload, out["mcp_servers"] or [])
                if out["mcp"] is None:
                    out["unavailable"].append("mcp")
        else:
            out["unavailable"].append("headroom")

    try:
        await asyncio.wait_for(_probe(), PROBE_TIMEOUT_S)
    except routes.CrewCallError as exc:
        logger.info("crew_list: probe on %s refused (%s)", instance_id, exc.code)
        out["unavailable"].append("headroom")
    except asyncio.TimeoutError:
        logger.info("crew_list: probe on %s timed out", instance_id)
        out["unavailable"].append("headroom")
    except Exception:  # noqa: BLE001 - one crew's fault must not fail the list
        logger.warning("crew_list: probe on %s failed", instance_id, exc_info=True)
        out["unavailable"].append("headroom")


async def _roster(mgr: Any, instance_id: str, out: dict[str, Any]) -> None:
    """The crew window header's capability read, for the version and the names.

    Not under placement's bound: a cold model catalog may take the carrier's own
    models timeout, and must not cost the version read or the headroom above.
    """
    from kiro_crew.dashboard.handlers_instances_peer import read_peer_capabilities

    try:
        caps = await asyncio.wait_for(read_peer_capabilities(mgr, instance_id), ROSTER_TIMEOUT_S)
    except asyncio.TimeoutError:
        logger.info("crew_list: roster read on %s timed out", instance_id)
        out["unavailable"].extend(["agents", "models"])
        return
    except Exception:  # noqa: BLE001 - one crew's fault must not fail the list
        logger.warning("crew_list: roster read on %s failed", instance_id, exc_info=True)
        out["unavailable"].extend(["agents", "models"])
        return
    out["version"] = _one_line(caps.get("version") or "")
    out["agents"] = _names(caps.get("agents"), "name")
    out["default_agent"] = _one_line(caps.get("default_agent") or "")
    out["models"] = _names(caps.get("models"), "model_name")
    for key in ("default_model", "fallback_model"):
        value = caps.get(key)
        out[key] = value if isinstance(value, str) and value.isprintable() else None
    missing = caps.get("unavailable")
    if isinstance(missing, dict):
        read = ("agents", "models", "default_model", "fallback_model")
        out["unavailable"].extend(k for k in read if k in missing)


async def list_crews(
    state: "DashboardState", logins: bool = False, mcp: bool = False
) -> tuple[list[dict[str, Any]], int]:
    """``(rows, omitted)``: one row per registered crew up to :data:`MAX_CREWS`,
    probed at once, and how many more are registered. *logins* asks each crew for
    its login states, *mcp* for its MCP server states. Raises :class:`CrewCallError`."""
    from kiro_crew.dashboard.handlers.remote_ingest import open_remote_bindings

    mgr = routes._manager(state)
    try:
        rows = await asyncio.to_thread(routes._instances, state)
    except Exception:
        logger.debug("crew registry unreadable", exc_info=True)
        rows = []
    try:
        bound = await asyncio.to_thread(open_remote_bindings)
    except Exception:
        logger.info("crew_list: open remote bindings unreadable", exc_info=True)
        bound = {}
    rows = sorted(rows, key=lambda r: str(getattr(r, "id", "") or ""))
    shown = rows[:MAX_CREWS]
    listed = list(await asyncio.gather(*(_row(mgr, r, bound, logins, mcp) for r in shown)))
    return listed, len(rows) - len(shown)


@_counted("other")
async def api_session_control_crews(request: web.Request) -> web.Response:
    """GET /api/session-control/crews[?logins=1&mcp=1] — the crew roster, conductor only."""
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers._shared import _read_session_key

    refused = await _require_internal(request)
    if refused is not None:
        return refused
    declared = _read_session_key(request)
    disabled = await routes.refuse_if_disabled(declared, VERB)
    if disabled is not None:
        return disabled
    if not await asyncio.to_thread(sc.session_control_enabled):
        routes._audit(declared, VERB, "denied", error="session_control_disabled")
        return web.json_response(
            {
                "error": "session control is disabled (agent.session_control)",
                "code": "session_control_disabled",
            },
            status=403,
        )
    try:
        await routes.authorize_remote_dispatch(request, VERB)
        logins = request.query.get("logins") == "1"
        mcp = request.query.get("mcp") == "1"
        crews, omitted = await list_crews(request.app["state"], logins, mcp)
    except routes.CrewCallError as exc:
        routes._audit(declared, VERB, "denied" if exc.status < 500 else "failure", error=exc.code)
        return routes._response(exc)
    routes._audit(declared, VERB, "success")
    return web.json_response({"crews": crews, "omitted": omitted})
