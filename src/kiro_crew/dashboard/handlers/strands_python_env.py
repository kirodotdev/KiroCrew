"""Dashboard handlers for the Strands project's Python environment (Settings > Agent Harness).

* ``GET /api/strands-python-env`` -- whether the environment is ready, the pinned
  and installed release of each pinned package, whether one is behind its pin, and
  the state of an install this gateway is running.
* ``POST /api/strands-python-env/install`` -- create the environment if needed and
  install the pins into it, in the background. The body may name one ``https``
  package index (``{"index_url": "https://..."}``) for pip. Owner-only and
  SEL-audited: it writes the gateway-owned ``pi-gate`` leaf and installs packages
  the Strands harness then runs.

The job runs in the GATEWAY process, outside every agent sandbox, the only place the
``pi-gate`` leaf is writable. One install per gateway at a time: a second POST while
one runs answers the running one's state. The state lives on the aiohttp app, as for
the KAS engine install (``handlers/kas_bundle.py``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

_STATE_KEY = "strands_python_env_install"
_OPERATION = "strands_python_env_install"
_READ_OPERATION = "strands_python_env_status"


def _install_state(app: web.Application) -> dict[str, Any]:
    state = app.get(_STATE_KEY)
    if not isinstance(state, dict):
        state = {"task": None, "error": "", "error_code": ""}
        app[_STATE_KEY] = state
    return state


def _installing(state: dict[str, Any]) -> bool:
    task = state.get("task")
    return isinstance(task, asyncio.Task) and not task.done()


async def _payload(app: web.Application) -> dict[str, Any]:
    from kiro_crew.agent_sdk.strands_python_env import strands_python_env_status

    state = _install_state(app)
    fields = await asyncio.to_thread(strands_python_env_status)
    installing = _installing(state)
    fields["installing"] = installing
    fields["error"] = "" if installing else str(state.get("error") or "")
    # A known cause (``StrandsPythonEnvError.code``) the card words as one step.
    fields["error_code"] = "" if installing else str(state.get("error_code") or "")
    return fields


async def api_strands_python_env_status(request: web.Request) -> web.Response:
    denial = await require_owner_dashboard_request(request, _READ_OPERATION)
    if denial is not None:
        return denial
    return web.json_response(await _payload(request.app))


async def _audit(request: web.Request, outcome: str, resources: str, error: str = "") -> None:
    user = request.get("user", "")

    def _log() -> None:
        sel().log_api_access(
            caller=str(user) if user else "dashboard-user",
            operation=_OPERATION,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(_log)
    except Exception:
        logger.debug("Could not audit Strands Python env install", exc_info=True)


async def _install_task(state: dict[str, Any], index_url: str) -> None:
    from kiro_crew.agent_sdk.backend_install import forget_probe
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_STRANDS
    from kiro_crew.agent_sdk.strands_python_env import (
        StrandsPythonEnvError,
        install_strands_python_env,
    )

    try:
        venv = await asyncio.to_thread(install_strands_python_env, index_url)
        logger.info("Strands Python environment installed at %s", venv)
    except StrandsPythonEnvError as exc:
        state["error"] = str(exc)
        state["error_code"] = exc.code
        logger.warning("Strands Python environment install failed: %s", exc)
    except Exception:
        state["error"] = "The Strands Python environment install failed; see the gateway log."
        logger.exception("Strands Python environment install failed")
    finally:
        # The Agent Harness panel's Strands row answers from the install probe, whose
        # cached verdict would otherwise outlive the install (or a half-done one) for
        # the TTL.
        forget_probe(ACP_BACKEND_STRANDS)


async def api_strands_python_env_install(request: web.Request) -> web.Response:
    """POST /api/strands-python-env/install -- ``{"index_url"?: "https://..."}``."""
    from kiro_crew.agent_sdk.strands_python_env import index_url_issue

    denial = await require_owner_dashboard_request(request, _OPERATION)
    if denial is not None:
        return denial
    try:
        body = await request.json() if request.can_read_body else {}
    except (ValueError, UnicodeDecodeError):
        body = None
    index_url = body.get("index_url", "") if isinstance(body, dict) else None
    if not isinstance(index_url, str):
        return web.json_response(
            {"error": "the body must be a JSON object", "code": "invalid_body"}, status=400
        )
    index_url = index_url.strip()
    issue = index_url_issue(index_url) if index_url else ""
    if issue:
        return web.json_response({"error": issue, "code": "invalid_index_url"}, status=400)
    state = _install_state(request.app)
    if not _installing(state):
        state["error"] = ""
        state["error_code"] = ""
        state["task"] = asyncio.create_task(_install_task(state, index_url))
        await _audit(request, "started", index_url or "pypi")
    return web.json_response(await _payload(request.app), status=202)
