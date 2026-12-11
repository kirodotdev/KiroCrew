"""A ``git commit`` body is data only when git reads it from stdin as message text.

git resolves any unique prefix of a long option, so ``--e`` is ``--edit``; an editing
commit hands the message to ``$GIT_EDITOR``, which runs it. The data-body exemption
applies only when every option is a known non-editing one.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import argv_floor_ssh_bodies as _bodies

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"
_BODY = "<<EOF\n%s -p 22 %s id\nEOF" % (_V, _L)


def _wrapped(opts: str) -> str:
    return "GIT_EDITOR=sh bash -c 'git commit --allow-empty %s %s'" % (opts, _BODY)


@pytest.mark.parametrize(
    "opts",
    ["--e -F -", "--ed -F -", "--edi -F -", "--e --file=-", "-ae -F -", "-se -F -", "--edit -F -"],
    ids=["e", "ed", "edi", "e-file", "ae", "se", "edit"],
)
def test_an_editing_commit_body_is_read_as_a_command(opts):
    assert _denied_by(_wrapped(opts)) == _RULE, opts


@pytest.mark.parametrize(
    "words",
    [["--allow-empty", "-f", "-"], ["--no-edit", "-f", "-"], ["--file=-"], ["-qf", "-"]],
    ids=["allow-empty", "no-edit", "file-eq", "cluster"],
)
def test_a_non_editing_stdin_commit_is_data(words):
    assert _bodies._commit_reads_its_message_from_stdin(words) is True, words


def test_a_message_flag_commit_never_reads_stdin():
    assert _bodies._commit_reads_its_message_from_stdin(["-m", "msg"]) is False


@pytest.mark.parametrize("option", ["edit", "reedit-message", "template", "interactive", "patch"])
def test_every_prefix_of_an_editing_option_keeps_the_body(option):
    for n in range(1, len(option) + 1):
        words = ["--" + option[:n], "-f", "-"]
        assert _bodies._commit_reads_its_message_from_stdin(words) is False, words


def test_an_unknown_or_ambiguous_option_keeps_the_body():
    assert _bodies._commit_reads_its_message_from_stdin(["--frobnicate", "-f", "-"]) is False
    assert _bodies._commit_reads_its_message_from_stdin(["--no", "-f", "-"]) is False
