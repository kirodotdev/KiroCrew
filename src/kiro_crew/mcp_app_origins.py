"""The origins each MCP server's apps declared, for its details on the MCP Servers page.

An app frame reaches the origins its ``ui://`` resource declares and no others
(``kiro_crew.mcp_app_csp``). The owner is not asked to approve them, so this is
where they can see them: each time the dashboard shows an app, it records the
origins that app's frame was given and the entries it dropped, under the server
and tool that produced it. ``GET /api/mcp`` puts the union for a server on its
row as ``appOrigins``.

It is a report, never authority: what a frame may reach is decided by the render
payload and the sandbox-doc mint alone, and nothing reads this file to decide it.
So a hand-edited or stale record only changes what the page shows, and the reader
bounds and re-checks every value before it reaches the wire.

The dashboard process is the only writer (``mcp_apps_render.handle_tool_result``
records on each render), and writes are serialized by a lock, so two apps shown
at once cannot lose each other's record. A record is replaced only when its
origins change, so showing the same app again writes nothing; a change is told to
the dashboard (``mcp_app_origins`` on the socket) so an open MCP Servers page
refetches its rows. The file survives a restart: a server keeps the origins of
the last app it showed until another render replaces them.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import bounded_read_regular_file
from kiro_crew.config.paths import data_home
from kiro_crew.mcp_app_csp import (
    CSP_FIELDS,
    MAX_REJECTED,
    MAX_SOURCES,
    REJECTED_VALUE_CHARS,
    AppCsp,
    check_source,
)
from kiro_crew.mcp_utils import mcp_server_alias

logger = logging.getLogger(__name__)

STORE_FILENAME = "mcp-app-origins.json"
STORE_VERSION = 1

# Bounds for a file the agent's own file tools can reach, and for one that grows
# with every server that shows an app: the oldest record goes first.
_STORE_MAX_BYTES = 1024 * 1024
_MAX_SERVERS = 128
_MAX_TOOLS_PER_SERVER = 16
_NAME_MAX_CHARS = 256
#: The most a dropped count reads as from a hand-edited store.
_MAX_DROPPED_COUNT = 1_000_000

_lock = threading.Lock()
#: Whether the unreadable-store warning was given in this process.
_warned_unreadable = False


def store_path() -> Path:
    return data_home() / STORE_FILENAME


def _load(path: Path | None = None) -> dict[str, dict[str, Any]] | None:
    """The store's servers, ``{}`` when there is no store, None when one exists
    but cannot be read (too big, not a regular file, not JSON of this shape)."""
    path = path or store_path()
    try:
        # Non-blocking and regular-file only: a FIFO or device at the path must
        # not park the MCP Servers request.
        data = bounded_read_regular_file(str(path), _STORE_MAX_BYTES + 1)
        if len(data) > _STORE_MAX_BYTES:
            return None
        raw: Any = json.loads(data.decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        logger.debug("unreadable %s", path, exc_info=True)
        return None
    servers = raw.get("servers") if isinstance(raw, dict) else None
    return servers if isinstance(servers, dict) else None


def _record_of(csp: AppCsp) -> dict[str, Any]:
    out: dict[str, Any] = {spec: list(getattr(csp, field)) for spec, field in CSP_FIELDS}
    out["rejected"] = [
        {"field": spec, "value": value, "reason": reason} for spec, value, reason in csp.rejected
    ]
    out["dropped_total"] = csp.dropped_total
    return out


def record_app_origins(server: str, tool: str, csp: AppCsp, *, path: Path) -> bool:
    """Record the origins *server*'s *tool* app was given; True when the file changed.

    *path* is the store, resolved by the caller before it hands this to a worker
    thread, so a worker that outlives its caller still writes where the caller
    meant. Blocking file I/O: the render calls it through ``asyncio.to_thread``.
    Best effort: a failed write is logged and swallowed, because showing the app
    must never fail on its report.
    """
    if not server:
        return False
    # Keyed by the slash-free alias the MCP Servers rows are named by, so a
    # registry ``namespace/name`` server and its ``namespace-name`` row meet.
    server, tool = mcp_server_alias(server)[:_NAME_MAX_CHARS], tool[:_NAME_MAX_CHARS]
    record = _record_of(csp)
    with _lock:
        loaded = _load(path)
        if loaded is None:
            # A store that exists but cannot be read is left as it is: replacing
            # it would drop every other server's record with it. Said once at
            # warning, since no record is kept until the owner moves it aside.
            global _warned_unreadable
            if not _warned_unreadable:
                _warned_unreadable = True
                logger.warning(
                    "MCP App origins not recorded: %s cannot be read; move it aside", path
                )
            return False
        servers = loaded
        tools = servers.get(server)
        tools = dict(tools) if isinstance(tools, dict) else {}
        if tools.get(tool) == record:
            return False
        if tool not in tools and not any(record.values()):
            # An app that declares nothing adds nothing to show.
            return False
        tools.pop(tool, None)
        tools[tool] = record
        while len(tools) > _MAX_TOOLS_PER_SERVER:
            tools.pop(next(iter(tools)))
        servers.pop(server, None)
        servers[server] = tools
        while len(servers) > _MAX_SERVERS:
            servers.pop(next(iter(servers)))
        text = json.dumps({"version": STORE_VERSION, "servers": servers}, indent=2) + "\n"
        # The reader refuses a file over its cap, so never write one: drop the
        # oldest servers until it fits. One server's records fit many times over.
        while len(text.encode("utf-8")) > _STORE_MAX_BYTES and len(servers) > 1:
            servers.pop(next(iter(servers)))
            text = json.dumps({"version": STORE_VERSION, "servers": servers}, indent=2) + "\n"
        try:
            atomic_write(path, text)
        except OSError:
            logger.warning("could not record MCP App origins for %s", server, exc_info=True)
            return False
        return True


def _sources(spec: str, value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v for v in value[:MAX_SOURCES] if check_source(spec, v) is None]


def _redacted(value: str) -> str:
    """A stored dropped entry, through the active redaction policy, then cut."""
    from kiro_crew.platform import context

    return context.redact_via_context(value[: REJECTED_VALUE_CHARS * 4])[:REJECTED_VALUE_CHARS]


def _rejected(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:MAX_REJECTED]:
        if not isinstance(item, dict):
            continue
        field, value, reason = item.get("field"), item.get("value"), item.get("reason")
        if isinstance(field, str) and isinstance(value, str) and isinstance(reason, str):
            # Redacted again as it is shown: the active policy may name more than
            # the one in force when the entry was stored.
            out.append(
                {
                    "field": field[:_NAME_MAX_CHARS],
                    "value": _redacted(value),
                    "reason": reason[:_NAME_MAX_CHARS],
                }
            )
    return out


def app_origins(server: str) -> dict[str, Any] | None:
    """The union of the origins *server*'s apps were given, and what they dropped.

    ``{"connectDomains", "resourceDomains", "frameDomains", "baseUriDomains",
    "rejected"}``, each a list (``rejected`` at most ``MAX_REJECTED`` long), plus
    ``rejectedOmitted``, the count of dropped entries past those listed. None when
    no app of the server was shown or its record holds nothing to show. A missing,
    oversized or malformed store reads as empty.
    """
    return _union((_load() or {}).get(mcp_server_alias(server)))


def _union(tools: object) -> dict[str, Any] | None:
    if not isinstance(tools, dict):
        return None
    out: dict[str, Any] = {spec: [] for spec, _ in CSP_FIELDS}
    out["rejected"] = []
    # What the details say there is "N more" of: each record's entries past the
    # ones it kept, plus kept ones the union had no room for, each counted once.
    # A record's unkept tail is known only by its length, so two tools whose
    # records are the same (one app reached through both) count it once; other
    # tails are summed per tool.
    omitted = 0
    tails_seen: set[str] = set()
    # Entries by (field, value, reason), so de-duplicating is one set lookup each.
    shown_keys: set[tuple[str, str, str]] = set()
    overflow_keys: set[tuple[str, str, str]] = set()
    seen_sources: dict[str, set[str]] = {spec: set() for spec, _ in CSP_FIELDS}
    # Read as far as the writer grows it (the newest tools), so a hand-grown store
    # cannot make one page read unbounded.
    for record in list(tools.values())[-_MAX_TOOLS_PER_SERVER:]:
        if not isinstance(record, dict):
            continue
        for spec, _ in CSP_FIELDS:
            for source in _sources(spec, record.get(spec)):
                if source not in seen_sources[spec]:
                    seen_sources[spec].add(source)
                    out[spec].append(source)
        entries = _rejected(record.get("rejected"))
        total = record.get("dropped_total")
        if not isinstance(total, int) or isinstance(total, bool) or total < len(entries):
            total = len(entries)
        tail_key = json.dumps([entries, total], sort_keys=True)
        if tail_key not in tails_seen:
            tails_seen.add(tail_key)
            omitted += min(total, _MAX_DROPPED_COUNT) - len(entries)
        for entry in entries:
            key = (entry["field"], entry["value"], entry["reason"])
            if key in shown_keys or key in overflow_keys:
                continue
            if len(out["rejected"]) < MAX_REJECTED:
                shown_keys.add(key)
                out["rejected"].append(entry)
            else:
                overflow_keys.add(key)
                omitted += 1
    out["rejectedOmitted"] = min(omitted, _MAX_DROPPED_COUNT)
    has_any = any(out[spec] for spec, _ in CSP_FIELDS) or out["rejected"]
    return out if has_any else None


def annotate_app_origins(rows: list[dict[str, Any]]) -> None:
    """Put ``appOrigins`` on each MCP Servers row whose apps were shown.

    Blocking file I/O: the handlers call it through ``asyncio.to_thread``. A row
    with no record carries no field, which the page shows as nothing.
    """
    servers = _load() or {}
    for row in rows:
        row.pop("appOrigins", None)
        name = row.get("name")
        if not isinstance(name, str):
            continue
        origins = _union(servers.get(mcp_server_alias(name)))
        if origins is not None:
            row["appOrigins"] = origins
