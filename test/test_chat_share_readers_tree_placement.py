"""``chat_share_readers._share_tree_placement``: a session key's tree root, over live slots.

The reader folds the provider's ``dashboard:`` key to its slot name before the walk
and maps the root slot back to the session key its turns run on: the key itself
when it is its own root, a live root slot's effective key, or the history key of
a root that is no longer open. Each answer is held equal to the one the gateway
wires today (``state_parts.slot_directory._share_tree_placement``), so the two
readers cannot drift apart.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import crew_mode
from kiro_crew.dashboard import chat_share_readers
from kiro_crew.dashboard.state_parts import slot_directory

LEAD = "chat-1-1790000000"
CONDUCTOR = "chat-2-1790000000"
WORKER = "chat-3-1790000000"


def _slot(key: str, created_by: str = "", linked: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        key=key,
        _created_by=created_by,
        _saved_created_by="",
        agent="x",
        linked_session_key=linked,
    )


def _live_tree() -> SimpleNamespace:
    return SimpleNamespace(
        _slots={
            LEAD: _slot(LEAD),
            CONDUCTOR: _slot(CONDUCTOR, LEAD),
            WORKER: _slot(WORKER, CONDUCTOR),
        }
    )


@pytest.mark.parametrize(
    ("asked", "root"),
    [
        (f"dashboard:{WORKER}", f"dashboard:{LEAD}"),
        (f"dashboard:{CONDUCTOR}", f"dashboard:{LEAD}"),
        (f"dashboard:{LEAD}", f"dashboard:{LEAD}"),
    ],
)
def test_a_live_tree_roots_at_its_lead(asked: str, root: str) -> None:
    state = _live_tree()
    got = chat_share_readers._share_tree_placement(state, asked)
    assert got[0] == root
    assert got == slot_directory._share_tree_placement(state, asked)


def test_a_root_that_is_its_own_tree_answers_with_the_key_it_was_asked() -> None:
    state = SimpleNamespace(_slots={LEAD: _slot(LEAD)})
    assert chat_share_readers._share_tree_placement(state, f"dashboard:{LEAD}")[0] == (
        f"dashboard:{LEAD}"
    )


def test_a_live_root_on_a_channel_answers_with_its_channel_session_key() -> None:
    state = SimpleNamespace(
        _slots={LEAD: _slot(LEAD, linked="slack:1700000000.000100"), WORKER: _slot(WORKER, LEAD)}
    )
    got = chat_share_readers._share_tree_placement(state, f"dashboard:{WORKER}")
    assert got[0] == "slack:1700000000.000100"
    assert got == slot_directory._share_tree_placement(state, f"dashboard:{WORKER}")


def test_a_closed_root_is_named_by_its_history_key() -> None:
    # The lead's slot is gone; the persisted lineage still names it as the root.
    state = SimpleNamespace(_slots={WORKER: _slot(WORKER, CONDUCTOR)})
    edges = {CONDUCTOR: (LEAD, True)}
    with patch.object(crew_mode.LineageView, "edge", lambda self, k: edges.get(k, ("", True))):
        got = chat_share_readers._share_tree_placement(state, f"dashboard:{WORKER}")
        assert got == slot_directory._share_tree_placement(state, f"dashboard:{WORKER}")
    assert got[0] == f"dashboard:{LEAD}"


def test_a_channel_linked_root_asked_for_itself_answers_with_the_key_it_was_asked() -> None:
    # Its own root is answered as asked; only a DIFFERENT root is mapped back to the
    # session key its turns run on (here the channel's), never the asked one.
    state = SimpleNamespace(_slots={LEAD: _slot(LEAD, linked="slack:1700000000.000100")})
    asked = f"dashboard:{LEAD}"
    assert chat_share_readers._share_tree_placement(state, asked)[0] == asked
    assert slot_directory._share_tree_placement(state, asked)[0] == asked
