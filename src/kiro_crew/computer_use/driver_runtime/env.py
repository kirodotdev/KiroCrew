"""The driver's environment: an allowlist, with telemetry and update checks forced off.

``cua-driver`` reads its switches from the environment, and two defaults point the
wrong way for Kiro Crew: routine telemetry is ON (an event per MCP tool call to a
hosted analytics endpoint) and a long-lived ``mcp`` process polls GitHub for new
releases. Its own config file and telemetry id live under ``~/.cua-driver`` unless
``CUA_DRIVER_RS_HOME`` points elsewhere.

:func:`driver_env` is the ONE function that builds the child's environment, so
the fence is pinned by a single test. It starts from nothing and copies only the
desktop allowlist (:func:`kiro_crew.computer_use.desktop_env.desktop_env`: what a
desktop client needs to find the display, the session bus and the user's locale),
then forces :data:`FORCED_ENV` over the top. Cloud credentials, proxy settings,
tokens and every inherited ``CUA_*`` variable are therefore absent by
construction: the driver needs no network at all.

Upstream reads telemetry consent in this order: ``DO_NOT_TRACK``, then
``CUA_DRIVER_RS_TELEMETRY_ENABLED``, ``CUA_TELEMETRY_ENABLED``, ``CUA_TELEMETRY``,
then a config file under ``CUA_HOME`` (default ``~/.cua``), then the persisted
setting under the driver home. All four variables are set, and both homes point
at the private directory, so no user-level file can turn it back on.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from kiro_crew.computer_use.desktop_env import desktop_env

#: Variable naming the driver's private home (config, ids, caches).
HOME_ENV = "CUA_DRIVER_RS_HOME"
#: Variable naming the home of the shared upstream config file telemetry consults.
SHARED_HOME_ENV = "CUA_HOME"

#: Values forced over anything the base carries.
FORCED_ENV: Mapping[str, str] = {
    "CUA_DRIVER_RS_TELEMETRY_ENABLED": "0",
    "CUA_TELEMETRY_ENABLED": "0",
    "CUA_TELEMETRY": "0",
    "DO_NOT_TRACK": "1",
    "CUA_DRIVER_RS_UPDATE_CHECK": "false",
    # The promptless default agent-authorization mode. Named so an inherited
    # value can never select the mode that bypasses approvals.
    "CUA_DRIVER_PERMISSION_MODE": "standard",
}


def driver_env(
    base: Mapping[str, str],
    home: "str | os.PathLike[str]",
    *,
    case_insensitive: "bool | None" = None,
) -> dict[str, str]:
    """The environment the driver child is started with.

    *base* is the gateway's own environment; only allowlisted names survive.
    *home* is the private driver home (``<data-home>/computer-use/home``); it
    becomes both ``CUA_DRIVER_RS_HOME`` and ``CUA_HOME``. *case_insensitive*
    defaults to the host's convention (Windows environment names are not
    case-sensitive, so ``Path`` must match ``PATH`` there).
    """
    env = desktop_env(base, case_insensitive=case_insensitive)
    env.update(FORCED_ENV)
    private = str(Path(home))
    env[HOME_ENV] = private
    env[SHARED_HOME_ENV] = private
    return env


__all__ = [
    "FORCED_ENV",
    "HOME_ENV",
    "SHARED_HOME_ENV",
    "driver_env",
]
