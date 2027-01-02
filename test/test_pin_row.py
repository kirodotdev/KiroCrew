"""``pin_row``: the list row a chat's own pick is another spelling of.

The selection-capabilities read names it only when the pick applies to this harness
(``model_scope.pin_applies``) and the wire's fold (``resolve_pin_spelling``) finds a row
in the live session's list, else in the list the harness last advertised.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import model_registry
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard.chat_handlers import api_chat_slot_selection_capabilities
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.providers.acp import AcpProvider

ROW = "claude-opus-4.6"


def _live(backend: str, *advertised: str) -> MagicMock:
    provider = MagicMock(spec=AcpProvider)
    provider.capabilities = SimpleNamespace(backend=backend)
    provider.supports_effort.return_value = False
    provider.ultracode_enabled.return_value = None
    provider.fast_mode_enabled.return_value = None
    provider.auto_mode_enabled.return_value = None
    provider.available_models = MagicMock(return_value=[{"modelId": m} for m in advertised])
    return provider


# case, backend, pick, live session list (None = no session), cached lists, row
CASES = [
    ("another spelling, live list", "kiro", "kiro::" + ROW, [ROW, "auto"], {}, ROW),
    ("another spelling, cached list", "kiro", "kiro::" + ROW, None, {"acp": [ROW]}, ROW),
    (
        "dashed spelling, cached list",
        "kiro",
        ROW,
        None,
        {"acp": ["claude-opus-4-6"]},
        "claude-opus-4-6",
    ),
    ("not listed, live", "kiro", ROW, ["claude-opus-4.7", "auto"], {"acp": [ROW]}, None),
    ("not listed, cached", "kiro", ROW, None, {"acp": ["auto", "claude-sonnet-4.6"]}, None),
    ("nothing listed", "kiro", ROW, None, {"acp": []}, None),
    (
        "another harness's pick",
        "claude",
        "gpt-5.6-sol",
        None,
        {"claude_code": ["claude-opus-4-8"], "codex": ["gpt-5.6-sol"]},
        None,
    ),
    ("no pick", "kiro", "", None, {"acp": [ROW]}, None),
    (
        "bare opus, live list with 4.8 and 5.5",
        "claude",
        "opus",
        ["global.anthropic.claude-opus-4-8[1m]", "global.anthropic.claude-opus-5-5[1m]"],
        {},
        "global.anthropic.claude-opus-5-5[1m]",
    ),
    (
        "bare opus, no live list, cached 4.8 and 5.5",
        "claude",
        "opus",
        None,
        {
            "claude_code": [
                "global.anthropic.claude-opus-4-8[1m]",
                "global.anthropic.claude-opus-5-5[1m]",
            ]
        },
        "global.anthropic.claude-opus-5-5[1m]",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "backend", "pick", "live", "cached", "row"), CASES, ids=[c[0] for c in CASES]
)
async def test_pin_row_exists_only_for_a_listed_pick(
    monkeypatch, case, backend, pick, live, cached, row
):
    monkeypatch.setattr(
        chat_handlers.KiroCrewConfig,
        "load",
        lambda: SimpleNamespace(
            agent=SimpleNamespace(acp_backend=backend, member_acp_backend=backend), agents={}
        ),
    )
    monkeypatch.setattr(chat_handlers, "resolve_effective_model", lambda *_a, **_k: "")
    monkeypatch.setattr(
        chat_handlers, "_configured_backend_for_slot", AsyncMock(return_value=backend)
    )
    for namespace, ids in cached.items():
        monkeypatch.setitem(model_registry._ADVERTISED_MODELS, namespace, list(ids))
    slot = _ChatSlot("test")
    slot.model = pick
    state = MagicMock(spec=DashboardState)
    state._slots = {slot.key: slot}
    provider = None if live is None else _live(backend, *live)
    state.sessions = MagicMock(reset=AsyncMock(), get_provider=MagicMock(return_value=provider))
    app = web.Application()
    app["state"] = state
    app.router.add_get(
        "/api/chat/slots/{slot}/selection-capabilities", api_chat_slot_selection_capabilities
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/chat/slots/test/selection-capabilities")
        assert resp.status == 200
        data = await resp.json()

    assert data.get("pin_row") == (None if row is None else {"pin": pick, "row": row})
