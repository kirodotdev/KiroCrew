"""The lean Linux tree readers give the stock readers' answer for every input.

``_direct_children``, ``_read_basename`` and ``_capture_child_records`` answer from
``os`` calls and one bytes read per file (``_lean_task_children``, ``_lean_basename``,
``_lean_start_id``) when every binding the stock reader reads is the real one. The
stock readers stay the oracle: replacing the facade ``Path`` or the facade
``get_process_start_id`` routes a call to them unchanged.

Each class test builds one input in a fixture process table, reads it with the stock
reader (the facade ``Path`` routed to the table, or ``get_process_start_identity``
with ``proc_root``) and with the lean reader (``_PROC_ROOT`` pointed at the table),
and requires the same value, or the same exception type.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import select
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import platform_compat
from kiro_crew import platform_compat_identity as identity
from kiro_crew import platform_compat_proctable as proctable
from kiro_crew.acp import client as client_facade
from kiro_crew.acp import fabric_runtime_process_tree as lean_mod
from kiro_crew.acp import runtime_process_tree as rpt

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the lean readers answer on Linux only"),
    # The lean readers are Runtime Fabric behaviour (row 4.84); off, main's readers run.
    pytest.mark.usefixtures("runtime_fabric_on"),
]

PID = 100


def _stat(comm: bytes = b"sh", *, ppid: bytes = b"1", start: bytes = b"5000") -> bytes:
    """A ``/proc/<pid>/stat`` line: ``state`` is token 0, ppid 1, start ticks 19."""
    fields = [b"S", ppid] + [b"0"] * 17 + [start] + [b"0"] * 30
    return b"%d (%s) " % (PID, comm) + b" ".join(fields) + b"\n"


def _build(root: Path, files: dict[str, bytes | None]) -> None:
    """Write *files* under *root*: bytes is a file, None a directory."""
    for rel, body in files.items():
        target = root / rel
        if body is None:
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)


def _route_stock(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Send the stock readers' ``/proc`` to *root*, the way the scale-budget walk does."""
    real_path = client_facade.Path

    def _path(arg: object, *rest: object) -> Path:
        text = str(arg)
        if text.startswith("/proc/"):
            return root / text[len("/proc/") :]
        return real_path(arg, *rest)

    monkeypatch.setattr(client_facade, "Path", _path)
    monkeypatch.setattr(client_facade, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(client_facade.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(rpt, "_CHILDREN_INTERFACE", True)
    monkeypatch.setattr(lean_mod, "_PROC_ROOT", str(root))


def _outcome(read, *args):
    try:
        return ("value", read(*args))
    except Exception as exc:  # the exception type is half of the stock answer
        return ("raises", type(exc))


def _stock_start_id(root: Path, pid: int) -> str | None:
    """``get_process_start_id``'s Linux branch over a fixture table."""
    found = identity.get_process_start_identity(pid, proc_root=root)
    return None if found is None else found.start_id


def _refuse(root: Path, rel: str) -> None:
    """Take every permission off *rel*; a root euid reads through it, so skip there."""
    if os.geteuid() == 0:
        pytest.skip("root reads a file with no permission bits")
    (root / rel).chmod(0)


# ── The odd inputs, one list per reader ──

CHILDREN_CASES: dict[str, dict[str, bytes | None]] = {
    "missing pid": {},
    "task dir is a file": {f"{PID}/task": b""},
    "empty file (leaf or zombie)": {f"{PID}/task/{PID}/children": b""},
    "newline only": {f"{PID}/task/{PID}/children": b"\n"},
    "two tasks, a pid in both": {
        f"{PID}/task/{PID}/children": b"200 300 ",
        f"{PID}/task/{PID + 1}/children": b"300 400",
    },
    "vanished task": {f"{PID}/task/{PID}/children": b"200", f"{PID}/task/{PID + 1}": None},
    "children is a directory": {f"{PID}/task/{PID}/children": None},
    "every ASCII separator": {f"{PID}/task/{PID}/children": b"200\t300\r400\x0b500\x0c600\x1c7"},
    "non-digit tokens": {f"{PID}/task/{PID}/children": b"abc 12 -3 +4 1.5 0x10 007"},
    "a 30-digit token": {f"{PID}/task/{PID}/children": b"9" * 30},
    "non-UTF-8 bytes": {f"{PID}/task/{PID}/children": b"12 \xff 13"},
    "a non-ASCII digit": {f"{PID}/task/{PID}/children": "12 \u0663".encode()},
}

BASENAME_CASES: dict[str, dict[str, bytes | None]] = {
    "missing pid": {},
    "missing cmdline": {f"{PID}": None},
    "empty (zombie or kernel thread)": {f"{PID}/cmdline": b""},
    "argv": {f"{PID}/cmdline": b"/usr/bin/python3\x00-c\x00pass\x00"},
    "no NUL, no slash": {f"{PID}/cmdline": b"sleep"},
    "trailing slash": {f"{PID}/cmdline": b"/a/b/\x00x"},
    "only NULs": {f"{PID}/cmdline": b"\x00\x00"},
    "spaces and a newline": {f"{PID}/cmdline": b"/a b/c\nd e\x00x"},
    "non-UTF-8 bytes": {f"{PID}/cmdline": b"/opt/\xff\xfe/n\xe9\x00"},
    "cmdline is a directory": {f"{PID}/cmdline": None},
}

START_ID_CASES: dict[str, dict[str, bytes | None]] = {
    "missing pid": {},
    "missing stat": {f"{PID}": None},
    "empty": {f"{PID}/stat": b""},
    "no closing paren": {f"{PID}/stat": b"100 (sh S 1 0 0"},
    "short line": {f"{PID}/stat": b"100 (sh) S 1 2"},
    "comm holding )": {f"{PID}/stat": _stat(b"a) b")},
    "comm holding ) then numbers": {f"{PID}/stat": _stat(b"x) 9 9 9")},
    "comm holding (": {f"{PID}/stat": _stat(b"(a(")},
    "comm holding spaces": {f"{PID}/stat": _stat(b"a b  c")},
    "comm holding a newline": {f"{PID}/stat": _stat(b"a\nb")},
    "non-UTF-8 comm": {f"{PID}/stat": _stat(b"\xff\xfe\xe9")},
    "zombie": {f"{PID}/stat": _stat().replace(b") S ", b") Z ")},
    "ppid negative": {f"{PID}/stat": _stat(ppid=b"-1")},
    "ppid not a number": {f"{PID}/stat": _stat(ppid=b"x")},
    "start not a number": {f"{PID}/stat": _stat(start=b"12a")},
    "start a non-ASCII digit": {f"{PID}/stat": _stat(start="\u0663".encode())},
    "start 20 digits": {f"{PID}/stat": _stat(start=b"9" * 20)},
    "start 21 digits": {f"{PID}/stat": _stat(start=b"9" * 21)},
    "start with leading zeros": {f"{PID}/stat": _stat(start=b"0004500")},
    "stat is a directory": {f"{PID}/stat": None},
}


@pytest.mark.parametrize("case", sorted(CHILDREN_CASES))
def test_children_lean_equals_stock(case, tmp_path, monkeypatch):
    _build(tmp_path, CHILDREN_CASES[case])
    _route_stock(monkeypatch, tmp_path)
    lean = _outcome(lean_mod._lean_task_children, PID)
    assert lean == _outcome(rpt._direct_children, PID), case


@pytest.mark.parametrize("case", sorted(BASENAME_CASES))
def test_basename_lean_equals_stock(case, tmp_path, monkeypatch):
    _build(tmp_path, BASENAME_CASES[case])
    _route_stock(monkeypatch, tmp_path)
    lean = _outcome(lean_mod._lean_basename, PID)
    assert lean == _outcome(rpt._read_basename, PID), case


@pytest.mark.parametrize("case", sorted(START_ID_CASES))
def test_start_id_lean_equals_stock(case, tmp_path, monkeypatch):
    _build(tmp_path, START_ID_CASES[case])
    monkeypatch.setattr(lean_mod, "_PROC_ROOT", str(tmp_path))
    lean = _outcome(lean_mod._lean_start_id, PID)
    assert lean == _outcome(_stock_start_id, tmp_path, PID), case


@pytest.mark.parametrize("pid", [0, -1])
def test_start_id_of_a_non_positive_pid_is_none_like_stock(pid, tmp_path, monkeypatch):
    _build(tmp_path, {f"{pid}/stat": _stat()})
    monkeypatch.setattr(lean_mod, "_PROC_ROOT", str(tmp_path))
    assert lean_mod._lean_start_id(pid) is None
    assert _stock_start_id(tmp_path, pid) is None


@pytest.mark.parametrize(
    ("reader", "files", "refused"),
    [
        ("children", {f"{PID}/task/{PID}/children": b"200"}, f"{PID}/task/{PID}/children"),
        ("children", {f"{PID}/task/{PID}/children": b"200"}, f"{PID}/task"),
        ("basename", {f"{PID}/cmdline": b"/bin/sh\x00"}, f"{PID}/cmdline"),
        ("start id", {f"{PID}/stat": _stat()}, f"{PID}/stat"),
    ],
)
def test_permission_refused_reads_like_stock(reader, files, refused, tmp_path, monkeypatch):
    _build(tmp_path, files)
    _route_stock(monkeypatch, tmp_path)
    _refuse(tmp_path, refused)
    try:
        if reader == "children":
            pair = (
                _outcome(lean_mod._lean_task_children, PID),
                _outcome(rpt._direct_children, PID),
            )
        elif reader == "basename":
            pair = (_outcome(lean_mod._lean_basename, PID), _outcome(rpt._read_basename, PID))
        else:
            pair = (
                _outcome(lean_mod._lean_start_id, PID),
                _outcome(_stock_start_id, tmp_path, PID),
            )
    finally:
        (tmp_path / refused).chmod(0o755)
    assert pair[0] == pair[1]


def test_the_odd_inputs_are_not_all_one_answer(tmp_path, monkeypatch):
    """The class lists reach both answers of each reader, so an equal pair means something."""
    values = {}
    for name, cases, read in (
        ("children", CHILDREN_CASES, lean_mod._lean_task_children),
        ("basename", BASENAME_CASES, lean_mod._lean_basename),
        ("start", START_ID_CASES, lean_mod._lean_start_id),
    ):
        seen = set()
        for case, files in cases.items():
            root = tmp_path / name / str(len(seen)) / case.replace(" ", "_")
            root.mkdir(parents=True)
            _build(root, files)
            monkeypatch.setattr(lean_mod, "_PROC_ROOT", str(root))
            outcome = _outcome(read, PID)
            seen.add(repr(outcome))
        values[name] = seen
    assert len(values["children"]) >= 5
    assert len(values["basename"]) >= 5
    assert {repr(("value", None)), repr(("value", "5000")), repr(("value", "4500"))} <= values[
        "start"
    ]


def test_files_longer_than_one_read_give_the_same_answer(tmp_path, monkeypatch):
    """A children file several pages long and a cmdline past one read: no pid or name is cut.

    A fixture table, not a real parent with ~2,000 children: a regular file and a ``/proc``
    file both end in ``FileIO.readall``, which reads to EOF, and forking that many processes
    is too heavy for the suite. The work-orphan sweep signals every pid the walk returns.
    """
    pids = list(range(1_000_000, 1_002_000))
    argv0 = b"/" + b"d" * 70_000 + b"/long-name"
    _build(
        tmp_path,
        {
            f"{PID}/task/{PID}/children": " ".join(map(str, pids)).encode(),
            f"{PID}/cmdline": argv0 + b"\x00" + b"a" * 70_000 + b"\x00",
        },
    )
    _route_stock(monkeypatch, tmp_path)
    assert (tmp_path / f"{PID}/task/{PID}/children").stat().st_size > 3 * 4096
    assert lean_mod._lean_task_children(PID) == rpt._direct_children(PID) == pids
    assert lean_mod._lean_basename(PID) == rpt._read_basename(PID) == b"long-name"


def test_a_task_set_changed_between_listings_reads_the_same(tmp_path, monkeypatch):
    """A task vanishes mid-scan and another starts before the re-list: both readers re-list."""
    stock_root, lean_root = tmp_path / "stock", tmp_path / "lean"
    for root in (stock_root, lean_root):
        _build(root, {f"{PID}/task/{PID}/children": b"200", f"{PID}/task/{PID + 1}": None})
    listings: list[Path] = []

    def listed(root: Path, names: list):
        listings.append(root)
        if listings.count(root) == 1:
            (root / f"{PID}/task/{PID + 1}").rmdir()
            _build(root, {f"{PID}/task/{PID + 2}/children": b"300"})
        return names

    class _Listed(pathlib.PosixPath):
        def iterdir(self):
            return iter(listed(stock_root, list(super().iterdir())))

    _route_stock(monkeypatch, stock_root)
    monkeypatch.setattr(client_facade, "Path", lambda text: _Listed(stock_root, text[6:]))
    monkeypatch.setattr(lean_mod, "_PROC_ROOT", str(lean_root))
    lean_os = SimpleNamespace(listdir=lambda path: listed(lean_root, os.listdir(path)))
    monkeypatch.setattr(lean_mod, "_kernel_os", lean_os)
    assert lean_mod._lean_task_children(PID) == rpt._direct_children(PID) == [200, 300]
    assert listings.count(stock_root) == listings.count(lean_root) == 2


# ── The stock readers stay the oracle ──


def test_off_linux_the_basename_takes_ps_even_with_the_real_path(monkeypatch):
    """macOS binds the real ``pathlib.Path`` too: the platform, not ``Path``, picks ``ps``."""
    spawns = MagicMock(DEVNULL=-3)
    spawns.check_output.return_value = b"/bin/zsh\n"
    monkeypatch.setattr(client_facade, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(client_facade, "subprocess_mod", spawns)
    monkeypatch.setattr(client_facade.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(client_facade.platform_compat, "trusted_system_bin", "/bin/{}".format)
    lean = MagicMock(side_effect=AssertionError("lean basename"))
    monkeypatch.setattr(lean_mod, "_lean_basename", lean)
    assert client_facade.Path is pathlib.Path
    assert rpt._read_basename(PID) == b"zsh"
    assert spawns.check_output.call_args[0][0][:3] == ["/bin/ps", "-o", "comm="]
    lean.assert_not_called()


def test_a_routed_facade_path_reaches_the_stock_walk_and_basename(tmp_path, monkeypatch):
    _build(tmp_path, {f"{PID}/task/{PID}/children": b"200", f"{PID}/cmdline": b"/bin/sh\x00"})
    _route_stock(monkeypatch, tmp_path)
    lean_children = MagicMock(side_effect=AssertionError("lean walk"))
    lean_basename = MagicMock(side_effect=AssertionError("lean basename"))
    monkeypatch.setattr(lean_mod, "_lean_task_children", lean_children)
    monkeypatch.setattr(lean_mod, "_lean_basename", lean_basename)
    assert rpt._direct_children(PID) == [200]
    assert rpt._read_basename(PID) == b"sh"


def test_the_real_facade_path_takes_the_lean_walk_and_basename(tmp_path, monkeypatch):
    _build(tmp_path, {f"{PID}/task/{PID}/children": b"200", f"{PID}/cmdline": b"/bin/sh\x00"})
    monkeypatch.setattr(rpt, "_CHILDREN_INTERFACE", True)
    monkeypatch.setattr(lean_mod, "_PROC_ROOT", str(tmp_path))
    assert client_facade.Path is pathlib.Path
    assert rpt._direct_children(PID) == [200]
    assert rpt._read_basename(PID) == b"sh"


@pytest.mark.parametrize(
    "swap",
    [
        "facade get_process_start_id",
        "identity get_process_start_identity",
        "identity read_proc_stat",
        "proctable Path",
        "identity sys",
        "proctable IS_LINUX",
    ],
)
def test_any_replaced_start_id_binding_keeps_the_stock_reader(swap, tmp_path, monkeypatch):
    lean = MagicMock(side_effect=AssertionError("lean start id"))
    monkeypatch.setattr(lean_mod, "_lean_start_id", lean)
    owner, name, value = {
        "facade get_process_start_id": (platform_compat, "get_process_start_id", lambda _pid: "7"),
        "identity get_process_start_identity": (
            identity,
            "get_process_start_identity",
            lambda _pid: identity.ProcessStartIdentity("8", 1),
        ),
        "identity read_proc_stat": (identity, "read_proc_stat", lambda _pid, proc_root=None: None),
        "proctable Path": (proctable, "Path", lambda _root: tmp_path),
        "identity sys": (identity, "sys", SimpleNamespace(platform="other")),
        "proctable IS_LINUX": (proctable, "IS_LINUX", False),
    }[swap]
    monkeypatch.setattr(owner, name, value)
    monkeypatch.setattr(rpt, "_read_basename", lambda _pid: b"sh")
    expected = platform_compat.get_process_start_id(PID)
    assert rpt._capture_child_records([PID]) == {PID: (expected, b"sh")}
    lean.assert_not_called()


@pytest.mark.parametrize("first_import_under_a_patch", [True, False], ids=["patched", "clean"])
def test_the_stock_answer_does_not_depend_on_the_first_import(
    first_import_under_a_patch, monkeypatch
):
    """The module is imported lazily, so a test's patch may be in place when it first loads."""
    stock = platform_compat.get_process_start_id
    fake = MagicMock(side_effect=lambda pid: pid * 10)
    spec = importlib.util.spec_from_file_location("_lean_first_import", lean_mod.__file__)
    fresh = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patched:
        if first_import_under_a_patch:
            for owner in (platform_compat, identity):
                patched.setattr(owner, "get_process_start_id", fake)
            patched.setattr(identity, "get_process_start_identity", fake)
            patched.setattr(identity, "read_proc_stat", fake)
        spec.loader.exec_module(fresh)
        assert not fresh._stock_linux_start_id(fake)
    assert fresh._stock_linux_start_id(stock)
    assert not fresh._stock_linux_start_id(fake)


def test_the_stock_start_id_chain_takes_the_lean_reader(monkeypatch):
    assert lean_mod._stock_linux_start_id(platform_compat.get_process_start_id)
    lean = MagicMock(return_value="7")
    monkeypatch.setattr(lean_mod, "_lean_start_id", lean)
    monkeypatch.setattr(rpt, "_read_basename", lambda _pid: b"sh")
    assert rpt._capture_child_records([PID]) == {PID: ("7", b"sh")}
    lean.assert_called_once_with(PID)


# ── Real processes: the exact string ``get_process_start_id`` gives ──


#: The bound on every wait for a real child in this file.
CHILD_WAIT_SECS = 30


def _spawn_odd_named_child() -> subprocess.Popen:
    """A child that renames itself ``a) (b c`` + newline + a non-UTF-8 byte, then waits."""
    code = (
        "import ctypes, sys; ctypes.CDLL(None).prctl(15, b'a) (b c\\n\\xff', 0, 0, 0); "
        "sys.stdout.write('ready\\n'); sys.stdout.flush(); sys.stdin.read()"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        assert child.stdout is not None
        assert select.select([child.stdout], [], [], CHILD_WAIT_SECS)[0], "child never said ready"
        assert child.stdout.readline() == b"ready\n"
    except BaseException:
        child.kill()
        child.wait(timeout=CHILD_WAIT_SECS)
        raise
    return child


def _wait_exited_unreaped(child: subprocess.Popen) -> None:
    """Wait, bounded, until *child* has exited, and leave it a zombie (``WNOWAIT``).

    The bound is on the EOF of the child's stdout, which the kernel closes as the
    process exits; the ``waitid`` after it then waits only for that same exit to finish.
    """
    assert child.stdout is not None
    assert select.select([child.stdout], [], [], CHILD_WAIT_SECS)[0], "child never exited"
    assert child.stdout.read() == b""
    os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)


def _stock_children(monkeypatch: pytest.MonkeyPatch, pid: int) -> list[int]:
    with monkeypatch.context() as m:
        m.setattr(client_facade, "Path", lambda *parts: pathlib.Path(*parts))
        return rpt._direct_children(pid)


def _stock_basename(monkeypatch: pytest.MonkeyPatch, pid: int) -> bytes | None:
    with monkeypatch.context() as m:
        m.setattr(client_facade, "Path", lambda *parts: pathlib.Path(*parts))
        return rpt._read_basename(pid)


def test_real_processes_read_the_same_both_ways(monkeypatch):
    """A live odd-named child, a zombie and a reaped pid, on the live kernel."""
    if not rpt._children_interface():
        pytest.skip("kernel built without /proc/<pid>/task/<tid>/children")
    children: list[subprocess.Popen] = []
    try:
        children.append(named := _spawn_odd_named_child())
        children.append(
            zombie := subprocess.Popen([sys.executable, "-c", "pass"], stdout=subprocess.PIPE)
        )
        children.append(gone := subprocess.Popen([sys.executable, "-c", "pass"]))
        _wait_exited_unreaped(zombie)
        gone.wait(timeout=CHILD_WAIT_SECS)
        with open(f"/proc/{named.pid}/stat", "rb") as stat:
            assert b"(a) (b c\n\xff)" in stat.read()
        with open(f"/proc/{zombie.pid}/stat", "rb") as stat:
            assert b") Z " in stat.read()
        for pid in (named.pid, zombie.pid, gone.pid, os.getpid()):
            assert lean_mod._lean_start_id(pid) == platform_compat.get_process_start_id(pid)
            assert lean_mod._lean_basename(pid) == _stock_basename(monkeypatch, pid)
            assert lean_mod._lean_task_children(pid) == _stock_children(monkeypatch, pid)
        assert platform_compat.get_process_start_id(zombie.pid) is not None
        assert lean_mod._lean_start_id(gone.pid) is None
        assert lean_mod._lean_basename(zombie.pid) is None
        assert {named.pid, zombie.pid} <= set(lean_mod._lean_task_children(os.getpid()))
    finally:
        for started in children:
            for pipe in (started.stdin, started.stdout):
                if pipe is not None:
                    pipe.close()
            if started.poll() is None:
                started.kill()
            started.wait(timeout=CHILD_WAIT_SECS)


# ── A whole pass: the lean record equals the stock record ──

ROOT, STAYS, NESTED, LEAVES, RECYCLED, EXECS, VANISHES = 10, 20, 21, 30, 40, 50, 60


def _tree(root: Path) -> None:
    def proc(pid: int, children: list[int], argv0: bytes, start: int) -> None:
        _build(
            root,
            {
                f"{pid}/task/{pid}/children": " ".join(map(str, children)).encode(),
                f"{pid}/cmdline": argv0 + b"\x00arg\x00",
                f"{pid}/stat": _stat(ppid=b"1", start=str(start).encode()),
            },
        )

    proc(ROOT, [STAYS, LEAVES, RECYCLED, EXECS, VANISHES], b"/bin/root", 1)
    proc(STAYS, [NESTED], b"/bin/stays", 2)
    proc(NESTED, [], b"/usr/bin/nested", 3)
    for pid in (LEAVES, RECYCLED, EXECS, VANISHES):
        proc(pid, [], b"/bin/sh", pid)


def _before_capture(root: Path) -> None:
    """Between the first walk and the capture: one pid execs, one exits."""
    (root / f"{EXECS}/cmdline").write_bytes(b"/usr/bin/after-exec\x00")
    for name in ("stat", "cmdline"):
        (root / f"{VANISHES}/{name}").unlink()


def _before_second_walk(root: Path) -> None:
    """Between the capture and the second walk: one child leaves, one pid is reused."""
    children = root / f"{ROOT}/task/{ROOT}/children"
    children.write_bytes(" ".join(map(str, [STAYS, RECYCLED, EXECS, VANISHES])).encode())
    (root / f"{RECYCLED}/stat").write_bytes(_stat(start=b"99999"))


async def _one_pass(root: Path, *, lean: bool, monkeypatch: pytest.MonkeyPatch):
    _tree(root)
    with monkeypatch.context() as m:
        m.setattr(rpt, "_CHILDREN_INTERFACE", True)
        m.setattr(lean_mod, "_PROC_ROOT", str(root))
        m.setattr(client_facade.platform_compat, "IS_WINDOWS", False)
        spies = {
            name: MagicMock(wraps=getattr(lean_mod, name))
            for name in ("_lean_task_children", "_lean_basename", "_lean_start_id")
        }
        for name, spy in spies.items():
            m.setattr(lean_mod, name, spy)
        if not lean:
            _route_stock(m, root)
            m.setattr(
                client_facade.platform_compat,
                "get_process_start_id",
                lambda pid: _stock_start_id(root, pid),
            )
        walks = []

        def walk(pid: int) -> list[int]:
            found = rpt._get_child_pids(pid)
            walks.append(found)
            if len(walks) == 1:
                _before_capture(root)
            return found

        def capture(pids: list[int]):
            records = rpt._capture_child_records(pids)
            _before_second_walk(root)
            return records

        probes = rpt.TreeProbes(
            walk=walk,
            capture=capture,
            start_id=lambda pid: _stock_start_id(root, pid),
            write=lambda *_a, **_k: True,
        )
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            result = await rpt.guarded_tree_pass(
                ROOT,
                {},
                probes=probes,
                executor=executor,
                root_holds=lambda: True,
                replace=True,
            )
        finally:
            executor.shutdown(wait=True)
        calls = {name: spy.call_count for name, spy in spies.items()}
    return result, walks, calls


@pytest.mark.asyncio
async def test_a_whole_pass_records_the_same_both_ways(tmp_path, monkeypatch):
    stock, stock_walks, stock_calls = await _one_pass(
        tmp_path / "stock", lean=False, monkeypatch=monkeypatch
    )
    lean, lean_walks, lean_calls = await _one_pass(
        tmp_path / "lean", lean=True, monkeypatch=monkeypatch
    )
    assert set(stock_calls.values()) == {0}, "the stock pass reached a lean reader"
    assert all(lean_calls.values()), f"the lean pass skipped a lean reader: {lean_calls}"
    assert lean_walks == stock_walks
    assert lean == stock
    assert stock.outcome == "written"
    assert stock.record == {
        STAYS: ("2", b"stays"),
        NESTED: ("3", b"nested"),
        EXECS: (str(EXECS), b"after-exec"),
    }


def test_off_every_reader_is_mains(monkeypatch):
    """Off, the walk, the basename and the capture never reach the fabric's lean
    readers (row 4.84), even with the real ``Path`` and ``/proc``."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    for name in ("_lean_task_children", "_lean_basename", "_lean_start_id"):
        monkeypatch.setattr(lean_mod, name, MagicMock(side_effect=AssertionError(name)))
    assert client_facade.Path is pathlib.Path
    me = os.getpid()
    rpt._direct_children(me)
    assert rpt._read_basename(me)
    assert rpt._capture_child_records([me])[me][0] == platform_compat.get_process_start_id(me)
