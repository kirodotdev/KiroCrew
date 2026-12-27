"""``ctx.hosts.pod*`` end to end on a second lane: a host in a temp folder (``fake_pod_lane``).

What is pinned: core runs pods on any lane whose descriptor declares a ``pod_transport``,
not on one lane by name. With nothing but the lane's ``run`` and ``forward``, an app's pod
goes up
from a commit public ``main`` lacks (the bundle over the lane's forward), reads its status
and its API, opens for the machine owner with the token over a forward only, closes and goes
down; the host job runs detached because the host has no systemd for it; and no script the
lane was handed holds the pod token, the one-time secret or a byte of the bundle. A lane
that declares ``run`` only runs a pod of a commit the host can fetch, reads it and stops it,
and refuses a bundle (``pod_send_unsupported``) and opening (``pod_open_unsupported``) with
nothing started; ``providers()`` and each host say which.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_pod_lane import FAKE_POD_TOKEN, FakeHost, FakeLaneEngine, FakeLaneTransport
from host_pod_git_helpers import git as _git
from host_pod_port_helpers import direct_browser_forward

from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.apps import pods_sdk
from kiro_crew.cloud import host_pod_job_env as job_env
from kiro_crew.cloud import launch_job as lj
from kiro_crew.platform import provisioner_listing
from kiro_crew.platform.defaults import BUILTIN_REMOTE_PROVISIONER
from kiro_crew.platform.interfaces import RemoteProvisioner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

APP = "host-app"
POD = "fix-login"
PUBLIC_URL = "https://github.com/kirodotdev/KiroCrew.git"
MARKER = "only-in-the-bundle-91ad"
#: The second lane's id: nothing in core names it.
LANE = "fake_lane"
#: An upstream that is not the public repository; the host's own git config maps it.
FORK_URL = "https://git.example.test/team/fork.git"

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX"),
    pytest.mark.xdist_group(name="host_pod_fake_lane"),
]


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The public repository, a checkout with one commit it lacks, and the fake host."""
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(
        sandbox, "sandboxed_spawn_argv", lambda argv, mode, env=None: (argv, dict(env or {}), None)
    )
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew-home"))
    (tmp_path / "crew-home").mkdir()
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "README.md").write_text("public\n", encoding="utf-8")
    # The module whose boot applies ``--sign-in``, which an attached host requires.
    (seed / "src" / "kiro_crew" / "pod").mkdir(parents=True)
    (seed / "src" / "kiro_crew" / "pod" / "sign_in.py").write_text("", encoding="utf-8")
    _git(seed, "add", "README.md", "src")
    _git(seed, "commit", "-q", "-m", "public")
    public = tmp_path / "public.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(public))
    _git(public, "config", "uploadpack.allowFilter", "true")
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", str(public), str(work))
    _git(work, "remote", "set-url", "origin", PUBLIC_URL)
    (work / "change.txt").write_text(MARKER + "\n", encoding="utf-8")
    _git(work, "add", "change.txt")
    _git(work, "commit", "-q", "-m", "change")
    host = FakeHost(tmp_path / "host", public, PUBLIC_URL, FORK_URL)
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(hosts, "grant_refusal", lambda _app: "")

    async def _owner(_request: Any, _operation: str) -> str:
        return ""

    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _owner)
    # The owner's browser is on the gateway machine, where the open link leads.
    monkeypatch.setattr("kiro_crew.apps.host_pods_sdk.browser_here", lambda _r: True)
    lanes = {"parts": ("run", "forward")}

    def _offered() -> list:
        lane = RemoteProvisioner(
            id=LANE, kind=LANE, label="A fake lane", pod_transport=lanes["parts"]
        )
        return [BUILTIN_REMOTE_PROVISIONER, lane]

    monkeypatch.setattr(provisioner_listing, "offered_provisioners", _offered)
    yield SimpleNamespace(
        work=work,
        head=_git(work, "rev-parse", "HEAD"),
        main=_git(work, "rev-parse", "origin/main"),
        host=host,
        rows=sink.rows,
        lanes=lanes,
    )
    host.stop_all()


def _state(tmp_path: Path, engine: Any) -> SimpleNamespace:
    store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    job = store.create(profile="p", region="r", size_key="light", launched_by=APP)
    job.status, job.tag, job.instance_id = lj.DONE, "kc-fakehost", "host-1"
    job.provider_id = LANE
    store.save(job)
    return SimpleNamespace(
        owner_id="owner-1",
        cloud_launch_sync=True,
        cloud_launch_store=store,
        cloud_launch_engine=engine,
        job_id=job.id,
    )


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _phase(sdk: Any, jid: str) -> str:
    return str(_run(sdk.pod(jid, "status", POD))["phase"])


def test_a_pod_goes_up_reads_opens_and_goes_down_on_a_second_lane(
    world, tmp_path, monkeypatch
) -> None:
    from kiro_crew.cloud import host_pod_transport as tr
    from kiro_crew.dashboard.urls import pod_link_origin

    # Both ends are on this one machine, where the pod already holds its own port, so
    # the browser forward takes a free one here (``test_app_host_pods_sdk`` pins the port).
    monkeypatch.setattr(tr, "open_browser_forward", direct_browser_forward)
    transport = FakeLaneTransport(world.host)
    engine = FakeLaneEngine(transport)
    state = _state(tmp_path, engine)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id

    view = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert view["mode"] == "bundle" and view["sent_bytes"] > 0
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    status = _run(sdk.pod(jid, "status", POD))
    assert status["phase"] == "up", status
    assert status["status"] == "up" and status["health"] == 200 and status["commit"] == world.head
    proc_files = list((world.host.home / "kirocrew-host-pods" / "pods" / POD).glob("*.proc.json"))
    assert proc_files, "the host ran the job detached"
    tree = world.host.home / "kirocrew-host-pods" / "wt" / POD
    assert (tree / "change.txt").read_text(encoding="utf-8") == MARKER + "\n"

    answer = _run(sdk.pod_api(jid, POD, "GET", "/api/sessions"))
    assert answer["status"] == 200 and json.loads(answer["body"])["pod"] == POD

    opened = _run(sdk.pod_open(jid, POD, request={"owner": True}))
    # The link names the pod's own port, which the browser forward is on outside this test.
    origin = pod_link_origin(status["port"], jid)
    assert opened["url"] == f"{origin}/?token={FAKE_POD_TOKEN}"
    # The link's name resolves to loopback in a browser; here it is read on 127.0.0.1.
    local = opened["url"].replace(origin, f"http://127.0.0.1:{opened['local_port']}")
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected - the 127.0.0.1 forward pod_open opened
    with urllib.request.urlopen(local, timeout=default_timeout()) as page:
        assert page.status == 200
    assert _run(sdk.pod_close(jid, POD)) == {"closed": True}

    down = _run(sdk.pod(jid, "down", POD))
    assert down["outcome"] == "reclaimed"
    assert state.cloud_launch_store.get(jid).app_pods == []

    text = "\n".join(transport.scripts)
    assert FAKE_POD_TOKEN not in text and MARKER not in text
    assert all(not relay.alive() for relay in transport.relays)
    assert engine.asked[0] == {
        "instance_id": "host-1",
        "tag": "kc-fakehost",
        "profile": "p",
        "region": "r",
    }
    assert [r["outcome"] for r in world.rows].count("failure") == 0


def test_providers_and_the_host_say_what_each_lane_offers(world, tmp_path) -> None:
    state = _state(tmp_path, FakeLaneEngine(FakeLaneTransport(world.host)))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    rows = {r["id"]: r["pods"] for r in _run(sdk.providers())}
    assert rows == {
        "aws_ec2": {"send": True, "open": True},
        LANE: {"send": True, "open": True},
        "ssh_attach": {"send": True, "open": True},
    }
    assert _run(sdk.status(state.job_id))["pods_offered"] == {"send": True, "open": True}
    world.lanes["parts"] = ("run",)
    assert {r["id"]: r["pods"] for r in _run(sdk.providers())}[LANE] == {
        "send": False,
        "open": False,
    }
    world.lanes["parts"] = ()
    assert {r["id"]: r["pods"] for r in _run(sdk.providers())}[LANE] is False
    assert _run(sdk.status(state.job_id))["pods_offered"] is False
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(sdk.pod(state.job_id, "status", POD))
    assert caught.value.code == "pods_unsupported"


def test_a_run_only_lane_runs_a_fetchable_commit_and_refuses_send_and_open(world, tmp_path) -> None:
    world.lanes["parts"] = ("run",)
    transport = FakeLaneTransport(world.host, forwards=False)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id

    with pytest.raises(hosts.AppHostRefused) as refused:
        _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert refused.value.code == "pod_send_unsupported"
    # The up only asked whether the host keeps the commit (a start of size 0): nothing ran.
    assert [shlex.split(s.strip().splitlines()[-1])[3] for s in transport.scripts] == ["start"]
    assert not (world.host.home / "kirocrew-host-pods" / "wt" / POD).exists()
    assert state.cloud_launch_store.get(jid).app_pods == []

    _git(world.work, "checkout", "-q", world.main)
    view = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.main))
    assert view["mode"] == "github" and view["sent_bytes"] == 0
    # The host's own record, read here directly: with no forward the lane answers no read
    # whose text is the pod's (status, logs, pod_api), since its script output would hold it.
    marker = world.host.home / "kirocrew-host-pods" / "pods" / POD / "state.json"
    wait_until(
        lambda: marker.exists() and json.loads(marker.read_text("utf-8")).get("phase") == "up",
        timeout=default_timeout(),
    )
    before = len(transport.scripts)
    for read in (sdk.pod(jid, "status", POD), sdk.pod_api(jid, POD, "GET", "/api/health")):
        with pytest.raises(hosts.AppHostRefused) as unread:
            _run(read)
        assert unread.value.code == "pod_send_unsupported"
    assert len(transport.scripts) == before

    with pytest.raises(hosts.AppHostRefused) as closed:
        _run(sdk.pod_open(jid, POD, request={"owner": True}))
    assert closed.value.code == "pod_open_unsupported" and len(transport.scripts) == before

    assert _run(sdk.pod(jid, "down", POD))["outcome"] == "reclaimed"
    assert transport.relays == []


def test_a_run_only_lane_runs_a_commit_the_host_keeps_from_an_earlier_send(world, tmp_path) -> None:
    sender = _state(tmp_path, FakeLaneEngine(FakeLaneTransport(world.host)))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": sender})
    assert (
        _run(sdk.pod(sender.job_id, "up", POD, checkout=str(world.work), commit=world.head))["mode"]
        == "bundle"
    )
    wait_until(lambda: _phase(sdk, sender.job_id) in ("up", "failed"), timeout=default_timeout())
    # A second record of the same host, on a lane with no forward, that names no send.
    world.lanes["parts"] = ("run",)
    state = _state(tmp_path, FakeLaneEngine(FakeLaneTransport(world.host, forwards=False)))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    view = _run(sdk.pod(state.job_id, "up", "pod-two", checkout=str(world.work), commit=world.head))
    assert view["mode"] == "present" and view["sent_bytes"] == 0
    marker = world.host.home / "kirocrew-host-pods" / "pods" / "pod-two" / "state.json"
    wait_until(
        lambda: marker.exists() and json.loads(marker.read_text("utf-8")).get("phase") == "up",
        timeout=default_timeout(),
    )
    assert _run(sdk.pod(state.job_id, "down", "pod-two"))["outcome"] == "reclaimed"
    world.lanes["parts"] = ("run", "forward")
    assert (
        _run(hosts.AppHostsSDK(APP, http_app={"state": sender}).pod(sender.job_id, "down", POD))[
            "outcome"
        ]
        == "reclaimed"
    )


def test_a_commit_the_upstream_lost_since_the_checkout_fetched_is_sent(world, tmp_path) -> None:
    state = _state(tmp_path, FakeLaneEngine(FakeLaneTransport(world.host)))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id
    _git(world.work, "checkout", "-q", world.main)
    assert (
        _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.main))["mode"]
        == "github"
    )
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    # The checkout's copy of main says the upstream has the commit: main was force-pushed back.
    _git(world.work, "checkout", "-q", world.head)
    _git(world.work, "update-ref", "refs/remotes/origin/main", world.head)
    view = _run(sdk.pod(jid, "up", "pod-two", checkout=str(world.work), commit=world.head))
    assert view["mode"] == "bundle" and view["sent_bytes"] > 0

    def _two() -> str:
        return str(_run(sdk.pod(jid, "status", "pod-two"))["phase"])

    wait_until(lambda: _two() in ("up", "failed"), timeout=default_timeout())
    assert _two() == "up"
    tree = world.host.home / "kirocrew-host-pods" / "wt" / "pod-two"
    assert (tree / "change.txt").read_text(encoding="utf-8") == MARKER + "\n"
    for name in (POD, "pod-two"):
        assert _run(sdk.pod(jid, "down", name))["outcome"] == "reclaimed"


def test_the_host_fetches_from_the_checkouts_own_upstream(world, tmp_path) -> None:
    _git(world.work, "remote", "set-url", "origin", FORK_URL)
    transport = FakeLaneTransport(world.host)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id

    view = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert view["upstream"] == "git.example.test/team/fork.git" and view["branch"] == "main"
    # Another upstream's URL crosses the forward; the script names it by its SHA-256.
    assert FORK_URL not in transport.scripts[-1] and PUBLIC_URL not in transport.scripts[-1]
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    assert _phase(sdk, jid) == "up"
    # The fork's own clone on the host (``host_pod_job_env.clone_dir``).
    clone = Path(job_env.clone_dir(str(world.host.home / "kirocrew-host-pods"), FORK_URL))
    assert _git(clone, "config", "--get", "remote.origin.url") == FORK_URL
    assert _run(sdk.pod(jid, "down", POD))["outcome"] == "reclaimed"


def test_two_ups_started_together_on_one_host_each_run_their_commit(world, tmp_path) -> None:
    other = tmp_path / "work-other"
    _git(world.work, "worktree", "add", "-q", "-b", "other", str(other), "origin/main")
    (other / "other.txt").write_text("other\n", encoding="utf-8")
    _git(other, "add", "other.txt")
    _git(other, "commit", "-q", "-m", "other")
    second = _git(other, "rev-parse", "HEAD")
    state = _state(tmp_path, FakeLaneEngine(FakeLaneTransport(world.host)))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id

    async def both() -> list:
        return await asyncio.gather(
            sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head),
            sdk.pod(jid, "up", "second-pod", checkout=str(other), commit=second),
        )

    views = _run(both())
    assert [v["mode"] for v in views] == ["bundle", "bundle"]

    def _both_done() -> bool:
        phases = [_run(sdk.pod(jid, "status", n))["phase"] for n in (POD, "second-pod")]
        return all(p in ("up", "failed") for p in phases)

    wait_until(_both_done, timeout=default_timeout())
    for name, commit in ((POD, world.head), ("second-pod", second)):
        seen = _run(sdk.pod(jid, "status", name))
        assert seen["phase"] == "up" and seen["commit"] == commit, seen
    trees = world.host.home / "kirocrew-host-pods" / "wt"
    assert (trees / POD / "change.txt").read_text(encoding="utf-8") == MARKER + "\n"
    assert (trees / "second-pod" / "other.txt").read_text(encoding="utf-8") == "other\n"
    for name in (POD, "second-pod"):
        assert _run(sdk.pod(jid, "down", name))["outcome"] == "reclaimed"


def test_an_up_of_the_running_commit_leaves_the_pod_running(world, tmp_path) -> None:
    state = _state(tmp_path, FakeLaneEngine(FakeLaneTransport(world.host)))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id
    _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    before = _run(sdk.pod(jid, "status", POD))
    assert before["phase"] == "up" and before["health"] == 200
    again = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert again["outcome"] == "already_running" and again["sent_bytes"] == 0
    # Core's answer carries the running pod's own reading, never None.
    assert again["status"] == "up" and again["health"] == 200
    assert again["port"] == before["port"] and isinstance(again["port"], int) and again["port"] > 0
    after = _run(sdk.pod(jid, "status", POD))
    assert after["phase"] == "up" and after["port"] == before["port"] and after["health"] == 200
    assert _run(sdk.pod(jid, "down", POD))["outcome"] == "reclaimed"


def _outside(home: Path) -> dict[str, bytes]:
    """Every file and folder under *home* outside the host pods folder, with its bytes."""
    seen: dict[str, bytes] = {}
    for path in sorted(home.rglob("*")):
        rel = path.relative_to(home).as_posix()
        if rel == "kirocrew-host-pods" or rel.startswith("kirocrew-host-pods/"):
            continue
        seen[rel] = path.read_bytes() if path.is_file() and not path.is_symlink() else b"<dir>"
    return seen


def test_an_attached_host_keeps_everything_in_the_folder_and_clean_leaves_it_as_it_was(
    world, tmp_path
) -> None:
    """A pod's home, caches, XDG folders and pods folder all go under the host pods folder,
    so after an up, a down and the cleaning detach's script the home is byte-equal."""
    from kiro_crew.cloud import host_pod_scripts as hps
    from kiro_crew.cloud.ssh_pod_transport import SshPodTransport

    home = world.host.home
    before = _outside(home)
    transport = FakeLaneTransport(world.host, prefix=SshPodTransport.SCRIPT_PREFIX)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id
    _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    assert _phase(sdk, jid) == "up"
    folder = home / "kirocrew-host-pods"
    assert (folder / "cache" / "npm" / f"{POD}.written").is_file()
    assert (folder / "cache" / "pip" / f"{POD}.written").is_file()
    assert (folder / "home" / ".kirocrew-last-pod").is_file()
    assert _outside(home) == before
    assert _run(sdk.pod(jid, "down", POD))["outcome"] == "reclaimed"
    cleaned = transport.run(hps.CLEAN_SCRIPT, timeout_secs=default_timeout())
    assert '"ok": true' in cleaned.stdout
    assert not folder.exists() and _outside(home) == before


def test_a_launched_host_is_not_confined(world, tmp_path) -> None:
    """The control for the test above: without the attach lane's prefix the same stub writes
    into the home, so the test above sees the confinement, not a stub that writes nothing."""
    transport = FakeLaneTransport(world.host)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id
    _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    assert (world.host.home / ".npm" / f"{POD}.written").is_file()
    assert _run(sdk.pod(jid, "down", POD))["outcome"] == "reclaimed"


def test_the_clean_script_removes_the_pod_units_and_nothing_else(tmp_path) -> None:
    from kiro_crew.cloud import host_pod_scripts as hps

    home = tmp_path / "home"
    units = home / ".config" / "systemd" / "user"
    (units / "kchp-pod@fix.service.d").mkdir(parents=True)
    (units / "kchp-pod@fix.service.d" / "50-kirocrew-pod.conf").write_text("x", encoding="utf-8")
    (units / "kchp-pod@.service").write_text("x", encoding="utf-8")
    (units / "kirocrew-pod@.service").write_text("the owner's own", encoding="utf-8")
    (home / "kirocrew-host-pods").mkdir()
    done = subprocess.run(
        ["sh", "-c", hps.CLEAN_SCRIPT],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert '"ok": true' in done.stdout
    assert sorted(p.name for p in units.iterdir()) == ["kirocrew-pod@.service"]


def test_the_clean_keeps_a_pod_an_earlier_detach_could_not_stop(tmp_path) -> None:
    """A detach while the host was unreachable left a pod running and forgot its name; a
    reattach and a clean detach must not delete that pod's checkout and state."""
    from kiro_crew.cloud import host_pod_scripts as hps

    home = tmp_path / "home"
    units = home / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "kchp-pod@.service").write_text("x", encoding="utf-8")
    state = home / "kirocrew-host-pods" / "pods" / "left" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"phase": "up"}', encoding="utf-8")
    (home / "kirocrew-host-pods" / "wt" / "left").mkdir(parents=True)
    done = subprocess.run(
        ["sh", "-c", hps.CLEAN_SCRIPT],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert '"code": "pods_left"' in done.stdout and done.returncode == 1
    assert state.is_file() and (home / "kirocrew-host-pods" / "wt" / "left").is_dir()
    assert (units / "kchp-pod@.service").is_file()


def test_the_clean_refuses_a_file_where_the_pods_folder_was(tmp_path) -> None:
    """Something other than a folder at the pods folder's path is not this product's: the
    clean deletes neither it nor the pod units."""
    from kiro_crew.cloud import host_pod_scripts as hps

    home = tmp_path / "home"
    units = home / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "kchp-pod@.service").write_text("x", encoding="utf-8")
    (home / "kirocrew-host-pods").write_text("the owner's own", encoding="utf-8")
    done = subprocess.run(
        ["sh", "-c", hps.CLEAN_SCRIPT],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert '"code": "clean_refused"' in done.stdout and done.returncode == 1
    assert (home / "kirocrew-host-pods").read_text(encoding="utf-8") == "the owner's own"
    assert (units / "kchp-pod@.service").is_file()


def test_the_clean_keeps_the_owners_own_override_beside_the_pods_drop_in(tmp_path) -> None:
    from kiro_crew.cloud import host_pod_scripts as hps

    home = tmp_path / "home"
    dropins = home / ".config" / "systemd" / "user" / "kchp-pod@fix.service.d"
    dropins.mkdir(parents=True)
    (dropins / "50-kirocrew-pod.conf").write_text("x", encoding="utf-8")
    (dropins / "override.conf").write_text("the owner's own", encoding="utf-8")
    done = subprocess.run(
        ["sh", "-c", hps.CLEAN_SCRIPT],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert '"ok": true' in done.stdout
    assert sorted(p.name for p in dropins.iterdir()) == ["override.conf"]


@pytest.mark.skipif(
    getattr(os, "geteuid", lambda: -1)() == 0, reason="root removes files from a read-only folder"
)
def test_a_unit_file_the_clean_cannot_remove_fails_it_and_keeps_the_folder(tmp_path) -> None:
    from kiro_crew.cloud import host_pod_scripts as hps

    home = tmp_path / "home"
    units = home / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "kchp-pod@.service").write_text("x", encoding="utf-8")
    (home / "kirocrew-host-pods").mkdir()
    units.chmod(0o555)
    try:
        done = subprocess.run(
            ["sh", "-c", hps.CLEAN_SCRIPT],
            env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        units.chmod(0o755)
    assert '"code": "clean_failed"' in done.stdout and '"ok": true' not in done.stdout
    assert (units / "kchp-pod@.service").exists() and (home / "kirocrew-host-pods").is_dir()


def test_an_attached_hosts_pod_never_takes_the_machines_own_sign_in(
    world, tmp_path, monkeypatch
) -> None:
    """The machine's user has a Kiro API key of its own in the environment the job sees. The
    pod on an attached host starts signed out instead, and the up answer says no key was
    carried, so the app never reads a sign-in that fell back to the machine's own."""
    from kiro_crew.apps import host_pods_sdk as hps_sdk
    from kiro_crew.cloud import attach_engine as ae
    from kiro_crew.cloud.ssh_pod_transport import SshPodTransport
    from kiro_crew.testing.synthetic_credentials import synth

    world.host.extra_env["KIRO_API_KEY"] = "ksk_" + synth(40, seed=13)
    transport = FakeLaneTransport(world.host, prefix=SshPodTransport.SCRIPT_PREFIX)
    engine = FakeLaneEngine(transport)
    monkeypatch.setattr(ae, "engine_for_job", lambda _job: engine)
    state = _state(tmp_path, engine)
    job = state.cloud_launch_store.get(state.job_id)
    job.provider_id, job.instance_id = ae.ATTACH_PROVISIONER_ID, ""
    job.profile = "box.example.test"
    # The host's pods folder and the id this attachment claimed for it: a down names it.
    folder = world.host.home / "kirocrew-host-pods"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "folder-id").write_text("f0" * 16, encoding="ascii")
    job.attach = {
        "preflight": {"ok": True, "driver": "installed", "missing": [], "folder_id": "f0" * 16},
        "folder_claimed": "f0" * 16,
        "user": "u",
        "hostname": "box.example.test",
        "resolved_port": 22,
    }
    state.cloud_launch_store.save(job)
    # The owner's ssh configuration still names the attached account.
    seen = SimpleNamespace(user="u", hostname="box.example.test", port=22)
    monkeypatch.setattr("kiro_crew.cloud.ssh_pod_transport.read_config", lambda *_a: seen)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id

    view = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert view["key_delivered"] is False and view["sign_in_code"] == hps_sdk.KEY_NOT_CARRIED
    assert "never uses this machine's own" in view["sign_in_note"]
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    assert _phase(sdk, jid) == "up"
    pod_root = world.host.home / "kirocrew-host-pods" / "pod-homes"
    assert (pod_root / f"{POD}.sign-in").read_text(encoding="utf-8") == "none"
    # An up that finds the pod running leaves it and its sign-in: no sign-out is claimed.
    again = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert again["outcome"] == "already_running" and again["key_delivered"] is False
    assert again["sign_in_note"] == hps_sdk.KEY_NOT_CARRIED_RUNNING_NOTE
    assert _run(sdk.pod(jid, "down", POD))["outcome"] == "reclaimed"

    # The control: the same host reached as a launched host's lane passes the key on.
    launched = FakeLaneTransport(world.host)
    state2 = _state(tmp_path / "second", FakeLaneEngine(launched))
    sdk2 = hosts.AppHostsSDK(APP, http_app={"state": state2})
    view2 = _run(sdk2.pod(state2.job_id, "up", POD, checkout=str(world.work), commit=world.head))
    assert "key_delivered" not in view2
    wait_until(lambda: _phase(sdk2, state2.job_id) in ("up", "failed"), timeout=default_timeout())
    assert (world.host.home / ".kirocrew-pods" / f"{POD}.sign-in").read_text() == "key"
    assert _run(sdk2.pod(state2.job_id, "down", POD))["outcome"] == "reclaimed"
