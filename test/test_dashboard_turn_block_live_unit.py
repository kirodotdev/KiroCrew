"""The Bot's ``[DASHBOARD]`` turn block reads the session folds of the unit its tab draws.

A slot can hold its live chain plus a later, unrelated one (an imported or rebuilt log,
a chain whose link to the live one was never written). The Dashboard tab and
``dashboard_fields`` read the LIVE session's unit (``test_dashboard_live_unit.py``,
``test_member_dashboard_template_live_unit.py``). A turn block that read the slot's
newest unit instead would tell the Bot that a field bound below a fold's top level is
``path_missing`` or ``older_value``, and ask it to rebind or drop it, while the tab
draws its value.

The bus is stubbed at the feed's seam with one ``approvals`` baseline per unit, so the
real ``DashboardFeed`` resolves every read and each test sees which unit was opened.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import agent_panel, dashboard_agentic, dashboard_feed, dashboard_package
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.crew_log import projection, resolve
from kiro_crew.dashboard.handlers import member_dashboard as md
from kiro_crew.dashboard.handlers.member_dashboard_fields import package_manifest
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard_feed import PATH_MISSING
from kiro_crew.dashboard_templates import instance
from kiro_crew.dashboard_templates.manifest import parse_manifest
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

MEMBER = "Fleet Conductor"
SLUG = "fleet-conductor"
SLOT = "member-fleet-conductor.memory-member-fleet-conductor-0123"
#: The live chain's unit first, then a later unrelated chain the succession lists last.
UNITS = ("sess_live", "later-chain")
#: Each unit's ``approvals`` fold: the live session decided one, the later chain none.
APPROVALS: dict[str, dict[str, Any]] = {
    "sess_live": {"pending": [], "last": {"decision": "allow", "tool": "shell"}},
    "later-chain": {"pending": [], "last": None},
}
#: A path below the fold's top level, which only the live session's value carries.
FIELD = {"type": "string", "source": {"fold": "approvals", "path": "last.decision"}}

PAGE = '<div><b data-dashboard-field="decision"></b></div>'
MANIFEST = {
    "id": "approvals-board",
    "version": 1,
    "title": "Approvals board",
    "description": "An operator template this test owns.",
    "source": "user",
    "fields": {"decision": FIELD},
}
UNRESOLVED = "Fields on your page that did not resolve"


@pytest.fixture
def opened(monkeypatch, tmp_path):
    """The two chains on the Bot's slot; the units a feed subscribed on, in order."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(dashboard_agentic, "_crew_panel_on", lambda: True)
    monkeypatch.setattr(md, "_dashboard_slot", lambda member, slug: SLOT)
    monkeypatch.setattr(projection, "units_in_succession", lambda slot, **_k: UNITS)

    def live(sessions, key):
        return "sess_live" if sessions is not None and key == f"dashboard:{SLOT}" else ""

    monkeypatch.setattr(resolve, "unit_for_session_key", live)
    units: list[str] = []

    def subscribe(kind, callback, *, scope=None, key=None, fold=None, baseline=False):
        units.append(str(key))
        callback(SimpleNamespace(revision=1, seq=1, value=APPROVALS[str(key)], kind="value"))
        return lambda: None

    monkeypatch.setattr(dashboard_feed.crew_log_bus, "subscribe", subscribe)
    dashboard_feed.forget_resolved()
    yield units
    dashboard_feed.forget_resolved()


@pytest.fixture
def template(opened):
    """An operator template, adopted, that binds the deeper path. Its manifest."""
    folder = agent_panel.override_templates_dir() / MANIFEST["id"]
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    (folder / "template.html").write_text(PAGE, encoding="utf-8")
    instance.adopt(SLUG, MANIFEST["id"])
    return parse_manifest(dict(MANIFEST))


def _state() -> Any:
    """A dashboard state whose live session serves ``sess_live`` on the Bot's slot."""
    return SimpleNamespace(sessions=object(), _slots={})


def _island(rendered: str) -> dict:
    blob = rendered.split('id="kirocrew-dashboard-data">', 1)[1].split("</script>", 1)[0]
    return json.loads(blob)


def test_after_a_tab_render_the_turn_block_reads_the_unit_the_tab_drew(opened, template):
    state = _state()
    rendered = md._render(SLUG, MEMBER, instance.read(SLUG), state=state)
    assert rendered is not None and _island(rendered)["fields"]["decision"] == "allow"

    unresolved = dashboard_agentic._unresolved_fold_fields(SLUG, MEMBER, template, state)

    # The tab's unit both times. A second read of `later-chain` would report the
    # field, which resolved on the tab, as `older_value`.
    assert opened == ["sess_live", "sess_live"], opened
    assert unresolved == {}
    assert dashboard_agentic.unresolved_line(template, unresolved) == ""


def test_with_no_tab_read_first_the_turn_block_still_reads_the_live_unit(opened, template):
    state = _state()

    unresolved = dashboard_agentic._unresolved_fold_fields(SLUG, MEMBER, template, state)

    assert opened == ["sess_live"], opened
    assert unresolved == {}
    block = dashboard_agentic.turn_block(SLUG, MEMBER, state=state)
    assert block.startswith("[DASHBOARD]\n") and UNRESOLVED not in block, block
    assert dashboard_agentic.unresolved_notice(SLUG, MEMBER, state) == ""


def test_with_no_dashboard_state_the_turn_block_reads_the_newest_unit(opened, template):
    """A CLI or a test installs no state, so there is no live session to ask."""
    unresolved = dashboard_agentic._unresolved_fold_fields(SLUG, MEMBER, template)

    assert opened == ["later-chain"], opened
    assert unresolved == {"decision": PATH_MISSING}
    assert UNRESOLVED in dashboard_agentic.turn_block(SLUG, MEMBER)
    assert UNRESOLVED in dashboard_agentic.unresolved_notice(SLUG, MEMBER)
    # A state with no live session on the slot is no better informed.
    idle = SimpleNamespace(sessions=None)
    assert dashboard_agentic._unresolved_fold_fields(SLUG, MEMBER, template, idle) == {
        "decision": PATH_MISSING
    }


def test_a_package_pages_turn_block_reads_the_unit_its_tab_reads(opened, monkeypatch):
    """A package page's tab arms its feed on ``_live_or_newest_unit``; so does the block."""
    package = {"bound_to": f"crewmate:{SLUG}", "model": {"types": {"decision": FIELD}}}
    manifest = package_manifest(package, slug="dash-fleet", version=2)
    live = dashboard_package.PackageRead(
        dashboard_agentic.Instance(manifest=manifest, instance_version=2),
        dashboard_package.STATE_LIVE,
        "package 'dash-fleet' version 2",
        from_package=True,
    )
    monkeypatch.setattr(dashboard_package, "read_package_model", lambda _slug: live)
    record = SimpleNamespace(state=instance.STATE_LIVE, package_slug="dash-fleet")
    monkeypatch.setattr(instance, "read", lambda _slug: record)
    state = _state()
    tab_unit = md._live_or_newest_unit(state, SLOT)
    assert tab_unit == "sess_live"

    block = dashboard_agentic.turn_block(SLUG, MEMBER, state=state)

    assert opened == [tab_unit], opened
    assert "the page you saved with dashboard_save" in block, block
    assert UNRESOLVED not in block, block
    # With no state the package page's block reads the newest unit.
    assert UNRESOLVED in dashboard_agentic.turn_block(SLUG, MEMBER)
    assert opened == [tab_unit, "later-chain"], opened


def _builder(tmp_path) -> ContextBuilder:
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


def _crew_config() -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agents = {SLUG: KiroCrewAgentConfig(kiro_agent="kirocrew-autofix")}
    return cfg


def test_the_member_section_hands_the_builders_dashboard_state_to_the_block(
    opened, template, tmp_path
):
    """The prompt build's own path: the state on the builder reaches the page read."""
    builder = _builder(tmp_path)
    with patch("kiro_crew.context.KiroCrewConfig.load", return_value=_crew_config()):
        # No dashboard installed its state: the section reads the newest unit.
        assert builder.dashboard_state is None
        assert UNRESOLVED in builder._build_member_section(SLUG)
        builder.dashboard_state = _state()
        section = builder._build_member_section(SLUG)

    assert opened == ["later-chain", "sess_live"], opened
    assert "[DASHBOARD]\n" in section and UNRESOLVED not in section, section


def test_a_v1_bots_warm_turn_hands_the_builders_dashboard_state_to_the_notice(
    opened, template, tmp_path, monkeypatch
):
    seen: list[Any] = []

    def notice(slug: str, member: str, state: Any = None) -> str:
        seen.append(state)
        return ""

    monkeypatch.setattr(dashboard_agentic, "unresolved_notice", notice)
    builder = _builder(tmp_path)
    builder.dashboard_state = _state()
    with patch("kiro_crew.context.KiroCrewConfig.load", return_value=_crew_config()):
        builder.build_message(
            "hello again", False, f"dashboard:member-{SLUG}", agent=SLUG, member=SLUG
        )

    assert seen == [builder.dashboard_state], seen


def test_the_dashboard_installs_its_state_on_the_context_builder(tmp_path):
    """The seam the two tests above rest on: the tab's own ``state`` is the builder's."""
    builder = _builder(tmp_path)
    assert builder.dashboard_state is None

    state = DashboardState(MagicMock(), MagicMock(), MagicMock(), 0.0, context_builder=builder)

    assert builder.dashboard_state is state
