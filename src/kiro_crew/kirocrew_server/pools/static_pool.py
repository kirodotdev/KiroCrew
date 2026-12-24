"""The static runners' pool: where a runner registered with a one-time token serves.

Runners serve pool leases. A runner an admin registers by hand (a one-time
registration token, ``kirocrew server runner --token pcreg_...``) is a
*static* runner: no autoscaler adds or removes it. It still needs a pool for its
leases' rules (who may use it, holds, idle time), so the server keeps one pool
for every static runner, made the first time one is needed and named
:data:`STATIC_POOL_NAME`. Its id is kept in ``meta`` under
:data:`STATIC_POOL_KEY`; it admits every member, and an admin edits it like any
other pool but cannot delete it while it is the static pool.

Making it also adopts every runner in no pool (``pool_id = ''``), which is how a
runner registered before runners served leases only joins it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Optional

from kiro_crew.kirocrew_server import ids

STATIC_POOL_KEY = "static_pool_id"
STATIC_POOL_NAME = "Static runners"
#: Every active member may use a static runner unless an admin narrows it.
STATIC_POOL_SETTINGS = {"everyone": True}
_SYSTEM = "system"


def static_pool_id(db: sqlite3.Connection) -> Optional[str]:
    """The static pool's id when it exists; None before it is first needed."""
    row = db.execute("SELECT value FROM meta WHERE key = ?", (STATIC_POOL_KEY,)).fetchone()
    if row is None:
        return None
    pool_id = str(row["value"])
    exists = db.execute("SELECT 1 FROM pools WHERE id = ?", (pool_id,)).fetchone()
    return pool_id if exists else None


def ensure_static_pool(db: sqlite3.Connection, now: float) -> str:
    """The static pool's id, made (and the runners in no pool adopted) when missing.

    Runs inside the caller's transaction.
    """
    pool_id = static_pool_id(db)
    if pool_id is None:
        pool_id = ids.new_pool_id()
        name = STATIC_POOL_NAME
        suffix = 2
        while db.execute("SELECT 1 FROM pools WHERE name = ?", (name,)).fetchone():
            name = f"{STATIC_POOL_NAME} {suffix}"
            suffix += 1
        db.execute(
            "INSERT INTO pools (id, name, settings_json, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (pool_id, name, json.dumps(STATIC_POOL_SETTINGS), _SYSTEM, now, now),
        )
        db.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (STATIC_POOL_KEY, pool_id)
        )
    db.execute("UPDATE runners SET pool_id = ? WHERE pool_id = ''", (pool_id,))
    return pool_id
