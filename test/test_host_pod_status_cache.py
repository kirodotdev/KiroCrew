"""What a pod on a lane that bills per call costs in Run Command calls and sessions.

On a hybrid-activated node every Run Command and every Session Manager session is billed,
so this file counts them on the fake lane (``fake_pod_lane``), driven through core's real
``ctx.hosts.pod`` code, with the Lightsail transport's status period:

* one ``up`` of a commit public ``main`` lacks: one Run Command and one session;
* one hour of an app polling a running pod's status every 5 seconds: one Run Command and
  one session per :attr:`LightsailPodTransport.STEADY_KEEP_SECS`, not one per poll;
* one Open: two Run Commands and two sessions, and every request through the open link
  reuses its one session.

A lane with no status period (EC2, an attached host) still reads the host on every call.
The module's own rules (bounded period, invalidation, the size cap) are pinned below.
"""

from __future__ import annotations

import asyncio
import random
import socket
import sys
import urllib.request
from types import SimpleNamespace
from typing import Any

import pytest
from fake_pod_lane import FakeLaneEngine, FakeLaneTransport
from host_pod_port_helpers import direct_browser_forward
from test_host_pod_fake_lane import POD, _phase, _run, _state, world  # noqa: F401

from kiro_crew.apps import host_pods_status_cache as cache
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud.host_pod_transport import parse_result
from kiro_crew.cloud.lightsail_engine import LightsailPodTransport
from kiro_crew.testing.wait import async_wait_until, default_timeout, wait_until

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX"),
    pytest.mark.xdist_group(name="host_pod_fake_lane"),
]

#: How often the app page in the hour count polls a pod's status.
POLL_SECS = 5
HOUR = 3600


class _Refusals(FakeLaneTransport):
    """The fake lane's transport, counting the runs the host refused ``port_busy``."""

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        #: Runs the host refused ``port_busy``: each is retried on another port.
        self.busy = 0
        #: The ports those runs were refused, as the refusal names them.
        self.refused: list[str] = []

    def run(self, script: str, *, timeout_secs: float) -> Any:
        result = super().run(script, timeout_secs=timeout_secs)
        parsed = parse_result(result.stdout) or {}
        if parsed.get("code") == "port_busy":
            self.busy += 1
            self.refused.append(str(parsed.get("detail", "")).split(":")[0])
        return result


class _Billed(_Refusals):
    """The fake lane's transport with the Lightsail lane's status period, counting calls."""

    status_cache_secs = LightsailPodTransport.status_cache_secs
    BUSY_KEEP_SECS = LightsailPodTransport.BUSY_KEEP_SECS
    STEADY_KEEP_SECS = LightsailPodTransport.STEADY_KEEP_SECS

    def counts(self) -> tuple[int, int]:
        return len(self.scripts), len(self.relays)


class _FirstDraw:
    """``random.SystemRandom()`` for the port draws: once :attr:`armed` is set, the next
    draw is :attr:`port`; every other draw is random."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.armed = False

    def randint(self, low: int, high: int) -> int:
        if self.armed:
            self.armed = False
            return self.port
        return random.SystemRandom().randint(low, high)


def _binds_without_reuse(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def _port_in_time_wait() -> int:
    """A free port the kernel picks, left in ``TIME_WAIT`` with no listener, as a closed
    ``serve`` job leaves its own: the listener sets ``SO_REUSEADDR`` and its side closes
    first."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            conn, _ = srv.accept()
            conn.close()
            client.recv(1)
    wait_until(lambda: not _binds_without_reuse(port), timeout=default_timeout())
    return port


def _wait_up(sdk: Any, jid: str, clock: dict) -> None:
    def ready() -> bool:
        clock["now"] += LightsailPodTransport.BUSY_KEEP_SECS
        view = _run(sdk.pod(jid, "status", POD))
        # Up and its job ended: the lane then keeps an answer for its steady period.
        return view["phase"] in ("up", "failed") and view.get("job_running") is not True

    wait_until(ready, timeout=default_timeout())


def test_one_up_one_hour_of_status_and_one_open(world, tmp_path, monkeypatch) -> None:  # noqa: F811
    clock = {"now": 1000.0}
    monkeypatch.setattr(cache, "now", lambda: clock["now"])
    transport = _Billed(world.host)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    jid = state.job_id

    before, busy = transport.counts(), transport.busy
    view = _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert view["mode"] == "bundle"
    runs, sessions = (a - b for a, b in zip(transport.counts(), before))
    # A receiver port another process holds costs one more run, on another port.
    retries = transport.busy - busy
    assert (runs - retries, sessions) == (1, 1), "one up: the start call and the bundle's forward"

    _wait_up(sdk, jid, clock)
    assert _run(sdk.pod(jid, "status", POD))["phase"] == "up"

    before = transport.counts()
    for _ in range(HOUR // POLL_SECS):
        clock["now"] += POLL_SECS
        assert _run(sdk.pod(jid, "status", POD))["status"] == "up"
    runs, sessions = (a - b for a, b in zip(transport.counts(), before))
    # Each read that reaches the host brings its answer over a forward of its own; a
    # handout port another process holds is retried on another port, one more run.
    assert sessions == HOUR // int(LightsailPodTransport.STEADY_KEEP_SECS), sessions
    assert runs >= sessions

    from kiro_crew.cloud import host_pod_transport as tr

    # Both ends are on this one machine, where the pod already holds its own port, so
    # the browser forward takes a free one here (``test_app_host_pods_sdk`` pins the port).
    monkeypatch.setattr(tr, "open_browser_forward", direct_browser_forward)
    before, busy = transport.counts(), transport.busy
    opened = _run(sdk.pod_open(jid, POD, request={"owner": True}))
    # The link's name resolves to loopback in a browser; here it is read on 127.0.0.1.
    origin = opened["url"].split("/?", 1)[0]
    local = opened["url"].replace(origin, f"http://127.0.0.1:{opened['local_port']}")
    for _ in range(3):
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected - the 127.0.0.1 forward pod_open opened
        with urllib.request.urlopen(local, timeout=default_timeout()) as page:
            assert page.status == 200
    runs, sessions = (a - b for a, b in zip(transport.counts(), before))
    # A handout port another process holds costs one more run, as for the reads above.
    retries = transport.busy - busy
    assert (runs - retries, sessions) == (2, 2), "one Open: url and handout, the pod and the token"
    assert _run(sdk.pod_close(jid, POD)) == {"closed": True}
    _run(sdk.pod(jid, "down", POD))


def test_the_cost_note_counts_a_session_for_each_status_read() -> None:
    from pathlib import Path

    doc = Path(__file__).resolve().parents[1] / "docs/system-specs/modules/cloud.md"
    text = " ".join(doc.read_text(encoding="utf-8").split())
    period = int(LightsailPodTransport.STEADY_KEEP_SECS)
    assert f"one Run Command and one session per {period} s" in text
    assert "each status read that reaches the host is one Run Command and one session" in text
    # A taken handout port is asked again on another: one Run Command more, no session.
    assert "one more Run Command each time the host's handout port is taken" in text
    assert "status reads of one pod that overlap share one read" in text


def _overlapping_reads(monkeypatch: pytest.MonkeyPatch, fail: bool) -> tuple:
    """Three status reads of one pod started together on a billed lane: the host reads made,
    each caller's outcome, and each caller's row."""
    from kiro_crew.apps import host_pods_sdk as hp

    calls: list[str] = []
    rows = [hosts._Row("hosts.pod.status") for _ in range(3)]

    async def go() -> list:
        gate = asyncio.Event()

        async def answer(_lane: Any, _parts: Any, _verb: str, name: str, *rest: Any) -> dict:
            calls.append(name)
            await gate.wait()
            if fail:
                row = rest[-1]
                row.outcome, row.error = "failure", "status_failed"
                raise hosts.AppHostFailed("status_failed")
            return {"ok": True, "phase": "up"}

        monkeypatch.setattr(hp, "_answer", answer)
        lane = SimpleNamespace(status_cache_secs=lambda _answer: 30.0)
        state = SimpleNamespace()
        reads = [
            asyncio.ensure_future(hp._status_read(state, "j", POD, lane, ("run", "forward"), r))
            for r in rows
        ]
        await async_wait_until(lambda: calls)
        gate.set()
        out = await asyncio.gather(*reads, return_exceptions=True)
        assert cache.in_flight(state, "j", POD) is None
        return out

    return calls, asyncio.run(asyncio.wait_for(go(), default_timeout())), rows


def test_overlapping_status_reads_of_one_pod_share_one_host_read(monkeypatch) -> None:
    calls, out, _rows = _overlapping_reads(monkeypatch, fail=False)
    assert calls == [POD]
    assert out == [{"ok": True, "phase": "up"}] * 3
    assert len({id(o) for o in out}) == 3, "each caller gets its own copy"


def test_a_shared_read_that_failed_fails_every_caller_on_its_own_row(monkeypatch) -> None:
    calls, out, rows = _overlapping_reads(monkeypatch, fail=True)
    assert calls == [POD]
    assert all(isinstance(o, hosts.AppHostFailed) for o in out)
    assert [(r.outcome, r.error) for r in rows] == [("failure", "status_failed")] * 3


def test_an_invalidation_drops_a_running_read() -> None:
    async def go() -> None:
        state = SimpleNamespace()
        task = asyncio.ensure_future(asyncio.Event().wait())
        cache.share(state, "j", POD, task, hosts._Row("hosts.pod.status"))
        assert cache.in_flight(state, "j", POD) is not None
        cache.forget(state, "j", POD)
        assert cache.in_flight(state, "j", POD) is None
        task.cancel()

    asyncio.run(go())


def test_a_lane_without_a_period_reads_the_host_every_time(world, tmp_path) -> None:  # noqa: F811
    transport = FakeLaneTransport(world.host)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    jid = state.job_id
    _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    before = len(transport.relays)
    for _ in range(5):
        _run(sdk.pod(jid, "status", POD))
    # One forward per read that reached the host (a busy handout port retries the run).
    assert len(transport.relays) - before == 5
    _run(sdk.pod(jid, "down", POD))


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the job binds over TIME_WAIT on Linux only"
)
def test_a_read_binds_a_handout_port_left_in_time_wait(
    world, tmp_path, monkeypatch  # noqa: F811
) -> None:
    """A closed handout leaves its port in ``TIME_WAIT``; a later read that draws such a
    port binds it all the same."""
    from kiro_crew.apps import host_pods_sdk

    transport = _Refusals(world.host)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    jid = state.job_id
    _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    wait_until(lambda: _phase(sdk, jid) in ("up", "failed"), timeout=default_timeout())
    picker = _FirstDraw(0)
    monkeypatch.setattr(host_pods_sdk, "random", SimpleNamespace(SystemRandom=lambda: picker))
    for _ in range(3):
        # A port of its own for each read: a port an earlier read drew can still name that
        # read's job, which refuses it for as long as the job runs.
        picker.port, picker.armed = _port_in_time_wait(), True
        refused = len(transport.refused)
        assert _run(sdk.pod(jid, "status", POD))["phase"] == "up"
        # The read drew first the test's port in TIME_WAIT, which nothing else holds.
        assert str(picker.port) not in transport.refused[refused:], "refused a port in TIME_WAIT"
    _run(sdk.pod(jid, "down", POD))


def test_up_restart_and_down_drop_it(world, tmp_path, monkeypatch) -> None:  # noqa: F811
    clock = {"now": 1000.0}
    monkeypatch.setattr(cache, "now", lambda: clock["now"])
    transport = _Billed(world.host)
    state = _state(tmp_path, FakeLaneEngine(transport))
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    jid = state.job_id
    _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    _wait_up(sdk, jid, clock)
    _run(sdk.pod(jid, "status", POD))
    assert cache.read(state, jid, POD) is not None
    _run(sdk.pod(jid, "restart", POD))
    assert cache.read(state, jid, POD) is None, "restart drops the pod's kept status"
    _run(sdk.pod(jid, "status", POD))
    assert cache.read(state, jid, POD) is not None
    _run(sdk.pod(jid, "up", POD, checkout=str(world.work), commit=world.head))
    assert cache.read(state, jid, POD) is None, "up drops the pod's kept status"
    _wait_up(sdk, jid, clock)
    _run(sdk.pod(jid, "down", POD))
    assert cache.read(state, jid, POD) is None, "down drops the pod's kept status"


# ── the module ──


def _lane(secs: Any) -> SimpleNamespace:
    return SimpleNamespace(status_cache_secs=lambda answer: secs)


@pytest.mark.parametrize(
    ("secs", "expected"),
    [(30, 30.0), (10_000, cache.MAX_KEEP_SECS), (0, 0.0), (-5, 0.0), (float("nan"), 0.0)],
)
def test_the_period_is_the_lanes_bounded(secs: Any, expected: float) -> None:
    assert cache.keep_secs(_lane(secs), {}) == expected


def test_a_lane_that_cannot_say_keeps_nothing() -> None:
    def broken(answer: Any) -> float:
        raise ValueError("no")

    assert cache.keep_secs(SimpleNamespace(status_cache_secs=broken), {}) == 0.0
    assert cache.keep_secs(object(), {}) == 0.0


def test_an_answer_expires_and_is_a_copy(monkeypatch) -> None:
    clock = {"now": 0.0}
    monkeypatch.setattr(cache, "now", lambda: clock["now"])
    state = SimpleNamespace()
    answer = {"phase": "up", "pod": {"status": "up"}}
    cache.remember(state, "j", "p", answer, 10)
    got = cache.read(state, "j", "p")
    assert got == answer and got is not answer
    got["pod"]["status"] = "changed"
    assert cache.read(state, "j", "p") == answer
    clock["now"] = 10.0
    assert cache.read(state, "j", "p") is None


def test_forget_drops_one_pod_or_a_whole_host() -> None:
    state = SimpleNamespace()
    for job, pod in (("j", "a"), ("j", "b"), ("k", "a")):
        cache.remember(state, job, pod, {"phase": "up"}, 60)
    cache.forget(state, "j", "a")
    assert cache.read(state, "j", "a") is None and cache.read(state, "j", "b") is not None
    cache.forget(state, "j")
    assert cache.read(state, "j", "b") is None and cache.read(state, "k", "a") is not None


def test_the_table_is_bounded() -> None:
    state = SimpleNamespace()
    for i in range(cache.MAX_ENTRIES + 10):
        cache.remember(state, "j", f"p{i}", {}, 60 + i)
    assert len(getattr(state, cache.STATE_ATTR)) == cache.MAX_ENTRIES
    assert cache.read(state, "j", "p0") is None
