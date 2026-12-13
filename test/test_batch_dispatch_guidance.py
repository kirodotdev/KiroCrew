"""A batch ``work_dispatch`` carries worker guidance as the one-item dispatch does.

The tool forwards ``guidance``; the gateway judges it once for the batch's one agent
before any item exists, so a refusal creates nothing and every created item records
the same guidance. A batch without guidance is unchanged.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import work_ledger as wl
from kiro_crew import worker_guidance as wg
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.mcp_dashboard_dispatch_batch import run_work_dispatch_batch

#: The batch route exists only with the runtime fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CONDUCTOR = "chat-batch-guidance-lead"
_ACCEPT = {"kind": "human_approval"}
_BODY = "Run the tests."


@pytest.fixture(autouse=True)
def _gateway(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    mp = _floor_monkeypatch
    home = tmp_path / "home"
    home.mkdir()
    mp.setenv("KIROCREW_HOME", str(home))

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    mp.setattr(routes, "_recognize_session", _recognized)
    mp.setattr(routes, "_is_restricted_session", lambda *a: False)
    mp.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    mp.setattr(routes, "caller_admission_with_route", lambda state, sk: ("", None, None, False))
    mp.setattr(routes.crew_log_emit, "enabled", lambda: True)
    mp.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    mp.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    mp.setattr(batch, "scope_fence", lambda key: (None, ""))
    # Only the creates are under test: the starts never run.
    mp.setattr(batch, "spawn", lambda coro: coro.close())
    (home / "workers").mkdir()
    text = f"---\nname: test-writer\ndescription: Writes tests.\n---\n{_BODY}\n"
    (home / "workers" / "test-writer.md").write_text(text, encoding="utf-8")
    return home


@pytest.fixture
def on(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(wg, "enabled", lambda cfg=None: True)


def _post(path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    app = web.Application()
    state = MagicMock()
    state.get_slot = MagicMock(return_value=None)
    state._slots = {}
    app["state"] = state
    req = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": CONDUCTOR})
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    handler = (
        routes.api_work_dispatch_batch
        if path.endswith("/dispatch")
        else routes.api_work_ledger_record
    )
    resp = asyncio.run(handler(req))
    return resp.status, json.loads(resp.text)


def _dispatch(settings: dict[str, Any] | None, **extra: Any) -> tuple[int, dict[str, Any]]:
    assert _post("/api/work-ledger/record", {"action": "goal", "goal": "g"})[0] == 200
    if settings is not None:
        wl.set_worker_guidance(CONDUCTOR, settings)
    body = {
        "title": "w {{n}}",
        "acceptance": _ACCEPT,
        "agent": "kirocrew-worker",
        "seed": "do {{n}}",
        "items": [{"n": "1"}, {"n": "2"}, {"n": "3"}],
        **extra,
    }
    return _post("/api/work-ledger/dispatch", body)


def _guidance_names() -> list[str | None]:
    items = wl.list_work_items(CONDUCTOR)
    return [(item.guidance or {}).get("name") for item in items]


def test_a_named_guidance_reaches_every_item(on: None) -> None:
    status, body = _dispatch({"allowed": ["test-writer"], "default": ""}, guidance="test-writer")
    assert status == 200 and body["created"] == 3, body
    assert _guidance_names() == ["test-writer"] * 3
    digest = wl.list_work_items(CONDUCTOR)[0].guidance["hash"]
    assert wg.kept_body(digest) == _BODY


def test_the_chats_default_guidance_reaches_every_item(on: None) -> None:
    status, body = _dispatch({"allowed": ["test-writer"], "default": "test-writer"})
    assert status == 200 and body["created"] == 3, body
    assert _guidance_names() == ["test-writer"] * 3


def test_a_refused_guidance_creates_nothing(on: None) -> None:
    status, body = _dispatch({"allowed": [], "default": ""}, guidance="test-writer")
    assert (status, body["code"]) == (409, wg.CODE_NOT_ALLOWED)
    assert wl.list_work_items(CONDUCTOR) == []
    assert not (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).exists()


def test_guidance_for_another_agent_creates_nothing(on: None) -> None:
    """The guidance is checked against the agent the batch's workers run."""
    status, body = _dispatch(
        {"allowed": ["test-writer"], "default": ""}, agent="other-agent", guidance="test-writer"
    )
    assert (status, body["code"]) == (409, wg.CODE_WRONG_AGENT)
    assert wl.list_work_items(CONDUCTOR) == []


def test_guidance_with_its_preview_off_creates_nothing() -> None:
    status, body = _dispatch(None, guidance="test-writer")
    assert (status, body["code"]) == (409, wg.CODE_PREVIEW_OFF)
    assert wl.list_work_items(CONDUCTOR) == []


@pytest.mark.parametrize("preview", [True, False])
def test_a_batch_without_guidance_is_unchanged(
    preview: bool, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    _floor_monkeypatch.setattr(wg, "enabled", lambda cfg=None: preview)
    status, body = _dispatch(None)
    assert status == 200 and body["created"] == 3, body
    assert _guidance_names() == [None] * 3


@pytest.mark.parametrize("given", [{"guidance": "test-writer"}, {}])
def test_the_tool_forwards_guidance_only_when_given(given: dict[str, Any]) -> None:
    ctx = MagicMock()
    ctx.client.post = MagicMock(return_value={"created": 1, "batch_id": "b_1"})
    args = {"title": "t", "acceptance": _ACCEPT, "agent": "a", "seed": "s", "items": [{}]}
    run_work_dispatch_batch({**args, **given}, ctx)
    sent = ctx.client.post.call_args.args[1]
    assert sent.get("guidance") == given.get("guidance")
