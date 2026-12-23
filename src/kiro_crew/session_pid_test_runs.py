"""Test runs an ended agent left behind: which ones the orphan sweep may end, and ending them.

An agent that dies with its gateway leaves the commands it started running. A leftover
pytest is found here from one process table: the runner itself, the processes above it,
and who else still carries its spawn's stamp. Every condition is in
:func:`_leftover_test_runs`, asked by the find phase and again right before the signal.

Part of the ``kiro_crew.session_pid`` family: every name here is reached as
``kiro_crew.session_pid.<name>``, and a patch through that module reaches this one
(``kiro_crew._facade_mirror``). Nothing here imports it.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir
from kiro_crew.session_pid_harness import (
    _argv_tokens,
    _basename_of,
    _cmdline_names_a_harness,
    _pid_cmdline,
    _work_orphan_basename,
)
from kiro_crew.session_pid_orphan_kill import _sel_orphan_work_kill
from kiro_crew.session_pid_orphan_scan import (
    _GATEWAY_MARKERS,
    _ORPHAN_WORK_MIN_AGE_SECONDS,
    _XDIST_BOOTSTRAP,
    _accepted_subreaper_pids,
    _env_entries,
    _is_orphan_mcp,
    _linux_pid_age,
    _own_ps_rows,
    _PsRow,
    _spawn_marks,
    find_orphan_mcp_candidates,
)
from kiro_crew.session_pid_provider_kill import _signal_pid_by_identity
from kiro_crew.session_pid_tracking import _pid_start_token
from kiro_crew.spawn_owner import spawn_owner_is_gone

#: The family logs as ``kiro_crew.session_pid``, the name callers, log filters and
#: ``caplog`` assertions use.
logger = logging.getLogger("kiro_crew.session_pid")

_PYTHON_NAME = re.compile(rb"python[0-9.]*")

#: What a plain run may be started with: per program, the options that take no value and
#: those that take one, glued on or as the next word. Any other option means the process
#: is left alone: it may watch files, wait for a debugger or serve a page (``-f``,
#: ``--pdb``), and no list of those is ever complete.
# shortcut: only what usual runs carry; add an option here if a leftover run is missed.
_PYTHON_FLAGS = frozenset(b"-" + name for name in b"b bb B d E I O OO P q R s S u v x".split())
_PYTHON_VALUED = frozenset({b"-W", b"-X"})
_COVERAGE_FLAGS = frozenset(b"--branch -a --append -p --parallel-mode --timid".split())
_COVERAGE_VALUED = frozenset(
    b"--source --omit --include --rcfile --context --concurrency --data-file".split()
)
_PYTEST_LETTERS = b"qvsxl"
_PYTEST_VALUED_LETTERS = b"kmnorpW"
_PYTEST_FLAGS = frozenset(b"""
    --verbose --quiet --exitfirst --showlocals --lf --last-failed --ff --failed-first --nf
    --new-first --sw --stepwise --cache-clear --collect-only --co --no-header --no-summary
    --strict --strict-markers --strict-config --disable-warnings --runxfail --full-trace
    --pyargs --noconftest --forked --cov --cov-append --cov-branch --no-cov
    """.split())
_PYTEST_VALUED = frozenset(b"""
    --maxfail --tb --timeout --timeout-method --session-timeout --durations --durations-min
    --numprocesses --maxprocesses --max-worker-restart --dist --ignore --ignore-glob
    --deselect --rootdir --confcutdir --basetemp --junitxml --junit-xml --cov-report
    --cov-config --cov-fail-under --cov-context --capture --show-capture --color --log-level
    --log-cli-level --log-file --log-file-level --import-mode --override-ini --asyncio-mode
    --reruns --reruns-delay --verbosity
    """.split())


def _after_options(
    args: list[bytes], flags: frozenset[bytes], valued: frozenset[bytes]
) -> list[bytes]:
    """*args* from the first word that is not one of these options.

    So an unknown option comes back first, and never the word behind it, which may be its
    value. An option where a value should be means an empty one was dropped from *args*,
    and ends the walk too.
    """
    at = 0
    while at < len(args):
        name, glued, _ = args[at].partition(b"=")
        if args[at] in flags or (glued and name in valued):
            at += 1
        elif name in valued and at + 1 < len(args) and not args[at + 1].startswith(b"-"):
            at += 2
        else:
            break
    return args[at:]


def _is_plain_run(args: list[bytes]) -> bool:
    """Whether pytest's own arguments *args* are all known to be those of a plain run."""
    words = iter(args)
    for word in words:
        if word.startswith(b"@"):
            return False  # a file that holds more arguments
        if not word.startswith(b"-"):
            continue  # a test file, or what a flag such as ``--cov`` may take
        if word.startswith(b"--"):
            name, glued, value = word.partition(b"=")
            if word in _PYTEST_FLAGS or (glued and name == b"--cov"):
                continue
            if name not in _PYTEST_VALUED:
                return False
        else:
            letters = word[1:].lstrip(_PYTEST_LETTERS)
            if word != b"-" and not letters:
                continue
            if not letters or letters[:1] not in _PYTEST_VALUED_LETTERS:
                return False
            name, glued, value = b"-" + letters[:1], letters[1:], letters[1:].lstrip(b"=")
        if not glued:
            value = next(words, b"-")  # none left: its value may be in another list
            if value.startswith((b"-", b"@")):
                return False  # an option, or a file that holds more arguments
        # These two can bring in any option or plugin.
        if name in (b"-o", b"--override-ini") and value.startswith(b"addopts"):
            if value != b"addopts=":
                return False
        if name == b"-p" and not value.startswith(b"no:"):
            return False
    return True


def _pytest_args(tokens: list[bytes]) -> list[bytes] | None:
    """The arguments pytest itself was given, None when *tokens* do not run pytest.

    pytest is argv0, or what the interpreter, or ``coverage run`` below it, runs right
    after its own options: ``screen -dmS t python -m pytest`` holds the same words and is
    a terminal session.
    """
    # A macOS framework build names itself ``Python``.
    name = _basename_of(tokens[0]).lower()
    if name in (b"pytest", b"py.test"):
        return tokens[1:]
    if not _PYTHON_NAME.fullmatch(name):
        return None
    target = _after_options(tokens[1:], _PYTHON_FLAGS, _PYTHON_VALUED)
    if target[:1] == [b"-m"]:
        target = target[1:]
    elif target:
        target = [_basename_of(target[0]).replace(b"py.test", b"pytest"), *target[1:]]
    if target[:2] == [b"coverage", b"run"]:
        target = _after_options(target[2:], _COVERAGE_FLAGS, _COVERAGE_VALUED)
        if target[:1] != [b"-m"]:
            return None
        target = target[1:]
    return target[1:] if target[:1] == [b"pytest"] else None


def _starts_with_a_word(cmdline: bytes) -> bool:
    """Whether the first word of *cmdline* is known for sure: ended by a NUL, not empty."""
    return cmdline.find(b"\0") > 0


def _runs_a_test_runner(cmdline: bytes) -> bool:
    """Whether *cmdline* is a plain pytest run, or one of its xdist workers.

    This licenses a signal, so whatever is not read for sure is no run. That goes for text
    with no NUL, whose words are a guess, for an empty word, which :func:`_argv_tokens`
    drops so that the next one takes its place, and for a word of several lines.
    """
    if not _starts_with_a_word(cmdline) or b"\0\0" in cmdline or b"\n" in cmdline:
        return False
    tokens = _argv_tokens(cmdline)
    args = _pytest_args(tokens)
    if args is not None:
        return _is_plain_run(args)
    return _PYTHON_NAME.fullmatch(_basename_of(tokens[0]).lower()) is not None and _after_options(
        tokens[1:], _PYTHON_FLAGS, _PYTHON_VALUED
    )[:2] == [b"-c", _XDIST_BOOTSTRAP]


def _adds_no_other_option(entries: list[bytes]) -> bool:
    """Whether pytest's variables in the environment *entries* keep the run a plain one."""
    for entry in entries:
        name, _, value = entry.partition(b"=")
        if name == b"PYTEST_PLUGINS" and value:
            return False
        # pytest splits this one like a shell, so a quoted word is not read for sure.
        if name == b"PYTEST_ADDOPTS" and (
            any(mark in value for mark in (b"'", b'"', b"\\")) or not _is_plain_run(value.split())
        ):
            return False
    return True


#: Shells an agent's shell tool runs a command through.
_SHELL_NAMES = frozenset({b"sh", b"bash", b"zsh", b"dash", b"ksh", b"fish"})
#: Programs that only start the command they are given and wait for it. Anything else
#: above a runner (a workflow engine, ``make``, a server) may still want its result, so
#: the run is left alone.
_WRAPPER_NAMES = frozenset({b"timeout", b"nice", b"nohup", b"env", b"uv"})

#: Spawn instances of agents this gateway ended because their own gateway was gone. A
#: run stamped with one is known to be abandoned, so it need not wait out the age floor.
_ended_spawn_instances: set[str] = set()


def note_ended_spawn_instance(instance: str | None) -> None:
    """Record that this gateway ended the leftover agent stamped *instance*."""
    if instance:
        _ended_spawn_instances.add(instance)


def _argv_bytes(pid: int) -> bytes:
    """*pid*'s argv from the kernel, each word ended by a NUL, ``b""`` when unreadable."""
    if sys.platform == "darwin":
        argv = platform_compat.darwin_process_argv(pid, keep_empty=True)
        return "".join(f"{word}\0" for word in argv or ()).encode("utf-8", "replace")
    return _pid_cmdline(pid)


def _names_a_test_run(pid: int) -> bool:
    """Whether *pid*'s own command line is a test runner, and no process the MCP sweep ends."""
    cmdline = _argv_bytes(pid)
    return _runs_a_test_runner(cmdline) and not _is_orphan_mcp(cmdline)


def _own_processes() -> dict[int, _PsRow]:
    """This user's processes, ``pid -> row``; empty where the sweep does not run."""
    if sys.platform != "linux":
        return _own_ps_rows()
    uid = platform_compat.effective_uid()
    rows: dict[int, _PsRow] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
        except OSError:
            continue
        row = _proc_row(int(entry.name))
        if row is not None:
            rows[int(entry.name)] = row
    return rows


def _proc_row(pid: int) -> _PsRow | None:
    """*pid*'s row from ``/proc``, None once it has exited."""
    stat = platform_compat.read_proc_stat(pid)
    if stat is None or stat.ppid is None or stat.tty_nr is None or stat.state in ("Z", "X"):
        return None
    return _PsRow(stat.ppid, stat.tty_nr != 0, _linux_pid_age(pid), _pid_cmdline(pid))


class _Lineage(NamedTuple):
    """The processes above one, nearest first, and whether the walk ended at init."""

    pids: list[int]
    orphaned: bool


def _lineage(pid: int, table: dict[int, _PsRow], reapers: set[int]) -> _Lineage:
    """Walk up from *pid*. A parent missing from *table* leaves ``orphaned`` False."""
    above: list[int] = []
    current = table[pid].ppid
    while current not in reapers:
        if current not in table or current in above or current == pid:
            return _Lineage(above, False)
        above.append(current)
        current = table[current].ppid
    return _Lineage(above, True)


#: The commands that run a gateway. ``_GATEWAY_MARKERS`` names modules only, and Kiro
#: Crew's own MCP servers run through the same entry points with another subcommand.
_GATEWAY_COMMANDS = (
    b"kirocrew gateway",
    b"kiro_crew gateway",
    b"kiro_crew.cli gateway",
    b"kiro_crew.__main__ gateway",
)


def _runs_a_gateway(cmdline: bytes) -> bool:
    normalized = cmdline.replace(b"\x00", b" ")
    return any(command in normalized for command in _GATEWAY_COMMANDS)


def _names_a_gateway(cmdline: bytes) -> bool:
    return _runs_a_gateway(cmdline) or any(marker in cmdline for marker in _GATEWAY_MARKERS)


def _only_starts_commands(cmdline: bytes) -> bool:
    """True for a shell or a wrapper such as ``timeout``."""
    if not _starts_with_a_word(cmdline):
        return False
    name = _basename_of(_argv_tokens(cmdline)[0]).lstrip(b"-")  # a login shell is ``-zsh``
    return name in _SHELL_NAMES or name in _WRAPPER_NAMES


def _owned_instances(
    table: dict[int, _PsRow], reapers: set[int], active_pids: set[int]
) -> set[str] | None:
    """The spawn instances a live process may still want the test runs of; None for "all".

    An owner carries the stamp and is an agent runtime, a gateway, something either still
    has below it, or a process whose ancestry cannot be followed to init. A server the
    ended agent left running carries the stamp too and is no owner: it is an orphan
    itself. An agent or gateway whose environment cannot be read may own any.
    """
    owned: set[str] = set()
    for pid, row in table.items():
        may_own = (
            pid == os.getpid()
            or pid in active_pids
            or _cmdline_names_a_harness(row.cmdline)
            or _runs_a_gateway(row.cmdline)
        )
        entries = _env_entries(pid)
        if entries is None:
            if may_own:
                return None
            continue
        instance = _spawn_marks(entries).instance
        if instance is None or instance in owned:
            continue
        above = _lineage(pid, table, reapers)
        if (
            may_own
            or not above.orphaned
            or any(
                up == os.getpid() or up in active_pids or _names_a_gateway(table[up].cmdline)
                for up in above.pids
            )
        ):
            owned.add(instance)
    return owned


def _abandoned_instance(
    pid: int, table: dict[int, _PsRow], reapers: set[int], active_pids: set[int], home: str
) -> str | None:
    """The spawn instance of test run *pid* when everything but its owners says leftover.

    Conditions 1 and 3 to 5 of :func:`_leftover_test_runs`, and the session half of 2.
    """
    row = table[pid]
    if pid == os.getpid() or pid in active_pids:
        return None
    lineage = _lineage(pid, table, reapers)
    if not lineage.orphaned or any(table[p].has_tty for p in (pid, *lineage.pids)):
        return None
    entries = _env_entries(pid)
    if entries is None or not _adds_no_other_option(entries):
        return None
    marks = _spawn_marks(entries)
    if not marks.spawned or not marks.instance or marks.home != home:
        return None
    if row.age < _ORPHAN_WORK_MIN_AGE_SECONDS and marks.instance not in _ended_spawn_instances:
        return None
    for up in lineage.pids:
        if up in active_pids or not _only_starts_commands(table[up].cmdline):
            return None
        # macOS hides the environment of its own ``/bin/zsh``, so only a readable one
        # that says something else is evidence.
        above = _env_entries(up)
        if above is not None and _spawn_marks(above) != marks:
            return None
    try:
        leader = os.getsid(pid)
    except OSError:
        return None
    if leader in (pid, *lineage.pids):
        # Detached on purpose, so it may outlive its agent while a session goes on.
        if not spawn_owner_is_gone(marks.owner):
            return None
    elif platform_compat.pid_exists(leader):
        return None
    return marks.instance


def _leftover_test_runs(
    pids: Iterable[int], table: dict[int, _PsRow], active_pids: set[int], home: str
) -> list[int]:
    """Those of *pids* that are the top of a test run whose agent is gone.

    Any doubt leaves a process out. All of these hold:

    1. it is a plain pytest run (:func:`_runs_a_test_runner`) by the kernel's argv, and its
       own environment carries the Kiro Crew spawn marks with data home *home*;
    2. no owner of its spawn instance is alive (:func:`_owned_instances`), and neither
       is a session leader outside the run, nor, when the run has a session of its own,
       the Kiro Crew process that started its agent;
    3. the processes above it end at init and are only shells and command wrappers,
       so no gateway, terminal program or engine is among them;
    4. neither it nor anything above it has a terminal;
    5. it is older than the work age floor, or this gateway ended its agent itself.

    The sixth, the start identity re-read at the signal, is :func:`end_leftover_test_runs`'s.
    """
    if sys.platform == "darwin":
        # ``ps`` joins argv with spaces, so a path with one in it reads as another program.
        # Where the kernel shows no argv it shows no marks either, so none is ended on
        # what ``ps`` said.
        table = {
            pid: row._replace(cmdline=_argv_bytes(pid) or row.cmdline) for pid, row in table.items()
        }
    runners = [pid for pid in pids if pid in table and _runs_a_test_runner(table[pid].cmdline)]
    if not runners:
        return []
    reapers = _accepted_subreaper_pids()
    abandoned = {
        pid: instance
        for pid in runners
        if (instance := _abandoned_instance(pid, table, reapers, active_pids, home))
    }
    if not abandoned:
        return []
    owned = _owned_instances(table, reapers, active_pids)
    if owned is None:
        return []
    return [pid for pid, instance in abandoned.items() if instance not in owned]


def find_leftover_test_runs(
    active_pids: set[int], home: Path | None = None, table: dict[int, _PsRow] | None = None
) -> list[int]:
    """The leftover test runs to end, each named by its topmost runner.

    *home* is the data home whose runs are looked for, by default this process's.
    """
    if platform_compat.IS_WINDOWS:
        return []
    try:
        if table is None:
            table = _own_processes()
        return _leftover_test_runs(table, table, active_pids, str(home or config_dir()))
    except Exception:
        logger.warning("Leftover test run scan failed", exc_info=True)
        return []


def find_orphan_candidates(active_pids: set[int], home: Path | None = None) -> list[int]:
    """The find phase of the orphan sweep: orphan MCP processes, then leftover test runs.

    Where there is no ``/proc``, both read the same single ``ps``.
    """
    rows = None if sys.platform == "linux" else _own_ps_rows()
    found = find_orphan_mcp_candidates(active_pids, rows)
    runs = find_leftover_test_runs(active_pids, home, rows)
    return [*found, *(pid for pid in runs if pid not in found)]


def _members_to_end(
    root: int, table: dict[int, _PsRow], active_pids: set[int]
) -> list[tuple[int, str]]:
    """What the run started, as ``(pid, start token)``, parents before children.

    A member keeps the run's marks and its session. One that does not, or that is an
    agent, a gateway or in *active_pids*, is left alone with everything under it: a server
    started in a session of its own was meant to outlive the test. A shell is left alone
    too, but looked through, because it ends by itself once its command does. That holds
    for a shell whose environment macOS hides as well: what is below it still needs the
    marks.
    """
    root_entries = _env_entries(root)
    try:
        session = os.getsid(root)
    except OSError:
        return []
    if root_entries is None:
        return []
    marks = _spawn_marks(root_entries)
    members: list[tuple[int, str]] = []
    queue = [root]
    seen = {root}
    while queue:
        parent = queue.pop()
        for pid in [p for p, row in table.items() if row.ppid == parent and p not in seen]:
            seen.add(pid)
            token = _pid_start_token(pid)
            # Read after the token, so they describe the process it names.
            cmdline = _argv_bytes(pid)
            entries = _env_entries(pid)
            argv = _argv_tokens(cmdline)
            if token is None or not argv or platform_compat.get_ppid(pid) != parent:
                continue
            is_shell = _basename_of(argv[0]).lstrip(b"-") in _SHELL_NAMES
            if entries is None and not is_shell:
                continue
            if entries is not None and _spawn_marks(entries) != marks:
                continue
            if _names_a_gateway(cmdline) or _cmdline_names_a_harness(cmdline):
                continue
            if pid in active_pids:
                continue
            try:
                if os.getsid(pid) != session:
                    continue
            except OSError:
                continue
            queue.append(pid)
            if not is_shell:
                members.append((pid, token))
    return members


def end_leftover_test_runs(pids: Iterable[int], active_pids: set[int], budget: int) -> int:
    """SIGKILL each of *pids* that is still a leftover test run, and what it started.

    *active_pids* are the processes this gateway uses, collected again after the find
    phase: none of them is signalled, and a run one of them owns stays. That set cannot
    miss an owner that came later, because every spawn has an instance of its own.

    Children before parents, the runner last, each through its start identity. A budget
    spent part-way leaves the runner, so the next sweep finds the rest again. Returns
    the number of processes ended.
    """
    # Before the table: evidence read later describes the process the token names.
    tokens = {pid: token for pid in pids if (token := _pid_start_token(pid))}
    if platform_compat.IS_WINDOWS or not tokens:
        return 0
    table = _own_processes()
    ended = 0
    for pid in _leftover_test_runs(tokens, table, active_pids, str(config_dir())):
        row, token = table[pid], tokens[pid]
        in_run = 0
        for target, start in [*reversed(_members_to_end(pid, table, active_pids)), (pid, token)]:
            if ended >= budget:
                break
            try:
                if _signal_pid_by_identity(target, platform_compat.SIGKILL, start):
                    ended += 1
                    in_run += 1
            except OSError:
                continue
        if in_run:
            name = _work_orphan_basename(row.cmdline).decode("utf-8", errors="replace")
            logger.info(
                "Orphan work sweep: ended %d process(es) of leftover test run pid=%d "
                "basename=%r age=%ds",
                in_run,
                pid,
                name,
                int(row.age),
            )
            _sel_orphan_work_kill(pid, name, row.age, row.cmdline, in_run)
    return ended
