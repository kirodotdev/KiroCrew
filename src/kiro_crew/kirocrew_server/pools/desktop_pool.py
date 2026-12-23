"""The desktops' pool: where members' own connected desktop clients serve their leases.

A member's desktop Kiro Crew client, connected to this server, may offer to run
that member's own work: a chat (a ``workspace`` lease) or a step an agent
borrows a runner for (an ``aux`` lease). It registers a *desktop runner*
(``runners.owner_id`` set to the member) with the member's own API token
(:mod:`.desktop_runners`), and that runner serves leases from one pool the
server keeps for every desktop, made the first time one is needed and named
:data:`DESKTOP_POOL_NAME`. Its id is kept in ``meta`` under
:data:`DESKTOP_POOL_KEY`.

The pool admits every member unless an admin narrows it, like the static pool,
but a desktop runner only ever takes leases its own member asked for: placement
sees, in this pool, only the asking member's desktops
(:meth:`~kiro_crew.kirocrew_server.pools.leases.LeaseService.views`). An admin
edits its settings like any other pool's (narrowing who may use it turns the
feature off for everyone else) and cannot delete it while it is the desktops'
pool.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Optional

from kiro_crew.kirocrew_server import ids

DESKTOP_POOL_KEY = "desktop_pool_id"
DESKTOP_POOL_NAME = "Desktops"
#: Every active member may offer their own desktop. A desktop's leases run as
#: its person on their own machine, so there is no container to ask for; it
#: lends itself to that person's agents, one at a time.
DESKTOP_POOL_SETTINGS = {"everyone": True, "aux": {"enabled": True, "per_person": 2}}
_SYSTEM = "system"


def desktop_pool_id(db: sqlite3.Connection) -> Optional[str]:
    """The desktops' pool id when it exists; None before it is first needed."""
    row = db.execute("SELECT value FROM meta WHERE key = ?", (DESKTOP_POOL_KEY,)).fetchone()
    if row is None:
        return None
    pool_id = str(row["value"])
    exists = db.execute("SELECT 1 FROM pools WHERE id = ?", (pool_id,)).fetchone()
    return pool_id if exists else None


def ensure_desktop_pool(db: sqlite3.Connection, now: float) -> str:
    """The desktops' pool id, made when missing. Runs inside the caller's transaction."""
    pool_id = desktop_pool_id(db)
    if pool_id is not None:
        return pool_id
    pool_id = ids.new_pool_id()
    name = DESKTOP_POOL_NAME
    suffix = 2
    while db.execute("SELECT 1 FROM pools WHERE name = ?", (name,)).fetchone():
        name = f"{DESKTOP_POOL_NAME} {suffix}"
        suffix += 1
    db.execute(
        "INSERT INTO pools (id, name, settings_json, created_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (pool_id, name, json.dumps(DESKTOP_POOL_SETTINGS), _SYSTEM, now, now),
    )
    db.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (DESKTOP_POOL_KEY, pool_id)
    )
    return pool_id
