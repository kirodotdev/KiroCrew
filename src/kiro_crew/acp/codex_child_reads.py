"""A codex sub-agent's parsed read, search or list-files approval, judged as a command.

codex-acp (2.13.0) sends the ``tool_call`` frame of a command Codex parsed as ONE
read, search or file listing with a kind and a title but no ``input``, so the
params cache stays empty and a CHILD's permission request for it is low fidelity
(``AcpEvent.child_low_fidelity``): every auto-approve path, Trust included, falls
back to the "UNVERIFIED child request" card. The approval request that follows for
the same item does carry ``rawInput: {command, cwd}``, built by the adapter from
Codex's own approval params -- the command Codex runs when it is approved.

Crew does not judge whether that command is a read. For a child's request that
passes :func:`codex_read_command_candidate`'s guards, the session handle rebuilds
the event (:func:`rebuild_as_unknown_command`) exactly as the same child's
``unknown`` command with the same text and cwd is built: Crew's own parser reads
the frame codex-acp sends for such a command into fresh caches, and the request is
built from them. The event is then a shell event, the deny and shell-class rules
read its command, and the mode decides, as for any command the child runs. A
main-thread request is never changed.
"""

from __future__ import annotations

import os
import re
from typing import Any

from kiro_crew.acp.types import AcpEvent, JsonRpcMessage
from kiro_crew.acp_backends import ACP_BACKEND_CODEX

#: The tool name ``codex_tool_name`` gives a ``read``/``search`` frame with no
#: ``rawInput``: a shell command Codex parsed (codex has no read or search tool).
_CODEX_EXEC_COMMAND = "exec_command"
#: The keys codex-acp's command approval states for a plain command. A network
#: (``url``) or extra-permission (``additionalPermissions``) ask is not a read.
_ALLOWED_KEYS = frozenset({"command", "cwd"})
#: The titles codex-acp gives the approval of an item that already STARTED as one
#: read, search or listing (``startedCommandTitle`` -> ``commandActionFacts``,
#: ``searchTitle``). The approval of an item that did not start is titled with the
#: command itself, and a network ask (every protocol, including the SOCKS ones that
#: state no ``url``) is titled ``<protocol> network access to <host>``, so neither
#: matches.
_STARTED_READ_TITLE = re.compile(
    r"Read file '.+'|List files( in '.+')?|Search( for '.+')?( in .+)?|Search in '.+'",
    re.DOTALL,
)
#: The ``build_permission_event`` cache keywords; each one the handle passes as a
#: dict is replaced by a fresh dict for the rebuild, and one it passes as None
#: (a cache that harness does not keep) stays None, as on the wire.
_CACHE_KEYWORDS = (
    "tool_input_cache",
    "tool_input_redacted_cache",
    "shell_cache",
    "raw_params_cache",
    "diff_path_cache",
    "tool_kind_cache",
    "mcp_server_name_cache",
    "tool_name_cache",
    "harness_tool_name_cache",
    "identity_unreadable_cache",
)


def titled_as_started_read(tool_call: dict[str, Any]) -> bool:
    """Whether the request asks for one read, search or listing that already started, and for
    nothing more: a network or extra-permission ask has a title or a content of its own."""
    title = tool_call.get("title")
    more = ("url", "additionalPermissions")
    raw = tool_call.get("rawInput")
    return (
        not tool_call.get("content")
        and isinstance(title, str)
        and _STARTED_READ_TITLE.fullmatch(title) is not None
        and not (isinstance(raw, dict) and any(raw.get(key) for key in more))
    )


def codex_read_command_candidate(
    *,
    harness_backend: str,
    tool_call: dict[str, Any],
    cached_shell: bool | None,
    cached_params: object,
    harness_tool_name: str,
    mcp_server_name: str,
    envelope_present: bool,
    tool_call_id_reused: bool,
) -> dict[str, str] | None:
    """The request's own ``{command, cwd}`` when every guard holds, else None.

    The guards decide only WHEN the session handle may rebuild the request as an
    unknown command, never whether a command is allowed: the rebuilt event's own
    command is what the rules then judge. Guards: the codex backend; no gate
    envelope; the id was not refused as reused; the scoped id's ``tool_call`` frame
    resolved to NON-shell (a cache hit, not a miss) and was named ``exec_command``
    (so it was a ``read``/``search`` command action, ``codex_tool_name``); it cached
    no params and no MCP server; the request is titled as codex-acp titles the
    approval of an item that already started as one read, search or listing, and
    adds no content (a network or extra-permission ask adds its text there); and
    ``rawInput`` holds only a non-empty string ``command`` and an absolute ``cwd``.
    The request's own ``kind`` is not read: codex-acp states ``execute`` on every
    command approval to a client that is not an AIR client.
    """
    is_codex = harness_backend == ACP_BACKEND_CODEX
    if (
        not is_codex
        or envelope_present
        or tool_call_id_reused
        or cached_shell is not False
        or cached_params is not None
        or harness_tool_name != _CODEX_EXEC_COMMAND
        or mcp_server_name
        or not titled_as_started_read(tool_call)
    ):
        return None
    raw = tool_call.get("rawInput")
    if not isinstance(raw, dict) or not raw or not set(raw) <= _ALLOWED_KEYS:
        return None
    command, cwd = raw.get("command"), raw.get("cwd")
    if not isinstance(command, str) or not command.strip():
        return None
    # A POSIX path counts on every host: codex reports the cwd of the machine it runs
    # on, and on Windows Python 3.13+ ``isabs("/repo")`` is False.
    if not isinstance(cwd, str) or not (cwd.startswith("/") or os.path.isabs(cwd)):
        return None
    return {"command": command, "cwd": cwd}


def rebuild_as_unknown_command(
    msg: JsonRpcMessage, event: AcpEvent, build_kwargs: dict[str, Any]
) -> tuple[AcpEvent, dict[str, str] | None] | None:
    """*msg* rebuilt as the same child's ``unknown`` command, or None to keep *event*.

    codex-acp sends an ``unknown`` command as ``tool_call {kind: "execute", title:
    <command>, rawInput: {command, cwd}}`` and titles its started approval with the
    command. That frame, with the request's own ``{command, cwd}`` and toolCallId,
    is read by Crew's own parser into FRESH caches -- the handle's caches are not
    touched -- and a copy of the request titled with the command is built from them
    with every other keyword unchanged. No field is set by hand but the script of a command
    that the adapter quoted whole, which can only refuse (``AcpEvent.stated_commands``).

    shortcut: the parser also notes the call's start for the tool-call metrics; that
    is a no-op for an id the real read frame already opened, except after the open
    set was cleared at its cap, when the one duration sample is labelled ``execute``.
    Add a metrics opt-out to the parser if that sample ever matters.
    """
    from kiro_crew.acp._dispatch import build_permission_event, parse_session_update

    params = event.codex_read_command
    params_in = msg.params if isinstance(msg.params, dict) else {}
    tool_call = params_in.get("toolCall")
    if not params or not isinstance(tool_call, dict):
        return None
    command = params["command"]
    fresh: dict[str, Any] = {
        name: ({} if build_kwargs.get(name) is not None else None) for name in _CACHE_KEYWORDS
    }
    # No ``cache_overflow``: the handle passes None for it on codex (admission is
    # KAS-only). Widen the backend guard and the handle's value must be passed here.
    parse_session_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": tool_call.get("toolCallId", ""),
            "kind": "execute",
            "title": command,
            "status": "pending",
            "rawInput": dict(params),
        },
        cache_scope=build_kwargs.get("cache_scope", ""),
        harness_backend=build_kwargs.get("harness_backend", ""),
        **fresh,
    )
    rebuilt_msg = JsonRpcMessage(
        id=msg.id,
        method=msg.method,
        params={
            **params_in,
            "toolCall": {**tool_call, "title": command, "rawInput": dict(params)},
        },
    )
    rebuilt, recorded = build_permission_event(rebuilt_msg, **{**build_kwargs, **fresh})
    if rebuilt is None:
        return None
    if event.stated_command != command:
        # The adapter quoted the whole script: what refuses a call reads the script too.
        rebuilt.stated_commands, rebuilt.stated_input = event.stated_commands, event.stated_input
    return rebuilt, recorded
