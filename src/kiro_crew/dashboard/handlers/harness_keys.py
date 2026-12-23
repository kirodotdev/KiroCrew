"""The provider keys an agent harness's own card stores: write-only, harness-owned names.

Settings > Agent Harness has a card per harness that signs in with a key Kiro Crew
keeps for it (Strands' Model provider, DeepSeek Harness's Provider key). The card
stores the key in the secret vault and maps it into the harness's env map
(``agent.strands_env``, ``agent.deepseek_env``) with the config PATCH.

* ``GET /api/harness-keys``: ``{"names": [...]}``, the vault names the cards can
  tell are stored: every harness-owned name (:data:`HARNESS_KEY_NAME_RE`) and every
  name one of the two env maps references. Names only, never a value.
* ``POST /api/harness-keys`` ``{"name", "value"}``: store *value* under a
  harness-owned *name*. Nothing is ever read back.

These routes, not ``/api/secrets``: the vault's listing, reading and arbitrary
names stay where they are; what crosses here is one key, inbound, under a name only
a harness card uses.

Who may: the machine owner (``is_host_owner_dashboard_request``). A Shared Crew
teammate is refused, as the vault refuses them.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from aiohttp import web

from kiro_crew.config.paths import data_home
from kiro_crew.secrets import SecretVault

logger = logging.getLogger(__name__)

#: The vault names a harness card stores under: ``STRANDS_<ENV>`` for each Strands
#: provider variable (``strandsVaultName``) and DeepSeek Harness's one key.
HARNESS_KEY_NAME_RE = re.compile(r"\A(?:STRANDS_[A-Z][A-Z0-9_]{0,127}|DEEPSEEK_HARNESS_API_KEY)\Z")
#: The env maps whose references the listing reports on.
HARNESS_ENV_MAPS = ("strands_env", "deepseek_env")
_SECRET_REF_PREFIX = "secret://"
_MAX_VALUE_CHARS = 16384

CODE_NOT_ALLOWED = "harness_key_not_allowed"
CODE_INVALID_NAME = "invalid_harness_key_name"
CODE_INVALID_VALUE = "invalid_harness_key_value"


async def audit_request(
    request: web.Request, operation: str, outcome: str, error: str = ""
) -> None:
    """Audit one harness sign-in request: who, what, how it ended. Never a value."""
    from kiro_crew.sel import sel

    caller = str(request.get("user") or "anonymous")

    def _log() -> None:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=request.path,
            error=error,
        )

    try:
        await asyncio.to_thread(_log)
    except Exception:  # noqa: BLE001 - the decision stands either way
        logger.debug("could not audit %s", operation, exc_info=True)


async def _refuse(request: web.Request, operation: str) -> web.Response | None:
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    if is_host_owner_dashboard_request(request):
        return None
    await audit_request(request, operation, "denied", CODE_NOT_ALLOWED)
    return web.json_response(
        {
            "error": "Only this Crew's owner can store an agent harness key.",
            "code": CODE_NOT_ALLOWED,
        },
        status=403,
    )


def _referenced_names() -> set[str]:
    """Vault names the harness env maps reference. Blocking."""
    from kiro_crew.config.loader import KiroCrewConfig

    agent = KiroCrewConfig.load().agent
    names: set[str] = set()
    for attr in HARNESS_ENV_MAPS:
        mapping: Any = getattr(agent, attr, None) or {}
        for value in mapping.values() if isinstance(mapping, dict) else ():
            if isinstance(value, str) and value.startswith(_SECRET_REF_PREFIX):
                name = value[len(_SECRET_REF_PREFIX) :]
                names.add(name.split("#", 1)[0])
    return names


def _listed_names() -> list[str]:
    """Stored harness-owned and harness-referenced vault names, sorted. Blocking."""
    stored = SecretVault(data_home()).list_names()
    referenced = _referenced_names()
    return sorted(n for n in stored if HARNESS_KEY_NAME_RE.match(n) or n in referenced)


async def api_harness_keys_list(request: web.Request) -> web.Response:
    """GET /api/harness-keys -- which harness keys are stored, by name."""
    denied = await _refuse(request, "harness_keys.list")
    if denied is not None:
        return denied
    try:
        names = await asyncio.to_thread(_listed_names)
    except (OSError, ValueError) as exc:
        logger.warning("harness key listing failed: %s", exc)
        return web.json_response(
            {"error": "The vault could not be read.", "code": "vault_unreadable"}, status=500
        )
    return web.json_response({"names": names})


async def api_harness_keys_set(request: web.Request) -> web.Response:
    """POST /api/harness-keys -- store one harness key under its harness-owned name."""
    denied = await _refuse(request, "harness_keys.set")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"error": "Invalid JSON body", "code": "invalid_json"}, status=400)
    name = body.get("name") if isinstance(body, dict) else None
    value = body.get("value") if isinstance(body, dict) else None
    if not isinstance(name, str) or not HARNESS_KEY_NAME_RE.match(name):
        return web.json_response(
            {"error": "Not a harness key name.", "code": CODE_INVALID_NAME}, status=400
        )
    # Checked stripped, stored as typed: a key may carry whitespace of its own.
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_VALUE_CHARS:
        return web.json_response(
            {"error": "The key is empty or too long.", "code": CODE_INVALID_VALUE}, status=400
        )
    try:
        await SecretVault(data_home()).set(name, value)
    except OSError as exc:
        logger.warning("harness key %s not stored: %s", name, exc)
        await audit_request(request, "harness_keys.set", "failed", "vault_write_failed")
        return web.json_response(
            {"error": "Could not save to the vault.", "code": "vault_write_failed"}, status=500
        )
    await audit_request(request, "harness_keys.set", "success")
    return web.json_response({"ok": True, "name": name})


def setup_harness_keys_routes(app: web.Application) -> None:
    app.router.add_get("/api/harness-keys", api_harness_keys_list)
    app.router.add_post("/api/harness-keys", api_harness_keys_set)
