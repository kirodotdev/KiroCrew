"""``/api/mcp/sources``: the list of catalogs the MCP page searches.

``GET`` lists every source with its state, ``POST`` adds a registry of the owner's own,
``PATCH`` edits or switches one, ``DELETE`` removes an added one. All four pass the owner
gate: the list names an organization's own hosts, and each write decides where installable
servers come from. A Shared Crew teammate reads the list and changes nothing
(``teammate_rules``, ``saved_credentials.write``). A source's key is write-only: no response
holds it, only ``keySet``.

Adding a source, or changing its address or key, asks the address first and saves
nothing unless it answers as an MCP registry. Removing a key asks nothing. The file, the
vault and the address rules are :mod:`kiro_crew.mcp_store_sources`'; the providers are
built in :mod:`kiro_crew.dashboard.handlers.mcp_discover`, whose registry each change
drops.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Any

from aiohttp import web

from kiro_crew import mcp_store_sources as store
from kiro_crew.dashboard.handlers import mcp_discover
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.external_text import redact_external_text
from kiro_crew.mcp_providers.base import McpProvider, ProviderUnavailableError
from kiro_crew.mcp_providers.custom import SourceRefusal, check_builtin_registry, check_registry
from kiro_crew.mcp_providers.docker_catalog import DockerCatalogProvider
from kiro_crew.mcp_providers.official import RegistryApiProvider
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: A source that has not answered by then is listed as unreachable, so one dead address
#: never holds the list.
_CHECK_TIMEOUT_SECS = 6.0
#: How long one answer stands in for the next, so opening the list again is instant.
_CHECK_TTL_SECS = 60.0

#: ``(source id, address, key saved)`` -> ``(when, status, message)`` of the last check.
_checks: dict[tuple[str, str, bool], tuple[float, str, str]] = {}

_STATUS_OF_CODE = {
    "not_found": 404,
    "duplicate": 409,
    "name_taken": 409,
    "changed": 409,
    "too_many": 409,
    "blocked_by_policy": 403,
    "invalid_url": 400,
    "url_has_credentials": 400,
    "url_has_query": 400,
    "invalid_name": 400,
    "invalid_key": 400,
    "invalid_enabled": 400,
    "not_editable": 400,
}
_BLOCKED_TEXT = "Your organization's policy does not allow this source."
_UNREADABLE_TEXT = (
    "Kiro Crew cannot read its list of sources. Until it can, changes are not saved and a "
    "search may find nothing."
)


def _refusal(exc: SourceRefusal, op: str) -> web.Response:
    """*exc* as the wire answer. 422: a sound request whose address did not check out."""
    _audit(op, "denied", exc.code)
    return web.json_response(
        {"error": exc.message, "code": exc.code}, status=_STATUS_OF_CODE.get(exc.code, 422)
    )


def _audit(op: str, outcome: str, resources: str) -> None:
    sel().log_api_access(
        caller="dashboard",
        operation=op,
        outcome=outcome,
        source="dashboard",
        resources=resources,
    )


def _store_failed(op: str, exc: Exception) -> web.Response:
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the error class only, never a key
    logger.warning("%s: nothing saved (%s)", op, type(exc).__name__)
    _audit(op, "error", type(exc).__name__)
    return web.json_response(
        {"error": "The list of sources cannot be saved right now.", "code": "store_failed"},
        status=503,
    )


async def _owner(request: web.Request, op: str) -> web.Response | None:
    # Body-scope import, like the sibling gates in this package: ``source_providers``
    # reaches back into sibling handler modules.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    return await require_owner_dashboard_request(request, op)


def _admitted(source_id: str, url: str) -> bool:
    from kiro_crew.dashboard.handlers._shared import admits_registry

    return admits_registry("mcp", source_id, url)


async def _checked(
    source_id: str, url: str, key_set: bool, ask: Any, *, fresh: bool = False
) -> tuple[str, str]:
    """``(status, message)`` of a switched-on, admitted source, asked at most once a minute."""
    slot = (source_id, url, key_set)
    last = _checks.get(slot)
    if last is not None and not fresh and time.monotonic() - last[0] < _CHECK_TTL_SECS:
        return last[1], last[2]
    try:
        await asyncio.wait_for(ask(), _CHECK_TIMEOUT_SECS)
        status, message = "ok", ""
    except SourceRefusal as exc:
        status = "needs_key" if exc.code == "needs_key" else "unreachable"
        message = exc.message
    except asyncio.TimeoutError:
        status, message = "unreachable", "The source did not answer in time."
    except ProviderUnavailableError:
        status, message = "unreachable", "Kiro Crew cannot reach this source right now."
    except Exception:  # noqa: BLE001 - one source's failure never costs the list
        logger.warning("MCP source %s could not be checked", source_id, exc_info=True)
        status, message = "unreachable", "Kiro Crew cannot reach this source right now."
    for old in [s for s in _checks if s[0] == source_id]:
        del _checks[old]
    _checks[slot] = (time.monotonic(), status, message)
    return status, message


async def _row(
    source_id: str,
    name: str,
    url: str,
    kind: str,
    *,
    off: frozenset[str],
    ask: Any,
    readable: bool = True,
    gated: bool = True,
    key_required: bool = False,
    key_set: bool = False,
    fresh: bool = False,
) -> dict[str, Any]:
    enabled = source_id not in off
    if gated and not await asyncio.to_thread(_admitted, source_id, url):
        status, message = "blocked", _BLOCKED_TEXT
    elif not readable:
        status, message = "unreachable", _UNREADABLE_TEXT
    elif not enabled:
        status, message = "off", ""
    else:
        status, message = await _checked(source_id, url, key_set, ask, fresh=fresh)
    return {
        "id": source_id,
        "name": name,
        "url": url,
        "kind": kind,
        "enabled": enabled,
        "editable": kind == "custom",
        "removable": kind == "custom",
        "keyRequired": key_required,
        "keySet": key_set,
        "status": status,
        "message": message,
    }


def _answers(provider: McpProvider) -> Any:
    """The check of a built-in source: a request of its own, sent the way its searches go,
    never what a search already read. A registry must answer as one: its search reads a
    wrong answer as no match."""
    if isinstance(provider, RegistryApiProvider):
        return lambda: check_builtin_registry(provider)
    if isinstance(provider, DockerCatalogProvider):
        return provider.check
    return lambda: provider.search("", limit=1)


async def _custom_row(
    source: store.CustomSource, off: frozenset[str], keys: frozenset[str], *, fresh: bool = False
) -> dict[str, Any]:
    async def _ask() -> None:
        await check_registry(source.url, await asyncio.to_thread(store.read_key, source))

    return await _row(
        source.id,
        source.name,
        source.url,
        "custom",
        off=off,
        ask=_ask,
        key_required=source.key_required,
        key_set=store.has_key(source, keys),
        fresh=fresh,
    )


async def _rows() -> list[dict[str, Any]]:
    """Every source, in the order they are searched."""
    state, keys = await asyncio.to_thread(lambda: (store.load(), store.saved_key_names()))
    rows = [
        _row(
            p.name,
            p.display_name,
            str(getattr(p, "api_base", "")),
            "builtin",
            off=state.off,
            ask=_answers(mcp_discover.built_provider(p.name) or p),
            readable=state.readable,
        )
        for p in store.builtin_providers()
    ]
    rows += [_custom_row(source, state.off, keys) for source in state.custom]
    manager = await asyncio.to_thread(_package_manager)
    if manager is not None:

        async def _ready() -> None:
            return None

        # Not a registry address, so the registry policy has nothing to judge
        # (``mcp_discover._build_registry``).
        rows.append(
            _row(
                manager.name,
                redact_external_text(manager.display_name),
                "",
                "edition",
                off=state.off,
                ask=_ready,
                readable=state.readable,
                gated=False,
            )
        )
    return list(await asyncio.gather(*rows))


def _package_manager() -> McpProvider | None:
    """The edition's package manager as a source, or ``None`` on a build without one."""
    from kiro_crew.dashboard.handlers._shared import _capability_manager
    from kiro_crew.mcp_providers.capability import CapabilityProvider

    provider = CapabilityProvider(_capability_manager)
    return provider if provider.is_available() else None


async def api_mcp_sources(request: web.Request) -> web.Response:
    """GET /api/mcp/sources -> ``{"sources": [...]}``, each with its state now."""
    denied = await _owner(request, "mcp_sources")
    if denied is not None:
        return denied
    return web.json_response({"sources": await _rows()})


def _text(body: dict[str, Any], field: str, limit: int) -> str | None:
    """The string *body* holds under *field*, ``None`` when it has none."""
    value = body.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise SourceRefusal(f"invalid_{field}", f"'{field}' is text of at most {limit} characters.")
    return value.strip()


def _key(body: dict[str, Any]) -> str | None:
    """The key in *body*: ``None`` keeps the saved one, ``""`` removes it."""
    key = _text(body, "key", store.MAX_KEY_CHARS)
    if key and not (key.isascii() and key.isprintable()):
        raise SourceRefusal("invalid_key", "A key is plain letters, digits and symbols.")
    return key


async def _proved(source: store.CustomSource, key: str) -> store.CustomSource:
    """*source* once its address answered as a registry, with whether it needs a key.

    Asked without the key first: that is what tells a source that needs one from a
    source that only takes one.
    """
    if not await asyncio.to_thread(_admitted, source.id, source.url):
        raise SourceRefusal("blocked_by_policy", _BLOCKED_TEXT)
    try:
        await check_registry(source.url)
        needs_key = False
    except SourceRefusal as exc:
        if exc.code != "needs_key" or not key:
            raise
        needs_key = True
    if key:
        await check_registry(source.url, key)
    return replace(source, key_required=needs_key)


async def _saved(source_id: str, op: str) -> dict[str, Any]:
    """The answer for the source just written: its row. The registry is built again on the next search."""
    mcp_discover.reset_registry()
    _audit(op, "ok", source_id)
    state, keys = await asyncio.to_thread(lambda: (store.load(), store.saved_key_names()))
    source = state.find(source_id)
    if source is not None:
        row = await _custom_row(source, state.off, keys, fresh=True)
    else:
        row = next((r for r in await _rows() if r["id"] == source_id), {})
    return {"source": row}


async def api_mcp_source_add(request: web.Request) -> web.Response:
    """POST /api/mcp/sources ``{name, url, key?}`` -> 201 ``{"source": ...}``."""
    op = "mcp_source_add"
    denied = await _owner(request, op)
    if denied is not None:
        return denied
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    try:
        url = store.clean_url(_text(body, "url", store.MAX_URL_CHARS) or "")
        name = store.clean_name(_text(body, "name", 200) or "")
        key = _key(body) or ""
        source = store.new_source(name, url, key_required=False)
        store.refuse_duplicate(await asyncio.to_thread(store.load), source)
        source = await _proved(source, key)
        await asyncio.to_thread(store.add, source, key)
    except SourceRefusal as exc:
        return _refusal(exc, op)
    except (OSError, ValueError, store.SourcesUnreadable) as exc:
        return _store_failed(op, exc)
    return web.json_response(await _saved(source.id, op), status=201)


async def _known_ids() -> set[str]:
    ids = {p.name for p in store.builtin_providers()}
    manager = await asyncio.to_thread(_package_manager)
    return ids if manager is None else ids | {manager.name}


async def api_mcp_source_update(request: web.Request) -> web.Response:
    """PATCH /api/mcp/sources/{id} ``{name?, url?, key?, enabled?}`` -> ``{"source": ...}``.

    Every source can be switched on and off; only an added one has a name, address and
    key to change. ``key: ""`` removes the saved key. A new address on the same host
    keeps it; one on another host starts without.
    """
    op = "mcp_source_update"
    denied = await _owner(request, op)
    if denied is not None:
        return denied
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    source_id = request.match_info["id"]
    try:
        enabled = body.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise SourceRefusal("invalid_enabled", "'enabled' is true or false.")
        edited = any(body.get(field) is not None for field in ("name", "url", "key"))
        old = (await asyncio.to_thread(store.load)).find(source_id)
        if old is None:
            if source_id not in await _known_ids():
                raise SourceRefusal("not_found", "This source is not in the list any more.")
            if edited:
                raise SourceRefusal(
                    "not_editable", "This source comes with Kiro Crew; it can only be switched off."
                )
        if old is not None and edited:
            await _edit(old, body, enabled)
        elif enabled is not None:
            await asyncio.to_thread(store.set_enabled, source_id, enabled)
    except SourceRefusal as exc:
        return _refusal(exc, op)
    except (OSError, ValueError, store.SourcesUnreadable) as exc:
        return _store_failed(op, exc)
    return web.json_response(await _saved(source_id, op))


async def _edit(old: store.CustomSource, body: dict[str, Any], enabled: bool | None) -> None:
    """Save the name, address, key and switch of *body* over *old* together.

    A new address or key is proved first. Taking the key away is not: a registry that
    needs one answers that it does, and the row then says so.
    """
    raw_url = _text(body, "url", store.MAX_URL_CHARS)
    key = _key(body)
    name = store.clean_name(_text(body, "name", 200) or "") or old.name
    source = replace(old, name=name, url=store.clean_url(raw_url) if raw_url else old.url)
    kept: str | None = None
    if source.url != old.url or key:
        if key is None:
            # The saved key goes along only to the host it was saved for.
            kept = await asyncio.to_thread(store.read_key, source)
        source = await _proved(source, key or kept or "")
    await asyncio.to_thread(
        store.update, source, key=key, was=old, proved_with=kept, enabled=enabled
    )


async def api_mcp_source_remove(request: web.Request) -> web.Response:
    """DELETE /api/mcp/sources/{id} -> ``{"ok": true}``. Servers installed from it stay."""
    op = "mcp_source_remove"
    denied = await _owner(request, op)
    if denied is not None:
        return denied
    source_id = request.match_info["id"]
    try:
        if source_id in await _known_ids():
            raise SourceRefusal(
                "not_editable", "This source comes with Kiro Crew; it can only be switched off."
            )
        await asyncio.to_thread(store.remove, source_id)
    except SourceRefusal as exc:
        return _refusal(exc, op)
    except (OSError, ValueError, store.SourcesUnreadable) as exc:
        return _store_failed(op, exc)
    mcp_discover.reset_registry()
    _audit(op, "ok", source_id)
    return web.json_response({"ok": True})
