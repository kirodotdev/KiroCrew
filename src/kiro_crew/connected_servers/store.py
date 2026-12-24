"""Where a Kiro Crew Server connection lives: its row in config, its token in the vault.

``connected_servers.servers`` in ``config.json`` holds ``{id, url, name}`` per
server (:mod:`kiro_crew.config.sections_connected_servers`), written under the
config lock. The member API token, its id on the server (to revoke it) and who
it signed in as are one JSON entry of the gateway's secrets vault,
``connected-server.<id>``: the vault is a sandbox-hidden leaf, so the agent this
gateway runs can neither read the token nor point a connection elsewhere.

Every function here is blocking; the routes call them off the event loop.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Optional

from kiro_crew.config.sections_connected_servers import (
    MAX_CONNECTED_SERVERS,
    connected_server_rows,
    server_id_for,
)

VAULT_PREFIX = "connected-server."


@dataclass(frozen=True)
class Connection:
    """A connected server's sign-in. ``repr`` never shows the token."""

    token: str
    token_id: str
    member_name: str
    member_email: str

    def __repr__(self) -> str:
        return f"Connection(token_id={self.token_id!r})"


class TooManyServers(Exception):
    pass


def _vault() -> Any:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets.vault import SecretVault

    return SecretVault(config_dir())


def vault_name(server_id: str) -> str:
    return VAULT_PREFIX + server_id


def servers() -> list[dict[str, str]]:
    """The connected servers, as config says now."""
    from kiro_crew.config.loader import KiroCrewConfig

    return [dict(row) for row in KiroCrewConfig.load().connected_servers.servers]


def server(server_id: str) -> Optional[dict[str, str]]:
    return next((s for s in servers() if s["id"] == server_id), None)


def connection(server_id: str) -> Optional[Connection]:
    """The stored sign-in for *server_id*, or ``None`` when there is none or it is unreadable."""
    try:
        value = _vault().get(vault_name(server_id))
    except Exception:  # noqa: BLE001 - an unreadable entry is the same as none: connect again
        return None
    if value is None:
        return None
    try:
        doc = json.loads(value.reveal())
    except ValueError:
        return None
    token = doc.get("token") if isinstance(doc, dict) else None
    if not isinstance(token, str) or not token.startswith("pcs_pat_"):
        return None
    return Connection(
        token=token,
        token_id=str(doc.get("token_id") or ""),
        member_name=str(doc.get("member_name") or ""),
        member_email=str(doc.get("member_email") or ""),
    )


def save(url: str, name: str, conn: Connection) -> dict[str, str]:
    """Store *conn* for the server at normalized *url* and list it; the row written.

    :class:`TooManyServers` is raised before anything is written when the list is
    full. The vault entry is written next, so a listed server always has the
    sign-in it was listed with; when the list filled up in between, the entry is
    removed again. Connecting a server again replaces both.
    """
    from kiro_crew.config.loader import update_config_locked

    server_id = server_id_for(url)
    listed = [s["id"] for s in servers()]
    if server_id not in listed and len(listed) >= MAX_CONNECTED_SERVERS:
        raise TooManyServers()
    _vault().set_sync(
        vault_name(server_id),
        json.dumps(
            {
                "token": conn.token,
                "token_id": conn.token_id,
                "member_name": conn.member_name,
                "member_email": conn.member_email,
            }
        ),
    )
    row = {"id": server_id, "url": url, "name": name}

    def mutate(current: dict) -> dict:
        section = current.get("connected_servers")
        if not isinstance(section, dict):
            section = current["connected_servers"] = {}
        rows = [r for r in connected_server_rows(section.get("servers")) if r["id"] != server_id]
        if len(rows) >= MAX_CONNECTED_SERVERS:
            raise TooManyServers()
        section["servers"] = [*rows, row]
        return current

    try:
        update_config_locked(mutate=mutate)
    except TooManyServers:
        _vault().delete_sync(vault_name(server_id))
        raise
    return row


def remove(server_id: str) -> None:
    """Forget *server_id*: its config row and its vault entry."""
    from kiro_crew.config.loader import update_config_locked

    def mutate(current: dict) -> Optional[dict]:
        section = current.get("connected_servers")
        if not isinstance(section, dict):
            return None
        rows = connected_server_rows(section.get("servers"))
        kept = [r for r in rows if r["id"] != server_id]
        if len(kept) == len(rows):
            return None
        section["servers"] = kept
        return current

    update_config_locked(mutate=mutate)
    _vault().delete_sync(vault_name(server_id))
