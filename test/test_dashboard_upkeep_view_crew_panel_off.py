"""The Bot profile's upkeep pointer is the line ``[DASHBOARD]`` carries, crew panel off too.

``dashboard_upkeep.view`` feeds the Notes tab's "Dashboard upkeep" section. Its own
rule is "the pointer only when [DASHBOARD] carries it ... so the profile must not claim
one". ``turn_block`` gives the pointer only to a session that can call the page tools
(``agent.crew_panel`` on). With ``agent.crew_panel: false`` the Bot is never told the
pointer and has no ``dashboard_fields`` to call, so the profile must not show it either.
"""

from __future__ import annotations

import pytest

from kiro_crew import dashboard_agentic, dashboard_upkeep
from kiro_crew.dashboard_templates import instance

SLUG = "code-reviewer"


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    """Own data home, so the adopt and the scripts land in this test's tree only."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


@pytest.mark.parametrize("template_id", ["project-report", "pr-watch", "standup"])
def test_the_profile_pointer_follows_the_block_with_the_crew_panel_off(
    _floor_monkeypatch, template_id: str
) -> None:
    instance.adopt(SLUG, template_id)
    _floor_monkeypatch.setattr(dashboard_agentic, "_crew_panel_on", lambda: False)

    block = dashboard_agentic.turn_block(SLUG)
    view = dashboard_upkeep.view(SLUG)

    assert view is not None and view["fields"], "the page has agentic fields"
    assert dashboard_upkeep.POINTER not in block, "the block gives no pointer, crew panel off"
    assert (
        view["pointer"] == ""
    ), f"the profile claims a pointer the Bot is never given: {view['pointer']!r}"


def test_the_profile_pointer_stays_with_the_crew_panel_on(_floor_monkeypatch) -> None:
    instance.adopt(SLUG, "project-report")
    _floor_monkeypatch.setattr(dashboard_agentic, "_crew_panel_on", lambda: True)

    assert dashboard_upkeep.POINTER in dashboard_agentic.turn_block(SLUG)
    view = dashboard_upkeep.view(SLUG)
    assert view is not None and view["pointer"] == dashboard_upkeep.POINTER
