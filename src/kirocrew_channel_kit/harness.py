"""The parts of a channel server only Kiro Crew calls, the same for every chat app.

``events_poll`` is the events shim's queue read for a server that does not speak
the Events extension, ``set_posting`` its grant switch; both answer the harness
key only. :func:`fill_schemas` hands the
:class:`~kirocrew_channel_kit.guard.Guard` each tool's audience and arguments.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import time
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_kit.guard import AUDIENCE, AUDIENCE_HARNESS, AUDIENCE_MODEL, Keys, Posting
from kirocrew_channel_kit.inbox import MAX_TIMEOUT_MS, PAGE, Inbox

#: The events shim's side query while a message is held: Stop presses only.
STOP_QUERY = "message.stop"
#: A poll's nonce as the host's shim makes it.
_NONCE = re.compile(r"[0-9a-f]{32}")
#: The time on every line of the server's log, in UTC.
_LOG_TIME = "%Y-%m-%dT%H:%M:%SZ"


def log(event: str, /, **fields: Any) -> None:
    """One JSON line on stderr, which the host keeps as the server's log.

    Fields never carry a token or a message text. Positional-only: callers pass
    details such as ``kind=`` without a clash.
    """
    at = time.strftime(_LOG_TIME, time.gmtime())
    print(json.dumps({"at": at, "event": event, **fields}), file=sys.stderr, flush=True)


def read_env_file(path: Path, names: Collection[str]) -> dict[str, str]:
    """The *names* from a ``KEY=value`` file only its owner can read. Values are never logged."""
    st = path.stat()
    uid = getattr(os, "getuid", None)  # POSIX only; Windows has no mode bits to check
    if uid is not None and (st.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or st.st_uid != uid()):
        raise SystemExit(f"{path} must be owned by this user with mode 0600")
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() in names:
            out[name.strip()] = value.strip().strip("'\"")
    return out


def json_env(env: Mapping[str, str], name: str) -> dict[str, Any]:
    raw = env.get(name) or "{}"
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise SystemExit(f"{name} must be a JSON object")
    return value


def redactor(real: bool, platform: str) -> Callable[[str], str] | None:
    """Kiro Crew's URL and credential scrub for a bot's text, the built-in posts' one.

    It ships in the same package. A real server without it does not start; a fake
    run in a bare environment goes without it.
    """
    try:
        from kiro_crew.security.exfil import redact_exfiltration_urls_then_credentials
    except ImportError:
        if real:
            raise SystemExit(f"Kiro Crew's text scrub is not importable; refusing real {platform}")
        return None
    return redact_exfiltration_urls_then_credentials


def model_bot(keys: Keys, ctx: Context) -> str:
    """The bot a model's call is from; any other caller is refused."""
    who = keys.lookup(ctx.headers)
    if who is None or who[1] != AUDIENCE_MODEL:
        raise ToolError("this caller is not allowed to use this channel")
    return who[0]


def add_harness_tools(
    mcp: MCPServer[Any],
    keys: Keys,
    inbox: Inbox,
    posting: Posting,
    secret: bytes,
    workspace: Callable[[], str],
) -> None:
    """Register ``events_poll`` and ``set_posting`` on *mcp*.

    *secret* is what this process handed the host (``owner.host_secret``, empty
    for none): it vouches for a poll answer under it. *workspace* names the
    account the platform signed in to, as the poll answer carries it.
    """
    add_set_posting(mcp, keys, posting)

    @mcp.tool(
        name="events_poll",
        meta={AUDIENCE: AUDIENCE_HARNESS},
        description="Kiro Crew's events shim only (SEP-3415 events/poll shape): new messages after cursor.",
    )
    async def events_poll(
        ctx: Context,
        name: str = "message.received",
        cursor: str = "0",
        timeoutMs: int = 30_000,
        nonce: str = "",
    ) -> dict[str, Any]:
        who = keys.lookup(ctx.headers)
        if who is None or who[1] != AUDIENCE_HARNESS:
            raise ToolError("events_poll is for Kiro Crew's events shim, not for the model")
        if name == STOP_QUERY:
            # The shim's side query while a message is held: Stop presses only, no
            # ack, no wait, and the cursor it sent comes back unchanged.
            evs = inbox.stops(who[0], int(cursor or 0))
            # The cursor is the side query's own page position, never an ack.
            last = evs[-1]["cursor"] if evs else str(cursor)
            return {"events": evs, "cursor": last, "hasMore": len(evs) == PAGE, "nextPollMs": 0}
        if name != "message.received":
            raise ToolError(f"no event {name!r}")
        wait = max(0, min(int(timeoutMs), MAX_TIMEOUT_MS)) / 1000
        page = await inbox.poll(who[0], int(cursor or 0), wait)
        answer = {**page, "workspace": workspace()}
        if secret and _NONCE.fullmatch(nonce):
            # The host believes ``live`` and ``workspace`` only with this: a MAC
            # under the secret this process handed it, over the poll's own nonce
            # and the whole answer, every event record included.
            from kiro_crew.channel_host.shim import answer_mac

            answer["mac"] = answer_mac(secret, nonce, answer)
        return answer


def add_set_posting(mcp: MCPServer[Any], keys: Keys, posting: Posting) -> None:
    """Register ``set_posting``: Kiro Crew turns a bot's posting on and off."""

    @mcp.tool(
        meta={AUDIENCE: AUDIENCE_HARNESS},
        description="Kiro Crew only: whether this bot may use the channel now.",
    )
    async def set_posting(ctx: Context, allowed: bool) -> dict[str, Any]:
        who = keys.lookup(ctx.headers)
        if who is None or who[1] != AUDIENCE_HARNESS:
            raise ToolError("posting is set by Kiro Crew, not by the model")
        if allowed:
            posting.allowed.add(who[0])
        else:
            posting.allowed.discard(who[0])
        return {"ok": True}


def fill_schemas(mcp: MCPServer[Any], schemas: dict[str, tuple[str, frozenset[str]]]) -> None:
    """Each registered tool's audience and argument names, for the Guard."""
    # Pinned SDK: the tool manager holds each registered tool's own argument schema.
    for tool in mcp._tool_manager.list_tools():
        audience = str((tool.meta or {}).get(AUDIENCE) or AUDIENCE_MODEL)
        schemas[tool.name] = (audience, frozenset((tool.parameters or {}).get("properties", {})))
