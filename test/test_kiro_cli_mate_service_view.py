"""kiro-cli can select the Bot conductor and worker, whose specs it never scans.

Crew writes ``kirocrew-mate-conductor`` and ``kirocrew-mate-worker`` into
``<kiro home>/mates/agents``, which kiro-cli does not list, so a Bot chat on the
Kiro CLI harness found no such mode. The native skill view is the Crew-owned copy
kiro-cli runs for every agent, so it is how these two reach kiro-cli too.
"""

from __future__ import annotations

import json

import native_skill_projection_helpers
import pytest

from kiro_crew.config import paths as paths_mod

_no_eager_prune = native_skill_projection_helpers._no_eager_prune
_end_projections_before_tmp_path_goes = (
    native_skill_projection_helpers._end_projections_before_tmp_path_goes
)
native_tree = native_skill_projection_helpers.native_tree


@pytest.fixture
def mates(native_tree, monkeypatch):
    home, agents, project = native_tree
    (agents / "custom.json").write_text(
        json.dumps({"name": "custom", "prompt": "C", "tools": ["read"]}), encoding="utf-8"
    )
    mates = home / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "_mate_agents_dir_override", lambda: mates)
    return agents, mates, project


def _write(directory, name, prompt):
    spec = {"name": name, "prompt": prompt, "tools": ["read"]}
    (directory / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.parametrize("name", ["kirocrew-mate-conductor", "kirocrew-mate-worker"])
def test_a_mate_service_spec_gets_a_view_kiro_cli_can_select(mates, name):
    from kiro_crew.acp import skill_projection as projection

    agents, mate_dir, project = mates
    _write(mate_dir, name, "mate")
    prepared = projection.prepare_native_skill_projection(project, enabled=True)
    alias = prepared.agent(name)
    assert alias != name
    view = json.loads((agents / f"{alias}.json").read_text(encoding="utf-8"))
    assert view["name"] == alias and view["prompt"] == "mate"
    # The roster's own agents keep their views.
    assert prepared.agent("custom")


def test_the_mates_copy_wins_over_a_stale_user_level_file(mates, monkeypatch):
    """The KAS projection reads these two names in the mates folder first; so does kiro-cli's view."""
    from types import SimpleNamespace

    from kiro_crew.acp import skill_projection as projection

    agents, mate_dir, project = mates
    name = "kirocrew-mate-conductor"
    _write(agents, name, "stale")
    _write(mate_dir, name, "current")
    monkeypatch.setattr(
        projection,
        "list_agents",
        lambda **kw: [SimpleNamespace(name=name, filename=f"{name}.json", scope="global")],
    )
    prepared = projection.prepare_native_skill_projection(project, enabled=True)
    view = json.loads((agents / f"{prepared.agent(name)}.json").read_text(encoding="utf-8"))
    assert view["prompt"] == "current"


def test_no_mate_spec_on_disk_adds_no_view(mates):
    from kiro_crew.acp import skill_projection as projection

    _agents, _mate_dir, project = mates
    prepared = projection.prepare_native_skill_projection(project, enabled=True)
    with pytest.raises(ValueError):
        prepared.agent("kirocrew-mate-conductor")


def test_a_mate_service_view_is_governed_though_no_binding_names_it(mates, monkeypatch):
    """The governance ceiling reaches the view as it reaches the KAS projection."""
    from kiro_crew import agent as agent_mod
    from kiro_crew.acp import skill_projection as projection

    _agents, mate_dir, project = mates
    _write(mate_dir, "kirocrew-mate-conductor", "mate")
    monkeypatch.setattr(agent_mod, "governed_view_names", lambda: frozenset())
    governed: list = []
    monkeypatch.setattr(
        agent_mod, "govern_shared_template_view", lambda name, view: governed.append(name)
    )
    projection.prepare_native_skill_projection(project, enabled=True)
    assert governed == ["kirocrew-mate-conductor"]
