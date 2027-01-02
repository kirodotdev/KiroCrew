"""Probing a remote (HTTP) MCP server.

``_probe_remote`` SSRF-vets the configured url through
``link_unfurl.vet_unfurl_url`` and pins the connection to the vetted address, or goes
through the computer's HTTP proxy (:mod:`kiro_crew.mcp_remote_route` decides), then
sends the ``initialize`` and ``tools/list`` handshake over HTTP with the server's
headers expanded, tells a server that needs authorization from one that failed,
and reads the bearer challenge and the runtime grant that decide which. The vet is
why a server url naming a link-local or cloud metadata address is refused before
the handshake instead of having the gateway POST to it and reflect the reply onto
the dashboard row; a public, loopback or private server is probed as before.

:mod:`kiro_crew.mcp_discovery` stays the import path and the patch surface for
every name here; that module's comment lists the owners.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import re
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

from kiro_crew.json_line import parse_json_object_line
from kiro_crew.mcp_discovery_probe_state import (
    MCP_CLIENT_PROTOCOL_VERSION,
    _cache_probe,
    _get_probe_timeout,
    _sanitize_probe_error,
    downgrade_protocol_version,
    list_every_page,
    listed_tool_names,
    negotiated_protocol_version,
)
from kiro_crew.mcp_discovery_server_info import McpServerInfo, crew_grant_refused
from kiro_crew.mcp_discovery_sse import (
    MAX_STREAM_CHARS,
    SSE_FALLBACK_STATUSES,
    SseChannel,
    answer_chunks,
    note_transport,
    open_sse_channel,
)
from kiro_crew.mcp_gateway.secret_uri import remote_header_secret_ref_error
from kiro_crew.mcp_grant import grant_observed
from kiro_crew.mcp_grant_kas import kas_grant_observed

logger = logging.getLogger("kiro_crew.mcp_discovery")

#: A probe's error for ``headers`` that are not a map of header names to values.
_HEADERS_NOT_A_MAP_ERROR = (
    'headers must be an object of header names to values, like {"Authorization": "Bearer ..."}'
)


async def _hold_answer(resp: aiohttp.ClientResponse) -> None:
    """Read the whole answer into *resp*, or raise once it is over :data:`MAX_STREAM_CHARS`.

    ``text()`` and ``json()`` read an answer of any size, and a check runs in the
    gateway's own process, so one server could take all of its memory.
    """
    body = bytearray()
    async for chunk in answer_chunks(resp):
        body += chunk
        if len(body) > MAX_STREAM_CHARS:
            raise ValueError(f"the server's answer is over {MAX_STREAM_CHARS // 1_000_000} MB")
    # Where aiohttp keeps a body it has read: ``text()`` and ``json()`` decode it.
    resp._body = bytes(body)


async def _read_jsonrpc_response(resp: aiohttp.ClientResponse) -> dict:
    """Parse a JSON-RPC response from either JSON or SSE content-type.

    MCP Streamable HTTP servers may respond with ``application/json`` (single
    object) or ``text/event-stream`` (SSE with ``data:`` lines containing JSON).
    """
    ct = resp.content_type or ""
    if "text/event-stream" in ct:
        body = await resp.text()
        last: dict = {}
        for line in body.splitlines():
            if line.startswith("data:"):
                payload = line[len("data:") :].strip()
                if payload:
                    parsed = parse_json_object_line(payload)
                    if parsed is not None and "id" in parsed:
                        last = parsed
        return last
    return await resp.json()


def _expand_header_placeholders(
    headers: Mapping[str, str],
) -> tuple[dict[str, str], list[str]]:
    """Resolve ``${VAR}`` / ``${env:VAR}`` references in remote-probe header values.

    A static header whose value carries a runtime reference is a documented
    form (docs/reference/kiro-cli/mcp/configuration.md) that kiro-cli expands
    at session runtime. Sending the reference as literal text gets the server's
    correct rejection reported as a failing row — with advice to delete a
    header that works in every session.

    Delegates to the mcp_gateway rewriter's declared-env expander — same regex,
    same credential-filtered source view (``is_secret_env_key`` /
    ``is_credential_env_key`` / ``scrub_agent_denied_env`` names are misses),
    same "unresolved stays literal" kiro-cli parity — rather than duplicating
    the policy here: two copies of a credential filter is the drift
    ``is_secret_env_key``'s own docstring warns against. The import is
    function-local because ``mcp_gateway.preflight`` / ``evaluate`` import this
    module at module scope; keeping the rewriter off this module's import graph
    avoids handing every consumer that never probes the rewriter's imports.

    Returns ``(expanded_headers, resolved_values)``. The second element is
    every placeholder value that actually resolved, INDIVIDUALLY: a partially
    expanded value like ``${TOKEN}${MISSING}`` sends ``<resolved>${MISSING}``,
    so a scrub set keyed on whole sent values would miss a server echoing only
    the resolved fragment. Each resolved value therefore joins the
    ``redact_mcp_error`` scrub set on its own (see its ``extra_values``).
    """
    from kiro_crew.mcp_gateway.rewriter import (
        _ENV_VAR_PLACEHOLDER,
        _expand_env_placeholders,
        _placeholder_source_env,
        _placeholder_value,
    )

    source = _placeholder_source_env()
    expanded: dict[str, str] = {}
    resolved: list[str] = []
    for name, value in headers.items():
        if isinstance(value, str):
            for match in _ENV_VAR_PLACEHOLDER.finditer(value):
                # The same lookup _expand_env_placeholders performs against the
                # same source view; a miss stays literal and contributes no
                # scrub entry (the literal is not a secret).
                hit = _placeholder_value(source, match.group(1))
                if hit is not None:
                    resolved.append(hit)
            expanded[name] = _expand_env_placeholders(value, source=source)
        else:
            expanded[name] = value
    return expanded, resolved


def _header_reference_unresolved(value: object) -> bool:
    """True when a header value still carries a ``${VAR}`` reference.

    After :func:`_expand_header_placeholders` this means the variable was
    missing or credential-filtered — either way nothing was dereferenced, so
    the value is not a credential anything supplied.
    """
    from kiro_crew.mcp_gateway.rewriter import _ENV_VAR_PLACEHOLDER

    return isinstance(value, str) and _ENV_VAR_PLACEHOLDER.search(value) is not None


def _needs_authorization(
    status_code: int, resp_headers: Mapping[str, str], sent_headers: Mapping[str, str]
) -> bool:
    """True when a remote probe response means "authenticate", not "broken".

    The runtime completes OAuth and holds the token; the probe does not. So a
    tokenless probe of an OAuth server gets 401 (or 403 with a
    ``WWW-Authenticate`` challenge). Treat that as ``needs_auth``.

    A static ``Authorization`` header in the config is a different case: the
    caller supplied a credential and it was rejected, which is a real error.
    That premise requires a credential to actually have been supplied — an
    Authorization value still carrying an unresolved ``${VAR}`` reference
    (a missing or credential-filtered variable, sent as literal text) supplied
    nothing, so it does not suppress ``needs_auth``.
    """
    if any(
        k.lower() == "authorization" and not _header_reference_unresolved(v)
        for k, v in sent_headers.items()
    ):
        return False
    if status_code == 401:
        return True
    if status_code == 403 and any(k.lower() == "www-authenticate" for k in resp_headers):
        return True
    return False


# The probe sets these itself, over whatever the entry configured, so a
# configured value for one of them never left the process as a key.
_PROBE_OWN_HEADERS = frozenset({"content-type", "accept", "accept-encoding"})


def _sent_a_key(server: McpServerInfo) -> bool:
    """Whether the probe sent the entry's own key: a filled-in configured header.

    Configured headers are the server's credentials as far as the probe can tell.
    A blank value, a value still holding a ``${VAR}`` reference, and a header the
    probe overwrote supplied nothing. An entry with a ``headersHelper`` gets its
    key from the helper, which the probe does not run, so it sent no key at all.
    """
    if server.runs_headers_helper:
        return False
    return any(
        k.lower() not in _PROBE_OWN_HEADERS
        and isinstance(v, str)
        and v.strip()
        and not _header_reference_unresolved(v)
        for k, v in (server.sent_headers or {}).items()
    )


# A challenge comes from an endpoint that has not authenticated anything yet, so
# every bound here is on untrusted input.
_MAX_CHALLENGE_LEN = 2048
_CHALLENGE_PARAM_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*"([^"]*)"')


def _is_bearer_challenge(header_value: str) -> bool:
    """Whether a ``WWW-Authenticate`` value is a recognisable OAuth challenge.

    A predicate rather than the parsed parts, because recognising the challenge is
    the whole job: the scope list and the metadata URL are the evidence that this
    IS one, and nothing downstream renders either. Deliberately not a general RFC
    9110 auth-param parser — a challenge naming another scheme, or one whose params
    are unquoted, reads as "not a challenge" and the caller falls back to the
    status code alone.

    ``resource_metadata`` counts only when it is https. The value is the server's
    own claim about itself (RFC 9728 §5.1), and an http or javascript URL arriving
    from an unauthenticated endpoint is not evidence of anything.

    Total by construction: a probe must never fail because of the shape of a
    header, so anything that is not a string is simply not a challenge.
    """
    if not isinstance(header_value, str) or not header_value:
        return False
    if len(header_value) > _MAX_CHALLENGE_LEN:
        return False
    challenge_parts = header_value.lstrip().split(None, 1)
    if len(challenge_parts) != 2 or challenge_parts[0].lower() != "bearer":
        return False
    params = {k.lower(): v for k, v in _CHALLENGE_PARAM_RE.findall(header_value)}
    if params.get("resource_metadata", "").lower().startswith("https://"):
        return True
    return bool(params.get("scope", "").split())


async def advertises_protected_resource(mcp_url: str) -> bool:
    """Whether a server whose ``401`` carried no challenge publishes OAuth metadata.

    The MCP authorization spec lets a server leave ``resource_metadata`` out of
    ``WWW-Authenticate``, and a client then reads the RFC 9728 document at the
    server's well-known path, path-inserted first, then the root. A gateway in
    front of a server can also rename the header, so a bare ``401`` is all the
    probe sees. The fetch and the checks are the Connections discovery's own
    (``mcp_oauth_discovery._fetch_json``: vetted public HTTPS on 443, pinned, no
    redirects, size-bounded; ``l0_probe._read_resource_metadata``: the document
    covers this url's origin and names an HTTPS authorization server). The
    document's ``resource`` must also be this endpoint itself
    (``tool_aliases.normalized_endpoint``): a root document for a sibling path on
    the same origin says nothing about this one.
    Nothing in the document is followed. Any failure reads as "no".
    """
    from kiro_crew.connections.l0_probe import _read_resource_metadata, _resource_metadata_urls
    from kiro_crew.connections.tool_aliases import normalized_endpoint
    from kiro_crew.mcp_oauth_discovery import _FETCH_ERRORS, _fetch_json
    from kiro_crew.mcp_remote_route import failed_lookups_once

    want = normalized_endpoint(mcp_url)
    with failed_lookups_once():
        for url in _resource_metadata_urls(mcp_url):
            try:
                document = await _fetch_json(url)
                _read_resource_metadata(document, mcp_url)
            except _FETCH_ERRORS:
                continue
            resource = document.get("resource")
            values = resource if isinstance(resource, list) else [resource]
            if want is not None and any(normalized_endpoint(v) == want for v in values):
                return True
    return False


# A Location header is untrusted input too, and the row shows it.
_MAX_REDIRECT_TARGET_LEN = 256


def _redirect_error(status: int, resp_headers: Mapping[str, str], url: str) -> str:
    """The row's error for a non-200 reply: ``HTTP <status>``, naming a redirect's target.

    The probe never follows a redirect (see :func:`_probe_remote`), but kiro-cli
    does, so a server that answers ``/mcp`` with a 307 to ``/mcp/`` (Starlette's
    trailing-slash redirect) works in a session while its row reads ``HTTP 307``.
    Naming where it points is the fix the operator needs: the configured url.

    Only the scheme, host, port and path are shown. The target is resolved
    against the configured url, whose userinfo or query can hold a credential the
    server echoed back, so userinfo, query and fragment are dropped. A Location
    that is not an http(s) url, or that does not parse, adds nothing.
    """
    error = f"HTTP {status}"
    if not 300 <= status < 400:
        return error
    location = resp_headers.get("Location", "")
    if not isinstance(location, str) or not location.strip():
        return error
    try:
        target = urlsplit(urljoin(url, location.strip()))
        host = target.hostname
        port = target.port
    except ValueError:
        return error
    if target.scheme not in ("http", "https") or not host:
        return error
    if ":" in host:
        host = f"[{host}]"
    shown = f"{target.scheme}://{host}{f':{port}' if port is not None else ''}{target.path or '/'}"
    if len(shown) > _MAX_REDIRECT_TARGET_LEN:
        return error
    return f"{error}, redirects to {shown}"


async def _runtime_grant_present(
    mcp_url: str, name: str, *, has_headers: bool = False
) -> bool | None:
    """Whether either runtime holds an OAuth grant for ``mcp_url``.

    Two stores answer: kiro-cli's cache (below) and, for the KAS backend, the
    grant vault Crew keeps for the engine (:mod:`kiro_crew.mcp_grant_kas`, checked
    by entry name only). Either holding a grant is ``True``; ``False`` needs BOTH
    to say definitively absent; anything else is ``None``. Both are consulted
    whatever the configured backend: the backend can differ per agent and per
    route, and a held grant is a fact about this machine either way. The KAS
    lookup first resolves the fail-closed ``agent.kas_persist_mcp_sign_in`` setting
    off the event loop. With persistence off it answers ``False`` without reading
    the vault or emitting an SEL event: entries left there are not live grants.

    ``has_headers``: a url entry with headers never reaches the engine as that url
    with those headers (Crew strips them or turns the entry into a local bridge),
    so the engine's key cannot be derived from the config. The KAS side then
    answers ``None``, and such a row reads "Not checked" unless kiro-cli's cache
    holds the grant.

    Three-valued on purpose. ``True``/``False`` are observations; **``None`` means
    the question could not be answered**, and the caller must not let that reach
    the payload as ``False``. The distinction is load-bearing: "no grant held" is
    what makes "Sign in needed" honest, so a cache home that cannot be read at
    all — a permission error, a broken mount — degrades to ``None``, and absence
    from the payload renders as the safe "Not checked" instead.

    ``None`` does NOT cover artifact-layout drift, and it is worth being exact
    about that. If kiro-cli re-keys the paths this mirrors, the stat succeeds
    against a path that simply is not there, so ``grant_presence`` returns
    ``False`` and an already-authorized server reads "Sign in needed". That row
    does NOT recover on its own, and a maintainer must not deprioritize the drift
    on the assumption that it does: a second sign-in mints artifacts under the
    NEW key while this keeps stat-ing the old one, so the row goes on asking for
    a sign-in until this mirror is corrected. The recorded-hash tests pin the
    mirror only against itself, so such a change would not fail in-repo either —
    catching it needs an observation of an artifact kiro-cli actually wrote.

    The three-valued answer comes from :func:`mcp_grant.grant_presence`, which the
    persisted connection view resolves through as well -- one spelling of "present,
    absent, or unknowable", so the two surfaces cannot disagree about the same
    artifacts, and neither can lose the middle answer.

    The probe holds no token of its own (Kiro Crew stores no credentials), so the
    runtime's own artifacts are the only evidence available, and they are stat-ed
    for presence, never read. ``mcp_grant`` is a leaf module for exactly that
    reason: the derivation is shared with the mint rather than copied, and it
    carries none of the agent or ACP graph, so this is an ordinary module-scope
    import with nothing deferred to request time.

    ``name`` is what gets logged, never ``mcp_url``: a user-added endpoint can
    carry a credential in its userinfo or query string, and this runs for any URL
    someone typed, not just a vetted one.
    """
    # ``audit_absence``: this caller reads once and renders the answer either way,
    # so an ABSENT grant is acted on just as much as a held one -- it is what turns
    # the row into "Sign in needed". The mint's polling watcher keeps the
    # default, where only the acted-on TRUE is recorded.
    present = await grant_observed(mcp_url, audit_absence=True)
    if present is True:
        # Decided: the vault is not read, so no second SEL event is written.
        return True
    kas_present = None if has_headers else await kas_grant_observed(mcp_url)
    if kas_present is True:
        return True
    if present is False and kas_present is False:
        return False
    # ``name``, never ``mcp_url``: a user-added endpoint can carry a credential
    # in its userinfo or query string, and this line lands in gateway.log.
    logger.debug("MCP probe [%s]: grant presence not verified", name)
    return None


async def _record_crew_custody(server: McpServerInfo) -> bool:
    """Set the Crew-held sign-in fields when Crew holds *server*'s sign-in; whether it does.

    Read whatever the handshake answered: a server that admits an anonymous
    handshake and asks for OAuth only on tool calls still has its grant refused
    by the provider, and only this record says so. A failed read leaves the
    fields unset and returns False, so it never changes the probe's own result.
    """
    try:
        return await _read_crew_custody(server)
    except Exception:  # noqa: BLE001 -- a custody read never decides the probe status
        server.auth_crew_held = False
        server.auth_grant_present = None
        server.auth_grant_refused = False
        # By server NAME only: the url can carry a credential.
        logger.debug("MCP probe [%s]: Crew sign-in custody not read", server.name, exc_info=True)
        return False


async def _read_crew_custody(server: McpServerInfo) -> bool:
    from kiro_crew.connections import crew_oauth

    # The owner key first: an owner server named for a yielding card's slug also
    # passes ``owns``, but its grant is not under the slug.
    key = await asyncio.to_thread(
        crew_oauth.routed_custom_key,
        server.name,
        server.url,
        server.headers,
        server.declared_type,
        server.runs_headers_helper,
    )
    if not key and await asyncio.to_thread(crew_oauth.owns, server.name):
        key = server.name
    if not key:
        return False
    # Crew serves this server to KAS chats through its proxy, so kiro-cli's
    # cache and the KAS vault are not where its grant lives.
    server.auth_crew_held = True
    server.auth_grant_present = await asyncio.to_thread(crew_oauth.holds_grant, key)
    server.auth_grant_refused = await asyncio.to_thread(
        crew_grant_refused, key, server.auth_grant_present
    )
    return True


async def _record_grant_presence(server: McpServerInfo) -> None:
    """Set ``auth_grant_present``: Crew's vault when Crew holds the sign-in, else the runtimes'."""
    if await _record_crew_custody(server):
        return
    from kiro_crew.connections import crew_oauth

    helper_only = crew_oauth.discovered_entry(
        server.url, {}, runs_helper=server.runs_headers_helper
    )
    if await asyncio.to_thread(crew_oauth.signs_in_itself, helper_only):
        # On KAS the bridge sends the helper's headers, never a stored grant, and the
        # probe did not run the helper: no OAuth store says whether it signs in.
        server.auth_grant_present = None
        return
    server.auth_grant_present = await _runtime_grant_present(
        server.url, server.name, has_headers=bool(server.headers)
    )


def _refused_reply(server: McpServerInfo, data: Mapping[str, Any], prefix: str = "") -> bool:
    """Whether *data* is an error reply; the row then says what the server said."""
    err = data.get("error")
    if not err:
        return False
    server.status = "error"
    # Answered, not unreachable: see the stdio probe's rule.
    server.probe_mode = "refused"
    server.error = prefix + (
        err.get("message", "unknown error") if isinstance(err, dict) else str(err)
    )
    return True


def _take_tools(server: McpServerInfo, data: Mapping[str, Any]) -> bool:
    """Put a ``tools/list`` reply's names on the row, or the reason it has none."""
    if _refused_reply(server, data, "tools/list: "):
        return False
    result = data.get("result")
    tools_data = result.get("tools") if isinstance(result, dict) else None
    if not isinstance(tools_data, list):
        # Same malformed-response rule as the stdio path: no tools
        # LIST is a failed probe, not an empty server.
        server.status = "error"
        server.error = "tools/list: malformed response (no tools list)"
        return False
    server.tools = listed_tool_names(tools_data)
    return True


async def _record_refusal(server: McpServerInfo, resp: aiohttp.ClientResponse) -> None:
    """Put what a refused first request says on the row: a sign-in needed, or its status."""
    # The CHALLENGE is recorded on both outcomes. A rejected
    # static credential is still an OAuth server, and that is
    # precisely the case where the user most needs to be told the
    # token they pasted is the wrong kind of credential.
    server.auth_challenge = _is_bearer_challenge(resp.headers.get("WWW-Authenticate", ""))
    if _needs_authorization(resp.status, resp.headers, server.sent_headers or {}):
        # A remote OAuth server answers a tokenless probe with
        # 401 (or 403 + WWW-Authenticate). That is the expected
        # reply, not a fault: the kiro-cli runtime holds the
        # OAuth token and calls the server fine. The probe never
        # sees that token (Kiro Crew keeps no credentials), so
        # report "needs_auth" instead of a misleading error.
        if not server.auth_challenge and resp.status == 401:
            server.auth_challenge = await advertises_protected_resource(server.url)
        if (
            resp.status == 401
            and not any(k.lower() == "www-authenticate" for k in resp.headers)
            and not server.auth_challenge
            and _sent_a_key(server)
        ):
            # A key in another header (``X-Api-Key``) that a server with no
            # sign-in on offer refused with a bare 401: nothing can sign in to
            # it, so the row reads as a refused key the owner fixes by editing
            # the header. Any challenge, even one too thin to sign in with,
            # keeps ``needs_auth``.
            server.status = "error"
            server.error = _redirect_error(resp.status, resp.headers, server.url)
            return
        server.status = "needs_auth"
        server.error = ""
        # The GRANT, unlike the challenge, is looked up only on
        # this branch. Its sole reader gates on ``needs_auth``, so
        # on an error row the stat would run -- and
        # ``grant_observed`` could write a critical SEL event --
        # for an observation nothing reads, against that helper's
        # own rule that the access owing a trail is the one a
        # caller ACTS on.
        if server.auth_challenge:
            await _record_grant_presence(server)
    else:
        server.status = "error"
        server.error = _redirect_error(resp.status, resp.headers, server.url)


async def _finish_probe(server: McpServerInfo) -> None:
    """Cache the result, with Crew's custody read whatever the anonymous request answered.

    A rate limit, an outage or a bare 401 says nothing of the grant Crew holds, so a
    refused one still offers Sign in again. An OAuth challenge was answered with the
    grant already (:func:`_record_grant_presence`).
    """
    if not (server.status == "needs_auth" and server.auth_challenge):
        await _record_crew_custody(server)
    _cache_probe(server)


async def _probe_over_sse(
    server: McpServerInfo, channel: SseChannel, init_body: dict[str, Any], timeout: float
) -> bool:
    """The same handshake over the older transport. ``True`` when it listed its tools."""
    async with asyncio.timeout(timeout):
        reply = await channel.request(init_body)
        params = init_body["params"]
        if older := downgrade_protocol_version(reply, params["protocolVersion"]):
            params = {**params, "protocolVersion": older}
            reply = await channel.request({**init_body, "id": "retry", "params": params})
        if _refused_reply(server, reply):
            return False
        await channel.notify({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return _take_tools(server, await list_every_page(channel.request, timeout))


async def _probe_remote(
    server: McpServerInfo, *, protocol_version: str = MCP_CLIENT_PROTOCOL_VERSION
) -> McpServerInfo:
    """Probe a remote MCP server: Streamable HTTP, or the older HTTP+SSE transport."""
    server.status = "probing"
    # Cleared for the reason the stdio probe clears it: the row arrives with the
    # cached error, and only a failing path below may write one.
    server.error = ""
    server.probed_at = time.time()
    server.probe_mode = "handshake"
    # Each probe is the sole authority for its own authorization evidence, so it
    # starts from zero. ``list_servers`` rehydrates these from the NAME-keyed probe
    # cache before a re-probe, so a row whose url was edited would otherwise
    # inherit the previous endpoint's challenge and keep reporting "Sign-in
    # required" for a server that never asked for one.
    server.auth_challenge = False
    server.auth_grant_present = None
    server.auth_crew_held = False
    server.auth_grant_refused = False
    # ``headers`` maps header names to values. A hand-edited entry can hold a
    # string such as ``"Authorization: Bearer ..."`` or a list there instead,
    # and the request below reads it by name, so without this the error would be
    # Python's own attribute message, which names nothing the person wrote. Not
    # contacted: the server would be asked without the credential the entry
    # meant to send. An EMPTY one (``""``, ``[]``, ``null``) declares no headers
    # and probes like an entry without any, the rule a stdio ``env`` follows.
    if server.headers and not isinstance(server.headers, Mapping):
        server.sent_headers, server.resolved_header_values = None, []
        server.status = "error"
        server.error = _HEADERS_NOT_A_MAP_ERROR
        logger.warning("MCP probe failed [%s]: headers is not an object", server.name)
        _cache_probe(server)
        return server
    # The one reference that IS resolved for a remote server: a Connections card's
    # stored access token, at that card's own url. Any other is refused below.
    from kiro_crew.connections.access_token import resolve_headers

    declared_headers, card_tokens = await asyncio.to_thread(
        resolve_headers, server.name, server.url, server.headers
    )
    refusal = remote_header_secret_ref_error(declared_headers)
    if refusal:
        # Not contacted: the header would reach the server as the literal
        # reference, and the authorization error that comes back names neither
        # the header nor the cause.
        server.sent_headers, server.resolved_header_values = None, []
        server.status = "error"
        server.error = refusal
        _cache_probe(server)
        return server

    # SSRF vet before any connection. ``server.url`` comes from the configured
    # MCP entry, and a sandboxed process can append one to
    # ``~/.kiro/crew/mcp.json``; unvetted, a url naming the cloud metadata
    # endpoint would have the gateway POST this handshake there and reflect the
    # reply onto the dashboard row, past the IMDS floor that fences the agent's
    # own shell. Reuse ``link_unfurl``'s vet -- the one the link preview,
    # calendar, WeCom and OAuth-discovery fetches already share -- and dial only
    # the address it approved, so a DNS answer cannot change under the probe.
    # Two opt-ins fit it to an operator-configured MCP endpoint:
    # ``allow_any_port`` (servers run on :8443 / :8000 / :3000) and
    # ``allow_private`` (an app backend on 127.0.0.1 or a LAN dev server is a
    # normal target, one kiro-cli itself connects to). So a link-local or metadata
    # address is refused, and a public, loopback or private one is probed. Behind an HTTP
    # proxy ``mcp_remote_route`` keeps these rules and says which servers go through it.
    # Imported function-locally for the same reason ``_expand_header_placeholders``
    # defers its import: to keep ``link_unfurl`` off the import graph of the many
    # consumers that never probe a remote server.
    from kiro_crew.link_unfurl import UnfurlRejected
    from kiro_crew.mcp_remote_route import RemoteRoute, route_remote_url

    route: RemoteRoute | None = None
    try:
        probe_timeout = _get_probe_timeout()
        # Blocking getaddrinfo, so off the event loop -- the offload the
        # link-preview and OAuth-discovery fetches use for the same vet -- and
        # inside the probe timeout, as aiohttp's own lookup was: a stalled
        # resolver reports ``timeout`` instead of holding the probe's slot. The
        # route carries the approved addresses the connector is pinned to below, so
        # there is no second lookup for a rebind to poison.
        route = await asyncio.wait_for(
            asyncio.to_thread(
                route_remote_url, server.url, allow_any_port=True, allow_private=True
            ),
            timeout=probe_timeout,
        )
        init_body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "kirocrew-probe", "version": "1.0.0"},
            },
        }
        # Resolve ${VAR}/${env:VAR} references in header VALUES so the probe
        # presents the same credential the session runtime presents. Stored on
        # the row because redaction must key on the values that actually left
        # the process (see McpServerInfo.redaction_headers).
        server.sent_headers, server.resolved_header_values = _expand_header_placeholders(
            declared_headers or {}
        )
        server.resolved_header_values += card_tokens
        hdrs = {
            **server.sent_headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Accept-Encoding": "identity",  # its size is counted as it arrives
        }

        timeout = aiohttp.ClientTimeout(total=probe_timeout)
        # Pin the connection to the vetted address(es): the Host header and TLS
        # SNI still come from ``server.url`` (a public server's cert keeps
        # verifying), but the socket can only reach what the vet approved.
        async with aiohttp.ClientSession(
            timeout=timeout, connector=route.connector(), auto_decompress=False
        ) as session:
            # Redirects are not followed, on every POST below. aiohttp would
            # follow a 307/308 with the body, and a Location naming an IP literal
            # is dialed without asking the pinned resolver, so a vetted public
            # host could hand the handshake to an unvetted address. The L1 smoke
            # probe (``connections/l1_smoke.py``) refuses redirects for the same
            # handshake; a redirect here reports as its HTTP status and target.
            async with session.post(
                server.url,
                json=init_body,
                headers=hdrs,
                allow_redirects=False,
                **route.request_options,
            ) as resp:
                if resp.status in SSE_FALLBACK_STATUSES:
                    # The older transport's servers refuse this POST and answer over
                    # a stream; kiro-cli uses those servers, so the row must too.
                    # The stream stays open while the messages are sent, and one
                    # pinned connector allows one connection, so it has its own.
                    resp.release()
                    async with (
                        aiohttp.ClientSession(
                            timeout=timeout,
                            connector=route.connector(),
                            auto_decompress=False,
                        ) as streams,
                        open_sse_channel(
                            streams, session, server.url, hdrs, route.request_options
                        ) as opened,
                    ):
                        if isinstance(opened, SseChannel):
                            note_transport(server.url, sse=True)
                            if await _probe_over_sse(server, opened, init_body, probe_timeout):
                                server.status = "ok"
                        elif opened is not None:
                            await _record_refusal(server, opened)
                        if opened is not None:
                            await _finish_probe(server)
                            return server
                if resp.status != 200:
                    await _record_refusal(server, resp)
                    await _finish_probe(server)
                    return server
                note_transport(server.url, sse=False)
                # A stateful Streamable HTTP server issues a session id on
                # initialize and requires it on every later request — without
                # it, tools/list gets a 4xx/error and a HEALTHY server renders
                # errored. Absent header = stateless server; nothing to carry.
                mcp_session_id = resp.headers.get("Mcp-Session-Id", "")
                await _hold_answer(resp)
                data = await _read_jsonrpc_response(resp)
                if fallback := downgrade_protocol_version(data, protocol_version):
                    return await _probe_remote(server, protocol_version=fallback)
                if _refused_reply(server, data):
                    await _finish_probe(server)
                    return server

            if mcp_session_id:
                hdrs = {**hdrs, "Mcp-Session-Id": mcp_session_id}
            negotiated = negotiated_protocol_version(data, protocol_version)
            hdrs = {**hdrs, "MCP-Protocol-Version": negotiated}
            # The spec's lifecycle requires notifications/initialized between
            # initialize and the first request; a conforming stateful server
            # may reject tools/list without it. Notifications get 202/204 and
            # no body — only a hard connection failure matters, and that
            # surfaces on the tools/list call right after.
            initialized_body = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            try:
                async with session.post(
                    server.url,
                    json=initialized_body,
                    headers=hdrs,
                    allow_redirects=False,
                    **route.request_options,
                ):
                    pass
            except aiohttp.ClientError:
                logger.debug(
                    "MCP probe [%s]: initialized notification failed; proceeding to tools/list",
                    server.name,
                )

            async def ask(request: dict[str, Any]) -> dict | None:
                async with session.post(
                    server.url,
                    json=request,
                    headers=hdrs,
                    allow_redirects=False,
                    **route.request_options,
                ) as resp:
                    if resp.status == 200:
                        await _hold_answer(resp)
                        return await _read_jsonrpc_response(resp)
                    # An initialize that succeeds and a tools/list that does
                    # not is a server no session can get a tool out of — the
                    # badge certifies "tools usable", so this is a failed probe.
                    server.status = "error"
                    server.error = f"tools/list: HTTP {resp.status}"
                    return None

            data = await list_every_page(ask, probe_timeout)
            if server.status == "error" or not _take_tools(server, data):
                await _finish_probe(server)
                return server

        server.status = "ok"
    except UnfurlRejected as exc:
        # Refused by the SSRF vet before contact. Logged by server NAME, never
        # the url: a user-typed url can carry a credential in its userinfo or
        # query string.
        server.sent_headers, server.resolved_header_values = None, []
        server.status = "error"
        # ``blocked_url`` also covers a host that does not resolve: the vet fails
        # closed on an address it could not check.
        server.error = (
            "URL is malformed or carries credentials"
            if exc.code == "invalid_url"
            else "URL host is a link-local or metadata address, or does not resolve"
        )
        logger.warning("MCP probe refused [%s]: %s", server.name, exc.code)
    except asyncio.TimeoutError:
        server.status = "error"
        server.error = "timeout"
        logger.warning("MCP probe failed [%s]: timeout", server.name)
    except Exception as exc:
        server.status = "error"
        os_error = getattr(exc, "os_error", None)
        # A name with several addresses that failed in different ways, such as ``localhost`` in
        # a container without IPv6, raises a bare OSError that lists each failure in its text.
        # Windows numbers a refusal 1225 (overlapped connect) or 10061 (Winsock).
        proxy_failure = route.proxy_failure(exc) if route is not None else None
        refusals = (f"[Errno {errno.ECONNREFUSED}]", "[WinError 1225]", "[WinError 10061]")
        if proxy_failure is not None:
            exc = proxy_failure
        elif isinstance(os_error, ConnectionRefusedError) or any(
            refusal in str(os_error) for refusal in refusals
        ):
            # The library's own text names its internals. A url with a sign-in in it was refused above.
            # The host and port are shown as the user typed them, so that they match the server's
            # entry: a url without a port shows none.
            address = urlsplit(server.url).netloc
            exc = ConnectionError(
                f"Nothing answers at {address}. "
                "Check the address and that the server is running, then test again."
            )
        server.error = _sanitize_probe_error(exc)
        logger.warning("MCP probe failed [%s]: %s", server.name, server.error)

    await _finish_probe(server)
    return server
