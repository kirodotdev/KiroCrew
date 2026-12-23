"""The harness sign-ins a Kiro Crew Server keeps for this person.

A chat placed on a server's runner pool runs its agent on the runner, signed in
with the sign-in the person keeps on that server for the chat's harness
(``kirocrew_server.harness_sign_ins``). The person sets it up from this computer,
when they connect the server or later from Settings: these are the calls this
gateway makes for that, with the same transport and refusals as :mod:`.client`,
plus what this computer could send for a harness: what Settings > Agent Harness
keeps for it (``agent.strands_env``, ``agent.deepseek_env``), and a vault secret
of each variable's name (the Claude Code remote sign-in is kept so), else the
gateway's environment.

No value is ever logged or answered back; :func:`read_sign_ins` returns names and
hints only, as the server does.
"""

from __future__ import annotations

import os
from typing import Any, Optional
from urllib.parse import quote

from kiro_crew.connected_servers.client import (
    API_PREFIX,
    SERVER_ERROR,
    ServerRefused,
    _refused,
    _request,
)

PATH = API_PREFIX + "/me/harness-sign-ins"


def _sign_in_path(harness: str) -> str:
    return PATH + "/" + quote(harness, safe="")


async def read_sign_ins(url: str, token: str) -> dict[str, Any]:
    """``GET /api/v1/me/harness-sign-ins``: ``{"harnesses": [...], "suggested": {h: [names]}}``."""
    status, payload = await _request("GET", url + PATH, token=token)
    if status != 200 or not isinstance(payload, dict):
        raise _refused(status, payload, "harness sign-in")
    rows = payload.get("harnesses")
    suggested = payload.get("suggested")
    return {
        "harnesses": [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else [],
        "suggested": (
            {
                str(h): [str(n) for n in names if isinstance(n, str)]
                for h, names in suggested.items()
                if isinstance(names, list)
            }
            if isinstance(suggested, dict)
            else {}
        ),
    }


async def set_sign_in(url: str, token: str, harness: str, env: dict[str, str]) -> dict[str, Any]:
    """``PUT /api/v1/me/harness-sign-ins/{harness}``: the stored row, names and hints only."""
    status, payload = await _request(
        "PUT", url + _sign_in_path(harness), token=token, body={"env": env}
    )
    stored = payload.get("harness") if isinstance(payload, dict) else None
    if status != 200 or not isinstance(stored, dict):
        if status == 200:
            raise ServerRefused(SERVER_ERROR, "the sign-in answer has no harness", status=status)
        raise _refused_with_message(status, payload)
    return stored


async def remove_sign_in(url: str, token: str, harness: str) -> None:
    """``DELETE /api/v1/me/harness-sign-ins/{harness}``: the server keeps none after."""
    status, payload = await _request("DELETE", url + _sign_in_path(harness), token=token)
    if status != 204:
        raise _refused(status, payload, "harness sign-in")


def _refused_with_message(status: int, payload: Any) -> ServerRefused:
    """The server's own sentence for a value it refused (a bad name, too long)."""
    refused = _refused(status, payload, "harness sign-in")
    error = payload.get("error") if isinstance(payload, dict) else None
    message = error if isinstance(error, str) else None
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        message = error["message"]
    if 400 <= status < 500 and refused.status != 401 and message:
        refused.args = (message[:500],)
    return refused


def local_value(name: str) -> Optional[str]:
    """This computer's value for ``name``: a vault secret of that name, else the environment."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets.vault import SecretVault

    try:
        found = SecretVault(config_dir()).get(name)
    except Exception:  # noqa: BLE001 -- an unreadable vault offers nothing
        found = None
    if found is not None:
        value = found.reveal()
        if value:
            return value
    return os.environ.get(name) or None


def _agent_env_maps() -> dict[str, str]:
    """Stored harness id -> the Settings > Agent Harness env map that holds its keys."""
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_STRANDS,
        backend_to_stored,
    )

    return {
        backend_to_stored(ACP_BACKEND_STRANDS): "strands_env",
        backend_to_stored(ACP_BACKEND_DEEPSEEK): "deepseek_env",
    }


def agent_harness_env(harness: str) -> dict[str, str]:
    """What Settings > Agent Harness keeps for ``harness``, resolved to values.

    The harness's env map (``agent.strands_env``, ``agent.deepseek_env``): each
    ``secret://`` reference read from the vault, a plain value (a base URL) as it
    is. An entry whose secret is gone is left out.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.paths import config_dir
    from kiro_crew.mcp_gateway.secret_uri import resolve_secret_uris

    field = _agent_env_maps().get(harness)
    if field is None:
        return {}
    try:
        mapping = dict(getattr(KiroCrewConfig.load().agent, field) or {})
    except Exception:  # noqa: BLE001 -- an unreadable config offers nothing
        return {}
    out: dict[str, str] = {}
    for name, ref in mapping.items():
        if not isinstance(name, str) or not isinstance(ref, str):
            continue
        try:
            resolved, _ = resolve_secret_uris({name: ref}, config_dir(), subject="Agent Harness")
        except (OSError, ValueError):
            continue
        if resolved.get(name):
            out[name] = resolved[name]
    return out


def local_env(harness: str, names: list[str]) -> dict[str, str]:
    """The sign-in this computer has for ``harness``.

    What Settings > Agent Harness keeps for it, plus a value for each of ``names``
    (the variables it signs in with) from the vault or the environment.
    """
    out = agent_harness_env(harness)
    for name in names:
        if name not in out:
            value = local_value(name)
            if value is not None:
                out[name] = value
    return out


def sign_in_names(suggested: dict[str, list[str]]) -> dict[str, list[str]]:
    """Every harness either side knows a sign-in for: the server's, then this build's."""
    from kiro_crew.agent_sdk.host_auth import server_sign_in_env

    out = {harness: list(names) for harness, names in suggested.items()}
    for harness, names in server_sign_in_env().items():
        merged = out.setdefault(harness, [])
        merged.extend(n for n in names if n not in merged)
    for harness in _agent_env_maps():
        out.setdefault(harness, [])
    return out


def local_names(suggested: dict[str, list[str]]) -> dict[str, list[str]]:
    """For each harness, the variables this computer has a value for (names only)."""
    return {
        harness: sorted(local_env(harness, names))
        for harness, names in sign_in_names(suggested).items()
    }


__all__ = [
    "PATH",
    "local_env",
    "local_names",
    "local_value",
    "agent_harness_env",
    "sign_in_names",
    "read_sign_ins",
    "remove_sign_in",
    "set_sign_in",
]
