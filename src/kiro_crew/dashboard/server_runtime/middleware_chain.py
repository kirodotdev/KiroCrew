"""The ordered middleware chains both gateway entrypoints install.

Each entrypoint builds its refusing barriers from the shared factories in
``security_middleware`` and hands them to its installer here, which holds the chain's
order, the layers only that chain uses and the SEL request audit. The tailnet trust and
the loopback-host canonicalization the chains are built with live here too.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        AMBIGUOUS_LOOPBACK_HOSTS,
        DashboardState,
        DirectGate,
        GateRef,
        KiroCrewConfig,
        PendingEditBlocksSave,
        SsmGateRef,
        _apply_security_headers,
        _holds_every_loopback_family,
        _is_spa_shell_request,
        _mixed_internal_api_paths,
        _strict_internal_api_paths,
        audit_actor,
        build_allowed_origins,
        build_host_canonical_redirect,
        degraded_config_files,
        handlers,
        is_proxied_request,
        logger,
        make_route_latency_middleware,
        mark_audit_claimed,
        reject_compressed_body_middleware,
        relay_header_strip_middleware,
        relay_ingress_middleware,
        resolve_dashboard_host,
        sel,
        sel_is_warm,
        slot_ownership_middleware,
        tailnet,
        tailnet_effective_allowed_logins,
        tailnet_identity_unknown,
        tailnet_live,
        token_auth_middleware,
    )


def _tailnet_origin_enabled() -> bool:
    """Read the live recovery opt-in; callers offload this blocking config read."""

    return bool(KiroCrewConfig.load().dashboard.tailscale.enabled)


async def _resolve_tailnet_trust(
    _cfg: KiroCrewConfig, *, sections: frozenset[str] | None = None
) -> tailnet.TailnetTrust:
    """The identity-trust value both entrypoints build token auth with.

    Identity trust (RFC §2–§3.1): validated at config load, governance ceiling
    applied inside the shared helper — ONE code path for both startup surfaces,
    so they cannot drift, and for the live applier (``tailnet_live``), which passes
    the degraded *sections* that still mean something once a reload is dispatched.
    """
    _ts_cfg = _cfg.dashboard.tailscale
    _sections = _cfg.degraded_sections if sections is None else sections
    return await tailnet.governed_tailnet_trust(
        _ts_cfg.trust_identity,
        tailnet_effective_allowed_logins(_sections, _ts_cfg.allowed_logins),
        _ts_cfg.pin_scope,
        bind_refresh_chains=_ts_cfg.bind_refresh_chains,
        # An unreadable tailnet policy resolves allowed_logins to [] and so
        # trust_identity to False, which is "no login restriction". The values
        # alone cannot tell that from "never configured"; degraded_sections can.
        identity_unknown=tailnet_identity_unknown(_sections),
        unreadable_files=tuple(degraded_config_files(_sections)),
    )


def _dashboard_canonical_redirect(local_only: bool, state: DashboardState) -> Any:
    """The dashboard's loopback-host canonicalization middleware.

    Host canonicalization: converge loopback aliases (127.0.0.1 / localhost /
    kirocrew.localhost) onto a single origin so the SPA's per-origin
    localStorage (theme, zoom, layout, notifications, ...) is never split
    across hostnames. localStorage keys on scheme://host:port, so reaching the
    dashboard on "localhost" one time and "kirocrew.localhost" the next (e.g.
    `kirocrew token` printing localhost while the gateway
    auto-opens kirocrew.localhost) lands the browser in a different, empty
    bucket and all settings appear reset. The canonical host is resolved once
    at startup (it is stable for the gateway's lifetime). Only top-level
    document GET/HEAD navigations on a non-canonical loopback alias are
    redirected (see should_canonicalize_host); APIs, WebSockets, and
    sub-resource fetches are untouched — once the document settles on the
    canonical host every later request is already canonical. Disabled unless
    local_only, so reverse-proxy / remote-host deployments are never affected.

    Gated on holding every family the canonical name resolves to, resolved at
    redirect time rather than here: the canonical host is fixed before either
    socket is bound, so a degraded second bind -- or a listener that dies
    later -- must be able to withdraw the redirect, not just the sidecar.
    """
    _canonical_host = resolve_dashboard_host(local_only) if local_only else ""
    return build_host_canonical_redirect(
        _canonical_host,
        holds_every_family=(
            (lambda: _holds_every_loopback_family(state))
            if _canonical_host in AMBIGUOUS_LOOPBACK_HOSTS
            else None
        ),
    )


def _relay_origin_middleware(ssm_gate: Any) -> Any:
    """The relayed-Crew router, imported on the first request for a ``kcr-`` host,
    so a gateway whose viewer is off never imports the relay viewer at startup."""
    # relay_viewer.browser_origin.RELAY_ORIGIN_PREFIX, pinned equal by its tests.
    prefix = "kcr-"
    built: list[Any] = []

    @web.middleware  # type: ignore[misc]
    async def relay_origin(request: web.Request, handler: Any) -> web.StreamResponse:
        if not request.headers.get("Host", "").lower().startswith(prefix):
            return await handler(request)  # type: ignore[no-any-return]
        if not built:
            from kiro_crew.relay_viewer.browser_origin import build_relay_origin_middleware

            built.append(build_relay_origin_middleware(ssm_gate))
        return await built[0](request, handler)  # type: ignore[no-any-return]

    return relay_origin


def _install_dashboard_middlewares(
    app: web.Application,
    *,
    deny_audit_middleware: Callable,
    host_canonical_redirect: Any,
    host_validation_middleware: Callable,
    csrf_middleware: Callable,
    internal_secret: str,
    port: int,
    local_only: bool,
    tailnet_trust: tailnet_live.TrustSource,
    tailnet_host: str,
    configured_host: str,
    dashboard_url: str,
    tailnet_direct: DirectGate | GateRef | None = None,
    ssm_gate: SsmGateRef | None = None,
    tailnet_https_port: int = 443,
) -> None:
    """Install the dashboard's middleware chain on *app*, outermost first.

    The order is a security contract: route latency outermost, then the relay-path
    header rule, the client-sent relay-header strip just inside it, the entry gate,
    the trusted-front layer (only when that port is configured), the deny-audit
    boundary outer to every barrier that can refuse, the app web origin router, the
    host canonicalization, the ``Host`` barrier, the header policy, CSRF, token
    auth, the redaction audience, the SEL request audit and the per-slot ownership
    checkpoint, with the SPA fallback innermost.
    ``_register_workflow_lifecycle`` and ``_register_crewmate_prune_gate`` append
    their gates after it. The barriers are built by the entrypoint from the shared
    factories; the layers only this chain uses are built here.
    """

    from kiro_crew.invalid_name import InvalidNameError
    from kiro_crew.mcp_file_save import HalfSaved

    # No-cache: prevents Chrome from caching stale assets
    @web.middleware  # type: ignore[misc]
    async def no_cache_middleware(
        request: web.Request,
        handler: object,
    ) -> web.StreamResponse:
        resp = await handler(request)  # type: ignore[operator]
        if hasattr(resp, "headers"):
            _apply_security_headers(resp, request.app, request.path, request)
        return resp  # type: ignore[return-value]

    # SPA fallback: serve index.html for client-side React Router paths.
    # Uses the same _is_spa_shell_request predicate as the auth middleware so
    # the two layers never drift. Bare /apps/{name} paths (no sub-path) are
    # treated as SPA navigations and served index.html — this fixes browser
    # refresh on e.g. /apps/<name> for an app with no server-side route.
    # It also answers a save refused because the file has a pending outside
    # change, for every handler without its own catch: one 409 with the code the
    # frontend translates, instead of a generic 500. An MCP settings file whose save was
    # cut short gets a 409 that names the repair. And it answers a method a
    # routed Crew API path does not serve with that API's own 405. And it answers a
    # name that cannot be one (a NUL, a separator, ``..``) with a 400: the code that
    # builds the path refuses it with ``InvalidNameError``, and a NUL is refused here,
    # because the file calls it reaches raise a plain ValueError for it. The free-form
    # ``path`` of an app's own pages is left to its handler.
    @web.middleware  # type: ignore[misc]
    async def spa_fallback(
        request: web.Request,
        handler: object,
    ) -> web.StreamResponse:
        try:
            if request.path.startswith("/api/") and any(
                "\x00" in value for key, value in request.match_info.items() if key != "path"
            ):
                raise InvalidNameError("a name in the address holds a NUL byte")
            return await handler(request)  # type: ignore[operator]
        except InvalidNameError as exc:
            logger.info("invalid name in the address: %r", request.path)
            return web.json_response(
                {"error": "not a valid name in the address", "code": exc.code}, status=400
            )
        except web.HTTPNotFound:
            from kiro_crew.dashboard.headless import HEADLESS_KEY

            if not request.app.get(HEADLESS_KEY, False) and _is_spa_shell_request(request):
                return await handlers.index(request)
            raise
        except web.HTTPMethodNotAllowed as exc:
            # A method a routed Crew API path does not serve is answered in the Crew
            # API's own error body. The router raises the 405 only after every
            # middleware has passed the request on, so every check that refuses a
            # caller has already run. Any other path keeps the router's answer.
            from kiro_crew.dashboard.crew_api_errors import (
                is_crew_api_path,
                method_not_supported,
            )

            if not is_crew_api_path(request.path):
                raise
            return method_not_supported(request, exc.headers.get("Allow", ""))
        except PendingEditBlocksSave as exc:
            # %r: the path is URL-decoded, so it may hold a line break.
            logger.info("save refused: %s has a pending change (%r)", exc.leaf, request.path)
            return web.json_response({"error": str(exc), "code": exc.code}, status=409)
        except HalfSaved as exc:
            return web.json_response({"error": str(exc), "code": "config_unreadable"}, status=409)

    # SEL: log mutating API operations
    _sel_log_methods = {"POST", "PUT", "DELETE", "PATCH"}

    @web.middleware  # type: ignore[misc]
    async def sel_audit_middleware(
        request: web.Request,
        handler: object,
    ) -> web.StreamResponse:
        if request.method in _sel_log_methods and request.path.startswith("/api/"):
            # Claim only what this middleware actually records. Its except arm
            # logs a refusal raised below this point, so the boundary must not
            # add a second entry for it — but a request OUTSIDE this branch is
            # logged nowhere here, and claiming it would hand the boundary a
            # promise no one keeps (a cross-origin WebSocket GET refused in its
            # handler would be silently unaudited).
            mark_audit_claimed(request)
            from kiro_crew.dashboard.origin import AUDIT_COUNTED_KEY
            from kiro_crew.sel import sel, sel_is_warm

            # Every mutating /api/ call was filed under the flat
            # ``dashboard_user``, so an action a forwarder relayed on the
            # owner's behalf read exactly like the owner performing it.
            actor = audit_actor(request, "dashboard_user")

            async def _audit_row(**row: Any) -> None:
                # A cold SEL's ``sel()`` retries its blocking file setup on the calling
                # thread, as in ``security_middleware._audit_denied``, so only a warm one
                # is written on the loop. The token route takes no token, so any caller
                # reaches this write.
                forwarded = is_proxied_request(request)

                def _write() -> None:
                    sel().log_api_access(
                        caller=actor,
                        forwarded=forwarded,
                        operation=f"{request.method} {request.path}",
                        resources=request.path,
                        **row,
                    )

                if sel_is_warm():
                    _write()
                else:
                    await asyncio.to_thread(_write)

            try:
                resp = await handler(request)  # type: ignore[operator]
                # A counted refusal's record is its summary row (origin.AUDIT_COUNTED_KEY).
                if request.get(AUDIT_COUNTED_KEY):
                    return resp  # type: ignore[return-value]
                await _audit_row(outcome="ok" if resp.status < 400 else "error")
                return resp  # type: ignore[return-value]
            except Exception as exc:
                await _audit_row(outcome="error", error=str(exc)[:200])
                raise
        return await handler(request)  # type: ignore[operator]

    from kiro_crew.apps.app_web_origin import build_app_web_origin_middleware
    from kiro_crew.dashboard.card_send import (
        card_turn_arrival_middleware,
        card_turn_delegation_middleware,
    )
    from kiro_crew.dashboard.crew_api_contract_refusals import contract_refusals_middleware
    from kiro_crew.dashboard.entry_gate import entry_gate_middleware
    from kiro_crew.dashboard.headless import HEADLESS_KEY, api_only_middleware
    from kiro_crew.dashboard.origin import TRUSTED_FRONT_APP_KEY
    from kiro_crew.dashboard.redaction_audience import redaction_audience_middleware
    from kiro_crew.dashboard.shared_turn import (
        shared_turn_arrival_middleware,
        shared_turn_owner_data_middleware,
    )

    # Read now, after the boot's adoption pass, not at import (see the helper).
    strict_internal_paths = _strict_internal_api_paths()
    # The trusted-front layer (dashboard/trusted_front.py) exists only when the start
    # put that port's gate holder on the app. With the feature off its module is not
    # imported and the chain is the one below without it
    # (no-new-work-on-gateway-boot-path).
    trusted_front_ref = app.get(TRUSTED_FRONT_APP_KEY)
    trusted_front_layers: list[Any] = []
    if trusted_front_ref is not None:
        from kiro_crew.dashboard.trusted_front import trusted_front_middleware

        trusted_front_layers.append(
            trusted_front_middleware(strict_internal_paths=strict_internal_paths)
        )
    # Explicit middleware ordering — self-documenting and immune to future insertions
    app.middlewares[:] = [
        # Outermost: privacy-safe per-route latency. Times the FULL
        # in-gateway handling (all middleware + handler). Labels are limited to
        # method / bounded route_template / status_class, plus the constant
        # ``path`` a session-control route marks — never a real path, query, id,
        # or body — so it cannot leak content or explode cardinality.
        make_route_latency_middleware(),
        # Next, before any layer that awaits: whether the caller's session runs a
        # Dashboard card turn as the request arrives, so stopping that turn while the
        # request is in flight cannot unmark it (dashboard/card_send.py). The latency
        # layer above awaits nothing before it calls this one.
        card_turn_arrival_middleware,
        # Beside it, for the same reason: which sessions a Slack shared user drives
        # as the request arrives (dashboard/shared_turn.py).
        shared_turn_arrival_middleware,
        # Outer to every layer that can refuse, the deny-audit boundary included: on
        # the Crew API's chat routes that change something alone, a refusal of any of
        # them goes out in the Crew API's error shape
        # (dashboard/crew_api_contract_refusals.py). Every other request passes untouched.
        contract_refusals_middleware,
        # The relay-path header rule (dashboard/kiro_relay): a request the in-process
        # relay client handed over is verified and served with every x-kiro-relay-*
        # header removed, before any barrier or auth layer reads a header; every
        # other request goes on unchanged to the strip below. Outer to the
        # deny-audit boundary so that boundary, and every layer inside it, sees the
        # rewritten relayed request (proxied, never loopback).
        relay_ingress_middleware(strict_internal_paths=strict_internal_paths),
        # Just inside the relay-path rule, and ahead of every barrier, auth layer
        # and handler: a client-sent ``x-kiro-relay-*`` identity header is dropped
        # before anything reads it (dashboard/relay_headers.py). Both layers read
        # the one prefix in relay_headers, and the rule hands on no relay header,
        # so on a request the rule admitted this layer has nothing to drop.
        relay_header_strip_middleware,
        # The entry port (dashboard/entry_gate.py): a request that arrived on it is
        # marked and held to the Crew API. Only the six layers above run first: route
        # latency, the card turn mark, the shared-user arrival record, the error shape of
        # the two chat POSTs, the relay-path
        # rule (which reads headers and can refuse) and the relay-header strip. Outer
        # to the deny-audit boundary, the web
        # origin routers and every barrier inside them, so each sees the request as
        # forwarded and none serves another origin on this port.
        entry_gate_middleware,
        # The trusted-front port, at the entry gate's position for the same reason: a
        # request that arrived on it is marked, given a peer that is no address and
        # narrowed before the deny-audit boundary, the web origin routers and every
        # barrier inside them read it.
        *trusted_front_layers,
        # Outer to every barrier that can refuse, so a pre-audit 403 is recorded
        # by POSITION rather than by each deny site remembering to. Inner to the
        # latency middleware, the card turn mark, the shared-user arrival record, the
        # error shape of the two chat POSTs, the two relay-header layers, the entry
        # gate and the trusted-front layer only, which keeps the
        # latency layer's "times the FULL in-gateway handling" contract intact.
        deny_audit_middleware,
        # Inner to the deny-audit boundary and outer to the host canonicalization
        # and the ``Host`` barrier: a request for an app web origin
        # (``<app>.apps.localhost``) is served or refused here and reaches no
        # dashboard layer, so it is never redirected, never answered by a dashboard
        # route and never given dashboard credentials (apps/app_web_origin.py).
        # It runs before token auth's SSM gate, so it is built with the same
        # holder and refuses a request on the SSM listener by its socket.
        build_app_web_origin_middleware(ssm_gate),
        # The same for a relayed Crew in a browser tab (``kcr-<sid>.localhost``,
        # relay_viewer/browser_origin.py).
        _relay_origin_middleware(ssm_gate),
        # Other web origins decide their own requests before the dashboard filter.
        *([api_only_middleware] if app.get(HEADLESS_KEY, False) else []),
        host_canonical_redirect,
        host_validation_middleware,
        # Compressed request bodies are refused outright (415): the hardened
        # runner runs with auto_decompress=False (see dashboard.slowloris), so
        # they could never be served — this gives senders the honest error
        # before any handler reads raw compressed bytes.
        reject_compressed_body_middleware,
        no_cache_middleware,
        csrf_middleware,
        token_auth_middleware(
            internal_paths=strict_internal_paths,
            mixed_internal_paths=_mixed_internal_api_paths(),
            internal_secret=internal_secret,
            port=port,
            local_only=local_only,
            spa_shell_handler=None if app.get(HEADLESS_KEY, False) else handlers.index,
            tailnet_trust=tailnet_trust,
            tailnet_direct=tailnet_direct,
            ssm_gate=ssm_gate,
            trusted_front=trusted_front_ref,
        ),
        # Right after token auth, whose claims it reads: a request the owner does not
        # alone read runs its handler with every credential pass in full, whatever the
        # owner's redaction setting (dashboard/redaction_audience.py).
        redaction_audience_middleware,
        sel_audit_middleware,
        # Inner to token auth (it reads ``internal_auth``) and to the audit record:
        # a turn started by a Dashboard card hands no work to another session or job
        # (dashboard/card_send.py).
        card_turn_delegation_middleware,
        # Inner to token auth (it reads ``internal_auth``): a session a Slack shared
        # user drives does not reach the owner's other conversations, memory,
        # artifacts, runs or schedules (dashboard/shared_turn.py).
        shared_turn_owner_data_middleware,
        # Inner to token auth (it reads the ``app`` claim) and to the audit
        # record: every /api/chat/slots/{slot}/* route takes one app-ownership
        # decision here before its handler runs (dashboard/slot_ownership.py).
        slot_ownership_middleware,
        spa_fallback,
    ]
    _insert_lts_gate(
        app, spa_shell_handler=None if app.get(HEADLESS_KEY, False) else handlers.index
    )

    # Verify security invariant: if dashboard_url expands the CSRF origin
    # set for a remote URL, token auth middleware MUST be active.
    if dashboard_url:
        _has_token_auth = any(getattr(mw, "_is_token_auth", False) for mw in app.middlewares)
        if _has_token_auth:
            # Joined to the set already seeded, never in place of it: under --port
            # auto the seeded set also names the served port, and this rebuild
            # names only the requested one, so replacing it would drop those.
            app["allowed_origins"] = app.get("allowed_origins", set()) | build_allowed_origins(
                port,
                local_only,
                configured_host,
                dashboard_url,
                tailnet_host=tailnet_host,
                tailnet_https_port=tailnet_https_port,
            )
            logger.info(
                "dashboard_url=%s: added to CSRF allowed origins (token auth verified)",
                dashboard_url,
            )
        else:
            logger.error(
                "dashboard_url=%s requires token auth — refusing to start without it. "
                "Enable Slack or remove dashboard.url from config.",
                dashboard_url,
            )
            raise RuntimeError("dashboard_url requires token auth middleware")


def _install_api_middlewares(
    app: web.Application,
    *,
    deny_audit_middleware: Callable,
    host_validation_middleware: Callable,
    csrf_middleware: Callable,
    internal_secret: str,
    port: int,
    local_only: bool,
    tailnet_trust: tailnet_live.TrustSource,
) -> None:
    """Install the headless (``--slack-only``) API server's middleware chain on *app*.

    At parity with :func:`_install_dashboard_middlewares` over the MCP route surface
    both servers mount: route latency outermost, then the shared-user arrival record,
    the relay-path header rule, the client-sent relay-header strip just inside it, the
    deny-audit boundary, the ``Host`` barrier, the compressed-body refusal, CSRF,
    token auth with no SPA shell, the redaction audience, the SEL request audit, the
    shared-user owner-data refusal and the per-slot ownership checkpoint.
    ``_register_workflow_lifecycle`` appends its gate after it.
    """
    # SEL audit middleware — log mutating MCP tool calls
    _sel_methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}

    @web.middleware  # type: ignore[misc]
    async def sel_audit_middleware(
        request: web.Request,
        handler: object,
    ) -> web.StreamResponse:
        if request.method in _sel_methods and request.path.startswith("/api/"):
            # Claim only what this middleware records — same contract as the
            # dashboard's (see origin.AUDIT_CLAIMED_KEY): its except arm owns a
            # refusal raised below this point, and a request it does not log is
            # left unclaimed so the boundary can record one.
            mark_audit_claimed(request)
            # ``sel`` resolves through the server module's globals; no in-function
            # import needed (the host and CSRF barriers read it the same way).
            # Same forwarder distinction as the dashboard chain's: this server is
            # reached the same way, so its records must be readable the same way.
            actor = audit_actor(request, "mcp_tool")
            # Imported in the function: it runs on the server module's globals,
            # which do not bind this name.
            from kiro_crew.dashboard.origin import AUDIT_COUNTED_KEY

            async def _audit_row(**row: Any) -> None:
                # On a cold SEL the row is written on a worker, as in the dashboard
                # chain's request audit, so no setup retry runs on the loop.
                forwarded = is_proxied_request(request)

                def _write() -> None:
                    sel().log_api_access(
                        caller=actor,
                        forwarded=forwarded,
                        operation=f"{request.method} {request.path}",
                        resources=request.path,
                        **row,
                    )

                if sel_is_warm():
                    _write()
                else:
                    await asyncio.to_thread(_write)

            try:
                resp = await handler(request)  # type: ignore[operator]
                # A counted refusal's record is its summary row (origin.AUDIT_COUNTED_KEY).
                if request.get(AUDIT_COUNTED_KEY):
                    return resp  # type: ignore[return-value]
                await _audit_row(outcome="ok" if resp.status < 400 else "error")
                return resp  # type: ignore[return-value]
            except Exception as exc:
                await _audit_row(outcome="error", error=str(exc)[:200])
                raise
        return await handler(request)  # type: ignore[operator]

    from kiro_crew.dashboard.redaction_audience import redaction_audience_middleware
    from kiro_crew.dashboard.shared_turn import (
        shared_turn_arrival_middleware,
        shared_turn_owner_data_middleware,
    )

    # The same strict set as start_dashboard's, read when this chain is built.
    strict_internal_paths = _strict_internal_api_paths()
    # Explicit ordering mirrors start_dashboard: latency → shared-user arrival →
    # relay rule → relay strip → deny-audit → host → compressed body → csrf → token →
    # redaction audience → audit → shared-user refusal → slot ownership.
    app.middlewares[:] = [
        # Outermost: privacy-safe, bounded-cardinality per-route latency (rec #1).
        # The MCP routes are registered AFTER this assignment, so the middleware
        # captures its route-template set LAZILY on the first request (by which
        # point every route is registered) — see make_route_latency_middleware.
        make_route_latency_middleware(),
        # Same shared-user arrival record as the dashboard chain: a Slack-only
        # gateway serves the same tools to the same turns.
        shared_turn_arrival_middleware,
        # Same relay-path header rule as the dashboard chain. This server builds no
        # relay ingress, so the layer hands every request on to the strip below.
        relay_ingress_middleware(strict_internal_paths=strict_internal_paths),
        # Same client-sent relay-header strip as the dashboard chain, just inside
        # the rule and ahead of every barrier, auth layer and handler.
        relay_header_strip_middleware,
        # Outer to every barrier that can refuse: a pre-audit 403 is recorded by
        # POSITION here, not by each deny site remembering to.
        deny_audit_middleware,
        host_validation_middleware,
        # 415 for compressed request bodies — same rationale as start_dashboard
        # (the hardened runner never decompresses; see dashboard.slowloris).
        reject_compressed_body_middleware,
        csrf_middleware,
        token_auth_middleware(
            internal_paths=strict_internal_paths,
            mixed_internal_paths=_mixed_internal_api_paths(),
            internal_secret=internal_secret,
            port=port,
            local_only=local_only,
            # No SPA shell in headless mode: a no-token request must be denied
            # outright, never served an HTML shell (there is no UI to boot).
            spa_shell_handler=None,
            tailnet_trust=tailnet_trust,
        ),
        # Same audience rule as the dashboard chain, right after token auth.
        redaction_audience_middleware,
        sel_audit_middleware,
        # Same owner-data refusal as the dashboard chain.
        shared_turn_owner_data_middleware,
        # Same per-slot app-ownership checkpoint as the dashboard chain, so a
        # per-slot route registered on this server is decided the same way.
        slot_ownership_middleware,
    ]
    _insert_lts_gate(app, spa_shell_handler=None)


def _insert_lts_gate(app: web.Application, *, spa_shell_handler: Any) -> None:
    """Put the LTS gate right after token auth. Nothing in an ``oss`` build.

    Inner to token auth so it only narrows what token auth admitted, and outer
    to the SEL request audit so its raised 403 is recorded by ``deny_audit``.
    """
    from kiro_crew.dashboard.lts_gate_middleware import lts_gate_middleware_for

    gate_mw = lts_gate_middleware_for(app, spa_shell_handler=spa_shell_handler)
    if gate_mw is None:
        return
    index = next(
        (i for i, mw in enumerate(app.middlewares) if getattr(mw, "_is_token_auth", False)),
        None,
    )
    if index is None:
        raise RuntimeError("LTS build: no token auth middleware to place the gate after")
    app.middlewares.insert(index + 1, gate_mw)
