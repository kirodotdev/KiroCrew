"""The runner pools of connected Kiro Crew Servers, as chat environment choices.

The composer's environment picker (``SessionEnvironmentChip``) lists "This
machine", the saved Session Environments, and, while runner pools are on
(:mod:`kiro_crew.connected_servers.flag`, Session Environments' switches), one row per pool the person
may use on each connected server, read live with their member token
(:func:`.pool_client.list_compute`).

A row's id names the server and the choice (``ps-<12 hex>_g-<id>`` for a
compute group the server shares, ``ps-<12 hex>_g-<id>-<kind>`` for one kind of
runner in a split group, ``ps-<12 hex>_p-<id>`` for a pool, as servers before
compute groups and a member's own desktops list them), so a choice survives a
rename. Listing never takes
a lease: a server that is slow, unreachable or refuses the person's sign-in just
offers no rows, so one bad server cannot hide the picker.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Optional

from kiro_crew.connected_servers import pool_client
from kiro_crew.connected_servers.client import ServerRefused
from kiro_crew.connected_servers.runner_run import facts_text

logger = logging.getLogger(__name__)

#: The ``provider`` of a picker row and of a chat's recorded choice.
PROVIDER_ID = "connected_server_pool"
#: How long one server's pool list may take before its rows are left out.
LIST_TIMEOUT_SECONDS = 4.0
#: A pool (``p-``), or a server's compute group choice: a group (``g-``), or one
#: kind of runner in a split group (``g-<id>-<kind>``).
_CHOICE_RE = re.compile(
    r"^(ps-[0-9a-f]{12})_(p-[A-Za-z0-9]{1,40}|g-[a-z2-7]{16}(?:-[a-z2-7]{8})?)$"
)


def choice_id(server_id: str, pool_id: str) -> str:
    """The picker id of ``pool_id`` on ``server_id``."""
    return f"{server_id}_{pool_id}"


def parse_choice_id(value: object) -> Optional[tuple[str, str]]:
    """``(server_id, pool_id)`` for a picker id, or ``None`` for any other id."""
    if not isinstance(value, str):
        return None
    found = _CHOICE_RE.fullmatch(value)
    return (found.group(1), found.group(2)) if found else None


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _machines(pool: dict[str, Any]) -> str:
    """The pool's machines: every fact when they are alike, else each architecture and OS.

    ``arm64 · macOS 15 · 10 CPU · 32 GB`` for one kind;
    ``arm64 · macOS, x86_64 · Linux`` for several.
    """
    from kiro_crew.kirocrew_server.pools.model import facts_label

    raw = pool.get("targets")
    facts = [t.get("facts") for t in raw if isinstance(t, dict)] if isinstance(raw, list) else []
    known = [f for f in facts if isinstance(f, dict)]
    full = [k for k in dict.fromkeys(facts_text(f) for f in known) if k != "unknown"]
    if len(full) <= 1:
        return "".join(full)
    kinds = dict.fromkeys(facts_label({"os": f.get("os"), "arch": f.get("arch")}) for f in known)
    return ", ".join(k for k in kinds if k)


def pool_row(server: dict[str, str], pool: dict[str, Any]) -> Optional[dict[str, object]]:
    """One picker row for ``pool`` on ``server``, or ``None`` for a pool that lends nothing."""
    pool_id = pool.get("id")
    if not isinstance(pool_id, str) or parse_choice_id(choice_id(server["id"], pool_id)) is None:
        return None
    name = pool.get("name")
    return {
        "id": choice_id(server["id"], pool_id),
        "name": name if isinstance(name, str) and name else pool_id,
        "provider": PROVIDER_ID,
        "workdir": "",
        "server": server["name"],
        "server_id": server["id"],
        "pool_id": pool_id,
        "free": _int(pool.get("free")),
        "waiting": _int(pool.get("waiting")),
        "typical_wait_seconds": _int(pool.get("typical_wait_seconds")),
        "machines": _machines(pool),
    }


async def server_pool_rows(server: dict[str, str]) -> list[dict[str, object]]:
    """``server``'s pools as picker rows; raises :class:`ServerRefused` or a timeout."""
    from kiro_crew.connected_servers import store

    conn = await asyncio.to_thread(store.connection, server["id"])
    if conn is None:
        raise ServerRefused("SIGNED_OUT", "this server has no sign-in here")
    pools = await asyncio.wait_for(
        pool_client.list_compute(server["url"], conn.token), LIST_TIMEOUT_SECONDS
    )
    rows = [pool_row(server, p) for p in pools]
    return [r for r in rows if r is not None]


async def _server_rows(server: dict[str, str]) -> list[dict[str, object]]:
    try:
        return await server_pool_rows(server)
    except (ServerRefused, asyncio.TimeoutError, OSError) as exc:
        logger.info("Kiro Crew Server %s: pools not listed: %s", server["id"], exc)
        return []


async def picker_rows() -> list[dict[str, object]]:
    """Every connected server's pools the person may use, servers in config order.

    Empty while runner pools are off or the build locks Kiro Crew
    Servers (the ``tunnel`` control), the same gates the ``runner_run`` tool has.
    """
    from kiro_crew.connected_servers import store
    from kiro_crew.connected_servers.flag import runner_pools_enabled
    from kiro_crew.edition_locks import local_enable_locked

    if local_enable_locked("tunnel") or not runner_pools_enabled():
        return []
    servers = await asyncio.to_thread(store.servers)
    found = await asyncio.gather(*(_server_rows(s) for s in servers), return_exceptions=True)
    out: list[dict[str, object]] = []
    for server, rows in zip(servers, found):
        if isinstance(rows, BaseException):
            logger.warning("Kiro Crew Server %s: pools unreadable", server["id"], exc_info=rows)
            continue
        out.extend(rows)
    return out


__all__ = [
    "LIST_TIMEOUT_SECONDS",
    "PROVIDER_ID",
    "choice_id",
    "parse_choice_id",
    "picker_rows",
    "pool_row",
    "server_pool_rows",
]
