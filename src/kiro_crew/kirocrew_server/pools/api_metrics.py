"""The admin's half of the metrics export: the JSON numbers and the scraper tokens.

``GET /api/v1/metrics`` is :func:`.metrics.snapshot` for an administrator (the
portal's Monitoring view). The ``pcs_metrics_`` tokens a Prometheus scraper or
the CloudWatch agent presents at ``/metrics`` are minted, listed and revoked
under ``/api/v1/admin/metrics-tokens``; a token's secret is in the minting
answer only, and every mint and revoke is an audit row.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.kirocrew_server.api_common import (
    ACCESS_ADMIN,
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    member_of,
    no_content,
    not_found,
    read_body,
)
from kiro_crew.kirocrew_server.api_openapi import list_of, ref, wrap
from kiro_crew.kirocrew_server.pools.metrics import snapshot
from kiro_crew.kirocrew_server.store import StoreError

_TOKEN_PATH = "/admin/metrics-tokens"
TOKEN_BODY = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name"],
    "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 80}},
}


async def get_metrics(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    return json_ok({"metrics": await call(ctx, snapshot, ctx)})


async def list_tokens(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    tokens = await call(ctx, ctx.store.metrics_tokens)
    return json_ok({"tokens": [t.to_public() for t in tokens]})


async def create_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, TOKEN_BODY)
    try:
        token, secret = await call(
            ctx, ctx.store.create_metrics_token, body["name"].strip(), member.id
        )
    except StoreError as exc:
        raise ApiError(409, exc.code, str(exc)) from None
    await call(ctx, ctx.audit, member, "metrics_token.create", token.id, name=token.name)
    return json_ok({"token": token.to_public(), "secret": secret}, created=True)


async def revoke_token(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    token_id = request.match_info["token_id"]
    if not await call(ctx, ctx.store.revoke_metrics_token, token_id):
        raise not_found("metrics token")
    await call(ctx, ctx.audit, member, "metrics_token.revoke", token_id)
    return no_content()


ROUTES: list[Route] = [
    Route(
        "GET",
        "/metrics",
        get_metrics,
        "getMetrics",
        "Runner-pool numbers as JSON: per pool, leases, runners, slots and recent waits",
        access=ACCESS_ADMIN,
        tag="pools",
        response=wrap("metrics", ref("Metrics")),
    ),
    Route(
        "GET",
        _TOKEN_PATH,
        list_tokens,
        "listMetricsTokens",
        "The tokens that may read /metrics",
        access=ACCESS_ADMIN,
        tag="pools",
        response=list_of("tokens", "MetricsToken"),
    ),
    Route(
        "POST",
        _TOKEN_PATH,
        create_token,
        "createMetricsToken",
        "Mint a token a scraper reads /metrics with; its secret is in this answer only",
        access=ACCESS_ADMIN,
        tag="pools",
        body=TOKEN_BODY,
        session_only=True,
        response={
            "type": "object",
            "properties": {"token": ref("MetricsToken"), "secret": {"type": "string"}},
            "required": ["token", "secret"],
        },
        status=201,
    ),
    Route(
        "DELETE",
        _TOKEN_PATH + "/{token_id}",
        revoke_token,
        "revokeMetricsToken",
        "Revoke a metrics token",
        access=ACCESS_ADMIN,
        session_only=True,
        tag="pools",
        status=204,
    ),
]

__all__ = ["ROUTES", "TOKEN_BODY"]
