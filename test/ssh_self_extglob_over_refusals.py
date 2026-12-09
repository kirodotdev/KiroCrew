"""Rows of main's benign lists that the ssh-to-self floor's extglob check refuses by design.

A ``!(..)`` group can match any name, an ssh program's too, and the check refuses an
extglob word that could name one wherever it sits, so these rows are declared
over-refusals. ``! (cmd)`` with a blank is a negated subshell the check leaves alone; for a
file list, name the files. A narrower reading that allows them (an ``!(..)`` group past a
command's first word names nothing) was measured and let reaching rows through, so it is
not in the floor.

Main's lists stay as main has them; :func:`declared_over_refusal` marks these rows as an
expected failure there, strict, so a change that allows one again turns that case red.
"""

from __future__ import annotations

import pytest

BANG_GROUP_OVER_REFUSED = (
    "node -e 'if(!(x)) process.exit(1)'",
    "awk '!(NR%2)' /tmp/x",
    "tar czf /tmp/b.tgz ~/projects/!(node_modules)",
    "ls ~/!(Downloads)",
)


def declared_over_refusal(cmd: str):
    """*cmd*, marked as a strict expected failure when it is a declared over-refusal."""
    if cmd in BANG_GROUP_OVER_REFUSED:
        return pytest.param(
            cmd,
            marks=pytest.mark.xfail(
                strict=True, reason="declared over-refusal of the ssh-to-self extglob check"
            ),
        )
    return cmd
