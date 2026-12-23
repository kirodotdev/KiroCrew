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
from kiro_crew.messaging import turn_ceiling
from kiro_crew.providers.base import LLMEvent

REFUSED = "model-gone"
NOTICE = f"⚠️ Your account cannot use model '{REFUSED}' — running on 'auto' instead."
ANSWER = "The answer is 42"


def _refusal() -> AcpError:
    text = f"The model '{REFUSED}' is not available. Please select a different model and try again."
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
            raise _refusal()
        yield LLMEvent(kind="text_chunk", text=ANSWER)
        yield LLMEvent(kind="complete", stop_reason="end_turn")


async def _collect(model: _Model, notices: list[str], **kw: Any) -> list[LLMEvent]:
    from kiro_crew.llm_helpers import retry_refused_model

    async def _notify(text: str) -> None:
        notices.append(text)

    kw.setdefault("notify", _notify)
    turn = retry_refused_model(lambda: model.stream("hello"), model, session_key="k", **kw)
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
    with pytest.raises(AcpError):
        await _collect(model, notices)
    assert len(model.prompts) == 2 and model.swaps == ["auto"] and notices == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["text_chunk", "thinking_chunk", "tool_call"])
async def test_nothing_is_sent_again_after_the_turn_did_something(kind: str) -> None:
    model, notices = _Model(before=(LLMEvent(kind=kind, text="x"),)), []
    with pytest.raises(AcpError):
        await _collect(model, notices)
    assert len(model.prompts) == 1 and model.swaps == [] and notices == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["other error", "steered", "did not move"])
async def test_the_first_error_stands_when_a_second_send_would_be_wrong(case: str) -> None:
    class _Case(_Model):
        async def set_model(self, model: str) -> None:
            self.swaps.append(model)

        async def stream(self, message: str, *_a: Any, **_k: Any) -> Any:
            self.prompts.append(message)
            self.last_steer_monotonic = 5.0 if case == "steered" else 0.0
            raise AcpError("the backend broke") if case == "other error" else _refusal()
            yield

    model, notices = _Case(), []
    with pytest.raises(AcpError):
        await _collect(model, notices)
    assert len(model.prompts) == 1 and notices == []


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
    assert len(model.prompts) == 1


async def _slack(model: _Model, _tmp: Any) -> list[str]:
    from test_session_not_found_surfaces import _ScriptedSlackProvider
    from test_slack_handler import FakeSessionManager, MockSlackClient, _visible_texts

    from kiro_crew.slack.handler import handle_message

    class _Provider(_ScriptedSlackProvider):
        served_model = property(lambda self: model.served_model)
        set_model = staticmethod(model.set_model)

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
    model = _Model(refuse_all=refuse_all)
    shown = "\n".join(await channel(model, tmp_path)).replace("\\'", "'")
    assert len(model.prompts) == 2 and model.prompts[0] == model.prompts[1]
    assert len(counted) == 1, "one message is one turn against the ceiling"
    failed = "not available on your account" in shown or "try again" in shown
    answered = not refuse_all
    assert (ANSWER in shown, NOTICE in shown, failed) == (answered, answered, refuse_all)
