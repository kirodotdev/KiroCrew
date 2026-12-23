"""The suite-wide routing-core mode a CI run picks through the environment.

Part of ``test/conftest.py``, which imports and re-binds this fixture so pytest registers
it as the suite conftest's own; see the end of that file. Plain module, never collected.
"""

from __future__ import annotations

import os

import pytest

#: Read once at import, before any fixture scrubs the environment.
_ROUTING_CORE_ENV = (
    os.environ.get("KIROCREW_TEST_ROUTING_CORE", ""),
    os.environ.get("KIROCREW_TEST_ROUTING_FALLBACK", ""),
)


@pytest.fixture(autouse=True)
def _routing_core_from_env(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """``KIROCREW_TEST_ROUTING_CORE=on`` (or ``shadow``) runs the suite with the routing core
    in that mode; ``KIROCREW_TEST_ROUTING_FALLBACK`` names parts sent back, comma-separated.
    Unset, nothing is patched. ``routing_matrix`` users override it per row."""
    core, fallback_env = _ROUTING_CORE_ENV
    if not core:
        return
    from kiro_crew import routing_core
    from kiro_crew.config.service_sections import RoutingConfig

    fallback = [p for p in fallback_env.split(",") if p]
    routing = RoutingConfig(core=core, fallback=fallback)
    _floor_monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)
