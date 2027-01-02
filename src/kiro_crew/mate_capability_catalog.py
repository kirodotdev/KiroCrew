"""What a crewmate's worker has, and what it could be given -- read for the conductor.

A crewmate's conductor dispatches and its worker does the work
(:mod:`kiro_crew.mate_worker`). When a piece of work needs a tool or a skill the
worker lacks, the conductor reads this catalog (``kirocrew-mate``
``find_capabilities``) and asks the user for the addition on a card
(``request_capabilities``). The catalog answers in a fixed order:

1. what the worker already has, as :func:`kiro_crew.mate_worker.resolve_worker_spec`
   projects it for this crewmate (the worker base plus the crewmate file's
   additions, governed and restricted exactly as a worker session gets it);
2. the MCP servers and skills this gateway has loaded that the worker lacks;
3. (in the HTTP handler) MCP registry search results, through the same search
   the dashboard's MCP page runs.

It also turns the conductor's named additions into the capability operations a
``crewmate.capabilities`` card applies to the crewmate's own file
(:func:`addition_operations`). Output is data only: server transports are never
returned, because their ``env`` and headers can carry credentials.

Pure functions over specs plus blocking reads; nothing here holds state.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on

# The worker spec this catalog reads; one name here, so a test can stand in for it.
from kiro_crew.mate_worker import member_worker_spec as worker_spec  # noqa: F401
from kiro_crew.mate_worker import server_selectors
from kiro_crew.mcp_provenance import ASK_TOOLS_KEY, CHOSEN_TOOLS_KEY, MOUNT_ONLY_KEY
from kiro_crew.validation import MAX_TRIGGER_SKILL_KEY_LEN

logger = logging.getLogger(__name__)

#: Server-entry keys a crewmate file's capability edit does not take on a
#: transport (``mate_capabilities._apply_operations`` refuses ``autoApprove``;
#: the rest are per-scope switches the gateway's own copy carries, and the MCP
#: page's records that a change card added the server, ``MOUNT_ONLY_KEY``, and which
#: tools ask, ``ASK_TOOLS_KEY`` or ``CHOSEN_TOOLS_KEY``).
_TRANSPORT_DROP = frozenset(
    {"autoApprove", "disabled", "disabledTools"} | {MOUNT_ONLY_KEY, ASK_TOOLS_KEY, CHOSEN_TOOLS_KEY}
)

#: Where an addition comes from.
SOURCE_GATEWAY = "gateway"
SOURCE_REGISTRY = "registry"


class AdditionError(ValueError):
    """An addition the conductor named that cannot become a card."""

    def __init__(self, code: str, message: str, *, fix: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        #: Where the person fixes it, when the refusal names a place (``fix_link``).
        self.fix = fix


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _servers(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, dict)}


def _mounted(spec: dict[str, Any]) -> dict[str, Any]:
    """The ``mcpServers`` entries *spec*'s ``tools`` selects, so the worker can call them.

    Declaring a server is not mounting it: a server ``server_selectors`` finds no
    selector for gives the worker no tool, so it is not one the worker has.
    """
    servers = _servers(spec.get("mcpServers"))
    return {name: entry for name, entry in servers.items() if server_selectors(spec, [name])}


def worker_has(spec: dict[str, Any], catalog: dict[str, str]) -> dict[str, Any]:
    """What *spec* gives the worker: servers, what runs without asking, skills."""
    allowed = _strings(spec.get("allowedTools"))
    excluded = _strings(spec.get("excludedTools"))
    servers = []
    for name, entry in sorted(_mounted(spec).items()):
        whole = any(ref in (f"@{name}", f"@{name}/", f"@{name}/*") for ref in allowed)
        tools = sorted(
            {ref.split("/", 1)[1] for ref in allowed if ref.startswith(f"@{name}/")}
            | set(_strings(entry.get("autoApprove")))
        )
        row: dict[str, Any] = {"name": name, "runs_without_asking": "all" if whole else tools}
        off = sorted(ref.split("/", 1)[1] for ref in excluded if ref.startswith(f"@{name}/"))
        if off:
            row["switched_off"] = off
        servers.append(row)
    return {
        "servers": servers,
        "skills": sorted(_worker_skills(spec, catalog)),
        "builtin_tools_left_out": sorted(t for t in excluded if not t.startswith("@")),
    }


def _worker_skills(spec: dict[str, Any], catalog: dict[str, str]) -> set[str]:
    uris = set(_strings(spec.get("resources"))) | set(_strings(spec.get("skills")))
    return {skill for skill, uri in catalog.items() if uri in uris or skill in uris}


def _row_is_on(row: Any) -> bool:
    """Whether a ``list_servers`` row is switched on.

    ``disabled`` is the switch the gateway list reads from config; a row's
    ``status`` is its last probe, which an operator's switch-off does not write.
    """
    return not getattr(row, "disabled", False) and getattr(row, "status", "") != "disabled"


def gateway_lacks(spec: dict[str, Any], catalog: dict[str, str]) -> dict[str, Any]:
    """The servers and skills this gateway has loaded that *spec* lacks. Blocking."""
    # Only what the worker can call: a server it declares but does not mount is
    # one it lacks, so a card can still switch it on.
    have = set(_mounted(spec))
    servers = []
    try:
        from kiro_crew.mcp_discovery import list_servers

        rows = list_servers()
    except Exception:  # noqa: BLE001 - an unreadable config lists no server
        logger.warning("MCP config unreadable; the catalog lists no gateway server", exc_info=True)
        rows = []
    for row in rows:
        name = getattr(row, "name", "")
        if not isinstance(name, str) or not name or name in have:
            continue
        entry: dict[str, Any] = {
            "name": name,
            "switched_on": _row_is_on(row),
        }
        tools = [t for t in getattr(row, "tools", None) or [] if isinstance(t, str)]
        if tools:
            entry["tools"] = sorted(tools)
        servers.append(entry)
    skills = sorted(set(catalog) - _worker_skills(spec, catalog))
    return {"servers": sorted(servers, key=lambda s: s["name"]), "skills": skills}


#: Bounds of the dispatch summary: names listed per line, characters per name.
_SUMMARY_NAMES = 12
_SUMMARY_NAME_CHARS = 48
_SUMMARY_NAME_STRIP = re.compile(r"[^A-Za-z0-9_.@/: -]+")
#: Names listed on the gateway-has line. It is an invitation to look further
#: (``find_capabilities`` lists them all), and it rides every hand-off result.
_SUMMARY_LACKS_NAMES = 8


def _summary_names(
    names: list[str], how: dict[str, str] | None = None, cap: int = _SUMMARY_NAMES
) -> str:
    shown = []
    for name in names[:cap]:
        clean = _SUMMARY_NAME_STRIP.sub("", name).strip()[:_SUMMARY_NAME_CHARS]
        if clean:
            shown.append(f"{clean} ({how[name]})" if how else clean)
    more = len(names) - cap
    text = ", ".join(shown) or "none"
    return f"{text} +{more} more" if more > 0 else text


#: The buckets of a session's MCP report (``McpSessionReport.payload``) that name a
#: server the session cannot use, and how.
_UNUSABLE = (
    ("failed", "failed to start"),
    ("awaiting_auth", "waiting for authorization"),
    ("no_tools", "started with no tools"),
)
#: How a ``failed`` server whose reason reads as a missing or rejected credential is named.
_SIGNED_OUT = "sign-in missing or expired"


def session_unusable(report: dict[str, Any] | None) -> dict[str, str]:
    """``{server: how}`` for each server a session's MCP *report* says it cannot use.

    A failed server is told apart by its reason, the reading behind the report's
    ``restart_to_load``, which leaves out a server the session still re-attempts.
    """
    from kiro_crew.agent_sdk.drivers.acp import is_recoverable_auth_failure

    report = report or {}
    failures = report.get("failures")
    reasons = failures if isinstance(failures, dict) else {}
    unusable: dict[str, str] = {}
    # The host's and the owner's own decisions first (``McpSessionReport.not_ready``),
    # so a state wins over any bucket that also names the server.
    states = report.get("states")
    for state, how in _STATE_HOW:
        for name in _strings(states.get(state) if isinstance(states, dict) else None):
            unusable.setdefault(name, how)
    for bucket, how in _UNUSABLE:
        for name in _strings(report.get(bucket)):
            signed_out = bucket == "failed" and is_recoverable_auth_failure(reasons.get(name))
            unusable.setdefault(name, _SIGNED_OUT if signed_out else how)
    withheld = report.get("withheld")
    for name, code in (withheld.items() if isinstance(withheld, dict) else ()):
        if isinstance(name, str) and code in _WITHHELD_HOW:
            unusable.setdefault(name, _WITHHELD_HOW[code])
    return unusable


#: How a server Kiro Crew withheld from the session is named, by the report's reason
#: code (``McpSessionReport.withheld``), and where the person fixes it
#: (:func:`fix_link`): ``"mcp"`` is the dashboard's MCP Servers page, ``"setting"``
#: the Settings row that opens the server's ``spec_gate``.
_REGISTRY_HOW = "kept out by your MCP registry"
_FEATURE_OFF_HOW = "its feature is off"
_NAME_REFUSED_HOW = "pi refuses its name (letters, digits, - and _ only)"
_TRANSPORT_REFUSED_HOW = (
    "pi rejects an sse url, and would expand a ${...} or a leading ! in its env or headers"
)
_WITHHELD_HOW = {
    "registry": _REGISTRY_HOW,
    "switched_off": "switched off in an MCP config",
    "insecure_url": "its url is not https",
    "stub_withdrawn": "removed by the worker's latest settings",
    "feature_off": _FEATURE_OFF_HOW,
    "policy": "your organization's policy does not allow it",
    "no_transport": "it has no command or url",
    "tool_limit": "one of its tools is switched off, and this harness cannot switch off one tool",
    "name_refused": _NAME_REFUSED_HOW,
    "transport_refused": _TRANSPORT_REFUSED_HOW,
    "settings_ungoverned": (
        "the worker's folder has a .claude/settings.local.json Kiro Crew does not govern; "
        "a new session in another folder gets it"
    ),
}
_SWITCHED_OFF_HOW = "switched off"
#: The ``states`` of a report that the host or the owner decided, and how each is named.
_STATE_HOW = (
    ("registry_dropped", _REGISTRY_HOW),
    ("disabled", _SWITCHED_OFF_HOW),
)
#: The enterprise MCP governance guide: where a registry's catalog is set up.
GOVERNANCE_GUIDE_URL = (
    "https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/enterprise-mcp-governance.md"
)
_FIX_AT = {
    _REGISTRY_HOW: "guide",
    "switched off in an MCP config": "mcp",
    "its url is not https": "mcp",
    "removed by the worker's latest settings": "mcp",
    _SWITCHED_OFF_HOW: "mcp",
    "it has no command or url": "mcp",
    "one of its tools is switched off, and this harness cannot switch off one tool": "mcp",
    _NAME_REFUSED_HOW: "mcp",
    _TRANSPORT_REFUSED_HOW: "mcp",
    _FEATURE_OFF_HOW: "setting",
}


def _gate_setting_route(server: str) -> str:
    """The Settings route of the row that opens managed *server*'s ``spec_gate``, or ``""``.

    The managed entry names the row by its settings-registry id (``spec_gate_setting``,
    the id ``find_setting`` returns), and the route is that registry row's own.
    """
    from kiro_crew import agent
    from kiro_crew.dashboard import change_cards

    setting = (agent._MANAGED_MCP_SERVERS.get(server) or {}).get("spec_gate_setting")
    for entry in change_cards.settings_registry():
        if entry["id"] == setting and isinstance(entry.get("route"), str):
            return entry["route"]
    return ""


def fix_link(how: str, server: str = "") -> str:
    """Where a person fixes *server*, named *how* (:func:`session_unusable`), or ``""``.

    The governance guide for a registry withhold; on the dashboard, the MCP Servers
    page for a switch or a url, and for a closed feature gate the Settings row that
    opens *server*'s gate (:func:`_gate_setting_route`). ``""`` when no dashboard
    origin is configured or *server* names no such row. Blocking (the origin is read
    from config).
    """
    at = _FIX_AT.get(how)
    if at == "guide":
        return GOVERNANCE_GUIDE_URL
    if at not in ("mcp", "setting"):
        return ""
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.urls import dashboard_origin

        path = "/mcp" if at == "mcp" else _gate_setting_route(server)
        # The one normaliser every outbound dashboard link uses: a bare
        # ``host:port`` gets its scheme, so the link opens.
        origin = dashboard_origin(str(KiroCrewConfig.load().dashboard.url or ""))
    except Exception:  # noqa: BLE001 - no origin is no link
        logger.debug("no dashboard origin for the fix link", exc_info=True)
        return ""
    return f"{origin}{path}" if origin and path else ""


#: The key :func:`worker_unusable` files a server under when the worker's spec decides
#: it (:func:`spec_unusable`), beside the live workers' session keys.
SPEC_KEY = "worker kit"


def spec_unusable(spec: dict[str, Any], member: str) -> dict[str, str]:
    """``{server: how}`` for each server a worker session of *member* on *spec* will not get.

    Decided from the spec before any session starts, by the start's own rule for the
    harness *member*'s workers run on (``mate_worker.crewmate_worker_backend``): KAS
    (``kas_spec_projection.spec_withheld``, and each entry the spec itself switches
    off, which KAS is never handed), or claude and codex, which are handed a
    session array (``session_mcp_withheld.spec_withheld``). So the hand-off line,
    ``find_capabilities`` and ``request_capabilities`` say it on a worker that has not
    run yet, between its turns and after it closed. Empty on any other harness. A live
    session's report adds what only a start learns (:func:`session_unusable`).
    Blocking (reads the config and the MCP config scopes).
    """
    from kiro_crew.agent_sdk.array_withheld import array_spec_withheld
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_withheld import spec_withheld
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, crewmate_worker_backend
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    try:
        backend = crewmate_worker_backend(KiroCrewConfig.load(), member)
        if backend == ACP_BACKEND_KAS:
            held = spec_withheld(MATE_WORKER_AGENT, spec)
        else:
            held = array_spec_withheld(MATE_WORKER_AGENT, spec, backend)
    except Exception:  # noqa: BLE001 - an unreadable config leaves the live reports to say it
        logger.warning("could not read what the worker spec withholds", exc_info=True)
        return {}
    unusable = {name: _WITHHELD_HOW[code] for name, code in held if code in _WITHHELD_HOW}
    if backend == ACP_BACKEND_KAS:
        # KAS is never handed an entry the spec itself switches off
        # (``kas_agents_mcp_servers._project_mcp_servers``), and the projection's record
        # leaves that switch to the live report's ``states.disabled``. Before a session
        # reports, name it as that report will; claude and codex name it in ``held``.
        # shortcut: an mcp.json server of the same name that KAS still starts itself
        # (a Crew or mandatory name; a Bot's worker spec never opts in to the rest)
        # runs anyway; read the start's settings files here if that case is seen.
        for name, entry in _servers(spec.get("mcpServers")).items():
            if mcp_entry_is_muted(entry):
                unusable[name] = _SWITCHED_OFF_HOW
    return unusable


def worker_unusable(
    spec: dict[str, Any], reports: dict[str, Any], member: str = ""
) -> dict[str, dict[str, str]]:
    """``{server: {key: how}}`` for *spec*'s servers a worker cannot use.

    The spec's own answer for *member* first, under :data:`SPEC_KEY` (:func:`spec_unusable`;
    none without a *member*), then
    each live worker session's, under its key: *reports* maps each live worker's key
    to its MCP report payload (``crewmate_dispatch_capabilities.live_worker_reports``),
    read through :func:`session_unusable`. Only servers *spec* mounts
    (:func:`_mounted`), so a server neither records is never named.
    """
    mounted = _mounted(spec)
    out: dict[str, dict[str, str]] = {}
    for name, how in (spec_unusable(spec, member) if member else {}).items():
        if name in mounted:
            out.setdefault(name, {})[SPEC_KEY] = how
    for key in sorted(reports):
        for name, how in session_unusable(reports[key]).items():
            if name in mounted:
                out.setdefault(name, {})[key] = how
    return out


def unusable_omitted(reports: dict[str, Any]) -> dict[str, int]:
    """``{worker session key: N}`` for each report that names fewer unusable servers
    than it knows of: its withhold record's cut (``withheld_omitted``) plus the
    report's own (``states_omitted``). Workers with nothing cut are left out."""
    out: dict[str, int] = {}
    for key in sorted(reports):
        report = reports[key] if isinstance(reports[key], dict) else {}
        n = sum(
            v
            for v in (report.get("withheld_omitted"), report.get("states_omitted"))
            if type(v) is int and v > 0
        )
        if n:
            out[key] = n
    return out


def joined_how(sessions: dict[str, str]) -> str:
    """Every distinct way *sessions* (worker key -> how) name one server, joined."""
    return "; ".join(dict.fromkeys(sessions[key] for key in sorted(sessions)))


def fix_links(sessions: dict[str, str], server: str = "") -> str:
    """Every distinct place (:func:`fix_link`) that fixes the ways *sessions* name
    *server*, one per line."""
    links = (fix_link(sessions[key], server) for key in sorted(sessions))
    return "\n".join(dict.fromkeys(link for link in links if link))


def already_has_not_loaded(name: str, how: str) -> str:
    """``request_capabilities``' refusal for a server the worker has that its session lacks."""
    from kiro_crew import crewmate_prompts

    return crewmate_prompts.fill(
        "capabilities.already_has_not_loaded", server=_summary_names([name]), how=how
    )


def unusable_line(spec: dict[str, Any], unusable: dict[str, str]) -> str:
    """The line naming the servers *spec* mounts that *unusable* lists, or ``""``.

    Only mounted servers (:func:`_mounted`) are the worker's own: one *spec*
    declares without selecting its tools is one the worker lacks, which the
    capability card adds, whatever its session reported. Names only, never the
    failure reason: a reason is the server's own startup output, which a
    model's prompt does not take (``McpSessionReport.problem_summary``).
    """
    mounted = _mounted(spec)
    names = [name for name in unusable if name in mounted]
    if not names:
        return ""
    from kiro_crew import crewmate_prompts

    return crewmate_prompts.fill(
        "dispatch.worker_unusable", servers=_summary_names(names, unusable)
    )


#: How :func:`session_unusable` names a server whose session waits for a person to
#: sign in. Only the ``awaiting_auth`` bucket: a ``failed`` server with a credential
#: reason (``_SIGNED_OUT``) may need a key or a profile, which a chat sign-in does
#: not start, so it keeps the plain unusable line.
_SIGN_IN_HOW = "waiting for authorization"


def sign_in_servers(spec: dict[str, Any], unusable: dict[str, str]) -> list[str]:
    """The servers *spec* mounts that *unusable* names as waiting for a sign-in, in its order.

    Only a name already in the summary's plain character set: the line asks the owner
    to send it verbatim, and a name the summary would cut or rewrite names no server
    (``session_handle_mcp_ask.text_names_mcp_server`` matches the whole name). The session
    report bounds each name's length (``mcp_session_report.NAME_CAP``).
    """
    mounted = _mounted(spec)
    names = [
        name
        for name, how in unusable.items()
        if how == _SIGN_IN_HOW
        and name in mounted
        and _SUMMARY_NAME_STRIP.sub("", name).strip() == name
    ]
    return names[:_SUMMARY_NAMES]


def sign_in_line(names: list[str], where: str) -> str:
    """The line telling a conductor that a person must sign in to *names* at *where*.

    *names* come from :func:`sign_in_servers`, so each is already plain and is given
    whole. *where* is built by the gateway (a dashboard link with no click token, or
    the worker session's key), never from session output.
    """
    from kiro_crew import crewmate_prompts

    return crewmate_prompts.fill(
        "worker_report.sign_in", servers=", ".join(names), first=names[0], where=where
    )


def dispatch_summary(
    spec: dict[str, Any],
    catalog: dict[str, str],
    report: dict[str, Any] | None = None,
    member: str = "",
) -> str:
    """Short lines for a conductor's hand-off result: what its worker can use and what it lacks.

    The same data as ``find_capabilities`` steps 1 and 2 (:func:`worker_has`,
    :func:`gateway_lacks`), reduced to server names: what the worker's MCP
    servers are, and which servers this gateway has loaded that the worker
    lacks and the user has not switched off. The registry stays on demand. Names are cut to a plain character set
    and a bounded count, so a server name cannot carry text into the result.
    A server of the worker's that its spec withholds from *member*'s workers
    (:func:`spec_unusable`; none without a *member*) or its
    session's MCP *report* says it cannot use is named on its own line (:func:`unusable_line`) instead of among them.
    Blocking (the gateway list reads the MCP config).
    """
    unusable = spec_unusable(spec, member) if member else {}
    for name, how in session_unusable(report).items():
        unusable.setdefault(name, how)
    has = [
        row["name"] for row in worker_has(spec, catalog)["servers"] if row["name"] not in unusable
    ]
    # A server the user switched off cannot be added (``additions_to_draft``
    # refuses it), so it is not offered.
    lacks = [
        row["name"]
        for row in gateway_lacks(spec, catalog)["servers"]
        if row.get("switched_on", True)
    ]
    from kiro_crew import crewmate_prompts

    lines = [
        crewmate_prompts.fill("dispatch.worker_has", names=_summary_names(has)),
        unusable_line(spec, unusable),
    ]
    if lacks:
        lines.append(
            crewmate_prompts.fill(
                "dispatch.gateway_has", names=_summary_names(lacks, cap=_SUMMARY_LACKS_NAMES)
            )
        )
    return " ".join(line for line in lines if line)


#: Most names one :func:`lookup` answer lists per list; the rest are counted.
LOOKUP_NAMES = 30
#: Longest ``query`` :func:`lookup` takes.
LOOKUP_QUERY_MAX = 100


def clean_name(name: str) -> str:
    """*name* in the summary's plain character set, cut to its length; may be ``""``."""
    return _SUMMARY_NAME_STRIP.sub("", name).strip()[:_SUMMARY_NAME_CHARS]


def is_plain_name(name: str) -> bool:
    """Whether *name* is already in the summary's plain character set, whole and
    non-empty, so it can be shown as it is."""
    return bool(name) and _SUMMARY_NAME_STRIP.sub("", name).strip() == name


def _lookup_names(key: str, names: list[str]) -> dict[str, Any]:
    """``{key: [names]}`` in the summary's plain character set, capped, with ``key_more``.

    With the Runtime Fabric on, only a name that may be shown as it is
    (``worker_mcp_selection.shown_names``) is listed; any other is counted with the
    rest, never shown cut (``worker_mcp_selection.lookup_names``)."""
    if runtime_fabric_on():
        from kiro_crew.worker_mcp_selection import lookup_names  # noqa: PLC0415 -- on only

        return lookup_names(key, names)
    clean = [clean_name(n) for n in names]
    shown = [n for n in clean if n]
    out: dict[str, Any] = {key: shown[:LOOKUP_NAMES]}
    if len(shown) > LOOKUP_NAMES:
        out[f"{key}_more"] = len(shown) - LOOKUP_NAMES
    return out


def _callable_tools(spec: dict[str, Any], name: str, tools: list[str]) -> list[str]:
    """The tools of server *name* that *spec* lets its worker call, of the known *tools*.

    ``@name`` (or ``*``) mounts every tool, ``@name/tool`` one; ``excludedTools``
    and the entry's own ``disabledTools`` take one back (the KAS projection turns
    the second into the first, ``mate_worker.disabled_tool_refs``).
    """
    from kiro_crew.mate_worker import disabled_tool_refs

    refs = _strings(spec.get("tools"))
    whole = "*" in refs or any(r in (f"@{name}", f"@{name}/", f"@{name}/*") for r in refs)
    picked = {r.split("/", 1)[1] for r in refs if r.startswith(f"@{name}/")}
    switched_off = [
        *_strings(spec.get("excludedTools")),
        *disabled_tool_refs(spec.get("mcpServers")),
    ]
    off = {r.split("/", 1)[1] for r in switched_off if r.startswith(f"@{name}/")}
    return [t for t in tools if (whole or t in picked) and t not in off]


def callable_servers(spec: dict[str, Any]) -> list[str]:
    """The raw, sorted names of the MCP servers *spec*'s worker can call, uncapped.

    A server entry switched off (``disabled``) starts no process, and one the spec
    excludes whole (``@server`` in ``excludedTools``, a deny rule) leaves the
    session, so neither is one the worker can call, though ``_mounted`` lists it.
    """
    from kiro_crew.agent_sdk import spec_withholds_server_whole
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    if spec.get("tools") == "*":
        # KAS takes a bare ``"*"`` for every tool (``kas_agents._project_tools``).
        spec = {**spec, "tools": ["*"]}
    mounted = {n: e for n, e in _mounted(spec).items() if not mcp_entry_is_muted(e)}
    return sorted(n for n in mounted if not spec_withholds_server_whole(spec, n))


def lookup(
    spec: dict[str, Any], query: str = "", servers: list[str] | None = None
) -> dict[str, Any]:
    """The compact answer to "can my worker reach X?", before a conductor dispatches.

    *servers* are the worker's servers when the caller already has them
    (``worker_capabilities`` passes ``worker_mcp_selection.offer``, the list its
    dispatch checks against); ``None`` reads every server *spec* lets it call.
    With no *query*: those names (``servers``), capped at :data:`LOOKUP_NAMES`. With one: ``worker_has`` (yes or no), the
    worker's servers whose name or one of whose tools contains it (``matches``,
    a tool hit as ``server/tool``), and the switched-on servers this gateway has
    that match while the worker lacks them (``gateway_only``). Names only, each
    shown as it is or counted in ``<key>_more`` (:func:`_lookup_names`), never a
    description, a transport or a tool list, so the answer stays a few hundred
    characters whatever the install holds. With the Runtime Fabric on, ``gateway_unread``
    says this gateway's MCP config could not be read whole, so ``gateway_only`` may miss a
    server. A worker tool counts only when the spec selects it
    (:func:`_callable_tools`). Blocking (the gateway list reads the MCP config).

    Advisory at the tool level: a tool name is compared literally, and the
    gateway-wide per-tool switch-offs are not read, so a tool a pattern or that
    switch-off removes can still match. The session's MCP report after the dispatch
    stays the authority on what the worker got.
    """
    # shortcut: a hand-written spec that leaves ``includeMcpJson`` on also mounts
    # the global mcp.json servers, which this reads as lacking; every spec Kiro Crew
    # writes turns it off. Read them in (as ``agent_capabilities`` does) if reported.
    if spec.get("tools") == "*":
        # KAS takes a bare ``"*"`` for every tool (``kas_agents._project_tools``).
        spec = {**spec, "tools": ["*"]}
    has = callable_servers(spec) if servers is None else sorted(servers)
    needle = query.strip().lower()
    if not needle:
        return _lookup_names("servers", has)
    from kiro_crew.mcp_discovery import _managed_tools_in_process, list_servers

    unread = False
    try:
        rows = list_servers()
    except Exception:  # noqa: BLE001 - an unreadable config lists no gateway server
        logger.warning("MCP config unreadable; the lookup reads no gateway server", exc_info=True)
        rows = []
        unread = True
    tools: dict[str, list[str]] = {}
    switched_on: list[str] = []
    for row in rows:
        name = getattr(row, "name", "")
        if not isinstance(name, str) or not name:
            continue
        tools[name] = [t for t in getattr(row, "tools", None) or [] if isinstance(t, str)]
        if _row_is_on(row):
            switched_on.append(name)

    def hit(name: str, own: bool) -> str:
        if needle in name.lower():
            return name
        # A Kiro Crew server is listed before any probe has filled its tools in;
        # its static tool set is read in-process, as discovery reads it.
        known = tools.get(name) or _managed_tools_in_process(name) or []
        if own:
            known = _callable_tools(spec, name, known)
        tool = next((t for t in sorted(known) if needle in t.lower()), "")
        return f"{name}/{tool}" if tool else ""

    matches = [h for h in (hit(n, True) for n in has) if h]
    mine = set(has)
    lacks = [h for h in (hit(n, False) for n in sorted(switched_on) if n not in mine) if h]
    out: dict[str, Any] = {"worker_has": bool(matches), **_lookup_names("matches", matches)}
    if lacks:
        out.update(_lookup_names("gateway_only", lacks))
    if runtime_fabric_on():
        from kiro_crew.worker_mcp_selection import mcp_config_unread  # noqa: PLC0415 -- on only

        if unread or mcp_config_unread():
            out["gateway_unread"] = True
    return out


def _listable_key(key: str) -> bool:
    """Whether skill *key* can be listed whole: a cut or stripped key names no skill.

    The length bound is the longest key ``session_create(skills=...)`` takes.
    """
    return 0 < len(key) <= MAX_TRIGGER_SKILL_KEY_LEN and not _SUMMARY_NAME_STRIP.search(key)


def lookup_skills(
    query: str, worker: Collection[str], installed: Collection[str]
) -> dict[str, Any]:
    """The skill half of :func:`lookup`: which skills matching *query* the worker reaches.

    *worker* are the skill keys in the worker's scope and *installed* every key this
    gateway's catalog holds, both as ``skill_search`` shows them. A key matches when
    it contains *query*, case-blind, as a server name does. ``skills`` are the
    worker's matches and ``gateway_only_skills`` the installed ones outside its
    scope, each capped at :data:`LOOKUP_NAMES` with a ``_more`` count. A key is
    listed whole or not at all: one outside the summary's character set is counted
    in ``skills_unlisted`` instead, so the answer never names a key that does not
    exist. ``{}`` for an empty query or no match. Keys only, never a description, a
    path or a body.
    """
    needle = query.strip().lower()
    if not needle:
        return {}
    has = sorted(k for k in worker if needle in k.lower())
    mine = set(worker)
    lacks = sorted(k for k in installed if k not in mine and needle in k.lower())
    out: dict[str, Any] = {}
    for field, keys in (("skills", has), ("gateway_only_skills", lacks)):
        shown = [k for k in keys if _listable_key(k)]
        if not shown:
            continue
        out[field] = shown[:LOOKUP_NAMES]
        if len(shown) > LOOKUP_NAMES:
            out[f"{field}_more"] = len(shown) - LOOKUP_NAMES
    unlisted = sum(1 for k in has if not _listable_key(k))
    if unlisted:
        out["skills_unlisted"] = unlisted
    return out


def transport_for_file(spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """*spec* (a gateway's server entry) as a crewmate file's capability edit takes it.

    Drops the per-scope switches a file's edit does not take (``autoApprove``,
    ``disabled``, ``disabledTools``): approvals travel as ``allowedTools``
    operations, and the user's per-tool switches reach the worker on their own
    (:func:`kiro_crew.mate_worker.globally_disabled_refs`). The mount-only stamp
    goes too: it is the MCP page's bookkeeping, not part of the launch.
    """
    if not isinstance(spec, dict):
        return None
    return {k: v for k, v in spec.items() if k not in _TRANSPORT_DROP}


def addition_operations(
    name: str,
    transport: dict[str, Any] | None,
    auto_approve: list[str],
) -> list[dict[str, Any]]:
    """The capability operations that add server *name* to a crewmate's file.

    The server's entry (``mcpServers``), its mount (``tools``) and one
    ``allowedTools`` grant per tool in *auto_approve*: exactly the tools the card
    lists as running without asking, before the governance ceiling. With no
    *transport* the entry is left as the file has it.
    """
    ops: list[dict[str, Any]] = []
    if transport is not None:
        ops.append({"section": "mcpServers", "id": name, "action": "set", "value": transport})
    ops.append({"section": "tools", "id": f"@{name}", "action": "set", "value": True})
    for tool in dict.fromkeys(auto_approve):
        ops.append(
            {"section": "allowedTools", "id": f"@{name}/{tool}", "action": "set", "value": True}
        )
    return ops


def skill_operation(skill: str) -> dict[str, Any]:
    """The capability operation that adds catalog skill *skill* to a crewmate's file."""
    return {"section": "skills", "id": skill, "action": "set", "value": True}


#: The most additions one request may name.
MAX_ADDITIONS = 8
_ORIGIN_ID_MAX = 200
ORIGIN_NAME_MAX = 60


def clean_origins(value: Any) -> dict[str, dict[str, str]]:
    """A ``crewmate.capabilities`` card's ``origins``, validated.

    ``{server: {"source": "gateway"}}`` or ``{server: {"source": "registry",
    "registry_id": id, "registry_name"?: the MCP source it was found in}}``. The gateway writes it (the handler resolving a
    conductor's additions); a card shows it only where the gateway can still
    vouch for it (:func:`origin_rows`). Raises ``ValueError`` on any other shape.
    """
    if not isinstance(value, dict) or len(value) > MAX_ADDITIONS:
        raise ValueError("'origins' maps each added server to where it comes from")
    out: dict[str, dict[str, str]] = {}
    for name, origin in value.items():
        if not isinstance(name, str) or not name or not isinstance(origin, dict):
            raise ValueError("'origins' maps each added server to where it comes from")
        source = origin.get("source")
        if source == SOURCE_GATEWAY and set(origin) == {"source"}:
            out[name] = {"source": SOURCE_GATEWAY}
            continue
        rid, found_in = origin.get("registry_id"), origin.get("registry_name", "")
        if (
            source == SOURCE_REGISTRY
            and set(origin) <= {"source", "registry_id", "registry_name"}
            and isinstance(rid, str)
            and 0 < len(rid) <= _ORIGIN_ID_MAX
            and isinstance(found_in, str)
            and len(found_in) <= ORIGIN_NAME_MAX
        ):
            out[name] = {"source": SOURCE_REGISTRY, "registry_id": rid}
            if found_in:
                out[name]["registry_name"] = found_in
            continue
        raise ValueError("an origin is {source: gateway} or {source: registry, registry_id}")
    return out


def _granted(impact: list[dict[str, Any]]) -> tuple[dict[str, list[str]], set[str]]:
    """``(tools per server, servers granted whole)`` the preview's *impact* adds.

    A ``@server/tool`` grant names one tool; a bare ``@server`` grant is every
    tool that server has, and is kept apart so the card can say so.
    """
    granted: dict[str, list[str]] = {}
    whole: set[str] = set()
    for item in impact:
        ref = str(item.get("id") or "")
        if (
            item.get("section") in ("allowedTools", "autoApprove")
            and item.get("change") == "added"
            and ref.startswith("@")
        ):
            server, slash, tool = ref[1:].partition("/")
            if not slash:
                whole.add(server)
            elif tool:
                granted.setdefault(server, []).append(tool)
    return granted, whole


def origin_rows(
    draft: dict[str, Any],
    origins: dict[str, dict[str, str]],
    gateway_matches: set[str],
    impact: list[dict[str, Any]],
    display: Callable[[str], str],
) -> list[dict[str, Any]]:
    """The card rows that say where each added server comes from and what runs unasked.

    *gateway_matches* is the servers whose entry in the draft is the one this
    gateway runs now (re-read when the card is built). Only servers *origins*
    names get rows, so a card the gateway did not resolve keeps its own rows. A
    server is "this gateway's" only when it is in that set; a registry origin is shown for
    any other; a server with neither is defined by the card itself (its launch
    line is shown in full by the card's own spec rows). The "runs without asking"
    row lists exactly the approvals the preview kept after the governance
    ceiling (*impact*), so a grant the ceiling withholds is not on it. The
    registry id is external text, shown through the card's own *display* pass.
    """
    if not origins:
        # Not an addition the gateway resolved: the card keeps its own rows.
        return []
    added = [
        str(op.get("id") or "")
        for op in draft.get("operations") or []
        if op.get("section") == "mcpServers" and op.get("action") == "set"
    ]
    granted, whole = _granted(impact)
    rows: list[dict[str, Any]] = []
    for name in added:
        origin = origins.get(name) or {}
        if name not in origins:
            continue
        if name in gateway_matches:
            where = "this gateway's MCP servers (already loaded here)"
        elif origin.get("source") == SOURCE_REGISTRY:
            where = (
                display(origin.get("registry_name") or "the MCP registry")
                + " ("
                + display(origin["registry_id"])
                + "), installed into this Bot only"
            )
        else:
            where = "defined on this card, for this Bot only"
        rows.append({"label": f"{name}: comes from", "after": where})
        tools = granted.get(name) or []
        if name in whole:
            rows.append({"label": f"{name}: runs without asking", "after": "every tool"})
        elif tools:
            rows.append({"label": f"{name}: runs without asking", "add": sorted(tools)})
        else:
            rows.append(
                # No new per-tool grant. Not "every call asks": the crewmate's own
                # approval mode (Trust, say) still decides, so no per-call promise.
                {
                    "label": f"{name}: runs without asking",
                    "after": "no new per-tool grant; current approval settings apply",
                }
            )
    return rows


def addition_summary(
    draft: dict[str, Any],
    origins: dict[str, dict[str, str]],
    gateway_matches: set[str],
    impact: list[dict[str, Any]],
    display: Callable[[str], str],
) -> list[dict[str, Any]]:
    """One plain row per addition, for the card's main view; ``[]`` for other cards.

    Each row carries an ``addition`` the dashboard words in the reader's
    language: ``{"kind": "server", "name", "origin", "auto_approve"}`` (plus
    ``registry_id`` and ``registry_name`` for a registry install, and ``auto_approve_all`` when the
    draft grants the whole server) or ``{"kind": "skill", "name"}``.
    ``origin`` follows :func:`origin_rows`: ``gateway`` only for a server this
    gateway runs as the draft has it, ``registry`` for a registry install,
    ``card`` otherwise. ``auto_approve`` is what the preview kept after the
    governance ceiling. Only a card the gateway resolved from named additions
    (*origins* non-empty) gets these rows; the raw rows then go behind Details.
    """
    if not origins:
        return []
    granted, whole = _granted(impact)
    rows: list[dict[str, Any]] = []
    for op in draft.get("operations") or []:
        section, name = op.get("section"), str(op.get("id") or "")
        if op.get("action") != "set" or not name:
            continue
        if section == "mcpServers":
            origin = origins.get(name) or {}
            addition: dict[str, Any] = {"kind": "server", "name": name}
            if name in gateway_matches:
                addition["origin"] = SOURCE_GATEWAY
            elif origin.get("source") == SOURCE_REGISTRY:
                addition["origin"] = SOURCE_REGISTRY
                addition["registry_id"] = display(origin["registry_id"])
                addition["registry_name"] = display(origin.get("registry_name", ""))
            else:
                addition["origin"] = "card"
            addition["auto_approve"] = sorted(granted.get(name) or [])
            if name in whole:
                addition["auto_approve_all"] = True
            rows.append({"label": name, "addition": addition})
        elif section == "skills":
            rows.append({"label": name, "addition": {"kind": "skill", "name": name}})
    return rows


def only_gateway_servers(draft: dict[str, Any], gateway_matches: set[str]) -> bool:
    """Whether every server *draft* sets is one this gateway already runs as set."""
    names = [
        str(op.get("id") or "")
        for op in draft.get("operations") or []
        if op.get("section") == "mcpServers" and op.get("action") == "set"
    ]
    return all(name in gateway_matches for name in names)
