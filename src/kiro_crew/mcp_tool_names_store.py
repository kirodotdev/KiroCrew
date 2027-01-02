"""The tool names each MCP server's last successful probe listed, kept across restarts.

The probe cache (``mcp_discovery_probe_state._probe_cache``) lives in memory, so a
gateway restart empties it until each server answers a new probe, which for a slow
server can take a minute. The one reader that cannot wait is the exact-grant writer
behind a one-tool ``hooks.auto_deny_tools`` rule
(``platform.operator_deny_grants.sibling_tool_grants``): the spec rebuilt at boot
holds the grants every chat started before that probe uses, and with no list it
held none, so each call on the server's other tools raised an approval card.

This file is that list's durable copy, written after each successful probe and read
only by that writer when the cache holds no list. A name read here grants nothing by
itself: each one is asked of the writer's own predicate, so the result is never wider
than the whole-server grant the deny withholds, and a name the server has since
dropped grants a call that never comes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, on_event_loop, read_bytes_with_retry
from kiro_crew.config.paths import data_home

logger = logging.getLogger(__name__)

STORE_FILENAME = "mcp-tool-names.json"
STORE_VERSION = 1

# Bounds for a file the agent's own file tools can reach: a hand-edited store must
# not put an unbounded read or list into a spec rebuild.
_STORE_MAX_BYTES = 1024 * 1024
_MAX_SERVERS = 256
#: Far past any real server: a name over it asks until the server's first check, unless
#: the page saved it as one that runs unasked.
_MAX_TOOLS = 4096
#: The names each server keeps before another one keeps more, where the file is full.
SURE_TOOLS = 512
_NAME_MAX_CHARS = 128

_LOCK = threading.Lock()


def store_path() -> Path:
    return data_home() / STORE_FILENAME


def _load(path: Path | None = None, *, strict: bool = False) -> dict[str, list[str]]:
    """``{server: [tool, ...]}``; ``{}`` for a missing, oversized or malformed store.

    *strict* is for :func:`record_tool_names`, which rewrites the whole file from
    this read: a store that is there but cannot be read (on Windows, another program
    holding it open without read sharing past the retry) raises ``OSError`` instead
    of reading as ``{}``, which would drop every other server's list.
    """
    path = path if path is not None else store_path()
    try:
        if path.stat().st_size > _STORE_MAX_BYTES:
            return {}
        raw: Any = json.loads(read_bytes_with_retry(path).decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        if strict and isinstance(exc, OSError):
            raise
        logger.debug("unreadable %s; treating it as empty", path, exc_info=True)
        return {}
    servers = raw.get("servers") if isinstance(raw, dict) else None
    if not isinstance(servers, dict):
        return {}
    out: dict[str, list[str]] = {}
    for name, tools in list(servers.items())[:_MAX_SERVERS]:
        if not isinstance(name, str) or not isinstance(tools, list):
            continue
        out[name[:_NAME_MAX_CHARS]] = [
            t for t in tools[:_MAX_TOOLS] if isinstance(t, str) and 0 < len(t) <= _NAME_MAX_CHARS
        ]
    return out


def remembered_tool_names(server: str) -> list[str]:
    """The tool names *server*'s last successful probe listed, or ``[]``."""
    return list(_load().get(server[:_NAME_MAX_CHARS], ()))


def _log_failure(fut: asyncio.Future[None]) -> None:
    if not fut.cancelled() and fut.exception() is not None:
        logger.warning("could not record MCP tool names", exc_info=fut.exception())


def record_tool_names_soon(server: str, tools: list[str]) -> None:
    """:func:`record_tool_names`, handed to a worker when called on an event loop.

    A probe caches its result on the gateway loop (a remote server's) or on a probe
    worker's private loop, and this store's read and write must stall neither. The
    path is resolved here, so the worker writes the store this caller meant.
    """
    path = store_path()
    if on_event_loop():
        fut = asyncio.get_running_loop().run_in_executor(
            None, record_tool_names, server, tools, path
        )
        fut.add_done_callback(_log_failure)
    else:
        record_tool_names(server, tools, path)


def record_tool_names(server: str, tools: list[str], path: Path | None = None) -> None:
    """Keep *tools* as *server*'s listed tools. Best effort: a failed read or write is logged.

    An unchanged list is not rewritten, since probes repeat. The newest server goes
    last, and past :data:`_MAX_SERVERS` the oldest entry is dropped, as are more of
    the oldest while the file would pass what :func:`_load` reads.
    """
    names = [t for t in list(tools) if isinstance(t, str) and 0 < len(t) <= _NAME_MAX_CHARS]
    if not isinstance(server, str) or not server or not names:
        return
    server = server[:_NAME_MAX_CHARS]
    names = names[:_MAX_TOOLS]
    target = path if path is not None else store_path()
    with _LOCK:
        try:
            servers = _load(target, strict=True)
        except OSError:
            logger.warning("could not record MCP tool names for %s", server, exc_info=True)
            return
        if servers.get(server) == names:
            return
        servers.pop(server, None)
        servers[server] = names
        kept = list(servers.items())[-_MAX_SERVERS:]
        if len(json.dumps(dict(kept))) > _STORE_MAX_BYTES - 64:
            kept = [(name, listed[:SURE_TOOLS]) for name, listed in kept]
        text = ""
        while kept:
            text = json.dumps({"version": STORE_VERSION, "servers": dict(kept)}) + "\n"
            if len(text.encode("utf-8")) <= _STORE_MAX_BYTES:
                break
            kept = kept[1:]
        if not kept:
            return
        try:
            atomic_write(target, text)
        except OSError:
            logger.warning("could not record MCP tool names for %s", server, exc_info=True)
