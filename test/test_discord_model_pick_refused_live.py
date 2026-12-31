"""A Discord !model pick the adapter refuses must not answer "Now using".

On the shared kiro runtime (``AcpSessionProvider`` over an ``AcpSessionHandle``)
an adapter that answers ``session/set_model`` with an error does not raise: the
handle records the refused id in ``model_pin_refused`` and the session stays on
the model it was serving (``session_handle_model_selection.set_model``). The
dashboard's live switch reads that record back after the same call
(``slot_model._try_live_model_switch``). Discord's ``_apply_model`` must too, or
the person is told the conversation switched while every later reply still
comes from the old model.

Counts the ``session/set_model`` requests written; no clock is involved.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from acp_runtime_helpers import _replying_send
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import _dispatcher, _inbound

from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.discord.client import DiscordInteraction
from kiro_crew.providers.acp import AcpProvider

_MODELS = [
    {"modelId": "old-model", "name": "Old Model"},
    {"modelId": "new-model", "name": "New Model"},
]


def _real_provider(*, refuse: bool) -> tuple[AcpProvider, AcpSessionHandle, MagicMock]:
    """A real AcpProvider over a real shared-runtime handle whose adapter answers set_model."""
    rt = MagicMock()
    rt.is_alive.return_value = True
    rt.acp_backend = ACP_BACKEND_KIRO
    queue: asyncio.Queue = asyncio.Queue()
    rt.send_request = _replying_send(
        lambda _p: queue,
        error={"code": -32602, "message": "model not available"} if refuse else None,
    )
    handle = AcpSessionHandle("sA", queue, rt)
    handle._turn_done.set()
    handle.store_session_config(
        {"models": {"currentModelId": "old-model", "availableModels": list(_MODELS)}}
    )
    handle._model = "old-model"
    handle._resolved_model_id = "old-model"
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO)
    provider._client = AcpSessionProvider(handle, rt)
    return provider, handle, rt


def _set_model_requests(rt: MagicMock) -> int:
    return sum(1 for c in rt.send_request.call_args_list if c.args[0] == "session/set_model")


_REFUSED = (
    "⚠️ Couldn't switch this conversation to new-model — it applies to your next "
    "conversation (`!new`)."
)


async def _pick(model_id: str, *, refuse: bool) -> tuple[str, AcpSessionHandle, MagicMock, dict]:
    d, _cli, sess = _dispatcher({"u1"})
    provider, handle, rt = _real_provider(refuse=refuse)
    sess._gp = provider
    outcome = await d._apply_model(d._scope_id("u1", ""), "discord:dm:u1", model_id)
    return outcome, handle, rt, d._model_pref


@pytest.mark.asyncio
async def test_a_refused_live_switch_is_not_answered_now_using() -> None:
    outcome, handle, rt, prefs = await _pick("new-model", refuse=True)
    # The adapter was asked exactly once, and refused: the session still serves the old model.
    assert _set_model_requests(rt) == 1
    assert handle.model_pin_refused == "new-model"
    assert handle._model == "old-model"
    # So the reply says the switch did not happen; the preference the chat
    # never had before is stored and reaches the next conversation.
    assert outcome == _REFUSED
    assert prefs == {"user:u1": "new-model"}


@pytest.mark.asyncio
async def test_an_accepted_live_switch_still_says_now_using() -> None:
    outcome, handle, rt, _prefs = await _pick("new-model", refuse=False)
    assert _set_model_requests(rt) == 1
    assert handle._model == "new-model"
    assert outcome == "✅ Now using new-model."


@pytest.mark.asyncio
async def test_picking_the_model_already_in_use_still_says_now_using() -> None:
    outcome, handle, rt, _prefs = await _pick("old-model", refuse=False)
    assert _set_model_requests(rt) == 1
    assert handle._model == "old-model"
    assert handle.model_pin_refused == ""
    assert outcome == "✅ Now using old-model."


def _new_model_row(components: list) -> str:
    buttons = [b for row in components for b in row["components"]]
    return next(b["custom_id"] for b in buttons if b["label"].endswith("New Model"))


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse", [True, False])
async def test_a_button_press_answers_by_the_runtime_verdict(refuse: bool) -> None:
    d, cli, sess = _dispatcher({"u1"})
    provider, handle, rt = _real_provider(refuse=refuse)
    sess._gp = provider
    await d.handle_message(_inbound("!model"))
    _text, components = cli.sent[-1]
    await d.on_interaction(
        DiscordInteraction(
            interaction_id="i1",
            interaction_token="tok",
            channel_id="c1",
            user_id="u1",
            message_id="101",
            custom_id=_new_model_row(components),
        )
    )
    assert _set_model_requests(rt) == 1
    body = cli.webhook_writes[-1][2]
    assert body == (_REFUSED if refuse else "✅ Now using new-model.")
    assert handle._model == ("old-model" if refuse else "new-model")


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse", [True, False])
async def test_a_typed_pick_answers_by_the_runtime_verdict(refuse: bool) -> None:
    d, cli, sess = _dispatcher({"u1"})
    provider, handle, rt = _real_provider(refuse=refuse)
    sess._gp = provider
    await d.handle_message(_inbound("!model new-model"))
    assert _set_model_requests(rt) == 1
    assert cli.sent[-1][0] == (_REFUSED if refuse else "✅ Now using new-model.")
    assert handle._model == ("old-model" if refuse else "new-model")


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse", [True, False])
async def test_a_slash_command_pick_answers_by_the_runtime_verdict(refuse: bool) -> None:
    # `/model <name>` hands _handle_model its private reply sink instead of the channel.
    d, cli, sess = _dispatcher({"u1"})
    provider, handle, rt = _real_provider(refuse=refuse)
    sess._gp = provider
    said: list[str] = []

    async def _private_reply(text: str, *, components: object = None) -> str:
        said.append(text)
        return "m1"

    await d._handle_model(
        "c1",
        d._scope_id("u1", ""),
        "discord:dm:u1",
        "new-model",
        reply=_private_reply,
        user_id="u1",
    )
    assert _set_model_requests(rt) == 1
    assert said == [_REFUSED if refuse else "✅ Now using new-model."]
    assert cli.sent == []
    assert handle._model == ("old-model" if refuse else "new-model")
