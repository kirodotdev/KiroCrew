"""A channel message whose model the account cannot use is answered on another model.

A reopened KAS session is sent its saved model unjudged, so a retired one is refused at the
prompt. The refusals here are built through ``_raise_acp_error``, the path a real frame takes.
"""

from __future__ import annotations

import html
from typing import Any

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401

from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.llm_helpers_parts.model_fallback import ActiveModelLine
from kiro_crew.messaging import turn_ceiling
from kiro_crew.providers.base import LLMEvent

REFUSED = "model-gone"
NOTICE = f"⚠️ Your account cannot use model '{REFUSED}' — running on 'auto' instead."
ANSWER = "The answer is 42"


def _refusal(model: str = REFUSED) -> AcpError:
    text = f"The model '{model}' is not available. Please select a different model and try again."
    frame = {"code": -32000, "message": text, "data": {"errorType": "InvalidModelError"}}
    with pytest.raises(AcpError) as caught:
        _raise_acp_error(frame, [], backend="kas")
    return caught.value


class _Model:
    """The model half of a provider: prompts are refused until ``set_model`` moves it."""

    def __init__(self, *, before: tuple[LLMEvent, ...] = (), refuse_all: bool = False) -> None:
        self.served_model = REFUSED
        self.last_steer_monotonic = 0.0
        self.before = before
        self.refuse_all = refuse_all
        self.prompts: list[str] = []
        self.swaps: list[str] = []
        self.discards = 0
        self.kas_auto_judged_ids: list[str] = []

    async def set_model(self, model: str) -> None:
        self.swaps.append(model)
        self.served_model = model

    async def discard_unanswered_prompt(self) -> bool:
        self.discards += 1
        return True

    async def stream(self, message: str, *_a: Any, **_k: Any) -> Any:
        self.prompts.append(message)
        for event in self.before:
            yield event
        if self.refuse_all or self.served_model == REFUSED:
            raise _refusal(self.served_model)
        yield LLMEvent(kind="text_chunk", text=ANSWER)
        yield LLMEvent(kind="complete", stop_reason="end_turn")


async def _collect(
    model: _Model, notices: list[str], message: str = "hello", **kw: Any
) -> list[LLMEvent]:
    from kiro_crew.llm_helpers import retry_refused_model

    async def _notify(text: str) -> None:
        notices.append(text)

    kw.setdefault("notify", _notify)
    turn = retry_refused_model(model.stream, model, message, session_key="k", **kw)
    return [event async for event in turn]


@pytest.mark.asyncio
async def test_a_refused_message_is_sent_once_more_on_the_replacement() -> None:
    model, notices = _Model(), []
    events = await _collect(model, notices)
    assert [e.text for e in events if e.kind == "text_chunk"] == [ANSWER]
    assert model.prompts == ["hello", "hello"] and model.swaps == ["auto"]
    assert model.discards == 1, "the refused prompt must leave the backend's history"
    assert notices == [NOTICE]


@pytest.mark.asyncio
async def test_a_replacement_refused_as_well_raises_and_never_loops() -> None:
    model, notices = _Model(refuse_all=True), []
    with pytest.raises(AcpError) as caught:
        await _collect(model, notices)
    assert caught.value.rejected_model == REFUSED, "the error names the model the person set"
    assert len(model.prompts) == 2 and model.swaps == ["auto"] and notices == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["text_chunk", "thinking_chunk", "tool_call", "subagent_list"])
async def test_nothing_is_sent_again_after_the_turn_did_something(kind: str) -> None:
    model, notices = _Model(before=(LLMEvent(kind=kind, text="x"),)), []
    with pytest.raises(AcpError):
        await _collect(model, notices)
    assert len(model.prompts) == 1 and model.swaps == [] and notices == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["other error", "steered", "steered in swap", "did not move"])
async def test_the_first_error_stands_when_a_second_send_would_be_wrong(case: str) -> None:
    class _Case(_Model):
        async def set_model(self, model: str) -> None:
            self.swaps.append(model)
            if case == "steered in swap":
                self.served_model, self.last_steer_monotonic = model, 5.0

        async def stream(self, message: str, *_a: Any, **_k: Any) -> Any:
            self.prompts.append(message)
            self.last_steer_monotonic = 5.0 if case == "steered" else 0.0
            raise AcpError("the backend broke") if case == "other error" else _refusal()
            yield

    model, notices = _Case(), []
    with pytest.raises(AcpError):
        await _collect(model, notices)
    assert len(model.prompts) == 1 and notices == []
    assert model.discards == 0, "a message that is not sent again stays in the history"
    assert bool(model.swaps) is (case in ("steered in swap", "did not move"))


@pytest.mark.asyncio
async def test_a_message_taken_out_of_the_history_is_always_sent_again() -> None:
    class _SteeredInRewind(_Model):
        async def discard_unanswered_prompt(self) -> bool:
            self.last_steer_monotonic = 5.0
            return await super().discard_unanswered_prompt()

    model = _SteeredInRewind()
    await _collect(model, [])
    assert model.discards == 1 and model.prompts == ["hello", "hello"]


@pytest.mark.asyncio
async def test_a_message_the_backend_kept_is_not_sent_again() -> None:
    class _Kept(_Model):
        async def discard_unanswered_prompt(self) -> bool:
            raise AcpError("the backend keeps the failed prompt")

    model, notices = _Kept(), []
    with pytest.raises(AcpError) as caught:
        await _collect(model, notices)
    assert caught.value.rejected_model == REFUSED
    assert model.prompts == ["hello"] and notices == [], "the model must not read it twice"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "listed, moved_to",
    [
        ([REFUSED, "model-live"], ["model-live"]),
        ([REFUSED, "auto", "model-live"], ["auto"]),
        ([REFUSED], []),
    ],
)
async def test_the_replacement_is_one_the_account_lists(listed: list, moved_to: list) -> None:
    model = _Model()
    model.kas_auto_judged_ids = listed
    if moved_to:
        assert (await _collect(model, []))[0].text == ANSWER
    else:
        with pytest.raises(AcpError):
            await _collect(model, [])
    assert model.swaps == moved_to


@pytest.mark.asyncio
async def test_the_second_prompt_names_the_model_that_answers_it() -> None:
    from kiro_crew.context_assembly.sections import active_model_block

    model = _Model()
    model.kas_auto_judged_ids = [REFUSED, "model-live"]
    await _collect(model, [], active_model_block(REFUSED) + "hello")
    assert model.prompts == [active_model_block(m) + "hello" for m in (REFUSED, "model-live")]


def test_every_event_is_sorted_into_acted_or_state_only() -> None:
    """A new event kind has to be sorted here before a turn that carried it can be replayed."""
    from kiro_crew.acp import types
    from kiro_crew.llm_helpers_parts.turn_stream import _TURN_ACTED_KINDS

    state_only = {
        "agent_switched",
        "clear_status",
        "compaction_status",
        "harness_notice",
        "mcp_oauth_request",
        "mcp_server_init_failure",
        "mcp_server_initialized",
        "model_fallback",
        "steer_cleared",
        "steer_dropped",
        "steer_queued",
        "structured_status",
    }
    every = {v for k, v in vars(types).items() if k.startswith("EVENT_") and isinstance(v, str)}
    assert types.PROMPT_ANSWER_EVENTS <= _TURN_ACTED_KINDS
    assert every - _TURN_ACTED_KINDS == state_only


@pytest.mark.asyncio
async def test_a_stop_during_the_swap_ends_the_turn_cancelled() -> None:
    for early in (True, False):
        model = _Model()
        events = await _collect(model, [], stopped=lambda: early or bool(model.swaps))
        assert [(e.kind, e.stop_reason) for e in events] == [("complete", "cancelled")]
        assert len(model.prompts) == 1 and bool(model.swaps) is not early


@pytest.mark.asyncio
async def test_the_gate_is_asked_again_and_a_lost_notice_costs_nothing() -> None:
    async def _lost(_text: str) -> None:
        raise RuntimeError("the chat is unreachable")

    def _closing() -> None:
        raise RuntimeError("shutting down")

    model = _Model()
    assert (await _collect(model, [], notify=_lost))[0].text == ANSWER
    model = _Model()
    with pytest.raises(RuntimeError, match="shutting down"):
        await _collect(model, [], gate=_closing)
    assert len(model.prompts) == 1 and model.discards == 0


async def _slack(model: _Model, _tmp: Any) -> list[str]:
    from test_session_not_found_surfaces import _ScriptedSlackProvider
    from test_slack_handler import FakeSessionManager, MockSlackClient, _visible_texts

    from kiro_crew.slack.handler import handle_message

    class _Provider(_ScriptedSlackProvider):
        served_model = property(lambda self: model.served_model)
        set_model = staticmethod(model.set_model)
        discard_unanswered_prompt = staticmethod(model.discard_unanswered_prompt)

        async def stream(self, message: str, timeout: float = 120.0) -> Any:
            source = model if message.endswith("hello") else self._base
            async for event in source.stream(message):
                yield event

    slack = MockSlackClient()
    sessions = FakeSessionManager(_Provider([]))
    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1")
    return _visible_texts(slack)


def _wired(base: type, model: _Model) -> Any:
    provider = base()
    provider.stream = model.stream
    provider.set_model = model.set_model
    provider.discard_unanswered_prompt = model.discard_unanswered_prompt
    return provider


async def _telegram(model: _Model, tmp_path: Any) -> list[str]:
    from telegram_helpers import FakeProvider, _dispatcher, _dm

    d, cli, sessions = _dispatcher({7})

    async def _get(key: str, **_kw: Any) -> Any:
        return _wired(FakeProvider, model), True, False

    sessions.get_or_create = _get
    await d.handle_message(_dm("hello"))
    return [html.unescape(cli.final_text())]


async def _discord(model: _Model, tmp_path: Any) -> list[str]:
    from test_discord import FakeClient, FakeCtx, FakeProvider, _cfg, _inbound, _prime_live
    from test_discord_failed_first_turn_title import _OneSession

    from kiro_crew.discord.transport_dispatch import DiscordDispatcher
    from kiro_crew.history import ConversationLog

    cfg = _cfg()
    _prime_live(cfg)
    d = DiscordDispatcher(
        sessions=_OneSession(_wired(FakeProvider, model)),  # type: ignore[arg-type]
        ctx_builder=FakeCtx(),  # type: ignore[arg-type]
        cfg=cfg,
        allowed_user_ids={"u1"},
        allowed_thread_ids=None,
        agent=None,
        conv_log=ConversationLog(base_dir=tmp_path),
    )
    d.client = client = FakeClient()  # type: ignore[assignment]
    await d.handle_message(_inbound("hello"))
    return [repr(vars(client))]


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse_all", [False, True], ids=["answered", "both-refused"])
@pytest.mark.parametrize("channel", [_slack, _telegram, _discord])
async def test_each_channel_answers_or_shows_its_error(
    channel: Any, refuse_all: bool, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted: list[str] = []
    monkeypatch.setattr(turn_ceiling._SHARED, "check", counted.append)
    monkeypatch.setattr(ActiveModelLine, "current", lambda self: f"[restated] {self._built}")
    model = _Model(refuse_all=refuse_all)
    shown = "\n".join(await channel(model, tmp_path)).replace("\\'", "'")
    assert len(model.prompts) == 2, "the refused message is sent once more"
    first, second = model.prompts
    assert second == f"[restated] {first}", "the second prompt names the model that answers it"
    assert len(counted) == 1, "one message is one turn against the ceiling"
    # Discord names no model in an error; the others name the one the person set.
    error = "Error — please try again" if channel is _discord else f"'{REFUSED}'"
    failed = error in shown and NOTICE not in shown
    answered = not refuse_all
    assert (ANSWER in shown, NOTICE in shown, failed) == (answered, answered, refuse_all)
