"""The gateway's record of a pod on a host outlives a slow start, a lost answer and a second
detach: a pod that may run stays named, and a detached host gets no pod.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import test_hosts_attach as base
from test_hosts_attach import APP, _attach, _run, _with_pod

from kiro_crew.apps import host_pods_sdk as hp
from kiro_crew.apps import hosts_attach as ha
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import host_pod_bundle as hb
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.cloud import launch_job as lj
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

# The fixture of the module these tests share a fake host with, by name.
world = base.world

COMMIT = "a" * 40


@pytest.fixture()
def lane(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The host as :func:`run_verb` sees it: the verbs it was sent, and its answers."""
    sent: list[tuple[str, str]] = []
    answers: dict[str, Any] = {}

    def run_verb(_transport: Any, verb: str, name: str, *_args: Any, **_kwargs: Any) -> dict:
        sent.append((verb, name))
        answer = answers.get(verb, {})
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer

    monkeypatch.setattr(tr, "run_verb", run_verb)
    monkeypatch.setattr(hp, "_preflight_refusal", lambda _job, _row: None)
    monkeypatch.setattr(hb, "build", lambda *_a, **_k: hb.Bundle("github", b"", ""))
    return type("Lane", (), {"sent": sent, "answers": answers})


def _sdk(world: Any) -> hosts.AppHostsSDK:
    return hosts.AppHostsSDK(APP, http_app={"state": world.state})


def _up(world: Any, job: Any, name: str = "p2") -> Any:
    return _sdk(world).pod(job.id, "up", name, checkout="/src", commit=COMMIT)


def _pods(world: Any, job: Any) -> list[str]:
    return world.state.cloud_launch_store.get(job.id).app_pods


def test_no_pod_starts_on_a_host_detached_while_its_bundle_was_built(
    world, lane, monkeypatch
) -> None:
    """The detach does not say it is done over a running up; the up then starts nothing,
    and the sweep finishes the detach."""
    job = _attach(world)
    building, go = threading.Event(), threading.Event()

    def build(*_args: Any, **_kwargs: Any) -> hb.Bundle:
        building.set()
        assert go.wait(FALLBACK_TIMEOUT_SECS)
        return hb.Bundle("github", b"", "")

    monkeypatch.setattr(hb, "build", build)
    monkeypatch.setattr(ha, "UP_SETTLE_SECS", 0)

    async def detach_during_the_build() -> None:
        up = asyncio.create_task(_up(world, job))
        try:
            await async_wait_until(building.is_set)
            with pytest.raises(hosts.AppHostRefused) as busy:
                await _sdk(world).remove(job.id)
            assert busy.value.code == hp.POD_BUSY
            # The sweep passes it by, so no other host waits: no failed removal, no backoff.
            assert await hosts.expire_hosts(world.state) == []
            assert "hosts.expire" not in [row["operation"] for row in world.rows]
            asked = world.state.cloud_launch_store.get(job.id)
            assert asked.removal_requested_at and not asked.removed_at
            assert (asked.removal_failures, asked.removal_retry_at) == (0, 0)
        finally:
            go.set()
        with pytest.raises(hosts.AppHostRefused) as going:
            await up
        assert going.value.code == hp.HOST_NOT_READY
        assert await hosts.expire_hosts(world.state) == [job.id]

    _run(detach_during_the_build())
    assert lane.sent == []
    assert ("hosts.remove", "denied", hp.POD_BUSY) in [
        (r["operation"], r["outcome"], r["error"]) for r in world.rows
    ]


@pytest.mark.parametrize(
    ("failure", "kept"),
    [
        (tr.TransportFailed("the host gave no answer"), True),
        (tr.TransportTimedOut("run the command"), True),
        (tr.HostPodError("job_not_started", "the job did not start listening"), True),
        # The host gave up waiting for systemd-run, which may still start the job.
        (tr.HostPodError("timed_out", "systemd-run did not finish in 60s"), True),
        # An earlier start or down of the name still runs there.
        (tr.HostPodError("pod_busy"), True),
        (tr.HostPodError("driver_unsupported"), False),
        (tr.HostPodError("invalid_argument"), False),
        (tr.HostPodError("no_linger"), False),
        # The name's pod there is another host record's, or this start came late.
        (tr.HostPodError("not_this_apps_pod"), False),
        (tr.HostPodError("superseded"), False),
        (tr.HostPodError("host_folder_gone"), False),
    ],
)
def test_a_pod_that_may_have_started_keeps_its_name(world, lane, failure, kept) -> None:
    job = _attach(world)
    lane.answers["start"] = failure
    with pytest.raises((hosts.AppHostFailed, hosts.AppHostRefused)):
        _run(_up(world, job))
    assert _pods(world, job) == (["p2"] if kept else [])
    fresh = world.state.cloud_launch_store.get(job.id)
    _updated, info = _run(ha.detach(world.state, fresh))
    assert info["pods_stopped"] == (["p2"] if kept else [])


def test_a_pod_whose_bundle_was_lost_on_the_way_keeps_its_name(world, lane, monkeypatch) -> None:
    job = _attach(world)
    monkeypatch.setattr(hb, "build", lambda *_a, **_k: hb.Bundle("bundle", b"x", "0" * 64))

    def send(*_args: Any) -> None:
        raise tr.TransportFailed("the host did not confirm the bundle")

    monkeypatch.setattr(tr, "send_bundle", send)
    with pytest.raises(hosts.AppHostFailed):
        _run(_up(world, job))
    assert lane.sent == [("start", "p2")] and _pods(world, job) == ["p2"]
    _run(_sdk(world).pod(job.id, "down", "p2"))
    assert _pods(world, job) == []


def test_one_detach_runs_per_host(world, lane) -> None:
    """The sweep leaves a host that is detached now; a second detach gets that answer, and
    its wish to clean counts."""
    job = _with_pod(world)
    stopping, go = threading.Event(), threading.Event()

    def down() -> dict:
        stopping.set()
        assert go.wait(FALLBACK_TIMEOUT_SECS)
        (world.host.home / "kirocrew-host-pods" / "pods" / "p1").rmdir()
        return {}

    lane.answers["down"] = down

    async def detach_twice() -> tuple[Any, Any]:
        first = asyncio.create_task(ha.detach(world.state, job))
        try:
            await async_wait_until(stopping.is_set)
            assert await hosts.expire_hosts(world.state) == []
            second = asyncio.create_task(ha.detach(world.state, job, clean=True))
            await asyncio.sleep(0)
        finally:
            go.set()
        return await first, await second

    first, second = _run(detach_twice())
    assert first == second and first[1]["pods_stopped"] == ["p1"] and first[1]["cleaned"]
    assert lane.sent == [("down", "p1")] and ha.detaching(world.state) == {}


def test_a_clean_asked_after_its_turn_is_refused(world, lane, monkeypatch) -> None:
    job = _attach(world)
    late: list[Any] = []
    real = hosts._mark_removed

    async def ending(state: Any, ended: Any, *kept: Any) -> Any:
        with pytest.raises(hosts.AppHostRefused) as refused:
            await ha.detach(state, job, clean=True)
        late.append((refused.value.code, refused.value.detail))
        return await real(state, ended, *kept)

    monkeypatch.setattr(hosts, "_mark_removed", ending)
    updated, info = _run(ha.detach(world.state, job))
    assert late == [(hp.HOST_NOT_READY, ha.TOO_LATE_TO_CLEAN_TEXT)]
    assert updated.removed_at and not info["cleaned"]


def test_a_pod_the_host_has_nothing_of_is_not_called_stopped(world, lane) -> None:
    job = _with_pod(world)
    lane.answers["down"] = {"outcome": ha.NOTHING_FOUND}
    updated, info = _run(ha.detach(world.state, job))
    assert updated.removed_at and info["pods_stopped"] == [] and info["pods_left"] == []
    assert info["left_behind"].startswith("Nothing of the pods p1 was found on the host")


def test_a_running_sign_in_does_not_bring_a_stopped_pod_back(world) -> None:
    job = _with_pod(world)
    job.instance_id = "i-0abc"
    store = world.state.cloud_launch_store
    store.save(job)

    class Engine:
        def begin_signin(self, *_args: Any, **_kwargs: Any) -> Any:
            # The pod's down ends while the sign-in, which has its copy, runs.
            _run(hp._release(world.state, job.id, "p1"))
            return SimpleNamespace(
                already_logged_in=True, url="", code="", ports=[], error="", close=lambda: None
            )

    lj.run_signin_retry(store.get(job.id), store, Engine())
    fresh = store.get(job.id)
    assert fresh.signin_detected and fresh.app_pods == []


def test_a_sign_in_does_not_write_over_a_record_it_cannot_read(world) -> None:
    job = _with_pod(world)
    store = world.state.cloud_launch_store
    store._path(job.id).write_text("{", encoding="utf-8")
    with pytest.raises(OSError):
        store.save_signin(job)
    assert store._path(job.id).read_text(encoding="utf-8") == "{"


def test_a_down_that_a_detach_overtook_sends_nothing(world, lane, monkeypatch) -> None:
    """It passed its ready check before the detach asked for the host."""
    job = _with_pod(world)
    transport = hp._transport

    async def detach_first(state: Any, *args: Any) -> Any:
        found = await transport(state, *args)
        state.cloud_launch_store.keep_removal_request(job.id, 1.0)
        return found

    monkeypatch.setattr(hp, "_transport", detach_first)
    with pytest.raises(hosts.AppHostRefused) as going:
        _run(_sdk(world).pod(job.id, "down", "p1"))
    assert going.value.code == hp.HOST_NOT_READY and lane.sent == []
    assert hp._pending_names(world.state) == set()


def test_no_pod_is_added_while_a_sign_in_runs_again(world) -> None:
    """The sign-in's worker saves its own copy of the job, which lacks a name added later."""
    job = _attach(world)
    job.status = lj.RUNNING
    world.state.cloud_launch_store.save(job)
    with pytest.raises(hosts.AppHostRefused) as refused:
        _run(hp._reserve(world.state, job.id, "p2", hosts._Row("hosts.pod.up")))
    assert refused.value.code == hp.HOST_NOT_READY and _pods(world, job) == []
    assert hp._pending_names(world.state) == set()


@pytest.mark.parametrize(
    "change",
    [
        lambda state, jid: hp._record(state, jid, "p2", hosts._Row("hosts.pod.up")),
        lambda state, jid: hp._release(state, jid, "p1"),
        lambda state, jid: hp._remember_sent(state, jid, COMMIT),
    ],
    ids=["record", "release", "remember"],
)
def test_a_pod_change_keeps_what_another_thread_saves_beside_it(world, monkeypatch, change) -> None:
    job = _with_pod(world)
    # A host whose last preflight passed, so a reservation is admitted.
    _run(ha.update_facts(world.state, job.id, {"preflight": {"ok": True, "missing": []}}))
    store = world.state.cloud_launch_store
    read = store._read
    workers: list[threading.Thread] = []

    def signed(fresh: Any) -> None:
        fresh.signin_detected = True

    def read_then_the_worker_saves(path: Any) -> Any:
        seen = read(path)
        if not workers:
            workers.append(threading.Thread(target=store.update, args=(job.id, signed)))
            workers[0].start()
            # Ends at once when nothing holds the store's lock over the read and the save.
            workers[0].join(0.2)  # flake-ok: a longer wait changes nothing, it only shows the race
        return seen

    monkeypatch.setattr(store, "_read", read_then_the_worker_saves)
    _run(change(world.state, job.id))
    workers[0].join(FALLBACK_TIMEOUT_SECS)
    assert store.get(job.id).signin_detected is True


def test_no_name_is_on_the_record_while_the_bundle_is_built(world, lane, monkeypatch) -> None:
    """A gateway that stops during the build leaves no name for a job the host never got;
    the up still counts against the limit meanwhile."""
    job = _attach(world)
    seen: list = []

    def build(*_args: Any, **_kwargs: Any) -> hb.Bundle:
        seen.append(list(_pods(world, job)))
        return hb.Bundle("github", b"", "")

    monkeypatch.setattr(hb, "build", build)
    _run(_up(world, job))
    assert seen == [[]] and _pods(world, job) == ["p2"]


def test_a_name_and_its_release_are_on_disk_before_the_call_answers(world, lane, monkeypatch):
    job = _attach(world)
    store = world.state.cloud_launch_store
    saves: list = []
    save = store.save

    def kept(saved: Any, *, durable: bool = False) -> None:
        saves.append((list(saved.app_pods), durable))
        save(saved, durable=durable)

    monkeypatch.setattr(store, "save", kept)
    _run(_up(world, job))
    _run(_sdk(world).pod(job.id, "down", "p2"))
    assert (["p2"], True) in saves and ([], True) in saves


def test_a_down_of_another_records_pod_gives_the_name_back(world, lane) -> None:
    job = _with_pod(world)
    lane.answers["down"] = tr.HostPodError("not_this_apps_pod")
    with pytest.raises(hosts.AppHostRefused) as refused:
        _run(_sdk(world).pod(job.id, "down", "p1"))
    assert refused.value.code == hp.NOT_THIS_APPS_POD and _pods(world, job) == []
