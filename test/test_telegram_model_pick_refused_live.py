"""A Telegram /model press the adapter refuses must not answer "Now using".

On the shared kiro runtime (``AcpSessionProvider`` over an ``AcpSessionHandle``)
an adapter that answers ``session/set_model`` with an error does not raise: the
handle records the refused id in ``model_pin_refused`` and the session stays on
the model it was serving (``session_handle_model_selection.set_model``). The
dashboard's live switch reads that record back after the same call
(``slot_model._try_live_model_switch``). The Telegram picker must too, or the
person is told the conversation switched while every later reply still comes
from the old model.

Counts the ``session/set_model`` requests written and the replies posted; no
clock is involved.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from acp_runtime_helpers import _replying_send
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import _dispatcher, _dm, _press

from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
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


async def _press_row(label: str, refuse: bool) -> tuple[str, AcpSessionHandle, MagicMock, dict]:
    d, cli, sess = _dispatcher({7})
    provider, handle, rt = _real_provider(refuse=refuse)
    sess._gp = provider
    await d.handle_message(_dm("/model"))
    rows = cli.sent[-1][1]["inline_keyboard"]
    index = next(i for i, row in enumerate(rows) if row[0]["text"].endswith(label))
    await d.on_callback(_press(f"m:{index}"))
    return cli.edits[-1][1], handle, rt, d._model_pref


def _set_model_requests(rt: MagicMock) -> int:
    return sum(1 for c in rt.send_request.call_args_list if c.args[0] == "session/set_model")


@pytest.mark.asyncio
async def test_a_refused_live_switch_is_not_answered_now_using() -> None:
    reply, handle, rt, prefs = await _press_row("New Model", refuse=True)
    # The adapter was asked exactly once, and refused: the session still serves the old model.
    assert _set_model_requests(rt) == 1
    assert handle.model_pin_refused == "new-model"
    assert handle._model == "old-model"
    # So the reply says the switch did not happen; the preference the chat
    # never had before is stored and reaches the next conversation.
    assert reply == (
        "⚠️ Couldn't switch this conversation to new-model — it applies to your "
        "next conversation (/new)."
    )
    assert prefs == {("direct", "7"): "new-model"}


@pytest.mark.asyncio
async def test_an_accepted_live_switch_still_says_now_using() -> None:
    reply, handle, rt, prefs = await _press_row("New Model", refuse=False)
    assert _set_model_requests(rt) == 1
    assert handle._model == "new-model"
    assert reply == "✅ Now using new-model."
    assert prefs[("direct", "7")] == "new-model"


@pytest.mark.asyncio
async def test_picking_the_model_already_in_use_still_says_now_using() -> None:
    reply, handle, rt, _prefs = await _press_row("Old Model", refuse=False)
    assert _set_model_requests(rt) == 1
    assert handle._model == "old-model"
    assert handle.model_pin_refused == ""
    assert reply == "✅ Now using old-model."


@pytest.mark.asyncio
async def test_a_refused_switch_of_a_resumed_session_says_it_was_not_changed() -> None:
    d, _cli, sess = _dispatcher({7})
    provider, handle, rt = _real_provider(refuse=True)
    sess._gp = provider
    reply = await d._apply_model(("direct", "7"), "new-model", session_key="resumed-key")
    assert _set_model_requests(rt) == 1
    assert handle._model == "old-model"
    assert reply == (
        "⚠️ Couldn't switch this conversation to new-model — the resumed session was not changed."
    )
    # A resumed session stores no route preference.
    assert d._model_pref == {}


@pytest.mark.asyncio
async def test_a_typed_model_name_switches_nothing_and_shows_the_list() -> None:
    d, cli, sess = _dispatcher({7})
    provider, handle, rt = _real_provider(refuse=True)
    sess._gp = provider
    await d.handle_message(_dm("/model new-model"))
    assert _set_model_requests(rt) == 0
    assert cli.sent[-1][0].startswith("/model takes no argument")
    assert handle._model == "old-model"
