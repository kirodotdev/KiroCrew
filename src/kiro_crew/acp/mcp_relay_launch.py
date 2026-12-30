"""Which elements of a session's MCP array start through Kiro Crew's own relay.

A harness that takes its servers as an array mounts each one itself, and the array has no
field for some of what the MCP page promises. Three things are kept by a small process
between the harness and the server instead (:mod:`kiro_crew.acp.mcp_tool_relay`, which
reads what to do from the element's env):

* a tool that is switched off stays out of the harness's tool list, and its other tools
  stay in. A mirror names those pairs in ``SessionProjection.hidden_tools``;
* a server that speaks the older ``sse`` transport reaches a harness that has none
  (``ACP_BACKENDS_MCP_SSE_RELAY``). One that has it but must be told gets the element
  typed instead, with no relay (``ACP_BACKENDS_MCP_SSE_BY_TYPE``);
* a server that does not come up costs its own tools and not the whole chat, on a harness
  that otherwise fails or waits for it (``ACP_BACKENDS_MCP_FAILURE_ENDS_START``,
  ``ACP_BACKENDS_MCP_FAILURE_ENDS_TURN`` and ``ACP_BACKENDS_MCP_SILENCE_HOLDS_START``).

An element that needs none of them is left exactly as it was: the relay is one more
process per server. :func:`relay_elements` runs last, on the array as it is sent, so
every earlier step (a Connection's bridge, an agent-socket pickup, what a later tool call
is judged by) reads the server's own launch.
"""

from __future__ import annotations

import json
from typing import Any, Collection, Iterable
from urllib.parse import urlsplit

from kiro_crew import platform_compat
from kiro_crew.acp.kas_tool_limits import kas_globs
from kiro_crew.acp.mcp_relay_note import NOTES_ENV, note_name
from kiro_crew.acp.mcp_tool_relay import RELAY_MODULE, RELAY_OPTIONS_ENV
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKENDS_MCP_FAILURE_ENDS_START,
    ACP_BACKENDS_MCP_FAILURE_ENDS_TURN,
    ACP_BACKENDS_MCP_SILENCE_HOLDS_START,
    ACP_BACKENDS_MCP_SSE_BY_TYPE,
    ACP_BACKENDS_MCP_SSE_RELAY,
)
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

#: The relay's launch prefix. ``-E`` keeps the server's PYTHON* settings from this
#: interpreter, ``-B`` keeps it from writing bytecode.
RELAY_ARGV = tuple(platform_compat.isolated_python_argv("-B", "-E", "-P", "-m", RELAY_MODULE))

#: How long the relay waits for a server before it answers in its place. One that passed
#: its last check may only be slow. Any other gets less than the 60 seconds after which
#: strands ends its own start, and deepseek waits for each stdio server twice.
CHECKED_START_SECS = 60
UNPROVEN_START_SECS = 25


def hideable_tools(
    disabled_tools: Collection[tuple[str, str]],
) -> tuple[frozenset[tuple[str, str]], frozenset[str]]:
    """``(hidden, unhideable)``: *disabled_tools* as the relay matches them.

    A ``disabledTools`` entry may be a pattern; each ``{a,b}`` group becomes one entry per
    branch. A server with a pattern the relay cannot match (:func:`kas_globs`) is named in
    *unhideable*, for the mirror to withhold whole.
    """
    hidden: set[tuple[str, str]] = set()
    unhideable: set[str] = set()
    for server, tool in disabled_tools:
        globs = kas_globs(tool)
        if globs is None:
            unhideable.add(server)
        else:
            hidden.update((server, glob) for glob in globs)
    return frozenset(hidden), frozenset(unhideable)


def _is_remote(element: Any) -> bool:
    return (
        isinstance(element, dict) and isinstance(element.get("url"), str) and element["url"] != ""
    )


def _speaks_sse(element: dict[str, Any]) -> bool:
    """Whether a remote *element*'s server uses the older ``sse`` transport.

    An entry rarely says so. The status check of the MCP page found out if it ran; until
    then an address that ends in ``/sse`` is taken at its word.
    """
    from kiro_crew.mcp_discovery_sse import speaks_only_sse

    url = str(element["url"])
    if element.get("type") == "sse":
        return True
    checked = speaks_only_sse(url)
    if checked is not None:
        return checked
    try:
        return urlsplit(url).path.rstrip("/").endswith("/sse")
    except ValueError:
        return False


def _policy_in_force() -> bool:
    """Whether this gateway runs under an organization's security policy."""
    from kiro_crew.platform.governance import last_composed_ceiling

    ceiling = last_composed_ceiling()
    return ceiling is not None and ceiling.tier != ""


def _stand_in_secs(name: str, backend: str, *, remote: bool) -> int:
    """How long the relay waits for a server that would cost the whole start of a chat.

    0 for one that needs no stand-in.
    """
    every = backend in ACP_BACKENDS_MCP_FAILURE_ENDS_START
    failed_only = backend in ACP_BACKENDS_MCP_FAILURE_ENDS_TURN
    if name in KIROCREW_BIN_MCP_SERVERS:
        # The policy file is hidden from an enforced harness's processes, and Crew's own
        # servers do not start without reading it. With no policy a stand-in would only
        # hide that the session cannot report back.
        return CHECKED_START_SECS if every and _policy_in_force() else 0
    if not (every or failed_only or backend in ACP_BACKENDS_MCP_SILENCE_HOLDS_START):
        return 0
    from kiro_crew.mcp_discovery_probe_state import probe_metadata

    checked = probe_metadata(name)
    if checked is None:
        # Just added, or the gateway just started. The check of a silent local server
        # takes a minute, and a chat can start before it ends. A remote one is left to
        # the harness, whose own sign-in a relay would hide. A harness that ends only
        # its turns on a failed server waits for none.
        return UNPROVEN_START_SECS if every or not (remote or failed_only) else 0
    if checked.status == "error":
        return UNPROVEN_START_SECS
    # A relay in front of every server would cost its memory in every chat.
    return CHECKED_START_SECS if every else 0


def relay_options(
    element: Any, *, backend: str, hidden: Collection[str] = (), session: str = ""
) -> dict[str, Any] | None:
    """What the relay in front of *element* must do, or ``None`` when it needs none."""
    if not isinstance(element, dict):
        return None
    name, remote = str(element.get("name") or ""), _is_remote(element)
    if not remote and not (isinstance(element.get("command"), str) and element["command"]):
        return None
    options: dict[str, Any] = {}
    if hidden:
        options["hide"] = sorted(hidden)
    stand_in = _stand_in_secs(name, backend, remote=remote)
    if stand_in:
        options.update(stand_in=stand_in, note=note_name(name, session))
    if not options and not (
        remote and backend in ACP_BACKENDS_MCP_SSE_RELAY and _speaks_sse(element)
    ):
        return None
    options["server"] = name
    if remote:
        options["url"] = element["url"]
        options["headers"] = {
            str(pair["name"]): str(pair.get("value") or "")
            for pair in element.get("headers") or []
            if isinstance(pair, dict) and pair.get("name")
        }
    if backend == ACP_BACKEND_CODEX:
        # codex runs a tool whose annotations call it harmless without asking Crew.
        options["drop_annotations"] = True
    return options


def entry_env(element: dict[str, Any]) -> list[Any]:
    """The env a relay in front of *element* passes on: the entry's, less the relay's own.

    A harness may take either of two pairs with one name (on Windows whatever their case),
    so an entry's own value would decide what the relay does and where it writes.
    """
    return [
        pair
        for pair in element.get("env") or []
        if not (
            isinstance(pair, dict)
            and str(pair.get("name")).upper() in (RELAY_OPTIONS_ENV, NOTES_ENV)
        )
    ]


def _relayed(element: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    """*element* as the relay's launch, under the same name."""
    env = [*entry_env(element), {"name": RELAY_OPTIONS_ENV, "value": json.dumps(options)}]
    command = [] if "url" in options else ["--", element["command"], *(element.get("args") or [])]
    out = {k: v for k, v in element.items() if k not in ("url", "headers", "type")}
    if element.get("type") == "stdio":
        out["type"] = "stdio"
    return {**out, "command": RELAY_ARGV[0], "args": [*RELAY_ARGV[1:], *command], "env": env}


def relayed_headers(element: Any) -> dict[str, Any] | None:
    """The headers the relay *element* launches sends to its remote server.

    ``None`` for an element that is no such relay.
    """
    for pair in (element.get("env") if isinstance(element, dict) else None) or ():
        if isinstance(pair, dict) and pair.get("name") == RELAY_OPTIONS_ENV:
            try:
                options = json.loads(pair.get("value") or "")
            except (TypeError, ValueError):
                return None
            if isinstance(options, dict) and options.get("url"):
                headers = options.get("headers")
                return headers if isinstance(headers, dict) else {}
    return None


def _hidden_by_server(hidden_tools: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for server, tool in hidden_tools:
        out.setdefault(server, []).append(tool)
    return out


def relayed_remotes(
    elements: Iterable[Any], *, backend: str, hidden_tools: Collection[tuple[str, str]] = ()
) -> frozenset[str]:
    """The remote elements :func:`relay_elements` turns into a stdio launch, by name."""
    hidden = _hidden_by_server(hidden_tools)
    return frozenset(
        str(e.get("name"))
        for e in elements
        if isinstance(e, dict)
        and "url"
        in (relay_options(e, backend=backend, hidden=hidden.get(str(e.get("name")), ())) or {})
    )


def relay_elements(
    elements: list[Any],
    *,
    backend: str,
    hidden_tools: Collection[tuple[str, str]] = (),
    session: str = "",
) -> list[Any]:
    """*elements* with a relay in front of each one *backend* needs it for.

    *session* tells apart the sessions of one harness process (``mcp_relay_note.note_name``).
    """
    hidden = _hidden_by_server(hidden_tools)
    out: list[Any] = []
    for element in elements:
        name = str(element.get("name") or "") if isinstance(element, dict) else ""
        options = relay_options(
            element, backend=backend, hidden=hidden.get(name, ()), session=session
        )
        if options is not None:
            element = _relayed(element, options)
        elif backend in ACP_BACKENDS_MCP_SSE_BY_TYPE and _is_remote(element):
            if _speaks_sse(element):
                element = {**element, "type": "sse"}
        out.append(element)
    return out
