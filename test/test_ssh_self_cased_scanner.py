"""The ssh-to-self scanner leg judges a substitution body with its words as typed.

Main's substitution reading judges a body as typed (``sudo -H`` takes no value, ``sudo -h``
does). The folding scanner leg follows it: an as-typed twin rides beside each frame through
the fold, the printed-script read and the data-body cut, and each body is read off it by the
same span. The one place the twin is dropped is the dequoted nested-payload hand-off, where
a body is judged lowered, as main's reading judges a shell payload.
"""

from __future__ import annotations

import random

import pytest

# Seeds the own-host set with a packet-less loopback probe so ``localhost`` resolves to
# self without a live name lookup (the autouse fixture applies only where it is imported).
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import _denied_by

from kiro_crew.security import argv_floor_ssh_bodies as _bodies

_RULE = "sandbox-escape-ssh-self"
_L = "local" + "host"
_V = "s" + "sh"


@pytest.mark.parametrize(
    "cmd",
    [
        "echo $(sudo -H %s -p 22 %s id)" % (_V, _L),
        "echo `sudo -H %s %s id`" % (_V, _L),
        "echo $(echo hi; sudo -H %s %s id)" % (_V, _L),
        'echo "$(echo hi; sudo -H %s -p 22 %s id)"' % (_V, _L),
        "bash -c 'true\nsudo -H %s %s id'" % (_V, _L),
    ],
    ids=["subst", "backtick", "later-command", "dq-subst", "later-line"],
)
def test_a_cased_wrapper_option_before_a_real_self_target_is_still_refused(cmd):
    assert _denied_by(cmd) == _RULE, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        "echo $(sudo -H ls s* l*)",
        "echo `sudo -H ls s* l*`",
        "echo $(echo hi; sudo -H ls s* l*)",
    ],
    ids=["subst", "backtick", "later-command"],
)
def test_the_scanner_leg_reads_a_body_as_typed(cmd):
    assert _bodies._folded_scanner_reaches_self(cmd.lower(), cmd) is False, cmd


@pytest.mark.parametrize(
    "cmd",
    ["sudo -H ls s?\\\nh l*", "sudo -P ls s?\\\nh l*"],
    ids=["H", "P"],
)
def test_the_folded_line_is_read_as_typed(cmd):
    # A ``\``-newline split command word is read off the folded line with its words as typed.
    assert _denied_by(cmd) is None, cmd


@pytest.mark.parametrize(
    "cmd",
    ["sudo -H s?\\\nh -p 22 %s id" % _L, "sudo -h x s?\\\nh -p 22 %s id" % _L],
    ids=["H", "h"],
)
def test_a_folded_self_target_after_a_cased_option_is_still_refused(cmd):
    assert _denied_by(cmd) == _RULE, cmd


def test_dropping_the_as_typed_twin_reddens_a_cased_allow(monkeypatch):
    # Mutant: the scanner judges every body lowered.
    monkeypatch.setattr(_bodies, "_carry_case", lambda before, after, cased: None)
    cmd = "echo $(sudo -H ls s* l*)"
    assert _bodies._folded_scanner_reaches_self(cmd.lower(), cmd) is True


def _frame_transforms(low):
    folded = _bodies._fold_outside_quoted_heredocs(low)
    yield low, folded
    printed = _bodies._PRINTED_SCRIPT_RE.fullmatch(folded)
    if printed is not None:
        folded = printed.group(2)
    yield folded, _bodies._cut_data_bodies(folded)
    yield folded, _bodies._cut_data_bodies(folded, descended=False)


def _corpus_rows():
    rows = []
    for name in ("test_ssh_self_executed_scripts.py",):
        path = __import__("pathlib").Path(__file__).parent / name
        rows += [
            ln for ln in path.read_text(encoding="utf-8").split("\n") if "<<" in ln or "\\\\" in ln
        ]
    rng = random.Random(35314)
    alphabet = "aAbBsShH \\\n'\"$()<>|;&#-"
    rows += ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 40))) for _ in range(4000)]
    rows += [
        "cat <<EOF\nA\\\nb\nEOF\nSudo -H x",
        "Bash -c 'True\\\nSsh x'",
        "# Note\nEcho $(Sudo -H x)",
    ]
    return rows


def test_every_frame_transform_keeps_the_as_typed_twin_aligned():
    """Each frame transform only deletes characters, so the twin read by
    :func:`_carry_case` has the transformed frame's length and lowers to it, row after row."""
    for raw in _corpus_rows():
        low = raw.lower()
        cased = raw
        for before, after in _frame_transforms(low):
            twin = _bodies._carry_case(before, after, cased if len(cased) == len(before) else None)
            if len(cased) == len(before):
                assert twin is not None, (raw, before, after)
                assert len(twin) == len(after) and twin.lower() == after, (raw, after, twin)
                cased = twin
