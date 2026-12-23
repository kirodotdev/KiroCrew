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
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_pod_lane import FAKE_POD_TOKEN, FakeHost, FakeLaneEngine, FakeLaneTransport
from host_pod_git_helpers import git as _git

from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.apps import pods_sdk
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
    _git(seed, "add", "README.md")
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
    monkeypatch.setattr(
        tr, "open_browser_forward", lambda lane, port, _host: tr.open_forward(lane, port)
    )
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
    assert rows == {"aws_ec2": {"send": True, "open": True}, LANE: {"send": True, "open": True}}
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
    assert transport.scripts == [] and state.cloud_launch_store.get(jid).app_pods == []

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


def test_the_host_fetches_from_the_checkouts_own_upstream(world, tmp_path) -> None:
    _git(world.work, "remote", "set-url", "origin", FORK_URL)
    transport = FakeLaneTransport(world.host)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    jid = state.job_id

    view = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert view["upstream"] == "git.example.test/team/fork.git" and view["branch"] == "main"
    assert FORK_URL in transport.scripts[-1] and PUBLIC_URL not in transport.scripts[-1]
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    assert _phase(sdk, jid) == "up"
    clone = world.host.home / "kirocrew-host-pods" / "repo"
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
