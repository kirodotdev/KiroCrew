"""The refuse-only extglob check agrees with bash's extglob on the ssh-family verbs.

Wherever bash (``shopt -s extglob``) matches an ssh-family verb with an extglob word, the
check ``argv_floor_ssh_extglob.extglob_could_name_ssh_verb`` must say the word could name a
verb; a True where bash says no is a fail-closed over-reading and is allowed. Only words that
carry an ``@(`` / ``?(`` / ``+(`` / ``*(`` / ``!(`` group are checked, the check's whole job;
a plain literal or a bare glob is main's own reading. All patterns run in one bash child.
"""

from __future__ import annotations

import itertools
import re
import shutil
import subprocess

import pytest

from kiro_crew.subprocess_utf8 import UTF8_TEXT

#: A live-extglob opener: a ``(`` introduced by one of ``@ ? * + !``.
_LIVE_EXTGLOB = re.compile(r"[@?*+!]\(")

#: Half the module's 120 s pytest timeout, so a stalled child fails here by name.
_BASH_TIMEOUT = 50.0

#: The absolute bash path resolved once, so the child runs the system bash a PATH entry
#: cannot shadow (the floor's own executed-program tests take the same absolute spelling).
_BASH = shutil.which("bash")

_VERBS = ("ssh", "scp", "sftp", "rsync")
_HAND = [
    "ss+(h)",
    "+(s)h",
    "s+(s)h",
    "s!(x)h",
    "ss*(h)",
    "s@(s)h",
    "s?(s)h",
    "+(s|x)h",
    "!(x)",
    "s!(s)h",
    "+(s)+(h)",
    "*(s)*(h)",
    "r+(s)ync",
    "sf+(t)p",
]
#: Extglob-group atoms only -- no bare-glob ``*`` / ``?`` (see the module docstring).
_ATOMS = ["s", "h", "x", "+(s)", "+(h)", "!(x)", "@(s|h)", "?(s)", "*(h)", "!(s)"]


def _patterns():
    gen = ["".join(p) for n in (1, 2, 3) for p in itertools.product(_ATOMS, repeat=n)]
    # Only extglob words are the check's job; drop pure literals (judged elsewhere).
    return [p for p in dict.fromkeys(_HAND + gen) if _LIVE_EXTGLOB.search(p)]


def _bash_matches_a_verb(patterns):
    """For each pattern, whether bash's extglob matches it to ANY ssh-family verb."""
    lines = ["shopt -s extglob"]
    for pat in patterns:
        for verb in _VERBS:
            lines.append("[[ %s == %s ]] && echo 1 || echo 0" % (verb, pat))
    try:
        out = subprocess.run(
            [_BASH, "-s"],
            input="\n".join(lines),
            capture_output=True,
            check=True,
            timeout=_BASH_TIMEOUT,  # flake-ok: wall-clock ceiling on a real bash subprocess; the test asserts bash's verdict, never timing
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("bash extglob child did not answer within %ss" % _BASH_TIMEOUT)
    flags = out.stdout.split()
    assert len(flags) == len(patterns) * len(_VERBS)
    # Read a fixed block of len(_VERBS) flags per pattern; ``any`` over a materialised block,
    # never a generator over the shared iterator (which would short-circuit and desync).
    return {
        pat: any(f == "1" for f in flags[i * len(_VERBS) : (i + 1) * len(_VERBS)])
        for i, pat in enumerate(patterns)
    }


@pytest.mark.skipif(_BASH is None, reason="needs bash")
def test_the_check_finds_every_verb_bash_extglob_matches():
    patterns = _patterns()
    bash = _bash_matches_a_verb(patterns)
    # Imported here, not at module level, so a revert of the check fails this test at call
    # time instead of erroring the whole run at collection.
    from kiro_crew.security import argv_floor_ssh_extglob as _ext

    missed = [p for p, hit in bash.items() if hit and not _ext.extglob_could_name_ssh_verb(p)]
    assert missed == [], missed[:20]


@pytest.mark.parametrize("pat", ["ss+(h)", "+(s)h", "s+(s)h", "s!(x)h"])
def test_a_plus_or_bang_extglob_can_name_ssh(pat):
    from kiro_crew.security import argv_floor_ssh_extglob as _ext

    assert _ext.extglob_could_name_ssh_verb(pat) is True
