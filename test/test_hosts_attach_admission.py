"""Attached hosts: what admits an attach, a pod ``up`` and a launch on the attach lane.

What is pinned: an attach that waited for the launch lock acts on the grant and the limits
that hold once it has the lock; an attached host's record whose ``attach`` facts are gone
reads as unreadable, never as a host with none; a launch on the attach lane is refused
``attach_only`` whatever size it names; and a pod ``up`` is admitted on the preflight that
holds when its name is reserved, not on the one its first read saw.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Any

import pytest
import test_hosts_attach as base
from test_hosts_attach import APP, INSTALL, _attach, _run

from kiro_crew.apps import host_pods_sdk as hp
from kiro_crew.apps import hosts_attach as ha
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import attach_engine as ae
from kiro_crew.dashboard import handlers_cloud as hc

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")
world = base.world


def _changed_once_locked(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Make *change* happen while an attach waits: right as it takes the launch lock."""
    real = hc._launch_lock

    class _Lock:
        def __init__(self, lock: Any) -> None:
            self.lock = lock

        async def __aenter__(self) -> None:
            await self.lock.__aenter__()
            change()

        async def __aexit__(self, *exc: Any) -> Any:
            return await self.lock.__aexit__(*exc)

    monkeypatch.setattr(hc, "_launch_lock", lambda state: _Lock(real(state)))


def test_an_attach_that_waited_reads_the_grant_once_it_holds_the_lock(world, monkeypatch) -> None:
    _changed_once_locked(
        monkeypatch, lambda: monkeypatch.setattr(hosts, "grant_refusal", lambda _app: "revoked")
    )
    with pytest.raises(ha.AttachRefused) as caught:
        _attach(world)
    assert caught.value.code == ha.TARGET_NOT_GRANTED
    assert ha.attached_jobs(world.state.cloud_launch_store.list(), APP) == []


def test_an_attach_that_waited_reads_the_limits_once_it_holds_the_lock(world, monkeypatch) -> None:
    lowered = SimpleNamespace(**{**vars(world.limits), "max_attached_per_app": 0})
    _changed_once_locked(
        monkeypatch, lambda: monkeypatch.setattr(hosts, "_limits", lambda: lowered)
    )
    with pytest.raises(ha.AttachRefused) as caught:
        _attach(world)
    assert caught.value.code == ha.ATTACH_LIMIT_REACHED


@pytest.mark.parametrize("stored", [None, "not-facts"])
def test_an_attached_hosts_record_without_its_facts_is_unreadable(world, stored) -> None:
    job = _attach(world)
    store = world.state.cloud_launch_store
    path = store._root / f"{job.id}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["attach"] = stored
    path.write_text(json.dumps(raw), encoding="utf-8")
    jobs, unreadable = store.snapshot()
    assert job.id in unreadable and all(j.id != job.id for j in jobs)
    # Another app's attach of the same account is refused until that file is fixed.
    with pytest.raises(ha.AttachRefused) as caught:
        _attach(world, app="other-app")
    assert caught.value.code == hosts.LAUNCH_RECORD_UNREADABLE


def test_a_launch_record_without_attach_facts_still_reads(world) -> None:
    from kiro_crew.cloud.launch_job_model import LaunchJob

    job = LaunchJob.from_dict({"id": "c" * 12, "provider_id": "aws_ec2", "attach": None})
    assert job.attach == {}


@pytest.mark.parametrize("size", ["", "light", "huge"])
def test_a_launch_on_the_attach_lane_is_refused_attach_only_for_any_size(world, size) -> None:
    world.limits.max_live_per_app = 0
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(sdk.launch(ae.ATTACH_PROVISIONER_ID, "", "", size))
    assert caught.value.code == hosts.ATTACH_ONLY


def test_an_up_is_admitted_on_the_preflight_that_holds_at_the_reservation(
    world, monkeypatch
) -> None:
    job = _attach(world)
    _run(ha.update_facts(world.state, job.id, {"preflight": {"ok": True, "missing": []}}))
    first_read = hp._host

    async def then_checked(*args: Any, **kwargs: Any) -> Any:
        answer = await first_read(*args, **kwargs)
        # A Check that ran after the up's first read found the host cannot run pods.
        failed = {"ok": False, "missing": ["Install Python 3.12 or newer."]}
        await ha.update_facts(world.state, job.id, {"preflight": failed})
        return answer

    monkeypatch.setattr(hp, "_host", then_checked)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(sdk.pod(job.id, "up", "p1", checkout="/nowhere", commit="a" * 40))
    assert caught.value.code == "host_cannot_run_pods"
    assert world.state.cloud_launch_store.get(job.id).app_pods == []
    assert INSTALL
