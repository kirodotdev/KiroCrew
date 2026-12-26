"""The sizes ``ctx.hosts`` offers and admits on each lane.

What is pinned: a lane that declares its own sizes (``size_shapes``) is offered only the
owner's ``app_hosts.sizes`` it knows, not every key of that list, and a launch with a key
it does not know is refused ``size_not_on_lane`` before anything is created, with no
engine call and no launch record; a lane that declares no sizes still takes every key of
the owner's list.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

from test_app_hosts_sdk import (  # noqa: F401 - fixtures
    _home,
    _jobs,
    _launch,
    _refused,
    _run,
    _sdk,
    engine,
    granted,
    limits,
    rows,
    state,
)

from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.config.sections_app_hosts import AppHostsConfig
from kiro_crew.platform.defaults import BUILTIN_REMOTE_PROVISIONER

#: A lane with sizes of its own that share no key with the EC2 tiers.
OTHER = dataclasses.replace(
    BUILTIN_REMOTE_PROVISIONER,
    id="other_lane",
    kind="other_lane",
    label="Another provider",
    short_label="Other",
    size_shapes=(("large", "l-1", 2, 8), ("xlarge", "x-1", 4, 16)),
)


def _offer(monkeypatch, *lanes) -> None:
    monkeypatch.setattr(
        "kiro_crew.platform.provisioner_listing.offered_provisioners", lambda: list(lanes)
    )


def _sizes(state) -> dict:  # noqa: F811
    return {p["id"]: p["sizes"] for p in _run(_sdk(state).providers())}


def test_a_lane_with_its_own_sizes_is_offered_only_those_the_owner_allows(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    _offer(monkeypatch, BUILTIN_REMOTE_PROVISIONER, OTHER)
    assert _sizes(state) == {"aws_ec2": ["light", "light-x86"], "other_lane": [], "ssh_attach": []}
    limits["cfg"] = AppHostsConfig(sizes=["light", "xlarge", "large"])
    offered = _sizes(state)
    assert offered["other_lane"] == ["xlarge", "large"]
    assert offered["aws_ec2"] == ["light"]


def test_a_size_the_lane_does_not_know_is_refused_before_anything_is_created(
    granted, rows, limits, state, engine, monkeypatch  # noqa: F811
) -> None:
    _offer(monkeypatch, BUILTIN_REMOTE_PROVISIONER, OTHER)
    # "light" is in the owner's list, but this lane does not launch it.
    assert _refused(_launch(state, provider_id="other_lane")) == hosts.SIZE_NOT_ON_LANE
    assert _jobs(state) == [] and engine.provisioned == []
    assert rows[-1]["outcome"] == "denied" and rows[-1]["error"] == hosts.SIZE_NOT_ON_LANE
    # A key the lane knows but the owner does not allow stays the owner's refusal.
    assert _refused(_launch(state, provider_id="other_lane", size_key="xlarge")) == (
        hosts.SIZE_NOT_ALLOWED
    )
    assert _jobs(state) == [] and engine.provisioned == []


def test_a_lane_that_declares_no_sizes_takes_every_key_of_the_owners_list() -> None:
    plain = SimpleNamespace(id="plain", attaches=False)
    assert hosts.lane_sizes(plain, ["light", "xlarge"]) == ["light", "xlarge"]
    assert hosts.lane_sizes(OTHER, ["light", "xlarge"]) == ["xlarge"]
    assert hosts.lane_sizes(SimpleNamespace(id="a", attaches=True), ["light"]) == []
