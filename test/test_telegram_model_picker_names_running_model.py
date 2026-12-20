"""Telegram ``/model`` names and marks the model the live session serves.

``_apply_model`` stores every native-route pick for the next conversation before it
knows whether the live switch lands, and when it cannot land it says so ("this
conversation keeps its current model", "Couldn't switch this conversation"). The next
``/model`` then names and marks the model the session still runs, not the stored
pick, as Discord's ``!model`` does. Every other kind shows the stored pick.

Counts the ``session/set_model`` requests and reads the posted header and marked
rows; no clock is involved.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from acp_runtime_helpers import _replying_send
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher, _dm, _press

from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.llm_helpers_parts.model_fallback import TURN_FALLBACK_ATTR
from kiro_crew.providers.acp import AcpProvider

_MODELS = [
    {"modelId": "old-model", "name": "Old Model"},
    {"modelId": "new-model", "name": "New Model"},
]
_OLD = ("Current model: Old Model", ["Old Model"])
_NEW = ("Current model: New Model", ["New Model"])
_AUTO = ("Current model: Auto (let the backend choose)", ["Auto (let the backend choose)"])


class _Running(FakeProvider):
    """A live session that reports the model it serves, as ``AcpProvider`` does."""

    def __init__(self) -> None:
        super().__init__(models=list(_MODELS))
        self.running = "old-model"

    async def _set_model(self, model_id: str) -> None:
        await super()._set_model(model_id)
        self.running = model_id

    @property
    def served_model(self) -> str:
        return self.running


async def _picker(d: Any, cli: Any) -> tuple[str, list[str]]:
    """Open ``/model`` and return its header line and the marked rows."""
    await d.handle_message(_dm("/model"))
    text, markup = cli.sent[-1]
    rows = [row[0]["text"] for row in markup["inline_keyboard"]]
    return text.split("\n", 1)[0], [r[2:] for r in rows if r.startswith("• ")]


async def _pick(d: Any, cli: Any, sess: Any, label: str, *, busy: bool = False) -> str:
    """Press *label* on a fresh ``/model`` picker, with a reply running if *busy*."""
    await d.handle_message(_dm("/model"))
    rows = cli.sent[-1][1]["inline_keyboard"]
    index = next(i for i, row in enumerate(rows) if row[0]["text"].endswith(label))
    sess._busy = busy  # a reply holds the session's semaphore
    await d.on_callback(_press(f"m:{index}"))
    sess._busy = False
    return cli.edits[-1][1]


def _running() -> tuple[Any, Any, Any]:
    d, cli, sess = _dispatcher({7})
    sess._gp = _Running()
    return d, cli, sess


def _refusing_provider() -> tuple[AcpProvider, AcpSessionHandle, MagicMock]:
    """A real AcpProvider over a real shared-runtime handle whose adapter refuses set_model."""
    rt = MagicMock()
    rt.is_alive.return_value = True
    rt.acp_backend = ACP_BACKEND_KIRO
    queue: asyncio.Queue = asyncio.Queue()
    rt.send_request = _replying_send(
        lambda _p: queue, error={"code": -32602, "message": "model not available"}
    )
    handle = AcpSessionHandle("sA", queue, rt)
    handle._turn_done.set()
    handle.store_session_config(
        {"models": {"currentModelId": "old-model", "availableModels": list(_MODELS)}}
    )
    handle._model = handle._resolved_model_id = "old-model"
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KIRO)
    provider._client = AcpSessionProvider(handle, rt)
    return provider, handle, rt


@pytest.mark.asyncio
async def test_a_pick_made_while_a_reply_runs_is_not_shown_as_current() -> None:
    d, cli, sess = _running()
    assert "keeps its current model" in await _pick(d, cli, sess, "New Model", busy=True)

    assert await _picker(d, cli) == _OLD
    assert sess._gp.set_models == []
    # The pick still waits for the next conversation.
    assert d._model_pref == {("direct", "7"): "new-model"}


@pytest.mark.asyncio
async def test_a_refused_live_switch_is_not_shown_as_current() -> None:
    d, cli, sess = _dispatcher({7})
    sess._gp, handle, rt = _refusing_provider()
    reply = await _pick(d, cli, sess, "New Model")
    assert reply.startswith("⚠️ Couldn't switch this conversation to new-model")
    assert sum(1 for c in rt.send_request.call_args_list if c.args[0] == "session/set_model") == 1

    assert await _picker(d, cli) == _OLD
    assert handle._model == "old-model"


@pytest.mark.asyncio
async def test_a_raised_live_switch_is_not_shown_as_current() -> None:
    d, cli, sess = _running()
    sess._gp.set_model_error = RuntimeError("adapter went away")
    reply = await _pick(d, cli, sess, "New Model")
    assert reply.startswith("⚠️ Couldn't switch this conversation to new-model (RuntimeError)")

    assert await _picker(d, cli) == _OLD
    assert sess._gp.running == "old-model"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pick", "busy", "served", "shown"),
    [
        ("New Model", False, None, _NEW),
        ("", False, None, _AUTO),
        ("Auto (let the backend choose)", False, None, _AUTO),
        ("New Model", True, "", _NEW),
        ("New Model", True, "profile/arn:old-model", _NEW),
    ],
    ids=["accepted-switch", "no-pick", "auto-pick", "no-served-model", "unadvertised-id"],
)
async def test_other_kinds_show_the_stored_pick(
    pick: str, busy: bool, served: str | None, shown: tuple[str, list[str]]
) -> None:
    d, cli, sess = _running()
    if pick:
        await _pick(d, cli, sess, pick, busy=busy)
    if served is not None:
        sess._gp.running = served

    assert await _picker(d, cli) == shown


@pytest.mark.asyncio
async def test_a_session_on_a_fallback_shows_the_stored_pick() -> None:
    d, cli, sess = _running()
    await _pick(d, cli, sess, "New Model", busy=True)
    setattr(sess._gp, TURN_FALLBACK_ATTR, ("new-model", "old-model"))

    assert await _picker(d, cli) == _NEW


@pytest.mark.asyncio
async def test_a_retiring_session_shows_the_stored_pick() -> None:
    """The account check flagged the session: the next message starts a fresh one on the pick."""
    d, cli, sess = _running()
    sess.retiring = True
    reply = await _pick(d, cli, sess, "New Model")
    assert reply == "✅ Model set to new-model — it applies to your next message."

    assert await _picker(d, cli) == _NEW


@pytest.mark.asyncio
async def test_a_resumed_session_picker_shows_the_route_pick() -> None:
    """A picker opened for a resumed session (``session_key=``) names the route's pick."""
    d, cli, sess = _running()
    d._model_pref[("direct", "7")] = "new-model"
    await d._handle_model(("direct", "7"), 7, "", session_key="resumed-key")
    text, markup = cli.sent[-1]
    marked = [r[0]["text"][2:] for r in markup["inline_keyboard"] if r[0]["text"].startswith("• ")]
    assert (text.split("\n", 1)[0], marked) == _NEW
