"""A Bot conversation is sent its unchanged reply-first guidance once.

The dashboard passes the guidance as ``once_prefix_context``. Every built message
still carries it; bound in its own delivery slot, it is taken out at the wire
while the conversation holds it, and goes out again after anything that can drop
it. What follows it in the request prefix (a recovery reference, a skill body) is
never taken out.

Each test reads the prompt the transport was handed.
"""

from pathlib import Path

import pytest
from test_reply_format_once import (  # noqa: F401 (_close_skills_loaders: a fixture)
    PROVIDERS,
    _builder,
    _Chat,
    _close_skills_loaders,
    _seen_compaction,
    _Wire,
)

from kiro_crew.acp.types import EVENT_COMPLETE, STOP_REASON_CANCELLED, AcpEvent
from kiro_crew.dashboard.responsive_chat import RESPONSE_GUIDANCE

pytestmark = pytest.mark.usefixtures("ample_host_resources")

TAIL = "Recovery reference for this turn only.\n\n"


async def _turn(chat: _Chat, prefix: str = RESPONSE_GUIDANCE, **kw: object) -> str:
    """One dashboard follow-up; the prompt the engine was sent."""
    kw.setdefault("runtime_source", "dashboard")
    kw.update(request_prefix_context=prefix, once_prefix_context=RESPONSE_GUIDANCE)
    message = chat.build(**kw)
    assert prefix in message, "every built message carries the whole prefix"
    return await chat.send(message)


def _chat(tmp_path: Path, backend: str = "") -> _Chat:
    wire = _Wire(backend, work_dir=tmp_path)
    return _Chat(_builder(tmp_path), wire, PROVIDERS["direct"](wire))


@pytest.mark.asyncio
async def test_a_warm_follow_up_is_not_sent_the_guidance_again(tmp_path: Path) -> None:
    chat = _chat(tmp_path)
    assert RESPONSE_GUIDANCE in await _turn(chat)

    for _ in range(2):
        sent = await _turn(chat)
        assert RESPONSE_GUIDANCE not in sent
        assert "[CURRENT USER REQUEST" in sent


@pytest.mark.asyncio
async def test_the_text_after_the_guidance_still_goes_out(tmp_path: Path) -> None:
    chat = _chat(tmp_path)
    await _turn(chat)

    sent = await _turn(chat, prefix=RESPONSE_GUIDANCE + TAIL)
    assert RESPONSE_GUIDANCE not in sent
    assert TAIL in sent


@pytest.mark.asyncio
async def test_a_prefix_that_does_not_start_with_it_goes_out_whole(tmp_path: Path) -> None:
    chat = _chat(tmp_path)
    await _turn(chat)

    sent = await _turn(chat, prefix=TAIL + RESPONSE_GUIDANCE)
    assert TAIL + RESPONSE_GUIDANCE in sent


@pytest.mark.asyncio
async def test_a_compaction_sends_it_again(tmp_path: Path) -> None:
    chat = _chat(tmp_path)
    await _turn(chat)
    assert RESPONSE_GUIDANCE not in await _turn(chat)

    await _seen_compaction(chat)

    assert RESPONSE_GUIDANCE in await _turn(chat)
    assert RESPONSE_GUIDANCE not in await _turn(chat)


@pytest.mark.asyncio
async def test_a_failed_turn_sends_it_again(tmp_path: Path) -> None:
    chat = _chat(tmp_path)
    await _turn(chat)
    good, chat.wire.events = chat.wire.events, [
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
    ]
    await _turn(chat)
    chat.wire.events = good

    assert RESPONSE_GUIDANCE in await _turn(chat)


@pytest.mark.asyncio
async def test_a_turn_without_it_leaves_no_candidate_behind(tmp_path: Path) -> None:
    """A build that carries no guidance withdraws the earlier build's candidate."""
    chat = _chat(tmp_path)
    await _turn(chat)
    await _turn(chat, prefix=TAIL)

    assert RESPONSE_GUIDANCE not in await _turn(chat)


@pytest.mark.parametrize("backend", ["goose", "opencode", "pi"])
@pytest.mark.asyncio
async def test_every_message_on_a_harness_that_does_not_report_compaction(
    backend: str, tmp_path: Path
) -> None:
    chat = _chat(tmp_path, backend)
    assert chat.target.reports_compaction is False

    for _ in range(3):
        assert RESPONSE_GUIDANCE in await _turn(chat)
