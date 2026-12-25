"""A channel message whose model the account cannot use is answered on another model.

A reopened KAS session is sent its saved model unjudged, so a retired one is refused at the
prompt. The refusals here are built through ``_raise_acp_error``, the path a real frame takes.
"""

from __future__ import annotations

import asyncio
import html
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _answering_send_for_answer
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401

from kiro_crew import session_directive
from kiro_crew.acp import session_handle_model_selection as model_selection
from kiro_crew.acp.client import AcpError, AcpTimeoutError, _raise_acp_error
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.llm_helpers_parts.model_fallback import ActiveModelLine
from kiro_crew.messaging import turn_ceiling
from kiro_crew.messaging.empty_turn_copy import EMPTY_TURN_NOTICE_REFUSAL
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import LLMEvent

REFUSED = "model-gone"
NOTICE = f"⚠️ Your account cannot use model '{REFUSED}' — running on 'auto' instead."
ANSWER = "The answer is 42"
ANSWERED = (
    LLMEvent(kind="text_chunk", text=ANSWER),
    LLMEvent(kind="complete", stop_reason="end_turn"),
)
DECLINED = LLMEvent(kind="complete", stop_reason="refusal")


def _refusal(model: str = REFUSED) -> AcpError:
    text = f"The model '{model}' is not available. Please select a different model and try again."
    frame = {"code": -32000, "message": text, "data": {"errorType": "InvalidModelError"}}
    with pytest.raises(AcpError) as caught:
        _raise_acp_error(frame, [], backend="kas")
    return caught.value


class _Model:
    """The model half of a provider: prompts are refused until ``set_model`` moves it."""

    def __init__(
        self,
        *,
        before: tuple[LLMEvent, ...] = (),
        refuse_all: bool = False,
        after: tuple[Any, ...] = ANSWERED,
    ) -> None:
        self.served_model = REFUSED
        self.last_steer_monotonic = 0.0
        self.before = before
        self.refuse_all = refuse_all
        self.after = after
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
        for event in self.after:
            if isinstance(event, Exception):
                raise event
            yield event


def _retry(*args: Any, **kw: Any) -> Any:
    from kiro_crew.llm_helpers import retry_refused_model

    return retry_refused_model(*args, **kw)


async def _collect(
    model: _Model, notices: list[str], message: str = "hello", **kw: Any
) -> list[LLMEvent]:
    """The turn's events; *notices* gets the switch line the helper handed back."""
    from kiro_crew.messaging.switch_notice import SwitchNotice

    switched = SwitchNotice()
    turn = _retry(model.stream, model, message, session_key="k", switched=switched, **kw)
    events = [event async for event in turn]
    notices.extend([switched.line] if switched.line else [])
    return events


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


def _text(text: str, **kw: Any) -> LLMEvent:
    return LLMEvent(kind="text_chunk", text=text, **kw)


THINKING = "<thinking>secret plan</thinking>"
TAG = "<!-- keep-visible -->"
TOOL = LLMEvent(kind="tool_call", title="ls", tool_call_id="t1")
HOP = LLMEvent(
    kind="model_fallback",
    model_fallback=SimpleNamespace(promoted=False, cause="refused"),
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after, shown",
    [
        ([_text("Hi "), _text("there")], f"{NOTICE}\n\nHi there"),
        ([_text("\n"), TOOL, _text("Hi")], f"{NOTICE}\n\nHi"),
        ([_text(THINKING), _text("Hi")], f"{NOTICE}\n\n{THINKING}Hi"),
        ([_text(THINKING), TOOL, _text("Hi")], f"{THINKING}{NOTICE}\n\nHi"),
        ([_text("Compacting...", control_notice=True)], "Compacting..."),
        ([_text(THINKING)], THINKING),
        ([_text(TAG)], TAG),
        ([_text("No."), HOP, _text("Hi")], f"{NOTICE}\n\nNo.<cut>{NOTICE}\n\nHi"),
        ([_text("Hi"), TOOL, _text("No."), HOP, _text("Yes")], None),
    ],
)
async def test_the_driver_puts_the_line_once_before_text_that_shows(
    after: list[LLMEvent], shown: str | None
) -> None:
    from test_driver_session_directives import _RecordingRenderer

    from kiro_crew.messaging.driver import TurnDriver

    class _Renderer(_RecordingRenderer):
        async def on_refusal_hop(self, text: str) -> bool:
            self.events.append(("cut", text))
            return True

    end = LLMEvent(kind="complete", stop_reason="end_turn")
    model, renderer = _Model(after=(*after, end)), _Renderer()
    returned = await TurnDriver(model, renderer).run("hello")
    assert len(model.prompts) == 2, "the refused message is sent once more"
    kinds = [e for e in renderer.events if e[0] in ("text_chunk", "cut")]
    seen = "".join("<cut>" if e[0] == "cut" else e[1] for e in kinds)
    if shown is None:
        assert seen.count(NOTICE) == 1, "the line stays on the text before the tool call"
    else:
        # The redactor may hold a word past a tool call, so white space is not compared.
        assert "".join(seen.split()) == "".join(shown.split())
    assert returned.count(NOTICE) == (1 if NOTICE in seen else 0), "the transcript has it too"


@pytest.mark.asyncio
@pytest.mark.parametrize("acted", [False, True])
async def test_a_second_refusal_names_the_first_model_until_the_turn_acted(acted: bool) -> None:
    class _Moved(_Model):
        async def stream(self, message: str, *_a: Any, **_k: Any) -> Any:
            self.prompts.append(message)
            if acted and len(self.prompts) == 2:
                yield LLMEvent(kind="tool_call", title="ls")
            raise _refusal(self.served_model)

    model, notices = _Moved(), []
    with pytest.raises(AcpError) as caught:
        await _collect(model, notices)
    assert caught.value.rejected_model == ("auto" if acted else REFUSED)
    assert len(model.prompts) == 2 and notices == []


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


async def _reopened_kas_session(monkeypatch: pytest.MonkeyPatch, listed: list[str]) -> Any:
    """The provider a channel holds, around a KAS session reopened on its refused model.

    Only the backend process is a stand-in: provider, session provider and handle are real.
    """
    runtime = MagicMock(acp_backend=ACP_BACKEND_KAS)
    runtime.is_alive.return_value = True
    runtime.send_request = AsyncMock(return_value=1)
    runtime.send_notification = AsyncMock()
    runtime.send_request_for_answer = _answering_send_for_answer()
    handle = AcpSessionHandle("s1", asyncio.Queue(), runtime)
    handle._wait_for_response = AsyncMock(return_value={})  # type: ignore[method-assign]
    handle.refresh_available_models = AsyncMock(return_value=[])  # type: ignore[method-assign]
    handle.discard_unanswered_prompt = AsyncMock(return_value=True)  # type: ignore[method-assign]
    catalog = [{"model_id": m} for m in listed]
    monkeypatch.setattr(model_selection, "recorded_catalog_snapshot", lambda _i: catalog)
    await model_selection.apply_configured_model(handle, REFUSED, backend=ACP_BACKEND_KAS)
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    provider._client = AcpSessionProvider(handle, runtime, owns_runtime=True)  # type: ignore[assignment]
    return provider, handle


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "listed, moved_to",
    [([], "auto"), ([REFUSED, "auto"], "auto"), ([REFUSED, "model-live"], "model-live")],
)
async def test_the_swap_works_through_the_provider_a_channel_holds(
    listed: list[str], moved_to: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.messaging.switch_notice import SwitchNotice

    provider, handle = await _reopened_kas_session(monkeypatch, listed)
    read: set[str] = set()
    missing: set[str] = set()

    class _Watched:
        """Passes every read on, and notes the names the provider does not have."""

        def __getattr__(self, name: str) -> Any:
            read.add(name)
            try:
                return getattr(provider, name)
            except AttributeError:
                missing.add(name)
                raise

    served: list[str] = []
    inner = provider._client

    async def _turn(_message: str) -> Any:
        served.append(inner.served_model)
        if inner.served_model == REFUSED:
            raise _refusal()
        for event in ANSWERED:
            yield event

    switched = SwitchNotice()
    turn = _retry(_turn, _Watched(), "hello", session_key="k", switched=switched)
    try:
        texts = [e.text async for e in turn if e.kind == "text_chunk"]
    except AcpError:
        texts = []
    # ``_model`` is only the second choice for a provider whose ``served_model`` is blank.
    assert missing <= {"_model"}, "a name the retry reads is not on the provider"
    assert texts == [ANSWER]
    assert served == [REFUSED, moved_to]
    assert switched.line == NOTICE.replace("'auto'", f"'{moved_to}'")
    handle.discard_unanswered_prompt.assert_awaited_once()
    assert read - {"_model"} == {
        "discard_unanswered_prompt",
        "kas_auto_judged_ids",
        "last_steer_monotonic",
        "served_model",
        "set_model",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("listed, moved_to", [(["auto", "model-live"], "model-live"), ([], "")])
async def test_a_refused_auto_moves_to_a_model_the_account_lists(
    listed: list[str], moved_to: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.messaging.switch_notice import SwitchNotice

    provider, handle = await _reopened_kas_session(monkeypatch, listed)
    await provider.set_model("auto")
    inner = provider._client
    assert inner.served_model == "auto"
    served: list[str] = []

    async def _turn(_message: str) -> Any:
        served.append(inner.served_model)
        if inner.served_model == "auto":
            raise _refusal("auto")
        for event in ANSWERED:
            yield event

    switched = SwitchNotice()
    turn = _retry(_turn, provider, "hello", session_key="k", switched=switched)
    try:
        texts = [e.text async for e in turn if e.kind == "text_chunk"]
    except AcpError as exc:
        assert exc.rejected_model == "auto"
        texts = []
    assert served == (["auto", moved_to] if moved_to else ["auto"])
    assert texts == ([ANSWER] if moved_to else [])
    assert (f"model 'auto' — running on '{moved_to}'" in switched.line) is bool(moved_to)


@pytest.mark.asyncio
async def test_a_steer_is_seen_through_the_provider_a_channel_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.messaging.switch_notice import SwitchNotice

    provider, handle = await _reopened_kas_session(monkeypatch, [])
    prompts: list[str] = []

    async def _turn(message: str) -> Any:
        prompts.append(message)
        handle._last_steer_monotonic = 5.0
        raise _refusal()
        yield

    with pytest.raises(AcpError):
        async for _ in _retry(_turn, provider, "hello", session_key="k", switched=SwitchNotice()):
            pass
    assert prompts == ["hello"] and provider.served_model == REFUSED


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
async def test_the_gate_is_asked_again_before_the_second_send() -> None:
    def _closing() -> None:
        raise RuntimeError("shutting down")

    model = _Model()
    with pytest.raises(RuntimeError, match="shutting down"):
        await _collect(model, [], gate=_closing)
    assert len(model.prompts) == 1 and model.discards == 0


async def _slack(
    model: _Model, _tmp: Any, review: bool = False, actions: list[Any] | None = None
) -> list[str]:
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
    mode = {"channel_activation": "review"} if review else {}
    await handle_message(slack, sessions, "C1", "hello", "thread1", "msg1", "U1", **mode)
    if actions is not None:
        actions.extend(slack.actions)
    return [repr(slack.actions)] if review else _visible_texts(slack)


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


async def _slack_review(model: _Model, tmp_path: Any) -> list[str]:
    return await _slack(model, tmp_path, review=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("lead", ["none", "thinking", "tool", "echoed marker", "tagged thinking"])
@pytest.mark.parametrize("channel", [_slack, _slack_review, _telegram, _discord])
async def test_a_replacement_without_text_shows_the_channels_own_line(
    channel: Any, lead: str, tmp_path: Any
) -> None:
    marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.").splitlines()[-1]
    first = {
        "none": [],
        "thinking": [LLMEvent(kind="thinking_chunk", text="hm")],
        "tool": [TOOL],
        "echoed marker": [_text(marker)],
        "tagged thinking": [_text(THINKING)],
    }[lead]
    model = _Model(after=(*first, DECLINED))
    shown = "\n".join(await channel(model, tmp_path)).replace("\\'", "'")
    assert len(model.prompts) == 2, "the refused message is sent once more"
    assert "cannot use model" not in shown, "a notice without an answer hides why nothing came"
    if lead == "tagged thinking" and channel not in (_slack, _slack_review):
        return  # Telegram and Discord show the tag as text.
    # Slack's line for a turn that only ran a tool is the tool itself.
    slack_line = "`ls`" if lead == "tool" else "_No response._"
    own = slack_line if channel in (_slack, _slack_review) else EMPTY_TURN_NOTICE_REFUSAL
    assert own in shown


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [_slack, _slack_review, _telegram, _discord])
async def test_a_turn_that_ends_quietly_shows_no_notice(channel: Any, tmp_path: Any) -> None:
    marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.").splitlines()[-1]
    call = LLMEvent(
        kind="tool_call",
        tool_call_id="t1",
        title="nothing_to_do",
        tool_name="nothing_to_do",
        mcp_server_name=session_directive.CORE_MCP_SERVER,
    )
    result = LLMEvent(kind="tool_result", tool_call_id="t1", tool_output=marker, tool_final=True)
    end = LLMEvent(kind="complete", stop_reason="end_turn")
    model = _Model(after=(call, result, _text(marker), end))
    shown = "\n".join(await channel(model, tmp_path))
    assert len(model.prompts) == 2, "the refused message is sent once more"
    assert "cannot use model" not in shown


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse_all", [False, True], ids=["answered", "both-refused"])
async def test_a_review_channel_shows_the_notice_in_the_draft_only(
    refuse_all: bool, tmp_path: Any
) -> None:
    slack: list[Any] = []
    await _slack(_Model(refuse_all=refuse_all), tmp_path, review=True, actions=slack)
    drafts = [repr(a) for a in slack if a[0] == "ephemeral"]
    public = "".join(repr(a) for a in slack if a[0] != "ephemeral")
    assert "cannot use model" not in public, "cancelling the draft cannot take it back"
    assert len(drafts) == 1
    draft = drafts[0].replace("\\'", "'")
    assert (NOTICE in draft, ANSWER in draft) == (not refuse_all, not refuse_all)
    if not refuse_all:
        assert draft.index(NOTICE) < draft.index(ANSWER)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after",
    [
        (_text(THINKING), _text("Done now.")),
        (_text("No."), HOP, _text("Done now.")),
        (_text("[["), _text("Compacting...", control_notice=True), _text(" Done now.")),
        (_text("Done now."), AcpTimeoutError("Done now.")),
    ],
    ids=["tagged thinking", "engine takes the text back", "adapter notice", "timeout"],
)
async def test_native_slack_ends_with_one_line_above_the_answer(
    after: tuple[Any, ...], tmp_path: Any
) -> None:
    end = LLMEvent(kind="complete", stop_reason="end_turn")
    texts = await _slack(_Model(after=(*after, end)), tmp_path)
    answers = [t for t in texts if "Done now." in t]
    assert answers, "the replacement's answer reaches the thread"
    assert answers[-1].count(NOTICE) == 1
    assert answers[-1].index(NOTICE) == 0
