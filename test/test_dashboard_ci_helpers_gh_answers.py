"""The two shipped CI upkeep helpers, run as scripts against gh's real answers.

``project-report/helpers/project_report_ci.py`` and ``pr-watch/helpers/pr_watch_lanes.py``
run ``gh pr checks`` and print a ready ``dashboard_write`` payload. Every case runs the
shipped file as a child with a ``/bin/sh`` stub ``gh`` first on ``PATH`` that answers
from a table and records each call, so what is pinned is the script a Bot runs. One
module-scoped fixture runs every case's child in turn, on one worker.

A head with no check at all is answered by gh with exit 1, nothing on stdout and
``no checks reported on the '<branch>' branch`` (the answer
``test_accept_eval_pr_checks_errors.py`` pins for the same call). For a CI board that
is an empty board, and pr-watch keeps every other watched PR's lanes. Every other
empty-stdout answer still ends the helper with gh's error.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import dashboard_agentic
from kiro_crew.dashboard_templates.manifest import load_template
from kiro_crew.testing.wait import default_timeout

BUILTIN = Path(__file__).resolve().parents[1] / "src/kiro_crew/dashboard_templates/builtin"

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the stub gh is a /bin/sh script"),
    pytest.mark.xdist_group(name="dashboard_ci_helpers_gh_answers"),
]

#: PR 7's checks; gh exits 1 when one failed and still prints the JSON.
CHECKS_7 = [
    {"name": "Backend", "bucket": "fail"},
    {"name": "Lint", "bucket": "pass"},
    {"name": "Docs", "bucket": "skipping"},
    {"name": "UX", "bucket": "pending"},
]
NO_CHECKS = [1, "", "no checks reported on the 'docs-only' branch\n"]

#: Empty-stdout answers that are not "no checks yet": each still ends the helper.
FAILURES = {
    "no such PR": [1, "", "GraphQL: Could not resolve to a PullRequest with the number of 9.\n"],
    "no login": [4, "", "To get started with GitHub CLI, please run:  gh auth login\n"],
    "rate limit": [1, "", "HTTP 403: API rate limit exceeded for user ID 1.\n"],
    "network": [1, "", "error connecting to api.github.com\n"],
    "empty stderr": [1, "", ""],
    "required only": [1, "", "no required checks reported on the 'docs-only' branch\n"],
    "no checks, other exit": [8, "", "no checks reported on the 'docs-only' branch\n"],
    "no checks, more text": [1, "", "no checks reported on the 'docs-only' branch\nboom\n"],
}

CI = ("project-report", "project_report_ci.py")
LANES = ("pr-watch", "pr_watch_lanes.py")


def _answers(pr9_checks: list[Any]) -> dict[str, list[Any]]:
    return {
        "pr view 7": [0, json.dumps({"headRefOid": "7777777777abcdef", "number": 7}), ""],
        "pr view 9": [0, json.dumps({"headRefOid": "9999999999abcdef", "number": 9}), ""],
        "pr checks 7": [1, json.dumps(CHECKS_7), ""],
        "pr checks 9": pr9_checks,
    }


def _prs(*prs: str) -> list[str]:
    return ["--repo", "o/r", *[arg for pr in prs for arg in ("--pr", pr)]]


#: name -> (template and helper, the stub's answers, the helper's arguments).
CASES: dict[str, tuple[tuple[str, str], dict[str, list[Any]], list[str]]] = {
    "ci no checks": (CI, _answers(NO_CHECKS), [*_prs("9"), "--item", "it_2"]),
    "ci head read": (CI, {**_answers(NO_CHECKS), "pr view 9": NO_CHECKS}, _prs("9")),
    "lanes no checks": (LANES, _answers(NO_CHECKS), _prs("7", "9")),
    "lanes empty list": (LANES, _answers([1, "[]", ""]), _prs("7", "9")),
    **{
        f"ci {name}": (CI, _answers(a), [*_prs("9"), "--item", "it_2"])
        for name, a in FAILURES.items()
    },
    **{f"lanes {name}": (LANES, _answers(a), _prs("7", "9")) for name, a in FAILURES.items()},
}


def _stub(bindir: Path, answers: dict[str, list[Any]]) -> None:
    """A ``/bin/sh`` gh answering *answers* by ``"$1 $2 $3"``; it logs each call."""
    branches = []
    for n, (key, (code, out, err)) in enumerate(answers.items()):
        assert "'" not in key, key
        for part, text in (("code", str(code)), ("out", out), ("err", err)):
            (bindir / f"{part}.{n}").write_text(text, encoding="utf-8")
        branches.append(f"  '{key}') n={n};;")
    script = "\n".join(
        [
            "#!/bin/sh",
            'd=$(dirname "$0")',
            'printf \'%s\\037\' "$@" >> "$d/calls"; printf \'\\n\' >> "$d/calls"',
            'case "$1 $2 $3" in',
            *branches,
            "  *) echo unexpected call >&2; exit 1;;",
            "esac",
            'cat "$d/out.$n"; cat "$d/err.$n" >&2; exit "$(cat "$d/code.$n")"',
            "",
        ]
    )
    (bindir / "gh").write_text(script, encoding="utf-8")
    (bindir / "gh").chmod(0o755)


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict[str, tuple[subprocess.CompletedProcess[str], list[list[str]]]]:
    """Every case's helper run and the gh calls it made, one child at a time."""
    out = {}
    for i, (name, ((tid, helper), answers, args)) in enumerate(CASES.items()):
        bindir = tmp_path_factory.mktemp(f"case{i}")
        _stub(bindir, answers)
        env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"}
        proc = subprocess.run(
            [sys.executable, str(BUILTIN / tid / "helpers" / helper), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=default_timeout(),
            check=False,
        )
        log = bindir / "calls"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        out[name] = (proc, [line.split("\x1f")[:-1] for line in lines])
    return out


def _value(runs: Any, name: str) -> Any:
    proc, _calls = runs[name]
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["value"]


def _accepted(tid: str, field: str, value: Any) -> None:
    manifest, _html = load_template(BUILTIN / tid)
    dashboard_agentic.check_write(
        dashboard_agentic.Instance(manifest=manifest, instance_version=1), field, value
    )


def _ended(runs: Any, name: str, call: str) -> None:
    proc, _calls = runs[name]
    assert (proc.returncode, proc.stdout) == (1, "")
    assert proc.stderr.startswith(f"gh {call} failed: "), proc.stderr


class TestNoChecksYet:
    def test_project_report_writes_an_empty_board_for_the_new_head(self, runs) -> None:
        value = _value(runs, "ci no checks")
        assert value == {
            "pr": "9",
            "head": "9999999999",
            "lanes": [],
            "checks": {"it_2": {"pass": 0, "fail": 0, "running": 0}},
        }
        _accepted("project-report", "ci", value)

    def test_pr_watch_keeps_every_other_watched_prs_lanes(self, runs) -> None:
        lanes = _value(runs, "lanes no checks")
        # PR 7's lanes, exactly as when gh lists PR 9's checks as an empty table.
        assert lanes == _value(runs, "lanes empty list")
        assert [(lane["name"], lane["state"], lane["pr"]) for lane in lanes] == [
            ("Backend", "fail", 7),
            ("Lint", "pass", 7),
            ("Docs", "skipped", 7),
            ("UX", "running", 7),
        ]
        _accepted("pr-watch", "lanes", lanes)

    @pytest.mark.parametrize("name", list(FAILURES))
    def test_any_other_empty_answer_still_ends_the_ci_helper(self, runs, name) -> None:
        _ended(runs, f"ci {name}", "pr checks 9 --repo o/r --json name,bucket")

    @pytest.mark.parametrize("name", list(FAILURES))
    def test_any_other_empty_answer_still_ends_the_lanes_helper(self, runs, name) -> None:
        _ended(runs, f"lanes {name}", "pr checks 9 --repo o/r --json name,bucket")

    def test_the_head_read_is_not_an_empty_board(self, runs) -> None:
        """Only ``pr checks`` reads gh's no-checks answer as nothing yet."""
        _ended(runs, "ci head read", "pr view 9 --repo o/r --json headRefOid")
        assert [call[:3] for call in runs["ci head read"][1]] == [["pr", "view", "9"]]
