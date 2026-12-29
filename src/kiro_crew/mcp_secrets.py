"""``kirocrew-secrets`` — an opt-in managed MCP server that lets an agent use a
Custom secret to call an owner-authorized API WITHOUT ever seeing the plaintext.

A first-party managed server (peer of ``kirocrew-dashboard`` / ``-panel``), NOT an
installable app, and opt-in: an agent gets it only when its spec grants
``@kirocrew-secrets``. The trust boundary is the host endpoint, not this
process, so an agent that is not granted the set loses nothing it could use.
It works from a member session only (the host endpoint requires an attested
member scope), and it is a blind write: the origin's response is never
returned, so only write methods are offered.

The single tool ``call_api_with_secret`` takes a secret NAME plus non-secret
request intent. This server runs in the agent's MCP runtime -- directly inside
the agent sandbox (where the vault is bind-mount-hidden and unreadable), or,
when routed through gatewayd's pooled backend, in a host-side pool process
without a mount namespace. In neither case does it RESOLVE the secret: it holds
only the secret NAME and does NOT touch the value. It
forwards the non-secret request intent over loopback to the host dashboard
process (``POST /api/mediated-secret-request``), the same trust boundary that
already resolves ``secret://`` env references. There, trusted code
(:mod:`kiro_crew.secrets_mediation.dispatch`) checks the owner's per-secret
origin+placement authorization, SSRF-validates and DNS-pins the destination,
resolves the secret only at dispatch, injects it, runs a bounded request, and
returns only a sanitized response. The value never enters this sandboxed
process, the tool arguments, the result, error text, logs, telemetry, or the
SEL audit record.

Deliberately NO ``autoApprove`` for this server (see ``agent._MANAGED_MCP_SERVERS``):
the call must still reach ``hooks.on_tool_call`` so the governance ceiling and
approval gate apply to a credential-bearing egress.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.config.loader import read_local_secret
from kiro_crew.dashboard.urls import dashboard_socket_path
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.loopback_http import loopback_url_host, tcp_verified_urlopen, unix_socket_urlopen
from kiro_crew.mcp_caller import current_caller, current_tool_call_id, resolve_own_identity
from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self
from kiro_crew.mcp_shared import (
    call_tool_with_logging,
    run_mcp_stdio_loop,
)
from kiro_crew.mcp_shared_calls import PENDING_CALL_WAIT_MAX_SECONDS
from kiro_crew.mediated_request_capability import MAX_REQUEST_PAYLOAD_BYTES
from kiro_crew.port_resolution import resolve_client_port_src
from kiro_crew.session_token_sig import session_token_header
from kiro_crew.validation import validate_mcp_tool_arguments

logger = logging.getLogger(__name__)

SERVER_NAME = "kirocrew-secrets"

#: Fail-closed ceilings on the request collections this tool retains before it
#: copies/serializes them, so a caller cannot exhaust the MCP worker's memory.
#: Item COUNT is not expressible in the declared JSON schema, so it is enforced
#: in code; the total-payload byte ceiling bounds json_body and the maps together
#: (headers/query leaf strings and depth are separately capped by the validator).
_MAX_MAP_ITEMS = 256
#: Alias of the single mediated-request payload ceiling, so the tool's send-side
#: cap and the host endpoints' receive-side cap are the same 1 MiB value.
_MAX_REQUEST_PAYLOAD_BYTES = MAX_REQUEST_PAYLOAD_BYTES
#: Loopback timeouts for the capability claim and the request itself. The request
#: one sits a margin past the host's 60 s dispatch ceiling. Together they are the
#: longest one call can hold the worker, which the pending-grant lifetime in
#: ``mediated_request_capability`` is sized against.
CLAIM_TIMEOUT_S = 5
REQUEST_TIMEOUT_S = 75
SERVER_VERSION = "1.0.0"

_TOOL = "call_api_with_secret"

#: The methods the tool advertises. Kept here (rather than imported from the
#: host-only dispatch module) so the sandboxed server has NO import path to the
#: vault: the schema is metadata, and the host endpoint re-validates the method.
#: Writes only, for the reason ``dispatch.ALLOWED_METHODS`` gives.
ALLOWED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _list_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": _TOOL,
            "description": (
                "Send a write request (POST, PUT, PATCH or DELETE) to an owner-authorized "
                "HTTPS API using a stored Custom secret, WITHOUT receiving the secret's "
                "value. Pass the secret's NAME and the request details; Kiro Crew injects "
                "the secret host-side and sends the request. The secret works ONLY against "
                "the exact https origin the owner authorized for it with `kirocrew secrets "
                "authorize`; any other origin is refused before the secret is read. The "
                "origin's response is never returned (no body, headers, status or length): "
                "the result is the same constant whether the request succeeded or failed, "
                "so do not use this to read data or to confirm a write landed. Works only "
                "in a Bot's session."
            ),
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["secret_name", "method", "url"],
                "properties": {
                    "secret_name": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 256,
                        "description": "The exact name of the stored Custom secret to use.",
                    },
                    "method": {
                        "type": "string",
                        "enum": sorted(ALLOWED_METHODS),
                        "description": "HTTP method.",
                    },
                    "url": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 2048,
                        "description": (
                            "Full https:// request URL. Its origin (scheme+host+port) must "
                            "exactly match the origin the owner authorized for this secret."
                        ),
                    },
                    "headers": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": (
                            "Optional non-secret request headers. The credential header is "
                            "added by Kiro Crew, not here; a header that would collide with "
                            "it or set framing/Host is dropped."
                        ),
                    },
                    "query": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": "Optional non-secret query-string parameters.",
                    },
                    "json_body": {
                        "description": "Optional JSON request body (object, array, or scalar).",
                    },
                    "timeout_s": {
                        "type": "number",
                        "minimum": 0.1,
                        "maximum": 60,
                        "description": "Optional request timeout in seconds (default 20, max 60).",
                    },
                },
            },
        }
    ]


_INPUT_SCHEMAS: dict[str, Any] = {t["name"]: t.get("inputSchema") for t in _list_tools()}


def _validate_args(name: str, raw_args: dict[str, Any]) -> dict[str, Any]:
    args = raw_args or {}
    validate_mcp_tool_arguments(args, _INPUT_SCHEMAS.get(name))
    return args


def _resolve_session_key() -> str:
    """Return this session's key for the host endpoint's X-Session-Key auth.

    The verified per-call caller context is authoritative for a pooled backend,
    where the process identity belongs to the shared worker rather than the
    member caller. Without a caller context, use the shared client-side identity
    ladder: protected member binding, signed per-session token,
    ``KIROCREW_SESSION_KEY``, then pid mapping. A protected-binding refusal or
    failed identity resolves to ``""`` so the host endpoint refuses the call.
    """
    try:
        caller = current_caller()
        if caller and caller.session_key:
            return caller.session_key
    except Exception:  # noqa: BLE001 — fall back to own identity resolution
        pass
    identity = resolve_own_identity()
    return "" if identity.failed else identity.session_key


def _call_tool_inner(name: str, args: dict[str, Any]) -> str:
    if name != _TOOL:
        return f"Error: Unknown tool: {name}"

    session_key = _resolve_session_key()
    if not session_key:
        return "Error: This session could not be identified, so the request was refused."

    # Bound every collection this tool RETAINS before it is copied/serialized, so
    # a caller cannot exhaust the MCP worker's memory with a huge headers/query
    # map or json_body. Per-leaf string length (1 MB) and nesting depth (16) are
    # already capped by the shared validator, but item COUNT is not expressible in
    # the declared JSON schema (maxProperties is not a supported keyword), so the
    # count and total-size ceilings are enforced here and fail closed.
    _headers = args.get("headers") or {}
    _query = args.get("query") or {}
    if isinstance(_headers, dict) and len(_headers) > _MAX_MAP_ITEMS:
        return f"Error: too many headers (>{_MAX_MAP_ITEMS}); the request was refused."
    if isinstance(_query, dict) and len(_query) > _MAX_MAP_ITEMS:
        return f"Error: too many query parameters (>{_MAX_MAP_ITEMS}); the request was refused."
    try:
        _payload_probe = json.dumps(
            {
                "headers": dict(_headers),
                "query": dict(_query),
                "json_body": args.get("json_body"),
            }
        )
    except (TypeError, ValueError):
        return "Error: the request body is not serializable; the request was refused."
    if len(_payload_probe.encode("utf-8")) > _MAX_REQUEST_PAYLOAD_BYTES:
        return (
            f"Error: the request payload exceeds {_MAX_REQUEST_PAYLOAD_BYTES} bytes; "
            "the request was refused."
        )

    try:
        # The running gateway's port, through the same resolver every other
        # client uses (``--port`` / ``KIROCREW_PORT`` / the bound port / config /
        # this user's run-marker), so the claim, the socket and the run-marker
        # check below all name the gateway that holds the grant.
        port, _source = resolve_client_port_src(None)
        # Pin the loopback literal the gateway holds (``loopback_url_host``:
        # ``[::1]`` on a gateway that exported ``KIROCREW_BOUND_HOST=::1``, else
        # ``127.0.0.1``), never the name ``localhost``: ``localhost`` can resolve
        # to the other family first, where another local account could bind the
        # same port and receive the X-Internal-Secret + session key this request
        # carries. A literal address cannot be redirected by a hosts-file or
        # resolver entry.
        api_base = f"http://{loopback_url_host(port)}:{port}"
        secret = ""
        try:
            secret = read_local_secret(port)
        except Exception:  # noqa: BLE001 — endpoint refuses without it
            pass

        request_payload = {
            "secret_name": args["secret_name"],
            "method": args["method"],
            "url": args["url"],
            "headers": dict(args.get("headers") or {}),
            "query": dict(args.get("query") or {}),
            "json_body": args.get("json_body"),
            "timeout_s": float(args.get("timeout_s") or 20.0),
        }
        body = json.dumps(request_payload).encode("utf-8")

        # Attach the signed per-session token alongside X-Session-Key, exactly as
        # every other Kiro Crew control-plane server does. It is the SECOND
        # attestation channel ``session_key_is_attested`` accepts: on a POOLED MCP
        # backend the peer ancestry does not resolve (``peer_verified`` is never
        # set), so without this token the endpoint could not attest the caller and
        # would refuse every pooled call. The token is read from this process's
        # env when spawned per-session, or from the per-call caller block when
        # gatewayd forwards it to a pooled control-plane server (the caller-block
        # value wins because it is stamped per call and cannot go stale). It is a
        # transport-identity proof the gateway signs and verifies, not a header a
        # sandboxed process can forge.
        _ctx = current_caller()
        _tok = _ctx.session_token if _ctx is not None and _ctx.from_gateway else ""
        headers = {
            "Content-Type": "application/json",
            "X-Internal-Secret": secret,
            "X-Session-Key": session_key,
            **session_token_header(_tok),
        }
        # No client-minted proof header: the host endpoint authenticates this
        # request itself via ``member_request_scope`` — the same transport
        # attestation the member-memory routes use. Trust comes from the
        # owner-only Unix socket's kernel peer attestation OR the signed
        # per-session token attached above, never from a bearer a raw in-sandbox
        # `python -c` could mint — it holds neither channel, so it presents no
        # attested member scope and is refused 403.
        req = urllib.request.Request(
            f"{api_base}/api/mediated-secret-request",
            data=body,
            headers=headers,
            method="POST",
        )
        # The host dispatch enforces ONE end-to-end deadline bounded by the
        # request's timeout_s (max 60s), across all redirect hops. Give the
        # loopback hop a margin beyond that ceiling so a slow-but-valid upstream
        # is cut off by the dispatch's own deadline, never by this outer layer.
        #
        # Transport on POSIX: the owner-only dashboard unix socket, with NO TCP
        # fallback (Windows, which has no unix socket: see ``_send`` below).
        # This request carries the X-Internal-Secret, the session key, and the
        # signed per-session token — a co-located lower-privileged user who binds
        # the released loopback PORT during a gateway restart would otherwise
        # receive them. ``unix_socket_urlopen`` has no TCP handler at all, so "no fallback"
        # is structural: a missing/stale socket raises rather than sending the
        # credential over a port another user could answer. The socket lives in
        # the owner-only data home (chmod 0600, SO_PEERCRED-verified server-side).
        # Verify the process ANSWERING the socket is the genuine gateway before
        # sending any credential bytes. The socket path lives in the owner-writable
        # data home, so a confined same-UID agent subprocess could unlink it and
        # bind its own listener there, then receive the X-Internal-Secret + signed
        # session token this request carries. The kernel names the listener's pid
        # as of listen() (SO_PEERCRED / LOCAL_PEERPID), which no listener can fake.
        #
        # An ancestor-walk is NOT sufficient: the untrusted ACP harness that hosts
        # this tool is its PARENT by construction, so it is an ancestor on the
        # first step of any such walk. A harness that rebinds the socket would be
        # admitted by "is the peer any ancestor of mine." The answerer must instead
        # be the SPECIFIC gateway process, whose identity the gateway itself
        # publishes to the owner-only ``run/`` sidecar (``0600`` inside the ``0700``
        # keystone-fenced dir, on the ``is_sensitive_path`` floor, so neither the
        # harness nor an agent file tool can write it): the gateway pid plus its
        # start-token. The peer must equal that published pid AND that pid's live
        # start-token must still match the recorded one, which proves the pid names
        # the same process the gateway recorded — defeating a rebinding harness
        # (different pid) and a recycled pid number (different start-token).
        #
        # Deny-by-default: an unreadable peer, an absent/unverifiable published
        # identity, a pid mismatch, or an unproven start-token all refuse before
        # the bytes go out. This mirrors the server-side SO_PEERCRED admission and
        # the pod runtime's own attested-gateway verifier.

        # The recorded-identity proof every other secret-bearing CLI send uses
        # (``memory_forget_client``, ``app_lifecycle_client``, the unix arm of
        # ``_owner_verified_secret_urlopen``): the peer pid must equal the pid the
        # gateway recorded for this port, with a matching start token.
        from kiro_crew.cli_server_peer import _connected_unix_peer_is_recorded_gateway

        def _verify_gateway_peer(sock: Any) -> None:
            # The kernel-attested principal comes FIRST. The recorded identity lives
            # in the owner-writable run/ dir, so a same-uid process that rewrote it
            # to its own pid and rebound the socket would pass the record check;
            # SO_PEERCRED (LOCAL_PEERCRED) is read in this process's kernel, so it
            # also refuses a peer from another account that bound the path.
            if check_peer_is_self(
                sock
            ) is not PeerCredResult.MATCH or not _connected_unix_peer_is_recorded_gateway(
                sock, port
            ):
                raise PermissionError(
                    "the dashboard socket is not answered by this user's recorded "
                    "gateway, so the mediated-secret credential was not sent. If this "
                    "is your own gateway, restart it to re-publish its identity record."
                )

        def _verify_tcp_gateway_peer(sock: Any) -> None:
            # Windows: CPython has no AF_UNIX there and the dashboard binds no Unix
            # site, so the send rides loopback TCP. The peer on THIS connection must
            # be the recorded gateway for its port, owned by this user (SID), before
            # any byte goes out.
            from kiro_crew.cli_server_peer import (
                _audit_peer_denied,
                _connected_peer_verdict,
                _ConnectedPeerVerdict,
            )

            if _connected_peer_verdict(sock) is not _ConnectedPeerVerdict.MATCH:
                # The gateway never sees this refusal; it audits the calls it admits.
                _audit_peer_denied("mediated_secret", port, "peer is not the recorded gateway")
                raise PermissionError(
                    "the dashboard port is not answered by this user's recorded "
                    "gateway, so the mediated-secret credential was not sent."
                )

        def _send(r: urllib.request.Request, timeout: float) -> Any:
            if platform_compat.IS_WINDOWS:
                return tcp_verified_urlopen(r, timeout, verify_peer=_verify_tcp_gateway_peer)
            return unix_socket_urlopen(
                r,
                timeout=timeout,
                socket_path=dashboard_socket_path(port),
                verify_peer=_verify_gateway_peer,
            )

        call_id = current_tool_call_id()
        if not call_id:
            return "Error: This tool call has no approved-call correlation, so the request was refused."
        claim_body = json.dumps({"tool_call_id": call_id, "request": request_payload}).encode(
            "utf-8"
        )
        claim_req = urllib.request.Request(
            f"{api_base}/api/mediated-secret-capability",
            data=claim_body,
            headers=headers,
            method="POST",
        )
        with _send(claim_req, CLAIM_TIMEOUT_S) as claim_resp:
            capability = str(json.loads(claim_resp.read()).get("capability") or "")
        if not capability:
            return "Error: This tool call was not approved for mediated secret use."
        req.add_header("X-Mediated-Secret-Capability", capability)

        with _send(req, REQUEST_TIMEOUT_S) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        # The host endpoint returns a safe, secret-free JSON error for refusals.
        try:
            detail = json.loads(exc.read()).get("error", "")
        except Exception:  # noqa: BLE001
            detail = ""
        return f"Error: {detail or 'The mediated request was refused.'}"
    except Exception:  # noqa: BLE001 — never leak internals; never crash the server
        logger.warning("call_api_with_secret failed to reach the mediation endpoint", exc_info=True)
        return "Error: The mediated request could not be completed."

    return json.dumps(
        {
            "status": payload.get("status"),
            "headers": payload.get("headers", {}),
            "body": payload.get("body", ""),
            "truncated": payload.get("truncated", False),
            "origin": payload.get("final_url_origin", ""),
        },
        indent=2,
    )


def _call_tool(name: str, raw_args: dict[str, Any]) -> str:
    return call_tool_with_logging(
        name,
        raw_args,
        _validate_args,
        _call_tool_inner,
        session_key=f"mcp_{SERVER_NAME}",
        downstream_service=SERVER_NAME,
    )


#: Advertise caller identity: the gateway injects the per-call
#: ``_meta.kirocrew.caller`` block (which carries the audience-bound member
#: proof this tool forwards to the host endpoint) ONLY into a backend that
#: advertised this capability. A credential-bearing egress MUST be caller-aware,
#: so an unidentifiable caller cannot drive it. Mirrored in
#: ``mcp_discovery._MANAGED_SERVERS_CALLER_AWARE`` (pinned by
#: ``test_mcp_managed_caller_identity.py``).
ADVERTISE_CALLER_IDENTITY = True


def run_mcp_server() -> None:
    """Run the stdio MCP server. Entry point for ``kirocrew mcp-secrets``."""
    logging.basicConfig(level=os.environ.get("KIROCREW_LOG_LEVEL", "WARNING"), stream=None)
    # With the runtime fabric on, a buffered call waits at most this long: an approved
    # call's grant lives this long past its approval
    # (``mediated_request_capability._PENDING_TTL_SECONDS``). Off, main's call.
    fabric_options: dict[str, Any] = (
        {"pending_wait_max_secs": PENDING_CALL_WAIT_MAX_SECONDS} if runtime_fabric_on() else {}
    )
    run_mcp_stdio_loop(
        SERVER_NAME,
        SERVER_VERSION,
        _list_tools,
        _call_tool,
        advertise_caller_identity=ADVERTISE_CALLER_IDENTITY,
        **fabric_options,
    )
