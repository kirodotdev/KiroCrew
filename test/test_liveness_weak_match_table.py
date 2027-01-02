"""Every shell-child cell against the verdict it had before the own-child match.

Recognising ``cd X && cmd`` by a match weaker than the full command text (the last
command of a list, the decoded program name) was tried and taken out: such a match
ties a process to the session, never to one call.
This table pins that deferral: every cell only a weak match could answer reads
exactly what it read before, and S1, S1' and S2 keep the own-child verdicts.

Rows S1 to S8 are shell-child shapes; P is a
sibling that carries the program name while the judged call's own process does not;
X1 is an interactive command blocked on a tty. Each cell is
a sequence of readings: the first check, then (when a process exits) a check right
after the exit and one past the exit grace, else one check past the grace.
``/absent`` marks the absent-child reading.
"""

from __future__ import annotations

import json

import pytest
from test_acp_liveness import FakeProc, _Clock

from conftest import requires_symlinks
from kiro_crew.acp.liveness import (
    CHILD_EXIT_GRACE_SECS,
    EVIDENCE_SHELL_CHILD_ABSENT,
    VERDICT_DEAD,
    VERDICT_UNKNOWN,
    VERDICT_WORKING,
    LivenessOracle,
    ToolCallState,
)

#: The own-child match reads ``KIRO_SESSION_ID``, with the runtime fabric on only.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OWN, OTHER = "sess-a", "sess-b"

#: name -> (command text, json?, [(pid, cmdline, id)], scan order, pid that exits,
#: oracle has a session id)
SCENARIOS = {
    "S1": (
        "python3 hold.py",
        True,
        [(200, "bash -c python3 hold.py", OWN), (300, "bash -c python3 hold.py", OTHER)],
        [200, 300],
        300,
        True,
    ),
    "S1'": (
        "python3 hold.py",
        True,
        [(200, "bash -c python3 hold.py", OWN), (300, "bash -c python3 hold.py", OTHER)],
        [300, 200],
        300,
        True,
    ),
    "S2": (
        "python3 hold.py",
        True,
        [(200, "bash -c python3 hold.py", None), (300, "bash -c python3 hold.py", None)],
        [200, 300],
        300,
        True,
    ),
    "S3": (
        "cd /w/a && python3 long_check.py",
        True,
        [(200, "python3 long_check.py", OWN)],
        [200],
        None,
        True,
    ),
    "S3b": (
        "cd /w/a && python3 long_check.py",
        True,
        [(200, "python3 long_check.py", OWN)],
        [200],
        200,
        True,
    ),
    "S4": (
        "cd /w/a && python3 long_check.py",
        True,
        [(200, "python3 long_check.py", OWN), (300, "python3 long_check.py", OTHER)],
        [200, 300],
        300,
        True,
    ),
    "S5": (
        "cd /w/a && python3 long_check.py",
        True,
        [(200, "python3 long_check.py", None), (300, "python3 long_check.py", None)],
        [200, 300],
        300,
        True,
    ),
    "S5b": (
        "cd /w/a && python3 long_check.py",
        True,
        [(200, "python3 long_check.py", None), (300, "python3 long_check.py", None)],
        [200, 300],
        300,
        False,
    ),
    "S5c": (
        "cd /w/a && python3 long_check.py",
        True,
        [(300, "python3 long_check.py", None)],
        [300],
        300,
        True,
    ),
    "S6": (
        'cd "/w/a b" && python3 long.py',
        True,
        [(200, "python3 long.py", OWN), (300, "python3 quick.py", OWN)],
        [200, 300],
        300,
        True,
    ),
    "S6'": (
        'cd "/w/a b" && python3 long.py',
        True,
        [(200, "python3 long.py", OWN), (300, "python3 quick.py", OWN)],
        [300, 200],
        300,
        True,
    ),
    "S6b": (
        'cd "/w/a b" && python3 long.py',
        True,
        [(200, "python3 long.py", OWN)],
        [200],
        None,
        True,
    ),
    "S6c": ("cd /w && python3 done.py", True, [(300, "python3 server.py", OWN)], [300], None, True),
    "S6d": (
        'cd "/w/a b" && python3 long.py',
        True,
        [(300, "python3 other.py", OTHER)],
        [300],
        None,
        True,
    ),
    "S6e": (
        'cd "/w/a b" && python3 long.py',
        True,
        [(200, "python3 long.py", None), (300, "python3 quick.py", None)],
        [200, 300],
        300,
        True,
    ),
    "S7": (
        "cd /w && python3 t.py",
        True,
        [(200, "python3 t.py", OWN), (300, "python3 t.py -k fast", OWN)],
        [200, 300],
        300,
        True,
    ),
    "S7'": (
        "cd /w && python3 t.py",
        True,
        [(200, "python3 t.py", OWN), (300, "python3 t.py -k fast", OWN)],
        [300, 200],
        300,
        True,
    ),
    "S8": (
        "cd /w/a && make",
        False,
        [(200, "make", None), (300, "make", None)],
        [200, 300],
        300,
        False,
    ),
    "P": (
        "cd /w && mytool run",
        True,
        [(200, "python3 /opt/mytool.py run", OWN), (300, "mytool other", OWN)],
        [200, 300],
        300,
        True,
    ),
    "P'": (
        "cd /w && mytool run",
        True,
        [(200, "python3 /opt/mytool.py run", OWN), (300, "mytool other", OWN)],
        [300, 200],
        300,
        True,
    ),
    "X1": (
        "cd /w && ssh remote-host uptime",
        True,
        [(200, "ssh remote-host uptime", OWN)],
        [200],
        None,
        True,
    ),
}

#: pid -> blocked reading a tty, flat (the stuck-input shape)
BLOCKED = {"X1": 200}

U, W, D = VERDICT_UNKNOWN, VERDICT_WORKING, VERDICT_DEAD
A = f"{VERDICT_UNKNOWN}/absent"

#: What each cell read before the own-child match, as ``run_scenario(tmp_path, name)``
#: printed it for every name.
OLD = {
    "S1": (W, U, D),
    "S1'": (W, W, W),
    "S2": (W, U, D),
    "S3": (U, U),
    "S3b": (U, A, A),
    "S4": (U, U, U),
    "S5": (U, U, U),
    "S5b": (U, U, U),
    "S5c": (U, A, A),
    "S6": (U, U, U),
    "S6'": (U, U, U),
    "S6b": (U, U),
    "S6c": (U, U),
    "S6d": (U, U),
    "S6e": (U, U, U),
    "S7": (U, U, U),
    "S7'": (U, U, U),
    "S8": (U, U, U),
    "P": (U, U, U),
    "P'": (U, U, U),
    "X1": (U, U),
}

#: Only S1 moves: the own-child match stops it tracking the other
#: session's child. Every weak-only cell reads as it did.
NEW = {**OLD, "S1": (W, W, W)}


def _label(reading: tuple[str, str]) -> str:
    verdict, evidence = reading
    return f"{verdict}/absent" if evidence.startswith(EVIDENCE_SHELL_CHILD_ABSENT) else verdict


def run_scenario(tmp_path, name: str) -> tuple[str, ...]:
    text, as_json, procs, order, exits, with_sid = SCENARIOS[name]
    clock = _Clock()
    fake = FakeProc(tmp_path / "proc")
    fake.add_pid(100, children=order, cmdline="kiro-cli acp")
    for pid, cmdline, sid in procs:
        if BLOCKED.get(name) == pid:
            fake.add_pid(pid, cmdline=cmdline, wchan="n_tty_read", io_bytes=500)
            fake.set_blocked_read(pid, 3, "/dev/tty")
        else:
            fake.add_pid(pid, cmdline=cmdline)
        if sid is not None:
            (fake.root / str(pid) / "environ").write_bytes(f"KIRO_SESSION_ID={sid}\0".encode())
    oracle = LivenessOracle(str(fake.root), now=clock)
    # Set as an attribute so the same table also runs where the keyword is absent.
    oracle._cleanup_session_id = (lambda: OWN) if with_sid else None
    tool = ToolCallState(
        title="shell",
        command=json.dumps({"command": text}) if as_json else text,
        dispatch_ts=clock.t,
        dispatch_boot_ts=clock.t,
        is_shell=True,
    )
    seen = [_label(oracle.check_tool(100, tool))]
    if exits is not None:
        fake.remove_pid(exits)
        fake.add_pid(100, children=[p for p in order if p != exits], cmdline="kiro-cli acp")
        clock.advance(1.0)
        seen.append(_label(oracle.check_tool(100, tool)))
    clock.advance(CHILD_EXIT_GRACE_SECS + 1.0)
    seen.append(_label(oracle.check_tool(100, tool)))
    return tuple(seen)


_RANK = {VERDICT_DEAD: 0, A: 1, VERDICT_UNKNOWN: 2, VERDICT_WORKING: 3}


@pytest.mark.parametrize(
    "name",
    [pytest.param(n, marks=requires_symlinks) if n in BLOCKED else n for n in SCENARIOS],
)
def test_every_cell_reads_its_recorded_verdict(tmp_path, name):
    assert run_scenario(tmp_path, name) == NEW[name]


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_no_cell_moves_toward_dead(name):
    for old, new in zip(OLD[name], NEW[name]):
        if name == "S1" and old == VERDICT_DEAD:
            assert new == VERDICT_WORKING  # the wrong DEAD the own-child match fixes
            continue
        assert old == new or (old == VERDICT_UNKNOWN and new == VERDICT_WORKING), (old, new)
        assert _RANK[new] >= _RANK[old]
