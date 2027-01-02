"""A batch ``work_dispatch`` carries worker guidance as the one-item dispatch does.

The tool forwards ``guidance``; the gateway judges it once for the batch's one agent
before any item exists, so a refusal creates nothing and every created item records
the same guidance. A batch without guidance is unchanged. Each case runs the
one-item dispatch (``POST /api/work-ledger/record``, ``action: create``) for the
same input under another conductor and expects the same answer.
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
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dispatch_batch_tool_fabric import run_work_dispatch_batch

#: The batch route exists only with the runtime fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CONDUCTOR = "chat-batch-guidance-lead"
#: The conductor the one-item dispatch of each case runs under.
ONE_ITEM = "chat-batch-guidance-one"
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
    mp.setattr(fabric, "on_work_recorded_together", lambda unit, entries: True)
    mp.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    # Only the creates are under test: the starts never run.
    mp.setattr(batch, "spawn", lambda coro, *_a, **_k: coro.close())
    (home / "workers").mkdir()
    text = f"---\nname: test-writer\ndescription: Writes tests.\n---\n{_BODY}\n"
    (home / "workers" / "test-writer.md").write_text(text, encoding="utf-8")
    return home


@pytest.fixture
def on(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(wg, "enabled", lambda: True)


def _post(path: str, body: dict[str, Any], key: str = CONDUCTOR) -> tuple[int, dict[str, Any]]:
    app = web.Application()
    state = MagicMock()
    state.get_slot = MagicMock(return_value=None)
    state._slots = {}
    app["state"] = state
    req = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": key})
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    handler = (
        routes.api_work_dispatch_batch
        if path.endswith("/dispatch")
        else routes.api_work_ledger_record
    )
    resp = asyncio.run(handler(req))
    return resp.status, json.loads(resp.text)


def _answer(status: int, body: dict[str, Any]) -> tuple[int, str | None]:
    return status, body.get("code") if status != 200 else None


def _one_item(agent: str, guidance: str | None) -> tuple[int, str | None]:
    """Main's one-item dispatch of the same input: its status and refusal code."""
    assert _post("/api/work-ledger/record", {"action": "goal", "goal": "g"}, ONE_ITEM)[0] == 200
    body = {
        "action": "create",
        "title": "w",
        "acceptance": _ACCEPT,
        "dispatch": True,
        "worker_agent": agent,
        "worker_agent_kind": "template",
        **({"guidance": guidance} if guidance is not None else {}),
    }
    return _answer(*_post("/api/work-ledger/record", body, ONE_ITEM))


def _dispatch(**extra: Any) -> tuple[int, dict[str, Any]]:
    """The batch dispatch; it asserts first that it answers as the one-item one does."""
    one = _one_item(extra.get("agent", "kirocrew-worker"), extra.get("guidance"))
    assert _post("/api/work-ledger/record", {"action": "goal", "goal": "g"})[0] == 200
    body = {
        "title": "w {{n}}",
        "acceptance": _ACCEPT,
        "agent": "kirocrew-worker",
        "seed": "do {{n}}",
        "items": [{"n": "1"}, {"n": "2"}, {"n": "3"}],
        **extra,
    }
    status, answer = _post("/api/work-ledger/dispatch", body)
    assert _answer(status, answer) == one, (one, status, answer)
    return status, answer


def _guidance_names() -> list[str | None]:
    items = wl.list_work_items(CONDUCTOR)
    return [(item.guidance or {}).get("name") for item in items]


def test_a_named_guidance_reaches_every_item(on: None) -> None:
    status, body = _dispatch(guidance="test-writer")
    assert status == 200 and body["created"] == 3, body
    assert _guidance_names() == ["test-writer"] * 3
    digest = wl.list_work_items(CONDUCTOR)[0].guidance["hash"]
    assert wg.kept_body(digest) == _BODY


def test_an_unknown_guidance_creates_nothing(on: None) -> None:
    status, body = _dispatch(guidance="gone")
    assert (status, body["code"]) == (409, wg.CODE_UNRESOLVED)
    assert wl.list_work_items(CONDUCTOR) == []
    assert not (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).exists()


def test_guidance_for_another_agent_creates_nothing(on: None) -> None:
    """The guidance is checked against the agent the batch's workers run."""
    status, body = _dispatch(agent="other-agent", guidance="test-writer")
    assert (status, body["code"]) == (409, wg.CODE_WRONG_AGENT)
    assert wl.list_work_items(CONDUCTOR) == []


def test_guidance_in_an_lts_build_creates_nothing(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(wg, "enabled", lambda: False)
    status, body = _dispatch(guidance="test-writer")
    assert (status, body["code"]) == (409, wg.CODE_LTS_OFF)
    assert wl.list_work_items(CONDUCTOR) == []


@pytest.mark.parametrize("offered", [True, False])
def test_a_batch_without_guidance_is_unchanged(
    offered: bool, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    _floor_monkeypatch.setattr(wg, "enabled", lambda: offered)
    status, body = _dispatch()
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
