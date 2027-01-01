"""The host pods folder names the attachment it is for: every script checks it first.

What is pinned (``attach_engine.owner_check``): a second attachment cannot use a pods
folder another one has, whichever gateway or alias it came through, until that one gives
it up (a detach that stopped every pod) or the owner frees it; a folder that is gone,
replaced or copied from another machine is not this attachment's, so no verb acts there;
a check claims again only a folder that keeps no pod; a check claiming the folder while a
clean deletes it keeps its new folder; a check waits out no detach, and a detach waits for
a check; and accounts behind jump hosts are told apart by the host, not by their address.

The host is a folder under ``tmp_path`` reached through a fake ``ssh`` (``fake_ssh.py``).
"""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest
from test_hosts_attach import APP, DEST, INSTALL, OTHER, _attach, _run, world  # noqa: F401

from kiro_crew.apps import hosts_attach as ha
from kiro_crew.cloud import attach_engine as ae
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.testing.wait import async_wait_until, default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")


@pytest.fixture(autouse=True)
def machine(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """The host's machine id, in a file of the test's own."""
    path = tmp_path / "machine-a"
    path.write_text("a" * 32 + "\n", encoding="ascii")
    _floor_monkeypatch.setattr(ae, "MACHINE_ID_FILE", str(path))
    return path


def _folder(world: Any) -> Path:  # noqa: F811
    return world.host.home / "kirocrew-host-pods"


def _owner(world: Any) -> str:  # noqa: F811
    return (_folder(world) / ae.OWNER_FILE).read_text(encoding="utf-8").split(" ")[0]


def _verb(world: Any, job: Any, *, checking: bool = False) -> dict:  # noqa: F811
    """A ``status`` read on *job*'s host as the record is now; a check's when *checking*."""
    fresh = world.state.cloud_launch_store.get(job.id)
    engine = ae.engine_for_job(fresh)
    engine.checking = checking
    transport = engine.pod_transport(instance_id="", tag="", profile=fresh.profile, region="")
    return tr.run_verb(transport, "status", "p1")


def _refused(world: Any, job: Any, *, checking: bool = False) -> str:  # noqa: F811
    with pytest.raises(tr.HostPodError) as caught:
        _verb(world, job, checking=checking)
    return caught.value.code


def _claimed(world: Any, job: Any) -> Any:  # noqa: F811
    """*job* once a check claimed the folder for it."""
    _verb(world, job)
    return _run(ha.update_facts(world.state, job.id, {"claimed": True, "folder_made": True}))


def test_a_second_attachment_cannot_use_a_folder_another_has(world) -> None:  # noqa: F811
    """AO1: another gateway or alias of the account is refused by the host itself, until
    a detach that stopped every pod gives the folder up."""
    first = _claimed(world, _attach(world))
    second = _attach(world, app=OTHER, dest="someone@alias.example.test")
    assert _refused(world, second) == ae.FOLDER_CLAIMED
    seen = _run(ha.preflight(second))
    assert seen["code"] == ae.FOLDER_CLAIMED and seen["missing"] == [ha.FOLDER_CLAIMED_TEXT]
    assert seen["reached"] is False and "claimed" not in ha.preflight_facts(seen)
    assert _owner(world) == first.id
    _updated, info = _run(ha.detach(world.state, first))
    assert info["cleaned"] is False and _folder(world).is_dir()
    assert not (_folder(world) / ae.OWNER_FILE).exists()
    _verb(world, second)
    assert _owner(world) == second.id


def test_a_detach_that_left_pods_keeps_the_folder_its_own(world, monkeypatch) -> None:  # noqa: F811
    """AO1: pods a detach could not stop keep their folder from the next attachment."""
    first = _claimed(world, _attach(world))
    first.app_pods = ["p1"]
    world.state.cloud_launch_store.save(first)
    monkeypatch.setenv("FAKE_SSH_FAIL", "ssh: connect to host box port 22: Connection timed out")
    _updated, info = _run(ha.detach(world.state, first))
    assert info["pods_left"] == ["p1"]
    monkeypatch.delenv("FAKE_SSH_FAIL")
    second = _attach(world, app=OTHER, dest="someone@alias.example.test")
    assert _refused(world, second) == ae.FOLDER_CLAIMED and _owner(world) == first.id


def test_no_verb_acts_in_a_folder_that_is_gone(world) -> None:  # noqa: F811
    """AO2, FI1: a host name that leads to a machine without this attachment's folder."""
    job = _claimed(world, _attach(world))
    shutil.rmtree(_folder(world))
    assert _refused(world, job) == ae.FOLDER_CHANGED
    assert not _folder(world).exists()
    job.app_pods = ["p1"]
    world.state.cloud_launch_store.save(job)
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert info["pods_left"] == ["p1"] and info["cleaned"] is False
    assert not _folder(world).exists()


def test_a_copy_of_the_folder_on_another_machine_is_not_this_one(
    world, monkeypatch, tmp_path  # noqa: F811
) -> None:
    """FI7, AO2: a home restored on a second machine copies the folder, not its machine."""
    job = _claimed(world, _attach(world))
    other_home = tmp_path / "machine-b-home"
    shutil.copytree(_folder(world), other_home / "kirocrew-host-pods")
    other_id = tmp_path / "machine-b"
    other_id.write_text("b" * 32 + "\n", encoding="ascii")
    monkeypatch.setattr(ae, "MACHINE_ID_FILE", str(other_id))
    monkeypatch.setenv("FAKE_SSH_HOME", str(other_home))
    assert _refused(world, job) == ae.FOLDER_CHANGED
    seen = _run(ha.preflight(world.state.cloud_launch_store.get(job.id)))
    assert seen["code"] == ae.FOLDER_CHANGED and seen["missing"] == [ha.FOLDER_CHANGED_TEXT]
    second = _attach(world, app=OTHER, dest="someone@alias.example.test")
    assert _refused(world, second) == ae.FOLDER_CLAIMED
    monkeypatch.setattr(ae, "MACHINE_ID_FILE", str(tmp_path / "machine-a"))
    monkeypatch.setenv("FAKE_SSH_HOME", str(world.host.home))
    assert _verb(world, job)["ok"] is True


def test_a_check_claims_again_only_a_folder_that_keeps_no_pod(world) -> None:  # noqa: F811
    """FI2: a check does not move pod records it did not make to this attachment."""
    job = _claimed(world, _attach(world))
    (_folder(world) / ae.OWNER_FILE).unlink()
    (_folder(world) / "pods" / "p1").mkdir(parents=True)
    assert _refused(world, job, checking=True) == ae.FOLDER_CHANGED
    assert _refused(world, job) == ae.FOLDER_CHANGED
    assert not (_folder(world) / ae.OWNER_FILE).exists()
    # The owner removed the folder by hand: a check makes it this attachment's again.
    shutil.rmtree(_folder(world))
    assert _refused(world, job) == ae.FOLDER_CHANGED
    _verb(world, job, checking=True)
    assert _owner(world) == job.id
    _verb(world, job)


def test_a_check_claiming_while_a_clean_deletes_keeps_its_new_folder(
    world, monkeypatch, tmp_path  # noqa: F811
) -> None:
    """FI5, D2: the clean moves the folder aside in one step before it deletes it, so a
    claim that comes while it deletes is of a new folder, which stays."""
    first = _claimed(world, _attach(world))
    second = _attach(world, app=OTHER, dest="someone@alias.example.test")
    shims = tmp_path / "shims"
    shims.mkdir()
    check = tmp_path / "second-check.sh"
    check.write_text(ae.owner_check(second.id, claim="any") + "true\n", encoding="utf-8")
    real = shutil.which("rm")
    (shims / "rm").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = -rf ]; then {real} -f -- "$3/{ae.OWNER_FILE}"; sh {shlex.quote(str(check))}; fi\n'
        f'exec {real} "$@"\n',
        encoding="utf-8",
    )
    (shims / "rm").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    _updated, info = _run(ha.detach(world.state, first, clean=True))
    assert info["cleaned"] is True
    assert _owner(world) == second.id


@pytest.mark.parametrize("resumed", [False, True])
def test_a_clean_that_hangs_leaves_the_folder_the_next_attachment_claimed(
    world, monkeypatch, tmp_path, resumed  # noqa: F811
) -> None:
    """The gateway gave the clean's answer up and released the folder while the script hung
    in its unit files: it asks whose the folder is again before it takes it. *resumed*: a
    clean that finds no folder at first, and another attachment's after."""
    first = _claimed(world, _attach(world))
    second = _attach(world, app=OTHER, dest="someone@alias.example.test")
    if resumed:
        shutil.rmtree(_folder(world))
        first = _run(ha.update_facts(world.state, first.id, {"clean_started": True}))
    (world.host.home / ".config" / "systemd" / "user").mkdir(parents=True)
    shims = tmp_path / "shims"
    shims.mkdir()
    check = tmp_path / "second-check.sh"
    check.write_text(ae.owner_check(second.id, claim="any") + "true\n", encoding="utf-8")
    real = shutil.which("rm")
    (shims / "rm").write_text(
        "#!/bin/sh\n"
        'case "$*" in *kchp-pod@.service)\n'
        f'  {real} -f -- "$HOME/kirocrew-host-pods/{ae.OWNER_FILE}"; sh {shlex.quote(str(check))};;\n'
        "esac\n"
        f'exec {real} "$@"\n',
        encoding="utf-8",
    )
    (shims / "rm").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    transport = ae.engine_for_job(first).pod_transport(
        instance_id="", tag="", profile=first.profile, region=""
    )
    answer = tr.parse_result(transport.run(hps.CLEAN_SCRIPT, timeout_secs=default_timeout()).stdout)
    assert answer == {"ok": False, "code": "clean_refused"}
    assert _owner(world) == second.id


def test_a_clean_takes_the_folder_an_earlier_one_was_cut_short_over(
    world,  # noqa: F811
) -> None:
    job = _claimed(world, _attach(world))
    left = _folder(world).with_name(_folder(world).name + ".gone-4242")
    left.mkdir()
    (left / "clone").write_text("x", encoding="utf-8")
    _updated, info = _run(ha.detach(world.state, job, clean=True))
    assert info["cleaned"] is True and not left.exists()


def test_a_check_is_refused_once_a_detach_is_asked(world) -> None:  # noqa: F811
    job = _attach(world)
    world.state.cloud_launch_store.keep_removal_request(job.id, 1.0)
    seen, _record = _run(ha.check_and_record(world.state, job))
    assert seen["code"] == "unknown_host" and seen["reached"] is False
    assert not _folder(world).exists()


def test_a_detach_waits_for_a_check_that_runs(world, monkeypatch) -> None:  # noqa: F811
    """FI5, D2: a check that claimed after the clean would leave the folder naming a
    detached attachment; the detach starts its work once the check ended."""
    job = _claimed(world, _attach(world))
    job.app_pods = ["p1"]
    world.state.cloud_launch_store.save(job)
    downs: list[bool] = []
    checking = {"on": False}

    def run_verb(_transport: Any, verb: str, *_a: Any, **_k: Any) -> dict:
        if verb == "down":
            downs.append(checking["on"])
        return {}

    monkeypatch.setattr(tr, "run_verb", run_verb)

    async def scenario() -> None:
        release = asyncio.Event()

        async def slow_check(fresh: Any) -> dict:
            checking["on"] = True
            await release.wait()
            checking["on"] = False
            return {"ok": True, "reached": True}

        waits: list[str] = []
        work_runs = ha.work_runs

        def spy(state: Any, job_id: str) -> bool:
            waits.append(job_id)
            return work_runs(state, job_id)

        monkeypatch.setattr(ha, "preflight", slow_check)
        monkeypatch.setattr(ha, "work_runs", spy)
        check = asyncio.ensure_future(ha.check_and_record(world.state, job))
        await async_wait_until(lambda: checking["on"])
        detach = asyncio.ensure_future(ha.detach(world.state, job))
        await async_wait_until(lambda: waits or downs)
        assert downs == [] and not detach.done()
        release.set()
        assert (await check)[0]["ok"] is True
        assert (await detach)[1]["pods_stopped"] == ["p1"]

    _run(scenario())
    assert downs == [False]


def test_two_accounts_behind_jump_hosts_are_told_apart_by_the_host(world) -> None:  # noqa: F811
    """FI6: one private address behind two jump hosts may be two machines: both attach,
    and each machine's own pods folder says whose it is."""
    facts = {
        "user": "fakeuser",
        "hostname": "10.0.0.5",
        "resolved_port": 22,
        "install": INSTALL,
        "via_proxy": True,
    }
    for app, dest in ((APP, "first-network"), (OTHER, "second-network")):
        _run(ha.create(world.state, app=app, destination=dest, port=0, label="", facts=facts))
    assert len(ha.attached_jobs(world.state.cloud_launch_store.list())) == 2
