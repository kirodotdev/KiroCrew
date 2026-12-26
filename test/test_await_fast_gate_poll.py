"""The Fast Gate barrier poll, run end to end against a stubbed ``gh`` and a fake clock.

``.github/scripts/await-fast-gate.sh`` is the whole poll ci.yml's ``await-fast-gate``
job runs. test_fast_gate_barrier.py pins the pieces of it -- the identity triple, the
jq selector, the conclusion arms -- and executes those two fragments in isolation.
This file executes the WHOLE script, driving its control flow through every
classification the barrier can reach:

* all green on the first poll                 -> exit 0, releases the matrix;
* a decided non-success conclusion            -> exit 1 at once, naming the run URL;
* a run that never appears                    -> exit 1 the instant the APPEAR budget
                                                 is crossed, not before;
* a run that appears, vanishes, then returns  -> tolerated: the vanish re-enters the
                                                 appear wait and the return concludes it;
* the API failing from the very first tick    -> exit 1 at the TOTAL budget, naming the
                                                 read error: a read that errors proves
                                                 only that the barrier could not look,
                                                 so it never spends the APPEAR budget;
* reads failing past the APPEAR window, then  -> exit 0: the failed reads were never
  a green run                                    counted as an absent run;
* a run seen but never decided                 -> exit 1 at the TOTAL budget (a pending
                                                 fork approval or a run stuck in
                                                 progress);
* a push's gate run evicted from its           -> the barrier proves it with reads only and
  concurrency group before it started             waits to be cancelled, never exiting 0;
                                                 as the probe it records the proof and
                                                 stops; a gate run that started, one with
                                                 no run entering the group at its
                                                 cancellation, a failed gate, an
                                                 unreadable proof and every pull request
                                                 still fail closed.

``.github/scripts/cancel-superseded-run.sh`` runs the barrier as that probe and holds
the workflow's one write. It is driven by the same harness: a proven supersession
makes exactly one POST, to this run's own ``/cancel``; every other outcome makes no
write and exits 0; a refused cancel exits 1; and anything but a push to main is
refused before any call.

Two seams make this run in zero wall-clock time and reproduce the production body
exactly when unset:

* ``AWAIT_FG_NOW`` -- a command printing a fake, advancing epoch, so the budgets are
  reached without waiting. Default: ``date +%s``.
* ``AWAIT_FG_SLEEP`` -- ``:`` (a no-op), so the loop spins. Default: ``sleep``.

``gh`` is a stub on PATH that replays a scripted sequence of ``/actions/workflows/
fast-gate.yml/runs?head_sha=`` responses, one per poll -- exactly how the real barrier
reads a run that is not there yet, then is. The supersession reads (the gate run's
jobs, the branch's run listing) and the cancel are answered from fixed files,
and every call is logged so a test can assert which ones were made. A host without
``jq`` gets a stand-in for the programs the empty-listing cases reach instead of a
skip.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from kiro_crew.subprocess_utf8 import UTF8_TEXT

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO_ROOT / ".github" / "scripts" / "await-fast-gate.sh"

_BRANCH = "feature/mine"
_HEAD_REPO = "kirodotdev/KiroCrew"
_SHA = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
_RUN_ID = "4242"

needs_bash = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None or shutil.which("jq") is None,
    reason="runs the barrier poll under a POSIX bash with jq on PATH",
)


def _run(rid: int, status: str, conclusion: str | None, **extra: object) -> dict:
    return {
        "id": rid,
        "head_branch": _BRANCH,
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://github.com/x/actions/runs/{rid}",
        "head_repository": {"full_name": _HEAD_REPO},
        **extra,
    }


def _page(*runs: dict) -> str:
    return json.dumps({"workflow_runs": list(runs)})


# The jq programs the empty-listing cases reach, for a host without jq (exit 2 on any
# other invocation); a host with jq runs the script's real programs.
_FAST_GATE_JQ = r"""
import json, re, sys

args, flags, named, program = sys.argv[1:], set(), {}, None


def fail():
    sys.stderr.write("jq stand-in: unsupported invocation: %r\n" % (sys.argv[1:],))
    sys.exit(2)


while args:
    a = args.pop(0)
    if a == "--arg":
        name = args.pop(0)
        named[name] = args.pop(0)
    elif a[:1] == "-" and a[1:].isalpha():
        flags.update(a[1:])
    elif program is None:
        program = a
    else:
        fail()


def emit(v):
    print(v if "r" in flags and isinstance(v, str) else json.dumps(v, separators=(",", ":")))


def select_latest(v):
    runs = [r for r in v["workflow_runs"]
            if r["head_branch"] == named["branch"]
            and r["head_repository"]["full_name"] == named["repo"]]
    return [max(runs, key=lambda r: r["id"]) if runs else None]


def as_listing(v):
    return [{"workflow_runs": [r for r in v if r["path"] == ".github/workflows/fast-gate.yml"
                               and r["event"] == named["event"] and r["head_sha"] == named["sha"]]}]


def check_run_ids(v):
    ids = set()
    for page in v:
        for row in page["check_runs"]:
            url = row["details_url"]
            if "/" + named["repo"] + "/actions/runs/" in url:
                rid = url.split("/actions/runs/")[1].split("/")[0]
                if re.fullmatch("[0-9]+", rid):
                    ids.add(rid)
    return sorted(ids)


def id_or_empty(v):
    return [] if v is None else [v["id"]]


FIELDS = {".id": ("id", None), ".status": ("status", None), ".html_url": ("html_url", None),
          '.conclusion // ""': ("conclusion", ""), ".run_attempt // 1": ("run_attempt", 1)}


def field(v):
    key, default = FIELDS[program]
    value = v.get(key)
    return [default if value is None else value]


shape = ("".join(sorted(flags)), sorted(named))
if program is None:
    fail()
elif shape == ("c", ["branch", "repo"]) and "max_by(.id)" in program:
    run = select_latest
elif shape == ("cs", ["event", "sha"]) and "{workflow_runs:" in program:
    run = as_listing
elif shape == ("rs", ["repo"]) and ".check_runs[]?" in program:
    run = check_run_ids
elif shape == ("r", []) and program == ".id? // empty":
    run = id_or_empty
elif shape == ("r", []) and program in FIELDS:
    run = field
else:
    fail()


def inputs():
    text, at = sys.stdin.read(), 0
    while text[at:].strip():
        value, at = json.JSONDecoder().raw_decode(text, len(text) - len(text[at:].lstrip()))
        yield value


for v in [list(inputs())] if "s" in flags else inputs():
    for out in run(v):
        emit(out)
"""


class _Harness:
    """A ``gh`` stub plus a fake clock, driving the script one poll at a time."""

    def __init__(
        self,
        tmp_path: Path,
        pages: list[str],
        *,
        tick: int = 30,
        jobs: str | None = None,
        group: str | None = None,
        cancel_fails: bool = False,
        rate_limit_reset: str | None = None,
        check_runs: str = '{"check_runs": []}',
        named_runs: dict[int, str] | None = None,
        group_reads: list[str] | None = None,
    ) -> None:
        self._dir = tmp_path
        # Each line of this file is one poll's `gh api ...` stdout, consumed in
        # order. The special token __FAIL__ makes the stub exit non-zero with no
        # output -- the real gh's behaviour when the API call errors, which the
        # script swallows with `2>/dev/null || true`.
        self._responses = tmp_path / "gh-responses"
        self._responses.write_text("".join(p + "\n" for p in pages), encoding="utf-8")
        self._cursor = tmp_path / "gh-cursor"
        self._cursor.write_text("0", encoding="utf-8")
        # The supersession reads answer from fixed files (absent = the call fails,
        # so an unexpected read is loud), and every call's argv is logged.
        self._calls = tmp_path / "gh-calls"
        self._calls.write_text("", encoding="utf-8")
        jobs_file = tmp_path / "gh-jobs"
        group_file = tmp_path / "gh-group"
        cancel_fail = tmp_path / "gh-cancel-fails"
        if jobs is not None:
            jobs_file.write_text(jobs, encoding="utf-8")
        if group is not None:
            group_file.write_text(group, encoding="utf-8")
        # `group_reads` answers the group listing one read at a time, in order,
        # repeating the last answer once they run out.
        group_seq = tmp_path / "gh-group-seq"
        group_cursor = tmp_path / "gh-group-cursor"
        if group_reads is not None:
            group_seq.write_text("".join(g + "\n" for g in group_reads), encoding="utf-8")
            group_cursor.write_text("0", encoding="utf-8")
        if cancel_fails:
            cancel_fail.write_text("", encoding="utf-8")
        # `gh api rate_limit --jq ...` is answered with the value its jq would
        # print: the spent REST bucket's reset epoch (absent = the read fails).
        rate_limit_file = tmp_path / "gh-rate-limit"
        if rate_limit_reset is not None:
            rate_limit_file.write_text(rate_limit_reset, encoding="utf-8")
        # The commit's check-runs (default: none, so an empty listing still means
        # no run) and the bare run reads they lead to, one file per run id
        # (absent = the read fails).
        check_runs_file = tmp_path / "gh-check-runs"
        check_runs_file.write_text(check_runs, encoding="utf-8")
        runs_dir = tmp_path / "gh-runs"
        runs_dir.mkdir()
        for rid, body in (named_runs or {}).items():
            (runs_dir / str(rid)).write_text(body, encoding="utf-8")
        if shutil.which("jq") is None:
            program = tmp_path / "jq_stand_in.py"
            program.write_text(_FAST_GATE_JQ, encoding="utf-8")
            jq = tmp_path / "jq"
            jq.write_text(
                f'#!/usr/bin/env bash\nexec "{sys.executable}" -I "{program}" "$@"\n',
                encoding="utf-8",
                newline="\n",
            )
            jq.chmod(0o755)

        # A `gh` that pops the next scripted response for a poll's listing. The
        # last line is reused once the list is exhausted, so a poll past the
        # script keeps the final state rather than erroring on an empty read.
        gh = tmp_path / "gh"
        gh.write_text(
            textwrap.dedent(f"""\
                #!/usr/bin/env bash
                printf '%s\\n' "$*" >> {shlex.quote(str(self._calls))}
                fixed() {{
                  if [ ! -f "$1" ]; then echo "gh: unexpected call: $2" >&2; exit 1; fi
                  if [ "$(cat "$1")" = "__FAIL__" ]; then
                    echo "gh: simulated API failure" >&2
                    exit 1
                  fi
                  cat "$1"
                  exit 0
                }}
                case "$*" in
                  *"/cancel"*)
                    if [ -f {shlex.quote(str(cancel_fail))} ]; then
                      echo "gh: HTTP 409: Cannot cancel a workflow run" >&2
                      exit 1
                    fi
                    exit 0
                    ;;
                  *"/jobs"*) fixed {shlex.quote(str(jobs_file))} jobs ;;
                  *"rate_limit"*) fixed {shlex.quote(str(rate_limit_file))} rate_limit ;;
                  *"/check-runs"*) fixed {shlex.quote(str(check_runs_file))} check-runs ;;
                  *"/actions/runs/"*) a="$*"; id="${{a##*/actions/runs/}}"; fixed "{runs_dir}/${{id%% *}}" run ;;
                  *"head_sha="*) ;;
                  *"fast-gate.yml/runs"*)
                    if [ -f {shlex.quote(str(group_seq))} ]; then
                      n="$(cat {shlex.quote(str(group_cursor))})"
                      total="$(wc -l < {shlex.quote(str(group_seq))})"
                      if [ $((n + 1)) -lt "$total" ]; then echo $((n + 1)) > {shlex.quote(str(group_cursor))}; fi
                      sed -n "$((n + 1))p" {shlex.quote(str(group_seq))}
                      exit 0
                    fi
                    fixed {shlex.quote(str(group_file))} listing ;;
                  *) echo "gh: unexpected call" >&2; exit 1 ;;
                esac
                i="$(cat {shlex.quote(str(self._cursor))})"
                line="$(sed -n "$((i + 1))p" {shlex.quote(str(self._responses))})"
                next=$((i + 1))
                total="$(wc -l < {shlex.quote(str(self._responses))})"
                if [ "$next" -lt "$total" ]; then echo "$next" > {shlex.quote(str(self._cursor))}; fi
                if [ "$line" = "__FAIL__" ]; then
                  echo "gh: simulated API failure" >&2
                  exit 1
                fi
                if [ "$line" = "__RATE_LIMIT__" ]; then
                  echo "gh: API rate limit exceeded for installation ID 1. (HTTP 403)" >&2
                  exit 1
                fi
                printf '%s' "$line"
                """),
            encoding="utf-8",
        )
        gh.chmod(0o755)

        # A clock that advances by `tick` seconds on every call. The script reads
        # it twice per poll (loop-top `elapsed`, and `started` once at entry), and
        # a steady per-call increment is enough to walk elapsed past either budget
        # deterministically -- the test asserts on the exit, not on an exact
        # elapsed value.
        self._clock = tmp_path / "clock"
        self._clock.write_text("0", encoding="utf-8")
        now = tmp_path / "fake-now"
        now.write_text(
            textwrap.dedent(f"""\
                #!/usr/bin/env bash
                t="$(cat {shlex.quote(str(self._clock))})"
                echo "$t"
                echo "$((t + {tick}))" > {shlex.quote(str(self._clock))}
                """),
            encoding="utf-8",
        )
        now.chmod(0o755)
        self._now = now

    def run(
        self,
        *,
        appear_budget: int = 180,
        total_budget: int = 720,
        stall_budget: int = 720,
        event: str = "pull_request",
        branch: str = _BRANCH,
        script: Path = _SCRIPT,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("SUPERSEDED_FILE", None)
        env["PATH"] = f"{self._dir}{os.pathsep}{env.get('PATH', '')}"
        env.update(
            GH_TOKEN="x",
            REPO=_HEAD_REPO,
            SHA=_SHA,
            EVENT=event,
            BRANCH=branch,
            HEAD_REPO=_HEAD_REPO,
            RUN_ID=_RUN_ID,
            APPEAR_BUDGET=str(appear_budget),
            TOTAL_BUDGET=str(total_budget),
            STALL_BUDGET=str(stall_budget),
            # The script splits each seam into words, so a stub is named bare and
            # found on PATH: its path could hold a space.
            AWAIT_FG_NOW=self._now.name,
            AWAIT_FG_SLEEP=":",
            TMPDIR=str(self._dir),
        )
        env.update(extra_env or {})
        return subprocess.run(
            ["bash", str(script)],
            capture_output=True,
            env=env,
            cwd=self._dir,
            **UTF8_TEXT,
        )

    @property
    def calls(self) -> list[str]:
        return self._calls.read_text(encoding="utf-8").splitlines()

    def cancels(self) -> list[str]:
        return [c for c in self.calls if "/cancel" in c]

    def writes(self) -> list[str]:
        return [c for c in self.calls if "--method GET" not in c]


@needs_bash
class TestTheBarrierPollClassifiesEveryOutcome:
    def test_all_green_on_the_first_poll_releases_the_matrix(self, tmp_path: Path) -> None:
        h = _Harness(tmp_path, [_page(_run(10, "completed", "success"))])
        proc = h.run()
        assert proc.returncode == 0, proc.stderr
        assert "Fast Gate passed" in proc.stdout

    @pytest.mark.parametrize(
        "conclusion",
        ["failure", "cancelled", "timed_out", "startup_failure", "neutral", "skipped"],
    )
    def test_a_decided_non_success_fails_at_once_with_the_url(
        self, tmp_path: Path, conclusion: str
    ) -> None:
        h = _Harness(tmp_path, [_page(_run(11, "completed", conclusion))])
        proc = h.run()
        assert proc.returncode == 1, proc.stdout
        assert "::error::" in proc.stdout
        assert f"concluded '{conclusion}'" in proc.stdout
        assert "https://github.com/x/actions/runs/11" in proc.stdout

    def test_a_run_that_never_appears_fails_at_the_appear_window(self, tmp_path: Path) -> None:
        # Empty page every poll. With a 30s tick and a 90s appear budget, the run
        # is declared missing on the poll whose elapsed first reaches 90 -- and
        # the TOTAL budget is never the reason, so its message must not be the one.
        h = _Harness(tmp_path, [_page()], tick=30)
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 1, proc.stdout
        assert "No Fast Gate run found" in proc.stdout
        assert "Failing closed rather than starting the matrix unverified" not in proc.stdout

    def test_a_listing_that_reads_but_cannot_be_parsed_is_not_a_missing_run(
        self, tmp_path: Path
    ) -> None:
        # The read SUCCEEDS and the selector fails. Reporting that as "no run
        # found" sends the author hunting for a Fast Gate run that is probably
        # there, so the two causes are named apart. Still fails closed.
        h = _Harness(tmp_path, ["this is not a listing"], tick=30)
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 1, proc.stdout
        assert "could not be parsed" in proc.stdout
        assert "jq could not select a run" in proc.stdout
        assert "No Fast Gate run found" not in proc.stdout

    def test_a_run_that_appears_then_vanishes_then_returns_recovers(self, tmp_path: Path) -> None:
        # seen once (running), gone (an empty page -- a listing blip), back and
        # green. The vanish must NOT fail: it re-enters the appear wait, which the
        # generous appear budget tolerates, and the return concludes the poll.
        h = _Harness(
            tmp_path,
            [
                _page(_run(12, "in_progress", None)),
                _page(),
                _page(_run(12, "completed", "success")),
            ],
            tick=10,
        )
        proc = h.run(appear_budget=180, total_budget=720)
        assert proc.returncode == 0, proc.stderr
        assert "Fast Gate passed" in proc.stdout

    def test_the_api_failing_every_tick_fails_closed_at_the_total_budget(
        self, tmp_path: Path
    ) -> None:
        # Every poll's gh call errors. A failed read proves only that the barrier
        # could not look, so it must not be reported as "No Fast Gate run found"
        # and must not spend the APPEAR budget. It still fails closed -- at the
        # TOTAL budget, naming the read error and saying the code was not judged.
        h = _Harness(tmp_path, ["__FAIL__"], tick=60)
        proc = h.run(appear_budget=120, total_budget=600)
        assert proc.returncode == 1, proc.stdout
        assert "No Fast Gate run found" not in proc.stdout
        assert "Fast Gate listing unreadable" in proc.stdout
        assert "simulated API failure" in proc.stdout

    def test_a_read_failure_past_the_appear_window_does_not_fail_a_listed_run(
        self, tmp_path: Path
    ) -> None:
        # The listing errors for longer than the APPEAR budget (a rate-limit
        # burst), then answers with a green run. Treating the failed reads as an
        # absent run would fail this commit at the APPEAR window although its
        # Fast Gate run existed the whole time.
        h = _Harness(
            tmp_path,
            ["__FAIL__"] * 6 + [_page(_run(15, "completed", "success"))],
            tick=30,
        )
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 0, proc.stdout
        assert "Fast Gate passed" in proc.stdout
        assert "No Fast Gate run found" not in proc.stdout

    def _listing_reads(self, h: _Harness) -> int:
        return sum("head_sha=" in c for c in h.calls)

    def test_a_spent_rate_limit_waits_once_for_a_reset_inside_the_budget(
        self, tmp_path: Path
    ) -> None:
        # A spent primary limit cannot clear in 10s. With the reset inside the
        # budget, the barrier waits for it once and reads again, instead of
        # retrying every 10s until TOTAL_BUDGET and failing a green gate.
        h = _Harness(
            tmp_path,
            ["__RATE_LIMIT__", _page(_run(16, "completed", "success"))],
            tick=30,
            rate_limit_reset="300",
        )
        proc = h.run(appear_budget=180, total_budget=720)
        assert proc.returncode == 0, proc.stdout
        assert "waiting" in proc.stdout and "for the reset" in proc.stdout
        assert "Fast Gate passed" in proc.stdout
        assert self._listing_reads(h) == 2
        assert h.writes() == []

    def test_a_spent_rate_limit_past_the_budget_fails_at_once_naming_the_reset(
        self, tmp_path: Path
    ) -> None:
        h = _Harness(tmp_path, ["__RATE_LIMIT__"], tick=30, rate_limit_reset="100000")
        proc = h.run(appear_budget=180, total_budget=720)
        assert proc.returncode == 1, proc.stdout
        assert "rate limit is spent and resets in" in proc.stdout
        assert "re-run this job after the reset" in proc.stdout
        assert self._listing_reads(h) == 1

    def test_a_rate_limit_with_no_spent_bucket_keeps_the_short_retry(self, tmp_path: Path) -> None:
        # A secondary limit leaves every bucket with quota, so the jq prints
        # nothing: no reset to wait for, and the 10s retry is kept.
        h = _Harness(
            tmp_path,
            ["__RATE_LIMIT__", "__RATE_LIMIT__", _page(_run(17, "completed", "success"))],
            tick=10,
            rate_limit_reset="",
        )
        proc = h.run(appear_budget=180, total_budget=720)
        assert proc.returncode == 0, proc.stdout
        assert "for the reset" not in proc.stdout
        assert self._listing_reads(h) == 3

    def test_a_pending_fork_approval_keeps_polling_until_the_total_budget(
        self, tmp_path: Path
    ) -> None:
        # completed/action_required is a fork run awaiting maintainer approval:
        # pending, not decided. It must neither release nor fail at once -- it
        # polls until the run is approved (here it never is, so the TOTAL budget
        # ends it, and the message names the approval it was waiting on).
        h = _Harness(
            tmp_path,
            [_page(_run(13, "completed", "action_required"))],
            tick=200,
        )
        proc = h.run(appear_budget=180, total_budget=300)
        assert proc.returncode == 1, proc.stdout
        assert "awaiting maintainer approval" in proc.stdout
        assert "concluded" not in proc.stdout

    def test_a_run_that_stays_in_progress_fails_at_the_total_budget(self, tmp_path: Path) -> None:
        h = _Harness(tmp_path, [_page(_run(14, "in_progress", None))], tick=200)
        proc = h.run(appear_budget=180, total_budget=300)
        assert proc.returncode == 1, proc.stdout
        assert "Failing closed rather than starting the matrix unverified" in proc.stdout
        assert "in_progress" in proc.stdout


def _sleep_recorder(tmp_path: Path) -> tuple[Path, Path]:
    """An ``AWAIT_FG_SLEEP`` that returns at once and logs each requested wait."""
    log = tmp_path / "naps"
    log.write_text("", encoding="utf-8")
    rec = tmp_path / "record-nap"
    rec.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$1\" >> {shlex.quote(str(log))}\n", encoding="utf-8"
    )
    rec.chmod(0o755)
    return rec, log


def _advancing_sleep(tmp_path: Path) -> tuple[Path, Path]:
    """An ``AWAIT_FG_SLEEP`` that logs each requested wait and moves the fake clock by it."""
    log = tmp_path / "naps"
    log.write_text("", encoding="utf-8")
    clock = tmp_path / "clock"
    rec = tmp_path / "advance-nap"
    rec.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$1\" >> {shlex.quote(str(log))}\n"
        f'echo "$(( $(cat {shlex.quote(str(clock))}) + $1 ))" > {shlex.quote(str(clock))}\n',
        encoding="utf-8",
    )
    rec.chmod(0o755)
    return rec, log


def _script_number(name: str, script: Path = _SCRIPT) -> int:
    """The one bare ``NAME=<digits>`` assignment a script makes: a production value, not a seam."""
    found = re.findall(rf"^{name}=(\d+)$", script.read_text(encoding="utf-8"), flags=re.MULTILINE)
    assert len(found) == 1, f"{name} is assigned {len(found)} time(s) in {script.name}"
    return int(found[0])


_POLL = _script_number("POLL_INTERVAL")
_PROBE_POLL = _script_number("PROBE_POLL_INTERVAL")
# The wait a missing run and a failed read start from, shorter than either poll.
_STARTUP_NAP = 10


def _elapsed_at_exit(stdout: str, phrase: str) -> int:
    found = re.search(rf"{phrase} (\d+)s", stdout)
    assert found, stdout
    return int(found.group(1))


@needs_bash
class TestThePollInterval:
    def test_a_pending_run_is_polled_at_the_interval_and_a_missing_one_sooner(
        self, tmp_path: Path
    ) -> None:
        # The listed-but-pending wait is the one that sets the barrier's REST
        # volume; the start-up race keeps its short wait.
        rec, log = _sleep_recorder(tmp_path)
        h = _Harness(
            tmp_path,
            [
                _page(),
                _page(_run(16, "in_progress", None)),
                _page(_run(16, "in_progress", None)),
                _page(_run(16, "completed", "success")),
            ],
            tick=1,
        )
        proc = h.run(extra_env={"AWAIT_FG_SLEEP": rec.name})
        assert proc.returncode == 0, proc.stdout
        assert log.read_text(encoding="utf-8").split() == [
            str(_STARTUP_NAP),
            str(_POLL),
            str(_POLL),
        ]
        assert _STARTUP_NAP < _PROBE_POLL <= _POLL

    @pytest.mark.parametrize("tick", [13, 25, 59])
    def test_no_pending_wait_oversleeps_the_budget(self, tmp_path: Path, tick: int) -> None:
        # The fake clock moves `tick` seconds per poll and not at all across a
        # wait, so the poll numbered k runs at k * tick. Each wait is the interval
        # unless less than that is left of the budget, and then it is what is
        # left: the poll after it is the one at the budget, never one interval on.
        budget = 720
        rec, log = _sleep_recorder(tmp_path)
        h = _Harness(tmp_path, [_page(_run(17, "in_progress", None))], tick=tick)
        # The STALL budget is put out of reach, so the clamp to it stays out of
        # these waits and the one under test is the clamp to the deadline.
        proc = h.run(
            total_budget=budget, stall_budget=budget * 10, extra_env={"AWAIT_FG_SLEEP": rec.name}
        )
        assert proc.returncode == 1, proc.stdout
        naps = [int(n) for n in log.read_text(encoding="utf-8").split()]
        assert naps == [min(_POLL, budget - tick * k) for k in range(1, len(naps) + 1)]
        assert naps and all(n > 0 for n in naps)
        failed_at = _elapsed_at_exit(proc.stdout, "still 'in_progress' after")
        assert failed_at == tick * (len(naps) + 1)
        assert budget <= failed_at < budget + tick

    @pytest.mark.parametrize("status", ["pending", "in_progress"])
    def test_a_gate_that_never_reports_fails_at_the_budget_whatever_the_interval(
        self, tmp_path: Path, status: str
    ) -> None:
        # Real waits this time: the clock moves by each wait the script asks for
        # and by nothing else. The budget falls between two polls of a plain
        # interval, and the exit still lands on it to the second, so the interval
        # decides how many reads the wait costs and not how long a gate that never
        # reports holds the job.
        budget = 35 * _POLL + _POLL // 2
        rec, _log = _advancing_sleep(tmp_path)
        h = _Harness(tmp_path, [_page(_run(18, status, None))], tick=0)
        proc = h.run(
            total_budget=budget, stall_budget=budget * 10, extra_env={"AWAIT_FG_SLEEP": rec.name}
        )
        assert proc.returncode == 1, proc.stdout
        assert _elapsed_at_exit(proc.stdout, f"still '{status}' after") == budget
        # One read per interval, and the one the clamp to the budget adds.
        assert sum("head_sha=" in c for c in h.calls) == budget // _POLL + 2

    def test_a_lagging_green_gate_is_released_at_the_stall_budget_not_an_interval_later(
        self, tmp_path: Path
    ) -> None:
        # The STALL budget falls between two polls of a plain interval; the jobs
        # read that releases a gate whose status lags its green jobs still happens
        # on it to the second.
        stall = 12 * _POLL + _POLL // 2
        rec, _log = _advancing_sleep(tmp_path)
        h = _Harness(
            tmp_path,
            [_page(_run(19, "in_progress", None))],
            tick=0,
            jobs=_jobs(("completed", "success", _LONG_DONE)),
        )
        (tmp_path / "clock").write_text(str(_CLOCK_LATER), encoding="utf-8")
        proc = h.run(
            stall_budget=stall, total_budget=stall * 3, extra_env={"AWAIT_FG_SLEEP": rec.name}
        )
        assert proc.returncode == 0, proc.stdout
        assert _elapsed_at_exit(proc.stdout, "still reads 'in_progress' after") == stall

    def test_the_probe_polls_at_its_own_interval(self, tmp_path: Path) -> None:
        rec, log = _sleep_recorder(tmp_path)
        h = _Harness(
            tmp_path,
            [
                _page(_run(16, "queued", None)),
                _page(_run(16, "in_progress", None)),
                _page(_run(16, "completed", "success")),
            ],
            tick=1,
        )
        proc = h.run(
            extra_env={"AWAIT_FG_SLEEP": rec.name, "SUPERSEDED_FILE": str(tmp_path / "proof")}
        )
        assert proc.returncode == 0, proc.stdout
        assert log.read_text(encoding="utf-8").split() == [str(_PROBE_POLL), str(_PROBE_POLL)]

    def test_the_cancel_wait_covers_the_probe_finding_the_proof_and_the_cancel_landing(
        self,
    ) -> None:
        # The barrier proves a supersession and waits CANCEL_WAIT. The probe is in
        # another job on its own phase, so it reads the same proof up to one of its
        # intervals later, and the cancel it then sends may take LAND_BUDGET to land.
        # A wait shorter than the two together fails a superseded run closed that
        # was about to be cancelled.
        cancel_wait = _script_number("CANCEL_WAIT")
        land = _script_number("LAND_BUDGET", _CANCEL_SCRIPT)
        assert cancel_wait >= _PROBE_POLL + land, (cancel_wait, _PROBE_POLL, land)


# A run whose status lags its jobs: every job is done and green, the run still
# reads in_progress. The fake clock starts well after the jobs finished.
_LONG_DONE = "2026-10-27T13:32:33Z"
_CLOCK_LATER = 1793190000  # about 23 hours after _LONG_DONE


def _jobs(*rows: tuple[str, str | None, str | None]) -> str:
    jobs = [
        {"id": i, "status": status, "conclusion": conclusion, "completed_at": done}
        for i, (status, conclusion, done) in enumerate(rows, 1)
    ]
    return json.dumps({"total_count": len(jobs), "jobs": jobs})


@needs_bash
class TestARunWhoseStatusLagsItsJobs:
    def _lagging(
        self, tmp_path: Path, jobs: str
    ) -> tuple[_Harness, subprocess.CompletedProcess[str]]:
        h = _Harness(tmp_path, [_page(_run(16, "in_progress", None))], tick=200, jobs=jobs)
        (tmp_path / "clock").write_text(str(_CLOCK_LATER), encoding="utf-8")
        return h, h.run(appear_budget=180, total_budget=300)

    def test_all_jobs_green_releases_the_matrix_at_the_total_budget(self, tmp_path: Path) -> None:
        h, proc = self._lagging(
            tmp_path,
            _jobs(("completed", "success", _LONG_DONE), ("completed", "skipped", _LONG_DONE)),
        )
        assert proc.returncode == 0, proc.stdout
        assert "has not rolled them up into the run yet" in proc.stdout
        assert "Releasing the heavy jobs" in proc.stdout
        assert h.writes() == [], h.calls
        assert any("/actions/runs/16/attempts/1/jobs" in c for c in h.calls), h.calls

    @pytest.mark.parametrize(
        "rows",
        [
            # A job still running.
            (("completed", "success", _LONG_DONE), ("in_progress", None, None)),
            # A job that failed.
            (("completed", "success", _LONG_DONE), ("completed", "failure", _LONG_DONE)),
            # Nothing but skips: no gate actually ran.
            (("completed", "skipped", _LONG_DONE),),
        ],
    )
    def test_an_unfinished_or_failed_job_still_fails_closed(
        self, tmp_path: Path, rows: tuple[tuple[str, str | None, str | None], ...]
    ) -> None:
        _h, proc = self._lagging(tmp_path, _jobs(*rows))
        assert proc.returncode == 1, proc.stdout
        assert "Failing closed rather than starting the matrix unverified" in proc.stdout
        # Whatever the condition was, the log says the jobs were read and did
        # not prove the run green. Without this line the fail-closed exit is
        # indistinguishable from the jobs never having been consulted, and the
        # only error names the run-level status, which is not what withheld the
        # release.
        assert "its jobs do not prove it green" in proc.stdout

    def test_a_job_that_is_not_green_is_named_in_the_decline(self, tmp_path: Path) -> None:
        # The offending job is identified, so the author does not have to replay
        # the jobs endpoint by hand to find out which one held the gate.
        _h, proc = self._lagging(
            tmp_path,
            _jobs(("completed", "success", _LONG_DONE), ("in_progress", None, None)),
        )
        assert proc.returncode == 1, proc.stdout
        assert "1 of 2 job(s) are not completed-green" in proc.stdout
        # The id pins which job it was: the fixtures carry no name, so this is
        # the `.id` side of the `.name // .id` fallback.
        assert "2=in_progress/null" in proc.stdout

    def test_an_all_skipped_attempt_says_no_gate_ran(self, tmp_path: Path) -> None:
        _h, proc = self._lagging(tmp_path, _jobs(("completed", "skipped", _LONG_DONE)))
        assert proc.returncode == 1, proc.stdout
        assert "were skipped, so no gate ran" in proc.stdout

    def test_the_named_job_is_identified_by_name(self, tmp_path: Path) -> None:
        # The `.name // .id` fallback: with a name present it is the name that
        # reaches the log, not the id.
        jobs = json.dumps(
            {
                "total_count": 1,
                "jobs": [
                    {"id": 7, "name": "Source Gates", "status": "in_progress"},
                ],
            }
        )
        _h, proc = self._lagging(tmp_path, jobs)
        assert proc.returncode == 1, proc.stdout
        assert "Source Gates=in_progress/null" in proc.stdout

    # Every line ending, not just "\n": the runner reads a workflow command at
    # the start of a line, and a CR-only collapse would leave that reachable.
    @pytest.mark.parametrize("break_", ["\n", "\r", "\r\n"])
    def test_a_job_name_cannot_break_the_warning_onto_a_second_line(
        self, tmp_path: Path, break_: str
    ) -> None:
        # `jq -r` prints an embedded line ending as a real break, which would cut
        # the annotation short and leave the remainder to be read as another
        # runner command. The reason has to survive as one line to be any use.
        jobs = json.dumps(
            {
                "total_count": 1,
                "jobs": [
                    {
                        "id": 8,
                        "name": f"gate{break_}::stop-commands::x",
                        "status": "in_progress",
                    },
                ],
            }
        )
        _h, proc = self._lagging(tmp_path, jobs)
        assert proc.returncode == 1, proc.stdout
        assert "gate ::stop-commands::x=in_progress/null" in proc.stdout
        assert not any(
            line.startswith("::stop-commands::") for line in proc.stdout.splitlines()
        ), proc.stdout
        # The fail-closed error is still the last word on the run.
        assert "Failing closed rather than starting the matrix unverified" in proc.stdout

    def test_total_count_cannot_break_the_warning_onto_a_second_line(self, tmp_path: Path) -> None:
        # total_count is interpolated too, and comes from the API rather than the
        # workflow. The collapse is applied to the whole verdict so that no field
        # reached by any branch can reopen the second line.
        jobs = json.dumps({"total_count": "1\n::stop-commands::x", "jobs": []})
        _h, proc = self._lagging(tmp_path, jobs)
        assert proc.returncode == 1, proc.stdout
        assert not any(
            line.startswith("::stop-commands::") for line in proc.stdout.splitlines()
        ), proc.stdout

    def test_an_unparseable_completed_at_names_the_missing_date(self, tmp_path: Path) -> None:
        # A present but non-ISO completed_at drops out of the parsed set instead
        # of erroring the whole program, which would have reported the catch-all
        # "could not be parsed" over the real reason.
        _h, proc = self._lagging(tmp_path, _jobs(("completed", "success", "bogus")))
        assert proc.returncode == 1, proc.stdout
        assert "1 of 1 job(s) report no completed_at" in proc.stdout
        assert "could not be parsed" not in proc.stdout

    def test_a_job_with_no_completed_at_says_so(self, tmp_path: Path) -> None:
        _h, proc = self._lagging(tmp_path, _jobs(("completed", "success", None)))
        assert proc.returncode == 1, proc.stdout
        assert "1 of 1 job(s) report no completed_at" in proc.stdout

    def test_an_unparseable_jobs_body_says_it_could_not_be_parsed(self, tmp_path: Path) -> None:
        # The jq pipeline's catch-all. It must still decline, and say which.
        _h, proc = self._lagging(tmp_path, "this is not json")
        assert proc.returncode == 1, proc.stdout
        assert "the jobs read could not be parsed" in proc.stdout
        assert "Failing closed rather than starting the matrix unverified" in proc.stdout

    def test_no_jobs_still_fails_closed(self, tmp_path: Path) -> None:
        _h, proc = self._lagging(tmp_path, json.dumps({"total_count": 0, "jobs": []}))
        assert proc.returncode == 1, proc.stdout
        assert "against total_count=0" in proc.stdout

    def test_jobs_that_only_just_finished_are_not_trusted_yet(self, tmp_path: Path) -> None:
        # The fake clock reads seconds after the last job finished: a job that
        # `needs:` the others may not have been created yet.
        h = _Harness(
            tmp_path,
            [_page(_run(17, "in_progress", None))],
            tick=1,
            jobs=_jobs(("completed", "success", _LONG_DONE)),
        )
        (tmp_path / "clock").write_text("1793107953", encoding="utf-8")
        proc = h.run(appear_budget=1, total_budget=5)
        assert proc.returncode == 1, proc.stdout
        assert "inside the 60s settle" in proc.stdout
        assert "Failing closed rather than starting the matrix unverified" in proc.stdout

    def test_a_rerun_attempt_still_fails_closed(self, tmp_path: Path) -> None:
        # A rerun of one job lists only that job; a job that failed in the
        # first attempt and was not rerun is absent from it.
        h = _Harness(
            tmp_path,
            [_page(_run(18, "in_progress", None, run_attempt=2))],
            tick=200,
            jobs=_jobs(("completed", "success", _LONG_DONE)),
        )
        (tmp_path / "clock").write_text(str(_CLOCK_LATER), encoding="utf-8")
        proc = h.run(appear_budget=180, total_budget=300)
        assert proc.returncode == 1, proc.stdout
        assert "is on attempt 2" in proc.stdout
        assert not any("/jobs" in c for c in h.calls), h.calls

    def test_an_unreadable_jobs_list_still_fails_closed(self, tmp_path: Path) -> None:
        _h, proc = self._lagging(tmp_path, "__FAIL__")
        assert proc.returncode == 1, proc.stdout
        assert "Could not read the jobs of Fast Gate run 16" in proc.stdout


_FG_PATH = ".github/workflows/fast-gate.yml"


def _check_runs(*run_ids: int) -> str:
    """The commit's check-runs: one Actions job per run id, plus a check-run posted
    through the API that links its own page and names no run."""
    rows = [
        {"details_url": f"https://github.com/{_HEAD_REPO}/actions/runs/{rid}/job/{rid}0"}
        for rid in run_ids
    ]
    rows.append({"details_url": "https://example.com/report/1"})
    return json.dumps({"total_count": len(rows), "check_runs": rows})


def _named(rid: int, path: str = _FG_PATH, **extra: object) -> str:
    fields: dict[str, object] = {"path": path, "event": "pull_request", "head_sha": _SHA}
    fields.update(extra)
    return json.dumps(_run(rid, "completed", "success", **fields))


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="runs the barrier poll under a POSIX bash",
)
class TestAnEmptyListingIsReadThroughTheCheckRuns:
    """The head_sha listing can answer no runs for a commit whose runs exist, so
    from the APPEAR budget on an empty listing is read through the commit's
    check-runs before the barrier calls the run missing."""

    def _check_run_calls(self, h: _Harness) -> list[str]:
        return [c for c in h.calls if "/check-runs" in c]

    def test_a_run_the_check_runs_name_releases_the_matrix(self, tmp_path: Path) -> None:
        h = _Harness(
            tmp_path,
            [_page()],
            tick=30,
            check_runs=_check_runs(50, 51),
            named_runs={50: _named(50), 51: _named(51, path=".github/workflows/ci.yml")},
        )
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "Fast Gate passed" in proc.stdout
        assert "https://github.com/x/actions/runs/50" in proc.stdout
        assert h.writes() == [], h.writes()

    @pytest.mark.parametrize(
        "colliding",
        [
            {"head_branch": _BRANCH, "head_repository": {"full_name": "a-fork/KiroCrew"}},
            {"head_branch": "someone/else"},
        ],
        ids=["fork-reusing-the-branch-name", "another-branch-on-this-head"],
    )
    def test_a_listing_naming_only_a_colliding_run_reads_the_check_runs(
        self, tmp_path: Path, colliding: dict
    ) -> None:
        # The listing is not empty: it answers a run that shares this head and
        # fails the identity filter, while omitting this commit's own run. For
        # this job that is just as empty as no answer at all, so the fallback
        # must still run -- keyed on the selector's verdict, not the listing's
        # length.
        h = _Harness(
            tmp_path,
            [_page(_run(99, "completed", "failure", **colliding))],
            tick=30,
            check_runs=_check_runs(50),
            named_runs={50: _named(50)},
        )
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "Fast Gate passed" in proc.stdout
        assert "https://github.com/x/actions/runs/50" in proc.stdout
        assert "No Fast Gate run found" not in proc.stdout

    @pytest.mark.parametrize(
        "named",
        [
            {51: _named(51, path=".github/workflows/ci.yml")},
            {51: _named(51, event="push")},
            {51: _named(51, head_sha="1" * 40)},
            {51: _named(51, head_branch="someone/else")},
        ],
        ids=["other-workflow", "other-event", "other-head", "other-branch"],
    )
    def test_check_runs_naming_no_fast_gate_run_keep_the_missing_verdict(
        self, tmp_path: Path, named: dict[int, str]
    ) -> None:
        h = _Harness(tmp_path, [_page()], tick=30, check_runs=_check_runs(51), named_runs=named)
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 1, proc.stdout
        assert "No Fast Gate run found" in proc.stdout
        assert len(self._check_run_calls(h)) == 1, h.calls

    @pytest.mark.parametrize("unreadable", ["run", "check-runs"])
    def test_an_unreadable_named_run_is_unknown_never_missing(
        self, tmp_path: Path, unreadable: str
    ) -> None:
        # Run 50 has no answer file, so its read fails; or the check-runs read fails.
        check_runs = "__FAIL__" if unreadable == "check-runs" else _check_runs(50)
        h = _Harness(tmp_path, [_page()], tick=60, check_runs=check_runs)
        proc = h.run(appear_budget=120, total_budget=600)
        assert proc.returncode == 1, proc.stdout
        assert "No Fast Gate run found" not in proc.stdout
        assert "Fast Gate listing unreadable" in proc.stdout
        assert "check-runs read failed" in proc.stdout
        polls = [c for c in h.calls if "head_sha=" in c]
        assert len(polls) > 2, "the unreadable fallback must keep polling like a failed read"

    def test_an_unreadable_named_run_ends_at_the_stall_budget(self, tmp_path: Path) -> None:
        # A failed fallback read is a failed read: the STALL budget counts from the
        # last listing read that answered, so it ends long before the TOTAL budget.
        h = _Harness(tmp_path, [_page()], tick=60, check_runs=_check_runs(50))
        proc = h.run(appear_budget=120, stall_budget=300, total_budget=2100)
        assert proc.returncode == 1, proc.stdout
        assert "Fast Gate listing unreadable" in proc.stdout
        assert "No Fast Gate run found" not in proc.stdout
        ended = re.search(r"Fast Gate listing unreadable after (\d+)s", proc.stdout)
        assert ended and 300 <= int(ended.group(1)) < 2100, proc.stdout

    def test_a_pending_named_run_walks_the_check_runs_once(self, tmp_path: Path) -> None:
        # A run the check-runs name but that is still going keeps the poll
        # under the TOTAL budget, and the listing stays empty the whole time.
        # Walking the check-runs again on every one of those polls would spend
        # one read per run the commit names, each time; the id is fixed for this
        # commit, so later polls read that one run instead.
        pending = json.dumps(
            _run(50, "in_progress", None, path=_FG_PATH, event="pull_request", head_sha=_SHA)
        )
        h = _Harness(
            tmp_path, [_page()], tick=60, check_runs=_check_runs(50), named_runs={50: pending}
        )
        proc = h.run(appear_budget=120, total_budget=600)
        assert proc.returncode == 1, proc.stdout
        assert "No Fast Gate run found" not in proc.stdout
        assert len(self._check_run_calls(h)) == 1, h.calls
        run_reads = [c for c in h.calls if "/actions/runs/50" in c and "/jobs" not in c]
        assert len(run_reads) >= 3, h.calls

    def test_no_check_runs_read_before_the_appear_budget(self, tmp_path: Path) -> None:
        # Polls at elapsed 30 and 60 only retry; the poll at 90 reads the check-runs
        # once, and finds nothing, which is the verdict.
        h = _Harness(tmp_path, [_page()], tick=30)
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 1, proc.stdout
        assert "No Fast Gate run found" in proc.stdout
        polls = [i for i, c in enumerate(h.calls) if "head_sha=" in c]
        reads = [i for i, c in enumerate(h.calls) if "/check-runs" in c]
        assert len(polls) == 3 and len(reads) == 1, h.calls
        assert reads[0] > polls[-1], h.calls

    def test_a_listed_run_past_the_appear_budget_reads_no_check_runs(self, tmp_path: Path) -> None:
        h = _Harness(
            tmp_path,
            [_page(_run(12, "in_progress", None)), _page(_run(12, "completed", "success"))],
            tick=100,
        )
        proc = h.run(appear_budget=90, total_budget=720)
        assert proc.returncode == 0, proc.stdout
        assert self._check_run_calls(h) == [], h.calls


# Shaped on a real eviction: the gate run for this commit waited in Fast Gate's
# group behind an older run that held the running slot, and the next push's run
# entered the group one second before this one was cancelled.
_CREATED = "2026-10-14T15:16:53Z"
_CANCELLED = "2026-10-14T15:26:18Z"
_EVICTOR_START = "2026-10-14T15:26:17Z"
_OLDER_START = "2026-10-14T15:09:49Z"
_LONG_AFTER = "2026-10-14T15:40:00Z"
_NO_JOBS = json.dumps({"total_count": 0, "jobs": []})
_RAN_JOBS = json.dumps({"total_count": 15, "jobs": [{"id": 1}]})
_MAIN = "main"
_CANCEL_SCRIPT = _REPO_ROOT / ".github" / "scripts" / "cancel-superseded-run.sh"


def _gate(conclusion: str = "cancelled") -> dict:
    return _run(
        20,
        "completed",
        conclusion,
        event="push",
        head_branch=_MAIN,
        run_attempt=1,
        head_sha=_SHA,
        created_at=_CREATED,
        updated_at=_CANCELLED,
        run_started_at=_CREATED,
    )


def _other(rid: int, started: str, sha: str) -> dict:
    return _run(
        rid,
        "queued",
        None,
        event="push",
        head_branch=_MAIN,
        run_attempt=1,
        head_sha=sha,
        created_at=started,
        updated_at=started,
        run_started_at=started,
    )


_OLDER = _other(10, _OLDER_START, "1" * 40)
_EVICTOR = _other(30, _EVICTOR_START, "2" * 40)
_LATER = _other(31, "2026-10-14T15:26:37Z", "4" * 40)


@needs_bash
class TestASupersededPushGateIsCancelledNotFailed:
    """The barrier proves the eviction, then waits read-only to be cancelled."""

    def test_a_push_gate_evicted_before_it_started_waits_to_be_cancelled(
        self, tmp_path: Path
    ) -> None:
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _OLDER, _EVICTOR, _LATER),
        )
        proc = h.run(event="push", branch=_MAIN)
        # The barrier only reads: the cancel is the cancel job's, not this one's.
        assert h.writes() == [], h.calls
        assert "evicted from its concurrency group" in proc.stdout
        assert "Cancel Superseded Run" in proc.stdout
        # The run named is the one that started closest to the cancellation, not
        # a later push that also falls inside the slack window.
        assert "https://github.com/x/actions/runs/30" in proc.stdout
        assert "https://github.com/x/actions/runs/31" not in proc.stdout
        # On a runner the cancel job's cancel ends this job mid-wait. If it never
        # lands, the barrier still fails closed: it never releases the matrix.
        assert proc.returncode == 1, proc.stdout
        assert "Fast Gate passed" not in proc.stdout
        assert "was not cancelled within 150s" in proc.stdout

    def test_the_probe_records_the_proof_and_stops_without_waiting(self, tmp_path: Path) -> None:
        proof = tmp_path / "proof"
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _OLDER, _EVICTOR, _LATER),
        )
        proc = h.run(event="push", branch=_MAIN, extra_env={"SUPERSEDED_FILE": str(proof)})
        assert proc.returncode == 1, proc.stdout
        assert h.writes() == [], h.calls
        recorded = proof.read_text(encoding="utf-8")
        assert "https://github.com/x/actions/runs/20 never started" in recorded
        assert "https://github.com/x/actions/runs/30" in recorded
        assert "was not cancelled within" not in proc.stdout
        assert "Fast Gate passed" not in proc.stdout

    def _group_reads(self, h: _Harness) -> int:
        return sum("fast-gate.yml/runs" in c and "head_sha=" not in c for c in h.calls)

    def test_an_evictor_the_listing_shows_only_on_a_later_read_is_still_found(
        self, tmp_path: Path
    ) -> None:
        # The run that evicts the gate enters the group at the cancel, and the
        # listing read right then does not show it yet.
        proof = tmp_path / "proof"
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group_reads=[_page(_gate(), _OLDER), _page(_gate(), _OLDER, _EVICTOR)],
        )
        proc = h.run(event="push", branch=_MAIN, extra_env={"SUPERSEDED_FILE": str(proof)})
        assert proc.returncode == 1, proc.stdout
        assert "https://github.com/x/actions/runs/30" in proof.read_text(encoding="utf-8")
        assert self._group_reads(h) == 2, h.calls
        assert h.writes() == [], h.calls

    def test_a_listing_that_never_shows_an_evictor_is_given_up_inside_the_slack(
        self, tmp_path: Path
    ) -> None:
        slack = _script_number("SUPERSEDE_SLACK")
        relist = _script_number("SUPERSEDE_RELIST")
        nap, naps = _advancing_sleep(tmp_path)
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            tick=0,
            jobs=_NO_JOBS,
            group=_page(_gate(), _OLDER),
        )
        proc = h.run(event="push", branch=_MAIN, extra_env={"AWAIT_FG_SLEEP": nap.name})
        assert proc.returncode == 1, proc.stdout
        assert "concluded 'cancelled'" in proc.stdout
        # Only the sleep moves the clock, so the listing is read once at the start
        # of the window and once per re-list wait until the window closes.
        assert naps.read_text(encoding="utf-8").split() == [str(relist)] * (slack // relist)
        assert self._group_reads(h) == slack // relist + 1, h.calls

    def test_a_gate_that_started_is_never_re_listed(self, tmp_path: Path) -> None:
        h = _Harness(tmp_path, [_page(_gate())], jobs=_RAN_JOBS, group=_page(_gate(), _OLDER))
        proc = h.run(event="push", branch=_MAIN)
        assert proc.returncode == 1, proc.stdout
        assert self._group_reads(h) == 0, h.calls

    @pytest.mark.parametrize("conclusion", ["success", "failure"])
    def test_the_probe_switch_never_changes_a_decided_gate(
        self, tmp_path: Path, conclusion: str
    ) -> None:
        proof = tmp_path / "proof"
        h = _Harness(tmp_path, [_page(_gate(conclusion))], jobs=_NO_JOBS)
        proc = h.run(event="push", branch=_MAIN, extra_env={"SUPERSEDED_FILE": str(proof)})
        assert proc.returncode == (0 if conclusion == "success" else 1), proc.stdout
        assert not proof.exists()

    def test_a_push_gate_that_started_and_was_cancelled_still_fails_closed(
        self, tmp_path: Path
    ) -> None:
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_RAN_JOBS,
            group=_page(_gate(), _OLDER, _EVICTOR),
        )
        proc = h.run(event="push", branch=_MAIN)
        assert proc.returncode == 1, proc.stdout
        assert "concluded 'cancelled'" in proc.stdout
        assert h.cancels() == [], h.calls

    def test_a_push_gate_cancelled_with_no_run_entering_its_group_fails_closed(
        self, tmp_path: Path
    ) -> None:
        # Never started, but no run arrived while it waited: the older run started
        # before it was created and the other one long after it was cancelled. That
        # is a cancel of this commit's gate, not an eviction.
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _OLDER, _other(40, _LONG_AFTER, "3" * 40)),
        )
        proc = h.run(event="push", branch=_MAIN)
        assert proc.returncode == 1, proc.stdout
        assert "concluded 'cancelled'" in proc.stdout
        assert h.cancels() == [], h.calls

    def test_a_failed_push_gate_fails_closed_without_reading_further(self, tmp_path: Path) -> None:
        h = _Harness(tmp_path, [_page(_gate("failure"))], jobs=_NO_JOBS)
        proc = h.run(event="push", branch=_MAIN)
        assert proc.returncode == 1, proc.stdout
        assert "concluded 'failure'" in proc.stdout
        assert len(h.calls) == 1 and "head_sha=" in h.calls[0], h.calls

    def test_a_pull_request_cancel_is_unchanged(self, tmp_path: Path) -> None:
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _OLDER, _EVICTOR),
        )
        proc = h.run(event="pull_request", branch=_MAIN)
        assert proc.returncode == 1, proc.stdout
        assert "concluded 'cancelled'" in proc.stdout
        assert len(h.calls) == 1 and "head_sha=" in h.calls[0], h.calls

    @pytest.mark.parametrize("unreadable", ["jobs", "group"])
    def test_an_unreadable_proof_fails_closed(self, tmp_path: Path, unreadable: str) -> None:
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs="__FAIL__" if unreadable == "jobs" else _NO_JOBS,
            group="__FAIL__" if unreadable == "group" else _page(_gate(), _EVICTOR),
        )
        proc = h.run(event="push", branch=_MAIN)
        assert proc.returncode == 1, proc.stdout
        assert "concluded 'cancelled'" in proc.stdout
        assert "not treated as superseded" in proc.stdout
        assert h.cancels() == [], h.calls

    def test_the_barrier_never_cancels_even_when_the_proof_holds(self, tmp_path: Path) -> None:
        # The barrier's token is read-only on every event, so the proof only ever
        # makes it wait; a refused or absent cancel cannot change its outcome.
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _EVICTOR),
            cancel_fails=True,
        )
        proc = h.run(event="push", branch=_MAIN)
        assert h.cancels() == [], h.calls
        assert proc.returncode == 1, proc.stdout


def _probe_lines_are_not_annotations(stdout: str) -> None:
    # The probe's `::error::`/`::warning::` lines belong to Await Fast Gate; in the
    # cancel job they are shown indented, so the runner does not raise them twice.
    for line in stdout.splitlines():
        if "probe|" in line:
            assert line.startswith("  probe| "), line


@needs_bash
class TestTheCancelJobCancelsOnlyAProvenSupersession:
    """cancel-superseded-run.sh: the workflow's one write, behind the barrier's proof."""

    def test_a_proven_supersession_cancels_this_run_once(self, tmp_path: Path) -> None:
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _OLDER, _EVICTOR, _LATER),
        )
        proc = h.run(event="push", branch=_MAIN, script=_CANCEL_SCRIPT)
        assert h.writes() == [
            f"api --method POST repos/{_HEAD_REPO}/actions/runs/{_RUN_ID}/cancel"
        ], h.calls
        assert "::warning::Fast Gate run https://github.com/x/actions/runs/20" in proc.stdout
        assert "https://github.com/x/actions/runs/30" in proc.stdout
        # On a runner the cancel ends this job. If it never lands, the job says so
        # and exits non-zero; it never reports success after asking.
        assert proc.returncode == 1, proc.stdout
        assert "still running after 90s" in proc.stdout
        _probe_lines_are_not_annotations(proc.stdout)
        # Its working files are gone.
        assert not list(tmp_path.glob("cancel-superseded.*")), list(tmp_path.iterdir())

    def test_an_evictor_listed_only_after_the_first_read_is_still_cancelled(
        self, tmp_path: Path
    ) -> None:
        # The probe reads right after the cancel, before the listing shows the
        # run that entered the group; the barrier reads a poll later and sees it.
        # Both have to name the same verdict, so the cancel job still cancels.
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group_reads=[_page(_gate(), _OLDER), _page(_gate(), _OLDER, _EVICTOR)],
        )
        proc = h.run(event="push", branch=_MAIN, script=_CANCEL_SCRIPT)
        assert h.writes() == [
            f"api --method POST repos/{_HEAD_REPO}/actions/runs/{_RUN_ID}/cancel"
        ], h.calls
        assert "https://github.com/x/actions/runs/30" in proc.stdout
        assert "nothing to cancel" not in proc.stdout

    @pytest.mark.parametrize(
        "case",
        ["passed", "failed", "started-then-cancelled", "nothing-entered", "unreadable"],
    )
    def test_anything_else_cancels_nothing_and_leaves_the_verdict_to_the_barrier(
        self, tmp_path: Path, case: str
    ) -> None:
        gate = {
            "passed": _gate("success"),
            "failed": _gate("failure"),
        }.get(case, _gate())
        jobs = _RAN_JOBS if case == "started-then-cancelled" else _NO_JOBS
        group = {
            "nothing-entered": _page(_gate(), _OLDER, _other(40, _LONG_AFTER, "3" * 40)),
            "unreadable": "__FAIL__",
        }.get(case, _page(_gate(), _OLDER, _EVICTOR))
        h = _Harness(tmp_path, [_page(gate)], jobs=jobs, group=group)
        proc = h.run(event="push", branch=_MAIN, script=_CANCEL_SCRIPT)
        assert h.writes() == [], h.calls
        assert proc.returncode == 0, proc.stdout
        assert "nothing to cancel" in proc.stdout
        assert "Await Fast Gate reports the verdict" in proc.stdout
        _probe_lines_are_not_annotations(proc.stdout)
        if case == "failed":
            assert "  probe| ::error::Fast Gate concluded 'failure'" in proc.stdout

    def test_a_refused_cancel_fails_and_names_the_refusal(self, tmp_path: Path) -> None:
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _EVICTOR),
            cancel_fails=True,
        )
        proc = h.run(event="push", branch=_MAIN, script=_CANCEL_SCRIPT)
        assert len(h.cancels()) == 1, h.calls
        assert proc.returncode == 1, proc.stdout
        assert "Could not cancel this run" in proc.stdout
        assert "Cannot cancel a workflow run" in proc.stdout

    @pytest.mark.parametrize(
        ("event", "branch", "run_id"),
        [
            ("pull_request", _MAIN, _RUN_ID),
            ("merge_group", _MAIN, _RUN_ID),
            ("push", "release/1.0", _RUN_ID),
            ("push", _MAIN, ""),
        ],
    )
    def test_it_refuses_anything_but_a_push_to_main_before_any_call(
        self, tmp_path: Path, event: str, branch: str, run_id: str
    ) -> None:
        h = _Harness(
            tmp_path,
            [_page(_gate())],
            jobs=_NO_JOBS,
            group=_page(_gate(), _EVICTOR),
        )
        proc = h.run(
            event=event, branch=branch, script=_CANCEL_SCRIPT, extra_env={"RUN_ID": run_id}
        )
        assert proc.returncode == 1, proc.stdout
        assert "nothing was cancelled" in proc.stdout
        assert h.calls == [], h.calls


@needs_bash
class TestTheProductionDefaultsAreIntact:
    def test_the_budgets_default_to_the_committed_values(self) -> None:
        # The seams must not change the production numbers a real runner uses:
        # the workflow calls the script with none of them set, and
        # test_fast_gate_barrier sizes the job's timeout from TOTAL_BUDGET.
        text = _SCRIPT.read_text(encoding="utf-8")
        assert 'APPEAR_BUDGET="${APPEAR_BUDGET:-180}"' in text
        assert 'STALL_BUDGET="${STALL_BUDGET:-720}"' in text
        assert 'TOTAL_BUDGET="${TOTAL_BUDGET:-2100}"' in text
        # The two poll waits are plain assignments, so no environment reaches them.
        assert _POLL > 0 and _PROBE_POLL > 0
        assert "${POLL_INTERVAL:-" not in text and "${PROBE_POLL_INTERVAL:-" not in text
        assert "READ_RETRY_CAP=60\n" in text

    def test_the_clock_and_sleep_default_to_the_real_tools(self) -> None:
        text = _SCRIPT.read_text(encoding="utf-8")
        assert "${AWAIT_FG_NOW:-date +%s}" in text
        assert "${AWAIT_FG_SLEEP:-sleep}" in text


@needs_bash
class TestTheTwoBudgets:
    """A wait the barrier can see moving gets TOTAL_BUDGET; a wait with no news gets
    STALL_BUDGET. Either one running out is reported as CI infrastructure."""

    def _listing_reads(self, h: _Harness) -> int:
        return sum("head_sha=" in c for c in h.calls)

    def test_a_gate_still_pending_past_the_stall_budget_is_waited_out(self, tmp_path: Path) -> None:
        # A push's gate run sits `pending` behind the one before it in its
        # concurrency group, here for 900s, then passes. Failing at the short
        # budget would report this green commit red.
        h = _Harness(
            tmp_path,
            [_page(_run(20, "pending", None))] * 30 + [_page(_run(20, "completed", "success"))],
            tick=30,
        )
        proc = h.run(stall_budget=720, total_budget=2100, event="push")
        assert proc.returncode == 0, proc.stdout
        assert "Fast Gate passed" in proc.stdout
        assert "::error::" not in proc.stdout
        assert self._listing_reads(h) == 31

    def test_a_gate_that_never_finishes_fails_at_the_total_budget_as_infrastructure(
        self, tmp_path: Path
    ) -> None:
        h = _Harness(tmp_path, [_page(_run(21, "queued", None))], tick=200)
        proc = h.run(stall_budget=300, total_budget=1000)
        assert proc.returncode == 1, proc.stdout
        assert "CI infrastructure, not a test failure" in proc.stdout
        assert "Fast Gate still 'queued' after 1000s" in proc.stdout

    def test_a_fork_approval_still_ends_at_the_stall_budget(self, tmp_path: Path) -> None:
        # Approval moves only when a person acts, so it does not get the long wait.
        h = _Harness(tmp_path, [_page(_run(22, "completed", "action_required"))], tick=200)
        proc = h.run(stall_budget=300, total_budget=2100)
        assert proc.returncode == 1, proc.stdout
        assert "awaiting maintainer approval" in proc.stdout
        assert self._listing_reads(h) == 2

    def test_a_rate_limit_reset_past_the_stall_budget_is_waited_out(self, tmp_path: Path) -> None:
        h = _Harness(
            tmp_path,
            ["__RATE_LIMIT__", _page(_run(23, "completed", "success"))],
            tick=30,
            rate_limit_reset="1500",
        )
        proc = h.run(stall_budget=720, total_budget=2100)
        assert proc.returncode == 0, proc.stdout
        assert "for the reset" in proc.stdout
        assert "Fast Gate passed" in proc.stdout

    def test_a_failed_read_after_a_long_reset_wait_is_retried(self, tmp_path: Path) -> None:
        # The STALL budget counts from the last thing the barrier learned, here
        # the end of the reset wait, not from the job's start.
        h = _Harness(
            tmp_path,
            ["__RATE_LIMIT__", "__FAIL__", _page(_run(24, "completed", "success"))],
            tick=30,
            rate_limit_reset="1500",
        )
        proc = h.run(stall_budget=720, total_budget=2100)
        assert proc.returncode == 0, proc.stdout
        assert "listing unreadable" not in proc.stdout
        assert self._listing_reads(h) == 3

    def test_failed_reads_in_a_row_end_at_the_stall_budget(self, tmp_path: Path) -> None:
        h = _Harness(tmp_path, ["__FAIL__"], tick=60)
        proc = h.run(stall_budget=300, total_budget=2100)
        assert proc.returncode == 1, proc.stdout
        assert "CI infrastructure, not a test failure" in proc.stdout
        assert "Fast Gate listing unreadable" in proc.stdout
        assert self._listing_reads(h) < 10

    def test_failed_reads_back_off_to_the_cap(self, tmp_path: Path) -> None:
        rec, log = _sleep_recorder(tmp_path)
        h = _Harness(
            tmp_path,
            ["__FAIL__"] * 6 + [_page(_run(25, "completed", "success"))],
            tick=1,
        )
        proc = h.run(extra_env={"AWAIT_FG_SLEEP": rec.name})
        assert proc.returncode == 0, proc.stdout
        assert log.read_text(encoding="utf-8").split() == ["10", "20", "40", "60", "60", "60"]

    def test_a_lagging_rollup_is_released_at_the_stall_budget(self, tmp_path: Path) -> None:
        h = _Harness(
            tmp_path,
            [_page(_run(26, "in_progress", None))],
            tick=200,
            jobs=_jobs(("completed", "success", _LONG_DONE)),
        )
        (tmp_path / "clock").write_text(str(_CLOCK_LATER), encoding="utf-8")
        proc = h.run(stall_budget=300, total_budget=2100)
        assert proc.returncode == 0, proc.stdout
        assert "has not rolled them up into the run yet" in proc.stdout
        assert self._listing_reads(h) == 2
