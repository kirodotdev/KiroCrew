"""``RealLaunchEngine.provision(on_progress=...)``: the provision sub-step poller,
and the cancel that ends a blocked deploy.

The real ``provision`` runs with ``ec2.deploy`` and ``ec2.list_stack_events``
replaced: deploy blocks on an event the test controls and the stack events are
scripted, so every ordering below is set by the test, never by a sleep.
"""

from __future__ import annotations

import errno
import itertools
import os
import signal
import subprocess
import threading
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew.cloud import launch_engine as le
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout, wait_until

CREATING = [{"resource": "Instance", "status": "CREATE_IN_PROGRESS"}]
CREATED = CREATING + [{"resource": "Instance", "status": "CREATE_COMPLETE"}]


@pytest.fixture
def tag(request) -> str:
    # One stack tag per test, so a poller thread is found by its own test only.
    return f"kc-{request.node.name}"


@pytest.fixture
def engine(monkeypatch):
    # A poll interval this short only keeps the test quick; every assertion
    # waits on a signal the fakes raise, never on how many polls ran.
    monkeypatch.setattr(le, "_PROGRESS_POLL_S", 0.001)  # flake-ok: poll interval, not a barrier
    monkeypatch.setattr(le.sizes, "get_tier", lambda k: SimpleNamespace(key=k))
    yield le.RealLaunchEngine()
    # Left running, a cancel watch would call the stop helpers the next test patches.
    _wait_for_the_cancel_watch()


def _wait_for_the_cancel_watch() -> None:
    """It can still be ending its deploy when provision returns."""
    wait_until(lambda: all(t.name != "launch-deploy-cancel" for t in threading.enumerate()))


class _Reports:
    """Collects ``on_progress`` reports and signals the install sub-step."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.installing = threading.Event()

    def __call__(self, text: str) -> None:
        self.texts.append(text)
        if text == le.SUBSTEP_INSTALLING:
            self.installing.set()


def _blocking_deploy(monkeypatch, release: threading.Event, *, instance_id="i-0abc") -> None:
    def deploy(**_kw: Any) -> SimpleNamespace:
        assert release.wait(60), "the test never released deploy"
        return SimpleNamespace(instance_id=instance_id)

    monkeypatch.setattr(le.ec2, "deploy", deploy)


def _events(monkeypatch, tag: str, script: Callable[[int], list]) -> None:
    calls = {"n": 0}
    expected = tag

    def list_stack_events(tag: str, profile: str = "", region: str = "") -> list:
        assert tag == expected
        calls["n"] += 1
        return script(calls["n"])

    monkeypatch.setattr(le.ec2, "list_stack_events", list_stack_events)


def _provision_in_thread(engine, tag: str, reports) -> tuple[threading.Thread, dict]:
    out: dict = {}

    def run() -> None:
        try:
            out["iid"] = engine.provision(
                tag=tag, size_key="balanced", profile="", region="us-east-1", on_progress=reports
            )
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            out["exc"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


def _poller(tag: str) -> threading.Thread | None:
    return next((t for t in threading.enumerate() if t.name == f"launch-progress-{tag}"), None)


def test_the_install_sub_step_is_reported_while_deploy_still_blocks(engine, tag, monkeypatch):
    release = threading.Event()
    _blocking_deploy(monkeypatch, release, instance_id="i-0deploy")
    _events(monkeypatch, tag, lambda n: CREATING if n < 3 else CREATED)
    reports = _Reports()

    t, out = _provision_in_thread(engine, tag, reports)
    wait_until(reports.installing.is_set, describe=lambda: reports.texts)
    assert t.is_alive(), "provision returned before deploy was released"
    assert reports.texts == [le.SUBSTEP_CREATING, le.SUBSTEP_INSTALLING]

    release.set()
    wait_until(lambda: not t.is_alive(), describe=lambda: out)
    assert out == {"iid": "i-0deploy"}


def test_a_poll_in_flight_never_reports_after_provision_returns(engine, tag, monkeypatch):
    release = threading.Event()
    _blocking_deploy(monkeypatch, release)
    entered, unblock = threading.Event(), threading.Event()

    def script(_n: int) -> list:
        entered.set()
        assert unblock.wait(60), "the test never unblocked the poll"
        return CREATED

    _events(monkeypatch, tag, script)
    reports = _Reports()

    t, out = _provision_in_thread(engine, tag, reports)
    wait_until(entered.is_set)
    release.set()
    # provision returns while the stack-event read is still blocked: it does
    # not wait for it.
    wait_until(lambda: not t.is_alive(), describe=lambda: out)
    assert out == {"iid": "i-0abc"}
    poller = _poller(tag)
    assert poller is not None and poller.is_alive()

    unblock.set()
    wait_until(lambda: not poller.is_alive())
    assert reports.texts == [le.SUBSTEP_CREATING]


def test_a_poll_that_raises_does_not_fail_the_launch(engine, tag, monkeypatch):
    release = threading.Event()
    _blocking_deploy(monkeypatch, release, instance_id="i-0still")

    def script(n: int) -> list:
        if n < 3:
            raise RuntimeError("aws cli exploded")
        return CREATED

    _events(monkeypatch, tag, script)
    reports = _Reports()

    t, out = _provision_in_thread(engine, tag, reports)
    # The poller survived the failed reads and went on to report.
    wait_until(reports.installing.is_set, describe=lambda: reports.texts)
    release.set()
    wait_until(lambda: not t.is_alive(), describe=lambda: out)
    assert out == {"iid": "i-0still"}


def test_deploy_raising_still_raises_and_stops_the_reports(engine, tag, monkeypatch):
    entered, unblock = threading.Event(), threading.Event()

    def deploy(**_kw: Any) -> SimpleNamespace:
        wait_until(entered.is_set)
        raise RuntimeError("stack rolled back")

    def script(_n: int) -> list:
        entered.set()
        assert unblock.wait(60), "the test never unblocked the poll"
        return CREATED

    monkeypatch.setattr(le.ec2, "deploy", deploy)
    _events(monkeypatch, tag, script)
    reports = _Reports()

    with pytest.raises(RuntimeError, match="stack rolled back"):
        engine.provision(
            tag=tag, size_key="balanced", profile="", region="us-east-1", on_progress=reports
        )
    poller = _poller(tag)
    assert poller is not None
    unblock.set()
    wait_until(lambda: not poller.is_alive())
    assert reports.texts == [le.SUBSTEP_CREATING]


def test_without_on_progress_nothing_polls(engine, tag, monkeypatch):
    monkeypatch.setattr(le.ec2, "deploy", lambda **_kw: SimpleNamespace(instance_id="i-0abc"))

    def never(*_a: Any, **_kw: Any) -> list:
        raise AssertionError("polled the stack events without on_progress")

    monkeypatch.setattr(le.ec2, "list_stack_events", never)
    assert engine.provision(tag=tag, size_key="balanced", profile="", region="us-east-1") == (
        "i-0abc"
    )
    assert _poller(tag) is None


class _DeployProc:
    """Stands in for the deploy's ``Popen``: running until it is killed."""

    pid = UNALLOCATABLE_PID

    def __init__(self, events: list) -> None:
        self.killed = threading.Event()
        self._events = events

    def poll(self) -> int | None:
        return -9 if self.killed.is_set() else None

    def send_signal(self, sig: int) -> None:
        self._events.append((sig, self))

    def wait(self, timeout: float) -> None:
        """The head exits by itself in time."""

    def kill(self, how: str) -> None:
        self._events.append((how, self))
        self.killed.set()


def _cancel_a_deploy_of(head: str, engine, tag, monkeypatch, cwd) -> int:
    """Cancel a deploy whose first process is a shell that runs *head* and forks the "CLI".

    Returns its exit code: 1 when it reaped a CLI that a signal ended. *head* ends with
    the CLI's own commands; every process in it reads fd 3, which closes at the end.
    """
    head = f"exec 3<&0; {head}) & : >forked; wait $!; [ $? -le 128 ]"
    monkeypatch.setattr(le, "_CANCEL_POLL_S", 0.001)  # flake-ok: poll interval
    cancel, rc = threading.Event(), []
    # A share of the wait budget: this wait and the cleanup's fit the test's timeout.
    bound = default_timeout() / 4

    def deploy(*, proc_sink: Any, **_kw: Any) -> SimpleNamespace:
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as stdin, os.fdopen(write_fd, "wb") as lifeline:
            # Shell builtins only, so no interpreter starts and nothing is looked up on PATH.
            proc = subprocess.Popen(
                ["/bin/sh", "-c", head],
                stdin=stdin,
                stdout=subprocess.PIPE,
                cwd=cwd,
                start_new_session=True,
            )
            try:
                wait_until((cwd / "forked").exists, describe=proc.poll)
                proc_sink(proc)
                cancel.set()  # the owner cancels while the deploy waits on the stack
                # Returns once the pipe closes, so only once every child is gone too.
                proc.communicate(None, bound)
                rc.append(proc.returncode)
            finally:
                # Ends a surviving child by EOF. The group, stopped or not, is signalled
                # only while the head is unreaped, so its id is never another's.
                (cwd / "read").touch()
                lifeline.close()
                platform_compat.kill_popen_tree(proc)
                proc.communicate(None, bound)
        raise RuntimeError("aws cloudformation deploy was killed")

    monkeypatch.setattr(le.ec2, "deploy", deploy)
    with pytest.raises(RuntimeError, match="was killed"):
        engine.provision(
            tag=tag, size_key="balanced", profile="", region="us-east-1", cancelled=cancel.is_set
        )
    _wait_for_the_cancel_watch()
    return rc[0]


@pytest.mark.xdist_group("launch_cancel_processes")
@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX: a head that forks")
@pytest.mark.parametrize("pidfd", [True, False], ids=["pidfd", "no-pidfd"])
def test_a_cancel_ends_the_cli_that_holds_the_deploys_pipes(
    engine, tag, monkeypatch, tmp_path, pidfd
):
    """The head forks a child that holds its pipes and waits, as the sandbox launcher does."""
    if not pidfd:

        def refused(_pid: int) -> int:
            raise OSError(errno.ENOSYS, "pidfd_open is refused on this host")

        monkeypatch.setattr(_process_group_supervisor, "_pidfd_open", refused)
    states: list = []
    read_tree = platform_compat.pinned_descendants

    def recorded(pid: int) -> Any:
        group = platform_compat.linux_pgroup_members(pid) or ()  # the head and its child
        states.extend(platform_compat.read_proc_stat(member) for member in group)
        return read_tree(pid)

    monkeypatch.setattr(platform_compat, "pinned_descendants", recorded)
    by_pid = MagicMock(side_effect=platform_compat._signal_pinned_pid)
    monkeypatch.setattr(platform_compat, "_signal_pinned_pid", by_pid)
    sent, by_pidfd = [], platform_compat._pidfd_signal_pinned

    def signalled(pid: int, *args: Any) -> bool | None:
        states.append(platform_compat.read_proc_stat(platform_compat.get_ppid(pid)))
        states.append(platform_compat.read_proc_stat(pid))
        sent.append(by_pidfd(pid, *args))
        return sent[-1]

    monkeypatch.setattr(platform_compat, "_pidfd_signal_pinned", signalled)

    # Without a pidfd the child also outlives a SIGTERM, as a stopped CLI does.
    head = ("" if pidfd else "trap '' TERM; ") + "(read _ <&3"
    rc = _cancel_a_deploy_of(head, engine, tag, monkeypatch, tmp_path)
    assert rc == 1, "the head did not reap the ended child and then exit by itself"
    # One pidfd attempt, and the number (it may be reused) only when that was refused.
    assert (len(sent), by_pid.call_count) == (1, int(sent[0] is False))
    if platform_compat.IS_LINUX:
        # At the read it could fork a child unseen, at the signal reap one and free its pid.
        # The child itself is stopped too, so it can do neither to a helper of its own.
        assert [s.state for s in states] == ["T"] * 4, "the deploy was not stopped"


@pytest.mark.xdist_group("launch_cancel_processes")
@pytest.mark.skipif(not platform_compat.IS_LINUX, reason="Linux: the deploy's own group")
@pytest.mark.parametrize(
    "head",
    [
        "(until [ -e read ]; do :; done; (: >helper; read _ <&3) & read _ <&3",
        "( (read _ <&3) & ); (read _ <&3",
    ],
    ids=["started-once-read", "orphaned-before"],
)
def test_a_cancel_ends_a_helper_the_tree_does_not_show(engine, tag, monkeypatch, tmp_path, head):
    """A ``credential_process`` helper the read missed would hold the deploy's pipes."""
    read_tree = platform_compat.pinned_descendants

    def then_start_a_helper(pid: int) -> Any:
        tree = read_tree(pid)
        (tmp_path / "read").touch()

        def started_or_stopped() -> bool:
            stat = platform_compat.read_proc_stat(tree[0][0])
            return (tmp_path / "helper").exists() or (stat is not None and stat.state == "T")

        wait_until(started_or_stopped)
        return tree

    monkeypatch.setattr(platform_compat, "pinned_descendants", then_start_a_helper)
    rc = _cancel_a_deploy_of(head, engine, tag, monkeypatch, tmp_path)
    assert rc == 1, "the head did not reap the ended CLI and then exit by itself"


@pytest.mark.parametrize(
    "host",
    ["unstopped", "recycled", "unreadable", "childless", "running-child", "dead-orphan", "windows"],
)
def test_a_cancel_also_ends_a_deploy_started_after_it_ended_one(engine, tag, monkeypatch, host):
    """``run_aws`` starts a refused launch once more. A head that does not stop, or whose
    pid is a stranger's (it was recycled), has nothing else signalled before the last step,
    and a tree that cannot be read, or is empty, leaves no deploy stopped. A child not
    known to be stopped could free a pid, so none is signalled by pid, and an orphan that
    has exited is not either: init may reap it and free its own."""
    if host != "windows" and not platform_compat.IS_POSIX:
        pytest.skip("POSIX: SIGSTOP")
    monkeypatch.setattr(le, "_CANCEL_POLL_S", 0.001)  # flake-ok: poll interval
    monkeypatch.setattr(platform_compat, "IS_POSIX", host != "windows")
    monkeypatch.setattr(platform_compat, "IS_LINUX", host != "windows")
    events: list = []
    first, again, cancel = _DeployProc(events), _DeployProc(events), threading.Event()
    start_ids = map(str, itertools.count()) if host == "recycled" else itertools.repeat("same")
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: next(start_ids))
    child, stopped = UNALLOCATABLE_PID - 1, SimpleNamespace(state="T")
    stats = {} if host == "unstopped" else {first.pid: stopped, child - 1: stopped}
    if host == "dead-orphan":
        stats.update({child: stopped, child - 1: SimpleNamespace(state="Z")})
    monkeypatch.setattr(platform_compat, "read_proc_stat", stats.get)
    group, by_pid = MagicMock(), MagicMock()
    monkeypatch.setattr(platform_compat, "kill_process_group", group)
    # The child left the group, and only "dead-orphan" can read its state; the last is an orphan.
    members = {first.pid: 1, child - 1: 7}
    monkeypatch.setattr(platform_compat, "linux_pgroup_members", lambda pgid: members)
    by_pidfd = MagicMock(return_value=False)
    monkeypatch.setattr(platform_compat, "_pidfd_signal_pinned", by_pidfd)
    monkeypatch.setattr(platform_compat, "_signal_pinned_pid", by_pid)
    tree = [] if host in ("childless", "windows") else [(child, "same")]
    read = MagicMock(side_effect=lambda pid: list(tree))
    if host == "unreadable":
        read.side_effect = OSError("refused")
    monkeypatch.setattr(platform_compat, "pinned_descendants", read)
    monkeypatch.setattr(platform_compat, "kill_popen_tree", lambda proc: proc.kill("tree"))

    def deploy(*, proc_sink: Any = None, **_kw: Any) -> SimpleNamespace:
        proc_sink(first)
        cancel.set()
        wait_until(first.killed.is_set, describe=lambda: events)
        proc_sink(again)
        wait_until(again.killed.is_set, describe=lambda: events)
        raise RuntimeError("aws cloudformation deploy was killed")

    monkeypatch.setattr(le.ec2, "deploy", deploy)
    with pytest.raises(RuntimeError, match="was killed"):
        engine.provision(
            tag=tag, size_key="balanced", profile="", region="us-east-1", cancelled=cancel.is_set
        )
    steps = ["tree"] if host == "windows" else [signal.SIGSTOP, "tree"]
    assert events == [(step, proc) for proc in (first, again) for step in steps]
    # Two deploys: each group is stopped, and resumed only once its processes were ended.
    counts = {"unstopped": 0, "recycled": 0, "windows": 0, "dead-orphan": 4}
    assert group.call_count == counts.get(host, 2)
    # The orphan goes by the start id the group read gave, never by one read later.
    ended = [(child, "same"), (child - 1, "7")] * 2 if "-" in host else []
    assert [call.args[:2] for call in by_pidfd.call_args_list] == ended
    by_number = [(child, "same")] * 2 if host == "dead-orphan" else []
    assert [call.args[:2] for call in by_pid.call_args_list] == by_number
