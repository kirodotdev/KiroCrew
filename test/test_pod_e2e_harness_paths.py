"""Path handling in the pod-e2e harness shell script.

* The artifact-dir guard resolves both the candidate and ``$HOME``, since ``~`` is a
  symlink on dev desktops (``/home/<u>`` -> ``/local/home/<u>``). macOS before Ventura
  has no ``readlink -f``, so only Linux shows a mismatch.
* ``_resolve_checkout`` matches the branch leaf as well as the directory basename, so
  a short name ``kirocrew pod up`` accepts (``feat/<name>``) resolves.

The tests drive the real shell fragments out of the shipped script.
"""

from __future__ import annotations

import ast
import os
import re
import shlex
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "src/kiro_crew/apps/builtins/dev_fleet/skills/pod-e2e/scripts/pod-e2e.sh"
)
POD_CONFIG = Path(__file__).resolve().parent.parent / "src/kiro_crew/pod/config.py"


def _bash_works() -> bool:
    """A *working* bash, not merely a file named bash.

    Windows runners put the WSL launcher C:\\Windows\\System32\\bash.exe ahead of Git
    Bash on PATH; with no distro installed it runs nothing.
    """
    if shutil.which("bash") is None:
        return False
    try:
        probe = subprocess.run(
            ["bash", "-c", "echo ok"], capture_output=True, text=True, encoding="utf-8", timeout=15
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and probe.stdout.strip() == "ok"


pytestmark = pytest.mark.skipif(
    os.name == "nt" or not _bash_works(),
    reason="harness fragments require POSIX path and process semantics plus bash",
)


def _fragment(start: str, end: str) -> str:
    """Slice a fragment out of the shipped script (inclusive of *end*).

    The script contains UTF-8 punctuation; without an explicit encoding this
    raised UnicodeDecodeError at import time on Windows (cp1252 default),
    erroring the module before its bash skipif could even apply.
    """
    src = SCRIPT.read_text(encoding="utf-8")
    i = src.index(start)
    j = src.index(end, i) + len(end)
    return src[i:j]


def _run(
    snippet: str,
    home: str,
    extra_path: str | None = None,
    stdin: str | None = None,
) -> subprocess.CompletedProcess:
    path = "/usr/bin:/bin:/usr/sbin:/sbin"
    if extra_path:
        path = f"{extra_path}:{path}"
    return subprocess.run(
        ["bash", "-c", snippet],
        env={"HOME": home, "PATH": path},
        capture_output=True,
        text=True,
        encoding="utf-8",
        input=stdin,
    )


@pytest.fixture()
def gnu_readlink(tmp_path: Path) -> str:
    """A `readlink -f` that really resolves, so the bug's precondition holds.

    macOS ships a BSD readlink without -f; without this shim the original bug is
    invisible on a Mac and the test would vacuously pass there.
    """
    bindir = tmp_path / "shim"
    bindir.mkdir()
    shim = bindir / "readlink"
    shim.write_text(textwrap.dedent("""\
            #!/usr/bin/env python3
            import os, sys
            args = [a for a in sys.argv[1:] if a not in ("-f", "--")]
            print(os.path.realpath(args[0]))
            """))
    shim.chmod(0o755)
    return str(bindir)


@pytest.fixture()
def symlinked_home(tmp_path: Path) -> str:
    """`$HOME` that is a symlink to its physical location."""
    real = tmp_path / "physical"
    real.mkdir()
    link = tmp_path / "home"
    link.symlink_to(real)
    return str(link)


# guard: symmetric resolution, no GNU readlink dependency

HELPER = _fragment("_realpath_dir() {", "\n}")
# Anchor the guard on its own assignment: the helper now contains an internal
# case/esac for `..` normalisation, so anchoring the whole block on "esac" would
# truncate at the helper's.
GUARD = HELPER + "\n" + _fragment("E2E_ARTIFACT_BASE=", "esac")


def test_guard_accepts_a_normal_name_under_a_symlinked_home(symlinked_home, gnu_readlink):
    """The regression: this aborted with exit 65 on every symlinked-HOME host."""
    res = _run(f'NAME=smoke\n{GUARD}\necho "OK:$ARTIFACT_DIR"', symlinked_home, gnu_readlink)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "escapes .e2e-artifacts" not in res.stderr
    assert "OK:" in res.stdout


def test_guard_works_without_any_readlink_at_all(symlinked_home, tmp_path):
    """`readlink -f` is a GNU extension; the guard must not depend on it."""
    empty = tmp_path / "no-readlink"
    empty.mkdir()
    res = subprocess.run(
        ["bash", "-c", f"NAME=smoke\n{GUARD}\necho OK"],
        env={"HOME": symlinked_home, "PATH": f"{empty}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    # basename/dirname/cd/pwd are all we may rely on
    assert res.returncode == 0, res.stdout + res.stderr
    assert "OK" in res.stdout


def test_guard_still_rejects_an_escaping_name(symlinked_home, gnu_readlink):
    """The guard's actual purpose must survive the fix."""
    res = _run(f"NAME=../../escape\n{GUARD}\necho SHOULD_NOT_REACH", symlinked_home, gnu_readlink)
    assert res.returncode == 65, res.stdout + res.stderr
    assert "escapes .e2e-artifacts" in res.stderr
    assert "SHOULD_NOT_REACH" not in res.stdout


def test_realpath_dir_tolerates_a_missing_leaf(symlinked_home):
    """It must resolve before `mkdir -p`, i.e. on the first ever run."""
    helper = _fragment("_realpath_dir() {", "\n}")
    res = _run(f'{helper}\n_realpath_dir "$HOME/nope/not/created/yet"', symlinked_home)
    assert res.returncode == 0, res.stderr
    out = res.stdout.strip()
    assert out.endswith("/nope/not/created/yet")
    assert os.path.realpath(symlinked_home) in out


def test_realpath_dir_collapses_dotdot_in_a_missing_tail(symlinked_home):
    """`readlink -f` normalises `..`; the portable replacement must too.

    Without this, `<base>/../../x` keeps `<base>` as a literal prefix and slips
    through the containment guard below.
    """
    helper = _fragment("_realpath_dir() {", "\n}")
    res = _run(f'{helper}\n_realpath_dir "$HOME/a/b/../../c"', symlinked_home)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == f"{os.path.realpath(symlinked_home)}/c"


# args: a documented flag must be accepted AND reach the driver
#
# SKILL.md tells the operator to "pass --no-suppress-first-run" when testing the
# onboarding flow itself, and pod-playwright.py accepts it — but the runner's
# arg loop hit its `-*)` catch-all and exited 64, so the documented spelling
# aborted the run before a single phase. Accepting it without appending it to
# PW_ARGS would be just as broken (a silent no-op), so both halves are driven
# out of the shipped script here.

ARGS = _fragment('NAME="" ; KEEP=0', "\ndone")
PW_BUILD = _fragment('PW_ARGS=("$PW_RUNNER"', 'PW_CMD=("$PW_PY" -u "${PW_ARGS[@]}")')


def _driver_argv(tmp_path: Path, *argv: str) -> subprocess.CompletedProcess:
    """Parse *argv* with the real loop, then build the real driver command.

    Coupling the two fragments is the point: a flag the parser accepts but the
    builder drops is the defect, and only the end-to-end argv shows it.
    """
    snippet = "\n".join(
        [
            "set -uo pipefail",
            ARGS,
            # Minimum context the construction block reads. MANIFEST is empty so
            # the --spec branch stays out of the way.
            "PW_RUNNER=/drv/pod-playwright.py ; PW_PY=/usr/bin/python3",
            "BASE_URL=http://127.0.0.1:7811 ; ARTIFACT_DIR=/art ; CHECKOUT=/wt",
            'MANIFEST=""',
            PW_BUILD,
            'printf "%s\\n" "${PW_CMD[@]}"',
        ]
    )
    return subprocess.run(
        ["bash", "-c", snippet, "pod-e2e.sh", *argv],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        encoding="utf-8",
    )


def test_no_suppress_first_run_is_accepted_and_forwarded(tmp_path):
    """The regression: the documented flag exited 64 instead of reaching the driver."""
    res = _driver_argv(tmp_path, "smoke", "--no-suppress-first-run")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "unknown flag" not in res.stderr, res.stderr
    argv = res.stdout.split()
    assert "--no-suppress-first-run" in argv, f"never forwarded to the driver: {argv}"
    # It must not be mistaken for the worktree NAME by the loop's `*)` arm.
    assert "NAME=--no-suppress-first-run" not in res.stdout


def test_first_run_suppression_stays_the_default(tmp_path):
    """Absent the flag, nothing is appended — suppression is the documented default."""
    res = _driver_argv(tmp_path, "smoke")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "--no-suppress-first-run" not in res.stdout, res.stdout


def test_unknown_flags_are_still_rejected(tmp_path):
    """The catch-all must survive: a typo may not be silently swallowed."""
    res = _driver_argv(tmp_path, "smoke", "--no-supress-first-run")
    assert res.returncode == 64, res.stdout + res.stderr
    assert "unknown flag" in res.stderr, res.stderr


@pytest.mark.parametrize("flag", ["--no-suppress-first-run"])
def test_usage_text_lists_the_flag(flag):
    """A flag the parser takes but the usage line hides is undiscoverable."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    header = next(ln for ln in lines if ln.startswith("# pod-e2e.sh <worktree-name>"))
    usage = next(ln for ln in lines if ln.lstrip().startswith('[ -n "$NAME" ]'))
    for where, text in (("header", header), ("usage message", usage)):
        assert flag in text, f"{where} omits the flag: {text}"


def test_the_removed_handle_json_flag_is_refused(tmp_path):
    """``--handle-json`` left with the pod token: it must exit 64, never become NAME."""
    res = _driver_argv(tmp_path, "smoke", "--handle-json", "/h.json")
    assert res.returncode == 64, res.stdout + res.stderr
    assert "unknown flag: --handle-json" in res.stderr, res.stderr


@pytest.mark.parametrize("name", ["../up", "a/b", ".hidden", "sp ace", "x;y"])
def test_an_invalid_worktree_name_is_refused_before_any_path(tmp_path, name):
    """A name is checked before it reaches any path, so a traversal never runs."""
    check = _fragment_or_fail('[ -n "$NAME" ] ||', "exit 64\nfi")
    snippet = "\n".join(["set -uo pipefail", ARGS, check, 'echo "ACCEPTED"'])
    res = subprocess.run(
        ["bash", "-c", snippet, "pod-e2e.sh", name],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        encoding="utf-8",
    )
    assert res.returncode == 64, res.stdout + res.stderr
    assert "invalid worktree name" in res.stderr, res.stderr
    assert "ACCEPTED" not in res.stdout


# no test-suite phase


def test_the_harness_never_runs_the_worktrees_test_suite():
    """No executable line in the harness may invoke the checkout's test suite.

    The whole suite needs no pod and CI runs it anyway. Only the comment explaining
    the absence may name pytest.
    """
    offenders = [
        ln
        for ln in SCRIPT.read_text(encoding="utf-8").splitlines()
        if "pytest" in ln and not ln.lstrip().startswith("#")
    ]
    assert not offenders, f"the test-suite phase came back: {offenders}"


def test_fe_only_is_still_accepted_after_the_phase_was_removed(tmp_path):
    """Older invocations pass ``--fe-only``; with no suite phase left to skip it
    is a no-op, and must not become an exit-64 unknown flag."""
    res = _driver_argv(tmp_path, "smoke", "--fe-only")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "unknown flag" not in res.stderr, res.stderr
    # And it may not be mistaken for the worktree NAME by the loop's `*)` arm.
    assert "NAME=--fe-only" not in res.stdout


# resolver: must mirror pod/runtime.py resolve_checkout() exactly

RESOLVER = _fragment("_resolve_checkout() {", "\n}")

PORCELAIN = (
    "worktree /repo\nHEAD aaa\nbranch refs/heads/main\n\n"
    # directory basename deliberately differs from the branch leaf
    "worktree /repo-wt-podsmoke\nHEAD bbb\nbranch refs/heads/feat/podsmoke\n\n"
)

# `fix/foo` is listed BEFORE `feat/foo`. A leaf-matching resolver picks fix/foo;
# the CLI picks feat/foo, because wts.get("foo") misses (no basename or exact
# branch equals "foo") and wts.get("feat/foo") hits.
PORCELAIN_AMBIGUOUS = (
    "worktree /repo-wt-fix\nHEAD aaa\nbranch refs/heads/fix/foo\n\n"
    "worktree /repo-wt-feat\nHEAD bbb\nbranch refs/heads/feat/foo\n\n"
)


def _resolve(name: str, home: str, porcelain: str = PORCELAIN, tmp: Path | None = None) -> str:
    """Run the REAL _resolve_checkout with a fake `git` feeding *porcelain*."""
    assert tmp is not None
    bindir = tmp / "gitshim"
    bindir.mkdir(exist_ok=True)
    fake = bindir / "git"
    fake.write_text("#!/bin/sh\ncat <<'PORC'\n" + porcelain + "PORC\n")
    fake.chmod(0o755)
    snippet = f"HERE=/repo\n{RESOLVER}\n_resolve_checkout {name!r}"
    return _run(snippet, home, extra_path=str(bindir)).stdout.strip()


def test_resolver_matches_the_branch_via_feat_prefix(tmp_path):
    """`podsmoke` resolves through branch feat/podsmoke, as the CLI does."""
    assert _resolve("podsmoke", str(tmp_path), tmp=tmp_path) == "/repo-wt-podsmoke"


def test_resolver_matches_an_exact_branch(tmp_path):
    assert _resolve("feat/podsmoke", str(tmp_path), tmp=tmp_path) == "/repo-wt-podsmoke"


def test_resolver_matches_a_plain_branch(tmp_path):
    assert _resolve("main", str(tmp_path), tmp=tmp_path) == "/repo"


def test_resolver_matches_a_directory_basename(tmp_path):
    assert _resolve("repo-wt-podsmoke", str(tmp_path), tmp=tmp_path) == "/repo-wt-podsmoke"


def test_resolver_prefers_feat_over_another_branch_with_the_same_leaf(tmp_path):
    """Regression: a leaf match would pick fix/foo and test the WRONG checkout.

    `kirocrew pod up foo` resolves feat/foo, so the harness must too — otherwise
    the suite reports a verdict for a branch nobody booted.
    """
    got = _resolve("foo", str(tmp_path), porcelain=PORCELAIN_AMBIGUOUS, tmp=tmp_path)
    assert got == "/repo-wt-feat", f"picked {got!r}, must mirror the CLI's feat/ preference"


def test_resolver_reports_nothing_for_an_unknown_name(tmp_path):
    assert _resolve("nosuchpod", str(tmp_path), tmp=tmp_path) == ""


# Health phase: identity, not reachability.
#
# Bare-curling base_url/api/health and accepting any 200/401/403 is unsafe. A
# pod's port is derived from its name across 199 slots and can be pinned by hand,
# so it is routinely held by another pod or by the live gateway, and every
# gateway answers that path identically -- so the poll could hand every later
# phase a pod this run never booted. It now reads the identity-gated verdict from
# `pod status --json`. These drive the real fragment out of the shipped script.
HEALTH_FRAGMENT_START = (
    "# ---------------------------------------------------------------- health --"
)
# Anchored on the LAST line of the phase, including its closing `fi`, so the
# fragment is self-contained. Ending mid-string and re-appending the quote plus a
# guessed number of `fi`s hid a real truncation once: bash parses `-c` input
# incrementally, so an unterminated `if` at the end is not a syntax error, it is
# silence -- the tests died on an unrelated unbound variable instead.
HEALTH_FRAGMENT_END = 'see boot-fail.log)"\n  fi\nfi'


def _health_snippet(stub_bin: str, timeout: str = "1") -> str:
    """The shipped health fragment plus the minimum preamble it reads."""
    body = _fragment(HEALTH_FRAGMENT_START, HEALTH_FRAGMENT_END)
    preamble = textwrap.dedent(f"""
        set -uo pipefail
        export POD_E2E_HEALTH_TIMEOUT='{timeout}'
        KIROCREW_CLI="{stub_bin}"
        NAME=demo
        BASE_URL=http://127.0.0.1:7811
        PORT=7811
        # Under the supplied HOME (pytest's tmp_path), never `mktemp -d`: `_run`
        # passes only HOME and PATH, so a bare mktemp would land in the host temp
        # root and stay there after the test.
        ARTIFACT_DIR="$HOME/artifacts"
        mkdir -p "$ARTIFACT_DIR"
        """)
    return (
        preamble
        + _real_reporters()
        # Silence the logger only. The reporters have to stay real: what they record
        # is what the assertions below read.
        + "\nlog() { :; }\n"
        + body
        + '\necho "HEALTHY=$HEALTHY FOREIGN=$FOREIGN"\n'
        + _RECORDED_TAIL
    )


@pytest.fixture()
def stub_cli(tmp_path: Path):
    """A fake `kirocrew` whose `pod status --json` health value is injectable.

    Every invocation is appended to ``cli-calls.log`` beside it.
    """

    def _make(health: str) -> str:
        path = tmp_path / "kirocrew-stub"
        calls = tmp_path / "cli-calls.log"
        path.write_text(
            textwrap.dedent(f"""
                #!/usr/bin/env bash
                echo "$@" >> '{calls}'
                if [ "$1" = "pod" ] && [ "$2" = "status" ]; then
                  printf '{{"name":"demo","status":"up","port":7811,"health":%s}}\\n' '{health}'
                  exit 0
                fi
                exit 0
                """).lstrip(),
            encoding="utf-8",
        )
        path.chmod(0o755)
        return str(path)

    return _make


def test_health_accepts_the_pods_own_serving_codes(stub_cli, tmp_path):
    for code in ("200", "401", "403"):
        res = _run(_health_snippet(stub_cli(code)), str(tmp_path))
        assert res.returncode == 0, res.stdout + res.stderr
        assert "HEALTHY=1" in res.stdout, f"code {code}: {res.stdout}"
        assert "FAILURES=0" in res.stdout, f"code {code} must not fail: {res.stdout}"


def test_health_refuses_a_foreign_port_holder_and_names_the_conflict(stub_cli, tmp_path):
    """-2 is a squatter, so the phase must NOT proceed, and must say why.

    Blaming the worktree build here is what sent an operator to read a journal
    that only says "address already in use"; the remedy is a free PORT=.
    """
    res = _run(_health_snippet(stub_cli("-2")), str(tmp_path))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "HEALTHY=0 FOREIGN=1" in res.stdout, res.stdout
    assert "FAILURES=1" in res.stdout, res.stdout
    assert "held by another process" in res.stdout, res.stdout
    assert "PORT=" in res.stdout, res.stdout


def test_health_reports_a_plain_timeout_when_nothing_answers(stub_cli, tmp_path):
    res = _run(_health_snippet(stub_cli("0")), str(tmp_path))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "HEALTHY=0 FOREIGN=0" in res.stdout, res.stdout
    assert "never became healthy" in res.stdout, res.stdout
    assert "held by another process" not in res.stdout, res.stdout


@pytest.mark.parametrize(
    "bad,why",
    [
        ("abc", "read as a variable NAME inside $(( )); set -u kills the run"),
        ("-5", "leading '-' is a non-digit, and a past deadline fakes a timeout"),
        ("999999999999999999999999", "no error, but the deadline lands centuries out"),
        ("6 0", "whitespace is not a digit"),
    ],
)
def test_health_survives_every_bad_timeout_override(stub_cli, tmp_path, bad, why):
    """A typo in one env var must cost a warning, never the run.

    Unvalidated, `abc` exits 127 and a 24-digit value sets a deadline centuries out,
    so validation happens before the value reaches arithmetic.
    """
    res = _run(_health_snippet(stub_cli("200"), timeout=bad), str(tmp_path))
    assert res.returncode == 0, f"{why}: {res.stdout + res.stderr}"
    # Fell back to the default and still reached a real verdict.
    assert "HEALTHY=1" in res.stdout, f"{why}: {res.stdout}"
    assert "ignoring POD_E2E_HEALTH_TIMEOUT" in res.stderr, f"{why}: {res.stderr}"
    for boom in ("unbound variable", "value too great for base"):
        assert boom not in res.stderr, f"{why}: {res.stderr}"


@pytest.mark.parametrize("good", ["5", "08", "60", "999999"])
def test_health_accepts_a_valid_timeout_override(stub_cli, tmp_path, good):
    """The knob must still work -- validation that rejects everything is useless.

    `08` is deliberately in the accepted set, not the rejected one: a leading zero
    is a normal way to write a number, and it only broke because bash read it as
    octal ("value too great for base", exit 1). The explicit `10#` base makes it
    mean 8 seconds, so it is interpreted rather than refused.
    """
    res = _run(_health_snippet(stub_cli("200"), timeout=good), str(tmp_path))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "HEALTHY=1" in res.stdout, res.stdout
    assert "ignoring POD_E2E_HEALTH_TIMEOUT" not in res.stderr, res.stderr
    assert "value too great for base" not in res.stderr, res.stderr


@pytest.fixture()
def ticking_date(tmp_path: Path) -> str:
    """A `date` whose clock advances one whole second on every single call.

    This forces a second boundary into the gap between the deadline assignment and
    the loop's clock read (call one returns N, call two N+1). Nothing else on PATH
    is replaced.
    """
    bindir = tmp_path / "clockshim"
    bindir.mkdir()
    counter = tmp_path / "clock-counter"
    shim = bindir / "date"
    shim.write_text(textwrap.dedent(f"""\
            #!/bin/sh
            n=$(cat '{counter}' 2>/dev/null || echo 1000)
            echo $((n + 1)) > '{counter}'
            echo "$n"
            """))
    shim.chmod(0o755)
    return str(bindir)


def test_health_probes_at_least_once_when_the_clock_ticks_past_the_deadline(
    stub_cli, tmp_path, ticking_date
):
    """The poll must be a do-while: probe, THEN judge the deadline.

    `date +%s` is whole-second, so a pre-test loop can skip its body, the only place
    HEALTHY is set, and call a healthy pod unhealthy.
    """
    res = _run(_health_snippet(stub_cli("200")), str(tmp_path), extra_path=ticking_date)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "HEALTHY=1" in res.stdout, f"zero probes performed: {res.stdout}"
    assert "FAILURES=0" in res.stdout, res.stdout


def test_health_still_gives_up_when_the_clock_runs_away(stub_cli, tmp_path, ticking_date):
    """Probing first must not cost the deadline -- an unhealthy pod still ends.

    Guards the other side of the same change: a do-while whose exit test was
    dropped would hang an unattended harness forever on a pod that never answers.
    With this clock every iteration burns a second, so the 1s deadline is past
    immediately after the first probe.
    """
    res = _run(_health_snippet(stub_cli("0")), str(tmp_path), extra_path=ticking_date)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "HEALTHY=0 FOREIGN=0" in res.stdout, res.stdout
    assert "never became healthy" in res.stdout, res.stdout


# the shipped reporters


def _fragment_or_fail(start: str, end: str) -> str:
    """Slice at CALL time, so a drifted anchor fails these tests, not collection.

    A module-level slice turns an anchor change into an import error for the whole
    file. That reads as an unrelated crash, and it once hid a real defect: the
    health fragment was being reconstructed one `fi` short, and the module died on
    an unbound variable long before anything noticed the truncation.
    """
    try:
        return _fragment(start, end)
    except ValueError:
        raise AssertionError(
            f"the shipped script no longer contains {start!r} ... {end!r}"
        ) from None


def _real_reporters() -> str:
    """The shipped counters and reporters, not a stand-in written from memory.

    An echo stub leaves RESULTS empty, and macOS bash 3.2 treats an empty array as
    unbound under `set -u` and exits 127.
    """
    counters = _fragment_or_fail("FAILURES=0", "declare -a RESULTS=()")
    reporters = _fragment_or_fail("pass() { RESULTS+=", "WARNINGS=$((WARNINGS + 1)); }")
    return counters + "\n" + reporters


# What the real reporters recorded, made visible to an assertion. The `+` form is
# the empty-array expansion bash 3.2 accepts under `set -u`, so a test asserting
# that NOTHING was recorded reads an empty dump instead of crashing the shell.
_RECORDED_TAIL = (
    '\necho "=== RECORDED ==="\n'
    'printf "%s\\n" ${RESULTS[@]+"${RESULTS[@]}"}\n'
    'echo "FAILURES=$FAILURES WARNINGS=$WARNINGS"\n'
)


def _run_safety_refusal(
    tmp_path: Path, port: int, live_port: int | str | None = None
) -> subprocess.CompletedProcess:
    definition = _fragment_or_fail(
        "DEFAULT_LIVE_PORT=5476",
        'LIVE_PLANE_PORTS=("$CONFIGURED_LIVE_PORT" "$DEFAULT_LIVE_PORT" 7777)',
    )
    refusal = _fragment_or_fail(
        "# Safety: refuse if port resolves to the production port",
        '  echo "ARTIFACT_DIR=$ARTIFACT_DIR"; exit 1\nfi',
    )
    preamble = [
        "set -uo pipefail",
        f"PORT={port}",
        'ARTIFACT_DIR="$HOME/artifacts"',
        _real_reporters(),
    ]
    if live_port is not None:
        # shlex.quote, not repr: repr renders a tab as the two characters `\t`, so a
        # control-character case would reach the shell as different bytes than the
        # producer saw and the comparison would be against a value nobody set.
        preamble.append(f"export KIROCREW_POD_LIVE_PORT={shlex.quote(str(live_port))}")
    return _run("\n".join([*preamble, definition, refusal, "echo CONTINUED"]), str(tmp_path))


@pytest.mark.parametrize(
    "port,live_port",
    [(5476, None), (7777, None), (9123, 9123), (5476, 9123)],
)
def test_safety_refuses_every_live_plane_port(tmp_path, port, live_port):
    """The guard refuses every port of the live plane before any phase runs.

    The last case is the one a configured port could have opened: this variable is
    read from the harness's own environment, so a deployment that exports it only in
    the gateway's unit would leave the default 5476 unrefused here if resolving a
    custom port replaced it instead of adding to it.
    """
    res = _run_safety_refusal(tmp_path, port, live_port)
    assert res.returncode == 1, res.stdout + res.stderr
    # Read the SUMMARY section, not all of stdout: the refusal is only proven if the
    # reporter recorded it, and a reporter that merely printed would land above this
    # header. That is the divergence a stub reintroduces.
    summary = res.stdout.split("=== POD-E2E SUMMARY ===", 1)[-1]
    assert f"SAFETY — pod resolved to production port {port}, aborting" in summary
    assert "CONTINUED" not in res.stdout


def test_safety_accepts_a_normal_pod_port(tmp_path):
    res = _run_safety_refusal(tmp_path, 7811, 9123)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "SAFETY" not in res.stdout
    assert "CONTINUED" in res.stdout


@pytest.mark.parametrize("bad", ["abc", "0", "65536", "999999999999999999999999"])
def test_bad_live_port_falls_back_to_the_default_and_warns(tmp_path, bad):
    res = _run_safety_refusal(tmp_path, 5476, bad)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "ignoring KIROCREW_POD_LIVE_PORT" in res.stderr
    assert "using 5476" in res.stderr
    assert "SAFETY — pod resolved to production port 5476, aborting" in res.stdout
    assert "CONTINUED" not in res.stdout


@pytest.mark.parametrize(
    "raw",
    [
        " 9123 ",
        "\t9123",
        "9123\n",
        "  9123  ",
        "9123",
        "05476",
        " 5476 ",
        "\uff19\uff11\uff12\uff13",
        "\u0669\u0661\u0662\u0663",
        "\u00b2",
        "-1",
    ],
)
def test_the_refused_set_follows_the_producers_own_parse_of_the_variable(tmp_path, raw):
    """The harness must resolve this variable exactly as the GATEWAY resolves it.

    `_env_int` in `pod/config.py` strips and uses `str.isdigit()`, so `' 9123 '` and
    fullwidth `'\uff19\uff11\uff12\uff13'` both mean 9123; the harness must refuse it too.
    """
    from kiro_crew.pod.config import DEFAULT_LIVE_PORT, _env_int

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("KIROCREW_POD_LIVE_PORT", raw)
        producer_port = _env_int("KIROCREW_POD_LIVE_PORT", DEFAULT_LIVE_PORT)
    assert 1 <= producer_port <= 65535, "matrix must only carry bindable ports"

    res = _run_safety_refusal(tmp_path, producer_port, raw)
    assert res.returncode == 1, res.stdout + res.stderr
    assert f"SAFETY — pod resolved to production port {producer_port}, aborting" in res.stdout
    assert "CONTINUED" not in res.stdout


def _pod_live_port_contract() -> tuple[int, str]:
    tree = ast.parse(POD_CONFIG.read_text(encoding="utf-8"))
    default_assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "DEFAULT_LIVE_PORT"
            for target in node.targets
        )
    )
    assert isinstance(default_assignment.value, ast.Constant)
    assert isinstance(default_assignment.value.value, int)

    pod_config = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "PodConfig"
    )
    load = next(
        node
        for node in pod_config.body
        if isinstance(node, ast.FunctionDef) and node.name == "load"
    )
    constructor = next(
        node
        for node in ast.walk(load)
        if isinstance(node, ast.Call)
        and any(keyword.arg == "live_port" for keyword in node.keywords)
    )
    live_port = next(
        keyword.value for keyword in constructor.keywords if keyword.arg == "live_port"
    )
    assert isinstance(live_port, ast.Call)
    assert isinstance(live_port.func, ast.Name) and live_port.func.id == "_env_int"
    assert len(live_port.args) == 2
    env_name, default_name = live_port.args
    assert isinstance(env_name, ast.Constant) and isinstance(env_name.value, str)
    assert isinstance(default_name, ast.Name) and default_name.id == "DEFAULT_LIVE_PORT"
    return default_assignment.value.value, env_name.value


def test_the_live_port_parse_matches_the_producer():
    # Pin PodConfig.load line 226: live_port=_env_int("KIROCREW_POD_LIVE_PORT", DEFAULT_LIVE_PORT).
    default_live_port, live_port_env = _pod_live_port_contract()
    shell_source = SCRIPT.read_text(encoding="utf-8")
    shell_default = re.search(r"^DEFAULT_LIVE_PORT=([0-9]+)$", shell_source, re.MULTILINE)
    shell_env = re.search(r'^raw = os\.environ\.get\("([A-Z0-9_]+)"\)$', shell_source, re.MULTILINE)
    assert shell_default is not None
    assert shell_env is not None
    assert int(shell_default.group(1)) == default_live_port
    assert shell_env.group(1) == live_port_env

    # The harness resolves that variable by evaluating the producer's own predicate
    # rather than reimplementing it, which is what makes the two parses agree by
    # construction instead of by review. Pin the shared expression: a change to
    # `_env_int` has to be carried here in the same commit.
    env_int_src = ast.get_source_segment(
        POD_CONFIG.read_text(encoding="utf-8"),
        next(
            node
            for node in ast.walk(ast.parse(POD_CONFIG.read_text(encoding="utf-8")))
            if isinstance(node, ast.FunctionDef) and node.name == "_env_int"
        ),
    )
    assert env_int_src is not None
    for expression in ('val.strip().lstrip("-").isdigit()', "int(val.strip())"):
        producer_expression = expression
        harness_expression = expression.replace("val", "raw")
        assert producer_expression in env_int_src, producer_expression
        assert harness_expression in shell_source, harness_expression
