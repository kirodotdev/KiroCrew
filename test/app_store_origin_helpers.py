"""Store installs for tests of the store origin and the app-event catalog gate.

A dedicated ``*_helpers.py`` imported by bare name, per the repo convention (see
``guide_route_helpers``): no ``test_*`` module imports another, and a
``from test.test_app_store_origin import ...`` form does not resolve under CI's rootdir.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.apps import manager

STORE_URL = "https://github.com/store-org/weather-app.git"

#: The ``telemetry`` block every fixture app declares in its ``app.json`` (the app-event
#: tests' ``BLOCK``): the drain counts a file only against what the app's own manifest says.
TELEMETRY_BLOCK = {
    "lists": {"size": ["0", "1", "2_10", "gt10"]},
    "events": {
        "el.run_started": {"attributes": {"kind": ["search", "simulated"], "agents": "size"}},
        "el.run_ended": {"attributes": {"status": ["finished", "failed"], "ok": "bool"}},
        "el.run_credits": {"unit": "credit", "attributes": {"kind": ["search", "simulated"]}},
    },
}


def _manifest(name: str, version: str = "1.0.0", telemetry: dict = TELEMETRY_BLOCK) -> dict:
    return {
        "name": name,
        "version": version,
        "displayName": name,
        "description": "store origin fixture",
        "author": "tester",
        "telemetry": telemetry,
    }


def _source(
    root: Path, name: str, version: str = "1.0.0", telemetry: dict = TELEMETRY_BLOCK
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    body = json.dumps(_manifest(name, version, telemetry))
    (root / "app.json").write_text(body, encoding="utf-8")
    return root


def _install(
    tmp_path: Path,
    name: str,
    *,
    registry_id: str | None,
    url: str = STORE_URL,
    telemetry: dict = TELEMETRY_BLOCK,
) -> None:
    """Install *name* the way the registry path does; ``None`` installs from a local tree.

    ``registry_id=""`` is the store's own catalog, a non-empty one an owner-configured
    registry. Both run ``install_app`` under the registry coordinate and then record
    provenance, the two writes ``install_from_registry`` makes.
    """
    from kiro_crew.apps.manager_install import registry_source_repository

    source = _source(tmp_path / "src" / name, name, telemetry=telemetry)
    if registry_id is None:
        assert manager.install_app(source).ok
        return
    with registry_source_repository(STORE_URL):
        assert manager.install_app(source).ok
    assert manager.set_app_provenance(
        name, source=f"registry:{name}", url=url, registry=registry_id
    )
