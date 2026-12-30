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
from urllib.parse import urlsplit

from kiro_crew.acp.mcp_projection_fingerprint import (
    _TOKEN_PLACEHOLDER,
    McpProjectionDigest,
    _parts,
    _without_servers,
)
from kiro_crew.mcp_gateway.http_session import _stub_argv, grant_lost, granted_frame
from kiro_crew.mcp_reply_limit import REPLY_LIMIT_ENV

#: The launcher's ``--gen`` value, after its ``--key`` (``kas_mcp_lazy_launch.wrapped``).
#: The lists are recorded after the start that declared none.
_LAUNCHER_LISTS = re.compile(r'("--key","[0-9a-f]+","--gen",)"[^"]*"')
#: What an element Crew's front answers keeps of its stub's own keys (``http_element``). The
#: rest of a stub's keys are its declaration's, which the session's spec shows.
_KEPT_OF_A_STUB = ("name", "timeout", "timeoutMs")
#: The env entries Crew gives a stub, and what it writes in ``_meta.kiro`` for one of the two
#: transports: none says anything of the server itself.
_STUB_ENV = "KIROCREW_STUB_"
_ONE_TRANSPORTS = frozenset({"oauth", "requestTimeout", "versionNegotiation"})


class _FabricDigest(McpProjectionDigest):
    """A digest that also names the front its session's servers are on."""

    #: ``host:port`` of the front, or ``""`` for a session with nothing on it.
    front: str = ""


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
    result = _FabricDigest(hashlib.sha256((text + served).encode("utf-8")).hexdigest())
    carried, on_front = json.loads(text), json.loads(served) if served else {}
    result.parts = _compared(carried, on_front)
    result.front = _front_of(carried.get("mcpServers"), on_front)
    return result


def _front_of(servers: Any, served: dict[str, Any]) -> str:
    for element in servers if isinstance(servers, list) else ():
        if isinstance(element, dict) and element.get("name") in served:
            return urlsplit(str(element.get("url") or "")).netloc
    return ""


def _either_way(servers: Any, served: dict[str, Any]) -> Any:
    """*servers* with each stub, and each server the front *served* in a stub's place, in
    one form: what both transports carry of the server, and the stub's argv.

    A chat opened before gatewayd was up runs stubs, and its next load would have the same
    servers on the front. Nobody asked for that move, so by itself it ends no background job.
    An env entry that is not one of Crew's stays in the form: the front carries none.
    """
    out: list[Any] = []
    for element in servers if isinstance(servers, list) else ():
        argv = _stub_argv(element)
        if argv is None and isinstance(element, dict) and element.get("type") == "http":
            argv = served.get(str(element.get("name")))
        if argv is None:
            out.append(element)
            continue
        kept = {k: element[k] for k in _KEPT_OF_A_STUB if k in element}
        env = [e for e in element.get("env") or () if not _crews_own(e)]
        out.append({**kept, "stub": argv, "env": env, "_meta": _of_the_server(element)})
    return out


def _of_the_server(element: dict[str, Any]) -> dict[str, Any]:
    """*element*'s ``_meta`` without what Crew writes there for its transport."""
    meta = element.get("_meta")
    meta = dict(meta) if isinstance(meta, dict) else {}
    kiro = meta.get("kiro")
    kiro = kiro if isinstance(kiro, dict) else {}
    return {**meta, "kiro": {k: v for k, v in kiro.items() if k not in _ONE_TRANSPORTS}}


def _crews_own(entry: Any) -> bool:
    name = str(entry.get("name")) if isinstance(entry, dict) else ""
    return name == REPLY_LIMIT_ENV or name.startswith(_STUB_ENV)


def _compared(carried: dict[str, Any], served: dict[str, Any]) -> Any:
    """The parts ``only_adds_servers`` compares, the same for a stub and for the front.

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
    servers = _either_way(carried.get("mcpServers"), served)
    return _without_servers(_parts({**carried, "mcpServers": servers}), off)


def unless_grant_lost(composed: str, recorded: str, stub_token: str) -> str:
    """*composed*, or when the resident session's front no longer answers it, equal to no digest.

    Its grant was lost, or the front is at another address: such a session reloads to get
    one. None of its servers on the front answers till then, so it waits for no background
    job, whatever else the load changes: a digest without parts never reads as servers
    added. A session whose *recorded* set had nothing on the front had no grant to lose, so
    the first server it gets there may wait.
    """
    front = getattr(recorded, "front", "")
    if front and (grant_lost(stub_token) or getattr(composed, "front", "") not in ("", front)):
        return "http front grant lost"
    return composed


__all__ = ["digest", "unless_grant_lost"]
