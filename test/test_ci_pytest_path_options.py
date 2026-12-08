"""No workflow gives pytest's rootdir search a path outside the checkout.

pytest picks its rootdir from the arguments it reads as test paths before it
loads a `-p` or entry-point plugin, so the value of a plugin option given as a
token of its own counts as a test path there. When that value names a folder
outside the checkout that exists, the rootdir moves to the folder's common
ancestor with the checkout, and the run collects under other node ids or stops
at startup. A first session's progress folder exists by the time its xdist
workers and the next run in the same step parse that command line again (the
shard retry pass does too, and names the session's config file to keep its
rootdir: `scripts/ci_shard_retry.py`). Spelt `--opt=PATH`, the value stays out
of the search (`scripts/ci_file_shards.py`).

These tests read every pytest command line the workflows build, fill in its
arrays and variables, and ask pytest's own early parser which arguments it
takes as test paths.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml
from _pytest.config import get_config

ROOT = Path(__file__).resolve().parents[1]
# What every location outside the checkout reads as once a script is filled in.
OUTSIDE = "/outside-the-checkout"
_OUTSIDE_VARIABLES = frozenset(
    {"RUNNER_TEMP", "RUNNER_TOOL_CACHE", "HOME", "TMPDIR", "TEMP", "TMP"}
)
_EXPRESSION_VALUES = {"runner.temp": "$RUNNER_TEMP", "github.workspace": "."}
_ARRAY = re.compile(r"^\s*(\w+)(\+?)=\((.*)\)\s*$")
_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?(\w+)=(\S.*)$")
_EXPANSION = re.compile(r'\$\{(\w+)\[@\]\+"\$\{\1\[@\]\}"\}|"\$\{(\w+)\[@\]\}"')
_EXPRESSION = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
_VARIABLE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
_COMMAND_END = re.compile(r"^(\|\|?|&&|;|&|\d*[<>].*)$")


def _fill(text: str, values: dict[str, str], depth: int = 0) -> str:
    """``text`` with its GitHub expressions and shell variables replaced by their values."""
    text = _EXPRESSION.sub(lambda match: _EXPRESSION_VALUES.get(match[1], "1"), text)

    def value(match: re.Match[str]) -> str:
        name = match[1] or match[2]
        if name in _OUTSIDE_VARIABLES:
            return OUTSIDE
        if name in values and depth < 5:
            return _fill(values[name], values, depth + 1)
        # A count, a shard number, a digest: no path on either side of the checkout.
        return "1"

    return _VARIABLE.sub(value, text)


def _assigned(text: str) -> str:
    """The word a shell assignment stores, unquoted; ``1`` for anything else."""
    try:
        words = shlex.split(text, comments=True)
    except ValueError:
        return "1"
    return words[0] if len(words) == 1 else "1"


def _starts_pytest(words: list[str], at: int) -> int:
    """How many words name a pytest run at ``words[at]``; 0 when none does."""
    word, after = words[at], words[at + 1] if at + 1 < len(words) else ""
    if word == "pytest" or word.endswith("/pytest"):
        return 1
    if (word, after) == ("-m", "pytest"):
        return 2
    # `ci_main_red_skip.py measure` hands its arguments to pytest.
    return 2 if word.endswith("ci_main_red_skip.py") and after == "measure" else 0


def pytest_command_lines(script: str, env: dict[str, str]) -> list[list[str]]:
    """The arguments of each pytest run in ``script``, as pytest receives them."""
    lines = script.replace("\\\n", " ").splitlines()
    arrays: dict[str, str] = {}
    values = dict(env)
    for line in lines:
        if array := _ARRAY.match(line):
            name, appended, body = array.groups()
            arrays[name] = f"{arrays.get(name, '')} {body}" if appended else body
        elif assignment := _ASSIGNMENT.match(line):
            values[assignment[1]] = _assigned(assignment[2])
    found = []
    for number, line in enumerate(lines, 1):
        if "pytest" not in line and "ci_main_red_skip.py" not in line:
            continue
        expanded = _EXPANSION.sub(lambda match: arrays.get(match[1] or match[2], ""), line)
        try:
            words = shlex.split(_fill(expanded, values), comments=True)
        except ValueError as exc:
            raise AssertionError(f"cannot split line {number}: {line!r} ({exc})") from exc
        at = 0
        while at < len(words):
            named = _starts_pytest(words, at)
            at += named or 1
            if not named:
                continue
            args = []
            while at < len(words) and not _COMMAND_END.match(words[at]):
                args.append(words[at])
                at += 1
            found.append(args)
    return found


def _strings(mapping: object) -> dict[str, str]:
    return {str(k): str(v) for k, v in mapping.items()} if isinstance(mapping, dict) else {}


def workflow_command_lines() -> list[tuple[str, list[str]]]:
    """``(where, arguments)`` for every pytest run a workflow or composite action builds."""
    found = []
    paths = sorted((ROOT / ".github/workflows").glob("*.yml"))
    paths += sorted((ROOT / ".github/actions").glob("*/action.yml"))
    for path in paths:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        jobs = {
            name: job for name, job in (data.get("jobs") or {}).items() if isinstance(job, dict)
        }
        if isinstance(data.get("runs"), dict):
            jobs["(composite action)"] = data["runs"]
        for job_name, job in jobs.items():
            job_env = {**_strings(data.get("env")), **_strings(job.get("env"))}
            for step in job.get("steps") or []:
                script = step.get("run") if isinstance(step, dict) else None
                if not isinstance(script, str):
                    continue
                env = {**job_env, **_strings(step.get("env"))}
                where = f"{path.relative_to(ROOT).as_posix()} {job_name}: {step.get('name', '')}"
                found += [(where, args) for args in pytest_command_lines(script, env)]
    return found


@pytest.fixture(scope="module")
def early_parser() -> pytest.Parser:
    """pytest's command line parser as it stands at the rootdir search: built-in options only."""
    return get_config()._parser


def outside_test_paths(early_parser: pytest.Parser, args: list[str]) -> list[str]:
    """What pytest's rootdir search reads as test paths outside the checkout."""
    parsed = early_parser.parse_known_args(args)
    return [str(path) for path in parsed.file_or_dir if str(path).startswith(OUTSIDE)]


def test_no_workflow_hands_the_rootdir_search_a_path_outside_the_checkout(
    early_parser: pytest.Parser,
) -> None:
    command_lines = workflow_command_lines()
    # The scan reaches the shard steps, the shard retry's among them.
    windows = [args for where, args in command_lines if " backend-test-windows: " in where]
    linux = [args for where, args in command_lines if " backend-test: " in where]
    assert len(windows) >= 4 and len(linux) >= 4
    assert any("scripts.ci_shard_retry" in args for args in windows)
    found = [(where, outside_test_paths(early_parser, args)) for where, args in command_lines]
    assert [(where, paths) for where, paths in found if paths] == []


@pytest.mark.parametrize(
    ("script", "env", "expected"),
    [
        # A plugin option's value as its own token, through an array.
        ('A=(-p x --x-dir "$RUNNER_TEMP/p")\npython -m pytest ${A[@]+"${A[@]}"} -q\n', {}, ["p"]),
        ('A=(--x-dir="$RUNNER_TEMP/p")\npython -m pytest "${A[@]}" -q\n', {}, []),
        # Through the step's env and a line continuation, and through a shell variable.
        ('pytest -q \\\n  --x-list "$LIST" test/a.py\n', {"LIST": "${{ runner.temp }}/l"}, ["l"]),
        ('OUT="$HOME/o"\npytest --x-out "$OUT" -n "$WORKERS"\n', {}, ["o"]),
        # pytest binds a built-in option's value before the search; a pipe ends the run.
        ('pytest --basetemp "${RUNNER_TEMP}/t" -q 2>&1 | tee "$RUNNER_TEMP/log"\n', {}, []),
        ('python3 scripts/ci_main_red_skip.py measure --x-dir "$TMPDIR/m"\n', {}, ["m"]),
        ('pytest -q a || pytest --x-dir "$TMP/two" b\n', {}, ["two"]),
    ],
)
def test_the_scan_finds_what_the_rootdir_search_reads(
    early_parser: pytest.Parser, script: str, env: dict[str, str], expected: list[str]
) -> None:
    found = [outside_test_paths(early_parser, args) for args in pytest_command_lines(script, env)]
    assert [path for paths in found for path in paths] == [f"{OUTSIDE}/{name}" for name in expected]


def test_a_line_that_only_mentions_pytest_is_no_run() -> None:
    assert pytest_command_lines('echo "pytest workers: $WORKERS"\n# pytest -q\n', {}) == []
