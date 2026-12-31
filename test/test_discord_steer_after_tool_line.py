"""A follow-up steered in while a Discord turn's first tool runs is answered below it.

A turn that starts with a tool call opens its live bubble on the ``-# 🔧 {tool}…`` line
alone. A message the person sends while that tool runs lands below that bubble and is
steered into the turn. The pre-steer segment has nothing to seal, yet the answer to the
steer (or the turn's error line) still goes in a message posted after the steer, never
into the tool-line bubble above it, and no message is left showing the Stop button.
That bubble stays as the record of the call, without the live "…" of a running tool.
A steer with nothing posted below that bubble (the host's own deny notice, or a follow-up
sent before the bubble) leaves the answer in it, as one message.
"""

from __future__ import annotations

from typing import Any

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeClient, FakeProvider

from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES

_ANSWER = "The port is 8080."
_ERROR = "⚠️ Error — please try again"
_FOLLOW_UP = "and then tell me the port"


class _Channel(FakeClient):
    """Keeps what each message id currently shows and which buttons it carries."""

    def __init__(self) -> None:
        super().__init__()
        self.shown: dict[str, str] = {}
        self.buttons: dict[str, Any] = {}

    async def send_message(self, channel_id: str, text: str, **kwargs: Any) -> Any:
        mid = await super().send_message(channel_id, text, **kwargs)
        if mid is not None:
            self.shown[mid] = text
            self.buttons[mid] = kwargs.get("components")
        return mid

    async def edit_message(
        self, channel_id: str, message_id: str, text: str, *, components: Any = None
    ) -> bool:
        ok = await super().edit_message(channel_id, message_id, text, components=components)
        if ok:
            self.shown[message_id] = text
            if components is not None:
                self.buttons[message_id] = components
        return ok

    async def edit_message_components(
        self, channel_id: str, message_id: str, components: Any
    ) -> bool:
        ok = await super().edit_message_components(channel_id, message_id, components)
        self.buttons[message_id] = components
        return ok


def _has_stop(components: Any) -> bool:
    return any(
        button["custom_id"].startswith("x:")
        for row in components or []
        for button in row["components"]
    )


async def _play(r: DiscordRenderer, steps: tuple[str, ...]) -> None:
    for step in steps:
        if step == "tool":
            await r.on_tool_call("t1", "read_file")
        elif step == "note":
            await r.on_text_chunk("Reading the config first.")
        elif step == "answer":
            await r.on_text_chunk(_ANSWER)
        elif step == "done":
            await r.on_done()
        else:
            await r.on_done(stop_reason=step)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        pytest.param(("tool",), ("answer", "done"), _ANSWER, id="tool-steer-answer"),
        pytest.param(("tool",), ("tool", "answer", "done"), _ANSWER, id="tool-steer-tool-answer"),
        pytest.param(("tool",), ("error",), _ERROR, id="tool-steer-error"),
        pytest.param((), ("answer", "done"), _ANSWER, id="control-steer-before-any-bubble"),
        pytest.param(("note",), ("answer", "done"), _ANSWER, id="control-steer-after-text"),
    ],
)
async def test_the_answer_to_a_steer_lands_below_it(
    before: tuple[str, ...], after: tuple[str, ...], expected: str
) -> None:
    cli = _Channel()
    r = DiscordRenderer(cli, "chan1", DISCORD_CAPABILITIES, session_key="sk")  # type: ignore[arg-type]
    # Bound once the turn holds its session; only such a turn offers a Stop.
    r.bind_context_source(FakeProvider())  # type: ignore[arg-type]
    await r.on_turn_start()
    await _play(r, before)
    # The person's follow-up is posted now, below every message that exists.
    above = set(cli.shown)
    r.note_steer(_FOLLOW_UP)
    await r.on_steer_consumed(_FOLLOW_UP)
    await _play(r, after)
    await r.close()

    below = [mid for mid in cli.shown if mid not in above]
    assert not any(expected in cli.shown[mid] for mid in above), cli.shown
    assert any(expected in cli.shown[mid] for mid in below), cli.shown
    assert not any(_has_stop(components) for components in cli.buttons.values()), cli.buttons
    assert not any(cli.shown[mid].endswith("…") for mid in above), cli.shown
    if before == ("tool",):
        assert [cli.shown[mid] for mid in above] == ["-# 🔧 read_file"], cli.shown


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "noted_before_tool",
    [
        pytest.param(False, id="host-steer-after-tool"),
        pytest.param(True, id="steer-noted-before-tool"),
    ],
)
async def test_a_steer_with_no_message_below_keeps_one_message(noted_before_tool: bool) -> None:
    cli = _Channel()
    r = DiscordRenderer(cli, "chan1", DISCORD_CAPABILITIES, session_key="sk")  # type: ignore[arg-type]
    r.bind_context_source(FakeProvider())  # type: ignore[arg-type]
    await r.on_turn_start()
    # A follow-up sent before the turn posts anything sits above the tool-line bubble; a
    # host's own steer posts nothing at all.
    if noted_before_tool:
        r.note_steer(_FOLLOW_UP)
    await _play(r, ("tool",))
    await r.on_steer_consumed(_FOLLOW_UP if noted_before_tool else "")
    await _play(r, ("answer", "done"))
    await r.close()

    assert len(cli.shown) == 1, cli.shown
    assert _ANSWER in next(iter(cli.shown.values())), cli.shown
    assert not any(_has_stop(components) for components in cli.buttons.values()), cli.buttons
