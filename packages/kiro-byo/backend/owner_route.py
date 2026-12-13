"""Reuse Crew's authenticated dashboard-owner gate for BYO administration.

The App route registry authenticates routing, not the ownership of global
settings or every record exposed by an App. This adapter never invents a
principal, reads a user-supplied identity, or caches the host's decision.
"""
from __future__ import annotations
from functools import wraps
from typing import Any, Callable

from aiohttp import web


# Existing native install/integration handlers already call the host gate.
# Localized strings are public UI resources. Gaia is deliberately unchanged.
_ALREADY_GATED = frozenset({
    '/engine-panel/install', '/integration/install', '/integration/uninstall',
})


def owner_protected(method: str, path: str) -> bool:
    del method
    return not (path == '/locales/{locale}' or path in _ALREADY_GATED
                or path == '/rsi' or path.startswith('/rsi/'))


def protect_owner_route(handler: Callable[..., Any], operation: str) -> Callable[..., Any]:
    @wraps(handler)
    async def wrapped(request: web.Request, ctx: Any) -> web.Response:
        gate = getattr(ctx, 'require_owner', None)
        if not callable(gate):
            return web.json_response({'code': 'owner_only', 'error': 'Crew owner authorization unavailable'}, status=403)
        refusal = await gate(request, operation)
        if refusal is not None:
            return refusal
        return await handler(request, ctx)
    return wrapped
