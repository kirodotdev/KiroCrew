"""``pr_checks``: a ``gh`` that could not read the checks is an ``error``, not a ``fail``."""

from __future__ import annotations

from pathlib import Path

import pytest
from skill_script_helpers import load_skill_script

from kiro_crew.skills import _BUILTIN_SKILLS_DIR

SCRIPT = Path(_BUILTIN_SKILLS_DIR) / "goal-conductor" / "scripts" / "accept_eval.py"
HEAD = "a" * 40
TABLE = "build\tfail\t1m2s\thttps://example.test/run/1\nlint\tpass\t10s\thttps://example.test/run/2"


class _Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _verdict(monkeypatch, checks):
    mod = load_skill_script("_accept_eval_pr_checks_errors_under_test", SCRIPT)

    def _fake_run(argv, **kwargs):
        if "headRefOid" in argv:
            return _Proc(0, HEAD)
        return _Proc(*checks)

    monkeypatch.setattr(mod.subprocess, "run", _fake_run)
    return mod._evaluate({"accept": {"kind": "pr_checks", "pr": 7, "repo": "owner/name"}})[0]


@pytest.mark.parametrize(
    "checks",
    [
        (1, "", "no checks reported on the 'feat/x' branch"),
        (1, "", "GraphQL: Could not resolve to a PullRequest with the number of 7."),
        (1, "", "no required checks reported on the 'feat/x' branch"),
        (4, "", "To get started with GitHub CLI, please run:  gh auth login"),
        (2, "", "cancelled"),
        # Pin both halves of the rule: a non-1 exit with output on stdout, and
        # exit 1 whose stdout is only whitespace, are still not a check table.
        (4, "Welcome to GitHub CLI!", "To get started with GitHub CLI, please run:  gh auth login"),
        (1, " \n", "no checks reported on the 'feat/x' branch"),
    ],
)
def test_a_gh_that_could_not_read_the_checks_is_an_error(monkeypatch, checks):
    assert _verdict(monkeypatch, checks) == "error"


def test_a_failing_check_table_is_still_a_fail(monkeypatch):
    assert _verdict(monkeypatch, (1, TABLE, "")) == "fail"


def test_a_pending_check_table_is_still_pending(monkeypatch):
    assert _verdict(monkeypatch, (8, TABLE, "")) == "pending"
