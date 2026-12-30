"""How a start tells that the gateway before it ended without an orderly exit.

``crash_marks.unclean_exit_proven`` reads the newest dump whose owner is
confirmed dead: no clean-exit or planned-exit marker, header-only or with stacks, an
``alarm-due=`` heartbeat at most 30 minutes old, and its own restore ended. Dumps are
written by hand in a tmp dir and their order is set with ``os.utime``; liveness is
injected.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import crash_dump_store as cds
from kiro_crew.dashboard import crash_marks as marks
from kiro_crew.dashboard.restart_resume import _INTENT_MAX_AGE_SECS
from kiro_crew.testing.wait import wait_until

NOW = 1_800_000_000.0


def _dead(_pid: int) -> bool:
    return False


def _alive(_pid: int) -> bool:
    return True


@pytest.fixture
def dumps(tmp_path: Path) -> Path:
    d = tmp_path / "crash-dumps"
    d.mkdir()
    return d


def _dump(
    dumps: Path,
    name: str,
    *,
    due: float | None,
    clean: bool = False,
    stopping: bool = False,
    restored: bool = True,
    stacks: bool = False,
    order: int = 0,
    pid: int | None = None,
    start: str = "",
) -> Path:
    """A dump as ``open_dump_file`` writes it, its heartbeat set, ordered by *order*."""
    value = cds._ALARM_DUE_UNKNOWN if due is None else f"{int(due):010d}"
    path = dumps / f"{cds.DUMP_PREFIX}{name}{cds.DUMP_SUFFIX}"
    body = (
        f"# KiroCrew loop-stall crash dump — opened {name} {cds._CLEAN_EXIT_AWARE_TOKEN}\n"  # brand-ok
        f"# PID: {os.getpid() + 1 if pid is None else pid} @ {cds._pid_domain()}{start and ' start=' + start}\n"
        f"# If thread stacks appear below, the event loop wedged. {cds._ALARM_DUE_TOKEN}{value}\n"
        "\n"
    )
    if stacks:
        body += 'Thread 0x00007f1234 (most recent call first):\n  File "x.py", line 1, in f\n'
    path.write_text(body, encoding="utf-8")
    stamp = NOW - 3600 + order
    os.utime(path, (stamp, stamp))
    for suffix, on in (
        (cds.CLEAN_EXIT_SUFFIX, clean),
        (cds.PLANNED_EXIT_SUFFIX, stopping),
        (cds.RESTORED_SUFFIX, restored),
    ):
        if on:
            path.with_name(path.name + suffix).touch()
    return path


def _proven(dumps: Path, alive=_dead) -> bool:  # type: ignore[no-untyped-def]
    return bool(marks.unclean_exit_proven(dumps, now=NOW, is_pid_alive=alive))


def test_a_dead_gateway_without_its_marker_and_a_fresh_heartbeat_is_a_crash(dumps):
    _dump(dumps, "a", due=NOW - 60)
    assert _proven(dumps) is True


def test_a_dump_holding_stacks_counts_as_well(dumps):
    _dump(dumps, "a", due=NOW - 60, stacks=True)
    assert cds.unexplained_exits(dumps, is_pid_alive=_dead) == []
    assert _proven(dumps) is True


def test_an_orderly_exit_is_no_crash(dumps):
    _dump(dumps, "a", due=NOW - 60, clean=True)
    assert _proven(dumps) is False


def test_a_live_owner_is_no_crash(dumps):
    _dump(dumps, "a", due=NOW - 60)
    assert _proven(dumps, alive=_alive) is False


def test_an_unset_heartbeat_is_no_proof(dumps):
    _dump(dumps, "a", due=None)
    assert _proven(dumps) is False


@pytest.mark.parametrize(
    "age, expected", [(_INTENT_MAX_AGE_SECS, True), (_INTENT_MAX_AGE_SECS + 1, False)]
)
def test_the_heartbeat_may_be_at_most_thirty_minutes_old(dumps, age, expected):
    _dump(dumps, "a", due=NOW - age)
    assert _proven(dumps) is expected


def test_the_newest_dead_owner_decides(dumps):
    """An older crash is no proof once a later gateway exited in order."""
    _dump(dumps, "old", due=NOW - 120, order=0)
    _dump(dumps, "new", due=NOW - 60, clean=True, order=1)
    assert _proven(dumps) is False
    _dump(dumps, "newest", due=NOW - 30, order=2)
    assert _proven(dumps) is True


def test_no_dump_and_an_unreadable_dir_are_no_crash(dumps, tmp_path):
    assert _proven(dumps) is False
    assert _proven(tmp_path / "missing") is False


def test_the_proof_names_the_crashed_boot(dumps):
    path = _dump(dumps, "a", due=NOW - 60)
    assert marks.unclean_exit_proven(dumps, now=NOW, is_pid_alive=_dead) == path.name


def test_a_planned_exit_killed_on_its_way_is_no_crash(dumps):
    """A stop whose shutdown was killed (taskkill /F, a supervisor's timeout)."""
    _dump(dumps, "a", due=NOW - 60, stopping=True)
    assert _proven(dumps) is False


def test_a_planned_exit_marker_that_cannot_be_read_counts(dumps, monkeypatch):
    path = _dump(dumps, "a", due=NOW - 60)
    real = os.lstat

    def _lstat(target, *a, **k):  # type: ignore[no-untyped-def]
        if str(target).endswith(cds.PLANNED_EXIT_SUFFIX):
            raise PermissionError(target)
        return real(target, *a, **k)

    monkeypatch.setattr(cds.os, "lstat", _lstat)
    assert path.exists() and _proven(dumps) is False


def test_a_crash_before_the_start_ended_its_restore_is_no_crash(dumps):
    """That start may have taken the last stop's records and not acted on them."""
    _dump(dumps, "a", due=NOW - 60, restored=False)
    assert _proven(dumps) is False


def test_a_restore_marker_that_cannot_be_read_proves_nothing(dumps, monkeypatch):
    """Only a ``.restored`` seen on the disk shows that start's restore ended."""
    _dump(dumps, "a", due=NOW - 60)
    real_lstat = cds.os.lstat

    def _lstat(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if str(path).endswith(cds.RESTORED_SUFFIX):
            raise PermissionError(str(path))
        return real_lstat(path, *args, **kwargs)

    def _lexists(path):  # type: ignore[no-untyped-def]  # Windows reads it natively
        try:
            _lstat(path)
        except OSError:
            return False
        return True

    assert _proven(dumps) is True
    monkeypatch.setattr(cds.os, "lstat", _lstat)
    monkeypatch.setattr(cds.os.path, "lexists", _lexists)
    assert _proven(dumps) is False


def _claimed(dumps: Path, monkeypatch) -> str:  # type: ignore[no-untyped-def]
    """What a fresh start's :func:`marks.crashed_boot_id` answers over *dumps*."""
    monkeypatch.setattr(marks, "_boot_unclean_exit", None)
    monkeypatch.setattr(cds, "get_dumps_dir", lambda: dumps)
    monkeypatch.setattr(
        marks, "unclean_exit_proven", lambda: _real_proof(dumps, now=NOW, is_pid_alive=_dead)
    )
    return marks.crashed_boot_id()


_real_proof = marks.unclean_exit_proven


def test_this_start_reads_it_once(dumps, monkeypatch):
    path = _dump(dumps, "a", due=NOW - 60)
    assert _claimed(dumps, monkeypatch) == path.name
    path.with_name(path.name + cds.USED_SUFFIX).unlink()
    assert marks.crashed_boot_id() == path.name  # cached, not read again


def test_one_crash_proves_once(dumps, monkeypatch):
    """A crashed, B continued its runs; any later start that reads A again acts on none.

    B's own dump may be gone (swept by C, or never opened), so A is the newest again.
    """
    path = _dump(dumps, "a", due=NOW - 60)
    assert _claimed(dumps, monkeypatch) == path.name
    assert _claimed(dumps, monkeypatch) == ""
    # Still an unexplained exit for ``kirocrew doctor``.
    assert cds.unexplained_exits(dumps, is_pid_alive=_dead) == [path]


def test_two_starts_at_once_take_it_once(dumps):
    import threading

    path = _dump(dumps, "a", due=NOW - 60)
    won: list[bool] = []
    starts = [
        threading.Thread(target=lambda: won.append(marks.record_marker(cds.USED_SUFFIX, path)))
        for _ in range(8)
    ]
    for start in starts:
        start.start()
    for start in starts:
        start.join()
    assert sorted(won) == [False] * 7 + [True]


def test_a_used_mark_that_cannot_be_written_proves_nothing(dumps, monkeypatch):
    _dump(dumps, "a", due=NOW - 60)
    monkeypatch.setattr(marks, "record_marker", lambda *_a: False)
    assert _claimed(dumps, monkeypatch) == ""


@pytest.mark.parametrize("newer", ["alive", "own-pid", "unknown"])
def test_an_older_crash_never_decides_past_a_newer_dump(dumps, monkeypatch, newer):
    """A newer start's dump that is not confirmed dead answers no crash."""
    _dump(dumps, "old", due=NOW - 120, order=0)
    pid = {"alive": os.getpid() + 2, "own-pid": os.getpid(), "unknown": None}[newer]
    path = _dump(dumps, "new", due=NOW - 60, order=1, pid=pid)
    if newer == "unknown":  # another host's gateway: its PID cannot be probed here
        stamp = path.stat().st_mtime
        path.write_text(path.read_text(encoding="utf-8").replace(cds._pid_domain(), "x"), "utf-8")
        os.utime(path, (stamp, stamp))
    alive = lambda probed: probed == os.getpid() + 2  # noqa: E731 -- only the newer one lives
    assert marks.unclean_exit_proven(dumps, now=NOW, is_pid_alive=alive) == ""


@pytest.fixture
def active_dump(dumps, monkeypatch):  # type: ignore[no-untyped-def]
    """This process's dump."""
    path = _dump(dumps, "me", due=NOW, restored=False)
    monkeypatch.setattr(cds, "_active_dump_file", SimpleNamespace(path=path))
    monkeypatch.setattr(marks, "_restore_ended", set())
    return path


def _healthy(dumps: Path, pid: int, start: str, *, age: float) -> None:
    """The marker the newest start that finished starting writes, *age* seconds before NOW."""
    marker = dumps / cds.HEALTHY_MARKER_NAME
    marker.write_text(f"{pid} {cds._pid_domain()} {start}\n", encoding="utf-8")
    os.utime(marker, (NOW - age, NOW - age))


@pytest.mark.parametrize(
    ("healthy", "expected"),
    [("later", False), ("the-crashed-start", True), ("older", True), ("none", True)],
)
def test_a_crash_a_later_start_came_up_healthy_after_is_no_crash(dumps, healthy, expected):
    _dump(dumps, "20261229-120000", due=NOW - 60, pid=4242, start="a")
    if healthy == "later":
        _healthy(dumps, 4343, "b", age=60)
    elif healthy == "the-crashed-start":
        _healthy(dumps, 4242, "a", age=60)
    elif healthy == "older":
        _healthy(dumps, 4141, "z", age=7200)
    assert _proven(dumps) is expected


@pytest.mark.parametrize(
    ("claim_age", "kept"), [(60, True), (_INTENT_MAX_AGE_SECS + 60, False), (None, False)]
)
def test_rotation_keeps_a_dump_a_start_just_took(dumps, claim_age, kept):
    taken = _dump(dumps, "20261229-110000", due=NOW - 60, restored=False)
    for i, name in enumerate(("20261229-110100", "20261229-110200"), start=1):
        _dump(dumps, name, due=NOW - 60, restored=False, order=i)
    if claim_age is not None:
        used = taken.with_name(taken.name + cds.USED_SUFFIX)
        used.touch()
        os.utime(used, (NOW - claim_age, NOW - claim_age))
    cds.rotate_dumps(2, dumps, is_pid_alive=_dead, now=lambda: NOW)
    assert taken.exists() is kept


def test_the_restore_marker_waits_for_every_step(active_dump):
    marker = active_dump.with_name(active_dump.name + cds.RESTORED_SUFFIX)
    for step in ("chats", "sub-agents"):
        marks.restore_step_ended(step)
        assert not marker.exists()
    marks.restore_step_ended("wakes")
    wait_until(marker.exists)
    assert marks.current_boot_id() == active_dump.name


def test_a_planned_exit_leaves_its_marker(active_dump):
    import asyncio

    asyncio.run(marks.mark_planned_exit())
    assert active_dump.with_name(active_dump.name + cds.PLANNED_EXIT_SUFFIX).exists()
    cds._unlink_clean_exit_marker(active_dump)
    assert not active_dump.with_name(active_dump.name + cds.PLANNED_EXIT_SUFFIX).exists()


def test_the_watchdog_setup_reads_it_before_its_dump_sweep(monkeypatch):
    """The sweep removes clean dumps: read after it, an older crash would decide."""
    import asyncio

    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.server_runtime import heartbeat

    calls: list[str] = []

    class _Stop(Exception):
        pass

    def _sweep() -> int:
        calls.append("sweep")
        raise _Stop

    monkeypatch.setattr(marks, "unclean_exit_proven", lambda: calls.append("proof") or False)
    monkeypatch.setattr(server, "sweep_stale_dumps", _sweep)
    with pytest.raises(_Stop):
        asyncio.run(heartbeat._open_loop_watchdog({}))
    assert calls == ["proof", "sweep"]
