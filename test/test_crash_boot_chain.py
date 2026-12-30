"""Three starts in a row: no run and no chat is acted on twice, and a stop stays stopped.

Start A exits (a planned restart, or a stop then a kill), start B takes A's records and
is killed before, during or after its own restore, and start C reads what is left. Each
start here runs the real takes (the chats' records, the sub-agent record), the real
proof over the crash dumps and the real crash set; what a start "does" is written to a
ledger instead of run. ``test_crash_exit_proof`` covers the markers one by one.
"""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

import pytest

from kiro_crew import subagent_crash_resume as scr
from kiro_crew import subagent_restart_resume as srr
from kiro_crew.dashboard import crash_dump_store as cds
from kiro_crew.dashboard import crash_marks as marks
from kiro_crew.dashboard import restart_resume as rr

NOW = 1_800_000_000.0
BUILD, OTHER_BUILD = "1.0.0", "1.1.0"
CHAT = "chat-a"


@pytest.fixture(autouse=True)
def _pinned_paths(tmp_path, _floor_monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))


class _Chain:
    """The dumps, the runs whose process died, and what each start acted on.

    A chat is named with the exit whose cut it was acted on for (``chat-a@a``): resumed
    from A's record and woken for B's crash while B never resumed it is the same cut twice.
    """

    def __init__(self, dumps: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.dumps = dumps
        self.monkeypatch = monkeypatch
        self.orphans: dict[str, dict[str, object]] = {}
        self.acted: list[tuple[str, str]] = []
        self.cut_by = "a"  # the exit that last cut the chat
        self.starts = 0

    def dump(self, boot: str, *, stopping: bool = False) -> Path:
        self.starts += 1
        path = self.dumps / f"{cds.DUMP_PREFIX}{boot}{cds.DUMP_SUFFIX}"
        path.write_text(
            f"# KiroCrew loop-stall crash dump — opened {boot} {cds._CLEAN_EXIT_AWARE_TOKEN}\n"  # brand-ok
            f"# PID: {os.getpid() + 1} @ {cds._pid_domain()}\n"
            "# If thread stacks appear below, the event loop wedged. "
            f"{cds._ALARM_DUE_TOKEN}{int(NOW):010d}\n\n",
            encoding="utf-8",
        )
        stamp = NOW - 3600 + self.starts
        os.utime(path, (stamp, stamp))
        if stopping:
            path.with_name(path.name + cds.PLANNED_EXIT_SUFFIX).touch()
        return path

    def run(self, run_id: str, boot: str) -> None:
        """A run started by *boot* (its dump's name) whose process the next exit ends."""
        self.orphans[run_id] = {
            "id": run_id,
            "session_id": f"sid-{run_id}",
            "parent_session": f"dashboard:{CHAT}",
            "memory_mode": "persistent",
            "boot": boot,
        }

    def start(
        self, boot: str, *, reach: str, build: str = BUILD, opens_dump: bool = True
    ) -> Path | None:
        """One start, killed at *reach*: ``before``, ``during`` or ``after`` its restore.

        The real proof and its claim (``crashed_boot_id``), read before the start opens its
        own dump, which it may fail to do (*opens_dump*).
        """
        self.monkeypatch.setattr(rr, "running_build", lambda: build)
        self.monkeypatch.setattr(marks, "_boot_unclean_exit", None)  # a new process
        crashed = marks.crashed_boot_id()
        own, cut = (self.dump(boot) if opens_dump else None), self.cut_by
        name = own.name if own is not None else ""  # what ``current_boot_id`` records
        if reach == "before":
            return own
        crash_ids = scr.crash_set(list(self.orphans.values()), crashed) if crashed else set()
        for run_id in sorted(srr.take_record(build) | crash_ids):
            self.acted.append((boot, run_id))
            del self.orphans[run_id]
            self.run(f"{run_id}+", name)  # the continued run, recorded under this start
        if crash_ids:  # their parent, woken once the notices are in
            self.acted.append((boot, f"{CHAT}@{cut}"))
            self.cut_by = boot
        if reach == "during":
            return own
        for chat in rr.take_intent_ordered() + rr.take_stop_cut_by_update_ordered():
            self.acted.append((boot, f"{chat}@{cut}"))
            self.cut_by = boot
        self.run(f"new-{boot}", name)
        if own is not None:
            own.with_name(own.name + cds.RESTORED_SUFFIX).touch()
        return own

    def restart(self, own: Path | None) -> None:
        """A planned restart of the start whose dump is *own*: its mark, then its records."""
        if own is not None:
            own.with_name(own.name + cds.PLANNED_EXIT_SUFFIX).touch()
        rr.write_intent([CHAT])
        srr.write_record(sorted(self.orphans), stop=False, build=BUILD)

    def twice(self) -> list[str]:
        return [what for what, n in Counter(what for _b, what in self.acted).items() if n > 1]


@pytest.fixture
def chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Chain:
    dumps = tmp_path / "crash-dumps"
    dumps.mkdir()
    monkeypatch.setattr(rr, "running_build", lambda: BUILD)  # the build A records
    proof = marks.unclean_exit_proven
    monkeypatch.setattr(cds, "get_dumps_dir", lambda: dumps)
    monkeypatch.setattr(
        marks, "unclean_exit_proven", lambda: proof(dumps, now=NOW, is_pid_alive=lambda _pid: False)
    )
    return _Chain(dumps, monkeypatch)


def _restart_a(chain: _Chain) -> None:
    chain.run("run-a", chain.dump("a", stopping=True).name)
    rr.write_intent([CHAT])
    srr.write_record(["run-a"], stop=False, build=BUILD)


def _stop_then_kill_a(chain: _Chain) -> None:
    """A stop that wrote its mark and its records, then a kill before its orderly end."""
    chain.run("run-a", chain.dump("a", stopping=True).name)
    rr.write_last_stop([CHAT])
    srr.write_record(["run-a"], stop=True, build=BUILD)


@pytest.mark.parametrize(
    ("reach", "by_b", "by_c"),
    [
        # B took nothing: C follows A's records, as a start after a planned restart.
        ("before", [], ["run-a", "chat-a@a"]),
        # B continued A's run: C takes no crash path and gives the chat A left.
        ("during", ["run-a"], ["chat-a@a"]),
        # B's restore ended: C continues the runs B ran, and nothing of A's.
        ("after", ["run-a", "chat-a@a"], ["chat-a@b", "new-b", "run-a+"]),
    ],
)
def test_b_killed_around_its_restore_acts_on_nothing_twice(chain, reach, by_b, by_c):
    _restart_a(chain)
    chain.start("b", reach=reach)
    chain.start("c", reach="after")

    assert sorted(w for b, w in chain.acted if b == "b") == sorted(by_b)
    assert sorted(w for b, w in chain.acted if b == "c") == sorted(by_c)
    assert chain.twice() == []


def test_a_stop_then_a_kill_on_the_same_build_resumes_nothing(chain):
    _stop_then_kill_a(chain)
    chain.start("b", reach="after")

    assert chain.acted == []


def test_a_stop_then_a_kill_on_another_build_resumes_it_once(chain):
    _stop_then_kill_a(chain)
    chain.start("b", reach="after", build=OTHER_BUILD)
    chain.start("c", reach="after", build=OTHER_BUILD)

    assert sorted(w for b, w in chain.acted if b == "b") == ["chat-a@a", "run-a"]
    assert sorted(w for b, w in chain.acted if b == "c") == ["chat-a@b", "new-b", "run-a+"]
    assert chain.twice() == []


def _crash_a(chain: _Chain) -> None:
    """A crashed after its restore, with a fresh heartbeat."""
    a = chain.dump("a")
    chain.run("run-a", a.name)
    a.with_name(a.name + cds.RESTORED_SUFFIX).touch()


@pytest.mark.parametrize("b_dump", ["swept", "never-opened"])
def test_one_crash_is_acted_on_once_when_the_next_starts_dump_is_gone(chain, b_dump):
    """A crashed; B continued its run and restarted; B's dump is swept or never opened."""
    _crash_a(chain)
    b = chain.start("b", reach="after", opens_dump=b_dump == "swept")
    chain.restart(b)
    if b is not None:
        for marker in b.parent.glob(b.name + "*"):
            marker.unlink()  # the next start's sweep, which removes a clean dead dump
    chain.start("c", reach="after")
    chain.start("d", reach="after")

    assert sorted(w for s, w in chain.acted if s == "b") == ["chat-a@a", "run-a"]
    # C follows B's planned records only; A's crash is spent.
    assert sorted(w for s, w in chain.acted if s == "c") == ["chat-a@b", "new-b", "run-a+"]
    assert chain.twice() == []
