"""Run a test module under every ``routing`` setting the core must survive.

Import :func:`routing_matrix` into a module (``from routing_matrix import
routing_matrix  # noqa: F401``) and every test in it runs once per row of
:data:`MATRIX`: the core off, in shadow, on, and on with each single part sent
back to today's code through ``routing.fallback``. The fixture answers every
``routing_core.mode`` call with that row's setting, so each part of the core
reads it the way it reads the live config.
"""

from __future__ import annotations

import pytest

from kiro_crew import routing_core
from kiro_crew.config.service_sections import ROUTING_PARTS, RoutingConfig

#: ``(core, fallback)`` rows.
MATRIX: list[tuple[str, tuple[str, ...]]] = [
    ("off", ()),
    ("shadow", ()),
    ("on", ()),
    *[("on", (part,)) for part in ROUTING_PARTS],
]


def _row_id(row: tuple[str, tuple[str, ...]]) -> str:
    core, fallback = row
    return f"routing-{core}" + "".join(f"-fallback-{part}" for part in fallback)


@pytest.fixture(autouse=True, params=MATRIX, ids=[_row_id(row) for row in MATRIX])
def routing_matrix(
    request: pytest.FixtureRequest, _floor_monkeypatch: pytest.MonkeyPatch
) -> RoutingConfig:
    core, fallback = request.param
    routing = RoutingConfig(core=core, fallback=list(fallback))
    _floor_monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)
    return routing
