"""How often a turn leaves the event loop, and waits, before its prompt goes out.

Each hand-over to a worker thread costs a busy gateway far more than the read it is for:
the loop waits behind every other thread to get the answer back.
"""

from __future__ import annotations

import pytest
from turn_facts_helpers import another_turn, open_chat, say_behind

from kiro_crew import turn_facts_fabric
from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.session_pid_sig import verify_session_pid
from kiro_crew.session_token_sig import verify_session_token

pytestmark = [
    pytest.mark.usefixtures("ample_host_free_memory"),
    pytest.mark.timeout(150),
]

#: The person's row and the mark that its turn runs are on disk before anything is read.
SAVED = "dashboard.chat_persistence:save_slot_off_loop"
FACTS = "turn_facts_fabric:_take"
#: The text, and what of the machine's memory the engines may take.
TEXT = ("dashboard.chat_runner:_turn_build_prompt", "acp.batch_guard:refresh_feeding")
HAND_OVERS = {
    "persistent": [SAVED, FACTS, *TEXT],
    # Its record is in memory alone, so each turn writes it: with its facts, after the write.
    "incognito": [SAVED, FACTS, FACTS, *TEXT],
    "temporary": [SAVED, FACTS, FACTS, *TEXT],
    # It waits for its harness notice before its write, and for a memory of its own.
    "bot": [
        SAVED,
        FACTS,
        "dashboard.member_harness_notice:surface_harness_notice",
        FACTS,
        "context:prepare_store_vectors",
        "context:ensure_store",
        *TEXT,
    ],
}


@pytest.fixture(autouse=True)
def a_gateway_that_made_trips_before():
    """The first trip of a process has its threads made, in one hand-over more."""
    turn_facts_fabric._threads()


@pytest.mark.asyncio
async def test_a_first_message_asks_together_what_it_asks_between_two_waits(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """Before its record, with the write of it, and for the session it started."""
    project = tmp_path / "work"
    project.mkdir()
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        first = await chat.say("please read the plan")
        assert first.trips.count(FACTS) == 3
        one_by_one = {
            "dashboard.chat_runner:_turn_admit",
            "dashboard.chat_runner:_inherited_default_model",
            "agent_sdk.spec_hooks:hook_projection_stale",
        }
        assert one_by_one.isdisjoint(first.trips)


@pytest.mark.parametrize("kind", HAND_OVERS)
@pytest.mark.asyncio
async def test_an_open_chat_waits_for_these_hand_overs_only(
    tmp_path, monkeypatch, runtime_fabric_on, kind
):
    project = tmp_path / "work"
    project.mkdir()
    bot = "reviewer" if kind == "bot" else ""
    async with open_chat(tmp_path, monkeypatch, project=project, bot=bot) as chat:
        if not bot:
            chat.slot.memory_mode = kind
        await chat.say("please read the plan")
        for text in ("and say what is open", "who has the last word on it"):
            turn = await chat.say(text)
            assert text in turn.prompt
            assert turn.trips == HAND_OVERS[kind]
            # The session's tools find it, by its process and by its token.
            key = effective_session_key(chat.slot)
            assert verify_session_pid(turn.pid) == key
            assert verify_session_token(chat.provider.client.session_identity_token) == key


@pytest.mark.asyncio
async def test_a_message_after_a_quiet_minute_waits_for_one_reading_more(
    tmp_path, monkeypatch, runtime_fabric_on
):
    """The claim wants to know what the host has free, and the turn learns it before its trip."""
    async with open_chat(tmp_path, monkeypatch) as chat:
        await chat.say("please read the plan")
        monkeypatch.setattr(AGENT_BUDGET, "_limit_at", float("-inf"))
        turn = await chat.say("and say what is open")
        assert turn.trips == [SAVED, "agent_budget:_read_and_apply", FACTS, *TEXT]


@pytest.mark.asyncio
async def test_a_message_that_waited_for_its_session_makes_one_trip_more(
    tmp_path, monkeypatch, runtime_fabric_on
):
    async with open_chat(tmp_path, monkeypatch) as chat:
        await chat.say("please read the plan")
        turn = await say_behind(another_turn, chat, "and say what is open", lambda: None)
        assert turn.trips == [SAVED, FACTS, FACTS, *TEXT]
