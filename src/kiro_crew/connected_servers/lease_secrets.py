"""The secrets of the runner leases this gateway asked for, kept in its vault.

A server answers a lease's secret once, and a chat stays on its lease for good, so
the secret has to outlive the gateway process. One vault entry per server,
``connected-server-leases.<server id>``, holds ``{lease id: secret}``: like the
member token it is out of reach of the agents this gateway runs. Disconnecting a
server keeps the entry, since the chats stay on their runners and connecting again
opens them; on its own, without a member token, a lease secret opens nothing.

Every function here is blocking; callers run them off the event loop.
"""

from __future__ import annotations

import json
import threading
from typing import Any

from kiro_crew.config.sections_connected_servers import server_id_for

VAULT_PREFIX = "connected-server-leases."
#: Secrets kept per server, newest last. A lease that ends on the server alone
#: leaves its row here until this many newer ones push it out.
MAX_SECRETS = 2000

#: One read-modify-write of an entry at a time: only the gateway process writes them.
_WRITE_LOCK = threading.Lock()


def _vault() -> Any:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets.vault import SecretVault

    return SecretVault(config_dir())


def _read(vault: Any, name: str) -> dict[str, str]:
    value = vault.get(name)
    if value is None:
        return {}
    try:
        doc = json.loads(value.reveal())
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    return {k: v for k, v in doc.items() if isinstance(v, str)}


def remember(url: str, lease_id: str, secret: str) -> None:
    """Keep ``secret`` for ``lease_id`` on the server at ``url``."""
    name = VAULT_PREFIX + server_id_for(url)
    with _WRITE_LOCK:
        vault = _vault()
        rows = _read(vault, name)
        rows.pop(lease_id, None)
        rows[lease_id] = secret
        vault.set_sync(name, json.dumps(dict(list(rows.items())[-MAX_SECRETS:])))


def recall(url: str, lease_id: str) -> str:
    """The secret kept for ``lease_id``, or ``""``."""
    return _read(_vault(), VAULT_PREFIX + server_id_for(url)).get(lease_id, "")


def forget(url: str, lease_id: str) -> None:
    """Drop the secret of a lease that ended."""
    name = VAULT_PREFIX + server_id_for(url)
    with _WRITE_LOCK:
        vault = _vault()
        rows = _read(vault, name)
        if rows.pop(lease_id, None) is None:
            return
        if rows:
            vault.set_sync(name, json.dumps(rows))
        else:
            vault.delete_sync(name)


__all__ = ["MAX_SECRETS", "VAULT_PREFIX", "forget", "recall", "remember"]
