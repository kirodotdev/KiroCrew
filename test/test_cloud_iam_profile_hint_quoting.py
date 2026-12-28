"""The profile_not_found note names commands the reader pastes into a terminal.

The profile name in them is read back from the AWS CLI's error text, so it can be an
unvalidated ``AWS_PROFILE``. The reader may paste into a POSIX shell, PowerShell or
``cmd.exe``, and no one quoting is safe in all of them, so only a plain name goes into the
commands. A real POSIX shell reads that plain name back as one argument, byte for byte.
"""

from __future__ import annotations

import os
import re
import subprocess

import pytest

from kiro_crew.cloud import iam
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

PLAIN_NAMES = ["kirocrew-test", "a.b+c_d-e", "+5", "1e3", "Dev.Account_01"]

# Each payload would split the word, end the command, print a marker or read as a flag in
# at least one of those shells. U+2019 closes a single-quoted string in PowerShell.
AWKWARD_NAMES = [
    "my profile",
    "it's",
    "x\u2019;echo injected;#",
    '"double"',
    "a$HOME",
    "x;echo injected",
    "x`echo injected`",
    "$(echo injected)",
    "a&b",
    "a%PATH%",
    "tab\there",
    "-dash",
]


def _shell_words(command: str) -> list[str]:
    """The argv ``/bin/sh`` builds from *command*, printed NUL-separated by printf."""
    out = subprocess.run(
        ["/bin/sh", "-c", 'eval "set -- $1"; printf "%s\\0" "$@"', "sh", command],
        capture_output=True,
        **UTF8_TEXT,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout
    return out.split("\0")[:-1]


def _note(profile: str) -> str:
    stderr = f"\naws: [ERROR]: The config profile ({profile}) could not be found\n"
    cause, note = iam.plain_credential_failure(255, stderr)
    assert cause == "profile_not_found"
    return note


def _commands(profile: str) -> list[str]:
    match = re.search(r"Run `(.+)` \(or `(.+)`\), then retry\.$", _note(profile), re.S)
    assert match, _note(profile)
    return [match[1], match[2]]


@pytest.mark.parametrize("name", PLAIN_NAMES)
def test_a_plain_name_reads_as_typed(name: str) -> None:
    assert _commands(name) == [
        f"aws configure sso --profile {name}",
        f"aws configure --profile {name}",
    ]


@pytest.mark.skipif(os.name == "nt", reason="runs the commands through /bin/sh")
@pytest.mark.parametrize("name", PLAIN_NAMES)
def test_a_plain_name_reaches_the_cli_as_one_argument(name: str) -> None:
    sso, configure = _commands(name)
    assert _shell_words(sso) == ["aws", "configure", "sso", "--profile", name]
    assert _shell_words(configure) == ["aws", "configure", "--profile", name]


@pytest.mark.parametrize("name", AWKWARD_NAMES)
def test_an_awkward_name_stays_out_of_the_commands(name: str) -> None:
    note = _note(name)
    assert re.findall(r"`([^`]*)`", note.replace(name, "")) == ["aws configure sso"]
    assert note == (
        f"There is no AWS profile named {name} on this computer. Run `aws configure sso` "
        "and type that name at its profile name prompt, then retry."
    )
