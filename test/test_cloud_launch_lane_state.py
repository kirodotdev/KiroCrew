"""``LaneState``: what a lane writes down while it provisions survives a gateway restart.

The launch job hands an engine whose ``provision`` and ``resume_provision`` take the
keyword ``lane_state`` a ``LaneState`` over the job's own record. Pinned: a ``put`` is on
disk before it returns; a resumed launch's ``resume_provision`` reads what the old gateway
put; the lane's note is shown on the provision step below the machine id; an engine
without the keyword is called as before.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud.launch_job_model import LaneState


class _Handle:
    already_logged_in = True
    url = code = error = ""
    ports: list = []

    def wait(self, cancel):
        return True

    def close(self):
        pass

    def abort(self):
        return True


class _Died(BaseException):
    """The gateway process ending in the middle of a provision."""


class _Lane:
    def __init__(self, *, die: bool = False) -> None:
        self.die = die
        self.resumed_with: dict = {}

    def preflight(self, profile, region):
        pass

    def provision(self, *, tag, size_key, profile, region, lane_state):
        lane_state.put(node="mi-0aaaaaaaaaaaaaaaa", ports_open_secs=13)
        lane_state.note("Ports were open for 13 s.")
        if self.die:
            raise _Died()
        return "mi-0aaaaaaaaaaaaaaaa"

    def resume_provision(self, *, tag, profile, region, on_progress, lane_state):
        self.resumed_with = {"node": lane_state.get("node")}
        return str(lane_state.get("node"))

    def begin_signin(self, *, instance_id, profile, region):
        return _Handle()

    def register(self, *, instance_id, tag, profile, region):
        pass

    def teardown(self, *, tag, profile, region):
        return True


def _store(tmp_path):
    return lj.LaunchJobStore(root=tmp_path / "launch-jobs")


def test_a_put_is_on_disk_and_the_resumed_launch_reads_it(tmp_path) -> None:
    store = _store(tmp_path)
    job = store.create(profile="p", region="us-east-1", size_key="light")
    with pytest.raises(_Died):
        lj.run_launch(job, store, _Lane(die=True))
    on_disk = lj.LaunchJobStore(root=store.root).get(job.id)
    assert on_disk.lane_state["node"] == "mi-0aaaaaaaaaaaaaaaa"
    assert on_disk.step(lj.STEP_PROVISION).state == lj.STEP_ACTIVE
    lane = _Lane()
    done = lj.run_launch(on_disk, store, lane)
    assert done.status == lj.DONE
    assert lane.resumed_with == {"node": "mi-0aaaaaaaaaaaaaaaa"}
    detail = done.step(lj.STEP_PROVISION).detail
    assert detail == "mi-0aaaaaaaaaaaaaaaa\nPorts were open for 13 s."


def test_a_lane_checkpoint_syncs_the_file_and_its_directory(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path)
    job = store.create(profile="p", region="us-east-1", size_key="light")
    syncs = []
    write = lj.atomic_write
    monkeypatch.setattr(
        lj, "atomic_write", lambda *a, **kw: syncs.append(kw["fsync"]) or write(*a, **kw)
    )
    monkeypatch.setattr(lj, "fsync_dir", lambda directory: syncs.append(directory))
    with pytest.raises(_Died):
        lj.run_launch(job, store, _Lane(die=True))
    assert syncs[-2:] == [True, store.root]


def test_the_record_keeps_plain_values_only(tmp_path) -> None:
    state = LaneState(SimpleNamespace(lane_state={}), lambda: None)
    with pytest.raises(TypeError):
        state.put(node={"nested": True})
    job = lj.LaunchJob.from_dict(
        {"id": "a", "profile": "p", "region": "r", "lane_state": {"ok": 1, "bad": [1]}}
    )
    assert job.lane_state == {"ok": 1}


class _CancelAwareLane(_Lane):
    def resume_provision(self, *, tag, profile, region, on_progress, lane_state, cancelled):
        self.resumed_with = {"cancelled": cancelled()}
        return str(lane_state.get("node"))


def test_a_resumed_provision_reads_the_jobs_cancel(tmp_path) -> None:
    store = _store(tmp_path)
    job = store.create(profile="p", region="us-east-1", size_key="light")
    with pytest.raises(_Died):
        lj.run_launch(job, store, _Lane(die=True))
    lane = _CancelAwareLane()
    done = lj.run_launch(lj.LaunchJobStore(root=store.root).get(job.id), store, lane)
    assert done.status == lj.DONE
    assert lane.resumed_with == {"cancelled": False}
