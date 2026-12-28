"""An interrupted chat that a resume run holds behind its bound says so in its row.

After an update restart, only ``RESUME_ALL_MAX_RUNNING`` chats resume at once; the
others sat on "interrupted, resume to continue" until their turn. The row now carries
``resume_waiting`` for a chat the restart's run (``_boot_resume_held``) or a Resume all
run (``waiting_names``) holds, and for no other chat.
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state


def _interrupted(state, key: str):
    slot = state.get_or_create_slot(key)
    slot.messages.append({"role": "user", "content": "go"})
    return slot


class TestResumeWaitingFlag:
    @pytest.mark.asyncio
    async def test_a_held_interrupted_chat_is_marked_and_others_are_not(self, tmp_path):
        state = _make_state(tmp_path)
        held = _interrupted(state, "held-boot")
        queued = _interrupted(state, "held-run")
        free = _interrupted(state, "free")
        assert state.serialize_slot(held)["interrupted"] is True
        assert "resume_waiting" not in state.serialize_slot(held)

        state._boot_resume_held = ["held-boot"]
        state._resume_all_waiting = {"held-run"}
        assert state.serialize_slot(held)["resume_waiting"] is True
        assert state.serialize_slot(queued)["resume_waiting"] is True
        assert "resume_waiting" not in state.serialize_slot(free)

        state._boot_resume_held = []
        state._resume_all_waiting = set()
        assert "resume_waiting" not in state.serialize_slot(held)
