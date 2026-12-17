"""``restyle_as_owner``'s link check when the session map moved for another chat.

Any chat's change moves the session map's one counter. When it moved since the
rewrite's probe, the check reads this chat's own link again, and only when that read
waits on no worker thread's write; when it cannot, or a link is there, the rewrite is
refused. Every text here is synthetic.
"""

from __future__ import annotations

import contextlib
import itertools
from typing import Any

import pytest
from test_member_restyle import (  # noqa: F401 - the fixtures apply here too
    _quiet_sel,
    _restyle,
    _save,
    _seed,
    _state,
    _thread,
    personal,
    rewrites,
)

pytestmark = pytest.mark.usefixtures("ample_host_free_memory", "personal")


@pytest.mark.parametrize(
    ("free", "answer"),
    [(True, (200, None, 1)), (False, (409, "writing_style_linked", 0))],
    ids=["read-again", "lock-held-elsewhere"],
)
def test_a_map_change_for_another_chat_refuses_only_when_the_link_cannot_be_read(
    rewrites, free: bool, answer: tuple[Any, ...]  # noqa: F811
):
    _seed("ada")
    _save()
    state = _state()
    _thread(state)
    sessions, moves = state.sessions, itertools.count()  # type: ignore[attr-defined]
    # Another chat moves the counter at every read; this chat never gains a link.
    sessions.session_map_generation = lambda: (id(sessions), next(moves))
    sessions.map_lock_if_free = lambda: contextlib.nullcontext(free)
    status, body = _restyle(state)
    assert (status, body.get("code"), len(rewrites)) == answer
