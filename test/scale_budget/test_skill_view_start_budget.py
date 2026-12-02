"""Skill-view budget: what a Kiro CLI start reads once every view is proved current.

Before each Kiro CLI spawn, ``prepare_native_skill_projection`` checks the published
skill view of every installed agent under one lock. A full check reads the view and
its sidecar through the sensitive-path screen, so when each start pays one per
agent, starts that arrive together queue for the sum of everyone's checks.

These tests publish the views of ``agents`` installed agents, start again several
times with nothing changed, and count the full checks and the screened reads those
starts make. Both are pinned at 0, at a small and at a larger catalogue, so the
cost of a start cannot grow with the number of installed agents unseen.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import native_skill_projection_helpers
import pytest

from kiro_crew.acp import skill_projection as projection
from kiro_crew.acp.skill_projection_parts import view_ownership

from .conftest import harness_fail

pytestmark = pytest.mark.scale_budget

_no_eager_prune = native_skill_projection_helpers._no_eager_prune
_prune_on_every_spawn = native_skill_projection_helpers._prune_on_every_spawn
native_tree = native_skill_projection_helpers.native_tree
_end_projections_before_tmp_path_goes = (
    native_skill_projection_helpers._end_projections_before_tmp_path_goes
)

#: Starts counted after the views are published and proved.
WARM_STARTS = 5


@pytest.fixture
def published(native_tree, monkeypatch, spy, request):
    """A tree of ``request.param`` agents whose views are published and proved current.

    Returns the project to prepare, the agents' names and the list of screened reads
    made since the last ``clear()``. The age floor is lifted so a view this test just
    wrote can be remembered, as a view on a real host is once it is two seconds old.
    """
    _home, agents, project = native_tree
    names = [f"agent-{i:03d}" for i in range(request.param)]
    for name in names:
        (agents / f"{name}.json").write_text(
            json.dumps({"name": name, "tools": ["read"]}), encoding="utf-8"
        )
    monkeypatch.setattr(
        projection,
        "list_agents",
        lambda **kw: [
            SimpleNamespace(name=name, filename=f"{name}.json", scope="global") for name in names
        ],
    )
    monkeypatch.setattr(view_ownership, "_PROVED_CURRENT_MIN_AGE_NS", 0)
    spy.wrap(view_ownership, "_check_current_publication", "full_check")
    reads: list[str] = []
    real_read = projection.safe_read_file_bytes

    def counting(path, *args, **kwargs):
        reads.append(str(path))
        return real_read(path, *args, **kwargs)

    # Through the facade: it forwards the patch to every part that holds the name.
    monkeypatch.setattr(projection, "safe_read_file_bytes", counting)

    # The first preparation publishes each view; the second proves each one current.
    projection.prepare_native_skill_projection(project)
    proved = projection.prepare_native_skill_projection(project)
    if spy.counts["full_check"] < len(names):
        harness_fail(
            f"publishing {len(names)} views made {spy.counts['full_check']} full checks: "
            "the count no longer reaches the check"
        )
    spy.reset()
    reads.clear()
    return SimpleNamespace(project=project, names=names, reads=reads, proved=proved)


@pytest.mark.parametrize("published", [3, 24], indirect=True, ids=["3-agents", "24-agents"])
def test_a_warm_start_makes_no_full_view_check(published, spy) -> None:
    for _ in range(WARM_STARTS):
        again = projection.prepare_native_skill_projection(published.project)

    assert [again.agent(name) for name in published.names] == [
        published.proved.agent(name) for name in published.names
    ]
    assert spy.counts["full_check"] == 0, (
        f"{WARM_STARTS} starts over {len(published.names)} unchanged views made "
        f"{spy.counts['full_check']} full checks; each start re-reads every agent's view"
    )


@pytest.mark.parametrize("published", [3, 24], indirect=True, ids=["3-agents", "24-agents"])
def test_a_warm_start_reads_no_published_view_again(published) -> None:
    # Each authored spec is still read on every start, outside the lock; the
    # published view and its sidecar are the files the full check reads under it.
    agents, records = projection.kiro_agents_dir(), projection._projection_metadata_dir()
    views = set()
    for name in published.names:
        stem = published.proved.agent(name)
        views.update({str(agents / f"{stem}.json"), str(records / f"{stem}.json")})

    for _ in range(WARM_STARTS):
        projection.prepare_native_skill_projection(published.project)

    reread = sorted(views.intersection(published.reads))
    assert reread == [], (
        f"{WARM_STARTS} starts over {len(published.names)} unchanged views read "
        f"{len(reread)} published view files again"
    )


@pytest.mark.parametrize("published", [24], indirect=True, ids=["24-agents"])
def test_one_edited_spec_is_checked_alone(published, spy) -> None:
    agents = projection.kiro_agents_dir()
    edited = published.names[7]
    (agents / f"{edited}.json").write_text(
        json.dumps({"name": edited, "tools": ["read", "write"]}), encoding="utf-8"
    )

    after = projection.prepare_native_skill_projection(published.project)

    assert after.agent(edited) != published.proved.agent(edited)
    assert spy.counts["full_check"] <= 1, (
        f"one edited spec among {len(published.names)} cost "
        f"{spy.counts['full_check']} full checks"
    )
