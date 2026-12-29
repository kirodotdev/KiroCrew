"""An interrupted chat that a resume run holds behind its bound says so in its row.

After an update restart, only ``RESUME_ALL_MAX_RUNNING`` chats resume at once; the
others sat on "interrupted, resume to continue" until their turn. The row now carries
``resume_waiting`` for a chat the restart's run (``_boot_resume_held``) or a Resume all
run (``waiting_names``) holds, and for no other chat.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_resume_all_helpers import dispatched_fixture  # noqa: F401
from chat_resume_all_helpers import _drain
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_resume_all, restart_resume
from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal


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

    def test_a_held_chat_that_is_not_interrupted_is_not_marked(self, tmp_path):
        state = _make_state(tmp_path)
        done = state.get_or_create_slot("done")
        done.messages.append({"role": "user", "content": "go"})
        done.messages.append({"role": "assistant", "content": "done"})
        state._boot_resume_held = ["done"]
        state._resume_all_waiting = {"done"}
        assert "resume_waiting" not in state.serialize_slot(done)

    def test_a_refused_held_chat_pushes_a_frame_without_the_mark(
        self, tmp_path, dispatched, monkeypatch
    ):
        """No turn starts, so no turn pushes: the run pushes the row's change itself."""
        state = _make_state(tmp_path)
        refused = _interrupted(state, "refused")
        seen: list[bool] = []
        monkeypatch.setattr(
            state,
            "push_slots_update",
            lambda **_kw: seen.append("resume_waiting" in state.serialize_slot(refused)),
        )

        async def refuse(*_a, **_kw):
            assert state.serialize_slot(refused)["resume_waiting"] is True
            raise SlotContinueRefusal("refused", "turn_not_failed")

        monkeypatch.setattr(chat_resume_all._ch, "continue_slot_turn", refuse)

        async def press():
            chat_resume_all.start_resume_all(state, {"app": ""})
            await _drain(state)

        asyncio.run(press())
        assert seen and seen[-1] is False
        assert "resume_waiting" not in state.serialize_slot(refused)

    @pytest.mark.asyncio
    async def test_a_failed_boot_resume_keeps_the_chat_recorded_but_not_waiting(
        self, tmp_path, monkeypatch
    ):
        state = _make_state(tmp_path)
        held = _interrupted(state, "held")
        pushes: list[bool] = []
        monkeypatch.setattr(
            state,
            "push_slots_update",
            lambda **_kw: pushes.append("resume_waiting" in state.serialize_slot(held)),
        )
        monkeypatch.setattr(restart_resume, "take_intent_ordered", lambda: ["held"])
        monkeypatch.setattr(restart_resume, "take_stop_cut_by_update_ordered", lambda: [])

        def boom(*_a, **_kw):
            assert state.serialize_slot(held)["resume_waiting"] is True
            raise RuntimeError("no run")

        monkeypatch.setattr(chat_resume_all, "start_resume_all", boom)
        await restart_resume.resume_after_restart(state)

        assert state._boot_resume_held == ["held"], "still recorded as cut"
        assert pushes == [False]
        assert "resume_waiting" not in state.serialize_slot(held)

    def test_a_started_run_marks_its_chats_before_its_task_runs(self, tmp_path, dispatched):
        """The restart's handoff pushes right after the 202, before the run's first step."""
        state = _make_state(tmp_path)
        held = _interrupted(state, "held")

        async def start_and_read():
            status, _body = chat_resume_all.start_resume_all(state, {"app": ""})
            marked = state.serialize_slot(held).get("resume_waiting")
            await _drain(state)
            return status, marked

        status, marked = asyncio.run(start_and_read())
        assert (status, marked) == (202, True)
        assert "resume_waiting" not in state.serialize_slot(held)
