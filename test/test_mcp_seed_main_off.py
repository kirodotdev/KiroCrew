"""Main's own tests for ``test_mcp_seed.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import pytest

from kiro_crew.config.sections import _resolve_stub_servers
from kiro_crew.mcp_gateway import verdict_cache as vc
from kiro_crew.mcp_gateway.seed import apply_seed, plan_seed


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.fixture
def cache(tmp_path) -> vc.VerdictCache:
    return vc.VerdictCache(vc.cache_path(tmp_path))


class TestApply:

    def test_markers_are_recorded_so_the_next_start_is_a_no_op(self, cache) -> None:
        section: dict = {}
        plan = plan_seed(cache=cache, verdicts={"a": (True, False)}, current_stub=set())
        apply_seed(plan, section, cache)

        again = plan_seed(
            cache=cache,
            verdicts={"a": (True, False)},
            current_stub=set(_resolve_stub_servers(section)),
        )
        assert again.is_empty
