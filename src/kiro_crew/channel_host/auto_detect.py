"""What the auto events shim decides on: does the harness, and does the server, speak MCP Events.

Three pure answers and one cache, so each is tested alone:

* :func:`harness_mcp_events`: whether a Bot's harness subscribes to MCP events
  itself. The signal is the running engine's own ``initialize`` answer: KAS lists
  :data:`EVENTS_EXTENSION_METHOD` in ``agentCapabilities._meta.kiro.extensionMethods``
  when it serves MCP events (kiro-cli's relay forwards the list). Only when the
  answer carries no such list does a KAS engine's version count, from
  :data:`~kiro_crew.acp.kas_engine_features.MCP_EVENTS_MIN_ENGINE_VERSION` on. The
  version is the one the session runs (the bundle's or the relay extract's), never
  the version Crew pins for its bundle. KAS 0.66.168, the engine kiro-cli 3.11.0
  bundles, answers no; so do the kiro-cli Rust harness and every other backend.
* :func:`probe_server_events`: whether one kit server advertises
  ``io.modelcontextprotocol/events`` (in ``server/discover``, else in a 2025
  ``initialize``) and which event names its ``events/list`` offers. Cached per
  server entry, so a server is started once to find out.
* :func:`wants_shim`: the decision table.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from kiro_crew.channel_host.mcp_stdio import EVENTS_EXTENSION, McpStdioClient

logger = logging.getLogger(__name__)

#: How long a failed probe is believed before the server is started again.
PROBE_FAILURE_TTL_SECS = 300.0
#: How long a probe that answered is trusted: a server upgraded in place under the
#: same entry is asked again after this.
PROBE_SUCCESS_TTL_SECS = 600.0
#: The most event names kept from one server's ``events/list``, and the longest
#: name kept: the list is the server's own output.
EVENT_NAMES_MAX = 64
EVENT_NAME_MAX_CHARS = 128
#: How a failed probe's ``why`` starts.
PROBE_FAILED = "probe failed"


#: The ACP extension method a harness lists when it serves MCP events itself.
EVENTS_EXTENSION_METHOD = "_kiro/events/unsubscribe"


@dataclass(frozen=True)
class HarnessEvents:
    native: bool
    why: str


def harness_mcp_events(
    backend: str, engine_version: str | None, initialize_result: object = None
) -> HarnessEvents:
    """Whether a harness on *backend* (an ``ACP_BACKEND_*`` value) subscribes to MCP
    events itself.

    *initialize_result* is the running harness's ``initialize`` answer: a listed
    :data:`EVENTS_EXTENSION_METHOD` says yes, a method list without it says no,
    whatever the version. With no list, *engine_version* (the running KAS engine's,
    the bundle's or kiro-cli's relay extract's) decides for KAS; other backends
    answer no.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_engine import engine_speaks_mcp_events, mcp_events_floor
    from kiro_crew.kas_workflows.wire import extension_methods

    init = initialize_result if isinstance(initialize_result, dict) else {}
    # The one parser of the list, shared with Kiro Agent's workflow verbs.
    methods = extension_methods(init.get("agentCapabilities"))
    if methods is not None:
        if EVENTS_EXTENSION_METHOD in methods:
            return HarnessEvents(True, f"harness lists {EVENTS_EXTENSION_METHOD}")
        return HarnessEvents(False, f"harness lists no {EVENTS_EXTENSION_METHOD}")
    floor = mcp_events_floor()
    if backend == ACP_BACKEND_KAS:  # harness-ok: only KAS has MCP events
        if engine_speaks_mcp_events(engine_version):
            return HarnessEvents(True, f"KAS engine {engine_version} >= {floor}")
        if engine_version:
            return HarnessEvents(False, f"KAS engine {engine_version} < {floor}")
        return HarnessEvents(False, "KAS engine version unknown")
    return HarnessEvents(False, f"harness {backend or 'kiro-cli'} has no MCP events")


def session_harness_events(state: Any, session_key: str) -> HarnessEvents | None:
    """:func:`harness_mcp_events` for the harness *session_key* runs now, or ``None``
    while it runs none (no provider yet: asked again on the next pass).

    Blocking: the relay engine's version is read from its extract on disk.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.kas_engine import _field

    provider = state.sessions.get_provider(session_key)
    if provider is None:
        return _cold_session_harness(session_key)
    backend = capabilities_of(provider).backend
    version = _field(provider, "kas_bundle_engine_version") or _field(
        provider, "kas_relay_engine_version"
    )
    if backend == ACP_BACKEND_KAS and not version:  # harness-ok: KAS engine version
        from kiro_crew.agent_sdk.kas_engine import relay_engine_version

        version = relay_engine_version()
    init = getattr(provider, "initialize_result", None)
    if not isinstance(init, dict) or not init:
        init = getattr(getattr(provider, "client", None), "initialize_result", None)
    return harness_mcp_events(backend, version, init)


def _cold_session_harness(session_key: str) -> HarnessEvents | None:
    """The harness a session with no provider yet would start on, judged by version.

    After a gateway restart a Bot's harness starts only with its first turn, so its
    wakes must not wait for one. The backend is what provider allocation would pick
    (``members.select_provider_backend`` with the session's own pick, the member
    backend, the configured default and the crewmate pin). A KAS engine's version is
    that of the route the spawn takes (``kas_spawn_takes_bundle``): the installed
    bundle's on Crew's own bundle route, the relay extract's otherwise; a bundle not
    installed yet waits (``None``). No ``initialize`` answer exists yet, so the
    version decides. ``None`` when the configuration cannot be read (asked again on
    the next pass).
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.crewmate_harness import crewmate_backend_pin
        from kiro_crew.members import select_provider_backend, session_backend_pick

        cfg = KiroCrewConfig.load()
        # The one backend-selection gate provider allocation uses, with its inputs:
        # the session's own pick outranks a crewmate's pin (as ``slot_effort`` reads it).
        pick = session_backend_pick(session_key)
        backend = select_provider_backend(
            session_key,
            cfg.agent.member_acp_backend,
            cfg.agent.acp_backend,
            backend_override=pick,
            crew_backend=crewmate_backend_pin(cfg, session_key) if pick is None else None,
            required_pick=None,
        )
    except Exception:  # noqa: BLE001 - an unreadable pin waits for the next pass
        return None
    version = ""
    if backend == ACP_BACKEND_KAS:  # harness-ok: KAS engine version
        from kiro_crew.agent_sdk.kas_bundle import kas_spawn_takes_bundle
        from kiro_crew.agent_sdk.kas_engine import bundle_engine_version, relay_engine_version

        # The route the next KAS spawn takes, ``agent.kas_bundle`` or the automatic
        # switch: Crew's own bundle is judged by its installed engine, the relay by
        # kiro-cli's extract.
        from kiro_crew.crewmate_harness import route_pin

        # With the Bot's own KAS pin, as provider allocation judges the route.
        if kas_spawn_takes_bundle(cfg.agent, route_pin(cfg, session_key, pick)):
            version = bundle_engine_version()
            if not version:
                # Not installed yet: its engine is known only once it starts.
                return None
        else:
            version = relay_engine_version()
    got = harness_mcp_events(backend, version)
    return HarnessEvents(got.native, f"{got.why} (no harness running yet)")


@dataclass(frozen=True)
class ServerEvents:
    events: bool
    names: tuple[str, ...]
    why: str
    at: float = 0.0
    #: Pollable names the bound left out (``EVENT_NAMES_MAX``, ``EVENT_NAME_MAX_CHARS``).
    dropped: int = 0

    @property
    def failed(self) -> bool:
        """The probe could not get an answer: no word on whether it has events."""
        return self.why.startswith(PROBE_FAILED)


def entry_key(entry: dict[str, Any]) -> str:
    """The cache key of one kit server entry: its whole launch, values included."""
    raw = json.dumps(entry, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def advertises_events(capabilities: object) -> bool:
    """SEP-3415: ``capabilities.extensions[<events>]`` is a JSON object."""
    ext = capabilities.get("extensions") if isinstance(capabilities, dict) else None
    return isinstance(ext, dict) and isinstance(ext.get(EVENTS_EXTENSION), dict)


#: Process-wide on purpose: one gateway, one answer per server entry.
_CACHE: dict[str, ServerEvents] = {}


def reset_cache() -> None:
    _CACHE.clear()


#: The most probe answers kept: one per launch entry and directory the shims use,
#: with room to spare; past it the oldest go first.
PROBE_CACHE_MAX = 256


def _remember(key: str, found: ServerEvents) -> None:
    """Keep *found* for *key*, dropping expired answers and, past
    :data:`PROBE_CACHE_MAX`, the oldest, so retired launches do not pile up."""
    now = time.monotonic()
    for old in [
        k
        for k, v in _CACHE.items()
        if v.at and now - v.at >= (PROBE_FAILURE_TTL_SECS if v.failed else PROBE_SUCCESS_TTL_SECS)
    ]:
        del _CACHE[old]
    _CACHE.pop(key, None)
    _CACHE[key] = found
    while len(_CACHE) > PROBE_CACHE_MAX:
        del _CACHE[next(iter(_CACHE))]


async def probe_server_events(
    name: str,
    entry: dict[str, Any],
    *,
    cwd: str | None = None,
    client: type[McpStdioClient] = McpStdioClient,
    keep: frozenset[str] = frozenset(),
) -> ServerEvents:
    """Whether kit server *name* (*entry*, run in *cwd*) offers MCP events, cached per
    entry and directory."""
    key = entry_key({"entry": entry, "cwd": cwd})
    held = _CACHE.get(key)
    if held is not None:
        ttl = (
            PROBE_FAILURE_TTL_SECS
            if held.why.startswith("probe failed")
            else PROBE_SUCCESS_TTL_SECS
        )
        if not held.at or time.monotonic() - held.at < ttl:
            return held
    if not isinstance(entry.get("command"), str):
        # shortcut: a url entry is not probed; reuse McpHttpClient for it when one needs it.
        found = ServerEvents(False, (), "not a stdio server")
    else:
        try:
            async with client(entry, cwd=cwd) as conn:
                if not advertises_events(conn.capabilities):
                    found = ServerEvents(False, (), "no events extension", at=time.monotonic())
                else:
                    listed = await conn.request("events/list", {})
                    # shortcut: the shim reads by ``events/poll`` only, so an event a
                    # server delivers by push alone is left out; add ``events/stream``
                    # when such a server is subscribed.
                    # The server's own list, so bounded: at most EVENT_NAMES_MAX names
                    # of at most EVENT_NAME_MAX_CHARS each are kept, the subscribed
                    # ones (*keep*) first, and what the bound leaves out is counted.
                    pollable = [
                        e["name"]
                        for e in listed.get("events") or []
                        if isinstance(e, dict)
                        and isinstance(e.get("name"), str)
                        and e["name"]
                        and _pollable(e.get("delivery"))
                    ]
                    fit = [n for n in pollable if len(n) <= EVENT_NAME_MAX_CHARS]
                    ordered = [n for n in fit if n in keep] + [n for n in fit if n not in keep]
                    names = tuple(dict.fromkeys(ordered))[:EVENT_NAMES_MAX]
                    era = "server/discover" if conn.modern else "initialize"
                    found = ServerEvents(
                        True,
                        names,
                        f"events in {era}",
                        at=time.monotonic(),
                        dropped=len(set(pollable)) - len(names),
                    )
        except Exception as exc:  # noqa: BLE001 - one bad entry must not stop the pass
            # Recorded as a failed probe, so the entry is retried after the TTL, not
            # on every pass, and the other servers' shims still start and stop.
            found = ServerEvents(
                False, (), f"{PROBE_FAILED} ({type(exc).__name__})", at=time.monotonic()
            )
    _remember(key, found)
    logger.info(
        "auto events: server %r: %s%s",
        name,
        found.why,
        (
            f", events {list(found.names[:5])}"
            + (f" and {len(found.names) - 5} more" if len(found.names) > 5 else "")
            if found.names
            else ""
        ),
    )
    return found


def _pollable(delivery: object) -> bool:
    """Whether an ``events/list`` entry's ``delivery`` lets it be polled: no list (the
    default) or one that names ``poll``."""
    return not isinstance(delivery, list) or "poll" in delivery


def wants_shim(preview: bool, harness: HarnessEvents, server: ServerEvents) -> bool:
    """The decision table: a shim runs only with the preview on, a harness without
    MCP events, and a server that has them."""
    return preview and not harness.native and server.events
