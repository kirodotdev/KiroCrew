"""The orphan sweeps say what they drop, and the Windows orphan scan says it did not look.

A row whose tracked root already exited is pruned with one INFO line naming the root pid,
its owning gateway pid and how many live processes still list that root as an ancestor.
Malformed rows get one DEBUG summary per sweep, not a line each. On Windows the first
``_our_orphan_pids`` call in a process says the scan does not run there, and a row whose
root exited while a process that may be its child still runs is kept instead, with one
line and no signal. No line carries a path or a command line. The Windows arm of the
dead-parent sweep, which ends a recorded child of such a root by exact handle, is pinned
here too, with every kernel call faked.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import platform_compat, session_pid

_LOGGER = "kiro_crew.session_pid"
_DEAD_GW = 999_999
_DEAD_ROOT = 4242


@pytest.fixture()
def session_pid_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "kiro_session_pids.txt"
    monkeypatch.setattr("kiro_crew.session_pid._session_pid_file_path", lambda: path)
    return path


@pytest.fixture()
def parent_map(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Serve one fixed process table on every host and count the reads."""
    reads: list[int] = []
    table = {5001: _DEAD_ROOT, 5002: 5001, 6000: 1}

    def snapshot() -> dict[int, int]:
        reads.append(1)
        return dict(table)

    monkeypatch.setattr(platform_compat, "_posix_process_parent_map", snapshot)
    monkeypatch.setattr(platform_compat, "_windows_process_parent_map", snapshot)
    return reads


def _dead(*pids: int):
    def liveness(pid: int) -> str:
        return platform_compat.PID_DEAD if pid in pids else platform_compat.PID_ALIVE

    return liveness


def _records(caplog: pytest.LogCaptureFixture, level: int, needle: str) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == _LOGGER and r.levelno == level and needle in r.getMessage()
    ]


def _sweep(lines: list[str]) -> set[str]:
    _, dropped, _ = session_pid._sweep_pid_entries(
        lines,
        should_skip_tagged=lambda _gw, _pid: False,
        should_skip_bare=lambda _pid: False,
    )
    return dropped


def test_a_dead_root_row_logs_one_info_line_with_owner_and_descendants(
    caplog: pytest.LogCaptureFixture,
    parent_map: list[int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    row = f"{_DEAD_GW}:{_DEAD_ROOT}:TOKEN"
    with patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT)):
        dropped = _sweep([row])

    assert dropped == {row}
    lines = _records(caplog, logging.INFO, "already exited")
    assert lines == [
        f"Orphan sweep: tracked root pid={_DEAD_ROOT} already exited; row pruned "
        f"(owner gateway pid={_DEAD_GW}, live_descendants=2)"
    ]
    assert "TOKEN" not in lines[0] and str(tmp_path) not in lines[0]


def test_a_bare_dead_row_names_no_owner(
    caplog: pytest.LogCaptureFixture, parent_map: list[int]
) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    with patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT)):
        dropped = _sweep([str(_DEAD_ROOT)])

    assert dropped == {str(_DEAD_ROOT)}
    assert _records(caplog, logging.INFO, "already exited") == [
        f"Orphan sweep: tracked root pid={_DEAD_ROOT} already exited; row pruned "
        "(owner gateway pid=none, live_descendants=2)"
    ]


def test_the_process_table_is_read_once_per_sweep_and_only_for_a_dead_root(
    caplog: pytest.LogCaptureFixture, parent_map: list[int]
) -> None:
    caplog.set_level(logging.INFO, logger=_LOGGER)
    rows = [f"{_DEAD_GW}:{_DEAD_ROOT}", f"{_DEAD_GW}:{_DEAD_ROOT + 1}"]
    with patch.object(
        platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT, _DEAD_ROOT + 1)
    ):
        assert _sweep(rows) == set(rows)
    assert len(_records(caplog, logging.INFO, "already exited")) == 2
    assert len(parent_map) == 1

    parent_map.clear()
    with patch.object(platform_compat, "pid_liveness", side_effect=_dead()):
        _sweep(["not-a-pid"])
    assert parent_map == []


@pytest.mark.parametrize("failure", ["raises", "empty"])
def test_an_unreadable_process_table_reads_unknown_and_still_prunes(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    def snapshot() -> dict[int, int]:
        if failure == "raises":
            raise OSError("snapshot failed")
        return {}

    monkeypatch.setattr(platform_compat, "_posix_process_parent_map", snapshot)
    monkeypatch.setattr(platform_compat, "_windows_process_parent_map", snapshot)
    caplog.set_level(logging.INFO, logger=_LOGGER)
    row = f"{_DEAD_GW}:{_DEAD_ROOT}"
    with patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT)):
        assert _sweep([row]) == {row}
    assert _records(caplog, logging.INFO, "already exited") == [
        f"Orphan sweep: tracked root pid={_DEAD_ROOT} already exited; row pruned "
        f"(owner gateway pid={_DEAD_GW}, live_descendants=unknown)"
    ]


def test_a_failing_log_call_does_not_change_the_prune(parent_map: list[int]) -> None:
    row = f"{_DEAD_GW}:{_DEAD_ROOT}"
    with (
        patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT)),
        patch.object(session_pid.logger, "info", side_effect=RuntimeError("handler")),
    ):
        assert _sweep([row]) == {row}


def test_malformed_rows_log_one_debug_summary_and_no_line_each(
    caplog: pytest.LogCaptureFixture, parent_map: list[int]
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    malformed = ["1:2:3:4", "x:5", "0:5", "abc", "-3"]
    with patch.object(platform_compat, "pid_liveness", side_effect=_dead()):
        dropped = _sweep(malformed)

    assert dropped == set(malformed)
    assert _records(caplog, logging.DEBUG, "malformed") == [
        "Orphan sweep: 5 malformed row(s) dropped"
    ]
    assert _records(caplog, logging.INFO, "already exited") == []
    assert parent_map == []


def test_session_root_sweep_logs_a_dead_root_and_a_malformed_summary(
    caplog: pytest.LogCaptureFixture,
    parent_map: list[int],
    session_pid_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    dead_row = f"{_DEAD_GW}:{_DEAD_ROOT}:TOKEN"
    malformed = ["1:2:3:4", "0:7"]
    session_pid_file.write_text("\n".join([dead_row, *malformed]) + "\n", encoding="utf-8")

    with (
        patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_GW, _DEAD_ROOT)),
        patch.object(platform_compat, "retry_pending_windows_process_trees", return_value=[]),
        patch.object(platform_compat, "windows_tree_cleanup_pending", return_value=False),
    ):
        assert session_pid.cleanup_orphaned_session_roots() == 0

    assert session_pid_file.read_text(encoding="utf-8").split() == []
    assert _records(caplog, logging.INFO, "already exited") == [
        f"Orphan sweep: tracked root pid={_DEAD_ROOT} already exited; row pruned "
        f"(owner gateway pid={_DEAD_GW}, live_descendants=2)"
    ]
    assert _records(caplog, logging.DEBUG, "malformed") == [
        "Orphan sweep: 2 malformed row(s) dropped"
    ]


_KEPT = (
    f"Orphan sweep: tracked root pid={_DEAD_ROOT} already exited but its tree may still "
    f"run; row kept, nothing ended (owner gateway pid={_DEAD_GW}, possible children=%s)"
)


@pytest.fixture()
def windows(monkeypatch: pytest.MonkeyPatch) -> dict[int, str | None]:
    """Run the sweep as Windows does, with a settable creation time per pid."""
    starts: dict[int, str | None] = {}
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "process_start_time", lambda pid: starts.get(pid))
    return starts


@pytest.mark.parametrize(
    ("child_start", "kept"),
    [("200", True), ("100", True), (None, True), ("50", False)],
    ids=["after-root", "same-time", "unreadable", "before-root"],
)
def test_on_windows_a_dead_root_row_stays_while_a_child_may_postdate_it(
    caplog: pytest.LogCaptureFixture,
    parent_map: list[int],
    windows: dict[int, str | None],
    child_start: str | None,
    kept: bool,
) -> None:
    windows[5001] = child_start
    caplog.set_level(logging.INFO, logger=_LOGGER)
    row = f"{_DEAD_GW}:{_DEAD_ROOT}:100"
    with (
        patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT)),
        patch.object(platform_compat, "kill_process_tree") as kill_tree,
        patch.object(platform_compat, "kill_pid") as kill_pid,
    ):
        dropped = _sweep([row])

    kept_lines = _records(caplog, logging.WARNING, "row kept")
    pruned_lines = _records(caplog, logging.INFO, "row pruned")
    if kept:
        assert dropped == set()
        assert kept_lines == [_KEPT % "5001"]
        assert pruned_lines == []
    else:
        assert dropped == {row}
        assert kept_lines == []
        assert len(pruned_lines) == 1
    assert not kill_tree.called and not kill_pid.called
    assert len(parent_map) == 1


@pytest.mark.parametrize("failure", ["raises", "empty"])
def test_on_windows_an_unreadable_process_table_keeps_the_row(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    windows: dict[int, str | None],
    failure: str,
) -> None:
    def snapshot() -> dict[int, int]:
        if failure == "raises":
            raise OSError("snapshot failed")
        return {}

    monkeypatch.setattr(platform_compat, "_windows_process_parent_map", snapshot)
    caplog.set_level(logging.INFO, logger=_LOGGER)
    row = f"{_DEAD_GW}:{_DEAD_ROOT}:100"
    with patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT)):
        assert _sweep([row]) == set()
    assert _records(caplog, logging.WARNING, "row kept") == [_KEPT % "unknown"]


def test_on_windows_a_tokenless_or_own_gateway_dead_row_is_still_pruned(
    caplog: pytest.LogCaptureFixture, parent_map: list[int], windows: dict[int, str | None]
) -> None:
    windows[5001] = "200"
    caplog.set_level(logging.INFO, logger=_LOGGER)
    own_row = f"{_DEAD_GW}:{_DEAD_ROOT}:100"
    with patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_ROOT)):
        assert _sweep([f"{_DEAD_GW}:{_DEAD_ROOT}"]) == {f"{_DEAD_GW}:{_DEAD_ROOT}"}
        _, dropped, _ = session_pid._sweep_pid_entries(
            [own_row],
            should_skip_tagged=lambda _gw, _pid: False,
            should_skip_bare=lambda _pid: True,
            dry_run=True,
        )
    assert dropped == {own_row}
    assert _records(caplog, logging.WARNING, "row kept") == []


def test_on_windows_the_session_root_sweep_keeps_the_row_at_debug_only(
    caplog: pytest.LogCaptureFixture,
    parent_map: list[int],
    windows: dict[int, str | None],
    session_pid_file: Path,
) -> None:
    windows[5001] = "200"
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    row = f"{_DEAD_GW}:{_DEAD_ROOT}:100"
    session_pid_file.write_text(row + "\n", encoding="utf-8")

    with (
        patch.object(platform_compat, "pid_liveness", side_effect=_dead(_DEAD_GW, _DEAD_ROOT)),
        patch.object(platform_compat, "retry_pending_windows_process_trees", return_value=[]),
        patch.object(platform_compat, "windows_tree_cleanup_pending", return_value=False),
    ):
        assert session_pid.cleanup_orphaned_session_roots() == 0

    assert session_pid_file.read_text(encoding="utf-8").split() == [row]
    assert _records(caplog, logging.DEBUG, "row kept") == [_KEPT % "5001"]
    assert [r for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.WARNING] == []


def test_the_windows_orphan_scan_says_once_per_process_that_it_was_skipped(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_pid, "_orphan_scan_skip_logged", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    caplog.set_level(logging.INFO, logger=_LOGGER)

    assert session_pid._our_orphan_pids() == []
    assert session_pid._our_orphan_pids() == []

    assert _records(caplog, logging.INFO, "orphan scan skipped") == [
        "orphan scan skipped: not supported on this platform"
    ]


#: The Windows dead-parent arm's table: a child of the dead root and its own child.
_ARM_CHILD, _ARM_GRANDCHILD = 5001, 5002
_ARM_ROWS = [f"{_ARM_GRANDCHILD}:{_DEAD_ROOT}:300", f"{_ARM_CHILD}:{_DEAD_ROOT}:200"]


@pytest.fixture()
def windows_arm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """``_cleanup_orphaned_mcp_servers`` as Windows runs it, with every kernel call faked."""
    path = tmp_path / "kiro_pids.txt"
    path.write_text("\n".join(_ARM_ROWS) + "\n", encoding="utf-8")
    state = SimpleNamespace(
        path=path,
        tokens={_ARM_CHILD: "200", _ARM_GRANDCHILD: "300"},
        dead={_DEAD_ROOT},
        table={_ARM_CHILD: _DEAD_ROOT, _ARM_GRANDCHILD: _ARM_CHILD},
        opened=[],
        kill=MagicMock(),
    )

    def table() -> dict[int, int]:
        if state.table is None:
            raise OSError("snapshot failed")
        return dict(state.table)

    def open_handle(pid: int, token: str) -> int:
        state.opened.append(pid)
        return pid

    monkeypatch.setattr("kiro_crew.session_pid._pid_file_path", lambda: path)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: pid not in state.dead)
    monkeypatch.setattr(platform_compat, "_windows_process_parent_map", table)
    monkeypatch.setattr(session_pid, "_pid_start_token", lambda pid: state.tokens.get(pid))
    monkeypatch.setattr(platform_compat, "open_process_termination_handle", open_handle)
    monkeypatch.setattr(platform_compat, "terminate_process_handle", lambda _h: True)
    monkeypatch.setattr(platform_compat, "close_process_handle", lambda _h: None)
    monkeypatch.setattr("kiro_crew.pod._windows_job.wait_identity", lambda _h, timeout: True)
    monkeypatch.setattr(platform_compat, "kill_pid", state.kill)
    return state


def _arm_rows(state: SimpleNamespace) -> list[str]:
    return state.path.read_text(encoding="utf-8").splitlines()


def test_on_windows_recorded_children_of_a_dead_root_are_ended_by_exact_handle(
    windows_arm: SimpleNamespace,
) -> None:
    assert session_pid._cleanup_orphaned_mcp_servers() == 2

    assert windows_arm.opened == [_ARM_CHILD, _ARM_GRANDCHILD]
    assert _arm_rows(windows_arm) == []
    windows_arm.kill.assert_not_called()


def test_on_windows_a_grandchild_is_ended_after_a_live_root_pass_pruned_its_exited_parent(
    windows_arm: SimpleNamespace,
) -> None:
    windows_arm.dead = {_ARM_CHILD}
    windows_arm.tokens[_DEAD_ROOT] = "100"
    windows_arm.table = {_ARM_GRANDCHILD: _ARM_CHILD}

    assert session_pid._cleanup_orphaned_mcp_servers() == 0
    assert _arm_rows(windows_arm) == [_ARM_ROWS[0]]

    windows_arm.dead.add(_DEAD_ROOT)
    assert session_pid._cleanup_orphaned_mcp_servers() == 1

    assert windows_arm.opened == [_ARM_GRANDCHILD]
    assert _arm_rows(windows_arm) == []
    windows_arm.kill.assert_not_called()


@pytest.mark.parametrize("holder", ["150", "350"], ids=["older-holder", "later-holder"])
def test_on_windows_a_reused_parent_pid_is_gone_only_when_its_holder_is_later(
    windows_arm: SimpleNamespace, holder: str
) -> None:
    windows_arm.dead = set()
    windows_arm.tokens[_DEAD_ROOT] = holder

    ended = session_pid._cleanup_orphaned_mcp_servers()

    assert ended == (2 if holder == "350" else 0)
    assert _arm_rows(windows_arm) == ([] if holder == "350" else _ARM_ROWS)


@pytest.mark.parametrize("unknown", ["token-less", "unreadable-identity", "unreadable-table"])
def test_on_windows_an_unproven_row_is_kept_and_nothing_is_signalled(
    windows_arm: SimpleNamespace, unknown: str
) -> None:
    rows = [f"{_ARM_CHILD}:{_DEAD_ROOT}"] if unknown == "token-less" else _ARM_ROWS
    windows_arm.path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    if unknown == "unreadable-identity":
        windows_arm.tokens = {}
    if unknown == "unreadable-table":
        windows_arm.table = None

    assert session_pid._cleanup_orphaned_mcp_servers() == 0

    assert windows_arm.opened == []
    assert _arm_rows(windows_arm) == rows
    windows_arm.kill.assert_not_called()


@pytest.mark.parametrize("holder", ["150", "999"], ids=["may-be-its-parent", "later"])
def test_on_windows_a_reused_child_pid_is_pruned_unsignalled_and_vetoes_only_as_a_parent(
    windows_arm: SimpleNamespace, holder: str
) -> None:
    windows_arm.tokens[_ARM_CHILD] = holder

    ended = session_pid._cleanup_orphaned_mcp_servers()

    assert _ARM_CHILD not in windows_arm.opened
    if holder == "150":
        assert ended == 0 and _arm_rows(windows_arm) == [_ARM_ROWS[0]]
    else:
        assert ended == 1 and _arm_rows(windows_arm) == []
    windows_arm.kill.assert_not_called()
