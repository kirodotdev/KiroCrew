"""The diagnostics pickers find kiro-cli logs in the Windows ``kiro-log/logs/`` layout.

kiro-cli on Windows writes ``kiro-chat.log``, ``mcp.log`` and ``lsp.log`` under
``<TEMP>/kiro-log/logs/``, one level below the flat ``kiro-log/`` layout Linux
and macOS use, and Windows sets ``TEMP``/``TMP`` rather than ``TMPDIR``. kiro-cli
3.x also writes each process's logs to ``<kiro home>/logs/<stamp>-<pid>/``. The
pickers are pure path logic, so every case runs on every OS.
"""

from __future__ import annotations

import os
import shutil
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from conftest import make_dir_link
from kiro_crew import (
    agent_scratch,
    diagnostics,
    diagnostics_kiro_home_logs,
    platform_compat,
    release_channel,
)
from kiro_crew.acp import runtime_process_tree
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.config.paths import config_dir, kiro_home
from kiro_crew.testing.ids import unallocatable_pids

_NESTED = ("kiro-log", "logs")
_FOLDER = "20261114T000000000-1234"


def _write(path: Path, body: str = "kiro-cli trace line\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _windows_env(monkeypatch, temp: Path) -> None:
    """A Windows-shaped environment: ``TEMP``/``TMP`` set, ``TMPDIR`` unset.

    The Kiro home is a path beside ``temp`` that holds nothing until a case writes
    there, so the host's own kiro-cli 3.x logs under ``~/.kiro/logs`` never feed a case.
    """
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "KIRO_CHAT_LOG_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setenv("KIRO_HOME", str(temp.parent / "kiro-home"))
    # Keep the env-driven candidates real, but drop the fixed /tmp/kiro-log one so
    # a kiro-cli running on the test host never feeds its own logs into a case.
    host_tmp = Path("/tmp") / "kiro-log"
    real_dirs = diagnostics._kiro_log_dirs
    monkeypatch.setattr(
        diagnostics, "_kiro_log_dirs", lambda: [d for d in real_dirs() if d != host_tmp]
    )


def _isolate_bundle(monkeypatch, home: Path) -> None:
    """Point ``collect_bundle`` at a temp home, keeping the real log pickers."""
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("kiro_crew.diagnostics.config_dir", lambda: home)
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: home)
    monkeypatch.setattr(diagnostics.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(diagnostics, "_macos_crash_reports", lambda: [])
    # memory.txt reads the real /proc and the real process family; keep it off the host.
    monkeypatch.setattr("kiro_crew.diag.memory_snapshot.render", lambda *a, **k: "")
    monkeypatch.setattr(diagnostics, "_kiro_cli_version", lambda: "kiro-cli 2.37.1")
    monkeypatch.setattr(release_channel, "distribution_version", lambda: None, raising=False)
    monkeypatch.setattr(release_channel, "recorded_channel", lambda: None, raising=False)


def _home_log(folder: str, name: str, body: str, mtime: int = 1_700_000_000) -> Path:
    """A log in kiro-cli 3.x's per-process folder under the pinned Kiro home."""
    log = _write(kiro_home() / "logs" / folder / name, body)
    os.utime(log, (mtime, mtime))
    return log


def test_host_chat_log_is_found_under_temp_logs(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    log = _write(temp.joinpath(*_NESTED, "kiro-chat.log"))

    assert diagnostics._kiro_cli_chat_log() == log


def test_flat_layout_wins_over_nested(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    flat = _write(temp / "kiro-log" / "kiro-chat.log")
    _write(temp.joinpath(*_NESTED, "kiro-chat.log"))

    assert diagnostics._kiro_cli_chat_log() == flat


def test_linked_logs_level_is_never_walked(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    off_tree = tmp_path / "off-tree"
    _write(off_tree / "kiro-chat.log", "OFFTREE\n")
    _write(off_tree / "mcp.log", "OFFTREE\n")
    (temp / "kiro-log").mkdir(parents=True)
    make_dir_link(temp.joinpath(*_NESTED), off_tree)

    assert diagnostics._kiro_log_levels(temp / "kiro-log") == [temp / "kiro-log"]
    # With the host /tmp candidate removed, the linked level is the only place a
    # log exists, so any picker that walked it would return a path.
    assert diagnostics._kiro_cli_chat_log() is None
    assert diagnostics._kiro_cli_extra_logs() == []
    assert "OFFTREE" not in diagnostics.read_kiro_cli_logs()


def test_linked_scratch_logs_level_is_never_walked(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _windows_env(monkeypatch, tmp_path / "temp")
    _isolate_bundle(monkeypatch, home)
    root = agent_scratch.scratch_root()
    off_tree = tmp_path / "off-tree"
    _write(off_tree / "kiro-chat.log", "OFFTREEscratch\n")
    (root / "agent-x" / "kiro-log").mkdir(parents=True)
    make_dir_link(root.joinpath("agent-x", *_NESTED), off_tree)

    assert diagnostics._scratch_kiro_chat_logs() == []
    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")
    with zipfile.ZipFile(r.zip_path) as z:
        assert not [n for n in z.namelist() if n.startswith("kiro-chat/")]
        assert b"OFFTREE" not in b"".join(z.read(n) for n in z.namelist())


def test_one_level_wins_for_mcp_and_lsp(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    flat_mcp = _write(temp / "kiro-log" / "mcp.log", "flat mcp\n")
    _write(temp.joinpath(*_NESTED, "lsp.log"), "nested lsp\n")
    _write(tmp_path / "second" / "kiro-log" / "mcp.log", "second base mcp\n")
    monkeypatch.setenv("TMP", str(tmp_path / "second"))

    assert diagnostics._kiro_cli_extra_logs() == [flat_mcp]


@pytest.mark.parametrize("windows, probed", [(True, False), (False, True)])
def test_fixed_tmp_candidate_is_probed_off_windows_only(tmp_path, monkeypatch, windows, probed):
    temp = tmp_path / "temp"
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "KIRO_CHAT_LOG_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    # Every candidate counts as present, so the list is what gets probed whatever
    # the test host's /tmp holds.
    monkeypatch.setattr(diagnostics, "_usable_dir", lambda p: True)

    dirs = diagnostics._kiro_log_dirs()

    assert temp / "kiro-log" in dirs
    assert (Path("/tmp") / "kiro-log" in dirs) is probed


def test_nested_chat_log_never_reaches_the_protocol_log_reader(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _write(temp.joinpath(*_NESTED, "kiro-chat.log"), "PRIVATEconversation\n")
    _write(temp.joinpath(*_NESTED, "mcp.log"), "initialize ok\n")

    out = diagnostics.read_kiro_cli_logs()
    assert "=== mcp.log" in out
    assert "PRIVATEconversation" not in out


def test_nested_mcp_log_reaches_the_protocol_log_reader(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _write(temp.joinpath(*_NESTED, "mcp.log"), "initialize ok\n")

    assert diagnostics._kiro_cli_extra_logs() == [temp.joinpath(*_NESTED, "mcp.log")]
    assert "=== mcp.log" in diagnostics.read_kiro_cli_logs()


def test_bundle_carries_nested_host_and_scratch_chat_logs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _isolate_bundle(monkeypatch, home)
    _write(temp.joinpath(*_NESTED, "kiro-chat.log"), "host log line\n")
    root = agent_scratch.scratch_root()
    _write(root.joinpath("agent-w", *_NESTED, "kiro-chat.log"), "scratch log line\n")

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")

    with zipfile.ZipFile(r.zip_path) as z:
        names = z.namelist()
        assert "kiro-chat.log" in names
        assert "kiro-chat/agent-w.log" in names
        assert "host log line" in z.read("kiro-chat.log").decode()
        assert "scratch log line" in z.read("kiro-chat/agent-w.log").decode()


def test_scratch_member_name_is_the_scratch_dir_for_both_layouts(tmp_path):
    flat = tmp_path / "agent-a" / "kiro-log" / "kiro-chat.log"
    nested = tmp_path.joinpath("agent-b", *_NESTED, "kiro-chat.log")
    named_logs = tmp_path / "logs" / "kiro-log" / "kiro-chat.log"

    assert diagnostics._scratch_log_dir_name(flat) == "agent-a"
    assert diagnostics._scratch_log_dir_name(nested) == "agent-b"
    assert diagnostics._scratch_log_dir_name(named_logs) == "logs"


def test_kiro_home_mcp_log_reaches_the_reader_and_the_bundle(tmp_path, monkeypatch):
    """The report's harness: marker A in the ``kiro-log`` copy, marker B in the home one."""
    temp = tmp_path / "temp"
    _windows_env(monkeypatch, temp)
    _isolate_bundle(monkeypatch, tmp_path / "home")
    _write(temp.joinpath(*_NESTED, "mcp.log"), "marker A\n")
    _home_log(_FOLDER, "mcp.log", "marker B\n")
    _home_log(_FOLDER, "kiro.log", "PRIVATEagentlog\n")

    out = diagnostics.read_kiro_cli_logs()
    assert "=== mcp.log" in out and "marker A" in out
    assert f"=== {_FOLDER}/mcp.log" in out and "marker B" in out
    assert "PRIVATEagentlog" not in out

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")
    with zipfile.ZipFile(r.zip_path) as z:
        assert "marker A" in z.read("kiro-cli-mcp.log").decode()
        assert "marker B" in z.read(f"kiro-cli-mcp/{_FOLDER}.log").decode()
        assert b"PRIVATEagentlog" not in b"".join(z.read(n) for n in z.namelist())


def test_only_the_three_newest_kiro_home_folders_are_read(tmp_path, monkeypatch):
    _windows_env(monkeypatch, tmp_path / "temp")
    logs = [_home_log(f"f{i}", "mcp.log", f"run {i}\n", 1_700_000_000 + i) for i in range(4)]
    _home_log("f9-empty", "mcp.log", "")
    off_tree = tmp_path / "off-tree"
    _write(off_tree / "mcp.log", "OFFTREE\n")
    make_dir_link(kiro_home() / "logs" / "f9-linked", off_tree)

    assert diagnostics._kiro_cli_extra_logs() == [logs[3], logs[2], logs[1]]
    assert "OFFTREE" not in diagnostics.read_kiro_cli_logs()


def test_a_linked_kiro_home_logs_root_is_never_walked(tmp_path, monkeypatch):
    _windows_env(monkeypatch, tmp_path / "temp")
    off_tree = tmp_path / "off-tree"
    _write(off_tree / _FOLDER / "mcp.log", "OFFTREE\n")
    kiro_home().mkdir(parents=True)
    make_dir_link(kiro_home() / "logs", off_tree)

    assert diagnostics._kiro_cli_extra_logs() == []
    out = diagnostics.read_kiro_cli_logs()
    assert "OFFTREE" not in out
    assert "No kiro-cli protocol logs found" in out and "~/.kiro/logs/" in out


def test_the_refused_chat_log_override_is_the_one_the_picker_skips(tmp_path, monkeypatch):
    """`refused_chat_log_override` names exactly the override the chat-log picker refuses."""
    netrc = Path.home() / ".netrc"
    monkeypatch.setenv("KIRO_CHAT_LOG_FILE", str(netrc))
    # Only the refusal may make the picker answer None, not a missing file.
    monkeypatch.setattr(diagnostics, "_usable_log", lambda p: True)
    assert diagnostics.refused_chat_log_override() == netrc
    assert diagnostics._kiro_cli_chat_log() is None

    ordinary = tmp_path / "kiro-chat.log"
    monkeypatch.setenv("KIRO_CHAT_LOG_FILE", str(ordinary))
    assert diagnostics.refused_chat_log_override() is None
    assert diagnostics._kiro_cli_chat_log() == ordinary


async def _exit_observed(
    monkeypatch, tmp_path: Path, root: int, child: int | None = None, spawned_ago: float = 60
) -> AcpRuntime:
    """Run a written descendant pass of a runtime spawned *spawned_ago* seconds ago, each
    process's start id reading back as recorded, then the observed-exit path of its root;
    *child* is a recorded descendant. A live pid keeps the drain and untrack off the host."""
    monkeypatch.setattr(platform_compat, "terminate_windows_asyncio_tree", AsyncMock())
    monkeypatch.setattr(platform_compat, "pid_exists", lambda p: True)
    rt = AcpRuntime(work_dir=str(tmp_path))
    rt._process = SimpleNamespace(pid=root, returncode=0, wait=AsyncMock(return_value=0))
    rt._pid = root
    rt._spawn_wall = time.time() - spawned_ago
    rt._start_time = f"start-{root}"
    record = {} if child is None else {child: (f"start-{child}", "node")}
    ids = {root: rt._start_time, **{p: rec[0] for p, rec in record.items()}}
    written = runtime_process_tree.TreePass("written", record=record)
    with monkeypatch.context() as m:
        m.setattr(runtime_process_tree, "guarded_tree_pass", AsyncMock(return_value=written))
        m.setattr(platform_compat, "get_process_start_id", ids.get)
        await rt._snapshot_descendants()
    await rt._retire_tracking_after_exit()
    return rt


@pytest.mark.asyncio
async def test_an_exited_runtimes_mcp_log_outlives_its_folder(tmp_path, monkeypatch):
    """The report: the engine deletes an exited runtime's folder, and the kept copy is read.

    The folder is named for the runtime's descendant, not its root, and was last written
    25 hours ago by a runtime spawned 30 hours ago: the copy's day counts from the exit.
    An older folder whose process had the same number before this runtime spawned is not kept.
    """
    _windows_env(monkeypatch, tmp_path / "temp")
    _isolate_bundle(monkeypatch, tmp_path / "home")
    root, child = unallocatable_pids(2)
    folder, stale = f"20261114T000000000-{child}", f"20261113T000000000-{child}"
    now = int(time.time())
    _home_log(folder, "mcp.log", "marker C\n", now - 25 * 3600)
    _home_log(folder, "kiro.log", "PRIVATEagentlog\n", now - 25 * 3600)
    _home_log(stale, "mcp.log", "STALEmarker\n", now - 31 * 3600)
    await _exit_observed(monkeypatch, tmp_path, root, child=child, spawned_ago=30 * 3600)
    assert diagnostics.read_kiro_cli_logs().count(f"=== {folder}/mcp.log") == 1

    for name in (folder, stale):
        shutil.rmtree(kiro_home() / "logs" / name)
    out = diagnostics.read_kiro_cli_logs()
    assert f"=== {folder}/mcp.log" in out and "marker C" in out
    assert "STALEmarker" not in out
    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")
    with zipfile.ZipFile(r.zip_path) as z:
        assert "marker C" in z.read(f"kiro-cli-mcp/{folder}.log").decode()
        blob = b"".join(z.read(n) for n in z.namelist())
        assert b"PRIVATEagentlog" not in blob and b"STALEmarker" not in blob


@pytest.mark.asyncio
async def test_kept_copies_are_swept_by_age_then_by_size(tmp_path, monkeypatch):
    _windows_env(monkeypatch, tmp_path / "temp")
    monkeypatch.setattr(diagnostics_kiro_home_logs, "KEEP_MAX_BYTES", 25, raising=False)
    (root,) = unallocatable_pids(1)
    now = int(time.time())
    kept = config_dir() / "logs" / "exited-runtimes"
    for name, age in (("f-1", 25 * 3600), ("f-2", 300), ("f-3", 200)):
        log = _write(kept / name / "mcp.log", "x" * 10 + "\n")
        os.utime(log, (now - age, now - age))
    _home_log(f"f-{root}", "mcp.log", "y" * 10 + "\n", now)

    await _exit_observed(monkeypatch, tmp_path, root)

    # Newest first, 11 bytes each: f-2 would pass 25 bytes, and f-1 is past a day.
    assert sorted(p.name for p in kept.iterdir()) == ["f-3", f"f-{root}"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lines",
    # The 100-byte tail starts on a line and keeps all ten; or inside the long one, and keeps
    # the eight whole lines after it, each byte that is not UTF-8 unchanged.
    [b"x" * 9 + b"\n" + b"y" * 9 + b"\n" + (b"z" * 9 + b"\n") * 8, (b"\xe9" * 9 + b"\n") * 8],
    ids=["on-a-line", "not-utf8"],
)
async def test_a_kept_copy_holds_the_newest_per_log_cap_and_its_marker(
    tmp_path, monkeypatch, lines
):
    """A log longer than the cap keeps its newest whole lines within it, the tail reader's
    marker on top, as the live readers' tails do."""
    _windows_env(monkeypatch, tmp_path / "temp")
    monkeypatch.setattr(diagnostics_kiro_home_logs, "KEEP_LOG_BYTES", 100, raising=False)
    (root,) = unallocatable_pids(1)
    log = _home_log(f"f-{root}", "mcp.log", "", int(time.time()))
    log.write_bytes(b"a" * 200 + b"\n" + lines)

    await _exit_observed(monkeypatch, tmp_path, root)

    copy = config_dir() / "logs" / "exited-runtimes" / f"f-{root}" / "mcp.log"
    assert copy.is_file()
    data = copy.read_bytes()
    marker, _, kept = data.partition(b"\n")
    assert marker.startswith(b"...[truncated:") and len(marker) < 64
    assert kept == lines and len(data) < 100 + 64 and b"a" * 10 not in data


@pytest.mark.asyncio
async def test_a_log_that_fits_the_per_log_cap_is_copied_whole(tmp_path, monkeypatch):
    """A log of exactly the cap loses nothing, its opening line included."""
    _windows_env(monkeypatch, tmp_path / "temp")
    monkeypatch.setattr(diagnostics_kiro_home_logs, "KEEP_LOG_BYTES", 100, raising=False)
    (root,) = unallocatable_pids(1)
    body = b"first" + b"x" * 94 + b"\n"
    log = _home_log(f"f-{root}", "mcp.log", "", int(time.time()))
    log.write_bytes(body)

    await _exit_observed(monkeypatch, tmp_path, root)

    copy = config_dir() / "logs" / "exited-runtimes" / f"f-{root}" / "mcp.log"
    assert copy.is_file() and copy.read_bytes() == body


def test_an_expired_copy_is_not_read_before_the_next_sweep(tmp_path, monkeypatch):
    """The sweep runs only at a runtime exit, so a copy past a day stays on disk until one;
    neither reader returns it meanwhile."""
    _windows_env(monkeypatch, tmp_path / "temp")
    _isolate_bundle(monkeypatch, tmp_path / "home")
    now = int(time.time())
    kept = config_dir() / "logs" / "exited-runtimes"
    for name, age in (("f-old", 25 * 3600), ("f-new", 60)):
        log = _write(kept / name / "mcp.log", f"{name} marker\n")
        os.utime(log, (now - age, now - age))

    out = diagnostics.read_kiro_cli_logs()
    assert "f-new marker" in out and "f-old marker" not in out
    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")
    with zipfile.ZipFile(r.zip_path) as z:
        names = z.namelist()
    assert "kiro-cli-mcp/f-new.log" in names and "kiro-cli-mcp/f-old.log" not in names


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "linked", [("exited-runtimes",), ("exited-runtimes", "f-old")], ids=["root", "copy"]
)
async def test_a_link_in_the_copy_archive_is_never_written_or_swept_through(
    tmp_path, monkeypatch, linked
):
    """A link at the copy root or an expired copy, set after the checks, is never followed."""
    _windows_env(monkeypatch, tmp_path / "temp")
    (root,) = unallocatable_pids(1)
    elsewhere = tmp_path / "elsewhere"
    old = _write(elsewhere / "mcp.log", "z\n")
    os.utime(old, (time.time() - 25 * 3600,) * 2)
    link = config_dir().joinpath("logs", *linked)
    link.parent.mkdir(parents=True, exist_ok=True)
    make_dir_link(link, elsewhere)
    _home_log(f"f-{root}", "mcp.log", "z\n", int(time.time()))
    # Any by-path check passes, as it would before a swap; on a tree whose copy path has no
    # root check `_kept_root_is_linked`, there is none to patch (raising=False).
    monkeypatch.setattr(diagnostics, "_usable_dir", lambda p: True)
    monkeypatch.setattr(
        diagnostics_kiro_home_logs, "_kept_root_is_linked", lambda: False, raising=False
    )

    await _exit_observed(monkeypatch, tmp_path, root)

    assert [p.name for p in elsewhere.iterdir()] == ["mcp.log"]


@pytest.mark.asyncio
async def test_a_linked_logs_parent_is_never_written_swept_or_read(tmp_path, monkeypatch):
    _windows_env(monkeypatch, tmp_path / "temp")
    (root,) = unallocatable_pids(1)
    now = int(time.time())
    elsewhere = tmp_path / "elsewhere"
    for name, age in (("f-old", 25 * 3600), ("f-new", 60)):
        log = _write(elsewhere / "exited-runtimes" / name / "mcp.log", f"{name} marker\n")
        os.utime(log, (now - age, now - age))
    make_dir_link(config_dir() / "logs", elsewhere)
    live = _home_log(f"f-{root}", "mcp.log", "z\n", now)

    await _exit_observed(monkeypatch, tmp_path, root)

    assert sorted(p.name for p in (elsewhere / "exited-runtimes").iterdir()) == ["f-new", "f-old"]
    assert diagnostics_kiro_home_logs.protocol_logs(every_kept=True) == [live]


@pytest.mark.asyncio
async def test_a_log_the_sensitive_path_check_refuses_is_never_held_or_copied(
    tmp_path, monkeypatch
):
    """The live reader skips a log its sensitive-path check refuses, so no hold or copy of it
    is made for the reader to return once its folder is gone."""
    _windows_env(monkeypatch, tmp_path / "temp")
    (root,) = unallocatable_pids(1)
    live = _home_log(f"f-{root}", "mcp.log", "SENSITIVEmarker\n", int(time.time()))
    monkeypatch.setattr(diagnostics, "is_sensitive_path", lambda p, *a, **k: Path(p) == live)
    ids = {root: f"start-{root}"}
    monkeypatch.setattr(platform_compat, "get_process_start_id", ids.get)
    held: dict = {}

    diagnostics_kiro_home_logs.hold(held, ids, None)
    await _exit_observed(monkeypatch, tmp_path, root)

    assert held == {}
    assert not (config_dir() / "logs" / "exited-runtimes" / live.parent.name).exists()


def test_a_hold_reads_no_other_runtimes_folder_and_no_other_process(tmp_path, monkeypatch):
    """Every runtime's holds wait for one lock on the shared pool, so with hundreds of
    chats open, work that grows with the folders and processes there fills the pool."""
    _windows_env(monkeypatch, tmp_path / "temp")
    engine, child, *others = unallocatable_pids(6)
    now = int(time.time())
    own = _home_log(f"f-{engine}", "mcp.log", "", now)
    for name in ("no-pid", *(f"f-{pid}" for pid in others)):
        _home_log(name, "mcp.log", "x\n", now)
    root, looked, read = kiro_home() / "logs", set(), []
    usable_dir = diagnostics._usable_dir
    monkeypatch.setattr(diagnostics, "_usable_dir", lambda p: looked.add(p) or usable_dir(p))
    ids = {engine: "start-engine", child: "start-child"}
    monkeypatch.setattr(
        platform_compat, "get_process_start_id", lambda pid: read.append(pid) or ids.get(pid)
    )
    held: dict = {}
    try:
        diagnostics_kiro_home_logs.hold(held, ids, None)
        assert list(held) == [own.parent.name]
        assert looked == {root, own.parent} and read == [engine]

        # Held already: with no other process to look for, not even the root is listed.
        looked.clear()
        diagnostics_kiro_home_logs.hold(held, {engine: "start-engine"}, None)
        assert looked == set() and read == [engine]
    finally:
        for log in held.values():
            log.close()
