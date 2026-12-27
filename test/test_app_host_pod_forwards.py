"""The owner's browser forwards to an app's host pods (``apps/host_pods_sdk.py``).

What is pinned, at the SDK's own seams (the lane's ``url`` verb, the token handout and
the browser forward are stubs): a forward is tracked from the moment it opens until its
kill returns, so a restart or an exit in between still ends it; the pre-exec stop ends
every forward at once and the second signal's force exit has a blocking stop of its
own; a forward whose session ended frees its slot and is never handed out; a reopen
keeps the forward the owner's tab uses until a new link is ready; a close, a removal or
the app's disable while an open runs leaves no forward and keeps no mark; a removal
during a sign-in restart closes the host's forwards; and the built-in lane's forward
ends its child when the wait for its port fails.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import pre_exec_stops
from kiro_crew.apps import host_pods_sdk as hp
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.apps import pods_sdk, teardown
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import ssm
from kiro_crew.platform.interfaces_pods import POD_FORWARD
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP, OTHER = "host-app", "other-app"
JID = "0123456789ab"
PODS = ("one", "two", "three", "four", "five")
TOKEN = "pod-token-for-the-test"


class _Fwd:
    """A browser forward stand-in: alive until closed or its session ends."""

    def __init__(self, port: int) -> None:
        self.local_port = port
        self.closes = 0
        self.session = True

    def link_url(self, token: str) -> str:
        return f"http://pod.test:{self.local_port}/?t={token}"

    def alive(self) -> bool:
        return self.session and not self.closes

    def close(self) -> None:
        self.closes += 1


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


@pytest.fixture()
def lane(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The lane's calls ``pod_open`` makes, stubbed; ``take`` replaces the token handout."""
    seen = SimpleNamespace(opened=[], take=None, state=SimpleNamespace())

    async def _verb(_lane: Any, action: str, name: str, *_a: Any, row: Any, **_k: Any) -> dict:
        assert action == "url"
        return {"ok": True, "status": "up", "port": 6000 + PODS.index(name)}

    async def _take(_lane: Any, name: str, row: Any) -> str:
        return TOKEN if seen.take is None else await seen.take(name)

    def _open(_lane: Any, port: int, _host: str) -> tuple[_Fwd, int]:
        seen.opened.append(_Fwd(port))
        return seen.opened[-1], port

    async def _host(_sdk: Any, _row: Any, _jid: str, **_k: Any) -> tuple:
        return seen.state, SimpleNamespace(app_pods=list(PODS)), "lane", (POD_FORWARD,)

    async def _no_refusal(_request: Any, _operation: str) -> str:
        return ""

    monkeypatch.setattr(hp, "_verb", _verb)
    monkeypatch.setattr(hp, "_take_token", _take)
    monkeypatch.setattr(hp, "_host", _host)
    monkeypatch.setattr(hosts.AppHostsSDK, "_state", lambda _self, _row: seen.state)
    monkeypatch.setattr(hp, "browser_here", lambda _r: True)
    monkeypatch.setattr(pods_sdk, "host_owner_refusal", _no_refusal)
    monkeypatch.setattr(tr, "open_browser_forward", _open)
    monkeypatch.setattr(tr, "close_forward", lambda f: f.close())
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **_k: None)
    )
    monkeypatch.setattr(hp, "_OPEN", set())
    monkeypatch.setattr(pre_exec_stops, "_stops", {})
    monkeypatch.setattr(pre_exec_stops, "_force_exit_stops", {})
    yield seen
    _run(hp.close_every_forward())  # no atexit hook outlives the test


def _open(name: str, app: str = APP) -> Any:
    sdk = hosts.AppHostsSDK(app, http_app={"state": None})
    return hp.pod_open(sdk, JID, name, request={})


def _refused(coro: Any) -> str:
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(coro)
    return caught.value.code


def test_a_forward_is_tracked_while_its_token_is_taken(lane) -> None:
    """An exec while the token is taken still ends the forward that already listens."""

    tracked: list[Any] = []

    async def take(_name: str) -> str:
        # Read here, asserted below: the call turns an exception raised here into a failure.
        tracked.extend(e.forward for e in hp._OPEN)
        tracked.append(hp.PRE_EXEC_NAME in pre_exec_stops._stops)
        await hp.close_every_forward()
        return TOKEN

    lane.take = take
    with pytest.raises(hosts.AppHostFailed):
        _run(_open("one"))  # the stop ended the forward this open would hand out
    (opened,) = lane.opened
    assert tracked == [opened, True] and opened.closes >= 1  # a close is safe to repeat


def test_a_closing_forward_stays_tracked_until_its_kill_returns(lane, monkeypatch) -> None:
    _run(_open("one"))
    tracked: list[bool] = []

    def kill(forward: Any) -> None:
        tracked.append(any(e.forward is forward for e in hp._OPEN))
        forward.close()

    monkeypatch.setattr(tr, "close_forward", kill)
    assert _run(hp.close_forward(lane.state, APP, JID, "one"))
    assert tracked == [True] and not hp._OPEN


def test_every_forward_is_signalled_at_once_on_exit(lane, monkeypatch) -> None:
    """One close that hangs does not use up the time of the others."""
    for name in PODS[:3]:
        _run(_open(name))
    steps: list[str] = []

    async def end(entry: Any) -> None:
        steps.append("signal")
        await asyncio.sleep(0)
        steps.append("ended")

    with monkeypatch.context() as local:
        local.setattr(hp, "_end", end)
        _run(hp.close_every_forward())
    assert steps == ["signal"] * 3 + ["ended"] * 3


def test_the_force_exit_has_a_blocking_stop_that_ends_every_forward(lane) -> None:
    for name in PODS[:2]:
        _run(_open(name))
    assert pre_exec_stops._force_exit_stops == {hp.PRE_EXEC_NAME: hp.close_every_forward_blocking}
    pre_exec_stops.run_force_exit_stops()
    assert [f.closes for f in lane.opened] == [1, 1]


def test_a_forward_whose_session_ended_frees_its_slot(lane) -> None:
    for name in PODS[:4]:
        _run(_open(name))
    assert _refused(_open("five")) == hp.FORWARD_LIMIT_REACHED
    lane.opened[0].session = False
    _run(_open("five"))
    assert lane.opened[0].closes == 1
    assert ("one" not in {k[2] for k in hp._forwards(lane.state)}) and len(lane.opened) == 5


def test_a_forward_that_dies_while_its_token_is_taken_is_not_handed_out(lane) -> None:
    async def take(_name: str) -> str:
        lane.opened[-1].session = False
        return TOKEN

    lane.take = take
    with pytest.raises(hosts.AppHostFailed):
        _run(_open("one"))
    assert hp._forwards(lane.state) == {} and lane.opened[0].closes == 1


def test_a_failed_reopen_keeps_the_owners_working_tab(lane) -> None:
    first = _run(_open("one"))

    async def take(_name: str) -> str:
        raise hosts.AppHostFailed("host_failed: the handout did not answer")

    lane.take = take
    with pytest.raises(hosts.AppHostFailed):
        _run(_open("one"))
    (opened,) = lane.opened
    assert opened.closes == 0 and hp._forwards(lane.state)[(APP, JID, "one")].forward is opened
    lane.take = None
    again = _run(_open("one"))
    assert len(lane.opened) == 1 and again["url"] == first["url"]
    assert [e.forward for e in hp._OPEN] == [opened]


@pytest.mark.parametrize("closer", ["pod", "host", "app"])
def test_a_close_while_the_token_is_taken_leaves_no_forward(lane, closer) -> None:
    async def take(_name: str) -> str:
        if closer == "pod":
            assert await hp.close_forward(lane.state, APP, JID, "one")
        elif closer == "host":
            await hp.close_job_forwards(lane.state, JID)
        else:
            await hp.close_app_forwards(APP, state=lane.state)
        return TOKEN

    lane.take = take
    code = _refused(_open("one"))
    assert code == (hp.HOST_NOT_READY if closer == "host" else hp.POD_BUSY)
    assert hp._forwards(lane.state) == {} and lane.opened[0].closes == 1 and not hp._OPEN
    # Nothing is kept for the host: a later open works, and no table grows per removal.
    lane.take = None
    _run(_open("one"))
    assert not getattr(lane.state, "app_host_pod_removing", None)
    assert hp._opening(lane.state) == {}


def test_a_close_while_the_host_is_checked_stops_the_open(lane, monkeypatch) -> None:
    checked = hp._host

    async def closed_meanwhile(*args: Any, **kwargs: Any) -> tuple:
        assert await hp.close_forward(lane.state, APP, JID, "one")
        return await checked(*args, **kwargs)

    monkeypatch.setattr(hp, "_host", closed_meanwhile)
    assert _refused(_open("one")) == hp.POD_BUSY
    assert hp._forwards(lane.state) == {} and hp._opening(lane.state) == {}


def test_a_link_name_every_host_shares_is_one_hosts_alone(lane, monkeypatch) -> None:
    """A pod too old for a tagged name opens at ``kc-pod-<port>`` on every host alike."""

    def untagged(_lane: Any, port: int, _host: str) -> tuple[_Fwd, int]:
        fwd = _Fwd(port)
        fwd.host = f"kc-pod-{port}.localhost:{port}"
        lane.opened.append(fwd)
        return fwd, port

    monkeypatch.setattr(tr, "open_browser_forward", untagged)
    sdk = hosts.AppHostsSDK(APP, http_app={"state": None})
    _run(_open("one"))
    _run(hp.close_forward(lane.state, APP, JID, "one"))
    other = hp.pod_open(sdk, "ba9876543210", "one", request={})
    assert _refused(other) == hp.POD_OPEN_UNSUPPORTED
    assert lane.opened[-1].closes == 1 and hp._forwards(lane.state) == {}
    _run(_open("one"))


def test_turning_an_app_off_closes_its_forwards_alone(lane) -> None:
    _run(_open("one"))
    _run(_open("two", OTHER))
    _run(teardown.notify_app_disabled(APP, state=lane.state))
    assert [f.closes for f in lane.opened] == [1, 0]
    assert list(hp._forwards(lane.state)) == [(OTHER, JID, "two")]


@pytest.mark.parametrize("branch", ["sign_in_restart", "launch_worker_running"])
def test_a_removal_that_only_asks_still_closes_the_hosts_forwards(
    lane, monkeypatch, branch
) -> None:
    """A sign-in restart reads as a launch still running: its forwards close all the same."""
    from kiro_crew.dashboard import cloud_launch_controls, cloud_launch_start

    _run(_open("one"))
    restart = branch == "sign_in_restart"
    job = SimpleNamespace(
        id=JID, removed_at=0, terminal=not restart, status="running" if restart else lj.DONE
    )

    async def asked(_state: Any, j: Any) -> Any:
        return j

    async def cancel(_state: Any, _j: Any) -> Any:
        return SimpleNamespace(status="running")

    monkeypatch.setattr(hosts, "_mark_requested", asked)
    monkeypatch.setattr(cloud_launch_start, "cancel_launch", cancel)
    monkeypatch.setattr(cloud_launch_controls, "_cancels", lambda _s: set() if restart else {JID})
    _run(hosts.remove_host(lane.state, job, hosts._Row("hosts.remove")))
    assert lane.opened[0].closes == 1 and hp._forwards(lane.state) == {}


def test_the_built_in_forward_ends_its_child_when_the_port_wait_fails(monkeypatch) -> None:
    from kiro_crew.cloud.ec2_pod_transport import Ec2PodTransport

    child, killed = object(), []

    def _wait(*_a: Any, **_k: Any) -> bool:
        raise OSError(24, "Too many open files")

    monkeypatch.setattr(ssm, "open_port_forward", lambda *a, **k: child)
    monkeypatch.setattr(ssm, "wait_for_local_port", _wait)
    monkeypatch.setattr(ssm, "kill_port_forward", killed.append)
    monkeypatch.setattr("kiro_crew.cloud.ec2_pod_transport.port_opened", lambda _p: None)
    with pytest.raises(OSError):
        Ec2PodTransport("i-0abc123456789def0", "dev", "us-west-2").forward(
            6123, local_port=50123, ready_secs=1.0
        )
    assert killed == [child]
