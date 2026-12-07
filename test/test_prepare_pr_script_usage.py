"""`--help` and unknown flags on the prepare-pr scripts that parse argv by hand.

`pr_findings.py` and `pr_status.py` took any argument they did not know as the
PR number, so `--help` reached `gh pr view --help --json ...`. gh prints its own
help and exits 0, and the scripts then crashed in `json.loads` on that text.
`resolve_profile.py` took `--help` as the repo root and printed a profile, and
`preflight.py` ignored it and ran every check, fetch and remote probe included.
A usage request must print the script's own usage and an unknown flag must be a
usage error, both without running git or gh.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from skill_script_helpers import load_skill_script

SCRIPTS = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
)
HAND_PARSED_SCRIPTS = ("pr_findings.py", "pr_status.py", "resolve_profile.py", "preflight.py")


@pytest.fixture
def load_without_tools(monkeypatch):
    """Load a script with every git/gh runner replaced by one that fails the test.

    `preflight.py` imports its `push_guard.py` sibling by name, as it does when run
    from the scripts directory, so that sibling is registered under its own name
    for the test only.
    """
    monkeypatch.setitem(
        sys.modules, "push_guard", load_skill_script("push_guard", SCRIPTS / "push_guard.py")
    )

    def refuse(*args, **_kwargs):
        raise AssertionError("argument handling must not run {}".format(args))

    def load(name: str):
        module = load_skill_script("prepare_pr_usage_" + name[:-3], SCRIPTS / name)
        module.run = refuse
        if hasattr(module, "_git"):
            module._git = refuse
        return module

    return load


@pytest.mark.parametrize("name", HAND_PARSED_SCRIPTS)
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_a_help_flag_prints_the_usage_and_exits_zero(
    name: str, flag: str, load_without_tools, capsys
) -> None:
    module = load_without_tools(name)

    assert module.main([name, flag]) == 0

    out = capsys.readouterr().out
    assert out.strip() == module.__doc__.strip()
    assert "Usage:" in out


@pytest.mark.parametrize("name", HAND_PARSED_SCRIPTS)
def test_a_help_flag_after_a_positional_argument_still_prints_the_usage(
    name: str, load_without_tools, capsys
) -> None:
    module = load_without_tools(name)

    assert module.main([name, "42", "--help"]) == 0

    assert "Usage:" in capsys.readouterr().out


@pytest.mark.parametrize("name", HAND_PARSED_SCRIPTS)
def test_an_unknown_flag_is_a_usage_error(name: str, load_without_tools, capsys) -> None:
    module = load_without_tools(name)

    assert module.main([name, "--no-such-flag"]) == 2

    err = capsys.readouterr().err
    assert "unrecognized argument '--no-such-flag'" in err
    assert "could not read PR" not in err
