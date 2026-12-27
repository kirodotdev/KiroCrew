"""What ``up`` asks the host before it gives up on a bundle, on the fake host of
``test_app_host_pods_sdk``.

What is pinned: a bundle over the cap still asks the host first (a ``start`` of size 0),
so a commit the host keeps runs from there and only a host that keeps nothing refuses;
an up whose host says the upstream's branch lacks the commit sends a bundle cut against
the commit the host named; and one up runs ``fetch_bases``'s fetch at most once, however
many times it builds.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest
import test_app_host_pods_sdk as base
from host_pod_git_helpers import git as _git
from test_app_host_pods_sdk import POD, _host_job, _refused, _run, _sdk, _second_commit

from kiro_crew.cloud import host_pod_bundle as hb

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="app host pods need a POSIX gateway"
)

# The fixtures of the module these tests share a fake host with, by name.
_home = base._home
checkout, forwards, granted = base.checkout, base.forwards, base.granted
host, rows, state, unsandboxed_git = base.host, base.rows, base.state, base.unsandboxed_git


def test_a_bundle_over_the_cap_runs_a_commit_the_host_keeps(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = _host_job(state)
    monkeypatch.setattr(hb, "MAX_BUNDLE_BYTES", 64)
    host.answers["start"] = {"ok": True, "phase": "fetching", "mode": "present"}
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert view["mode"] == "present" and forwards["send"] == []
    assert host.verbs[0][3:6] == ["bundle", "0", "0"]
    assert state.cloud_launch_store.get(job.id).app_pod_tips == [head]


def test_a_bundle_over_the_cap_is_refused_when_the_host_keeps_nothing(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, head = checkout
    job = _host_job(state)
    monkeypatch.setattr(hb, "MAX_BUNDLE_BYTES", 64)
    host.answers["start"] = {"ok": False, "code": "not_kept", "detail": ""}
    code = _refused(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert code == "bundle_too_large" and forwards["send"] == []
    assert state.cloud_launch_store.get(job.id).app_pods == []


def test_an_upstream_that_lacks_the_commit_gets_a_bundle_cut_against_its_branch(
    granted, rows, host, forwards, state, checkout
) -> None:
    work, head = checkout
    tip = _git(work, "rev-parse", "HEAD~1")
    # The checkout's copy of the branch says the upstream has the commit; it was
    # force-pushed back since.
    _git(work, "update-ref", "refs/remotes/origin/main", head)
    job = _host_job(state)
    host.answers["start"] = [
        {"ok": False, "code": "not_upstream", "detail": tip},
        {"ok": True, "phase": "receiving"},
    ]
    view = _run(_sdk(state).pod(job.id, "up", POD, checkout=str(work), commit=head))
    assert [v[3] for v in host.verbs] == ["github", "bundle"] and view["mode"] == "bundle"
    assert forwards["send"][0][2].startswith(f"# v2 git bundle\n-{tip}\n".encode())


def test_one_up_fetches_the_bases_at_most_once(
    granted, rows, host, forwards, state, checkout, monkeypatch
) -> None:
    work, first = checkout
    second = _second_commit(work)
    job = _host_job(state)
    seen: list[bool] = []
    real = hb.build

    def _build(path: str, commit: str, **kwargs: Any) -> hb.Bundle:
        seen.append(kwargs["fetch_bases"])
        return real(path, commit, **kwargs)._replace(fill_ran=kwargs["fetch_bases"])

    monkeypatch.setattr(hb, "build", _build)
    host.answers["start"] = [
        {"ok": False, "code": "bases_better", "detail": first},
        {"ok": True, "phase": "receiving"},
    ]
    sdk = _sdk(state)
    _run(sdk.pod(job.id, "up", POD, checkout=str(work), commit=second, fetch_bases=True))
    assert seen == [True, False]
