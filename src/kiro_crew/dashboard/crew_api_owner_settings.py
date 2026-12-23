"""The Owner route of the gateway-wide settings: ``GET /v1/crew/owner/settings``.

The dashboard's Settings pages are the usual place to read these, and ``kirocrew config
get`` reads them on the gateway's own machine. This route is for an owner's program that is
on another machine or cannot run a command there.

It answers each setting in :data:`SETTINGS` with the value the gateway loads, what
``config.json`` stores, which file sets it and whether it waits for a restart. Each file is
read once and nothing is written.

The list is closed. Nothing about sign-in, credentials, listeners, sandboxing, approval,
deny rules, policy, MCP servers or commands is on it.

Who may call: the machine owner alone. :func:`owner_route` refuses an app credential
``403 owner_only`` and :func:`_host_owner_refusal` refuses a Shared Crew teammate and a
loopback internal caller. While the security event log cannot start, every request is
``503 audit_unavailable``, since a refusal could not be recorded.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import operator
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_owner_bot_config import _error, audit_gated

logger = logging.getLogger(__name__)

READ_OPERATION: Final = "crew_api.owner_settings.read"

_BACKEND: Final = "agent.acp_backend"
_SUBAGENTS: Final = "agent.max_subagents"
_CRON_WORKERS: Final = "cron.max_workers"
#: Every setting this route reads.
SETTINGS: Final = (
    "agent.model",
    "agent.fallback_model",
    _BACKEND,
    _SUBAGENTS,
    _CRON_WORKERS,
    "agent.log_level",
    "timezone",
)


def _file(path: Path) -> dict[str, Any]:
    """The settings file at *path*, in the version the loader parses. BLOCKING.

    One read. Where the sandbox seals the file, that version is the gateway-endorsed copy.
    The loader compares the copy with the file, and may then save the copy anew; a read of
    this route writes nothing, so it takes the copy as it is. A missing file is ``{}``.
    Raises ``OSError`` or ``ValueError`` for a file that is not a settings file.
    """
    from kiro_crew.config import loosening_provenance as provenance

    content = provenance.endorsed_bytes(path.name) if provenance.enforcement_active() else None
    if content is None:
        try:
            content = provenance.read_regular_with_retry(path)
        except FileNotFoundError:
            return {}
    try:
        doc = json.loads(content.decode("utf-8-sig"))
    except RecursionError as exc:
        raise ValueError("nested too deeply") from exc
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")
    return doc


def _entry(doc: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    """Whether *doc* sets *key*, and to what."""
    node: Any = doc
    *sections, leaf = key.split(".")
    for section in sections:
        node = node.get(section) if isinstance(node, dict) else None
    return (True, node[leaf]) if isinstance(node, dict) and leaf in node else (False, None)


def _overrides(overlay: Mapping[str, Any], key: str) -> bool:
    """Whether ``config.local.json`` decides *key*: it sets it, or replaces its section."""
    section, _, leaf = key.partition(".")
    if leaf and section in overlay and not isinstance(overlay[section], dict):
        return True
    return _entry(overlay, key)[0]


def _as_json(value: Any) -> Any:
    """*value*, or its text when it holds a number JSON has no form for, such as ``NaN``."""
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        return json.dumps(value)
    return value


def _loaded_values(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """The value of each listed setting the gateway loads from these two documents.

    The loader's own merge, validation and build, over the sections this route lists. Not
    ``KiroCrewConfig.load()`` or ``read_config_document()``: they read the files again, the
    first saves an old-format file in the new format, and the second can file a security
    event. ``test_the_value_is_the_one_the_loader_gives`` holds the two to one answer.
    """
    from kiro_crew.agent_sdk.backends import backend_to_stored, policy_denied_placeholder
    from kiro_crew.config.loader import MAX_SUBAGENTS_FIXED_FLOOR, config_path
    from kiro_crew.config.loader_pipeline import ConfigDocument, build_config
    from kiro_crew.config.resolution import _deep_merge
    from kiro_crew.config.validation import validate_config_data

    merged = _deep_merge(base, overlay)
    tops = {key.partition(".")[0] for key in SETTINGS}
    data = copy.deepcopy({top: merged[top] for top in tops if top in merged})
    cfg = build_config(
        ConfigDocument(
            ticket=0,
            path=config_path(),
            data=validate_config_data(data),
            loaded=True,
            content_digest=None,
        )
    )
    values = {key: operator.attrgetter(key)(cfg) for key in SETTINGS}
    # The load raises a pin below the floor before it builds; 0 sizes the cap by itself.
    if values[_SUBAGENTS]:
        values[_SUBAGENTS] = max(values[_SUBAGENTS], MAX_SUBAGENTS_FIXED_FLOOR)
    harness = str(values[_BACKEND])
    # A policy that denies every harness keeps one as a placeholder no session starts on.
    values[_BACKEND] = None if policy_denied_placeholder(harness) else backend_to_stored(harness)
    return values


def _snapshot() -> dict[str, Any]:
    """The answer's body, all of it from one read of each file. BLOCKING; writes nothing."""
    from kiro_crew.config.loader import ConfigReadError, config_path
    from kiro_crew.config.loader_locations import config_local_path
    from kiro_crew.executors import cron_pool_size

    try:
        base = _file(config_path())
    except (OSError, ValueError) as exc:
        raise ConfigReadError(f"config.json could not be read: {exc}") from exc
    try:
        overlay = _file(config_local_path())
    except (OSError, ValueError):
        overlay = {}  # The loader leaves such a file out.
    values = _loaded_values(base, overlay)
    settings = {}
    for key in SETTINGS:
        stored, saved = _entry(base, key)
        settings[key] = {
            "value": values[key],
            "saved": _as_json(saved),
            "source": (
                "local_override" if _overrides(overlay, key) else "config" if stored else "default"
            ),
            # The one listed setting that is read at start alone.
            "restart_pending": key == _CRON_WORKERS and values[key] != cron_pool_size(),
        }
    return {"settings": settings}


async def _read(request: web.Request) -> web.StreamResponse:
    if (denied := await _host_owner_refusal(request, READ_OPERATION)) is not None:
        return denied
    from kiro_crew.config.loader import ConfigReadError

    try:
        return web.json_response(await asyncio.to_thread(_snapshot))
    except ConfigReadError:
        return _error(
            request, 500, "config_unreadable", "config.json could not be read as settings"
        )
    except Exception:
        logger.exception("the gateway settings could not be read")
        return _error(request, 500, "internal_error", "the gateway could not answer")


#: ``GET /v1/crew/owner/settings``.
api_owner_settings_read = audit_gated(owner_route(_read, READ_OPERATION), _read)
