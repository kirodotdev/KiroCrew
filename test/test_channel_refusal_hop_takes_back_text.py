"""A channel turn's refusal hop takes back the refused model's text.

On a V2 content-filter refusal kiro-cli streams the refused model's text, then a
``model_fallback`` hop (``cause: refused``), then the fallback model's answer
(``test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl``). ``TurnDriver`` cuts
the text since the last tool call from the reply it returns (``RefusalHopText``'s
rule) and sends it to the renderer as ``REFUSAL_HOP``. A renderer that holds the
whole reply until the turn ends (iMessage, Weixin, Feishu, Teams) drops it, so the
person reads the answer alone. When nothing answers the hop and the turn ends
``refusal``, the text is put back, so the reply is not empty. A renderer that cannot
take text back keeps what it showed and is never sent it twice.

Driven through the real ``ChannelTurns``; the buffered surfaces are the ones the
compaction-replay take-back test builds.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from channel_turn_fakes import (
    FakeSessions,
    Recorder,
    RecordingRenderer,
    ScriptedProvider,
    complete,
    text,
    tool_call,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import _answer, _turns
from test_channel_compaction_replay_retracts_notices import _Feishu, _IMessage, _Teams, _Weixin

from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import EVENT_MODEL_FALLBACK, STOP_REASON_REFUSAL, AcpEvent

_REFUSED = "I can't help with that."
_ANSWER = "Here is the answer."


def _hop(*, promoted: bool = False, cause: str = "refused") -> AcpEvent:
    notice = ModelFallbackNotice("model-a", "model-b", cause, promoted=promoted)  # type: ignore[arg-type]
    return AcpEvent(kind=EVENT_MODEL_FALLBACK, model_fallback=notice)


#: The captured wire order of a refusal the fallback recovered.
_RECOVERED = [text(_REFUSED), _hop(), text(_ANSWER), _hop(promoted=True), complete()]
#: A refusal nothing answered: the turn ends ``refusal``.
_UNANSWERED = [text(_REFUSED), _hop(), complete(STOP_REASON_REFUSAL)]

_BUFFERED = [
    pytest.param(_IMessage, id="imessage"),
    pytest.param(_Weixin, id="weixin"),
    pytest.param(_Feishu, id="feishu"),
    pytest.param(_Teams, id="teams"),
]


def _run(events: list[Any], renderer: Any = None) -> tuple[Any, str]:
    recorder = Recorder()
    _answer(
        _turns(FakeSessions(ScriptedProvider(events)), recorder=recorder),
        renderer=renderer if renderer is not None else RecordingRenderer(),
    )
    (record,) = recorder.records
    return renderer, record.reply_text


@pytest.mark.parametrize("make", _BUFFERED)
def test_a_buffered_surface_shows_only_the_fallback_answer(make, tmp_path: Path) -> None:
    surface = make(tmp_path)

    _, reply = _run(_RECOVERED, surface.renderer)

    assert surface.screen() == [_ANSWER]
    assert reply.strip() == _ANSWER


@pytest.mark.parametrize("make", _BUFFERED)
def test_a_refusal_nothing_answered_keeps_the_refused_text(make, tmp_path: Path) -> None:
    surface = make(tmp_path)

    _, reply = _run(_UNANSWERED, surface.renderer)

    assert surface.screen() == [_REFUSED]
    assert reply.strip() == _REFUSED


@pytest.mark.parametrize("make", _BUFFERED)
def test_text_before_the_last_tool_call_stays(make, tmp_path: Path) -> None:
    surface = make(tmp_path)
    events = [text("Looking now."), tool_call(), text(_REFUSED), _hop(), text(_ANSWER), complete()]

    _, reply = _run(events, surface.renderer)

    assert surface.screen() == [f"Looking now.\n\n{_ANSWER}"]
    assert reply == f"Looking now.\n\n{_ANSWER}"


@pytest.mark.parametrize(
    "refused",
    ["I cannot help. [", "Conversation"],
    ids=["steer-marker-prefix", "compaction-prefix"],
)
def test_a_refused_run_a_filter_holds_does_not_reach_the_answer(refused, tmp_path: Path) -> None:
    surface = _IMessage(tmp_path)

    _, reply = _run([text(refused), _hop(), text(_ANSWER), complete()], surface.renderer)

    assert surface.screen() == [_ANSWER]
    assert reply.strip() == _ANSWER


@pytest.mark.parametrize(
    "hop", [_hop(promoted=True), _hop(cause="throttled")], ids=["promotion", "throttle"]
)
def test_a_hop_that_is_not_a_refusal_cuts_nothing(hop, tmp_path: Path) -> None:
    surface = _IMessage(tmp_path)

    _, reply = _run([text("Part one. "), hop, text("Part two."), complete()], surface.renderer)

    assert surface.screen() == ["Part one. Part two."]
    assert reply == "Part one. Part two."


def test_a_renderer_that_cannot_take_back_shows_the_refused_text_once() -> None:
    renderer = RecordingRenderer()

    _run(_UNANSWERED, renderer)

    shown = "".join(renderer.shown)
    assert shown.count(_REFUSED) == 1, shown


def test_the_transcript_drops_the_refused_text_on_a_renderer_that_keeps_it() -> None:
    _, reply = _run(_RECOVERED)

    assert reply.strip() == _ANSWER
