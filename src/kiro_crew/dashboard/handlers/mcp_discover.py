"""API handlers for multi-provider MCP server discovery.

Provides ``/api/mcp/discover`` (search), ``/api/mcp/discover/detail``
(preview) and ``/api/mcp/discover/install`` — the MCP-side twin of the
skill discovery handlers in ``discover.py``.

Install REUSES the mcp.json write helpers from ``handlers/mcp.py``
(``_set_kirocrew_entry`` + the file lock) so there is exactly one code
path that mutates MCP config on disk.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import edition, mcp_store_sources
from kiro_crew.agent import SharedAgentHomeRefused
from kiro_crew.dashboard import agent_folders
from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec
from kiro_crew.dashboard.handlers.mcp import (
    _builtin_server_refusal,
    _find_server_spec_anywhere,
    _get_mcp_lock,
    _is_valid_mcp_name,
    _mcp_config_corrupt,
    _mcp_config_unreadable,
    _offload_named_write,
    _set_kirocrew_entry,
)
from kiro_crew.discovery_featured import featured_entries
from kiro_crew.extension_governance import extension_install_denied
from kiro_crew.external_text import redact_external_text as _redact_external
from kiro_crew.mcp_cleanup import mcp_entry_is_muted
from kiro_crew.mcp_providers.base import (
    McpProvider,
    McpSearchResponse,
    McpSearchResult,
    McpServerDetail,
    ProviderRegistry,
    ProviderUnavailableError,
)
from kiro_crew.mcp_providers.capability import CapabilityProvider
from kiro_crew.mcp_server_policy import policy_refusal_response, refusals
from kiro_crew.mcp_utils import mcp_server_alias
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.mcp_discovery_server_info import McpServerInfo

logger = logging.getLogger(__name__)

# Queries shorter than this return the cheap provider-availability probe
# without calling any provider (the frontend uses it to learn availability).
_MIN_QUERY_LEN = 2

# Budget for one detail/install fetch (longer than a search hop — a single
# upstream document fetch, but still bounded).
_DETAIL_TIMEOUT_SECS = 15.0

# Cap on a provider's reason before it reaches the dashboard: provider-authored
# text, scrubbed and bounded like the skill discover endpoint's.
_MAX_REASON_CHARS = 300

# Longest value the dialog may send for one of the keys an entry asks for.
_MAX_ENV_VALUE_CHARS = 8192


def _build_registry(state: mcp_store_sources.SourceState | None = None) -> ProviderRegistry:
    """Build the provider registry: every switched-on source this build can search.

    In the order they are searched: the built-in sources, the ones the owner added
    (``mcp_store_sources``), and the edition's package manager. A source is registered only when the composed ``discovery`` policy admits
    it (``admits_registry``), the seam a managed deployment uses to restrict installable
    servers to its own registry. The edition capability provider is not a registry
    address, so it is not asked there. It is always registered: whether it is searched is
    asked on every request (``ProviderRegistry.available_providers``), so an edition whose
    package manager appears after this first build (its CLI installed later) is searched
    without a gateway restart, and the public Default, which never reports available, is
    never searched.
    """
    registry = ProviderRegistry()

    from kiro_crew.dashboard.handlers._shared import admits_registry

    state = mcp_store_sources.load() if state is None else state
    sources = [
        (p.name, str(getattr(p, "api_base", "")), p) for p in mcp_store_sources.builtin_providers()
    ]
    sources += [(s.id, s.url, mcp_store_sources.custom_provider(s)) for s in state.custom]

    for name, api_base, provider in sources:
        if name not in state.off and admits_registry("mcp", name, api_base):
            registry.register(provider)

    # The edition capability manager (CPP seam). Imported lazily from the shared handler
    # layer (downward import, same pattern as agents.py) and injected as a factory so
    # mcp_providers stays dashboard-free.
    from kiro_crew.dashboard.handlers._shared import _capability_manager

    if "capability" not in state.off:
        registry.register(CapabilityProvider(_capability_manager))
    return registry


# Module-level singleton — cheap to build, and each provider is asked whether it is
# available on every request, so nothing here is frozen at the first build. A change to
# the list of sources drops it (``reset_registry``).
_registry: ProviderRegistry | None = None
# Raised by each change, so a build that read the list before it is not kept.
_generation = 0


def _get_registry() -> ProviderRegistry:
    """The global provider registry, built on first use. Blocking.

    A build is kept only when it read the list of sources as it is now: one made while
    the file could not be read, or while a change landed, answers this request alone.
    """
    global _registry
    if _registry is not None:
        return _registry
    generation = _generation
    state = mcp_store_sources.load()
    built = _build_registry(state)
    if state.readable and generation == _generation:
        _registry = built
    return built


def reset_registry() -> None:
    """Build the registry again on the next request: the list of sources changed."""
    global _registry, _generation
    _generation += 1
    _registry = None


def built_provider(name: str) -> McpProvider | None:
    """The provider searches use now, with what it already read; ``None`` before one ran."""
    return _registry.get(name) if _registry is not None else None


def _display_name(registry: ProviderRegistry, provider_name: str) -> str:
    """Get the human-readable display name for a provider."""
    p = registry.get(provider_name)
    return p.display_name if p else provider_name


def _derive_install_name(server_id: str) -> str:
    """Sanitized short server name — the last path segment of the id.

    The result must be slash-free: slashed mcp.json keys can never be
    referenced as ``@server`` in agent tools (see ``mcp_server_alias``),
    so a fresh install must not create one.
    """
    short = server_id.rsplit("/", 1)[-1].strip()
    return re.sub(r"[^@a-zA-Z0-9_.-]+", "-", short).strip("-.")


def _configured_servers() -> dict[str, McpServerInfo]:
    """All MCP servers Kiro Crew currently knows about, by name.

    Same source as the ``/api/mcp`` list endpoint so the ``installed``
    cross-ref matches what the config table shows.
    """
    # circular import: mcp_discovery defers imports of kiro_crew.agent which
    # shares state with the handler modules.
    from kiro_crew.mcp_discovery import list_servers

    try:
        return {s.name: s for s in list_servers()}
    except Exception:
        logger.debug("list_servers failed during discover cross-ref", exc_info=True)
        return {}


def _runs_a_launch(server: McpServerInfo, launches: tuple[str, ...]) -> bool:
    """True when *server* connects to one of *launches* or starts one at any version.

    A version follows a package or image name after ``@`` (npm, an image digest),
    ``==`` (PyPI) or ``:`` (an image tag).
    """
    if server.url and server.url in launches:
        return True
    args = server.args if isinstance(server.args, list) else []
    return any(
        arg == launch or (arg.startswith(launch) and arg[len(launch)] in "@=:")
        for arg in args
        if isinstance(arg, str)
        for launch in launches
    )


def _connections_by_url() -> dict[str, str]:
    """``{address: slug}`` of the connections the Connections page offers."""
    from kiro_crew.connections.registry import get_visible_providers
    from kiro_crew.connections.tool_aliases import normalized_endpoint

    rows = [(normalized_endpoint(p["mcp_url"]), p["slug"]) for p in get_visible_providers()]
    return {url: slug for url, slug in rows if url}


def _connection_of(row: McpSearchResult, by_url: Mapping[str, str]) -> str:
    """The connection that already covers *row*'s service, or ``""``.

    The MCP page points such a row to Connections, where the sign-in is set up for the
    person, instead of offering a second copy of the same server.
    """
    from kiro_crew.connections.tool_aliases import normalized_endpoint

    if row.connection:
        return row.connection if row.connection in by_url.values() else ""
    for launch in row.launches:
        if launch.startswith("https://"):
            slug = by_url.get(normalized_endpoint(launch) or "")
            if slug:
                return slug
    return ""


def _is_installed(row: McpSearchResult, configured: dict[str, McpServerInfo]) -> bool:
    """Whether *row* is a server this gateway configures.

    A discovered server lands in config under its sanitized short name (or, for
    legacy slashed ids, its kiro-safe alias); the raw provider id covers edition
    registry ids. The id and the alias name one registry server, but owners share
    a short name (``.../github``, or an id that is only a short name), so the server
    under it counts only when it runs one of the row's launches. A row that names no
    launch keeps the name match. A URL with a ``{placeholder}`` is filled in after
    install, so it cannot be compared: it is checked after the concrete launches and
    counts only for a server that connects by URL, never against a package the server
    runs.
    """
    short = "/" not in row.id and bool(row.launches)
    named = row.id in configured or mcp_server_alias(row.id) in configured
    if row.installed or (named and not short):
        return True
    server = configured.get(_derive_install_name(row.id))
    if server is None:
        return False
    if not row.launches or _runs_a_launch(server, row.launches):
        return True
    return bool(server.url) and any("{" in launch for launch in row.launches)


def _same_core_spec(a: dict, b: dict) -> bool:
    """True when two specs describe the same server invocation.

    Env values are deliberately ignored — a user who filled in an API key
    placeholder still has "the same server", and reinstalling it must not
    collide with their own config.
    """
    return (
        a.get("command") == b.get("command")
        and (a.get("args") or []) == (b.get("args") or [])
        and a.get("url") == b.get("url")
    )


def _featured_results(
    admitted: list[str], provider: str | None, limit: int
) -> list[McpSearchResult]:
    """The bundled featured servers, shaped like search hits.

    Only rows from an available provider are kept, so a discovery policy that
    refuses a provider also hides its featured rows.
    """
    rows = [
        McpSearchResult(
            id=e["id"],
            name=e["name"],
            title=e.get("title", ""),
            description=e.get("description", ""),
            provider=e["provider"],
            repo_url=e.get("repo_url", ""),
            methods=e["methods"],
            connection=e.get("connection", ""),
        )
        for e in featured_entries("mcp_servers")
        if e["provider"] in admitted and (provider is None or e["provider"] == provider)
    ]
    return rows[:limit]


async def _edition_featured(
    registry: ProviderRegistry, provider: str | None, limit: int
) -> list[McpSearchResult]:
    """The edition package registry's own featured servers, shaped like search hits.

    The bundled list names official-registry servers only, so an edition that
    withholds that registry gets none of it; its capability provider marks its
    own rows ``featured`` instead (:meth:`CapabilityProvider.featured`). A
    provider without that read, a failed read, or one past the detail budget
    adds nothing, so the dialog still opens.
    """
    if limit <= 0 or provider not in (None, "capability"):
        return []
    edition = registry.get("capability")
    read = getattr(edition, "featured", None)
    if edition is None or read is None or not await asyncio.to_thread(edition.is_available):
        return []
    try:
        rows = await asyncio.wait_for(read(limit), timeout=_DETAIL_TIMEOUT_SECS)
    except asyncio.TimeoutError:
        logger.warning("edition featured servers timed out")
        return []
    except Exception:  # noqa: BLE001 - an edition's failed read shows no featured rows
        logger.warning("edition featured servers failed", exc_info=True)
        return []
    return list(rows)[:limit]


async def edition_package_detail(server_id: str) -> McpServerDetail | None:
    """The edition package registry's entry for *server_id*, or ``None``.

    ``None`` when no capability provider is registered or available, the read
    fails or runs past :data:`_DETAIL_TIMEOUT_SECS`, or the registry has no such
    row. Read by a server request (``member_capability_catalog.resolve_server``)
    whose id no MCP source can resolve, to say which card installs it.
    """
    registry = await asyncio.to_thread(_get_registry)
    provider = registry.get("capability")
    if provider is None or not await asyncio.to_thread(provider.is_available):
        return None
    try:
        return await asyncio.wait_for(
            provider.fetch_detail(server_id), timeout=_DETAIL_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        logger.warning("edition package lookup timed out for %s", server_id)
        return None
    except Exception:  # noqa: BLE001 - a failed lookup keeps the request's own refusal
        logger.warning("edition package lookup failed for %s", server_id, exc_info=True)
        return None


def _blocked_reasons(rows: list[McpSearchResult]) -> dict[int, str]:
    """``{position: reason}`` for each of *rows* whose install a policy refuses. Blocking.

    ``mcp_servers`` judges what the install would write, so a row whose listing does not
    say (a featured or edition row) is decided when it is installed. In an LTS build the
    install term (RFC D13) is asked too, by id, as the install route does.
    """
    plans = {str(i): r.install_plan.spec for i, r in enumerate(rows) if r.install_plan is not None}
    out = {int(i): reason for i, reason in refusals(plans, new=True).items()}
    if edition.is_lts():
        for i, r in enumerate(rows):
            denied = extension_install_denied("mcp", r.id, audit=False)
            if denied:
                out.setdefault(i, _redact_external(f"Blocked by governance policy: {denied}"))
    return out


async def search_registry(
    query: str, *, provider: str | None = None, limit: int = 20, featured: bool = False
) -> dict[str, Any]:
    """The registry search behind ``/api/mcp/discover``, as data.

    ``{"results", "providers", "provider_outcomes"}``: one row per server the
    providers found, every provider-sourced field redacted
    (:func:`redact_external_text`) and badged ``installed`` against the servers
    this gateway already configures, ``blocked`` with the reason when the
    organization's policy refuses its install (:func:`_blocked_reasons`), and
    ``connection`` with the slug of the connection that covers the same server
    (:func:`_connection_of`). A query
    shorter than :data:`_MIN_QUERY_LEN` calls no provider, except an empty one with
    *provider*: that browses the first page of that one source. With ``featured`` and
    an empty query it returns the bundled featured servers instead, without searching,
    followed by the rows the edition package registry marks featured
    (:func:`_edition_featured`). Also read
    by a crewmate's capability catalog (``handlers.member_capability_catalog``),
    so the two answer alike.
    """
    registry = await asyncio.to_thread(_get_registry)
    provider_names = [p.name for p in await asyncio.to_thread(lambda: registry.available_providers)]
    if featured and not query:
        rows = _featured_results(provider_names, provider, limit)
        rows += await _edition_featured(registry, provider, limit - len(rows))
        search_response = McpSearchResponse(results=rows, provider_outcomes=[])
    elif len(query) < _MIN_QUERY_LEN and (query or not provider):
        return {"results": [], "providers": provider_names, "provider_outcomes": []}
    else:
        search_response = await registry.search_with_outcomes(query, provider=provider, limit=limit)

    # Cross-ref against KiroCrew's configured servers so the UI can badge
    # already-installed entries. list_servers() reads config files
    # synchronously — offload it.
    configured = await asyncio.to_thread(_configured_servers)
    blocked = await asyncio.to_thread(_blocked_reasons, search_response.results)
    by_url = _connections_by_url()

    items = []
    for i, r in enumerate(search_response.results):
        installed = _is_installed(r, configured)
        # All provider-sourced fields are attacker-controllable — redact
        # before surfacing (same posture as the skills discover endpoint).
        items.append(
            {
                "id": _redact_external(r.id),
                "name": _redact_external(r.name),
                "title": _redact_external(r.title),
                "description": _redact_external(r.description),
                "provider": r.provider,
                "display_provider": _display_name(registry, r.provider),
                "version": _redact_external(r.version),
                "repo_url": _redact_external(r.repo_url),
                "installed": installed,
                "methods": [m for m in r.methods if isinstance(m, str)],
                "deprecated": bool(r.deprecated),
                "blocked": blocked.get(i, ""),
                "connection": _connection_of(r, by_url),
            }
        )

    provider_outcomes = []
    for outcome in search_response.provider_outcomes:
        entry = {
            "name": _redact_external(outcome.name),
            "display_name": _redact_external(_display_name(registry, outcome.name)),
            "status": outcome.status,
        }
        # Capped AFTER the scrub: cutting first can split a credential into
        # fragments no redaction pattern matches.
        reason = _redact_external(outcome.message)[:_MAX_REASON_CHARS] if outcome.message else ""
        if reason:
            entry["message"] = reason
        provider_outcomes.append(entry)
    return {
        "results": items,
        "providers": provider_names,
        "provider_outcomes": provider_outcomes,
    }


async def api_mcp_discover(request: web.Request) -> web.Response:
    """GET /api/mcp/discover?q=<query>[&provider=<name>][&limit=N][&featured=1]

    Multi-provider MCP server search. A query shorter than 2 chars returns
    ``{"results": [], "providers": [...], "provider_outcomes": []}``
    WITHOUT calling any provider — the cheap availability probe the frontend
    gates its UI on. An empty query WITH ``provider`` (a source id) is not a probe: it
    returns that source's first page. Completed searches add one ``provider_outcomes`` row
    (``name``, ``display_name``, ``status``) per attempted provider while
    preserving the legacy ``providers`` name list, plus an ``unavailable`` row
    with a scrubbed ``message`` for a registered provider that was not ready and
    said why.
    An empty query with ``featured=1`` returns the bundled featured servers
    (``discovery_featured``) without searching, plus the edition package
    registry's own featured rows.
    """
    query = request.query.get("q", "").strip()
    provider_filter = request.query.get("provider", "").strip() or None
    try:
        limit = max(1, min(int(request.query.get("limit", "20")), 50))
    except ValueError:
        limit = 20

    # ``featured=1`` with no query asks for the dialog's starting list;
    # without the flag a short query stays the cheap availability probe.
    featured = not query and request.query.get("featured") == "1"
    found = await search_registry(query, provider=provider_filter, limit=limit, featured=featured)
    items, provider_outcomes = found["results"], found["provider_outcomes"]
    if not provider_outcomes:
        # No source was asked: a probe, or the featured list.
        return web.json_response(found)

    failed_provider_count = sum(outcome["status"] != "ok" for outcome in provider_outcomes)
    sel().log_tool_invocation(
        session_key=request.get("session_key", "dashboard"),
        tool_name="discover_mcp_servers",
        tool_kind="mcp_provider_search",
        outcome="success",
        metadata={
            "query": query,
            "provider_filter": provider_filter or "all",
            "result_count": str(len(items)),
            "failed_provider_count": str(failed_provider_count),
        },
    )
    return web.json_response(found)


async def api_mcp_discover_detail(request: web.Request) -> web.Response:
    """GET /api/mcp/discover/detail?provider=<p>&id=<id>

    Full detail for one discovered server, including the install preview
    (what Install would write) and the env vars the user must fill.
    """
    provider_name = request.query.get("provider", "").strip()
    server_id = request.query.get("id", "").strip()
    if not provider_name or not server_id:
        return web.json_response({"error": "Both 'provider' and 'id' are required"}, status=400)

    registry = await asyncio.to_thread(_get_registry)
    provider = registry.get(provider_name)
    if provider is None:
        return web.json_response({"error": f"Unknown provider '{provider_name}'"}, status=400)
    if not await asyncio.to_thread(provider.is_available):
        return web.json_response(
            {"error": f"Provider '{provider_name}' is not available"}, status=503
        )

    try:
        detail = await asyncio.wait_for(
            provider.fetch_detail(server_id), timeout=_DETAIL_TIMEOUT_SECS
        )
    except (ProviderUnavailableError, asyncio.TimeoutError) as exc:
        logger.warning("MCP detail fetch failed for %s:%s: %s", provider_name, server_id, exc)
        return web.json_response(
            {"error": f"Provider '{provider_name}' is not available"}, status=503
        )
    if detail is None:
        return web.json_response({"error": f"Server '{server_id}' not found"}, status=404)

    install_plan = None
    if detail.install_plan is not None:
        # The spec is returned verbatim (not redacted): it is exactly what
        # install will write, and masking it would hide from the user what
        # they are consenting to run.
        install_plan = {
            "method": detail.install_plan.method,
            "spec": detail.install_plan.spec,
        }
    return web.json_response(
        {
            "id": _redact_external(detail.id),
            "name": _redact_external(detail.name),
            "title": _redact_external(detail.title),
            "description": _redact_external(detail.description),
            "provider": detail.provider,
            "version": _redact_external(detail.version),
            "repo_url": _redact_external(detail.repo_url),
            "install_plan": install_plan,
            "required_env": [e for e in detail.required_env if isinstance(e, str)],
        }
    )


@dataclass(frozen=True)
class InstallChoice:
    """What the person chose in the Add dialog, beyond which entry to add."""

    enable: bool = False
    """Turn the server on as it is added. Only with ``expected``."""

    expected: dict[str, Any] | None = None
    """The launch the dialog showed: what the person agreed to run."""

    env: dict[str, str] = field(default_factory=dict)
    """Values for the entry's ``required_env``."""


class RegistryPlanError(Exception):
    """A registry entry that cannot be turned into a server spec."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _choice_of(body: dict[str, Any]) -> InstallChoice:
    """The choices in an install *body*, or :class:`RegistryPlanError` (400)."""
    enable, expected, env = body.get("enable", False), body.get("expected"), body.get("env") or {}
    if not isinstance(enable, bool):
        raise RegistryPlanError(400, "invalid_enable", "'enable' must be true or false")
    if expected is not None and not isinstance(expected, dict):
        raise RegistryPlanError(400, "invalid_expected", "'expected' must be an object")
    if not isinstance(env, dict) or not all(
        isinstance(v, str) and len(v) <= _MAX_ENV_VALUE_CHARS and "\0" not in v
        for v in env.values()
    ):
        raise RegistryPlanError(400, "invalid_env", "'env' must be an object of text values")
    return InstallChoice(enable, expected, env)


def _chosen_spec(
    spec: dict[str, Any], required_env: list[str], choice: InstallChoice
) -> dict[str, Any]:
    """*spec* with the person's keys filled in, or :class:`RegistryPlanError`.

    An entry is its publisher's to change at any time. So one that differs from the
    launch the person was shown is refused, and one they were not shown is never turned on.
    """
    if choice.expected is not None and choice.expected != spec:
        raise RegistryPlanError(
            409, "plan_changed", "This entry changed since you opened it. Check it again."
        )
    if choice.enable and choice.expected is None:
        raise RegistryPlanError(
            400, "launch_not_shown", "'enable' needs 'expected', the launch that was shown"
        )
    unknown = sorted(set(choice.env) - set(required_env))
    if unknown:
        raise RegistryPlanError(
            400, "invalid_env", f"This entry does not ask for {', '.join(unknown)[:200]}"
        )
    if not choice.env:
        return spec
    return {**spec, "env": {**(spec.get("env") or {}), **choice.env}}


async def api_mcp_discover_install(request: web.Request) -> web.Response:
    """POST /api/mcp/discover/install — add one discovered server.

    Body ``{"provider", "id", "enable"?, "expected"?, "env"?}``. provider=capability:
    delegate to the edition manager. Any other source id: translate its entry to an
    mcp.json spec and write it into the Kiro Crew scope (reusing the mcp.py write
    helpers), switched off unless ``enable`` comes with ``expected``, the spec the
    detail route returned and the person was shown (:func:`_chosen_spec`). ``env``
    fills in the entry's ``required_env``. A server the organization's policy refuses
    is a 403 (``mcp_server_policy``).
    """
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "mcp_discover_install")
    if owner_denied is not None:
        return owner_denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "Request body must be a JSON object", "code": "body_not_object"}, status=400
        )
    provider_name = body.get("provider")
    server_id = body.get("id")
    if not isinstance(provider_name, str) or not isinstance(server_id, str):
        return web.json_response({"error": "'provider' and 'id' must be strings"}, status=400)
    provider_name = provider_name.strip()
    server_id = server_id.strip()
    if not provider_name or not server_id:
        return web.json_response({"error": "Both 'provider' and 'id' are required"}, status=400)
    try:
        choice = _choice_of(body)
    except RegistryPlanError as exc:
        return web.json_response({"error": exc.message, "code": exc.code}, status=exc.status)

    if provider_name == "capability":
        return await _install_via_capability(request, server_id)
    if (await asyncio.to_thread(_get_registry)).get(provider_name) is None:
        if not await asyncio.to_thread(_is_known_source, provider_name):
            return web.json_response({"error": f"Unknown provider '{provider_name}'"}, status=400)
    return await _install_from_registry(request, provider_name, server_id, choice)


def _is_known_source(source_id: str) -> bool:
    """Whether *source_id* is a source that is switched off or that a policy keeps out."""
    known = [p.name for p in mcp_store_sources.builtin_providers()]
    known += [s.id for s in mcp_store_sources.load().custom]
    return source_id in known


async def registry_install_plan(
    server_id: str, provider_name: str = ""
) -> tuple[str, dict[str, Any], str, list[str], str]:
    """``(name, spec, method, required_env, source)`` an install of *server_id* would write.

    Fetches the entry from *provider_name*, or without one from the first switched-on
    source that has it, and translates it exactly as ``/api/mcp/discover/install``
    does; the spec is returned verbatim, because it is what the user consents to
    run. *source* is the name a card shows for where it was found. Raises :class:`RegistryPlanError` with the status and code the install
    route answers. Also read by a crewmate's capability request, which writes the same
    spec into the crewmate's own file instead of the global config.
    """
    if edition.is_lts():
        # RFC D13: the ``mcp`` term says which servers may be installed, asked by
        # registry id before the entry is fetched or anything is written.
        denied = await asyncio.to_thread(extension_install_denied, "mcp", server_id)
        if denied:
            raise RegistryPlanError(
                403,
                "blocked_by_policy",
                _redact_external(f"Blocked by governance policy: {denied}"),
            )
    registry = await asyncio.to_thread(_get_registry)
    names = [provider_name] if provider_name else registry.provider_names
    failed: RegistryPlanError | None = None
    for name in names:
        if name == "capability":
            continue
        try:
            detail = await _registry_entry(registry, name, server_id)
        except RegistryPlanError as exc:
            # "Not found" after an outage would read as proof the server does not exist.
            if failed is None or failed.code == "server_not_found":
                failed = exc
            continue
        return (*_plan_from_entry(server_id, detail), _display_name(registry, name))
    raise failed or RegistryPlanError(
        503, "provider_unavailable", f"Provider '{provider_name or 'official'}' is not available"
    )


async def _registry_entry(
    registry: ProviderRegistry, provider_name: str, server_id: str
) -> McpServerDetail:
    """The entry *server_id* of one source, or :class:`RegistryPlanError`."""
    unavailable = RegistryPlanError(
        503, "provider_unavailable", f"Provider '{provider_name}' is not available"
    )
    provider = registry.get(provider_name)
    if provider is None or not await asyncio.to_thread(provider.is_available):
        raise unavailable
    try:
        detail = await asyncio.wait_for(
            provider.fetch_detail(server_id), timeout=_DETAIL_TIMEOUT_SECS
        )
    except (ProviderUnavailableError, asyncio.TimeoutError) as exc:
        # The id and the error can carry a caller's credential, so only the kind
        # of failure is logged.
        logger.warning("MCP install fetch failed (%s)", type(exc).__name__)
        raise unavailable from None
    if detail is None:
        raise RegistryPlanError(404, "server_not_found", f"Server '{server_id}' not found")
    return detail


def _plan_from_entry(
    server_id: str, detail: McpServerDetail
) -> tuple[str, dict[str, Any], str, list[str]]:
    if detail.install_plan is None:
        raise RegistryPlanError(
            400, "no_installable_package", f"Server '{server_id}' has no installable package"
        )
    name = _derive_install_name(server_id)
    if not name or not _is_valid_mcp_name(name):
        raise RegistryPlanError(
            400, "invalid_server_name", f"Cannot derive a valid server name from '{server_id}'"
        )
    required_env = [e for e in detail.required_env if isinstance(e, str)]
    return name, dict(detail.install_plan.spec), detail.install_plan.method, required_env


async def _install_from_registry(
    request: web.Request, provider_name: str, server_id: str, choice: InstallChoice
) -> web.Response:
    """Fetch the registry entry, translate, and write it into the Kiro Crew scope."""
    try:
        name, spec, method, required_env, _source = await registry_install_plan(
            server_id, provider_name
        )
        spec = _chosen_spec(spec, required_env, choice)
    except RegistryPlanError as exc:
        return web.json_response({"error": exc.message, "code": exc.code}, status=exc.status)
    blocked = await asyncio.to_thread(
        policy_refusal_response, {name: spec}, action="mcp_discover_install"
    )
    if blocked is not None:
        return blocked
    # Consent: registry entries are publisher-controlled on an open registry, so an
    # install turns the server on only when the person was shown this very launch
    # (``_chosen_spec``). Every other install lands disabled, for them to turn on in
    # the servers list.
    enable_now = choice.enable
    # One under a Kiro Crew server's own name would shadow or mute that server
    # through the store.
    builtin = await _builtin_server_refusal(name)
    if builtin is not None:
        return builtin

    async with _get_mcp_lock():
        existing = await asyncio.to_thread(_find_server_spec_anywhere, name)
        if existing is not None and not _same_core_spec(existing, spec):
            # Same name, different invocation — refuse to clobber the
            # user's existing server silently.
            sel().log_api_access(
                caller="dashboard",
                operation="mcp_discover_install",
                outcome="denied",
                source="dashboard",
                resources=f"{provider_name}:{name} collision",
            )
            return web.json_response({"error": "name already in use"}, status=409)
        if existing is None:
            # The store write can apply a Windows owner-only DACL —
            # blocking filesystem work kept off the event loop.
            action = await _offload_named_write(
                _set_kirocrew_entry, name, enabled=enable_now, spec=spec
            )
            if action in ("corrupt", "unreadable"):
                # The store exists but is not a readable MCP config, so nothing
                # was written: report that, not an install, and say which.
                sel().log_api_access(
                    caller="dashboard",
                    operation="mcp_discover_install",
                    outcome="error",
                    source="dashboard",
                    resources=f"{provider_name}:{name} store unreadable",
                )
                if action == "unreadable":
                    return _mcp_config_unreadable("the Kiro Crew mcp.json")
                return _mcp_config_corrupt("the Kiro Crew mcp.json")
            if action == "ambiguous":
                # Two store keys alias to this name and nothing was written:
                # the same refusal the toggle answers, not an install.
                sel().log_api_access(
                    caller="dashboard",
                    operation="mcp_discover_install",
                    outcome="denied",
                    source="dashboard",
                    resources=f"{provider_name}:{name} ambiguous",
                )
                return web.json_response(
                    {"error": "name already in use", "code": "mcp_server_name_ambiguous"},
                    status=409,
                )
            if action == "registry":
                # The name is a catalog-governed registry pointer: left as it is.
                sel().log_api_access(
                    caller="dashboard",
                    operation="mcp_discover_install",
                    outcome="denied",
                    source="dashboard",
                    resources=f"{provider_name}:{name} registry pointer",
                )
                return web.json_response(
                    {"error": "name already in use", "code": "mcp_server_name_in_use"},
                    status=409,
                )
        else:
            # Identical spec already present — a reinstall is a pure no-op:
            # the user's env values AND enabled/disabled state survive.
            # Reported through the launch
            # predicate, so a non-boolean ``disabled`` reads as off here too.
            enable_now = not mcp_entry_is_muted(existing)

    # Rebuild the rendered agent configs so the new server loads on the next
    # session, mirroring api_mcp_apply. The config write above already landed
    # and survives a skipped rebuild; the response says whether the spec moved.
    from kiro_crew.dashboard.handlers.mcp_custom import (
        _loaded_by_new_sessions,
        _record_owner_servers,
        _tell_running_sessions,
    )

    if existing is None:
        # The owner chose this address, so its row may offer the sign-in in place.
        await _record_owner_servers({name: spec})
    spec_rewritten = await asyncio.to_thread(rebuild_agent_spec, "MCP install")
    if existing is None and enable_now and spec_rewritten:
        _tell_running_sessions(request, await asyncio.to_thread(_loaded_by_new_sessions, [name]))

    sel().log_api_access(
        caller="dashboard",
        operation="mcp_discover_install",
        outcome="ok",
        source="dashboard",
        resources=f"{provider_name}:{name} method={method} enabled={enable_now}",
    )
    return web.json_response(
        {
            "ok": True,
            "name": name,
            "required_env": required_env,
            "method": method,
            "enabled": enable_now,
            "agent_spec_rewritten": spec_rewritten,
        }
    )


async def _install_via_capability(request: web.Request, server_id: str) -> web.Response:
    """Delegate install to the edition's capability manager (CPP seam).

    Mirrors ``api_capability_mcp_install``: the manager owns the install
    mechanics and error translation; the core only applies side effects
    (agent-config sync + refresh push) and audit-logs the outcome.
    """
    # The id crosses into the edition manager verbatim — apply the same
    # allowlist the other MCP mutation endpoints use before it leaves core.
    if not _is_valid_mcp_name(server_id):
        return web.json_response({"error": f"Invalid server id '{server_id[:64]}'"}, status=400)

    registry = await asyncio.to_thread(_get_registry)
    provider = registry.get("capability")
    if provider is None or not await asyncio.to_thread(provider.is_available):
        return web.json_response({"error": "Provider 'capability' is not available"}, status=503)

    # circular import: agents/mcp import sibling handler modules at call time.
    from kiro_crew.apps.dependencies import install_for_person
    from kiro_crew.dashboard.handlers._shared import _capability_manager
    from kiro_crew.dashboard.handlers.agents import _get_config_lock
    from kiro_crew.dashboard.handlers.mcp import (
        _agent_home_not_owned,
        _agent_home_not_owned_response,
        _global_mcp_json,
        _kirocrew_mcp_json,
        _load_json_or_empty,
        _mark_live_sessions,
        _mcp_config_busy,
        _mcp_write_failed,
        _offload_config_write,
        _sync_mcp_to_agent,
    )

    # Check ownership and both registries before installing the package.
    # A refusal during spec sync would leave the package installed.
    not_owned = await asyncio.to_thread(_agent_home_not_owned, server_id)
    if not_owned is not None:
        return not_owned

    await asyncio.to_thread(_load_json_or_empty, _global_mcp_json())
    await asyncio.to_thread(_load_json_or_empty, _kirocrew_mcp_json())
    res = await install_for_person(_capability_manager(), "mcp", server_id)
    if not res.ok:
        sel().log_api_access(
            caller="dashboard",
            operation="mcp_discover_install",
            outcome="error",
            source="dashboard",
            resources=f"capability:{server_id}",
        )
        message = _redact_external(res.message or "install failed")[:500]
        return web.json_response({"error": message}, status=500)

    async with _get_mcp_lock(), _get_config_lock():
        # Off the loop: _sync_mcp_to_agent takes bridges' synchronous _mcp_lock
        # for a full kirocrew.json RMW; a direct call would freeze the gateway if
        # app registration holds that lock. Same offload as api_capability_mcp_install.
        try:
            await _offload_config_write(_sync_mcp_to_agent, server_id, True)
        except SharedAgentHomeRefused:
            # Ownership flipped DURING the install above: the preflight ran
            # before it. Answered as the refusal it is, like every other write
            # failure on this path.
            return _agent_home_not_owned_response(server_id)
        except PermissionError:
            return _mcp_config_busy("mcp discover install")
        except OSError:
            return _mcp_write_failed("mcp discover install", "kirocrew.json")
    _mark_live_sessions(request)
    state = request.app["state"]
    await agent_folders.announce_written(state)

    sel().log_api_access(
        caller="dashboard",
        operation="mcp_discover_install",
        outcome="ok",
        source="dashboard",
        resources=f"capability:{server_id}",
    )
    return web.json_response(
        {
            "ok": True,
            "name": server_id,
            "required_env": [],
            "method": "capability",
            # The manager knows no other way: a caller that wants it off switches it off next.
            "enabled": True,
        }
    )
