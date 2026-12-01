"""The live extglob program-word reader agrees with bash's extglob on the ssh-family verbs.

Wherever bash (``shopt -s extglob``) matches an ssh-family verb with an EXTGLOB word, the
floor's live reader ``argv_floor_ssh_gate._extglob_word_names_ssh_verb`` must say that word
could name a verb; a True where bash says no is a fail-closed over-reading and is allowed.

Scope: only LIVE-extglob words (those carrying an ``@(`` / ``?(`` / ``+(`` / ``*(`` / ``!(``
group) are checked, because that is exactly what the live reader judges. Two kinds of pattern
are deliberately excluded. Bare-glob ``*`` / ``?``: matching a bare glob in a program word
against a verb was the hidden-verb matcher of the scheduler reading, which is deferred to the
follow-up issue (branch ``r74-scheduler-followup``); the live reader does not treat a bare glob
as naming a verb, and a bare-glob program word is left to main's own command reading. Plain
literals (``ssh`` with no group): these are judged by the floor's literal-verb path, not the
extglob reader, so the extglob reader correctly reports no verb for them. All patterns are
checked in one bash child.
"""

from __future__ import annotations

import itertools
import re
import shutil
import subprocess

import pytest

from kiro_crew.security import argv_floor_ssh_gate as _gate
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
    # Only live-extglob words are the reader's job; drop pure literals (judged elsewhere).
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
def test_the_reader_finds_every_verb_bash_extglob_matches():
    patterns = _patterns()
    bash = _bash_matches_a_verb(patterns)
    missed = [p for p, hit in bash.items() if hit and not _gate._extglob_word_names_ssh_verb(p)]
    assert missed == [], missed[:20]


@pytest.mark.parametrize("pat", ["ss+(h)", "+(s)h", "s+(s)h", "s!(x)h"])
def test_a_plus_or_bang_extglob_can_name_ssh(pat):
    assert _gate._extglob_word_names_ssh_verb(pat) is True
