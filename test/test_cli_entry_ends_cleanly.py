"""The CLI entry points, run as real processes, end plainly, never in a traceback.

The config package that ``kiro_crew.cli`` imports reads ``KIROCREW_PORT`` with ``int()``: only a
real process shows it, as in-process the CLI was imported before a test sets the variable.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from kiro_crew import platform_compat

#: The shared child's lost-run ceiling, over 10x the slowest whole run measured (24.1 s, a loaded
#: 16-core Linux host); the module's timeout is twice it, so the ceiling ends a lost run.
DRIVER_CEILING_SECS = 300.0
# One driver child runs each case's interpreter in turn; its group holds it to one worker (D8).
pytestmark = [
    pytest.mark.xdist_group(name="cli_entry_ends_cleanly_children"),
    pytest.mark.timeout(2 * DRIVER_CEILING_SECS),
]

_SRC = Path(__file__).resolve().parents[1] / "src"
#: The console script's call, as pip's ``kirocrew`` wrapper makes it.
_SCRIPT = "import sys; from kiro_crew._bootstrap import main; sys.argv[0] = 'kirocrew'; main()"
#: Unset in every case: the entry's own console set-up prints the refusal.
_UNSET = ("PYTHONIOENCODING", "PYTHONUTF8", "KIROCREW_PORT")

#: name -> interpreter arguments, KIROCREW_PORT, and the reader: ``read`` reads to the
#: end, ``first`` reads one line and leaves (``| head -1``), ``gone`` left before the
#: child started, and ``both`` is ``gone`` with stderr in that pipe too (``2>&1``).
_CASES: dict[str, tuple[list[str], str | None, str]] = {
    "module-abc": (["-m", "kiro_crew", "status"], "abc", "read"),
    "module-empty": (["-m", "kiro_crew", "status"], "", "read"),
    "script-abc": (["-c", _SCRIPT, "doctor"], "abc", "read"),
    "module-negative": (["-m", "kiro_crew", "status"], "-1", "read"),
    "script-huge": (["-c", _SCRIPT, "status"], "9" * 20, "read"),
    "module-70000": (["-m", "kiro_crew", "status"], "70000", "read"),
    "module-help": (["-m", "kiro_crew", "--help"], " 6777 ", "read"),
}

#: The one child the cases share. It runs them in turn under one deadline, kills a case
#: still running at it (``late``), and prints one JSON verdict per case.
_DRIVER = """\
import json, os, subprocess, sys, threading, time
cases, budget = json.load(sys.stdin), float(sys.argv[1])
deadline = time.monotonic() + budget
for case in cases:
    reader, out, err = case["reader"], subprocess.PIPE, subprocess.PIPE
    if reader in ("gone", "both"):
        read_end, out = os.pipe()
        os.close(read_end)
        err = out if reader == "both" else err
    started = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, *case["argv"]], env={**os.environ, **case["env"]}, cwd=case["cwd"],
        stdout=out, stderr=err,
    )
    if out != subprocess.PIPE:
        os.close(out)
    killer = threading.Timer(max(deadline - started, 0.0), proc.kill)
    killer.start()
    if reader == "first":
        stdout = proc.stdout.readline()
        proc.stdout.close()
        stderr = proc.stderr.read()
        proc.wait()
    else:
        stdout, stderr = proc.communicate()
    killer.cancel()
    verdict = {"name": case["name"], "rc": proc.returncode, "late": time.monotonic() >= deadline}
    verdict["secs"] = round(time.monotonic() - started, 2)
    verdict["out"] = (stdout or b"").decode("utf-8", "replace")
    verdict["err"] = (stderr or b"").decode("utf-8", "replace")
    print(json.dumps(verdict), flush=True)
"""


@pytest.fixture(scope="module")
def verdicts(tmp_path_factory) -> dict[str, dict]:
    """Each case's exit status, output and time, from one shared interpreter child."""
    root = tmp_path_factory.mktemp("cli-entry")
    # This checkout's src, so the children run the code under test, each in a home of its own.
    env = {k: v for k, v in os.environ.items() if k not in _UNSET}
    env["PYTHONPATH"] = str(_SRC)
    cases = []
    for name, (argv, port, reader) in _CASES.items():
        home = root / name
        own = {"HOME": str(home), "USERPROFILE": str(home)}
        own["KIROCREW_HOME"] = str(home / ".kiro" / "crew")
        if port is not None:
            own["KIROCREW_PORT"] = port
        cases.append({"name": name, "argv": argv, "env": own, "cwd": str(root), "reader": reader})
    # The cases' deadline is one case's share short of the ceiling, for the child's own start, so
    # a lost run fails here by name (not always from a Windows venv: kill() may spare its python).
    budget = DRIVER_CEILING_SECS * len(cases) / (len(cases) + 1)
    try:
        done = subprocess.run(
            platform_compat.isolated_python_argv("-P", "-c", _DRIVER, str(budget)),
            input=json.dumps(cases),  # not argv: Windows caps a command line at 32,767 characters
            env=env,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DRIVER_CEILING_SECS,  # flake-ok: a lost-run ceiling, not a timing barrier
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"driver past {DRIVER_CEILING_SECS} s; out {exc.stdout!r}; err {exc.stderr!r}")
    assert done.returncode == 0, done.stdout + done.stderr
    found = {v["name"]: v for v in map(json.loads, done.stdout.splitlines())}
    assert set(found) == set(_CASES), done.stdout + done.stderr
    late = [v for v in found.values() if v["late"]]
    assert not late, f"cases still running at the {budget:.0f} s deadline: {late}"
    return found


_NOT_A_NUMBER = ("is not a valid integer", "numeric")
_OUT_OF_RANGE = ("is outside the valid port range 1-65535", "bindable")


@pytest.mark.parametrize(
    "case, refusal",
    [(case, _NOT_A_NUMBER) for case in ("module-abc", "module-empty", "script-abc")]
    + [(case, _OUT_OF_RANGE) for case in ("module-negative", "script-huge", "module-70000")],
)
def test_either_entry_gives_an_unusable_port_the_plain_refusal(verdicts, case, refusal) -> None:
    verdict, raw = verdicts[case], _CASES[case][1]
    assert (verdict["rc"], verdict["out"]) == (1, ""), verdict
    assert verdict["err"].splitlines() == [
        f"❌ KIROCREW_PORT={raw!r} {refusal[0]}.",
        f"   Unset it or provide a {refusal[1]} port (e.g. KIROCREW_PORT=6777).",
    ], verdict


def test_a_usable_port_reaches_the_cli(verdicts) -> None:
    verdict = verdicts["module-help"]
    assert verdict["rc"] == 0, verdict
    assert "usage: kirocrew" in verdict["out"]
