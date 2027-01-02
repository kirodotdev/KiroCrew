"""Attached hosts: a machine the owner already has, reached over SSH, for one app.

What is pinned: an attach records a host on the attach lane for the app it names, inside
its own limit (``max_attached_per_app``), never twice for one destination; it does not
count against ``max_live_per_app`` and has no lifetime; the app lists it, runs pods on it
through the ssh transport and cannot launch on its lane; removing it detaches (each pod
stopped, the shared connection ended, the record removed) and never deletes the machine;
clean deletes the host pods folder alone, only when every pod stopped, never through a
symlink; and an unreachable host is still forgotten, with what may still run there named.

The host is a folder under ``tmp_path`` reached through a fake ``ssh`` (``fake_ssh.py``)
that runs the remote command with the local ``sh``.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_pod_lane import FakeHost
from fake_ssh import calls, install

from kiro_crew.apps import hosts_attach as ha
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import attach_engine as ae
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

APP = "host-app"
OTHER = "other-app"
DEST = "builder@box.example.test"
#: The install that every app of these tests has, unless a test says another.
INSTALL = "install-one"


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew-home"))
    (tmp_path / "crew-home").mkdir()
    host = FakeHost(tmp_path / "host", tmp_path / "unused.git")
    install(tmp_path / "bin")
    log = tmp_path / "ssh.log"
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    monkeypatch.setenv("FAKE_SSH_HOME", str(host.home))
    monkeypatch.setenv("KIROCREW_POD_BACKEND", "detached")
    monkeypatch.setenv("PYTHONPATH", str(host.site))
    for name in ("FAKE_SSH_FAIL", "FAKE_SSH_FAIL_SHARED", "FAKE_SSH_G"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(st, "control_path", lambda: "/run/fake-attach/%C")
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(hosts, "grant_refusal", lambda _app: "")
    gone: set[str] = set()
    monkeypatch.setattr(ha, "app_is_gone", lambda app: app in gone)
    installs: dict[str, str] = {}
    monkeypatch.setattr(ha, "current_install", lambda app: installs.get(app, INSTALL))
    limits = SimpleNamespace(
        max_live_per_app=2, lifetime_hours=4, sizes=["light"], max_attached_per_app=2
    )
    monkeypatch.setattr(hosts, "_limits", lambda: limits)
    state = SimpleNamespace(
        owner_id="owner-1",
        cloud_launch_sync=True,
        cloud_launch_store=lj.LaunchJobStore(root=tmp_path / "launch-jobs"),
    )
    yield SimpleNamespace(
        state=state,
        host=host,
        log=log,
        limits=limits,
        rows=sink.rows,
        gone=gone,
        installs=installs,
    )
    host.stop_all()


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _attach(world: Any, app: str = APP, dest: str = DEST, port: int = 0) -> Any:
    return _run(
        ha.create(
            world.state,
            app=app,
            destination=dest,
            port=port,
            label="lab",
            facts={
                "user": "fakeuser",
                "hostname": dest.rpartition("@")[2],
                "install": INSTALL,
            },
        )
    )


def test_an_attach_records_a_host_on_the_attach_lane_for_the_app(world) -> None:
    job = _attach(world, port=2222)
    fresh = world.state.cloud_launch_store.get(job.id)
    assert fresh.provider_id == ae.ATTACH_PROVISIONER_ID and fresh.launched_by == APP
    assert fresh.profile == DEST and fresh.status == lj.DONE
    assert hosts.host_view(fresh)["steps"] == []
    assert fresh.region == "" and fresh.expires_at == 0 and fresh.instance_id == ""
    assert fresh.attach["port"] == 2222 and fresh.attach["user"] == "fakeuser"
    assert ae.attach_port(fresh) == 2222
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    assert [h["job_id"] for h in _run(sdk.list())] == [job.id]
    other = hosts.AppHostsSDK(OTHER, http_app={"state": world.state})
    assert _run(other.list()) == []


def test_an_attach_cut_off_after_its_first_write_names_its_install(world, monkeypatch) -> None:
    store, write = world.state.cloud_launch_store, lj.LaunchJobStore.save

    def _write_then_stop(self, job, **kw):
        write(self, job, **kw)
        raise RuntimeError("the gateway stops here")

    monkeypatch.setattr(lj.LaunchJobStore, "save", _write_then_stop)
    with pytest.raises(RuntimeError, match="stops here"):
        _attach(world, port=2222)
    monkeypatch.setattr(lj.LaunchJobStore, "save", write)
    [left] = store.list()
    assert left.status == lj.DONE and left.region == ""
    assert left.attach["install"] == INSTALL and left.attach["port"] == 2222
    world.installs[APP] = "another-install"
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    assert _run(sdk.list()) == [] and ha.of_an_earlier_install(left)


def test_an_attached_host_view_says_detach_and_its_own_facts(world) -> None:
    job = _attach(world, port=2222)
    facts = {
        "hostname": "box.example",
        "host_key_checked": False,
        "via_proxy": True,
        "preflight": {
            "ok": True,
            "driver": "bootstrap",
            "driver_reason": "no pod verbs",
        },
    }
    fresh = _run(ha.update_facts(world.state, job.id, facts))
    view = hosts.host_view(fresh)
    assert view["removal"] == "detach"
    attach = view["attach"]
    assert attach["port"] == 2222 and attach["remote_user"] == "fakeuser"
    assert attach["hostname"] == "box.example" and attach["via_proxy"] is True
    assert attach["host_key_checked"] is False and attach["attached_at"] > 0
    assert attach["preflight"]["driver"] == "bootstrap"
    assert attach["preflight"]["driver_reason"] == "no pod verbs"
    launched = lj.LaunchJob(id="a" * 12, profile="p", region="r", size_key="light")
    assert hosts.host_view(launched)["removal"] == "delete"
    assert hosts.host_view(launched)["attach"] is False


def test_an_attach_has_its_own_limit_and_never_twice(world) -> None:
    _attach(world)
    with pytest.raises(ha.AttachRefused) as twice:
        _attach(world)
    assert twice.value.code == ha.ALREADY_ATTACHED
    _attach(world, dest="box-two")
    with pytest.raises(ha.AttachRefused) as limit:
        _attach(world, dest="box-three")
    assert limit.value.code == ha.ATTACH_LIMIT_REACHED
    _attach(world, app=OTHER, dest="box-four")


@pytest.mark.parametrize("typed", [DEST, "  builder@BOX.Example.TEST "])
def test_an_address_another_app_has_attached_is_refused_before_anything_is_made(
    world, typed
) -> None:
    _attach(world)
    before = sorted(j.id for j in world.state.cloud_launch_store.list())
    with pytest.raises(ha.AttachRefused) as taken:
        _attach(world, app=OTHER, dest=typed)
    assert taken.value.code == ha.ATTACHED_FOR_ANOTHER_APP and APP in taken.value.detail
    assert sorted(j.id for j in world.state.cloud_launch_store.list()) == before
    # Another port, or the same machine under another alias, is another address.
    _attach(world, app=OTHER, port=2222)
    _attach(world, app=OTHER, dest="another-alias")
    assert ha.address(" Builder@BOX.test ", 0) == ("Builder", "box.test", 0)


def test_no_machine_is_attached_while_the_owners_limits_cannot_be_read(world, monkeypatch) -> None:
    monkeypatch.setattr(hosts, "_limits", lambda: None)
    with pytest.raises(ha.AttachRefused) as unread:
        _attach(world)
    assert unread.value.code == hosts.LIMITS_UNREADABLE
    assert ha.attached_jobs(world.state.cloud_launch_store.list(), APP) == []
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    assert _run(sdk.limits())["max_attached_per_app"] == 0


def test_attached_hosts_do_not_count_as_launched_and_have_no_lifetime(world) -> None:
    job = _attach(world)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    limits = _run(sdk.limits())
    assert limits["live"] == 0 and limits["attached"] == 1
    assert limits["max_attached_per_app"] == 2
    assert not hosts.is_live(job, APP)
    assert _run(hosts.expire_hosts(world.state, now=10**12)) == []
    assert not world.state.cloud_launch_store.get(job.id).removed_at


def test_the_lane_is_offered_and_cannot_be_launched(world) -> None:
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    assert ae.ATTACH_PROVISIONER_ID in [r["id"] for r in _run(sdk.providers())]
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(sdk.launch(ae.ATTACH_PROVISIONER_ID, "", "", "light"))
    assert caught.value.code == hosts.ATTACH_ONLY


def test_a_pod_verb_on_an_attached_host_goes_over_ssh(world) -> None:
    job = _attach(world)
    fresh = world.state.cloud_launch_store.get(job.id)
    fresh.app_pods = ["p1"]
    world.state.cloud_launch_store.save(fresh)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    view = _run(sdk.pod(job.id, "status", "p1"))
    assert view["phase"] == "" and view["status"] == "down"
    ran = [argv for argv in calls(world.log) if "-G" not in argv]
    # The read's script and the forward its answer comes back on both go to the host.
    assert ran and all(argv[argv.index("--") + 1] == DEST for argv in ran)


def test_an_attached_hosts_calls_name_the_account_its_attachment_checked(world) -> None:
    """Every ssh call names the hostname, user and port the attachment recorded, so an
    alias the owner's configuration points elsewhere later cannot move the host's pods."""
    job = _attach(world)
    fresh = world.state.cloud_launch_store.get(job.id)
    fresh.attach = {**fresh.attach, "resolved_port": 2200}
    fresh.app_pods = ["p1"]
    world.state.cloud_launch_store.save(fresh)
    seen = fresh.attach
    assert seen["hostname"] and seen["user"]
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    _run(sdk.pod(job.id, "status", "p1"))
    ran = [argv for argv in calls(world.log) if "-G" not in argv]
    assert ran
    for argv in ran:
        head = argv[: argv.index("--")]
        assert f"HostName={seen['hostname']}" in head and f"User={seen['user']}" in head
        assert head[head.index("-p") + 1] == "2200"


def _claim(world: Any, job: Any) -> Any:
    """*job* as a check that reached the fake host left it: its pods folder made there."""
    (world.host.home / "kirocrew-host-pods").mkdir(parents=True, exist_ok=True)
    return _run(ha.update_facts(world.state, job.id, {"folder_made": True}))


def _with_pod(world: Any) -> Any:
    job = _claim(world, _attach(world))
    fresh = world.state.cloud_launch_store.get(job.id)
    fresh.app_pods = ["p1"]
    world.state.cloud_launch_store.save(fresh)
    (world.host.home / "kirocrew-host-pods" / "pods" / "p1").mkdir(parents=True)
    return fresh


def test_removing_an_attached_host_detaches_it(world) -> None:
    job = _with_pod(world)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    view = _run(sdk.remove(job.id))
    assert view["removed_at"] > 0
    assert view["pods_stopped"] == ["p1"] and "kirocrew-host-pods" in view["left_behind"]
    assert view["pods_left"] == [] and view["cleaned"] is False
    assert not (world.host.home / "kirocrew-host-pods" / "pods" / "p1").exists()
    assert (world.host.home / "kirocrew-host-pods").is_dir()
    seen = calls(world.log)
    assert any("-O" in argv and "exit" in argv for argv in seen)


def test_a_detach_lets_no_up_start_a_pod_it_does_not_stop(world, monkeypatch) -> None:
    """A detach marks the host as being removed before it reads the pods, and stops a
    pod whose up was let through before the mark only once that up has ended."""
    from kiro_crew.apps import host_pods_sdk as hp
    from kiro_crew.cloud import host_pod_transport as tr

    job = _with_pod(world)
    job.app_pods = ["p1", "p2"]
    world.state.cloud_launch_store.save(job)
    running = hp._pending_names(world.state)
    running.add((job.id, "p2"))
    downs: list[tuple[str, bool, bool]] = []

    def run_verb(transport: Any, verb: str, name: str, **kwargs: Any) -> dict:
        marked = bool(world.state.cloud_launch_store.get(job.id).removal_requested_at)
        downs.append((name, marked, (job.id, name) in running))
        return {}

    monkeypatch.setattr(tr, "run_verb", run_verb)

    async def detach_while_an_up_runs() -> Any:
        task = asyncio.create_task(ha.detach(world.state, job))
        await async_wait_until(
            lambda: world.state.cloud_launch_store.get(job.id).removal_requested_at
        )
        assert downs == []
        running.discard((job.id, "p2"))
        return await task

    _updated, info = _run(detach_while_an_up_runs())
    assert info["pods_stopped"] == ["p1", "p2"]
    assert downs == [("p1", True, False), ("p2", True, False)]


def test_clean_deletes_the_host_pods_folder_and_nothing_else(world) -> None:
    job = _with_pod(world)
    (world.host.home / "keep.txt").write_text("mine\n", encoding="utf-8")
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert info["pods_stopped"] == ["p1"] and info["cleaned"] is True
    assert not (world.host.home / "kirocrew-host-pods").exists()
    assert (world.host.home / "keep.txt").read_text(encoding="utf-8") == "mine\n"
    assert info["left_behind"] == "Nothing this product made is left on the host."


def _unreadable_record(world: Any) -> None:
    root = world.state.cloud_launch_store._root
    root.mkdir(parents=True, exist_ok=True)
    (root / ("f" * 12 + ".json")).write_text("{not json", encoding="utf-8")


def test_an_attach_waits_while_a_launch_record_cannot_be_read(world) -> None:
    _unreadable_record(world)
    with pytest.raises(ha.AttachRefused) as caught:
        _attach(world)
    assert caught.value.code == hosts.LAUNCH_RECORD_UNREADABLE
    assert ha.attached_jobs(world.state.cloud_launch_store.list()) == []


@pytest.mark.parametrize(
    ("app", "code"), [(APP, ha.ALREADY_ATTACHED), (OTHER, ha.ATTACHED_FOR_ANOTHER_APP)]
)
def test_a_second_alias_of_an_attached_ssh_account_is_refused(world, app, code) -> None:
    """Pods on one SSH account share its pods folder and their names: one attachment each."""
    facts = {
        "user": "fakeuser",
        "hostname": "box.example.test",
        "resolved_port": 22,
        "install": INSTALL,
    }
    _run(ha.create(world.state, app=APP, destination=DEST, port=0, label="", facts=facts))
    before = sorted(j.id for j in world.state.cloud_launch_store.list())
    with pytest.raises(ha.AttachRefused) as caught:
        _run(
            ha.create(
                world.state,
                app=app,
                destination="second-alias",
                port=0,
                label="",
                facts={**facts, "hostname": "BOX.Example.test"},
            )
        )
    assert caught.value.code == code
    assert sorted(j.id for j in world.state.cloud_launch_store.list()) == before
    other_port = {**facts, "resolved_port": 2222}
    _run(ha.create(world.state, app=app, destination="third", port=0, label="", facts=other_port))


def test_a_stop_the_host_job_refused_keeps_the_pod_and_its_folder(world, monkeypatch) -> None:
    """The job answers ``down_failed`` unless ``pod down`` said stopped or reclaimed."""
    from kiro_crew.cloud import host_pod_transport as tr

    job = _with_pod(world)

    def down(*_a, **_k):
        raise tr.HostPodError("down_failed", "pod down did not report stopped or reclaimed")

    monkeypatch.setattr(tr, "run_verb", down)
    updated, info = _run(ha.detach(world.state, job, clean=True))
    assert updated.removed_at and info["pods_left"] == ["p1"] and info["pods_stopped"] == []
    assert info["cleaned"] is False
    assert (world.host.home / "kirocrew-host-pods" / "pods" / "p1").is_dir()


def test_a_pod_whose_down_ran_out_of_time_is_tried_once_more(world, monkeypatch) -> None:
    """Another pod's fetch can hold the shared clone's lock past a ``down``'s time: the pod
    is stopped and only its folder is left, so the detach tries it again at its end."""
    from kiro_crew.cloud import host_pod_transport as tr

    job = _with_pod(world)
    real, downs = tr.run_verb, []

    def run_verb(transport: Any, verb: str, *args: Any, **kwargs: Any) -> dict:
        if verb == "down":
            downs.append(args[0])
            if len(downs) == 1:
                raise tr.HostPodError("down_failed", "down ran out of its seconds")
        return real(transport, verb, *args, **kwargs)

    monkeypatch.setattr(tr, "run_verb", run_verb)
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert downs == ["p1", "p1"]
    assert info["pods_stopped"] == ["p1"] and info["pods_left"] == [] and info["cleaned"] is True


@pytest.mark.parametrize("how", ["removed", "forgotten"])
def test_a_detach_after_another_one_ended_does_nothing_more(world, how) -> None:
    """The sweep's detach can end just before the owner's begins, on an older copy."""
    job = _with_pod(world)
    store = world.state.cloud_launch_store
    older = store.get(job.id)
    _run(ha.detach(world.state, job))
    if how == "forgotten":
        store.delete(job.id)
    before = len(calls(world.log))
    _updated, info = _run(ha.detach(world.state, older, clean=True))
    assert calls(world.log)[before:] == [], "nothing more is asked of the machine"
    assert info["pods_left"] == [] and info["cleaned"] is False
    assert info["left_behind"] == ha.ALREADY_DETACHED


def test_clean_refuses_a_symlinked_pods_folder(world, tmp_path) -> None:
    job = _attach(world)
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "precious").write_text("x\n", encoding="utf-8")
    (world.host.home / "kirocrew-host-pods").symlink_to(target)
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert info["cleaned"] is False and (target / "precious").exists()


def test_an_unreachable_host_is_still_forgotten_and_says_what_may_run(world, monkeypatch) -> None:
    job = _with_pod(world)
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    updated, info = _run(ha.detach(world.state, job, clean=True))
    assert updated.removed_at > 0 and info["pods_left"] == ["p1"] and info["cleaned"] is False
    assert "p1" in info["left_behind"] and ha.recover_down() in info["left_behind"]
    # The host job's own down, with the attach lane's confinement: never the bare CLI,
    # which reaches the machine user's ordinary pods.
    assert "KCHP_CONFINE=1" in info["left_behind"] and "/job-" in info["left_behind"]
    assert "kirocrew pod down" not in info["left_behind"]


def test_the_recovery_command_runs_the_job_the_host_has(world, tmp_path) -> None:
    """A host the detach could not reach may hold an older job than this gateway's."""
    import subprocess

    job_dir = world.host.home / "kirocrew-host-pods" / "job-0123older"
    job_dir.mkdir(parents=True)
    seen = tmp_path / "seen.txt"
    (job_dir / "host_pod_job.py").write_text(
        "import os, sys\n"
        f"open({str(seen)!r}, 'w').write(' '.join(sys.argv[1:]) + ' '"
        " + os.environ['KCHP_CONFINE'])\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        ["sh", "-c", ha.recover_down().replace("python3", sys.executable, 1) + " p1"],
        env={**os.environ, "HOME": str(world.host.home)},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    assert seen.read_text(encoding="utf-8") == "down p1 1"


def test_the_recovery_command_skips_a_cut_write_and_runs_the_jobs_own_python(tmp_path) -> None:
    """A host with no bare ``python3``, whose newest ``job-*`` folder a write cut short."""
    import shutil
    import subprocess

    home = tmp_path / "home"
    older = home / "kirocrew-host-pods" / "job-0123older"
    older.mkdir(parents=True)
    seen = tmp_path / "seen.txt"
    (older / "host_pod_job.py").write_text(
        f"import sys\nopen({str(seen)!r}, 'w').write(' '.join(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    (older / "python").write_text(sys.executable, encoding="utf-8")
    os.utime(older, (1_000_000_000, 1_000_000_000))
    (home / "kirocrew-host-pods" / "job-4567newer").mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    for tool in ("ls", "head", "cat"):
        (tools / tool).symlink_to(shutil.which(tool) or f"/bin/{tool}")
    done = subprocess.run(
        ["/bin/sh", "-c", ha.recover_down() + " p1"],
        env={"HOME": str(home), "PATH": str(tools)},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    assert seen.read_text(encoding="utf-8") == "down p1"


# ── the app is uninstalled ──


def test_an_uninstall_leaves_no_machine_attached(world) -> None:
    """The app's machines are detached by the sweep, and no later app of its name gets them."""
    job = _with_pod(world)
    other = _attach(world, app=OTHER, dest="box-four")
    store = world.state.cloud_launch_store
    told, how = ha.ask_to_detach(store, APP)
    assert f"lab ({DEST}) was attached for host-app. {ha.LOOKS}" in told and ": p1." in told
    assert "~/kirocrew-host-pods stays" in told and ha.recover_down() in how
    assert calls(world.log) == [], "an uninstall waits for no machine"
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    assert _run(sdk.list()) == []
    for use in (sdk.status(job.id), sdk.pod(job.id, "status", "p1"), sdk.remove(job.id)):
        with pytest.raises(hosts.AppHostRefused) as gone:
            _run(use)
        assert gone.value.code == hosts.UNKNOWN_HOST
    with pytest.raises(ha.AttachRefused) as early:
        _attach(world)
    assert early.value.code == ha.STILL_DETACHING
    assert _run(hosts.expire_hosts(world.state)) == [job.id]
    assert not (world.host.home / "kirocrew-host-pods" / "pods" / "p1").exists()
    assert not store.get(other.id).removal_requested_at
    assert _attach(world).launched_by == APP
    assert ha.ask_to_detach(store, "no-such-app") == []


def test_the_sweep_asks_for_what_an_uninstall_could_not(world, monkeypatch) -> None:
    """A failed write leaves the machine attached for an app that is gone."""
    job = _with_pod(world)
    other = _attach(world, app=OTHER, dest="box-four")
    store = world.state.cloud_launch_store
    with monkeypatch.context() as broken:
        broken.setattr(store, "update", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        told, how = ha.ask_to_detach(store, APP)
    assert "not detached yet: disk full" in told and ha.RETRIES in told
    assert ": p1." in told and ha.recover_down() in how
    start = time.time()

    def sweep(after: float) -> list[str]:
        return _run(hosts.expire_hosts(world.state, now=start + after))

    world.gone.add(APP)
    assert sweep(0) == sweep(10) == [], "one look is not enough"
    world.gone.clear()
    assert sweep(300) == [], "an installed app keeps its machine"
    world.gone.add(APP)
    assert sweep(600) == [], "the count starts again"
    assert sweep(600 + ha.GONE_SECS) == [job.id]
    assert not (world.host.home / "kirocrew-host-pods" / "pods" / "p1").exists()
    assert not store.get(other.id).removal_requested_at


def test_an_app_that_is_busy_holds_up_no_other_host(world, monkeypatch) -> None:
    """An install or update holds the app's lock across a build. The count starts again."""
    from kiro_crew.apps.manager import app_lifecycle_lock

    job = _attach(world)
    world.gone.add(APP)
    start = time.time()

    async def sweeps() -> list[list[str]]:
        seen = [await hosts.expire_hosts(world.state, now=start)]
        async with app_lifecycle_lock(APP):
            seen.append(await hosts.expire_hosts(world.state, now=start + 300))
        seen.append(await hosts.expire_hosts(world.state, now=start + 600))
        seen.append(await hosts.expire_hosts(world.state, now=start + 900))
        return seen

    assert _run(sweeps()) == [[], [], [], [job.id]]


@pytest.mark.parametrize("uninstalled", [True, False])
def test_the_bell_names_the_pods_a_sweep_could_not_stop(world, monkeypatch, uninstalled) -> None:
    """No page lists the machine of an uninstalled app any more. An owner's own detach says it."""
    job = _with_pod(world)
    store = world.state.cloud_launch_store
    notes: list[tuple] = []
    world.state.notify = lambda *args, **more: notes.append((*args, more.get("waits_on_person")))
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    if uninstalled:
        ha.ask_to_detach(store, APP)
        assert _run(hosts.expire_hosts(world.state)) == [job.id]
        ((_kind, title, text, waits),) = notes
        assert APP in title and f"lab ({DEST})" in title
        assert "p1" in text and ha.recover_down() in text and waits is True
    else:
        _job, answer = _run(ha.detach(world.state, job))
        assert answer["pods_left"] == ["p1"] and notes == []


def test_a_record_that_cannot_be_read_is_told_and_swept_once_it_can(world) -> None:
    job = _attach(world)
    store = world.state.cloud_launch_store
    kept = store._path(job.id).read_text(encoding="utf-8")
    store._path(job.id).write_text("{", encoding="utf-8")
    (told,) = ha.ask_to_detach(store, APP)
    assert "1 saved host record(s) could not be read" in told and ha.RETRIES in told
    world.gone.add(APP)
    store._path(job.id).write_text(kept, encoding="utf-8")
    start = time.time()
    assert _run(hosts.expire_hosts(world.state, now=start)) == []
    assert _run(hosts.expire_hosts(world.state, now=start + ha.GONE_SECS)) == [job.id]


def test_a_machine_of_an_earlier_install_counts_against_no_limit(world) -> None:
    world.limits.max_attached_per_app = 1
    _attach(world)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    assert _run(sdk.limits())["attached"] == 1
    world.installs[APP] = "two"
    assert _run(sdk.limits())["attached"] == 0
    facts = {"user": "fakeuser", "hostname": "box-two", "install": "two"}
    _run(ha.create(world.state, app=APP, destination="box-two", port=0, label="", facts=facts))
    assert _run(sdk.limits())["attached"] == 1


def test_a_machine_of_an_app_that_is_gone_is_still_being_detached(world) -> None:
    _attach(world, app=OTHER)
    world.gone.add(OTHER)
    with pytest.raises(ha.AttachRefused) as taken:
        _attach(world)
    assert taken.value.code == ha.STILL_DETACHING


def test_a_machine_asked_to_go_before_its_uninstall_rings_the_bell_too(world, monkeypatch) -> None:
    """A detach that waited for a pod's start leaves the ask, then the command line uninstalls."""
    job = _with_pod(world)
    job.removal_requested_at = time.time()
    world.state.cloud_launch_store.save(job)
    monkeypatch.setattr(hosts, "_sweep_due", lambda _job, _now: False)
    world.gone.add(APP)
    start = time.time()
    for at in (0, ha.GONE_SECS):
        _run(hosts.expire_hosts(world.state, now=start + at))
    assert world.state.cloud_launch_store.get(job.id).launched_by == APP + ha.UNINSTALLED


@pytest.mark.parametrize("gone", [True, False])
def test_the_sweeps_own_detach_tells_what_stays(world, monkeypatch, gone) -> None:
    """A detach that waited is ended by the sweep: on its first pass, before it can say that
    the app is gone, and for an app that is still there. Nobody reads the sweep's answer."""
    job = _with_pod(world)
    job.removal_requested_at = time.time()
    world.state.cloud_launch_store.save(job)
    notes: list[tuple] = []
    world.state.notify = lambda *args, **_kwargs: notes.append(args)
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    if gone:
        world.gone.add(APP)
    assert _run(hosts.expire_hosts(world.state)) == [job.id]
    ((_kind, title, text),) = notes
    assert APP in title and "p1" in text and ha.recover_down() in text
    assert "is detached now" in text and "is uninstalled" not in text


def test_an_app_installed_anew_under_the_name_gets_no_machine(world) -> None:
    """The command line can uninstall and install again before the sweep looks once."""
    job, other = _attach(world), _attach(world, app=OTHER, dest="box-four")
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    assert [h["job_id"] for h in _run(sdk.list())] == [job.id], "an update keeps the install"
    world.installs[APP] = ""
    assert _run(sdk.list()) == [] and _run(hosts.expire_hosts(world.state)) == []
    with pytest.raises(ha.AttachRefused) as unread:
        _attach(world, dest="box-five")
    assert unread.value.code == ha.INSTALL_UNREADABLE and "install the app again" in str(
        unread.value
    )
    world.installs[APP] = "install-two"
    assert _run(sdk.list()) == []
    with pytest.raises(hosts.AppHostRefused) as unknown:
        _run(sdk.status(job.id))
    assert unknown.value.code == hosts.UNKNOWN_HOST
    with pytest.raises(ha.AttachRefused) as late:
        _attach(world, dest="box-five")
    assert late.value.code == ha.UNKNOWN_APP, "admitted for the install that is gone"
    facts = {"user": "fakeuser", "hostname": "box.example.test", "install": "install-two"}

    def attach_anew() -> Any:
        return _run(
            ha.create(world.state, app=APP, destination=DEST, port=0, label="", facts=facts)
        )

    with pytest.raises(ha.AttachRefused) as early:
        attach_anew()
    assert early.value.code == ha.STILL_DETACHING
    assert _run(hosts.expire_hosts(world.state)) == [job.id]
    assert not world.state.cloud_launch_store.get(other.id).removal_requested_at
    assert attach_anew().launched_by == APP


def test_the_install_is_the_apps_secret_and_not_its_record(tmp_path, monkeypatch) -> None:
    """Two installs in one second have the same ``installedAt``, and a sandbox can write it."""
    from kiro_crew.apps import crew_api_grant, protected_app_state

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    assert ha.current_install(APP) == ""
    protected_app_state.write_secret(APP, "first")
    first = ha.current_install(APP)
    assert first and first == ha.current_install(APP)
    assert first != crew_api_grant.install_of(APP), "no other record's identity"
    protected_app_state.write_secret(APP, "second")
    assert ha.current_install(APP) not in ("", first)


def test_an_attach_that_ends_after_the_uninstall_is_refused(world) -> None:
    world.gone.add(APP)
    with pytest.raises(ha.AttachRefused) as gone:
        _attach(world)
    assert gone.value.code == ha.UNKNOWN_APP and world.state.cloud_launch_store.list() == []


def test_an_app_is_gone_only_when_that_is_known(tmp_path, monkeypatch) -> None:
    from kiro_crew.apps import manager_records as records

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    assert not ha.app_is_gone(APP), "no apps folder: a data home that is not there"
    record = records.app_dir(APP) / records.INSTALLED_META_FILENAME
    (record.parent / "data").mkdir(parents=True)
    assert ha.app_is_gone(APP), "an uninstall keeps the data"
    marker = records._update_marker_dir(APP)
    marker.mkdir(parents=True)
    assert not ha.app_is_gone(APP), "an update runs, or a crash ended it"
    marker.rmdir()
    record.write_text("{", encoding="utf-8")
    assert not ha.app_is_gone(APP), "a record that cannot be read"
    with monkeypatch.context() as denied:
        denied.setattr(os, "lstat", lambda *_a, **_k: (_ for _ in ()).throw(PermissionError()))
        assert not ha.app_is_gone(APP)
        denied.undo()
    record.unlink()
    assert ha.app_is_gone(APP)
    record.symlink_to(tmp_path / "nowhere")
    assert not ha.app_is_gone(APP), "a link that leads nowhere"
    record.unlink()
    (record.parent / "data").rmdir()
    record.parent.rmdir()
    record.parent.symlink_to(tmp_path / "unplugged-disk")
    assert not ha.app_is_gone(APP), "its folder is on a disk that is away"


def test_the_uninstall_of_the_command_line_tells_and_writes_nothing(world, capsys) -> None:
    """It runs beside a gateway that has its own copy of each record."""
    from kiro_crew.cli_commands_app import _leave_attached_hosts

    store = lj.LaunchJobStore()
    job = store.create(
        profile=DEST,
        region="",
        size_key="",
        provider_id=ae.ATTACH_PROVISIONER_ID,
        launched_by=APP,
        label="lab\x1b[2K\nok",
    )
    with pytest.MonkeyPatch.context() as broken:
        broken.setattr(lj.LaunchJobStore, "snapshot", lambda _self: 1 / 0)
        _leave_attached_hosts(APP)
    assert ha.RETRIES in capsys.readouterr().err
    _leave_attached_hosts(APP)
    told = capsys.readouterr().err
    assert "was attached for host-app" in told and "\x1b" not in told and told.count("\n") == 1
    assert ha.LOOKS_TWICE in told
    assert not lj.LaunchJobStore().get(job.id).removal_requested_at


# ── the preflight ──


def test_the_preflight_reads_the_host_over_ssh_and_names_its_driver(world) -> None:
    job = _attach(world)
    seen = _run(ha.preflight(job))
    # A pod on a macOS host runs under launchd; elsewhere this fake host has no user manager.
    runner = "launchd" if sys.platform == "darwin" else "detached"
    assert seen["driver"] == "installed" and f"{runner} runner" in seen["driver_reason"]
    assert seen["platform"] in ("Linux", "Darwin") and seen["runner"] == "detached"
    assert isinstance(seen["missing"], list) and seen["checked_at"] > 0


def test_the_preflight_builds_its_probe_off_the_event_loop(world, monkeypatch) -> None:
    from kiro_crew.cloud import host_pod_scripts as hps

    on_loop: list[bool] = []
    build = hps.script

    def watched(*args: Any, **kwargs: Any) -> str:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return build(*args, **kwargs)

    monkeypatch.setattr(hps, "script", watched)
    _run(ha.preflight(_attach(world)))
    assert on_loop == [False]


def test_a_preflight_that_cannot_connect_names_why(world, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_SSH_FAIL", "Host key verification failed.")
    seen = _run(ha.preflight(_attach(world)))
    assert seen["ok"] is False and seen["code"] == st.HOST_KEY_UNKNOWN
    assert "known hosts" in seen["missing"][0]


def test_a_windows_host_is_refused_clearly(world, monkeypatch) -> None:
    from kiro_crew.platform.interfaces_pods import PodRunResult

    class _Windows:
        def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
            return PodRunResult(
                1, "", "'exec' is not recognized as an internal or external command"
            )

    monkeypatch.setattr(
        ae, "engine_for_job", lambda job: SimpleNamespace(pod_transport=lambda **k: _Windows())
    )
    seen = _run(ha.preflight(_attach(world)))
    assert seen["code"] == "platform_unsupported" and "Windows" in seen["missing"][0]


# ── a host that cannot run pods ──


@pytest.mark.parametrize(
    ("preflight", "can"),
    [
        ({"ok": False, "driver": "none", "missing": ["Install Python 3.12 or newer."]}, False),
        ({}, False),
        ({"ok": True, "driver": "bootstrap", "missing": []}, True),
    ],
)
def test_up_is_refused_before_anything_is_sent_when_the_preflight_failed(
    world, preflight, can
) -> None:
    job = _attach(world)
    fresh = _run(ha.update_facts(world.state, job.id, {"preflight": preflight}))
    assert hosts.host_view(fresh)["can_run_pods"] is can
    if can:
        return
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(sdk.pod(job.id, "up", "p1", checkout="/nowhere", commit="a" * 40))
    assert caught.value.code == "host_cannot_run_pods"
    assert calls(world.log) == [] and world.state.cloud_launch_store.get(job.id).app_pods == []
    if preflight:
        assert "Python 3.12" in str(caught.value)


def test_a_launched_host_with_a_pod_lane_can_run_pods(world) -> None:
    launched = lj.LaunchJob(id="b" * 12, profile="p", region="r", size_key="light")
    launched.provider_id = "aws_ec2"
    assert hosts.host_view(launched)["can_run_pods"] is True


# ── what a detach says is left ──


def test_removing_an_attached_host_answers_what_stays_on_it(world, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    job = _attach(world)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
    view = _run(sdk.remove(job.id))
    assert view["removal"] == "detach" and view["removed_at"] > 0
    assert view["left_behind"] == ha.NOTHING_MADE
    assert view["pods_stopped"] == [] and view["pods_left"] == [] and view["cleaned"] is False


def test_a_host_never_reached_says_nothing_is_left(world, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    job = _attach(world)
    preflight = _run(ha.preflight(job))
    assert preflight["reached"] is False
    fresh = _run(ha.update_facts(world.state, job.id, ha.preflight_facts(preflight)))
    _updated, info = _run(ha.detach(world.state, fresh))
    assert info["left_behind"] == ha.NOTHING_MADE and info["pods_left"] == []


def test_a_host_a_preflight_reached_still_names_the_folder(world, monkeypatch) -> None:
    job = _attach(world)
    preflight = _run(ha.preflight(job))
    assert preflight["reached"] is True
    _run(ha.update_facts(world.state, job.id, ha.preflight_facts(preflight)))
    # A later check that cannot connect does not forget the folder is there.
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    later = _run(ha.preflight(job))
    fresh = _run(ha.update_facts(world.state, job.id, ha.preflight_facts(later)))
    assert ha.folder_made(fresh)
    _updated, info = _run(ha.detach(world.state, fresh))
    assert "kirocrew-host-pods stays on the host" in info["left_behind"]


# ── names ──


@pytest.mark.parametrize(
    ("dest", "user", "port", "label"),
    [
        ("box.example.test", "dev", 0, "dev@box.example.test"),
        ("builder@box.example.test", "", 2222, "builder@box.example.test:2222"),
        ("kc-alias", "", 0, "kc-alias"),
    ],
)
def test_an_attached_host_is_named_by_its_destination_and_user(world, dest, user, port, label):
    job = _run(
        ha.create(
            world.state,
            app=APP,
            destination=dest,
            port=port,
            label="",
            facts={"user": user, "install": INSTALL},
        )
    )
    view = hosts.host_view(world.state.cloud_launch_store.get(job.id))
    assert view["label"] == label
    assert view["attach"]["destination"] == dest and view["attach"]["remote_user"] == user


def test_the_owners_own_label_is_kept(world) -> None:
    view = hosts.host_view(_attach(world))
    assert view["label"] == "lab" and view["attach"]["destination"] == DEST


@pytest.mark.parametrize("code", ["transport_timed_out", "no_answer"])
def test_a_preflight_answer_lost_after_sending_keeps_the_folder_sentence(world, code) -> None:
    job = _attach(world)
    lost = {"ok": False, "reached": False, "code": code, "missing": ["x"]}
    fresh = _run(ha.update_facts(world.state, job.id, ha.preflight_facts(lost)))
    _updated, info = _run(ha.detach(world.state, fresh))
    assert info["left_behind"] != ha.NOTHING_MADE and "kirocrew-host-pods" in info["left_behind"]


def test_an_attached_hosts_pod_parts_read_no_deployment_lane(monkeypatch) -> None:
    """Listing attached hosts reads them on the event loop: no cloud configuration file read."""
    from kiro_crew.apps import host_pods_sdk as pods
    from kiro_crew.cloud.attach_engine import ATTACH_PROVISIONER_ID
    from kiro_crew.platform import provisioner_listing

    def _listed() -> list:
        raise AssertionError("the deployment's lanes were listed")

    monkeypatch.setattr(provisioner_listing, "offered_provisioners", _listed)
    assert pods.lane_pod_parts(ATTACH_PROVISIONER_ID) == ("run", "forward")


# ── a clean never deletes a pod it did not stop, and says what it left ──


# ── what a check and a detach say about a host the job reached ──


def _lane_answering(monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
    from kiro_crew.platform.interfaces_pods import PodRunResult

    lane = SimpleNamespace(run=lambda _script, timeout_secs: PodRunResult(1, stdout, ""))
    engine = SimpleNamespace(pod_transport=lambda **_k: lane)
    monkeypatch.setattr(ae, "engine_for_job", lambda _job: engine)


def test_a_check_the_host_job_refused_made_the_folder(monkeypatch) -> None:
    _lane_answering(monkeypatch, 'KCHP-RESULT {"ok": false, "code": "timed_out", "detail": ""}\n')
    seen = _run(ha.preflight(SimpleNamespace(profile=DEST, attach={})))
    assert seen["code"] == "timed_out"
    assert ha.preflight_facts(seen)["folder_made"] is True


def test_a_check_refused_before_the_job_is_written_claimed_the_folder(monkeypatch) -> None:
    """The folder's owner check runs before the tools' (``attach_engine.owner_check``)."""
    _lane_answering(monkeypatch, 'KCHP-RESULT {"ok": false, "code": "no_tools", "detail": "x"}\n')
    seen = _run(ha.preflight(SimpleNamespace(profile=DEST, attach={})))
    assert ha.preflight_facts(seen)["folder_made"] is ha.preflight_facts(seen)["claimed"] is True


def test_a_check_another_attachments_folder_refused_made_nothing(monkeypatch) -> None:
    _lane_answering(monkeypatch, 'KCHP-RESULT {"ok": false, "code": "folder_claimed"}\n')
    seen = _run(ha.preflight(SimpleNamespace(profile=DEST, attach={})))
    assert seen["missing"] == [ha.FOLDER_CLAIMED_TEXT]
    assert "folder_made" not in ha.preflight_facts(seen)
