"""``ctx.hosts.pod*`` through a lane's ``PodTransport``: what core owns on every lane.

What is pinned: core bounds every call into the lane with its own time (a ``run`` that
never returns fails ``transport_timed_out``, and a forward that comes back late is closed);
whatever a lane raises fails the call as ``host_failed`` with the type name on the audit
row; a lane whose engine hands out no transport is refused ``pods_unsupported``; and an
answer is read only up to the output core keeps.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.cloud import launch_job as lj
from kiro_crew.platform.interfaces import RemoteProvisioner
from kiro_crew.platform.interfaces_pods import PodRunResult, PodTransportError, pod_parts
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

# A Windows gateway runs no lane that needs a POSIX host (``hosts_sdk.runs_here``), so it
# offers no pods on one.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="pod lanes need a POSIX gateway")

APP = "host-app"
POD = "fix-login"
#: Seconds core is given for a lane call that is meant to run out.
SHORT = 0.2  # flake-ok: the timeout under test is the one that must fire


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


class _Lane:
    """A transport whose ``run`` answers, hangs or raises, as a test sets it."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.mode = "answer"
        self.scripts: list[str] = []
        self.answer: dict[str, Any] = {"ok": True, "phase": "up", "pod": {"status": "up"}}

    def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
        self.scripts.append(script)
        if self.mode == "hang":
            self.release.wait(FALLBACK_TIMEOUT_SECS)
        if self.mode == "raise":
            raise LookupError("the lane's own failure")
        return PodRunResult(0, hps.RESULT_MARK + json.dumps(self.answer) + "\n")

    def forward(self, remote_port: int, *, local_port: int, ready_secs: float) -> Any:
        raise PodTransportError("no forwards on this lane")


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(hosts, "grant_refusal", lambda _app: "")
    return sink.rows


@pytest.fixture()
def lane(monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = _Lane()
    # A read's answer crosses a forward (``host_pods_sdk._answer``): it is the lane's own
    # answer here, taken once the ``answer`` script ran.
    monkeypatch.setattr(tr, "fetch_answer", lambda *_a: fake.answer)
    yield fake
    fake.release.set()


def _state(tmp_path: Path, engine: Any) -> SimpleNamespace:
    store = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    job = store.create(profile="dev", region="us-west-2", size_key="light", launched_by=APP)
    job.status, job.tag, job.instance_id, job.app_pods = lj.DONE, "kc-apphost", "i-0abc", [POD]
    store.save(job)
    return SimpleNamespace(
        owner_id="owner-1",
        cloud_launch_sync=True,
        cloud_launch_store=store,
        cloud_launch_engine=engine,
        job_id=job.id,
    )


def _engine(transport: Any) -> SimpleNamespace:
    made: list[dict[str, Any]] = []

    def pod_transport(**kwargs: Any) -> Any:
        made.append(kwargs)
        return transport

    return SimpleNamespace(pod_transport=pod_transport, made=made)


def _status(state: Any) -> Any:
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    return asyncio.run(
        asyncio.wait_for(sdk.pod(state.job_id, "status", POD), FALLBACK_TIMEOUT_SECS)
    )


def _failure(state: Any) -> hosts.AppHostFailed:
    with pytest.raises(hosts.AppHostFailed) as caught:
        _status(state)
    return caught.value


# ── the lane is asked for its host's transport ──


def test_the_engine_is_asked_for_the_hosts_transport(tmp_path, rows, lane) -> None:
    engine = _engine(lane)
    state = _state(tmp_path, engine)
    assert _status(state)["phase"] == "up"
    assert engine.made == [
        {"instance_id": "i-0abc", "tag": "kc-apphost", "profile": "dev", "region": "us-west-2"}
    ]
    assert lane.scripts and rows[-1]["outcome"] == "allowed"


@pytest.mark.parametrize("changed_pod", [POD, "other"])
def test_only_an_up_of_the_same_pod_invalidates_an_inflight_status(
    tmp_path, rows, lane, monkeypatch, changed_pod
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.apps import host_pods_sdk as pods

    state = _state(tmp_path, _engine(lane))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    lane.status_cache_secs = lambda answer: 60
    new_commit = "b" * 40
    old_commit = "a" * 40
    reads = 0

    async def read(*args, **kwargs):
        nonlocal reads
        reads += 1
        if reads == 1:
            # The host answered before up, but that reply arrives after up's final invalidation.
            await sdk.pod(
                state.job_id, "up", changed_pod, checkout=str(tmp_path), commit=new_commit
            )
            return {"commit": old_commit}
        return {"commit": new_commit}

    monkeypatch.setattr(pods, "_verb", read)
    monkeypatch.setattr(pods, "_answer", read)
    monkeypatch.setattr(pods, "_up", AsyncMock(return_value={}))
    assert _status(state)["commit"] == old_commit
    assert _status(state)["commit"] == (new_commit if changed_pod == POD else old_commit)
    assert reads == (2 if changed_pod == POD else 1)


def test_a_lane_without_a_transport_is_refused(tmp_path, rows) -> None:
    state = _state(tmp_path, SimpleNamespace())
    with pytest.raises(hosts.AppHostRefused) as caught:
        _status(state)
    assert caught.value.code == "pods_unsupported"


# ── core's own limits ──


def test_a_hanging_run_fails_on_cores_own_timeout(tmp_path, rows, lane, monkeypatch) -> None:
    lane.mode = "hang"
    real = tr.bounded
    monkeypatch.setattr(tr, "bounded", lambda call, _secs, what, **k: real(call, SHORT, what, **k))
    failed = _failure(_state(tmp_path, _engine(lane)))
    assert failed.code == hosts.HOST_FAILED and tr.TRANSPORT_TIMED_OUT in str(failed)
    assert rows[-1]["outcome"] == "failure" and rows[-1]["error"] == tr.TRANSPORT_TIMED_OUT


def test_a_lane_exception_is_host_failed_with_its_type_on_the_row(tmp_path, rows, lane) -> None:
    lane.mode = "raise"
    failed = _failure(_state(tmp_path, _engine(lane)))
    assert failed.code == hosts.HOST_FAILED and "the lane's own failure" in str(failed)
    assert rows[-1]["error"] == "LookupError"


def test_an_engine_that_fails_to_hand_out_a_transport_is_host_failed(tmp_path, rows) -> None:
    def pod_transport(**_k: Any) -> Any:
        raise ConnectionError("the lane is down")

    failed = _failure(_state(tmp_path, SimpleNamespace(pod_transport=pod_transport)))
    assert failed.code == hosts.HOST_FAILED and rows[-1]["error"] == "ConnectionError"


def test_bounded_gives_up_and_hands_a_late_value_to_its_cleanup() -> None:
    release = threading.Event()
    closed: list[str] = []

    def slow() -> str:
        release.wait(FALLBACK_TIMEOUT_SECS)
        return "late forward"

    with pytest.raises(tr.TransportTimedOut):
        tr.bounded(slow, SHORT, "open the port forward", late=closed.append)
    release.set()
    wait_until(lambda: closed == ["late forward"])


def test_bounded_raises_what_the_call_raised() -> None:
    def broken() -> None:
        raise KeyError("lane")

    with pytest.raises(KeyError):
        tr.bounded(broken, FALLBACK_TIMEOUT_SECS, "run the command")


def test_an_answer_past_the_output_core_keeps_is_not_read(lane) -> None:
    class _Long:
        def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
            tail = hps.RESULT_MARK + json.dumps({"ok": True}) + "\n"
            return PodRunResult(0, "x" * tr.OUTPUT_KEPT + "\n" + tail)

    with pytest.raises(tr.TransportFailed, match="longer than core reads"):
        tr.run_verb(_Long(), "status", POD)


def test_a_close_that_raises_or_hangs_never_stops_cleanup(monkeypatch) -> None:
    release = threading.Event()

    class _Bad:
        local_port = 1

        def alive(self) -> bool:
            return True

        def close(self) -> None:
            raise OSError("gone")

    class _Stuck(_Bad):
        def close(self) -> None:
            release.wait(FALLBACK_TIMEOUT_SECS)

    monkeypatch.setattr(tr, "FORWARD_GRACE_SECS", SHORT)  # flake-ok: a close that hangs is cut
    tr.close_forward(_Bad())
    tr.close_forward(_Stuck())
    release.set()
    tr.close_forward(None)


@pytest.mark.parametrize(
    ("declared", "parts"),
    [
        ((), ()),
        (("run",), ("run",)),
        (("run", "forward"), ("run", "forward")),
        (["run", "forward"], ("run", "forward")),
        (("forward",), ()),
        (("forward", "run"), ()),
        (("run", "send"), ()),
        ("run", ()),
        (None, ()),
    ],
)
def test_a_lane_declares_only_a_valid_set_of_parts(declared: Optional[Any], parts) -> None:
    assert pod_parts(declared) == parts


# ── what a providers() row says about a lane ──


def test_a_lane_that_says_nothing_reads_as_no_pods_not_billed_and_every_size() -> None:
    lane = RemoteProvisioner(id="other", kind="other", label="Another lane")
    assert hosts.lane_row(lane, ["light", "balanced"]) == {
        "id": "other",
        "kind": "other",
        "label": "Another lane",
        "short_label": "Another lane",
        "pods": False,
        "carries_pods": False,
        "bills": False,
        "sizes": ["light", "balanced"],
        "default_size": "light",
        "attach": False,
        "removal": "delete",
    }


def test_a_lane_row_carries_its_descriptor_facts() -> None:
    lane = RemoteProvisioner(
        id="other",
        kind="other",
        label="Another lane",
        pod_transport=("run",),
        billed_to_owner=True,
        short_label="Other",
    )
    row = hosts.lane_row(lane, ["balanced", "light"])
    assert row["pods"] == {"send": False, "open": False} and row["carries_pods"] is True
    assert row["bills"] is True and row["short_label"] == "Other"
    assert row["sizes"] == ["balanced", "light"] and row["default_size"] == "balanced"
    assert hosts.lane_row(lane, [])["default_size"] == ""
    assert set(row) == {
        "id",
        "kind",
        "label",
        "short_label",
        "pods",
        "carries_pods",
        "bills",
        "sizes",
        "default_size",
        "attach",
        "removal",
    }


@pytest.mark.parametrize("read", ["status", "logs", "api"])
def test_a_lane_with_no_forwards_answers_no_read_of_the_pods_text(
    tmp_path, rows, lane, monkeypatch, read
) -> None:
    """Each read can return the pod's own text, which a script's output would carry."""
    from kiro_crew.apps import host_pods_sdk as hp

    monkeypatch.setattr(hp, "lane_pod_parts", lambda _id: ("run",))
    state = _state(tmp_path, _engine(lane))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    with pytest.raises(hosts.AppHostRefused) as caught:
        if read == "api":
            asyncio.run(sdk.pod_api(state.job_id, POD, "GET", "/api/health"))
        else:
            asyncio.run(sdk.pod(state.job_id, read, POD))
    assert caught.value.code == hp.POD_SEND_UNSUPPORTED and lane.scripts == []


def test_a_query_is_not_sent_by_a_lane_with_no_forwards(tmp_path, rows, lane, monkeypatch) -> None:
    """With no forward, the script would carry the query: such a read is refused."""
    from kiro_crew.apps import host_pods_sdk as hp

    monkeypatch.setattr(hp, "lane_pod_parts", lambda _id: ("run",))
    state = _state(tmp_path, _engine(lane))
    sdk = hosts.AppHostsSDK(APP, http_app={"state": state})
    with pytest.raises(hosts.AppHostRefused) as caught:
        asyncio.run(sdk.pod_api(state.job_id, POD, "GET", "/api/sessions/search/messages?q=x"))
    assert caught.value.code == hp.POD_SEND_UNSUPPORTED and lane.scripts == []


def test_an_attaching_lane_row_says_attach_detach_and_no_sizes() -> None:
    from kiro_crew.cloud.attach_engine import (
        ATTACH_KEY_NOTICE,
        ATTACH_NOTICE,
        ATTACH_REMOTE_PROVISIONER,
    )

    row = hosts.lane_row(ATTACH_REMOTE_PROVISIONER, ["light", "balanced"])
    assert row["attach"] == {
        "notice": ATTACH_NOTICE,
        "key_notice": ATTACH_KEY_NOTICE,
        "notice_id": "attach_notice",
        "key_notice_id": "attach_key_notice",
    }
    assert "{user}" in ATTACH_NOTICE and "{user}" in ATTACH_KEY_NOTICE
    assert row["removal"] == "detach" and row["bills"] is False
    assert row["sizes"] == [] and row["default_size"] == ""
    assert row["pods"] == {"send": True, "open": True}
    assert "confirms_launch" not in row and "size_keys" not in row
