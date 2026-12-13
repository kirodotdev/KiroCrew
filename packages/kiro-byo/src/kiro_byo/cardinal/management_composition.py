"""Direct management composition, independent of the ACP process.

The host chooses the application home and supplies existing authorized ports.
Only the requested operation runs; local usage works without BYOM.
No store, credential, network or plugin access occurs at composition import.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class ConnectionReadPorts:
    credential_store: Callable[..., Any]
    list_providers: Callable[..., Any]

    def read(self):
        store = self.credential_store()
        return self.list_providers(store=store), store


def read_connections(ports: ConnectionReadPorts, project: Callable[..., Any]):
    providers, store = ports.read()
    project(providers, store)
    return providers


def read_accounts(*, local_only: bool, local_usage: Callable[..., Any],
                  project: Callable[..., Any], query: Callable[..., Any],
                  connections: ConnectionReadPorts | None = None):
    if local_only:
        return local_usage()
    if connections is None:
        return project([], [])
    providers, store = connections.read()
    providers = [p for p in providers if p.get('enabled') is not False]
    return project(providers, query(providers, store))


def run_mode_operation(mode_id: str, operation: Callable[..., Any], *args):
    """Only the three declared first-party data-only lifecycle capabilities."""
    if mode_id not in ('tiga', 'dyna', 'gaia'):
        raise ValueError('only Tiga, Dyna and Gaia mode packages are supported')
    return operation(mode_id, *args)


def records_dashboard_snapshot(*, limit: int = 100) -> dict[str, Any]:
    """Compose Account and Diagnostics read-only projections at the host boundary."""
    from ..accounts.usage import retained_usage_projection
    from ..diagnostics.record_center import project_records_dashboard
    return project_records_dashboard(retained_usage_projection, limit=limit)
