"""The CLI entry points, run as real processes, end plainly, never in a traceback.

Only a real process imports ``kiro_crew.cli`` after its entry (that import reads ``KIROCREW_PORT``
with ``int()``) and has a stdout whose reader can leave early (``kirocrew doctor | head -1``)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import platform_compat

#: The shared child's lost-run ceiling, over 10x the slowest whole run measured (43.2 s for 22
#: cases on a loaded Linux host); at half the module's timeout, it ends a lost run.
DRIVER_CEILING_SECS = 500.0
# One driver child runs each case's interpreter in turn; its group holds it to one worker (D8).
pytestmark = [
    pytest.mark.xdist_group(name="cli_entry_ends_cleanly_children"),
    pytest.mark.timeout(2 * DRIVER_CEILING_SECS),
]

_SRC = Path(__file__).resolve().parents[1] / "src"
#: The console script's call, as pip's ``kirocrew`` wrapper makes it.
_SCRIPT = "import sys; from kiro_crew._bootstrap import main; sys.argv[0] = 'kirocrew'; main()"
#: Unset in every case: stdio as Python and the entry set it up (buffered, no locale warning).
_UNSET = "PYTHONIOENCODING PYTHONUTF8 PYTHONCOERCECLOCALE PYTHONUNBUFFERED KIROCREW_PORT".split()
#: The console script over a stand-in CLI: a partial stderr line, more than a pipe holds, exit 3.
_LINES = 20_000
_STUB = (
    "import sys\nfrom kiro_crew import _bootstrap\ndef cli():\n    sys.stderr.write('note')\n"
    f"    for i in range({_LINES}):\n        print(f'line {{i:05d}}')\n    sys.exit(3)\n"
    "_bootstrap._import_cli = lambda: cli\nsys.argv[0] = 'kirocrew'\n_bootstrap.main()\n"
)
#: Three lines, still buffered when the reader has gone, then an exit with a message.
_STUB_MESSAGE = _STUB.replace(f"range({_LINES})", "range(3)").replace("exit(3)", "exit('stop')")
#: One write bigger than any stdout buffer, so nothing is left buffered when it fails.
_STUB_BULK = _STUB.replace(f"range({_LINES})", "range(1)").replace("f'line {i:05d}'", "'x' * 2**20")
#: The message stand-in, naming the UTF-8 mode of the interpreter that runs the CLI.
_STUB_MODE = _STUB_MESSAGE.replace("write('note')", "write(f'utf8_mode={sys.flags.utf8_mode} ')")
#: Ahead of a case's code, a restart that cannot exec: there is no such interpreter.
_NO_EXEC = "import sys; sys.executable = '/nonexistent/python'\n"
_NOT_A_NUMBER = ("is not a valid integer", "numeric")
_OUT_OF_RANGE = ("is outside the valid port range 1-65535", "bindable")

#: name -> argv, KIROCREW_PORT, reader: ``read`` reads to the end, ``first`` one line then leaves
#: (``| head -1``), ``gone`` left before the start, and ``both`` is ``gone`` with stderr (``2>&1``).
_CASES: dict[str, tuple[list[str], str | None, str]] = {
    "module-abc": (["-m", "kiro_crew", "status"], "abc", "read"),
    "module-empty": (["-m", "kiro_crew", "status"], "", "read"),
    "script-abc": (["-c", _SCRIPT, "doctor"], "abc", "read"),
    "module-negative": (["-m", "kiro_crew", "status"], "-1", "read"),
    "script-huge": (["-c", _SCRIPT, "status"], "9" * 20, "read"),
    "module-70000": (["-m", "kiro_crew", "status"], "70000", "read"),
    "module-abc-both": (["-m", "kiro_crew", "status"], "abc", "both"),
    "script-abc-both": (["-c", _SCRIPT, "doctor"], "abc", "both"),
    "module-help-gone": (["-m", "kiro_crew", "--help"], " 6777 ", "gone"),
    "module-version-gone": (["-m", "kiro_crew", "--version"], None, "gone"),
    "script-version-gone": (["-c", _SCRIPT, "--version"], None, "gone"),
    "stub-first": (["-c", _STUB, "status"], None, "first"),
    "stub-both": (["-c", _STUB, "status"], None, "both"),
    "stub-message": (["-c", _STUB_MESSAGE, "status"], None, "gone"),
    "stub-bulk": (["-c", _STUB_BULK, "status"], None, "gone"),
    "stub-read": (["-c", _STUB, "status"], "65535", "read"),
}
#: Under the C locale with UTF-8 mode off an entry restarts itself in UTF-8 mode first, unless the
#: exec fails (``no-exec``). Linux only: macOS file names are always UTF-8; Windows never restarts.
_RESTART_ENV = {"LC_ALL": "C", "PYTHONUTF8": "0"}
_RESTART_CASES: dict[str, tuple[list[str], str | None, str]] = {
    "restart-module-abc": (["-m", "kiro_crew", "status"], "abc", "read"),
    "restart-script-abc": (["-c", _SCRIPT, "doctor"], "abc", "read"),
    "restart-module-abc-both": (["-m", "kiro_crew", "status"], "abc", "both"),
    "restart-stub-mode": (["-c", _STUB_MODE, "status"], None, "gone"),
    "no-exec-script-abc": (["-c", _NO_EXEC + _SCRIPT, "doctor"], "abc", "read"),
    "no-exec-stub-mode": (["-c", _NO_EXEC + _STUB_MODE, "status"], None, "gone"),
}
_CASES.update(_RESTART_CASES if sys.platform == "linux" else {})

#: The one child the cases share. It runs them in turn under one deadline, kills a case
#: still running at it (``late``), and prints one JSON verdict per case.
_DRIVER = """\
import json, os, subprocess, sys, threading, time
cases, deadline = json.load(sys.stdin), time.monotonic() + float(sys.argv[1])
for case in cases:
    reader, out, err = case["reader"], subprocess.PIPE, subprocess.PIPE
    if reader in ("gone", "both"):
        read_end, out = os.pipe()
        os.close(read_end)
        err = out if reader == "both" else err
    started = time.monotonic()
    proc = subprocess.Popen([sys.executable, *case["argv"]], env={**os.environ, **case["env"]},
                            stdout=out, stderr=err)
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
    verdict["out"], verdict["err"] = ((s or b"").decode(errors="replace") for s in (stdout, stderr))
    print(json.dumps(verdict), flush=True)
"""


@pytest.fixture(scope="module")
def verdicts(tmp_path_factory) -> dict[str, dict]:
    """Each case's exit status, output and time, from one shared interpreter child."""
    root = tmp_path_factory.mktemp("cli-entry")
    # This checkout's src, so the children run the code under test, each in a home of its own.
    env = {**{k: v for k, v in os.environ.items() if k not in _UNSET}, "PYTHONPATH": str(_SRC)}
    cases = []
    for name, (argv, port, reader) in _CASES.items():
        home = root / name
        own = {"HOME": str(home), "USERPROFILE": str(home)}
        own["KIROCREW_HOME"] = str(home / ".kiro" / "crew")
        own.update(_RESTART_ENV if name in _RESTART_CASES else {})
        own.update({} if port is None else {"KIROCREW_PORT": port})
        cases.append({"name": name, "argv": argv, "env": own, "reader": reader})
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


@pytest.mark.parametrize(
    "case, refusal",
    [(case, _NOT_A_NUMBER) for case in ("module-abc", "module-empty", "script-abc")]
    + [(case, _OUT_OF_RANGE) for case in ("module-negative", "script-huge", "module-70000")]
    + [(c, _NOT_A_NUMBER) for c in _RESTART_CASES if c.endswith("-abc") and c in _CASES],
)
def test_either_entry_gives_an_unusable_port_the_plain_refusal(verdicts, case, refusal) -> None:
    """Only a UTF-8 stderr prints ``❌``: in a restart case it shows the restarted interpreter
    refused, and a ``no-exec`` case's first interpreter, with an ASCII stderr, escapes it."""
    verdict, raw = verdicts[case], _CASES[case][1]
    glyph = "\\u274c" if case.startswith("no-exec-") else "❌"
    assert (verdict["rc"], verdict["out"]) == (1, ""), verdict
    assert verdict["err"].splitlines() == [
        f"{glyph} KIROCREW_PORT={raw!r} {refusal[0]}.",
        f"   Unset it or provide a {refusal[1]} port (e.g. KIROCREW_PORT=6777).",
    ], verdict


@pytest.mark.parametrize("case", [n for n, (*_, reader) in _CASES.items() if reader != "read"])
def test_a_reader_that_leaves_ends_the_command_quietly_with_141(verdicts, case) -> None:
    """128 + SIGPIPE, as a shell reports it, on every OS, and module-help-gone's padded port
    reaches the CLI. A ``both`` case's stderr is the closed pipe too: its status is all it shows."""
    verdict = verdicts[case]
    assert verdict["rc"] == 141, verdict
    assert "Traceback" not in verdict["err"], verdict
    assert "Exception ignored" not in verdict["err"], verdict


@pytest.mark.parametrize(
    "case", [c for c in ("stub-message", "restart-stub-mode", "no-exec-stub-mode") if c in _CASES]
)
def test_an_exit_with_a_message_still_shows_it_after_the_reader_left(verdicts, case) -> None:
    """``PYTHONUTF8=0`` keeps the first interpreter out of UTF-8 mode, so the mode stand-in's
    ``utf8_mode`` names the one that ran the CLI: the restarted one, unless its exec failed."""
    verdict = verdicts[case]
    note = "note" if case == "stub-message" else f"utf8_mode={int(case.startswith('restart-'))} "
    assert (verdict["rc"], verdict["err"].splitlines()) == (141, [f"{note}stop"]), verdict


def test_the_line_read_before_leaving_arrives_and_stderr_still_flushes(verdicts) -> None:
    verdict = verdicts["stub-first"]
    assert (verdict["out"].splitlines(), verdict["err"]) == (["line 00000"], "note"), verdict


def test_a_reader_that_reads_to_the_end_gets_all_of_it_and_the_exit_status(verdicts) -> None:
    verdict = verdicts["stub-read"]
    assert (verdict["rc"], verdict["err"]) == (3, "note"), verdict
    assert verdict["out"].splitlines() == [f"line {i:05d}" for i in range(_LINES)]
