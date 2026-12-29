"""The projection digest of a session with the Runtime Fabric on, loaded only then.

Main's digest (:mod:`kiro_crew.acp.mcp_projection_fingerprint`) with two more values
normalized out that differ without changing what the session runs, the lazy launcher's
word for the lists it has on record and the HTTP front's grant token, and one more part
read in: what the front serves, which no element of the request shows.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from kiro_crew.acp.mcp_projection_fingerprint import (
    _TOKEN_PLACEHOLDER,
    McpProjectionDigest,
    _parts,
    _without_servers,
)
from kiro_crew.mcp_gateway.http_session import grant_lost, granted_frame

#: The launcher's ``--gen`` value, after its ``--key`` (``kas_mcp_lazy_launch.wrapped``).
#: The lists are recorded after the start that declared none.
_LAUNCHER_LISTS = re.compile(r'("--key","[0-9a-f]+","--gen",)"[^"]*"')


def digest(text: str, stub_token: str) -> McpProjectionDigest:
    """The digest of *text*, the structure main digests, for a session on the fabric."""
    text = _LAUNCHER_LISTS.sub(r'\1"<lists>"', text)
    served = ""
    if stub_token:
        grant = granted_frame(stub_token)
        if grant:
            text = text.replace(grant["token"], "<http-grant-token>")
            served = json.dumps(grant["servers"], sort_keys=True)
        text = text.replace(stub_token, _TOKEN_PLACEHOLDER)
        served = served.replace(stub_token, _TOKEN_PLACEHOLDER)
    result = McpProjectionDigest(hashlib.sha256((text + served).encode("utf-8")).hexdigest())
    result.parts = _compared(json.loads(text), json.loads(served) if served else {})
    return result


def _compared(carried: dict[str, Any], served: dict[str, Any]) -> Any:
    """The parts ``only_adds_servers`` compares, with the front's servers among them.

    A server the session's spec has switched off is left out, with each reference to it:
    a worker's selection withholds a server that way, so a grant that switches it on adds
    a server, and may wait for a background job as any added one does.
    """
    spec = carried.get("spec")
    declared = spec.get("mcpServers") if isinstance(spec, dict) else None
    off = {
        name
        for name, entry in (declared if isinstance(declared, dict) else {}).items()
        if isinstance(entry, dict) and entry.get("disabled") is True
    }
    return _without_servers(_parts({**carried, "httpFront": {"mcpServers": served}}), off)


def unless_grant_lost(composed: str, recorded: str, stub_token: str) -> str:
    """*composed*, or when the resident session's front grant was lost, equal to no digest.

    Such a session reloads to get a grant. None of its servers on the front answers till
    then, so it waits for no background job, whatever else the load changes: a digest
    without parts never reads as servers added. A session whose *recorded* set had nothing
    on the front had no grant to lose, so the first server it gets there may wait.
    """
    front = (getattr(recorded, "parts", None) or {}).get("httpFront") or {}
    if front.get("mcpServers") and grant_lost(stub_token):
        return "http front grant lost"
    return composed


__all__ = ["digest", "unless_grant_lost"]
