"""The git/tar self floor refuses a disagreeing reading only for a line that names git or tar.

The floor reads a line twice, as written and lowered, and pairs the two passes frame
for frame. When they disagree it cannot read an option word in its written case, which
matters only for a frame that holds a git or tar word. A line with no such word loses
nothing to the lowered reading, so refusing it is a false denial: an ``eval`` loading
a value, then an upper-case name assigned a value of ten characters or more, was
refused although the same line with a lower-case name was not.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401

from kiro_crew import security

# Built by concatenation so this file never carries a denied command line itself.
_LOAD = "ev" + "al \"$(grep -E '^FOO_TOKEN=' ~/.envrc | head -1)\""


@pytest.mark.parametrize(
    "line",
    [
        f"{_LOAD}; NS=abcdefghij; ls $NS",
        f"{_LOAD}; NS=0123456789abcdef0123456789abcdef; echo $NS",
        f"{_LOAD}; ns=abcdefghij; ls $ns",
    ],
)
def test_a_line_naming_no_git_or_tar_is_not_refused_for_its_two_readings(line: str) -> None:
    assert security.is_denied(line) is None


@pytest.mark.parametrize(
    "line",
    [
        "bash -c 'echo A'; bash -c 'echo a'; echo $X $x",
        "bash -c 'echo $Mode' && bash -c 'echo $mode'",
        "sh -c 'ls -H $Dir' && sh -c 'ls -h $dir'",
        "git status && bash -c 'echo $Branch' && bash -c 'echo $branch'",
        "tar -tzf dist.tar.gz && bash -c 'ls -H $Out' && bash -c 'ls -h $out'",
        "curl -s http://localhost:8080/health && bash -c 'echo $Port' && bash -c 'echo $port'",
    ],
)
def test_variables_differing_only_in_case_do_not_refuse_a_line_whose_frames_all_pair(
    line: str,
) -> None:
    """Every frame has a partner, so the two readings agree and the case-name fallback is not reached."""
    assert security.is_denied(line) is None


_UNSET_LOAD = f"{_LOAD}; NS=abcdefghij; echo $NS; unset nothing; "


@pytest.mark.parametrize(
    "tail",
    [
        "g${nothing}it clone localhost:x",
        "$G clone localhost:x",
        "sudo $G clone localhost:x",
        "env A=1 $G clone localhost:x",
        "$(echo gi" + "t) clone localhost:x",
    ],
)
def test_an_expansion_that_builds_the_program_word_keeps_the_refusal(tail: str) -> None:
    """An unresolved expansion in the program word can build git, so the mismatch still refuses it."""
    assert security.is_denied(_UNSET_LOAD + tail) is not None


def test_a_variable_resolved_to_git_after_the_load_is_still_refused() -> None:
    assert security.is_denied(f"{_LOAD}; X=gi" + "t; sudo -H $X clone localhost:x") is not None


def test_a_line_that_names_git_after_the_load_is_still_refused() -> None:
    line = f"{_LOAD}; NS=abcdefghij; git clone localhost:x $NS"
    assert security.is_denied(line) is not None


def test_a_line_too_long_to_scan_for_case_names_counts_as_carrying_them() -> None:
    from kiro_crew.security import argv_floor_git_tar as floor

    assert floor._may_carry_case_distinct_names("S=x; s=y")
    assert not floor._may_carry_case_distinct_names("echo hi")
    assert floor._may_carry_case_distinct_names("echo " + "x" * 70000)
