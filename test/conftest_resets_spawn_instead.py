"""No spawn_sub_agents line an earlier test's KAS start noted reaches the next one."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_spawn_instead_line_carried():
    """``kiro_crew.acp.kas_subagent_targets._spawn_instead`` keeps, by session key, the
    helpers a KAS chat's contract names: every test starts and ends with none."""
    targets = sys.modules.get("kiro_crew.acp.kas_subagent_targets")
    if targets is not None:
        targets._spawn_instead.clear()
    yield
    targets = sys.modules.get("kiro_crew.acp.kas_subagent_targets")
    if targets is not None:
        targets._spawn_instead.clear()
