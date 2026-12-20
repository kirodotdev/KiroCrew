"""Discord ``!model`` names and marks the model the live session serves.

``_apply_model`` stores every pick for the next conversation, and when the live switch
cannot happen it says so ("this conversation keeps its current model", "Couldn't
switch this conversation"). The next ``!model`` must then name and mark the model the
session still runs, not the stored pick. An accepted switch, no pick, an Auto pick, a
session that reports no served model and a served id no advertised row names show
the stored pick as before.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from acp_runtime_helpers import _replying_send
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeProvider, _dispatcher, _inbound

from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.providers.acp import AcpProvider

_MODELS = [
    {"modelId": "old-model", "name": "Old Model"},
    {"modelId": "new-model", "name": "New Model"},
]
_OLD = ("Current model: **Old Model**", ["Old Model"])
_NEW = ("Current model: **New Model**", ["New Model"])
_AUTO = ("Current model: **Auto (let the backend choose)**", ["Auto (let the backend choose)"])


class _Running(FakeProvider):
    """A live session that reports the model it serves, as ``AcpProvider`` does."""

    def __init__(self, running: str = "old-model") -> None:
        super().__init__()
        self.models = list(_MODELS)
        self.running = running

    async def _set_model(self, model_id: str) -> None:
        await super()._set_model(model_id)
        self.running = model_id

    @property
    def served_model(self) -> str:
        return self.running


async def _picker(d: Any, cli: Any) -> tuple[str, list[str]]:
    await d.handle_message(_inbound("!model"))
    text, components = cli.sent[-1]
    buttons = [b["label"] for row in components or [] for b in row["components"]]
    return text.split("\n", 1)[0], [b[2:] for b in buttons if b.startswith("• ")]


def _refusing_provider() -> tuple[AcpProvider, AcpSessionHandle]:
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
    return provider, handle


@pytest.mark.asyncio
async def test_a_pick_made_while_a_reply_runs_is_not_shown_as_current() -> None:
    d, cli, sess = _dispatcher({"u1"})
    sess._gp = _Running()
    sess._busy = True
    await d.handle_message(_inbound("!model New Model"))
    assert "keeps its current model" in cli.sent[-1][0]
    sess._busy = False

    assert await _picker(d, cli) == _OLD
    assert sess._gp.running == "old-model"


@pytest.mark.asyncio
async def test_a_refused_live_switch_is_not_shown_as_current() -> None:
    d, cli, sess = _dispatcher({"u1"})
    sess._gp, handle = _refusing_provider()
    await d.handle_message(_inbound("!model New Model"))
    assert cli.sent[-1][0].startswith("⚠️ Couldn't switch this conversation to new-model")

    assert await _picker(d, cli) == _OLD
    assert handle._model == "old-model"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pick", "busy", "served", "shown"),
    [
        ("!model New Model", False, None, _NEW),
        ("", False, None, _AUTO),
        ("!model auto", False, None, _AUTO),
        ("!model New Model", True, "", _NEW),
        ("!model New Model", True, "profile/arn:old-model", _NEW),
    ],
    ids=["accepted-switch", "no-pick", "auto-pick", "no-served-model", "unadvertised-id"],
)
async def test_other_kinds_show_the_stored_pick(
    pick: str, busy: bool, served: str | None, shown: tuple[str, list[str]]
) -> None:
    d, cli, sess = _dispatcher({"u1"})
    sess._gp = _Running()
    sess._busy = busy
    if pick:
        await d.handle_message(_inbound(pick))
    sess._busy = False
    if served is not None:
        sess._gp.running = served

    assert await _picker(d, cli) == shown
