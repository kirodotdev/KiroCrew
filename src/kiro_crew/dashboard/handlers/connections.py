"""Connections handlers for browser-to-gateway OAuth callback recovery."""

from __future__ import annotations

import asyncio
import errno
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, unquote_plus, urlsplit

from aiohttp import web

from kiro_crew.connections import get_provider
from kiro_crew.connections.callback_timing import _CALLBACK_STATUS_TIMEOUT_SECS
from kiro_crew.connections.ownership import remove_provider_entry
from kiro_crew.connections.registry import Provider, is_visible
from kiro_crew.dashboard.handlers._shared import COMPOSITION_REFUSED_LOG
from kiro_crew.dashboard.handlers.mcp import (
    _get_mcp_lock,
    _is_valid_mcp_name,
    _offload_config_write,
    _scrub_preregistered_oauth_copies,
)
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.platform import PlatformCompositionError
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: ``_refresh_client_projections``' answer when the rebuild stopped on a
#: ``PlatformCompositionError``.
COMPOSITION_REFUSED: Literal["composition_refused"] = "composition_refused"

_MAX_RETURN_ADDRESS_BYTES = 8192
_MAX_REQUEST_TARGET_BYTES = 6144
# RFC 3986 scheme followed by "://". Deliberately requires the "//": a bare
# "host:port/..." (which urlsplit would misread as scheme + opaque path) must
# NOT count as having a scheme, so it gets the http:// default.
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_SERVER_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_ALLOWED_CALLBACK_QUERY_KEYS = {
    "authuser",
    "code",
    "error",
    "error_description",
    "iss",
    "prompt",
    "scope",
    "state",
}
_IPV4_LOOPBACK = "127.0.0.1"
_IPV6_LOOPBACK = "::1"
#: The fixed loopback literals the relay dials, in order, for each host a return
#: address may name; a host missing here is refused. A literal names itself only.
#: ``localhost`` names both, because the MCP client binds its callback listener to
#: whichever address ``localhost`` resolved to FIRST on its host, and that differs
#: by platform: KAS's Node listener lands on ``[::1]`` alone on macOS, where a
#: dial to ``127.0.0.1`` alone would report that live listener as a spent
#: approval. ``::1`` goes first because that is the order the resolvers in play
#: return for ``localhost``, so it is the address a listener most likely holds.
_LOOPBACK_DIAL_HOSTS: dict[str, tuple[str, ...]] = {
    _IPV4_LOOPBACK: (_IPV4_LOOPBACK,),
    _IPV6_LOOPBACK: (_IPV6_LOOPBACK,),
    "localhost": (_IPV6_LOOPBACK, _IPV4_LOOPBACK),
}
#: A dial failing with one of these proves this host has no loopback in that
#: address family (IPv6 disabled, an IPv4-only container), so nothing can be
#: listening there either: as conclusive as a refusal, and only that strong.
_LOOPBACK_FAMILY_ABSENT_ERRNOS = frozenset(
    {errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.ENETUNREACH}
)


@dataclass(frozen=True)
class _LoopbackCallback:
    """A validated callback reduced to the fields needed for a fixed-host GET."""

    port: int
    request_target: str
    dial_hosts: tuple[str, ...] = (_IPV4_LOOPBACK,)


def _validated_loopback_return_address(value: object) -> _LoopbackCallback | None:
    """Parse a browser return address into a constrained loopback callback.

    The user controls only an unprivileged loopback port and an ASCII HTTP
    request-target containing a single OAuth code.  The network host is selected
    later from fixed literals, so request data can never choose a remote host.

    A paste with no scheme is normalized to ``http://`` first: mobile
    browsers — iOS Safari in particular — copy address-bar URLs without the
    scheme, so the documented paste-back flow otherwise fails on exactly the
    text the browser gave the user. Prepending a scheme is safe here because
    every containment constraint below (loopback host literals, port floor,
    query allowlist) applies to the normalized value; a scheme cannot turn a
    non-loopback host into a loopback one. The regex also catches the
    ``urlsplit`` gotcha where ``localhost:8976/...`` parses ``localhost`` as
    the scheme rather than the host.
    """
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or len(candidate.encode("utf-8")) > _MAX_RETURN_ADDRESS_BYTES:
        return None
    if not _URL_SCHEME_RE.match(candidate):
        candidate = f"http://{candidate}"
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
        host = parsed.hostname
    except ValueError:
        return None
    if (
        parsed.scheme != "http"
        or host not in _LOOPBACK_DIAL_HOSTS
        or port is None
        or port < 1024
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        return None

    query = parse_qs(parsed.query, keep_blank_values=True)
    codes = query.get("code", [])
    contains_control = any(
        any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
        for values in query.values()
        for value in values
    )
    if len(codes) != 1 or not codes[0] or contains_control:
        return None

    # Forward only the OAuth callback keys. A provider may add its own (Coda sends
    # ``client_id``), so a paste is not refused for one; it is left out instead.
    forwarded_query = "&".join(
        segment
        for segment in parsed.query.split("&")
        if unquote_plus(segment.partition("=")[0]) in _ALLOWED_CALLBACK_QUERY_KEYS
    )
    path = parsed.path or "/"
    request_target = f"{path}?{forwarded_query}"
    if (
        not request_target.isascii()
        or any(character in request_target for character in "\r\n ")
        or len(request_target.encode("ascii")) > _MAX_REQUEST_TARGET_BYTES
    ):
        return None
    return _LoopbackCallback(
        port=port,
        request_target=request_target,
        dial_hosts=_LOOPBACK_DIAL_HOSTS[host],
    )


class _NoListener(Exception):
    """Nothing is bound to the loopback port a return address names."""

    def __init__(self, hosts: tuple[str, ...]) -> None:
        # The message is the addresses tried, which the relay's log line names.
        super().__init__(" or ".join(hosts))


async def _open_loopback_connection(
    host: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open the relay's loopback connection."""
    return await asyncio.open_connection(host, port)


async def _dial_loopback_listener(
    callback: _LoopbackCallback,
) -> tuple[str, asyncio.StreamReader, asyncio.StreamWriter]:
    """Connect to the first of the callback's fixed loopback hosts that accepts.

    A refused dial means the kernel answered for this port at that address and
    nothing is bound to it, and a family-absent errno means the address does not
    exist here. Those two are the only signals proving the listener ABSENT
    rather than merely slow, saturated or unroutable, so ``_NoListener`` is
    raised only when EVERY host gave one. Any other failure at one host does not
    stop the next from being tried, since the listener may hold the other
    address, and is re-raised when no host connects: an ordinary delivery
    failure, never a spent approval.
    """
    failure: OSError | None = None
    for host in callback.dial_hosts:
        try:
            reader, writer = await asyncio.wait_for(
                _open_loopback_connection(host, callback.port),
                timeout=3,
            )
        except ConnectionRefusedError:
            continue
        except OSError as exc:  # TimeoutError is an OSError too
            if exc.errno not in _LOOPBACK_FAMILY_ABSENT_ERRNOS and failure is None:
                failure = exc
            continue
        return host, reader, writer
    if failure is not None:
        raise failure
    raise _NoListener(callback.dial_hosts)


async def _relay_loopback_callback(callback: _LoopbackCallback) -> int:
    """Send one GET to a fixed loopback host and return its HTTP status."""
    # Once a dial connects the listener demonstrably exists, so nothing after it
    # may raise _NoListener.
    host, reader, writer = await _dial_loopback_listener(callback)
    try:
        host_header = f"[{host}]" if host == _IPV6_LOOPBACK else host
        request = (
            f"GET {callback.request_target} HTTP/1.1\r\n"
            f"Host: {host_header}:{callback.port}\r\n"
            "Connection: close\r\n"
            "Accept: text/plain\r\n\r\n"
        ).encode("ascii")
        writer.write(request)
        await asyncio.wait_for(writer.drain(), timeout=3)
        status_line = await asyncio.wait_for(
            reader.readline(), timeout=_CALLBACK_STATUS_TIMEOUT_SECS
        )
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    match = re.fullmatch(rb"HTTP/1\.[01] ([0-9]{3})[^\r\n]*\r?\n", status_line)
    if match is None:
        raise OSError("OAuth callback returned an invalid HTTP status line")
    return int(match.group(1))


def _bad_request(error: str, code: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=400)


def _bad_gateway(error: str, code: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=502)


def _approval_superseded(error: str, code: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=409)


def _log_relay_outcome(server: str, outcome: str, status: int | None = None) -> None:
    """Write one gateway-log line per relay outcome.

    The audit log alone leaves an operator unable to tell a refused paste from
    a spent listener or a failed token exchange. ``server`` has already passed
    the name check; the return address, code and state are never logged.
    """
    suffix = "" if status is None else f" status={status}"
    if outcome == "delivered":
        logger.info(
            "MCP OAuth relay for %s: code delivered to the local callback%s; "
            "the listener finishes the token exchange",
            server,
            suffix,
        )
    else:
        logger.warning("MCP OAuth relay for %s: %s%s", server, outcome, suffix)


async def api_mcp_oauth_relay(request: web.Request) -> web.Response:
    """POST /api/mcp/oauth/relay — deliver a failed browser redirect locally."""
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "mcp_oauth_relay")
    if owner_denied is not None:
        return owner_denied
    try:
        body = await request.json()
    except Exception:
        return _bad_request("invalid JSON", "invalid_json")
    if not isinstance(body, dict):
        return _bad_request("request body must be an object", "invalid_request_body")

    # The relay only DELIVERS an already-minted authorization code to the
    # loopback listener that minted it; it never mints one. That listener and its
    # PKCE verifier belong to a specific pending kiro-cli OAuth flow regardless of
    # whether the server is a curated Connections provider or a user-added /
    # self-hosted one. So relay membership is
    # NOT gated on the Connections registry — every safety property here is
    # provider-independent: the return address must target the gateway's own
    # loopback listener (_validated_loopback_return_address), and a port nothing is
    # bound to is reported as a spent approval (_NoListener). The name is
    # validated with the SAME shape user-added servers pass at add time
    # (_is_valid_mcp_name: bounded length, safe charset, traversal rejected) so a
    # server the add path accepted — `myServer`, `@org/tools` — can also relay,
    # while staying a safe, bounded SEL audit label rather than
    # attacker-controlled log content. The registry-slug shape stays on the MINT
    # path only (_requested_provider). This is deliberately distinct from
    # generalising the MINT to uncurated URLs, which is a separate parked
    # decision and untouched here.
    server = body.get("server")
    if not isinstance(server, str) or not _is_valid_mcp_name(server):
        return _bad_request("invalid server", "invalid_server")
    callback = _validated_loopback_return_address(body.get("redirect_url"))
    if callback is None:
        _log_relay_outcome(server, "refused the pasted return address")
        return _bad_request(
            "invalid loopback return address",
            "invalid_loopback_return_address",
        )

    try:
        callback_status = await _relay_loopback_callback(callback)
    except _NoListener as absent:
        # Nothing is bound to that port. The listener and the PKCE verifier are
        # created by the process that minted the authorize URL and die with it, so
        # its absence proves the code can no longer be redeemed BY ANYONE -- a
        # fresh listener on the same port never saw the verifier. Answering with
        # the delivery-failure message below would blame the paste for an
        # approval that is simply spent. The addresses tried are logged, so a
        # dial to the wrong address family can be told apart from a spent one.
        _log_relay_outcome(server, f"no local callback listener on {absent} (approval spent)")
        sel().log_api_access(
            caller="dashboard",
            operation="mcp_oauth_callback_relay",
            outcome="denied",
            resources=server,
        )
        return _approval_superseded(
            "the approval this return address belongs to is no longer live",
            "approval_superseded",
        )
    except (asyncio.TimeoutError, OSError, ValueError) as exc:
        _log_relay_outcome(server, f"local callback unreachable ({type(exc).__name__})")
        sel().log_api_access(
            caller="dashboard",
            operation="mcp_oauth_callback_relay",
            outcome="failed",
            resources=server,
        )
        return _bad_gateway(
            "the local OAuth callback did not accept the return address",
            "oauth_callback_unreachable",
        )

    if callback_status >= 400:
        _log_relay_outcome(server, "local callback rejected the return address", callback_status)
        sel().log_api_access(
            caller="dashboard",
            operation="mcp_oauth_callback_relay",
            outcome="failed",
            resources=server,
        )
        return _bad_gateway(
            "the local OAuth callback rejected the return address",
            "oauth_callback_rejected",
        )

    _log_relay_outcome(server, "delivered", callback_status)
    sel().log_api_access(
        caller="dashboard",
        operation="mcp_oauth_callback_relay",
        outcome="completed",
        resources=server,
    )
    return web.json_response({"ok": True})


# ── On-demand approval-URL mint ──
#
# Connect asks for a URL instead of waiting for one. The engine lives in
# kiro_crew.connections.mint; these two handlers are its HTTP surface, and the
# GET is the card's authoritative feed for a card-initiated mint.

# Fire-and-forget mint tasks, held so the loop cannot collect one mid-flight.
_mint_tasks: set[asyncio.Task] = set()

# The same keepalive for the premint activation, kept separate so a page open cannot
# be mistaken for a card-initiated mint when either set is inspected.
_premint_tasks: set[asyncio.Task] = set()
#: The ``grantSurviving`` label for a KAS saved sign-in a Disconnect could not remove.
_KAS_SIGN_IN_LABEL = "kas_saved_sign_in"

#: The ``grantSurviving`` label for a stored access token a Disconnect could not remove.
_ACCESS_TOKEN_LABEL = "access_token"

#: SEL read-id for the grant observation the premint endpoint acts on. Distinct from
#: the mint engine's and the status module's ids so the trail says which surface
#: looked; registered in ``hooks._AUDIT_ONLY_READ_IDS``, which fail-closes on an
#: unregistered id and would record nothing.
_GRANT_PRESENCE_READ_ID = "connections_premint.oauth_grant_presence"


def _requested_provider(slug: str) -> Provider | None:
    """The registry provider ``slug`` names, or None."""
    if not slug or len(slug) > 64 or not _SERVER_SLUG_RE.fullmatch(slug):
        return None
    provider = get_provider(slug)
    if provider is None or not provider.get("mcp_url"):
        return None
    return provider


def _configured_remote_server(name: object) -> dict[str, Any] | None:
    """The owner-added remote MCP server ``name`` names, or None.

    A server the owner added outside the Connections registry can be signed in
    to from the dashboard on the same mint engine. The caller supplies only a
    name. The URL the mint connects to is read from the main agent spec, which
    is the entry every session already starts, and it must equal the URL the
    owner recorded for that name when adding it from the dashboard
    (:mod:`kiro_crew.connections.owner_servers`). That record lives in the sealed
    ``config.json``, so a server an agent or a session added, or an owner entry
    an agent re-pointed, has no matching record and is refused. A name that is
    also a registry slug is refused so the two paths never share a mint row
    under different URLs, and a name that ``mcp_server_alias`` would rewrite is
    refused because the mint matches the engine's challenge by the spec key.

    Returns ``{"slug": name, "mcp_url": url, "entry": entry}`` for a mint, where
    ``entry`` is a copy of the validated spec entry the mint is pinned to, or
    None when the name
    is malformed, unknown, local (no http(s) ``url``), not owner-recorded, or a
    file it reads is unreadable.
    """
    from kiro_crew import agent as _agent
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_files import AGENT_FILENAME
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections.owner_servers import (
        is_owner_server,
        is_signable_name,
        remote_url,
    )

    if not isinstance(name, str) or not _is_valid_mcp_name(name):
        return None

    spec = _read_agent_spec(
        _agent.kiro_agents_dir_path() / AGENT_FILENAME,
        operation="connections_mint",
        source="dashboard",
    )
    if not isinstance(spec, dict):
        return None
    servers = spec.get("mcpServers")
    entry = servers.get(name) if isinstance(servers, dict) else None
    url = remote_url(entry)
    if url is None or not isinstance(entry, dict) or not is_signable_name(name, entry):
        return None
    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- an unreadable record proves nothing; refuse
        return None
    if not is_owner_server(config, name, entry):
        return None
    return {"slug": name, "mcp_url": url, "entry": dict(entry)}


async def _mint_request(
    request: web.Request,
) -> tuple[dict, Provider] | web.Response:
    """The JSON body and its registry provider, or the error response to return.

    Registry membership is the bound on what a caller can make the gateway act on:
    a mint starts a kiro-cli process and a disconnect deletes stored grant
    artifacts, so the slug has to resolve to a provider we ship rather than to
    arbitrary caller-supplied text. Shared by every provider-scoped endpoint so
    that bound is enforced in one place. Visibility is checked by the callers that
    start work (Mint, Test), not here, so Cancel and Disconnect still reach a
    hidden provider.
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — malformed body is a client error, not a fault
        return _bad_request("body must be JSON", "invalid_body")
    if not isinstance(body, dict):
        return _bad_request("body must be a JSON object", "invalid_body")
    slug = str(body.get("slug") or "").strip().lower()
    provider = _requested_provider(slug)
    if provider is None:
        return _bad_request("unknown provider", "unknown_provider")
    return body, provider


async def _configured_mint_request(
    request: web.Request,
) -> dict[str, Any] | web.Response | None:
    """The configured server a mint body names under ``server``, if it names one.

    None means the body carries no ``server`` field and the registry path
    applies. A ``server`` that does not resolve to an owner-configured remote
    server is a 400, never a fall-through to the registry: the caller asked for
    a specific server and must not be handed a different one.
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — malformed body is a client error, not a fault
        return _bad_request("body must be JSON", "invalid_body")
    if not isinstance(body, dict) or "server" not in body:
        return None
    server = await asyncio.to_thread(_configured_remote_server, body.get("server"))
    if server is None:
        return _bad_request("unknown server", "unknown_server")
    return server


async def _start_cold_mint(
    slug: str, mcp_url: str, resource: str, pinned: dict[str, Any] | None = None
) -> web.Response:
    """Reserve ``slug``'s mint row, schedule the mint, and answer with its token.

    The one cold-start path for both mint forms. The row is reserved BEFORE
    responding: the response names a row the caller polls immediately, so the
    row has to be visible first. Allocating only a token here would leave the
    previous (possibly terminal) row answering that poll, and the card would
    read it as the verdict on this attempt. ``resource`` is the SEL label, and
    ``pinned`` the validated entry an owner-added server mints with. The
    mint engine is imported here rather than at module scope so the gateway boot
    path never loads it.
    """
    from kiro_crew.connections.mint import _dispose_mint, reserve_mint_row, start_oauth_mint
    from kiro_crew.dashboard.mcp_banner_dedupe import note_mcp_sign_in_retry

    # A sign-in the user started here is a retry: a chat that stopped repeating
    # this server's unchanged rejection banner shows the next one again.
    note_mcp_sign_in_retry(slug)
    token, prior = await reserve_mint_row(slug)
    try:
        task = asyncio.create_task(
            start_oauth_mint(slug, mcp_url, token, prior)
            if pinned is None
            else start_oauth_mint(slug, mcp_url, token, prior, pinned)
        )
    except BaseException:
        # The flow owns the displaced row once it starts; if it never starts,
        # nothing else will ever release that row's process and spec.
        if prior is not None:
            await _dispose_mint(prior)
        raise
    _mint_tasks.add(task)
    task.add_done_callback(_mint_tasks.discard)

    # A bare enqueue (plus the writer thread's one-time start on the process's
    # first log()): the construction cost of a process's FIRST sel() is paid once
    # at gateway startup instead (sel.warm_sel_singleton).
    sel().log_api_access(
        caller="dashboard",
        operation="connections_mint",
        outcome="started",
        resources=resource,
    )
    return web.json_response({"ok": True, "slug": slug, "state": "minting", "token": token})


async def api_connections_mint(request: web.Request) -> web.Response:
    """POST /api/connections/mint — start minting a provider's approval URL.

    Returns as soon as the mint is scheduled. The URL is not ready yet: the
    caller polls :func:`api_connections_mint_state` for it.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "connections_mint")
    if owner_denied is not None:
        return owner_denied
    configured = await _configured_mint_request(request)
    if isinstance(configured, web.Response):
        return configured
    if configured is not None:
        from kiro_crew.dashboard.handlers.connections_custom_oauth import crew_sign_in

        crew = await crew_sign_in(request, configured, _open_project_dirs(request.app.get("state")))
        if crew is not None:
            return crew
        # An owner-configured server has no pre-registered OAuth app to check
        # and no premint row to adopt, so it goes straight to the cold path.
        name = configured["slug"]
        return await _start_cold_mint(
            name, configured["mcp_url"], f"server:{name}", configured["entry"]
        )
    parsed = await _mint_request(request)
    if isinstance(parsed, web.Response):
        return parsed
    _body, provider = parsed
    if not is_visible(provider):
        return _bad_request("unknown provider", "unknown_provider")
    slug = str(provider["slug"])

    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.connect_rollback import begin as begin_connect
    from kiro_crew.connections.oauth_clients import keeps_user_client

    begin_connect(slug)
    crew_owned = await asyncio.to_thread(crew_oauth.owns, slug)
    if keeps_user_client(slug) and not crew_owned:
        # This provider's client never leaves the vault, so only Crew's own sign-in
        # can present it. kiro-cli would start with no client and fail at the
        # vendor; the card is already rendering the instruction instead of Connect.
        return _conflict(
            "this provider connects only through Kiro Crew's own sign-in",
            "crew_sign_in_required",
            slug=slug,
        )

    # A pre-registered provider (registry ``auth.mode``) has nothing to mint
    # against until the operator has entered a usable client: kiro-cli would only
    # come back with the vendor's "unknown client" error, which no user can act on,
    # and the card is already rendering the instruction instead of Connect. Refuse
    # here too so a stale tab or a hand-built request cannot start that process.
    if not await asyncio.to_thread(_oauth_client_configured, provider):
        return _conflict(
            await asyncio.to_thread(_client_not_configured_error, provider),
            "client_not_configured",
            slug=slug,
        )

    if crew_owned:
        # ``dashboard.feature_previews.crew_oauth``: the gateway runs the sign-in itself and keeps
        # the tokens in the vault; the card polls the same mint row as before. An
        # entry routing keeps native (its own credential header) mints natively.
        token = await crew_oauth.start_mint_row(slug, _open_project_dirs(request.app.get("state")))
        return web.json_response({"ok": True, "slug": slug, "state": "minting", "token": token})

    # Function-local by DESIGN, not for a cycle: this handlers package is imported
    # on the gateway boot path, and the warm engine drags in the ACP runtime and
    # the MCP inventory. Keeping it here is what stops a gateway start paying for
    # a subsystem most requests never touch, and
    # test_the_handlers_package_does_not_import_the_mint_engine (and its warm twin)
    # enforce it in a subprocess -- hoisting either to module scope turns them red.
    from kiro_crew.connections.warm import adopt_shared_mint

    if await asyncio.to_thread(_connect_signs_in_on_kas, slug):
        # A warm URL was minted by kiro-cli, whose grant a KAS chat never reads; the
        # cold path signs in on the KAS engine instead (``connections.mint_kas``).
        # The same rule the cold path applies, read after the card wrote the entry.
        return await _start_cold_mint(slug, str(provider["mcp_url"]), f"provider:{slug}")

    # ADOPTION FIRST, because the alternative is throwing the answer away. The premint
    # sweep may already hold this provider's approval URL, and ``reserve_mint_row``
    # below pops whatever row is at the slug -- so reserving first disposed the very
    # URL this click existed to serve and then paid a ~7.5s cold spawn to re-mint it.
    # A refusal (nothing warmed, a dead holder, another tab got there first) falls
    # through to that cold path, which stays correct and stays the only path for a
    # provider warming never covered.
    adopted = await adopt_shared_mint(slug, str(provider["mcp_url"]))
    if adopted is not None:
        from kiro_crew.dashboard.mcp_banner_dedupe import note_mcp_sign_in_retry

        # A retry, like the cold path's (see _start_cold_mint).
        note_mcp_sign_in_retry(slug)
        # ONE event, outcome ``ok``: unlike the cold path below, this request both
        # starts and finishes here, so a ``started`` with no completion would leave the
        # audit trail showing a mint that never ended. A bare enqueue — SEL is
        # warmed at gateway startup (sel.warm_sel_singleton).
        sel().log_api_access(
            caller="dashboard",
            operation="connections_mint",
            outcome="ok",
            resources=f"provider:{slug} reason=adopted_warm_mint",
        )
        # ``waiting`` rather than ``minting``: the URL exists already. The card polls
        # the mint state either way, and that poll now finds it on the first read.
        return web.json_response({"ok": True, "slug": slug, "state": "waiting", "token": adopted})

    return await _start_cold_mint(slug, str(provider["mcp_url"]), f"provider:{slug}")


async def api_connections_oauth_callback(request: web.Request) -> web.Response:
    """GET /api/connections/oauth/callback — a vendor's redirect to a DCR sign-in.

    Served without a dashboard token (``token_auth_paths.CREW_OAUTH_CALLBACK_PATH``);
    the pending ``state`` is the admission (``crew_oauth_dcr.gateway_callback``).
    """
    from kiro_crew.connections.crew_oauth_dcr import gateway_callback

    return await gateway_callback(request)


async def api_connections_mint_state(request: web.Request) -> web.Response:
    """GET /api/connections/mint?slug=… — this provider's mint state and URL.

    ``idle`` means no mint exists for the provider, which is distinct from a mint
    that ran and produced nothing: the card treats it as "nothing pending" rather
    than as a failure.

    Owner-gated like the POST: the view carries the row ``token`` and the consent
    ``oauth_url``, which completes a machine-wide grant (``pending_mint_for``).
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "connections_mint_state")
    if owner_denied is not None:
        return owner_denied
    slug = str(request.query.get("slug") or "").strip().lower()
    if "server" in request.query:
        # An owner-configured server's row is keyed by its exact name; the
        # registry's lowercase slug rule does not apply to it.
        server = await asyncio.to_thread(_configured_remote_server, request.query["server"])
        if server is None:
            return _bad_request("unknown server", "unknown_server")
        slug = server["slug"]
    elif _requested_provider(slug) is None:
        return _bad_request("unknown provider", "unknown_provider")

    # Function-local for the same reason as the POST above: the boot path must not
    # carry the mint engine, and the subprocess guard test enforces it.
    from kiro_crew.connections.connect_rollback import undo_refused_connects
    from kiro_crew.connections.mint import expire_dead_holder, pending_mint_for

    # Commit the dead-holder verdict before reporting it, so the row the abandon
    # fence sees matches the state this response hands the card.
    await expire_dead_holder(slug)
    # And take out the entry of a first Connect the provider refused: the refusal
    # below ends the card's wait, so nothing would remove it after that.
    await undo_refused_connects()
    view = pending_mint_for(slug)
    if view is None:
        return web.json_response({"slug": slug, "state": "idle"})
    payload: dict[str, object] = {"slug": slug, "state": view.get("state", "minting")}
    if view.get("token"):
        payload["token"] = view["token"]
    if view.get("oauth_url"):
        payload["oauth_url"] = view["oauth_url"]
    if view.get("reason"):
        payload["reason"] = view["reason"]
    if view.get("rejected_endpoint"):
        # Rides only beside reason == "mint_url_rejected". Already reduced to a
        # copy-ready host+path by security.sanitized_oauth_endpoint_display
        # (query, fragment, port and userinfo never reach the view), so it is
        # safe to cross the wire; the card renders it in place of the unnamed
        # rejection message.
        payload["rejected_endpoint"] = view["rejected_endpoint"]
    if view.get("port"):
        payload["port"] = view["port"]
    if view.get("config_file"):
        payload["config_file"] = view["config_file"]
    if view.get("not_saved"):
        # A ``granted`` sign-in the KAS engine keeps in memory only; the card
        # says it was not saved.
        payload["not_saved"] = True
    return web.json_response(payload)


async def api_connections_status(request: web.Request) -> web.Response:
    """GET /api/connections/status — authorization verdict per visible provider.

    Reports whether kiro-cli holds a grant (``grantPresent``) and the persisted
    first-connect time (``connectedSince``) for each visible provider. It does
    NOT probe endpoint reachability -- that stays with ``/api/mcp`` -- and it
    never owns approval-URL minting, which remains the mint endpoints' job. It is
    the authorization axis the card is otherwise blind to: a provider authorized
    outside the dashboard, and one never authorized, both answer the reachability
    probe with the same 401, and only a grant presence check tells them apart.
    """
    # Function-local for the same reason as the mint handlers below: the gateway
    # imports this package at boot, and status collection reaches the mint engine
    # for grant presence -- test_the_handlers_package_does_not_import_the_mint_engine
    # keeps that engine off the boot path.
    from kiro_crew.connections.connect_rollback import undo_refused_connects
    from kiro_crew.connections.status import _STATUS_SCHEMA_VERSION, collect_connection_statuses
    from kiro_crew.connections.warm import expire_dead_mints

    # Withdraw shared rows whose minting process is gone BEFORE the statuses are
    # read, so a card cannot be served an approval URL nothing can redeem. Keyed on
    # the fact rather than a cause, which is what covers a process that went away by
    # a route no expiry path anticipated; cheap enough to run per request because
    # liveness is a returncode read, not I/O.
    await expire_dead_mints()
    await undo_refused_connects()
    statuses = await collect_connection_statuses(_open_project_dirs(request.app.get("state")))
    return web.json_response({"schema_version": _STATUS_SCHEMA_VERSION, "connections": statuses})


#: The slug currently running a Connections Test, or ``None`` when the endpoint
#: is idle. Each click spawns its own promptless kiro-cli ACP session
#: (``test_connection_tools``, ~10-100s), and two running together both contend
#: for host resources and -- because the frontend tracked only one global busy
#: slot -- made a second click's spinner silently replace the first card's,
#: reading as a cancelled test that had actually completed (its SEL record
#: still shows the earlier finish). This guard makes running two at once
#: impossible on the server regardless of what any client renders.
#:
#: Guarded by :data:`_TEST_SLUG_GUARD`, a :class:`LoopBoundLock`, rather than a
#: bare check-then-set: two POSTs handled back-to-back on the loop can each run
#: up to the read of this variable before either writes it, so an unguarded
#: "if None: set it" has a window where both readers see ``None`` and both
#: proceed. The guard's own acquire never blocks a caller's request in a way
#: that would turn a refusal into a queued wait -- read-and-write below is a
#: synchronous critical section with no ``await`` inside it, so once acquired
#: it commits its verdict (proceed or refuse) before yielding the loop at all.
_testing_slug: str | None = None
_TEST_SLUG_GUARD = LoopBoundLock()


def _conflict(error: str, code: str, *, slug: str) -> web.Response:
    return web.json_response({"error": error, "code": code, "slug": slug}, status=409)


async def api_connections_test(request: web.Request) -> web.Response:
    """POST /api/connections/test — enumerate this provider through kiro-cli.

    The dedicated ACP session is promptless: kiro-cli authenticates the remote
    server, performs its MCP ``tools/list``, and reports the final agent-exposed
    tools through native structured commands. The endpoint never receives token
    material and never invokes a provider tool.

    Single-flight (:data:`_testing_slug`): a POST arriving while another test is
    already running -- for the same provider or a different one -- is refused
    immediately with 409 ``test_in_flight`` naming the slug currently running,
    rather than starting a second concurrent kiro-cli session or queuing behind
    the first.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "connections_test")
    if owner_denied is not None:
        return owner_denied
    parsed = await _mint_request(request)
    if isinstance(parsed, web.Response):
        return parsed
    _body, provider = parsed
    if not is_visible(provider):
        return _bad_request("unknown provider", "unknown_provider")
    slug = str(provider["slug"])
    if await asyncio.to_thread(_routed_through_crew_oauth, slug):
        # Test enumerates through kiro-cli's own grant, which a Crew-held sign-in
        # does not create; a KAS chat is where this Connection is used.
        return _conflict(
            "Kiro Crew holds this sign-in; try the Connection from a chat instead",
            "crew_oauth_test_unsupported",
            slug=slug,
        )
    if await asyncio.to_thread(_signs_in_on_kas, slug):
        # The same for a Connect that saves its sign-in in Crew's grant vault for
        # KAS chats: it leaves kiro-cli no grant to test with.
        return _conflict(
            "Kiro Crew holds this sign-in; try the Connection from a chat instead",
            "kas_sign_in_test_unsupported",
            slug=slug,
        )

    global _testing_slug
    async with _TEST_SLUG_GUARD:
        # No `await` between the read and the write: on one event loop this is
        # the whole critical section, so no other coroutine can observe
        # `_testing_slug` between them regardless of the lock -- the lock
        # exists for the OTHER event loop a LoopBoundLock covers (a gateway
        # restart-in-process, or two independent test loops in one process),
        # never to make this caller wait for one already running.
        if _testing_slug is not None:
            return _conflict(
                f"a connection test for {_testing_slug} is already running",
                "test_in_flight",
                slug=_testing_slug,
            )
        _testing_slug = slug

    try:
        # Function-local by design: the handlers package is imported at
        # gateway boot, while this path imports the ACP client and should be
        # paid only when the owner explicitly clicks Test.
        from kiro_crew.connections.tool_test import test_connection_tools

        return web.json_response(await test_connection_tools(provider))
    finally:
        _testing_slug = None


async def api_connections_cancel(request: web.Request) -> web.Response:
    """POST /api/connections/cancel — dispose a provider's in-flight mint.

    Body: ``{"slug": "<provider>", "token"?: "<row token>"}``. Releases the mint
    process, its loopback listener and its ephemeral spec so a Connect the user
    abandoned does not hold them until the TTL expires. It deliberately does NOT
    remove the MCP config entry: the card owns that decision, because a cancelled
    NEW connect uninstalls the entry it just created while a cancelled reconnect
    keeps the working connection. Idempotent -- cancelling a provider with no
    live mint answers ``dropped=false``.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "connections_cancel")
    if owner_denied is not None:
        return owner_denied
    parsed = await _mint_request(request)
    if isinstance(parsed, web.Response):
        return parsed
    body, provider = parsed
    slug = str(provider["slug"])
    raw_token = body.get("token")
    # Only an ABSENT token (or JSON null, its wire spelling) means "cancel
    # whatever row is current". A token that is present but empty or non-string
    # is a malformed request, not a privilege: coercing it to None would let a
    # caller that failed to echo its row token dispose another tab's mint.
    if raw_token is not None and (not isinstance(raw_token, str) or not raw_token):
        return _bad_request("token must be a non-empty string when provided", "invalid_token")
    token = raw_token

    # Function-local, same boot-path reason as the mint handlers.
    from kiro_crew.connections.mint import cancel_mint

    dropped = await cancel_mint(slug, token)

    # A bare enqueue: SEL is warmed at gateway startup (sel.warm_sel_singleton),
    # so no per-site thread hop is needed.
    sel().log_api_access(
        caller="dashboard",
        operation="connections_cancel",
        outcome="ok",
        source="dashboard",
        resources=f"provider:{slug} dropped={dropped}",
    )
    return web.json_response({"ok": True, "slug": slug, "dropped": dropped})


def _routed_through_crew_oauth(slug: str) -> bool:
    """Whether projection puts *slug*'s configured entry on Crew's sign-in. Blocking."""
    from kiro_crew.connections import crew_oauth

    return crew_oauth.configured_entry_routed(slug) is True


def _signs_in_on_kas(slug: str) -> bool:
    """Whether *slug*'s Connect saves its sign-in for KAS chats (``connections.mint_kas``). Blocking.

    Function-local import, for the boot-path reason the mint handlers give.
    """
    from kiro_crew.connections.mint_kas import kas_sign_in_entry

    return kas_sign_in_entry(slug) is not None


def _connect_signs_in_on_kas(slug: str) -> bool:
    """Whether *slug*'s Connect runs on the KAS engine, saved or not (``connections.mint_kas``). Blocking.

    Function-local import, for the boot-path reason the mint handlers give.
    """
    from kiro_crew.connections.mint_kas import kas_connect_entry

    return kas_connect_entry(slug) is not None


def _open_project_dirs(state: Any) -> tuple[Path, ...]:
    """Every project directory an open chat slot is bound to.

    The UNION over the slot registry, deliberately WIDER than
    :func:`_shared.active_project_dir`: that resolver fails closed to ``None``
    when two slots name different projects, which is right for a settings page
    that must write somewhere defensible and exactly wrong here, where ``None``
    would read as "no project agent specs exist" -- the reading that deletes a
    live grant. A census needs every directory that could hold a sharer, and its
    own answer is already the resolver's superset.

    Pure in-memory reads (``_ChatSlot.project``, with ``project_dir`` accepted for
    slot-like objects that expose that name), so this is safe on the event loop;
    the directory scans it feeds happen on a worker thread.

    RESIDUAL: a project with no open chat slot is not enumerated, so its specs
    stay invisible. Slot state is what the dashboard actually knows about the
    checkouts kiro-cli runs in; widening to ``recent_projects.json`` would scan
    directories the user may have moved on from.
    """
    from kiro_crew.dashboard.handlers._shared import _slot_project

    found: dict[str, Path] = {}
    for slot in list((getattr(state, "_slots", None) or {}).values()):
        project = _slot_project(slot)
        if project is not None:
            found.setdefault(str(project), project)
    return tuple(found.values())


async def api_connections_disconnect(request: web.Request) -> web.Response:
    """POST /api/connections/disconnect — undo a connection on this machine.

    Works from every state a card can be in, a sign-in that failed or was never
    finished included: nothing here asks whether the connection ever worked.

    Body: ``{"slug": "<registry provider>"}``. Three local things: any in-flight
    mint is torn down, then -- in ONE locked transaction -- the MCP entry is
    removed from the scopes that configure this provider and the runtime's stored
    grant artifacts are unlinked. A sign-in saved for KAS chats in Crew's grant
    vault is removed inside that transaction, unless another entry still reads it.
    A card connected with an access token loses the stored token as well.

    Deleting the artifacts is the whole point of this endpoint. Removing the config
    entry alone leaves a usable refresh token on disk, so a later reconnect resumes
    that grant silently instead of asking for consent -- while the card has already
    told the user this machine's connection was gone.

    What it deliberately does NOT do is revoke at the provider. Nothing here can;
    only the provider can. So the response never claims the upstream grant is dead,
    and the card keeps sending the user to the provider's revoke page as well.

    ``grantRemoved`` and ``grantSurviving`` are separate answers on purpose: the
    artifacts are a pair, and "the token went" is not the same fact as "the grant is
    gone". The caller is told which one happened instead of inferring it from a
    delete loop's own optimism, and the audit outcome is ``partial`` when anything
    survived. ``grantCensusIncomplete`` says WHY a grant was kept when no sharer is
    named: a source the ownership decision needed could not be read.
    """
    # Owner-only, BEFORE any parse or destructive act: this endpoint deletes
    # machine-global config and OAuth artifacts, the same server-side boundary
    # every mutating agents route enforces. Non-owner dashboard subjects are
    # real (presigned links), and the token middleware only authenticates.
    # Function-local import: same boot-path reason as the mint handlers below.
    from kiro_crew.dashboard.handlers.agents import _require_owner

    denied = await _require_owner(request, "connections.disconnect")
    if denied is not None:
        return denied
    # The sign-in is kept for a project an open chat still works in.
    from kiro_crew.dashboard.slot_ownership import hold_for_every_chat

    if (held := await hold_for_every_chat(request)) is not None:
        return held

    parsed = await _mint_request(request)
    if isinstance(parsed, web.Response):
        return parsed
    _body, provider = parsed
    slug = str(provider["slug"])
    mcp_url = str(provider["mcp_url"])

    # Function-local, same boot-path reason as the mint handlers.
    from kiro_crew.connections.mint import cancel_mint
    from kiro_crew.mcp_grant import surviving_grant_artifacts

    # A pending mint for this provider is now moot, and leaving it live would let
    # a grant arrive moments after the user asked for the connection to be gone.
    await cancel_mint(slug, None)
    # Read from slot state BEFORE the transaction and handed in, so the census and
    # the purge judge one snapshot of which checkouts are open rather than two.
    scope = await remove_provider_entry(slug, mcp_url, _open_project_dirs(request.app.get("state")))
    from kiro_crew.connections import crew_oauth

    crew_result: dict[str, bool] | None = None
    # With the flag on, always. With it off, only a pair the vault confirms is
    # there (one stored while it was on): an unreadable vault is not a Crew pair,
    # so a flag-off Disconnect answers exactly as on main.
    if await asyncio.to_thread(crew_oauth.manages, slug) or (
        await asyncio.to_thread(crew_oauth.holds_grant, slug) is True
    ):
        # Crew holds one grant per provider. Disconnect revokes it upstream and
        # deletes the vault entry; a Google card whose upstream grant another held
        # Google card shares (same client) only deletes its entry. Live
        # bridges stay registered: with no stored pair the proxy answers each call
        # "reconnect it" (409) and sends nothing upstream, and a later Connect
        # makes the same bridges work again. The native-artifact census above
        # governs only the runtime's own grant.
        try:
            crew_result = await crew_oauth.disconnect(slug)
        except Exception as exc:  # noqa: BLE001 -- reported, never silently skipped
            logger.warning("Crew-held grant cleanup failed for %s (%s)", slug, type(exc).__name__)
            crew_result = {"removed": False, "revoked": False, "failed": True}
            # The pair may still be stored: fail closed and cut every live bridge.
            from kiro_crew.connections import crew_oauth_proxy

            crew_oauth_proxy.drop_slug(slug)
    removed = scope.grant_removed
    # Asked rather than inferred from ``removed``: a survivor is what decides
    # whether this Disconnect actually held. Read outside the lock on purpose --
    # it changes nothing, and an entry appearing now does not make a pair that is
    # already gone come back.
    surviving = []
    for grant_url in scope.attempted_urls:
        for label in await asyncio.to_thread(surviving_grant_artifacts, grant_url):
            if label not in surviving:
                surviving.append(label)
    # A Connect made while chats ran on KAS, with sign-ins saved, put its sign-in in
    # Crew's grant vault, which the card reads beside kiro-cli's cache. Removed inside the lock
    # by the same census (only the urls no surviving entry reads); reported here.
    kas_removed = scope.kas_sign_ins_removed
    if scope.kas_sign_ins_unproven and _KAS_SIGN_IN_LABEL not in surviving:
        surviving.append(_KAS_SIGN_IN_LABEL)

    # A card connected with an access token: its entry went above, so nothing reads
    # the token any more.
    from kiro_crew.connections.access_token import forget_access_token

    token_removed = False
    try:
        token_removed = await forget_access_token(slug)
    except Exception as exc:  # noqa: BLE001 -- reported as a survivor, never skipped
        logger.warning("PAT cleanup failed for %s (%s)", slug, type(exc).__name__)
        surviving.append(_ACCESS_TOKEN_LABEL)
    if token_removed or _ACCESS_TOKEN_LABEL in surviving:
        # An open chat's engine still sends the token it started with.
        from kiro_crew.dashboard.handlers.connections_access_token import drop_from_open_chats

        await drop_from_open_chats(request)

    # A bare enqueue: SEL is warmed at gateway startup (sel.warm_sel_singleton).
    sel().log_api_access(
        caller="dashboard",
        operation="connections_disconnect",
        # No `or grant_shared_with` escape: only ATTEMPTED pairs are re-stat'd,
        # so a survivor is always a failed unlink rather than a deliberate keep
        # that needs excusing.
        outcome="partial" if surviving or (crew_result or {}).get("failed") else "ok",
        source="dashboard",
        resources=(
            f"provider:{slug} artifacts_removed={len(removed)} "
            f"kas_sign_ins_removed={kas_removed} access_token_removed={token_removed} "
            f"surviving={len(surviving)} entry_removed={scope.entry_removed} "
            f"grant_shared={len(scope.grant_shared_with)} "
            f"census_incomplete={scope.census_incomplete}"
        ),
    )
    if crew_result is not None and crew_result.get("failed"):
        # Everything else is done; the Crew-held sign-in may still be stored and
        # live upstream, so the card must show a failure, not a disconnect.
        return web.json_response(
            {
                "error": "Kiro Crew could not remove its stored sign-in. Try Disconnect again.",
                "code": "crew_cleanup_failed",
                "slug": slug,
                "entryRemoved": scope.entry_removed,
            },
            status=502,
        )
    from kiro_crew.apps import permissions_waiting_note

    # The bell may ask for an approval that needed this sign-in.
    await permissions_waiting_note.settle(request.app.get("state"))
    crew_held = crew_result is not None and bool(crew_result.get("removed"))
    # The native census is hidden only while Crew owns this Connection, as on the
    # card; a pair left over from a flag now off says nothing about the native grant.
    crew_custody = crew_held and await asyncio.to_thread(crew_oauth.owns, slug)
    return web.json_response(
        {
            "ok": True,
            "grantRemoved": bool(removed) or crew_held or kas_removed > 0 or token_removed,
            "grantSurviving": surviving,
            "entryRemoved": scope.entry_removed,
            "grantSharedWith": [] if crew_custody else list(scope.grant_shared_with),
            "grantCensusIncomplete": False if crew_custody else scope.census_incomplete,
            "grantCensusUnreadable": [] if crew_custody else list(scope.census_unreadable),
            "agentSpecRewritten": scope.agent_spec_rewritten,
            **(
                {}
                if crew_result is None
                else {
                    "crewGrantRemoved": crew_result["removed"],
                    "upstreamRevoked": crew_result["revoked"],
                }
            ),
        }
    )


async def api_connections_premint(request: web.Request) -> web.Response:
    """POST /api/connections/premint — warm every mintable provider's URL in one activation.

    The page fires this once on mount, ahead of any click, so that a Connect
    serves a URL the warm table already holds instead of paying a cold spawn.
    Takes no body: what is mintable is a fact about the user's registry and grant
    state, never a caller's choice, and the bound on what may be spawned has to
    stay on this side of the wire.

    ``preminting`` names the providers warming was STARTED for, which is why the
    response can precede any of them holding a URL. Warming one provider costs
    seconds and the whole activation is a single shared process, so awaiting it
    would stall the page's first paint for the sake of a report the card already
    gets from its own mint feed. A slug reported here can still end up without a
    URL -- the activation snapshot is the engine's to compute -- so the card's
    verdict remains the mint state, not this list.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    # Owner-gated for the same reason as the mint POST: warming spawns a kiro-cli
    # process, so the caller has to be the owner rather than merely authenticated.
    owner_denied = await require_owner_dashboard_request(request, "connections_premint")
    if owner_denied is not None:
        return owner_denied

    # Function-local by DESIGN, not for a cycle: the handlers package is imported on
    # the gateway boot path, and the warm engine imports the cold mint at module
    # scope then adds the ACP runtime and the MCP inventory on top -- the heaviest
    # half of Connections. test_the_handlers_package_does_not_import_the_warm_engine
    # enforces it in a subprocess; hoisting this to module scope turns that red.
    from kiro_crew.connections.warm import _audited_mintable_providers, warm_mint_all

    # Off the loop: the scan reads the user's MCP config and stats kiro-cli's OAuth
    # artifact directory, either of which can sit on a network mount where a stat is
    # unbounded. warm_runtime's table_flow and rearms route the same call through a thread for
    # this reason, pinned by test/test_connections_warm_off_loop.py.
    candidates, audit_recorded = await asyncio.to_thread(_audited_mintable_providers)
    if candidates:
        from kiro_crew.connections.mint_kas import kiro_cli_sign_in_providers

        # A provider whose Connect signs in on the KAS engine is never adopted from
        # the warm table (see api_connections_mint), so warming it would only spawn
        # a kiro-cli process for a URL nobody can use.
        candidates = await asyncio.to_thread(kiro_cli_sign_in_providers, candidates)
    slugs = [str(provider["slug"]) for provider in candidates]
    if not slugs:
        # Nothing to warm: an activation with an empty claim set would spawn a
        # process, pay the fixed activation cost and hold nothing. Nothing was acted
        # on either, so the scan owes no audit -- see below.
        return web.json_response({"ok": True, "preminting": []})

    # The credential-store observation this endpoint ACTS on: the scan above stats
    # kiro-cli's OAuth artifacts per provider, and reaching this line means the answer
    # is about to spawn a warm activation. ONE event for the whole sweep, matching
    # ``connections.status``: a single scan pass yields N answers but exactly one act
    # decision, so per-candidate events would over-count one observation, and the
    # per-URL ``mcp_grant.grant_observed`` wrapper would additionally have to break the
    # scan's synchronous shape that warm.py pins with a drift guard.
    #
    # Off the loop because the entry point marks its events critical, which drains the
    # SEL queue synchronously -- the same reason the log_api_access calls here are
    # threaded. Best-effort, NOT fail-closed: the artifacts are stat-ed and never
    # opened, so no credential material crosses this boundary, and refusing to warm on
    # an SEL outage would make every Connect pay a cold spawn instead. An unaudited
    # boolean is the lesser failure, and it leaves a warning behind.
    if not audit_recorded:
        logger.warning(
            "grant-presence audit for the premint scan could not be recorded; "
            "proceeding unaudited"
        )

    # The candidates are PASSED rather than re-derived inside the engine, so the
    # claim set and this response come from one scan. Two independent scans can
    # disagree -- a consent completing between them drops a provider -- and the
    # response would then name a slug nothing ever claimed.
    task = asyncio.create_task(warm_mint_all(candidates))
    _premint_tasks.add(task)
    task.add_done_callback(_premint_tasks.discard)

    # A bare enqueue, same as api_connections_mint: the first-touch construction
    # is paid once at gateway startup (sel.warm_sel_singleton).
    sel().log_api_access(
        caller="dashboard",
        operation="connections_premint",
        outcome="started",
        resources=f"providers:{len(slugs)}",
    )
    return web.json_response({"ok": True, "preminting": slugs})


# ── Operator-registered OAuth clients (Settings → Connections & MCP) ─────────
#
# Three routes over one record per pre-registered provider. The record has two
# halves with different custody: the PUBLIC client id lives in ``config.json``
# and is echoed back; the client SECRET lives in the vault and is reported only
# as ``client_secret_set`` -- no route returns it, by the same rule the Secrets
# panel follows. Owner-only throughout: a client binds every future consent to
# an app somebody registered, which is a write the same trust boundary as the
# grant itself must own. Rationale and precedence: ``connections/oauth_clients``.

#: Serializes every OAuth-client MUTATION (PUT and DELETE, all slugs) across both
#: stores and the projection refresh. The record spans two stores with no shared
#: transaction, so two overlapping requests can interleave between the writes --
#: a DELETE deleting the secret a concurrent PUT just stored while the PUT still
#: reports success. One lock for all slugs rather than one per slug: these
#: mutations are rare operator actions, and a per-slug table is more machinery
#: than the contention warrants. A ``LoopBoundLock`` for the same reason as the
#: test guard below.
_OAUTH_CLIENT_MUTATION = LoopBoundLock()


def _oauth_client_views() -> list[dict]:
    """The dashboard record for every pre-registered provider. Worker-thread only."""
    from kiro_crew.config import config_dir
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections.oauth_clients import oauth_client_view
    from kiro_crew.connections.registry import get_preregistered_providers
    from kiro_crew.secrets import SecretVault

    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- unreadable config reads as "not configured"
        config = {}
    try:
        names = set(SecretVault(config_dir()).list_names())
    except Exception:  # noqa: BLE001 -- an unreadable vault must not take the tab down
        names = set()
    return [
        dict(oauth_client_view(provider, config=config, vault_names=names))
        for provider in get_preregistered_providers()
    ]


def _oauth_client_configured(provider: Provider) -> bool:
    """Whether ``provider`` can attempt an authorization right now. Worker-thread only.

    True for every DCR provider (nothing to configure). For a pre-registered one,
    the same predicate the status feed and the Settings card use, so the three
    surfaces cannot disagree about whether Connect is possible.
    """
    from kiro_crew.connections.registry import is_preregistered

    if not is_preregistered(provider):
        return True
    return bool(_read_oauth_client_view(provider).get("configured"))


def _client_not_configured_error(provider: Provider) -> str:
    """The mint refusal's text, naming each half of the OAuth app still missing so
    the operator knows which field to fill. Worker-thread only."""
    view = _read_oauth_client_view(provider)
    missing: list[str] = []
    if view["client_id"] is None:
        missing.append("Client ID")
    if view["confidential"] and not view["client_secret_set"]:
        missing.append("Client secret")
    error = "this provider needs an OAuth app configured under Settings → Connections & MCP"
    return f"{error} (missing: {' and '.join(missing)})" if missing else error


def _read_oauth_client_view(provider: Provider) -> dict[str, Any]:
    """``provider``'s dashboard record, read from config and vault now. Worker-thread only."""
    from kiro_crew.config import config_dir
    from kiro_crew.config.loader import read_config_for_update
    from kiro_crew.connections.oauth_clients import oauth_client_view
    from kiro_crew.secrets import SecretVault

    try:
        config = read_config_for_update()
    except Exception:  # noqa: BLE001 -- unreadable config reads as "not configured"
        config = {}
    try:
        names = set(SecretVault(config_dir()).list_names())
    except Exception:  # noqa: BLE001 -- an unreadable vault reads as "not configured"
        names = set()
    return dict(oauth_client_view(provider, config=config, vault_names=names))


async def _refresh_client_projections(slug: str) -> bool | None | Literal["composition_refused"]:
    """Bring every runtime projection of ``slug``'s client in line with the record.

    The vault and config.json are the source of truth; the emitted agent spec and
    any in-flight mint are PROJECTIONS of them, and a projection left standing
    after a rotate or a delete keeps authorizing with the credential the operator
    just retired. So, after every mutation: (1) withdraw the slug's in-flight
    mint, whose ephemeral spec was copied from the old record; (1b) strip the
    projected client from any source-scope copy of the entry, which the rebuild
    would otherwise merge straight back; (2) rebuild the agent spec so the next
    session reads the new client (or none).

    Returns True when every projection is refreshed, and None when the record and
    scopes are clean but the rebuild declined to write the spec (this instance may
    not write the shared agent home): the caller answers success, audits it, and
    says ``agent_spec_rewritten: false``, because that decline repeats on every
    call and a 500 would never clear. Returns False when the scope scrub or the
    spec rebuild failed. The caller reports that as an
    error rather than success: the RECORD is committed (and stays committed --
    reverting the source to match a stale projection would keep the retired
    credential authoritative, the opposite of what the operator asked), but a
    spec still carrying the old client is a fact the response must state so the
    operator retries or restarts rather than assuming the rotation took. The
    mint withdrawal is best-effort and logged; a mint that cannot be cancelled is
    a process the TTL reaps, not a projection that persists. Returns
    :data:`COMPOSITION_REFUSED` when the rebuild stopped on a
    ``PlatformCompositionError``: the same stale-projection failure, whose cause
    is this host's enterprise setup, so the response names governance.
    """
    from kiro_crew.connections.mint import cancel_mint

    try:
        await cancel_mint(slug)
    except Exception:  # noqa: BLE001 -- see docstring
        logger.warning(
            "cancel_mint failed after an OAuth client change for %s", slug, exc_info=True
        )
    # (1b) Source scopes are inputs to the rebuild, so a copy of the rendered
    # entry that a scope toggle once took (client included) would be merged
    # straight back into the new spec, defeating step (2). Strip the projected
    # keys from every scope first, under the MCP file lock the scope writers
    # use. Failure here is reported like a rebuild failure: the record is
    # committed, the projection is not known to be clean.
    try:

        async with _get_mcp_lock():
            await _offload_config_write(_scrub_preregistered_oauth_copies, slug)
    except Exception:  # noqa: BLE001 -- reported to the caller, see docstring
        logger.warning(
            "scrubbing scope copies failed after an OAuth client change for %s",
            slug,
            exc_info=True,
        )
        return False
    try:
        from kiro_crew.agent import rebuild_agent_config_reporting  # circular at module scope

        _spec_path, wrote = await asyncio.to_thread(rebuild_agent_config_reporting)
    except PlatformCompositionError:
        logger.error(COMPOSITION_REFUSED_LOG, "an OAuth client change", exc_info=True)
        return COMPOSITION_REFUSED
    except Exception:  # noqa: BLE001 -- reported to the caller, see docstring
        logger.warning("rebuild_agent_config failed after an OAuth client change", exc_info=True)
        return False
    if not wrote:
        logger.warning(
            "agent spec was not rewritten after an OAuth client change for %s: this instance "
            "may not write the shared agent home",
            slug,
        )
        return None
    return True


def _projection_stale_response(
    slug: str, current: dict | None, *, composition_refused: bool = False
) -> web.Response:
    """The response for a committed record whose agent-spec projection did not refresh."""
    error = (
        "the client was saved but the agent spec was not rewritten: this host's enterprise "
        "setup could not be built (governance); see the gateway log"
        if composition_refused
        else (
            "the client was saved but the agent spec could not be rebuilt; new sessions "
            "may still load the previous client until a rebuild succeeds"
        )
    )
    return web.json_response(
        {
            "ok": False,
            "error": error,
            "code": "projection_refresh_failed",
            "slug": slug,
            "client": current,
        },
        status=500,
    )


def _restorable_secret(vault: Any, name: str) -> Any:
    """The :class:`SecretValue` a failed mutation puts back, or ``None`` for none. Blocking.

    An entry that fails to decrypt has nothing to put back, so the write or
    delete replaces it, as the vault does for an unreadable typed item. A
    missing or wrong key still raises: one fault for every entry, which a write
    here must not bury.
    """
    from kiro_crew.secrets import SecretValue
    from kiro_crew.secrets.items import resolve_field

    found, _unreadable = vault.get_items_readable([name])
    if name not in found:
        return None
    item_type, value = found[name]
    return SecretValue(resolve_field(item_type, value.reveal(), None))


async def _rollback_secret(
    vault: Any, name: str, *, slug: str, written: str | None, previous: Any
) -> bool:
    """Undo THIS request's vault write, and only this request's.

    ``written`` is what the request stored (``None`` when it deleted), ``previous``
    the :class:`SecretValue` (or ``None``) that was there before. The entry is put
    back only if the vault still holds exactly ``written``: a Secrets-panel write
    or a second mutation that landed in between owns the current value, and an
    unconditional restore would replace that newer value with this request's
    stale snapshot. Returns whether a rollback happened. The log names the SLUG,
    never the vault entry or a value.
    """
    # A function of this module, so a secret-read audit row names this handler.
    current = await asyncio.to_thread(lambda: vault.get(name))
    current_value = current.reveal() if current is not None else None
    if current_value != written:
        logger.warning(
            "vault entry for %s changed underneath a failed OAuth client mutation; leaving it",
            slug,
        )
        return False
    if previous is None:
        await vault.delete(name)
    else:
        await vault.set(name, previous.reveal())
    return True


async def _write_oauth_client(
    slug: str, *, client_id: str | None, secret: str | None, clear: bool
) -> web.Response | None:
    """Persist one client record across its two stores; ``None`` on success.

    Two stores, one record. The secret goes FIRST and the id second, and a failed
    id write restores the secret to what it was: the vault is the half without a
    locked read-modify-write, so it is the one that can be put back exactly, and
    the alternative -- an id that landed next to a secret that did not -- is a
    pair the vendor will reject on every authorization until someone notices
    which half is stale. Callers hold :data:`_OAUTH_CLIENT_MUTATION`.
    """
    from kiro_crew.config import config_dir
    from kiro_crew.connections.oauth_clients import client_secret_name
    from kiro_crew.secrets import SecretVault

    vault = SecretVault(config_dir())
    name = client_secret_name(slug)
    previous_secret = None
    if secret is not None or clear:
        previous_secret = await asyncio.to_thread(_restorable_secret, vault, name)
        if secret is not None:
            await vault.set(name, secret)
        else:
            await vault.delete(name)

    if client_id is not None:
        from kiro_crew.config.loader import PendingEditBlocksSave, update_config_locked
        from kiro_crew.connections.oauth_clients import CONFIG_CLIENTS_KEY, CONFIG_ROOT_KEY
        from kiro_crew.dashboard.chat_utils import run_config_write

        def _write_client_id(cfg: dict) -> dict:
            root = cfg.get(CONFIG_ROOT_KEY)
            if not isinstance(root, dict):
                root = {}
                cfg[CONFIG_ROOT_KEY] = root
            clients = root.get(CONFIG_CLIENTS_KEY)
            if not isinstance(clients, dict):
                clients = {}
                root[CONFIG_CLIENTS_KEY] = clients
            record = clients.get(slug)
            if not isinstance(record, dict):
                record = {}
                clients[slug] = record
            record["client_id"] = client_id
            return cfg

        try:
            await run_config_write(update_config_locked, mutate=_write_client_id)
        except Exception as exc:
            if secret is not None or clear:
                # Put the secret back exactly as it was before this request, so
                # the stored pair is the pair that existed before, not a hybrid --
                # unless something else wrote the entry in between, in which case
                # that newer value is the one to keep.
                await _rollback_secret(
                    vault, name, slug=slug, written=secret, previous=previous_secret
                )
            if isinstance(exc, PendingEditBlocksSave):
                # A pending config.json change: the dashboard chain answers it 409.
                raise
            logger.warning("client_id write failed for %s; secret change rolled back", slug)
            return web.json_response(
                {"error": "could not write config.json", "code": "config_write_failed"},
                status=500,
            )
    return None


def _preregistered_provider(request: web.Request) -> Provider | web.Response:
    """The pre-registered provider named by ``{slug}``, or the error to return."""
    from kiro_crew.connections.registry import is_preregistered

    slug = str(request.match_info.get("slug") or "").strip().lower()
    provider = _requested_provider(slug)
    if provider is None or not is_preregistered(provider):
        return _bad_request("unknown pre-registered provider", "unknown_provider")
    return provider


async def api_connections_oauth_clients(request: web.Request) -> web.Response:
    """GET /api/connections/oauth-clients — every pre-registered provider's client record.

    Readable by any dashboard user: the payload is what the gallery needs to
    render a "needs configuration" card and what the Settings tab shows, and it
    carries nothing a consent URL would not already expose (the client id) plus a
    boolean for the secret.
    """
    views = await asyncio.to_thread(_oauth_client_views)
    return web.json_response({"schema_version": 1, "clients": views})


async def api_connections_oauth_client_put(request: web.Request) -> web.Response:
    """PUT /api/connections/oauth-clients/{slug} — set the client id and/or secret.

    Body: ``{"client_id"?: str, "client_secret"?: str, "client_secret_clear"?: bool}``.
    Omitted fields are left as they are, so the Settings card can save the id
    without re-entering a secret it never displays. ``client_secret`` and
    ``client_secret_clear`` are mutually exclusive.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "connections_oauth_client_put")
    if owner_denied is not None:
        return owner_denied
    provider = _preregistered_provider(request)
    if isinstance(provider, web.Response):
        return provider
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — malformed body is a client error, not a fault
        return _bad_request("body must be JSON", "invalid_body")
    if not isinstance(body, dict):
        return _bad_request("body must be a JSON object", "invalid_body")

    from kiro_crew.connections.oauth_clients import (
        validate_client_id,
        validate_client_secret,
    )

    client_id: str | None = None
    if "client_id" in body:
        client_id = validate_client_id(body["client_id"])
        if client_id is None:
            return _bad_request(
                "client_id must be 1-512 printable ASCII characters without spaces",
                "invalid_client_id",
            )
    secret: str | None = None
    if "client_secret" in body:
        secret = validate_client_secret(body["client_secret"])
        if secret is None:
            return _bad_request(
                "client_secret must be a non-empty single-line string", "invalid_client_secret"
            )
    clear = body.get("client_secret_clear", False)
    if not isinstance(clear, bool):
        return _bad_request("client_secret_clear must be a boolean", "invalid_body")
    if clear and secret is not None:
        return _bad_request(
            "client_secret and client_secret_clear are mutually exclusive", "invalid_body"
        )
    if client_id is None and secret is None and not clear:
        return _bad_request("nothing to update", "invalid_body")

    slug = str(provider["slug"])

    spec_rewritten = [True]

    async def _mutate() -> web.Response | None:
        async with _OAUTH_CLIENT_MUTATION:
            failure = await _write_oauth_client(
                slug, client_id=client_id, secret=secret, clear=clear
            )
            if failure is not None:
                return failure
            refreshed = await _refresh_client_projections(slug)
            spec_rewritten[0] = refreshed is True
            if refreshed is False or refreshed == COMPOSITION_REFUSED:
                views_now = await asyncio.to_thread(_oauth_client_views)
                return _projection_stale_response(
                    slug,
                    next((v for v in views_now if v.get("slug") == slug), None),
                    composition_refused=refreshed == COMPOSITION_REFUSED,
                )
            return None

    # SHIELDED: a client disconnecting mid-request cancels this handler, and an
    # unshielded await between the vault write and the config write would leave
    # the record half-committed. The shield lets the mutation run to its own end
    # (commit both halves, or roll the first back) before the cancellation
    # propagates to the caller.
    failure = await asyncio.shield(_mutate())
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.owner_servers import taken_by_card

    # A saved app can end the card's yield, and the owner server the card takes
    # over has no use left for its grant. Judged on what is stored, so a failed
    # save takes nothing over.
    await crew_oauth.forget_owner_grants(await asyncio.to_thread(taken_by_card, slug))
    if failure is not None:
        return failure

    changed = [
        label
        for label, flag in (
            ("client_id", client_id is not None),
            ("client_secret", secret is not None),
            ("client_secret_cleared", clear),
        )
        if flag
    ]
    sel().log_api_access(
        caller=str(request.get("user") or "dashboard"),
        operation="connections_oauth_client_put",
        outcome="completed",
        resources=f"{slug}:{','.join(changed)}",
    )
    views = await asyncio.to_thread(_oauth_client_views)
    current = next((v for v in views if v.get("slug") == slug), None)
    return web.json_response(
        {"ok": True, "client": current, "agent_spec_rewritten": spec_rewritten[0]}
    )


async def api_connections_oauth_client_delete(request: web.Request) -> web.Response:
    """DELETE /api/connections/oauth-clients/{slug} — forget both halves of the record.

    Removes the config record and the vault entry. Environment-supplied values
    are not touched (they are not ours to delete) and the response says so
    through the returned record's ``*_source`` fields.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "connections_oauth_client_delete")
    if owner_denied is not None:
        return owner_denied
    provider = _preregistered_provider(request)
    if isinstance(provider, web.Response):
        return provider
    slug = str(provider["slug"])

    from kiro_crew.config import config_dir
    from kiro_crew.config.loader import PendingEditBlocksSave, update_config_locked
    from kiro_crew.connections.oauth_clients import (
        CONFIG_CLIENTS_KEY,
        CONFIG_ROOT_KEY,
        client_secret_name,
    )
    from kiro_crew.dashboard.chat_utils import run_config_write
    from kiro_crew.secrets import SecretVault

    def _drop_client(cfg: dict) -> dict | None:
        root = cfg.get(CONFIG_ROOT_KEY)
        clients = root.get(CONFIG_CLIENTS_KEY) if isinstance(root, dict) else None
        if not isinstance(clients, dict) or slug not in clients:
            return None  # nothing to write
        del clients[slug]
        return cfg

    spec_rewritten = [True]

    async def _mutate() -> web.Response | None:
        async with _OAUTH_CLIENT_MUTATION:
            # Same order and the same rollback as the PUT: the vault half goes
            # first because it is the half that can be put back exactly, and a
            # failed config write restores it so the stored pair is the pair
            # that existed before the request -- never an id-less secret or a
            # secret-less id the vendor rejects on every authorization.
            vault = SecretVault(config_dir())
            name = client_secret_name(slug)
            previous_secret = await asyncio.to_thread(_restorable_secret, vault, name)
            await vault.delete(name)
            try:
                await run_config_write(update_config_locked, mutate=_drop_client)
            except Exception as exc:
                await _rollback_secret(
                    vault, name, slug=slug, written=None, previous=previous_secret
                )
                if isinstance(exc, PendingEditBlocksSave):
                    # A pending config.json change: the dashboard chain answers it 409.
                    raise
                logger.warning("client record drop failed for %s; secret restored", slug)
                return web.json_response(
                    {"error": "could not write config.json", "code": "config_write_failed"},
                    status=500,
                )
            refreshed = await _refresh_client_projections(slug)
            spec_rewritten[0] = refreshed is True
            if refreshed is False or refreshed == COMPOSITION_REFUSED:
                views_now = await asyncio.to_thread(_oauth_client_views)
                return _projection_stale_response(
                    slug,
                    next((v for v in views_now if v.get("slug") == slug), None),
                    composition_refused=refreshed == COMPOSITION_REFUSED,
                )
            return None

    # Shielded for the same reason as the PUT: both halves go, or the
    # cancellation waits until they have.
    failure = await asyncio.shield(_mutate())
    if failure is not None:
        return failure
    sel().log_api_access(
        caller=str(request.get("user") or "dashboard"),
        operation="connections_oauth_client_delete",
        outcome="completed",
        resources=slug,
    )
    views = await asyncio.to_thread(_oauth_client_views)
    current = next((v for v in views if v.get("slug") == slug), None)
    return web.json_response(
        {"ok": True, "client": current, "agent_spec_rewritten": spec_rewritten[0]}
    )
