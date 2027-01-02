"""A nested script is read whole whatever the other words of its command are.

``eval`` joins its arguments into one command line. A frame that a join made does not join
again, which keeps the walk linear. That rule is for the join alone: a script a shell carries
keeps its own join, also where the same text is met as a join. The commands here only print.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import _deny_segment_views, _shell_payload_walk
from kiro_crew.security.argv_floor_ssh_bodies import _substitution_reaches_self

_SCRIPT = "eval echo 'a b'"
_JOIN = "eval eval echo \"'a b'\""  # its join is the text of _SCRIPT
_WHOLE = "echo a b"


def _walked(command: str) -> "list[str]":
    return [source.rstrip(";") for source, _tokens in _shell_payload_walk(command)]


@pytest.mark.parametrize(
    "command",
    [
        f'bash -c "{_SCRIPT}"',
        f'bash -c "{_SCRIPT}" {_JOIN}',
        f'bash -c "{_SCRIPT}"; {_JOIN}',
        f'{_JOIN}; bash -c "{_SCRIPT}"',
        f'bash<<<"{_SCRIPT}" {_JOIN}',
        f'bash -c "cd x; {_SCRIPT}" {_JOIN}',
        f'{_JOIN} $(bash -c "{_SCRIPT}")',
    ],
)
def test_a_script_keeps_its_own_join(command: str) -> None:
    assert _WHOLE in _walked(command)
    assert _WHOLE in [view.rstrip(";") for view in _deny_segment_views(command)]


@pytest.mark.parametrize("command", [f"echo $({_SCRIPT}) {_JOIN}", f"{_JOIN} $({_SCRIPT})"])
def test_a_substitution_body_keeps_its_own_join(command: str) -> None:
    assert _WHOLE in _walked(command)


def test_only_a_text_met_as_a_join_alone_is_a_join() -> None:
    from kiro_crew.security.shell_normalizer_walk import _joined_only

    assert _joined_only(["a", "a b"], {"a b"}) == {"a b"}
    assert _joined_only(["a b", "a", "a b"], {"a b"}) == set()


@pytest.mark.parametrize("unit", ["eval ", f'bash -c "{_SCRIPT}"; {_JOIN}; '])
def test_a_repeated_command_adds_no_frames(unit: str) -> None:
    """Counted, not timed: a second join per frame would make the frames grow with the text."""
    counts = {
        n: (len(_shell_payload_walk(unit * n)), len(_deny_segment_views(unit * n)))
        for n in (8, 64, 256)
    }
    assert max(walk for walk, _views in counts.values()) <= 12, counts
    assert not _substitution_reaches_self(unit * 64 + "echo $(echo ssh)")
