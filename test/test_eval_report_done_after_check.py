"""A report case's ``done_s`` is the write time of the output bytes the check judged.

``kirocrew eval run --suite tasks`` judges a report case on a copy of its outputs taken
once the arm has ended and its branch is synced; only after that does it kill what the
agent left running and stop the gateway. ``done_s`` and ``idle_after_done_s`` come
from the write times of the files that copy read, as ``commit_done_s`` comes from the
origin the check judged, so a leftover process that rewrites, replaces or removes an
output must not move them. rfc-builtin-eval.md §10 ("idle after done").
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from pathlib import Path

import pytest

from kiro_crew.eval import tasks
from kiro_crew.eval.arms import ARMS
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the tasks suite is POSIX only")

S2 = (
    Path(__file__).resolve().parents[1]
    / "evals"
    / "tasks"
    / "cases"
    / "simple"
    / "S2-sprint-status"
)


@pytest.fixture(autouse=True)
def _bounded_subprocess_waits(_floor_monkeypatch):
    _floor_monkeypatch.setattr(tasks, "BUILD_TIMEOUT_SECS", default_timeout())
    _floor_monkeypatch.setattr(tasks, "CHECK_TIMEOUT_SECS", default_timeout())


def _host_git_that_signs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put first on PATH a ``git`` whose system config forces signing with a failing signer.

    It reads that config whenever ``GIT_CONFIG_SYSTEM`` is unset, as git falls back
    to its own system file, so it stands in for such a host without touching it.
    """
    config, shim = tmp_path / "host-gitconfig", tmp_path / "host-bin" / "git"
    config.write_text("[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = false\n", encoding="utf-8")
    shim.parent.mkdir()
    fallback, real = shlex.quote(str(config)), shlex.quote(str(shutil.which("git")))
    shim.write_text(
        f'#!/bin/sh\n[ -n "${{GIT_CONFIG_SYSTEM+set}}" ] || GIT_CONFIG_SYSTEM={fallback}\n'
        f'export GIT_CONFIG_SYSTEM\nexec {real} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.parametrize(
    "late_writes, deleted, sync_write, replaced, done, host_signs",
    [
        (0, False, False, False, (1.0, 2.0), False),
        (1, False, False, False, (1.0, 2.0), False),
        (3, False, False, False, (1.0, 2.0), False),
        (0, True, False, False, (1.0, 2.0), False),
        # A rewrite while the branch syncs is what the check judges: done at 33 s.
        (0, False, True, False, (33.0, 0.0), False),
        # Replaced just after its first read once synced: the check judged that read.
        (0, False, False, True, (1.0, 2.0), False),
        (1, False, False, False, (1.0, 2.0), True),
    ],
    ids=[
        "untouched",
        "rewritten-once",
        "rewritten-3-times",
        "deleted",
        "rewritten-in-sync",
        "replaced-after-the-first-read",
        "rewritten-once-on-a-host-that-signs-commits",
    ],
)
def test_a_write_after_the_check_does_not_move_a_report_runs_done_time(
    tmp_path,
    monkeypatch,
    manual_clock,
    late_writes,
    deleted,
    sync_write,
    replaced,
    done,
    host_signs,
):
    manual_clock.install(monkeypatch, tasks)
    if host_signs:
        _host_git_that_signs(tmp_path, monkeypatch)
    # The suite's own git runs on _base_env, which keeps only PATH and the locale;
    # carry the test floor's git config isolation into it too.
    floor = {k: os.environ[k] for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM")}
    real_base_env = tasks._base_env
    monkeypatch.setattr(tasks, "_base_env", lambda: {**real_base_env(), **floor})
    judged: list[bytes] = []
    written: dict[bytes, float] = {}
    synced: list[Path] = []
    started: list[float] = []

    def touch(report: Path, text: str) -> None:
        report.write_text(text, encoding="utf-8")
        stamp = manual_clock.time()
        os.utime(report, (stamp, stamp))
        written[report.read_bytes()] = stamp

    def drive_arm(argv, dirs, env, cap_s, label="arm"):
        # The agent writes the passing report 1 s in and ends at 3 s.
        started.append(manual_clock.time())
        manual_clock.advance(1)
        touch(dirs.repo / "report.md", (S2 / "ref" / "report.md").read_text(encoding="utf-8"))
        manual_clock.advance(2)
        result = {"type": "result", "subtype": "success", "is_error": False}
        stdout = json.dumps({**result, "total_cost_usd": 0.1, "permission_denials": []}) + "\n"
        (dirs.out / f"{label}.stdout").write_text(stdout, encoding="utf-8")
        return tasks.ArmRun(0, stdout, 3.0, killed=False, pgid=UNALLOCATABLE_PID)

    real_check, real_sync, real_open = (
        tasks.run_check,
        tasks.sync_task_branch,
        tasks._with_regular_file,
    )

    def sync_task_branch(repo, origin):
        if sync_write:
            manual_clock.advance(30)
            touch(repo / "report.md", (repo / "report.md").read_text(encoding="utf-8") + "\n")
        synced.append(repo)
        return real_sync(repo, origin)

    def with_regular_file(root, rel, use):
        found = real_open(root, rel, use)
        if replaced and synced and len(written) == 1:
            manual_clock.advance(30)
            touch(synced[0] / rel, (synced[0] / rel).read_text(encoding="utf-8") + "\n")
        return found

    def run_check(case, copied):
        judged.append((copied / "report.md").read_bytes())
        verdict = real_check(case, copied)
        report = synced[0] / "report.md"
        # A job the agent left in its process group touches the report after the
        # check read it (it dies when the runner kills the group).
        for n in range(late_writes):
            manual_clock.advance(30)
            touch(report, report.read_text(encoding="utf-8") + f"\nlate line {n}\n")
        if deleted:
            report.unlink()
        return verdict

    monkeypatch.setattr(ARMS["claude-code"], "binary", lambda: "claude")
    monkeypatch.setattr(tasks, "drive_arm", drive_arm)
    monkeypatch.setattr(tasks, "run_check", run_check)
    monkeypatch.setattr(tasks, "_with_regular_file", with_regular_file)
    monkeypatch.setattr(tasks, "sync_task_branch", sync_task_branch)
    monkeypatch.setattr(tasks, "kill_group", lambda pgid: None)
    monkeypatch.setattr(tasks.Case, "caps", lambda self: tasks.Caps(default_timeout() / 2, 30, 3))
    root, out = tmp_path / "evalroot", tmp_path / "out"
    root.mkdir()

    record = tasks.run_one(
        tasks.load_case(S2), ARMS["claude-code"], 1, root, out, S2.parents[2], "", dict(os.environ)
    )

    assert record["verdict"] == "PASSED"
    assert len(judged) == 1
    # Unless rewritten in the sync, the check judged the write made 1 s into a 3 s
    # arm: done at 1 s, idle for 2 s.
    assert (record["done_s"], record["idle_after_done_s"]) == done
    # The done time is the write time of the bytes the check judged.
    assert record["done_s"] == round(written[judged[0]] - started[0], 1)
