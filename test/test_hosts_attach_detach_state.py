"""What a detach keeps on the record and waits for, and what its answer says.

What is pinned: a detach waits for every call of the app that may reach the host, reads
included, so none of them writes the job folder again after a clean; the owner's wish to
clean is on the record, so the detach the sweep resumes after a restart cleans too, and a
resumed detach whose clean began runs no ``down`` that would make the folder again; a
remove of a host detached already answers what its detach answered; a clean holds no
launch lock; a clean that got no answer says the folder may remain; and the systemd unit
note stays when a pod could not be stopped.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import pytest
from test_hosts_attach import APP, _attach, _claim, _run, _with_pod
from test_hosts_attach import world as _world_fixture

from kiro_crew.apps import host_pods_sdk as hp
from kiro_crew.apps import hosts_attach as ha
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import attach_engine as ae
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.platform.interfaces_pods import PodRunResult
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")
world = _world_fixture

FOLDER = "kirocrew-host-pods"


def test_a_read_let_through_before_the_mark_ends_before_the_detach_goes_on(
    world, monkeypatch
) -> None:
    """A status call counted before the mark runs its script before any down or clean."""
    job = _with_pod(world)
    hp._calls(world.state)[job.id] = 1
    asked: list[bool] = []
    runs = hp.host_calls_run

    def watched(state: Any, jid: str) -> bool:
        asked.append(runs(state, jid))
        return asked[-1]

    monkeypatch.setattr(hp, "host_calls_run", watched)

    async def detach_while_a_read_runs() -> Any:
        task = asyncio.create_task(ha.detach(world.state, job, clean=True))
        # The detach asked twice and still waits: the read is counted.
        await async_wait_until(lambda: asked.count(True) >= 2 or task.done())
        assert not task.done() and (world.host.home / FOLDER / "pods" / "p1").is_dir()
        del hp._calls(world.state)[job.id]
        return await task

    _updated, info = _run(detach_while_a_read_runs())
    assert info["cleaned"] is True and not (world.host.home / FOLDER).exists()


def test_every_call_that_may_reach_the_host_is_counted_until_it_ends(world, monkeypatch) -> None:
    job = _with_pod(world)
    seen: list[bool] = []

    async def answer(*_a: Any, **_k: Any) -> dict:
        seen.append(hp.host_calls_run(world.state, job.id))
        return {"ok": True, "pod": {}}

    monkeypatch.setattr(hp, "_answer", answer)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    _run(sdk.pod(job.id, "status", "p1"))
    assert seen == [True] and not hp.host_calls_run(world.state, job.id)
    assert hp._calls(world.state) == {}


def _busy_detach_with_clean(world: Any, monkeypatch: pytest.MonkeyPatch, job: Any) -> None:
    """The owner's detach with clean, refused while an up runs: the host stays attached."""
    settle = ha.UP_SETTLE_SECS
    monkeypatch.setattr(ha, "UP_SETTLE_SECS", 0)  # flake-ok: refuses at once, by design
    hp._pending_names(world.state).add((job.id, "p1"))
    with pytest.raises(hosts.AppHostRefused) as busy:
        _run(ha.detach(world.state, job, clean=True))
    assert busy.value.code == hp.POD_BUSY and ha.NOT_CLEANED_TEXT in busy.value.detail
    hp._pending_names(world.state).clear()
    ha.UP_SETTLE_SECS = settle  # the wait the sweep's detach below has


def test_the_sweep_cleans_when_the_owner_asked_before_a_restart(world, monkeypatch) -> None:
    job = _with_pod(world)
    _busy_detach_with_clean(world, monkeypatch, job)
    fresh = world.state.cloud_launch_store.get(job.id)
    assert fresh.attach[ha.CLEAN_ASKED] is True and fresh.removal_requested_at
    world.state.app_hosts_detaching = {}  # a gateway that started again
    assert _run(hosts.expire_hosts(world.state)) == [job.id]
    assert not (world.host.home / FOLDER).exists()
    kept = world.state.cloud_launch_store.get(job.id).attach[ha.DETACHED]
    assert kept["cleaned"] is True and kept["pods_stopped"] == ["p1"]


def test_a_detach_resumed_after_its_clean_began_makes_no_folder_again(world, monkeypatch) -> None:
    from kiro_crew.cloud import host_pod_transport as tr

    job = _with_pod(world)
    run_verb, verbs = tr.run_verb, []

    def watched(transport: Any, verb: str, *args: Any, **kwargs: Any) -> dict:
        verbs.append(verb)
        if verb == "down":
            # What a down answers once its script made the job folder again (a new id).
            raise tr.HostPodError("folder_changed", "the pods folder is another one")
        return run_verb(transport, verb, *args, **kwargs)

    monkeypatch.setattr(tr, "run_verb", watched)
    monkeypatch.setattr(ha, "_tell_of_what_stays", lambda *_a: None)
    store = world.state.cloud_launch_store
    fresh = store.get(job.id)
    began = {"claimed": True, ha.CLEAN_ASKED: True, ha.CLEAN_STARTED: True}
    fresh.attach = {**fresh.attach, **began}
    fresh.removal_requested_at = 1.0
    store.save(fresh)
    # The clean ended on the host; the gateway stopped before it marked the record.
    import shutil

    shutil.rmtree(world.host.home / FOLDER)
    assert _run(hosts.expire_hosts(world.state)) == [job.id]
    assert not (world.host.home / FOLDER).exists()
    kept = store.get(job.id).attach[ha.DETACHED]
    assert kept["pods_stopped"] == ["p1"] and kept["pods_left"] == [] and kept["cleaned"]
    assert "down" not in verbs


def test_removing_a_detached_host_again_answers_what_its_detach_did(world, monkeypatch) -> None:
    job = _with_pod(world)
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    first = _run(sdk.remove(job.id))
    assert first["pods_left"] == ["p1"] and first["removed_at"] > 0
    again = _run(sdk.remove(job.id))
    for key in hosts.DETACH_FACTS:
        assert again[key] == first[key], key
    # Nothing of the detach stays in memory once it ended: the record has its answer.
    assert ha.detaching(world.state) == {} and hp._calls(world.state) == {}


def test_a_clean_holds_no_launch_lock_while_it_runs(world, monkeypatch) -> None:
    from kiro_crew.dashboard import handlers_cloud as hc

    job = _with_pod(world)
    held: list[bool] = []
    run = st.SshPodTransport.run

    def watched(self: Any, script: str, *, timeout_secs: float) -> Any:
        if script.endswith(hps.CLEAN_SCRIPT):
            held.append(hc._launch_lock(world.state).locked())
        return run(self, script, timeout_secs=timeout_secs)

    monkeypatch.setattr(st.SshPodTransport, "run", watched)
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert info["cleaned"] is True and held == [False]


def test_a_clean_that_got_no_answer_says_the_folder_may_remain(world, monkeypatch) -> None:
    job = _with_pod(world)
    run = st.SshPodTransport.run

    def timed_out(self: Any, script: str, *, timeout_secs: float) -> Any:
        if script.endswith(hps.CLEAN_SCRIPT):
            return PodRunResult(-1, "", "", timed_out=True)
        return run(self, script, timeout_secs=timeout_secs)

    monkeypatch.setattr(st.SshPodTransport, "run", timed_out)
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert info["cleaned"] is False and info["left_behind"].startswith(ha.UNSURE_TEXT)
    assert "stays on the host" not in info["left_behind"]


@pytest.mark.parametrize("answered", [True, False], ids=["clean-failed", "no-answer"])
def test_a_clean_that_did_not_succeed_releases_the_folders_claim(
    world, monkeypatch, answered
) -> None:
    """The folder stays, so its claim must not: the next attachment would be refused."""
    job = _with_pod(world)
    owner = world.host.home / FOLDER / ae.OWNER_FILE  # the detach's ``down`` claims it
    if answered:
        # A unit file the clean script cannot remove: it answers ``clean_failed``.
        (world.host.home / ".config" / "systemd" / "user" / "kchp-pod@.service").mkdir(parents=True)
    else:
        run = st.SshPodTransport.run

        def timed_out(self: Any, script: str, *, timeout_secs: float) -> Any:
            if script.endswith(hps.CLEAN_SCRIPT):
                return PodRunResult(-1, "", "", timed_out=True)
            return run(self, script, timeout_secs=timeout_secs)

        monkeypatch.setattr(st.SshPodTransport, "run", timed_out)
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert info["cleaned"] is False and info["pods_left"] == []
    assert (world.host.home / FOLDER).is_dir() and not owner.exists()


def test_a_pod_that_could_not_be_stopped_keeps_the_unit_note(world, monkeypatch) -> None:
    from kiro_crew.cloud import host_pod_transport as tr

    job = _with_pod(world)
    preflight = {"ok": True, "pod_runner": "systemd"}
    job = _run(ha.update_facts(world.state, job.id, {"preflight": preflight}))

    def down(*_a: Any, **_k: Any) -> dict:
        raise tr.HostPodError("down_failed", "pod down did not report stopped")

    monkeypatch.setattr(tr, "run_verb", down)
    _updated, info = _run(ha.detach(world.state, job))
    assert info["pods_left"] == ["p1"] and ha.UNITS_TEXT in info["left_behind"]


def test_a_clean_that_got_no_answer_does_not_say_the_units_stay() -> None:
    """The clean script removes the unit files first, so with no answer they may be gone."""
    said = ha._left_behind(False, [], unsure=True, units=True)
    assert said.startswith(ha.UNSURE_TEXT) and ha.UNITS_TEXT not in said
    assert ha.UNITS_TEXT in ha._left_behind(False, [], units=True)


def test_a_host_without_units_names_no_unit_files(world) -> None:
    job = _claim(world, _attach(world))
    _updated, info = _run(ha.detach(world.state, job))
    assert ha.UNITS_TEXT not in info["left_behind"]
    assert ha.runs_units(job) is False
