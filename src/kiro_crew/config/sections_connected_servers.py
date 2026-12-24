"""The ``connected_servers`` section: Kiro Crew Servers this person connected.

``connected_servers.servers`` lists each self-hosted Kiro Crew Server
(:mod:`kiro_crew.kirocrew_server`) the person connected this gateway to, as
``{id, url, name}``: the server's base URL and the product name it gave when it
was connected. The member API token each connection uses is never here: it is
in the gateway's secrets vault under ``connected-server.<id>``
(:mod:`kiro_crew.connected_servers.store`). The list is written by Settings >
Session Environments > Kiro Crew Server (connect, disconnect) and read on every
request, so a change needs no restart.

``connected_servers.desktop_runner_off`` lists the ids of connected servers this
computer does **not** run work for. A connected server may send a chat or an
agent's step to its person's own desktop (the server's desktops' pool,
:mod:`kiro_crew.connected_servers.desktop_runner`); that is on for every server
until its id is listed here, from that server's card in Settings.

``connected_servers.idle_minutes`` maps a connected server's id to how many
minutes a runner this person leases there is kept once their work on it stops,
when they want it handed back sooner than the server would. The server never
keeps it longer than its own limit; a server with no entry uses that limit.

An entry that breaks the shape below is left out with a warning, never fatal: a
hand-edited file still loads.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

import logging
import re as _re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit as _urlsplit

from kiro_crew.config.fields import _meta

logger = logging.getLogger("kiro_crew.config.loader")

#: The most servers one gateway keeps.
MAX_CONNECTED_SERVERS = 16
MAX_SERVER_NAME_CHARS = 64
MAX_SERVER_URL_CHARS = 512
SERVER_ID_RE = _re.compile(r"ps-[0-9a-f]{12}")
_SERVER_TEXT_CONTROL_RE = _re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class ConnectedServersConfig:
    """The Kiro Crew Servers this gateway is connected to."""

    servers: list[dict[str, Any]] = field(
        default_factory=list,
        metadata=_meta(
            "Kiro Crew Servers",
            "Self-hosted Kiro Crew Servers you connected this Kiro Crew to, "
            "each {id, url, name}: the server's base URL (https://, or http:// on this "
            "machine's loopback) and the name it showed when you connected. Their "
            "Crews show under Remote Crews, labelled with that name. Connect and "
            "disconnect in Settings > Session Environments > Kiro Crew Server, which keeps each "
            "connection's sign-in in the secrets vault, never here; an entry without "
            "one asks you to connect again. Read on every request; no restart.",
        ),
    )
    desktop_runner_off: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Servers that may not run work here",
            "Ids (ps-...) of connected servers this computer does not run work for. "
            "A connected server may send your own chats and your agents' steps to "
            "run on this computer when you or your agent ask for your desktop; that "
            "is on for each server until its id is listed here. Set from the "
            "server's card in Settings > Session Environments > Kiro Crew Server. "
            "Read within a minute; no "
            "restart.",
        ),
    )
    idle_minutes: dict[str, int] = field(
        default_factory=dict,
        metadata=_meta(
            "Release a server's runner sooner",
            "Per connected server id (ps-...), the minutes a runner you lease there is "
            "kept once your work on it stops, when you want it handed back sooner than "
            "the server would. The server's own limit still applies. Set from the "
            "server's card in Settings > Session Environments > Kiro Crew Server. Read "
            "when a chat asks for a runner; no restart.",
        ),
    )


def normalize_server_url(raw: object) -> str | None:
    """*raw* as ``scheme://host[:port]`` with no trailing slash, or ``None`` when unusable.

    ``https://`` anywhere; ``http://`` only on loopback, where a local trial
    server runs. No user info, query or fragment; a path is not a server URL.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip().rstrip("/")
    if not text or len(text) > MAX_SERVER_URL_CHARS or _SERVER_TEXT_CONTROL_RE.search(text):
        return None
    try:
        parts = _urlsplit(text)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if (
        not host
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        return None
    # Imported here, like hashlib below: the sections facade binds every global its
    # owners hold, so an owner keeps to the names the facade already imports.
    from kiro_crew.relay_client.protocol import is_loopback_host

    if parts.scheme == "http" and not is_loopback_host(host):
        return None
    if parts.scheme not in ("http", "https"):
        return None
    default = 443 if parts.scheme == "https" else 80
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}" + (f":{port}" if port not in (None, default) else "")


def server_id_for(url: str) -> str:
    """The stable id of a normalized server URL: its vault entry and route key."""
    import hashlib

    return "ps-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def connected_server_rows(raw: object) -> list[dict[str, str]]:
    """The usable ``{id, url, name}`` rows of a raw ``connected_servers.servers``."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        logger.warning("connected_servers.servers ignored: it must be a list")
        return []
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        url = normalize_server_url(entry.get("url") if isinstance(entry, dict) else None)
        name = entry.get("name") if isinstance(entry, dict) else None
        if url is None:
            logger.warning("connected_servers.servers: left out an entry with no usable url")
            continue
        sid = server_id_for(url)
        if sid in seen:
            continue
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > MAX_SERVER_NAME_CHARS
            or _SERVER_TEXT_CONTROL_RE.search(name)
        ):
            name = _urlsplit(url).hostname or url
        seen.add(sid)
        rows.append({"id": sid, "url": url, "name": name.strip()})
        if len(rows) == MAX_CONNECTED_SERVERS:
            break
    return rows


def desktop_runner_off_ids(raw: object) -> list[str]:
    """The usable server ids of a raw ``connected_servers.desktop_runner_off``."""
    if not isinstance(raw, list):
        return []
    ids = [x for x in raw if isinstance(x, str) and SERVER_ID_RE.fullmatch(x)]
    return list(dict.fromkeys(ids))[:MAX_CONNECTED_SERVERS]


#: The longest a person may ask a server to keep an idle runner, as the server's own cap.
MAX_IDLE_MINUTES = 10080


def idle_minutes_of(raw: object) -> dict[str, int]:
    """The usable entries of a raw ``connected_servers.idle_minutes``."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        if (
            isinstance(key, str)
            and SERVER_ID_RE.fullmatch(key)
            and isinstance(value, int)
            and not isinstance(value, bool)
            and 1 <= value <= MAX_IDLE_MINUTES
        ):
            out[key] = value
        if len(out) == MAX_CONNECTED_SERVERS:
            break
    return out


def connected_servers_config_from(raw: object) -> ConnectedServersConfig:
    """Build :class:`ConnectedServersConfig` from a raw ``connected_servers`` section."""
    data = raw if isinstance(raw, dict) else {}
    return ConnectedServersConfig(
        servers=connected_server_rows(data.get("servers")),
        desktop_runner_off=desktop_runner_off_ids(data.get("desktop_runner_off")),
        idle_minutes=idle_minutes_of(data.get("idle_minutes")),
    )
