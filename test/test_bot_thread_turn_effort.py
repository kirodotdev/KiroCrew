"""A Bot's thread runs a turn no person sent at ``agent.role_efforts.background``.

A Bot's thread is one session, resolved to one effort when it is allocated, while
its turns are of two kinds: a person's message, and the worker reports, work-ledger
wakes and heartbeats that start turns with no person behind them
(``_directive_user_origin=False``). The second kind runs at the background role
effort when it is set, the first at the session's own level, and with the role
effort unset nothing is pushed.

The provider is a pi session on its own captured ``thought_level`` select (the
config-option channel KAS takes effort on too), so the writes asserted here are
the ones that harness answers.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import acp_pi_backend_helpers
import pytest
from test_effort_not_offered_by_model import OPUS, _opus_option, _pi_provider

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.members import DM_SLOT_MODE

_no_ambient_pi_env = acp_pi_backend_helpers._no_ambient_pi_env

BOT_LEVEL = "max"
BACKGROUND_LEVEL = "low"


def _bot_provider(tmp_path):
    """A session allocated at the Bot's level, as the factory keys it."""
    provider = _pi_provider(tmp_path, OPUS, _opus_option())
    provider._effort_per_model = {OPUS: BOT_LEVEL}
    return provider


def _member_slot() -> _ChatSlot:
    slot = _ChatSlot("member-designer")
    slot.mode = DM_SLOT_MODE
    return slot


def _turn(slot, client, *, person: bool, **over):
    fields = dict(
        slot=slot,
        client=client,
        session_key="dashboard:member-designer",
        is_slash=False,
        _agent_started=False,
        _kas_observe=False,
        _prompt_depth=0,
        _directive_user_origin=person,
    )
    fields.update(over)
    return SimpleNamespace(**fields)


@pytest.fixture
def role_efforts(monkeypatch):
    """Set ``agent.role_efforts`` on the config the turn reads."""
    cfg = KiroCrewConfig()

    def _set(value: dict[str, str]) -> None:
        cfg.agent.role_efforts = dict(value)

    monkeypatch.setattr(KiroCrewConfig, "load", lambda *a, **k: cfg)
    return _set


def _writes(provider) -> list[str]:
    return [call.args[1] for call in provider._client.set_config_option.await_args_list]


# The background turn kinds a Bot's thread receives. Each reaches `_run_chat` with
# `_directive_user_origin=False` (crew_api_bot_wake, session_deliver, the nudge fire).
BACKGROUND_KINDS = ["heartbeat", "worker report", "work-ledger wake"]


class TestABotThreadRunsEachTurnKindAtItsLevel:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", BACKGROUND_KINDS)
    async def test_a_background_turn_runs_at_the_role_effort_and_a_person_at_the_bots(
        self, tmp_path, role_efforts, kind
    ) -> None:
        role_efforts({"background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        slot = _member_slot()

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        assert _writes(provider) == [BACKGROUND_LEVEL], kind

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))
        assert _writes(provider) == [BACKGROUND_LEVEL, BOT_LEVEL]
        # Live only: the Bot's level is still what the slot and a respawn read.
        assert provider._effort_per_model == {OPUS: BOT_LEVEL}

    @pytest.mark.asyncio
    async def test_a_person_turn_with_no_background_turn_before_it_writes_nothing(
        self, tmp_path, role_efforts
    ) -> None:
        role_efforts({"background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)

        await chat_runner.apply_turn_kind_effort(_turn(_member_slot(), provider, person=True))

        provider._client.set_config_option.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_with_role_efforts_unset_no_turn_writes_anything(
        self, tmp_path, role_efforts
    ) -> None:
        role_efforts({})
        provider = _bot_provider(tmp_path)
        slot = _member_slot()

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))

        provider._client.set_config_option.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_respawned_process_is_not_written_back(self, tmp_path, role_efforts) -> None:
        """A new process started on the session's own level; there is nothing to put back."""
        role_efforts({"background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        slot = _member_slot()
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        provider._turn_effort_client = object()
        provider._client.set_config_option.reset_mock()

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))

        provider._client.set_config_option.assert_not_awaited()


class TestOnlyABotThreadsPromptTurnsAreTouched:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "over",
        [
            {"is_slash": True},
            {"_agent_started": True},
            {"_kas_observe": True},
            {"_prompt_depth": 1},
        ],
        ids=["slash", "agent-started", "kas-observe", "nested"],
    )
    async def test_a_turn_that_sends_no_prompt_of_its_own(self, tmp_path, role_efforts, over):
        role_efforts({"background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)

        await chat_runner.apply_turn_kind_effort(
            _turn(_member_slot(), provider, person=False, **over)
        )

        provider._client.set_config_option.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_ordinary_chat(self, tmp_path, role_efforts) -> None:
        role_efforts({"background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)

        await chat_runner.apply_turn_kind_effort(_turn(_ChatSlot("s1"), provider, person=False))

        provider._client.set_config_option.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_push_does_not_fail_the_turn(self, tmp_path, role_efforts) -> None:
        role_efforts({"background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        provider._client.set_config_option = AsyncMock(side_effect=RuntimeError("refused"))

        await chat_runner.apply_turn_kind_effort(_turn(_member_slot(), provider, person=False))

        assert provider._turn_effort_client is None
