"""A Bot's thread runs a turn no person sent at ``agent.role_efforts.bot_background``.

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
from turn_harness import ScriptedProvider, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.members import DM_SLOT_MODE

_no_ambient_pi_env = acp_pi_backend_helpers._no_ambient_pi_env

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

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
        role_efforts({"bot_background": BACKGROUND_LEVEL})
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
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)

        await chat_runner.apply_turn_kind_effort(_turn(_member_slot(), provider, person=True))

        provider._client.set_config_option.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_background_worker_role_alone_changes_nothing_in_a_bot_chat(
        self, tmp_path, role_efforts
    ) -> None:
        """``agent.role_efforts.background`` is the worker agents' level, not a Bot chat's."""
        role_efforts({"background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        slot = _member_slot()

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))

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
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        slot = _member_slot()
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        provider._turn_effort_client = object()
        provider._client.set_config_option.reset_mock()

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))

        provider._client.set_config_option.assert_not_awaited()


class TestTheLevelPutBack:
    @pytest.mark.asyncio
    async def test_a_saved_prompt_a_person_runs_puts_the_bots_level_back(
        self, tmp_path, role_efforts
    ) -> None:
        """``/prompts get`` sends its prompt from a nested turn carrying the person's origin."""
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        slot = _member_slot()
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))

        await chat_runner.apply_turn_kind_effort(
            _turn(slot, provider, person=True, _prompt_depth=1)
        )

        assert _writes(provider) == [BACKGROUND_LEVEL, BOT_LEVEL]

    @pytest.mark.asyncio
    async def test_a_session_on_the_models_own_level_gets_that_level_back(
        self, tmp_path, role_efforts
    ) -> None:
        """No level resolved or inherited: the one the option named before the push."""
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _pi_provider(tmp_path, OPUS, _opus_option())
        running = _opus_option()["currentValue"]
        slot = _member_slot()

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))

        assert running and running != BACKGROUND_LEVEL
        assert _writes(provider) == [BACKGROUND_LEVEL, BACKGROUND_LEVEL, running]

    @pytest.mark.asyncio
    async def test_no_push_when_no_level_could_be_put_back(self, tmp_path, role_efforts) -> None:
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        option = {**_opus_option(), "currentValue": None}
        provider = _pi_provider(tmp_path, OPUS, option)

        await chat_runner.apply_turn_kind_effort(_turn(_member_slot(), provider, person=False))

        provider._client.set_config_option.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_real_turn_sets_the_level_after_the_fallback_restore_and_routing_before_the_prompt(
    monkeypatch,
) -> None:
    """The fallback restore and routing can re-apply a stored level; the push comes after
    both and before the session's ``begin_turn``."""
    order: list[str] = []

    async def _restore(slot, client) -> None:
        order.append("fallback_restore")

    async def _route(*args, **kwargs) -> None:
        order.append("route")

    async def _turn_kind_effort(turn) -> None:
        order.append("turn_kind_effort")

    def _setup(ctx) -> None:
        ctx.slot._active_fallback_model = "fallback-model"
        ctx.slot._fallback_candidate_idx = 0
        answer = ctx.state.sessions.begin_turn.side_effect

        def _begin_turn(*args, **kwargs):
            order.append("begin_turn")
            return answer(*args, **kwargs)

        ctx.state.sessions.begin_turn.side_effect = _begin_turn

    monkeypatch.setattr(chat_runner, "_probe_fallback_restore_for_slot", _restore)
    # A person's turn in a slot on "Auto (decision model)" is routed.
    monkeypatch.setattr(chat_runner, "_jev_route_armed", lambda slot: True)
    monkeypatch.setattr(chat_runner, "_route_model_for_turn", _route)
    monkeypatch.setattr(chat_runner, "apply_turn_kind_effort", _turn_kind_effort)

    class _Provider(ScriptedProvider):
        def stream(self, message: str, *, allow_image: bool = True):
            order.append("stream")
            return super().stream(message, allow_image=allow_image)

    await run_turn(TurnScript(events=[_DONE], provider=_Provider, setup=_setup))

    assert order == ["fallback_restore", "route", "turn_kind_effort", "begin_turn", "stream"]


class TestOnlyABotThreadsPromptTurnsAreTouched:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "over",
        [{"is_slash": True}, {"_agent_started": True}, {"_kas_observe": True}],
        ids=["slash", "agent-started", "kas-observe"],
    )
    async def test_a_turn_that_sends_no_prompt_of_its_own(self, tmp_path, role_efforts, over):
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)

        await chat_runner.apply_turn_kind_effort(
            _turn(_member_slot(), provider, person=False, **over)
        )

        provider._client.set_config_option.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_ordinary_chat(self, tmp_path, role_efforts) -> None:
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)

        await chat_runner.apply_turn_kind_effort(_turn(_ChatSlot("s1"), provider, person=False))

        provider._client.set_config_option.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_push_does_not_fail_the_turn(self, tmp_path, role_efforts) -> None:
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        provider._client.set_config_option = AsyncMock(side_effect=RuntimeError("refused"))

        await chat_runner.apply_turn_kind_effort(_turn(_member_slot(), provider, person=False))

        # Armed before the write: a refused or cancelled write may still have landed.
        assert provider._turn_effort_client is provider._client


def _reading_back(provider, options: list[dict]):
    """*provider* on *options*, each model and option write landing where it reads."""
    client = provider._client
    client.acp_config_options = options

    async def _set_option(config_id: str, value: str) -> None:
        client.acp_config_options = [
            {**opt, "currentValue": value} if opt.get("id") == config_id else opt
            for opt in client.acp_config_options
        ]

    async def _set_model(model: str) -> None:
        client._model = model

    client.set_config_option = AsyncMock(side_effect=_set_option)
    client.set_model = AsyncMock(side_effect=_set_model)
    return provider


def _kas_bot(workspace_default: str = ""):
    """A KAS Bot session on the Bot's level, its model's own level ``medium``."""
    from test_acp_kas_effort import MODEL, _kas_provider, _resumed_options

    defaults = {MODEL: workspace_default} if workspace_default else None
    provider = _kas_provider(override=BOT_LEVEL, defaults=defaults)
    return _reading_back(provider, _resumed_options(BOT_LEVEL))


def _claude_bot():
    """A claude Bot session on the Bot's level, on the captured effort select."""
    from test_claude_effort_live_clear import _captured_levels, _provider

    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

    provider = _provider(ACP_BACKEND_CLAUDE, _captured_levels())
    provider._effort_per_model = {provider._client._model: BOT_LEVEL}
    values = [{"value": value, "name": value} for value in _captured_levels()]
    option = {"id": "effort", "type": "select", "currentValue": BOT_LEVEL, "options": values}
    return _reading_back(provider, [option])


def _running(provider) -> str:
    """The level the session's effort option reads."""
    from kiro_crew.acp.types import effort_config_option_id

    option_id = effort_config_option_id(provider._client.backend)
    return next(
        opt["currentValue"] for opt in provider._client.acp_config_options if opt["id"] == option_id
    )


#: Each live write of the session's own level: the session, the write, and the level
#: the session runs once it lands. claude takes a Default live as its select's own
#: ``default``, KAS as the model's own level or a workspace default; pi takes none, so a
#: Default there resets the session.
LIVE_WRITES = {
    "default, claude's own value": (
        _claude_bot,
        lambda provider: provider.clear_effort(every_model=True),
        "default",
    ),
    "default, the model's own level": (
        _kas_bot,
        lambda provider: provider.clear_effort(every_model=True),
        "medium",
    ),
    "default, a workspace default": (
        lambda: _kas_bot(workspace_default="high"),
        lambda provider: provider.clear_effort(every_model=True),
        "high",
    ),
    "a level": (_kas_bot, lambda provider: provider.change_effort("high"), "high"),
    "a model switch": (
        _kas_bot,
        lambda provider: provider.set_model("claude-sonnet-5.5"),
        BOT_LEVEL,
    ),
}


class TestALiveWriteOfTheSessionsOwnLevelEndsTheTurnPush:
    """Picking Default or a level, or a model switch that carries the level, writes the
    session's own level live over a background turn's push. The next person's turn
    then writes nothing, and one after a later background turn still runs at that level.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("case", sorted(LIVE_WRITES))
    async def test_the_person_turns_after_it_run_at_the_level_written(
        self, role_efforts, case
    ) -> None:
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        session, write, own = LIVE_WRITES[case]
        provider = session()
        slot = _member_slot()
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        assert _running(provider) == BACKGROUND_LEVEL
        await write(provider)
        assert _running(provider) == own
        written = _writes(provider)

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))
        assert _writes(provider) == written

        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
        await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True))
        assert _running(provider) == own


class TestTurnEffortRestoration:
    @pytest.mark.asyncio
    async def test_a_kas_model_default_is_restored_after_background_turns(
        self, tmp_path, role_efforts, monkeypatch
    ) -> None:
        from kiro_crew.acp.types import ACP_BACKEND_KAS
        from kiro_crew.dashboard.chat_turn.turn_kind_effort import apply_turn_kind_effort
        from kiro_crew.providers.acp import AcpProvider

        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = AcpProvider(
            acp_backend=ACP_BACKEND_KAS, work_dir=tmp_path, model="claude-opus-5.5"
        )
        option = {
            "type": "select",
            "id": "effortLevel",
            "currentValue": "medium",
            "options": [
                {"value": value, "name": value}
                for value in ("low", "medium", "high", "xhigh", "max")
            ],
        }
        provider._client._acp_config_options = [option]

        async def _write(option_id, value) -> None:
            assert option_id == "effortLevel"
            option["currentValue"] = value

        monkeypatch.setattr(provider._client, "set_config_option", AsyncMock(side_effect=_write))
        slot = _member_slot()
        assert provider._resolve_effort() is None
        assert provider._inherited_effort == ""

        await apply_turn_kind_effort(_turn(slot, provider, person=False))
        await apply_turn_kind_effort(_turn(slot, provider, person=False))
        await apply_turn_kind_effort(_turn(slot, provider, person=True))

        assert _writes(provider) == [BACKGROUND_LEVEL, BACKGROUND_LEVEL, "medium"]
        assert option["currentValue"] == "medium"
        assert provider._effort_per_model == {}
        assert provider._turn_effort_client is None

    @pytest.mark.asyncio
    async def test_a_cancelled_background_write_keeps_the_restore_armed(
        self, tmp_path, role_efforts
    ) -> None:
        import asyncio

        from kiro_crew.dashboard.chat_turn.turn_kind_effort import apply_turn_kind_effort

        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        client = provider._client
        option = client._acp_config_options[0]
        running = option["currentValue"]

        async def _write(option_id, value) -> None:
            assert option_id == option["id"]
            option["currentValue"] = value
            if value == BACKGROUND_LEVEL:
                raise asyncio.CancelledError

        client.set_config_option = AsyncMock(side_effect=_write)
        slot = _member_slot()

        with pytest.raises(asyncio.CancelledError):
            await apply_turn_kind_effort(_turn(slot, provider, person=False))

        assert provider._turn_effort_client is client
        assert provider._turn_effort_restore == running
        await apply_turn_kind_effort(_turn(slot, provider, person=True))

        assert _writes(provider) == [BACKGROUND_LEVEL, BOT_LEVEL]
        assert option["currentValue"] == BOT_LEVEL
        assert provider._turn_effort_client is None


class TestTurnEffortAfterAModelSwitch:
    @pytest.mark.asyncio
    async def test_a_person_turn_restores_the_new_models_ceiling(
        self, tmp_path, role_efforts
    ) -> None:
        from test_effort_not_offered_by_model import SONNET, _sonnet_option

        from kiro_crew.dashboard.chat_turn.turn_kind_effort import apply_turn_kind_effort

        role_efforts({"bot_background": BACKGROUND_LEVEL})
        provider = _bot_provider(tmp_path)
        client = provider._client
        client._acp_config_options[0]["currentValue"] = BOT_LEVEL

        async def _write(option_id, value) -> None:
            option = client._acp_config_options[0]
            assert option_id == option["id"]
            assert value in [entry["value"] for entry in option["options"]]
            option["currentValue"] = value

        client.set_config_option = AsyncMock(side_effect=_write)
        slot = _member_slot()
        await apply_turn_kind_effort(_turn(slot, provider, person=False))
        assert _running(provider) == BACKGROUND_LEVEL
        assert provider._turn_effort_restore == BOT_LEVEL

        client._model = SONNET
        client._acp_config_options = [_sonnet_option()]
        assert await provider.reapply_live_effort(BOT_LEVEL) is True
        assert provider._resolve_effort() is None
        assert provider._inherited_effort == ""
        await apply_turn_kind_effort(_turn(slot, provider, person=False))
        assert _running(provider) == BACKGROUND_LEVEL

        await apply_turn_kind_effort(_turn(slot, provider, person=True))

        assert _writes(provider) == [BACKGROUND_LEVEL, BACKGROUND_LEVEL, "high"]
        assert _running(provider) == "high"
        assert provider._turn_effort_client is None
        assert provider._turn_effort_restore == ""
        assert provider._effort_per_model == {OPUS: BOT_LEVEL}
        await apply_turn_kind_effort(_turn(slot, provider, person=True))
        assert _writes(provider) == [BACKGROUND_LEVEL, BACKGROUND_LEVEL, "high"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("own", ["low", "minimal"])
    async def test_a_restore_with_no_lower_offered_level_warns_and_stays_armed(
        self, tmp_path, caplog, own
    ) -> None:
        from test_effort_not_offered_by_model import SONNET, _sonnet_option

        provider = _pi_provider(tmp_path, OPUS, {**_opus_option(), "currentValue": own})
        assert await provider.apply_turn_effort(BACKGROUND_LEVEL) is True
        client = provider._client
        client._model = SONNET
        client._acp_config_options = [
            {
                **_sonnet_option(),
                "options": [{"value": value, "name": value} for value in ("medium", "high")],
            }
        ]

        with caplog.at_level("WARNING", logger="kiro_crew.providers.acp"):
            assert await provider.apply_turn_effort("") is False

        assert _writes(provider) == [BACKGROUND_LEVEL]
        assert provider._turn_effort_client is client
        assert provider._turn_effort_restore == own
        assert any(
            record.levelname == "WARNING" and "restore" in record.getMessage()
            for record in caplog.records
        )

    @pytest.mark.asyncio
    async def test_a_failed_restore_write_warns_and_can_be_retried(self, tmp_path, caplog) -> None:
        from kiro_crew.acp.client import AcpError

        provider = _bot_provider(tmp_path)
        assert await provider.apply_turn_effort(BACKGROUND_LEVEL) is True
        client = provider._client
        client.set_config_option.side_effect = AcpError("Unknown config option")

        with caplog.at_level("WARNING", logger="kiro_crew.providers.acp"):
            assert await provider.apply_turn_effort("") is False

        assert provider._turn_effort_client is client
        assert any(
            record.levelname == "WARNING" and "restore" in record.getMessage()
            for record in caplog.records
        )
        client.set_config_option.side_effect = None
        assert await provider.apply_turn_effort("") is True
        assert provider._turn_effort_client is None
        assert provider._turn_effort_restore == ""


class TestTurnEffortUsage:
    @pytest.mark.asyncio
    async def test_only_a_successful_background_push_overrides_the_allocation(
        self, role_efforts
    ) -> None:
        role_efforts({"bot_background": BACKGROUND_LEVEL})
        slot = _member_slot()
        slot.reasoning_effort = BOT_LEVEL
        provider = SimpleNamespace(apply_turn_effort=AsyncMock())
        levels: list[str] = []

        for person, accepted in ((False, True), (True, True), (False, False)):
            provider.apply_turn_effort.return_value = accepted
            turn = _turn(
                slot,
                provider,
                person=person,
                _allocation_kwargs={"reasoning_effort_override": BOT_LEVEL},
            )
            await getattr(chat_runner, "apply_turn_kind_effort")(turn)
            levels.append(getattr(chat_runner, "_turn_effort")(turn))
            assert turn._allocation_kwargs == {"reasoning_effort_override": BOT_LEVEL}

        assert [call.args for call in provider.apply_turn_effort.await_args_list] == [
            (BACKGROUND_LEVEL,),
            ("",),
            (BACKGROUND_LEVEL,),
        ]
        assert slot.reasoning_effort == BOT_LEVEL
        assert levels == [BACKGROUND_LEVEL, BOT_LEVEL, BOT_LEVEL]

    @pytest.mark.asyncio
    async def test_real_turn_usage_records_the_push_without_changing_the_next_persons_effort(
        self, tmp_path, monkeypatch, role_efforts
    ) -> None:
        import json

        import turn_harness
        from turn_harness import SlotSpec

        from kiro_crew.acp.types import EVENT_TEXT_CHUNK, TurnUsage
        from kiro_crew.config.loader import KiroCrewAgentConfig
        from kiro_crew.dashboard.handlers import usage

        role_efforts({"bot_background": BACKGROUND_LEVEL})
        KiroCrewConfig.load().agents["designer"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp_path)
        monkeypatch.setitem(turn_harness._SESSION_ANSWERS, "note_reinjection_landed", None)
        slot_for = turn_harness._slot_for

        def _member_slot_for(state, spec):
            state.get_or_create_slot(spec.key, mode=DM_SLOT_MODE, agent="designer")
            return slot_for(state, spec)

        monkeypatch.setattr(turn_harness, "_slot_for", _member_slot_for)

        class _Provider(ScriptedProvider):
            async def apply_turn_effort(self, level: str) -> bool:
                self.record("apply_turn_effort", level)
                return True

        def _setup(ctx) -> None:
            ctx.slot.reasoning_effort = BOT_LEVEL

        events = [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"),
            AcpEvent(
                kind=EVENT_COMPLETE,
                stop_reason=STOP_REASON_END_TURN,
                usage=TurnUsage(credits=1.0),
            ),
        ]
        record = await run_turn(
            TurnScript(
                events=events,
                provider=_Provider,
                setup=_setup,
                user_row=False,
                run_kwargs={"_directive_user_origin": False},
                then=TurnScript(events=events, provider=_Provider),
            ),
            slot=SlotSpec(key="member-designer"),
        )

        assert record.stop_reason == STOP_REASON_END_TURN
        assert record.allocations[0].kwargs["reasoning_effort_override"] == BOT_LEVEL
        assert [call.args for call in record.calls("apply_turn_effort")] == [(BACKGROUND_LEVEL,)]
        assert record.then is not None
        assert record.then.stop_reason == STOP_REASON_END_TURN
        assert record.then.allocations[0].kwargs["reasoning_effort_override"] == BOT_LEVEL
        assert [call.args for call in record.then.calls("apply_turn_effort")] == [("",)]
        rows = [
            json.loads(line)
            for path in sorted(tmp_path.glob("*.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert [row.get("reasoning_effort") for row in rows] == [BACKGROUND_LEVEL, BOT_LEVEL]


def test_an_unoffered_level_is_reported_against_the_advertised_levels_only(tmp_path) -> None:
    """opencode's ``default`` is an option value, not a level, so the resolved level answers.

    ``apply_turn_effort`` reads the option's raw values for the level it puts back;
    the report of a stored level the session does not offer reads the advertised
    levels, which leave ``default`` out.
    """
    from test_acp_opencode_effort import THINK, _frames, _options, _provider

    options = _options(_frames()[1])
    for option in options:
        if option["id"] == "effort":
            option["currentValue"] = "default"
    provider = _provider(tmp_path, options)
    provider._effort_per_model = {THINK: "max"}
    assert provider._advertised_effort_levels() == ["low", "medium", "high"]

    assert provider.effort_left_unapplied("max") == ("max", "")
    provider._effort_defaults = {THINK: "high"}
    assert provider.effort_left_unapplied("max") == ("max", "high")


def test_bot_background_is_an_effort_only_role() -> None:
    """The key is kept in ``agent.role_efforts`` and has no ``agent.role_models`` row."""
    from kiro_crew.config.sections_agent_fields import (
        BOT_BACKGROUND_ROLE,
        ROLE_MODEL_KEYS,
        coerce_role_efforts,
        coerce_role_models,
    )

    assert BOT_BACKGROUND_ROLE == "bot_background"
    assert BOT_BACKGROUND_ROLE not in ROLE_MODEL_KEYS
    assert coerce_role_efforts({"bot_background": "low", "background": "high"}) == {
        "background": "high",
        "bot_background": "low",
    }
    assert coerce_role_efforts({"bot_background": "nope"}) == {}
    assert "bot_background" not in coerce_role_models({"bot_background": "some-model"})


class TestASessionThatCannotTakeATurnsLevel:
    """``apply_turn_effort`` refuses before it writes or arms anything."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("level", [BACKGROUND_LEVEL, ""], ids=["push", "restore"])
    async def test_kiro_cli_takes_no_level_on_a_config_option(self, tmp_path, level) -> None:
        """kiro-cli takes effort over ``/effort``, so no turn's level is written there."""
        from kiro_crew.acp_backends import ACP_BACKEND_KIRO
        from kiro_crew.providers.acp import AcpProvider

        model = "claude-opus-5.5"
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO, work_dir=tmp_path, model=model)
        client = provider._client
        client._acp_config_options = [{**_opus_option(), "id": "effort"}]
        client.set_config_option = AsyncMock()
        client.send_command = AsyncMock()
        provider._effort_per_model = {model: BOT_LEVEL}
        # Stated so the test cannot pass for the wrong reason: only the channel refuses.
        assert provider.supports_effort() and client.supports_config_option("effort")

        assert await provider.apply_turn_effort(level) is False

        client.set_config_option.assert_not_awaited()
        client.send_command.assert_not_awaited()
        assert provider._turn_effort_client is None
        assert provider._effort_per_model == {model: BOT_LEVEL}

    @pytest.mark.asyncio
    async def test_a_level_the_model_does_not_offer_is_not_pushed(self, tmp_path) -> None:
        from test_effort_not_offered_by_model import SONNET, _sonnet_option

        provider = _pi_provider(tmp_path, SONNET, _sonnet_option())
        assert not provider.accepts_effort_level("max")

        assert await provider.apply_turn_effort("max") is False

        provider._client.set_config_option.assert_not_awaited()
        assert provider._turn_effort_client is None


@pytest.mark.asyncio
async def test_a_slash_command_a_person_sends_after_a_background_turn_runs_at_the_bots_level(
    tmp_path, role_efforts
) -> None:
    """Off the Kiro CLI a command goes out as a prompt, at the level the session holds."""
    role_efforts({"bot_background": BACKGROUND_LEVEL})
    provider = _bot_provider(tmp_path)
    slot = _member_slot()
    await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=False))
    assert _writes(provider) == [BACKGROUND_LEVEL]

    await chat_runner.apply_turn_kind_effort(_turn(slot, provider, person=True, is_slash=True))

    assert _writes(provider) == [BACKGROUND_LEVEL, BOT_LEVEL]
    assert provider._turn_effort_client is None
