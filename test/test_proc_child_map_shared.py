"""Measuring callers share one ``/proc`` walk inside a short window.

The RSS watchdog, the memory guard, the MCP footprint and the dashboard's session
memory each walked every ``/proc/<pid>/stat`` on their own, so a host with 1161
processes paid one full walk per caller per tick; in a 2000-session run that
walk was on a busy thread in 5 of 13 event-loop stalls. A caller that only
measures asks ``proc_walk_shared`` and takes a walk made that recently. A kill path
asks ``proc_child_map`` and always walks.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew import proc_walk_shared as pt


def _proc(root: Path, pid: int, ppid: int) -> None:
    (root / str(pid)).mkdir()
    (root / str(pid) / "stat").write_bytes(f"{pid} (x) S {ppid} {pid} {pid} 0".encode())


def test_a_measuring_caller_takes_a_recent_walk(tmp_path, monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr(pt, "_clock", lambda: now[0])
    monkeypatch.setattr(pt, "_RECENT", {})
    _proc(tmp_path, 10, 1)
    first = pt.measured_child_map(proc_root=tmp_path, max_age_s=2.0)
    assert first == {1: [10]}
    _proc(tmp_path, 11, 10)
    assert pt.measured_child_map(proc_root=tmp_path, max_age_s=2.0) == {1: [10]}
    # A kill path never takes a remembered walk.
    assert platform_compat.proc_child_map(proc_root=tmp_path) == {1: [10], 10: [11]}
    now[0] += 2.5
    assert pt.measured_child_map(proc_root=tmp_path, max_age_s=2.0) == {1: [10], 10: [11]}


def test_a_shared_walk_is_not_changed_by_its_reader(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pt, "_clock", lambda: 5.0)
    monkeypatch.setattr(pt, "_RECENT", {})
    _proc(tmp_path, 10, 1)
    got = pt.measured_child_map(proc_root=tmp_path, max_age_s=2.0)
    assert got is not None
    got[1].append(99)
    assert pt.measured_child_map(proc_root=tmp_path, max_age_s=2.0) == {1: [10]}


def test_the_footprint_probe_finds_the_stub_it_just_started(monkeypatch) -> None:
    """A measuring walk made before the probe started cannot name the probe's stub."""
    from kiro_crew.mcp_gateway import STUB_MODULE, footprint, footprint_probe

    tree: dict[int, list[int]] = {1: [7]}

    def walk(**_kw: object) -> dict[int, list[int]]:
        return {k: list(v) for k, v in tree.items()}

    monkeypatch.setattr(pt, "_clock", lambda: 50.0)
    monkeypatch.setattr(pt, "_RECENT", {})
    monkeypatch.setattr(platform_compat, "proc_child_map", walk)
    # The launcher (500) carries the stub's argv too; the stub (502) is deepest.
    argv = {500: ["launcher", STUB_MODULE], 501: ["helper"], 502: ["python", STUB_MODULE]}
    monkeypatch.setattr(footprint, "_argv", lambda pid, _root: argv.get(pid, []))
    assert pt.measured_child_map() == {1: [7]}
    tree.update({500: [501], 501: [502]})
    assert footprint_probe._stub_pid(500) == 502


def _three_measuring_callers():
    from kiro_crew import session_pid_rss
    from kiro_crew.dashboard import session_memory
    from kiro_crew.dashboard.handlers import session_memory_scope

    return (
        lambda: session_pid_rss._build_child_map(session_members=True),
        session_memory_scope._session_child_map,
        session_memory._host_children,
    )


def test_off_every_measuring_caller_walks_fresh(monkeypatch) -> None:
    """With the runtime fabric off each call walks ``/proc`` itself, as on main."""
    from kiro_crew.dashboard import session_memory

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(pt, "_clock", lambda: 5.0)
    monkeypatch.setattr(pt, "_RECENT", {})
    monkeypatch.setattr(session_memory.sys, "platform", "linux")
    walks: list[dict[str, object]] = []

    def walk(**kw: object) -> dict[int, list[int]]:
        walks.append(kw)
        return {1: [len(walks)]}

    monkeypatch.setattr(platform_compat, "proc_child_map", walk)
    monkeypatch.setattr(session_memory, "proc_child_map", walk)
    for call in _three_measuring_callers():
        before = len(walks)
        assert call() == {1: [before + 1]}
        assert call() == {1: [before + 2]}
    assert pt._RECENT == {}


def test_on_the_measuring_callers_share_a_recent_walk(monkeypatch) -> None:
    from kiro_crew.dashboard import session_memory

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setattr(pt, "_clock", lambda: 5.0)
    monkeypatch.setattr(pt, "_RECENT", {})
    monkeypatch.setattr(session_memory.sys, "platform", "linux")
    walks: list[int] = []

    def walk(**_kw: object) -> dict[int, list[int]]:
        walks.append(1)
        return {1: [len(walks)]}

    monkeypatch.setattr(platform_compat, "proc_child_map", walk)
    monkeypatch.setattr(session_memory, "proc_child_map", walk)
    for call in _three_measuring_callers():
        first = call()
        assert call() == first
