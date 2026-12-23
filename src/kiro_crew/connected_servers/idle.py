"""How soon a connected server hands back a runner once this person's work on it stops.

A server releases a lease that has sat idle for its limit (the pool's
``idle_minutes``, capped by the compute group's ``max_idle_minutes``). A person
may ask for less, per server, from that server's card in Settings: the minutes
live in ``connected_servers.idle_minutes`` and every lease this computer asks the
server for carries them (``idle_minutes`` on ``POST /api/v1/leases``), which the
server takes only when shorter than its own.

Every function here is blocking; the routes call them off the event loop.
"""

from __future__ import annotations

from typing import Any, Optional

from kiro_crew.config.sections_connected_servers import MAX_IDLE_MINUTES, idle_minutes_of


def minutes(server_id: str) -> int:
    """The minutes this person asked ``server_id`` to keep an idle runner; 0 is the server's."""
    from kiro_crew.config.loader import KiroCrewConfig

    return int(KiroCrewConfig.load().connected_servers.idle_minutes.get(server_id, 0))


def set_minutes(server_id: str, value: int) -> None:
    """Ask ``server_id`` to keep an idle runner ``value`` minutes; 0 leaves it to the server."""
    from kiro_crew.config.loader import update_config_locked

    if not 0 <= value <= MAX_IDLE_MINUTES:
        raise ValueError(f"idle minutes run from 0 to {MAX_IDLE_MINUTES}")

    def mutate(current: dict) -> Optional[dict]:
        section = current.get("connected_servers")
        if not isinstance(section, dict):
            section = current["connected_servers"] = {}
        held = idle_minutes_of(section.get("idle_minutes"))
        wanted = {k: v for k, v in held.items() if k != server_id}
        if value:
            wanted[server_id] = value
        if wanted == held and "idle_minutes" in section:
            return None
        section["idle_minutes"] = wanted
        return current

    update_config_locked(mutate=mutate)


def forget(server_id: str) -> None:
    """Drop ``server_id``'s entry (it was disconnected)."""
    set_minutes(server_id, 0)


def lease_fields(server_id: str) -> dict[str, Any]:
    """What a lease request to ``server_id`` adds: the person's idle minutes, when set."""
    asked = minutes(server_id)
    return {"idle_minutes": asked} if asked else {}


__all__ = ["forget", "lease_fields", "minutes", "set_minutes"]
