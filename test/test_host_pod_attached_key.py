"""The pods' Kiro API key on an attached host, end to end over the attach lane's ssh.

The host is a folder under ``tmp_path`` (``fake_pod_lane.FakeHost``) whose transport runs
core's script with the local ``sh``, with the attach lane's own prefix and job files, so
the real host job, its ``key_wait`` phase, the real helper (on this test's Python, which
has ``cryptography``) and the real seal run. The gateway's pod sign-in is a holder the test
sets.

What is pinned: an ``up`` on a host whose owner acknowledged the key sentence, while pods
sign in with the key, goes through ``key_wait`` and plants the key only in the pods' own
data home inside the host pods folder (0600), where the pod reads it; the key is in no
script, no ssh argument, no file the host job wrote, no audit row, no log and no answer;
the private half is gone; replaying the sealed pack is refused; a plain detach takes the
key off again. A host attached without that acknowledgment gets no key, and the ``up``
names ``host.check`` with ``acknowledged: true``. A pod sign-in change that leaves no key
to send takes it off at once.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fake_pod_lane import FakeHost, FakeLaneEngine, FakeLaneTransport
from host_pod_git_helpers import git as _git

from kiro_crew.apps import host_pods_key as hpk
from kiro_crew.apps import hosts_attach as ha
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import attach_engine as ae
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import pod_key_seam
from kiro_crew.cloud import ssh_pod_transport as st
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX"),
    pytest.mark.xdist_group(name="host_pod_fake_lane"),
]

APP = "host-app"
POD = "fix-login"
DEST = "builder@box.example.test"
PUBLIC_URL = "https://github.com/kirodotdev/KiroCrew.git"
KEY = "ksk_" + synth(40, seed=29)


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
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
    # The module whose boot applies ``--sign-in``: an attached host refuses a commit
    # without it (``host_pod_job_up.SIGN_IN_MODULE``).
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
    (work / "change.txt").write_text("only in the bundle\n", encoding="utf-8")
    _git(work, "add", "change.txt")
    _git(work, "commit", "-q", "-m", "change")
    host = FakeHost(tmp_path / "host", public, PUBLIC_URL)
    transport = FakeLaneTransport(host, prefix=st.SshPodTransport.SCRIPT_PREFIX)
    transport.job_files = hps.ATTACHED_JOB_FILES  # type: ignore[attr-defined]
    transport.close_shared = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(ae, "engine_for_job", lambda _job: FakeLaneEngine(transport))
    monkeypatch.setattr(
        st, "read_config", lambda *_: st.SshConfig("fakeuser", DEST, 22, True, False)
    )
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(hosts, "grant_refusal", lambda _app: "")
    monkeypatch.setattr(ha, "app_is_gone", lambda _app: False)
    monkeypatch.setattr(ha, "current_install", lambda _app: INSTALL)
    sign_in = {"mode": "api_key", "key": KEY}

    def _to_send() -> str:
        return sign_in["key"] if sign_in["mode"] == "api_key" else ""

    monkeypatch.setattr(pod_key_seam, "pod_key_to_send", _to_send)
    monkeypatch.setattr(pod_key_seam, "has_pod_key_to_send", lambda: bool(_to_send()))
    monkeypatch.setattr(
        pod_key_seam, "_pod_sign_in", lambda: SimpleNamespace(saved_mode=lambda: sign_in["mode"])
    )
    monkeypatch.setattr(hpk, "POLL_SECS", 0.2)  # flake-ok: the poll interval, not a deadline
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
        work=work,
        head=_git(work, "rev-parse", "HEAD"),
        rows=sink.rows,
        scripts=transport.scripts,
        transport=transport,
        sign_in=sign_in,
    )
    host.stop_all()


async def _attached(world: Any, *, acknowledged: bool) -> Any:
    job = await ha.create(
        world.state,
        app=APP,
        destination=DEST,
        port=0,
        label="",
        facts={"user": "fakeuser", "hostname": DEST, "resolved_port": 22, "install": INSTALL},
    )
    # The host's pods folder and its id, which a passed check reads and the record claims.
    folder = world.host.home / "kirocrew-host-pods"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "folder-id").write_text(FOLDER_ID, encoding="ascii")
    preflight = {"ok": True, "reached": True, "driver": "installed", "missing": []}
    facts = {
        "acknowledged": True,
        "key_acknowledged": acknowledged,
        "preflight": {**preflight, "folder_id": FOLDER_ID},
    }
    return await ha.update_facts(world.state, job.id, facts)


#: The install that the app of these tests has.
INSTALL = "install-one"
#: The fake host's pods folder id (``hosts_attach.folder_id``).
FOLDER_ID = "f0" * 16


async def _until_up(sdk: Any, jid: str) -> dict:
    seen: dict = {}

    async def done() -> bool:
        seen.update(await sdk.pod(jid, "status", POD))
        return seen["phase"] in ("up", "failed")

    await async_wait_until(done, describe=lambda: seen)
    return seen


def _crew(world: Any) -> Path:
    return world.host.home / "kirocrew-host-pods" / "crew"


def _saved_key(world: Any) -> list[str]:
    env = _crew(world) / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    return [line for line in text.splitlines() if line.startswith("POD_KIRO_API_KEY=")]


def _files_holding_key(world: Any) -> list[str]:
    keep = _crew(world) / ".env"
    found = []
    for path in world.host.root.rglob("*"):
        if path.is_file() and not path.is_symlink() and path != keep:
            try:
                if KEY.encode() in path.read_bytes():
                    found.append(str(path))
            except OSError:
                continue
    return found


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, 3 * FALLBACK_TIMEOUT_SECS))


def test_an_acknowledged_attached_host_gets_the_key_sealed_and_only_where_the_pod_reads_it(
    world, caplog
) -> None:
    caplog.set_level(logging.DEBUG)

    async def scenario() -> tuple[dict, dict, dict]:
        job = await _attached(world, acknowledged=True)
        sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
        up = await sdk.pod(job.id, "up", POD, checkout=str(world.work), commit=world.head)
        status = await _until_up(sdk, job.id)
        await async_wait_until(lambda: not hpk.delivering(world.state, job.id, POD))
        fresh = world.state.cloud_launch_store.get(job.id)
        detached = (await ha.detach(world.state, fresh))[1]
        return up, status, detached

    up, status, detached = _run(scenario())
    assert up["key_delivered"] is False and up["sign_in_code"] == hpk.KEY_PENDING
    assert status["phase"] == "up", status
    assert status["key_delivered"] is True and status["sign_in_code"] == "", status
    pod_root = world.host.home / "kirocrew-host-pods" / "pod-homes"
    assert (pod_root / f"{POD}.sign-in").read_text(encoding="utf-8") == "pod_key"
    # Where it was: the pods' own data home, owner-only; the record said so.
    config = json.loads((_crew(world) / "config.json").read_text(encoding="utf-8"))
    assert oct((_crew(world) / ".env").stat().st_mode & 0o777) == "0o600"
    assert oct((_crew(world) / "config.json").stat().st_mode & 0o777) == "0o600"
    # The plain detach took it off again, and put the mode back.
    assert _saved_key(world) == [] and config["pods"]["sign_in"] == "host"
    assert detached["key_left"] is False
    starts = [s for s in world.scripts if '"$J" start ' in s]
    assert starts and starts[0].rstrip().endswith(" key")
    keyed = [s for s in world.scripts if '"$J" key ' in s]
    assert len(keyed) == 1 and "<<'KCHP_PACK_END'" in keyed[0]
    # Nowhere else: scripts (the lane's whole command), host files, rows, logs, answers.
    assert not any(KEY in s for s in world.scripts)
    assert _files_holding_key(world) == []
    assert KEY not in json.dumps(world.rows) and KEY not in caplog.text
    assert KEY not in json.dumps([up, status, detached])
    assert not list(world.host.root.rglob("key.private"))
    rows = {r["operation"]: r for r in world.rows}
    assert rows["hosts.pod.key"]["outcome"] == "allowed"
    assert rows["hosts.pod.key_remove"]["outcome"] == "allowed"


def test_the_sealed_pack_opens_once_and_a_replay_is_refused(world) -> None:
    async def scenario() -> Any:
        job = await _attached(world, acknowledged=True)
        sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
        await sdk.pod(job.id, "up", POD, checkout=str(world.work), commit=world.head)
        await _until_up(sdk, job.id)
        (keyed,) = [s for s in world.scripts if '"$J" key ' in s]
        again = await asyncio.to_thread(world.transport.run, keyed, timeout_secs=default_timeout())
        await ha.detach(world.state, world.state.cloud_launch_store.get(job.id))
        return again

    again = _run(scenario())
    from kiro_crew.cloud import host_pod_transport as tr

    answer = tr.parse_result(again.stdout)
    assert answer is not None and answer["ok"] is False
    assert answer["code"] == "key_not_waiting"


def test_a_host_attached_without_the_key_sentence_gets_no_key_and_is_told_how(world) -> None:
    async def scenario() -> tuple[dict, dict]:
        job = await _attached(world, acknowledged=False)
        sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
        up = await sdk.pod(job.id, "up", POD, checkout=str(world.work), commit=world.head)
        status = await _until_up(sdk, job.id)
        await ha.detach(world.state, world.state.cloud_launch_store.get(job.id))
        return up, status

    up, status = _run(scenario())
    assert up["key_delivered"] is False and up["sign_in_code"] == hpk.KEY_NOT_ACKNOWLEDGED
    assert "host.check" in up["sign_in_note"] and "acknowledged: true" in up["sign_in_note"]
    assert status["phase"] == "up" and status["key_delivered"] is False, status
    pod_root = world.host.home / "kirocrew-host-pods" / "pod-homes"
    assert (pod_root / f"{POD}.sign-in").read_text(encoding="utf-8") == "none"
    assert _saved_key(world) == []
    starts = [s for s in world.scripts if '"$J" start ' in s]
    assert starts and starts[0].rstrip().endswith(" -")
    assert not [s for s in world.scripts if '"$J" key ' in s]


def test_a_sign_in_change_that_leaves_no_key_takes_it_off_the_host_at_once(world) -> None:
    async def scenario() -> tuple[dict, Any]:
        job = await _attached(world, acknowledged=True)
        sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
        await sdk.pod(job.id, "up", POD, checkout=str(world.work), commit=world.head)
        await _until_up(sdk, job.id)
        assert _saved_key(world) == [f"POD_KIRO_API_KEY={KEY}"]
        world.sign_in["mode"] = "host"
        outcome = await hpk.after_sign_in_change(world.state)
        fresh = world.state.cloud_launch_store.get(job.id)
        await sdk.pod(job.id, "down", POD)
        return outcome, fresh

    outcome, fresh = _run(scenario())
    assert outcome == {"removed": [fresh.id], "pending": []}
    assert _saved_key(world) == []
    view = hosts.host_view(fresh)["attach"]
    assert view["key_delivered"] is False and view["key_remove_pending"] is False
    assert view["key_acknowledged"] is True


def test_a_second_send_for_the_same_wait_is_refused_and_the_first_wins(world, monkeypatch) -> None:
    """Two deliveries that raced send two packs for one wait: the host opens the first,
    refuses the second ``key_not_waiting`` with nothing changed, and every answer still
    says the key arrived."""
    real_send = hpk._send
    sends: list[dict] = []

    async def twice(state: Any, job_id: str, name: str, transport: Any, answer: dict) -> None:
        sends.append(dict(answer))
        await asyncio.gather(
            real_send(state, job_id, name, transport, answer),
            real_send(state, job_id, name, transport, answer),
        )

    monkeypatch.setattr(hpk, "_send", twice)

    async def scenario() -> tuple[dict, Any]:
        job = await _attached(world, acknowledged=True)
        sdk = hosts.AppHostsSDK(APP, http_app={"state": world.state})
        await sdk.pod(job.id, "up", POD, checkout=str(world.work), commit=world.head)
        status = await _until_up(sdk, job.id)
        await async_wait_until(lambda: not hpk.delivering(world.state, job.id, POD))
        fresh = world.state.cloud_launch_store.get(job.id)
        await ha.detach(world.state, fresh)
        return status, fresh

    status, fresh = _run(scenario())
    assert len(sends) == 1 and hpk.awaits_pack(sends[0])
    assert len([s for s in world.scripts if '"$J" key ' in s]) == 2
    assert status["phase"] == "up" and status["key_delivered"] is True, status
    assert fresh.attach["key_delivered"] is True
    pod_root = world.host.home / "kirocrew-host-pods" / "pod-homes"
    assert (pod_root / f"{POD}.sign-in").read_text(encoding="utf-8") == "pod_key"
    rows = [(r["outcome"], r["error"]) for r in world.rows if r["operation"] == "hosts.pod.key"]
    assert sorted(rows) == [("allowed", ""), ("denied", "key_not_waiting")]


def test_a_status_that_says_the_key_arrived_is_no_wait(world) -> None:
    del world
    assert hpk.awaits_pack({"phase": "key_wait", "key_state": ""})
    assert not hpk.awaits_pack({"phase": "key_wait", "key_state": "delivered"})
    assert not hpk.awaits_pack({"phase": "key_wait", "key_state": "not_delivered"})
    assert not hpk.awaits_pack({"phase": "provisioning", "key_state": ""})


@pytest.mark.parametrize(("mode", "uses"), [("api_key", True), ("host", False), ("none", False)])
def test_pods_use_key_reads_the_saved_pod_sign_in_mode(monkeypatch, mode, uses) -> None:
    """The seam's own record type, so a renamed field fails here and not silently."""
    fields = dict.fromkeys(pod_key_seam.PodSignIn._fields)
    seam = pod_key_seam.PodSignIn(**{**fields, "saved_mode": lambda: mode})
    monkeypatch.setattr(pod_key_seam, "_pod_sign_in", lambda: seam)
    assert hpk.pods_use_key() is uses
