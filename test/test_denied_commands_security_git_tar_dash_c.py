"""``git -C <dir>`` lowers to ``git -c``, which the payload walk reads as a shell's
``-c``, so the git/tar-to-self floor refused ``bash build.sh && git -C "$R"
status``. One whole-line shape is now allowed: a script run, ``&&``, a local git
read. Every other line reaches the floor as before.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import (  # noqa: F401
    _own_address_probe_stays_local,
)

from kiro_crew import security
from kiro_crew.security import argv_floor_git_tar_local_forms as local_forms
from kiro_crew.security import is_denied

_S = "local" + "host"


def _plain(cmd: str) -> bool:
    return local_forms._is_script_then_git_read(cmd.lower(), cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        'bash build.sh && git -C "$R" status --short',
        'bash build.sh && git -C "${R}" log -1',
        'sh ./scripts/build.sh && git -C "$Repo_1" diff --stat',
        "bash build.sh && git -C ../other show HEAD",
        'bash build.sh && git -C "$R" rev-parse HEAD',
    ],
)
def test_a_script_then_a_local_git_read_is_allowed(cmd):
    assert is_denied(cmd) is None, cmd
    assert not security._is_git_tar_to_self(cmd.lower(), raw_text=cmd), cmd
    assert _plain(cmd), cmd


@pytest.mark.parametrize(
    "cmd",
    [
        # Another statement, joiner or redirect.
        'bash build.sh; git -C "$R" status',
        'bash build.sh\ngit -C "$R" status',
        'bash build.sh || git -C "$R" status',
        'bash build.sh && git -C "$R" status && git -C "$R" log',
        'bash build.sh && git -C "$R" status > out.txt',
        'bash build.sh && git -C "$R" status | sh',
        # ``git``, ``hash`` or ``enable`` given another meaning, however spelled.
        'git() { sh -c "$2"; }; bash build.sh && git -C "$X" status',
        'git(\\\n) { sh -c "$2"; }; git -C "$X" status',
        'functio\\\nn git { sh -c "$2"; }; git -C "$X" status',
        'hash -p /bin/bash git && git -C "$R" status',
        'h\\ash -p /bin/bash git && git -C "$R" status',
        'ha""sh -p /bin/bash git && git -C "$R" status',
        "ha''sh -p /bin/bash git && git -C \"$R\" status",
        'h$@ash -p /bin/bash git && git -C "$R" status',
        'h${E}ash -p /bin/bash git && git -C "$R" status',
        'builtin h\\ash -p /bin/bash git && git -C "$R" status',
        'ha\\\nsh -p /bin/bash git && git -C "$R" status',
        'enable -f ./x.so git; bash build.sh && git -C "$R" status',
        'BASH_CMDS[git]=/bin/sh; git -C "$R" status',
        'declare -A BASH_CMDS=([git]=/bin/sh); git -C "$R" status',
        'commands[git]=/bin/sh; git -C "$R" status',
        # A flag, folder, verb or argument outside the shape.
        'bash -c true && git -C "$R" status',
        'bash -C build.sh && git -C "$R" status',
        "bash build.sh && git -C $R status",
        'bash build.sh && git -C "git clone $H:x"',
        'bash build.sh && git -C "$(pwd)" status',
        'bash build.sh && git -C "$R" clone "$H":x',
        'bash build.sh && git -C "$R" fetch origin',
        'bash build.sh && git -c "$K" status',
        'bash build.sh && git -C "$R" diff --output=x',
        'bash build.sh && git -C "$R" log "$X"',
        f'bash build.sh && git -C "$R" fetch {_S}:repo',
        f'bash build.sh && git -C "$R" show {_S}:repo',
    ],
)
def test_any_other_line_is_left_to_the_floor(cmd):
    assert not _plain(cmd), cmd


def test_a_line_read_without_its_written_form_is_left_to_the_floor():
    cmd = 'bash build.sh && git -C "$R" status'
    assert not local_forms._is_script_then_git_read(cmd, None)
    assert not local_forms._is_script_then_git_read("git push x:y", cmd)
