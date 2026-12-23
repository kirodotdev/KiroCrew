"""A sign-in its agent has to hold goes to no folder someone else can open.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, section 4, "Sign-ins stay on the
server".
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from test_kirocrew_server_folder_two_people import _Chat, chat  # noqa: F401 - a fixture

from kiro_crew.kirocrew_server.pools import held_sign_ins
from kiro_crew.kirocrew_server.pools.disabled_members import ACTION_LEASE_STOP
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent

_HELD = {"ANTHROPIC_API_KEY": "sk-ada-held", "HTTPS_PROXY": "http://proxy.corp.example"}


async def _sign_in(chat: _Chat, env: dict[str, str]) -> None:  # noqa: F811
    status, body, _ = await chat.w.ada.request(
        "PUT", "/api/v1/me/harness-sign-ins/claude", json_body={"env": env}
    )
    assert status == 200, body


async def _share(chat: _Chat, *emails: str) -> None:  # noqa: F811
    folder = chat.w.ctx.store.folder_for_lease(chat.lease)
    assert folder is not None
    status, body, _ = await chat.w.ada.request(
        "PUT",
        f"/api/v1/folders/{folder.id}/shares",
        json_body={"shares": [{"type": "email", "id": e} for e in emails]},
    )
    assert status == 200, body


def _stops(chat: _Chat) -> list[dict[str, Any]]:  # noqa: F811
    rows = chat.w.ctx.store._all(
        "SELECT * FROM runner_work WHERE action = ? ORDER BY id", (ACTION_LEASE_STOP,)
    )
    return [json.loads(r["payload_json"]) for r in rows]


@pytest.mark.asyncio
async def test_a_shared_folder_refuses_it_and_says_why(chat: _Chat) -> None:  # noqa: F811
    await _sign_in(chat, _HELD)
    ada, bea = chat.computer("ada"), chat.computer("bea")
    told = (await ada.answer(ada.ask("initialize")))["error"]["message"]
    assert "HTTPS_PROXY" in told and "shared folder" in told
    assert "sk-ada-held" not in told and "ANTHROPIC_API_KEY" not in told
    assert chat.key not in chat.host.sessions
    # Another person's sign-in there stays on the server, and works.
    await bea.open()
    await bea.say("one")
    assert bea.heard() == ["re:one"]


@pytest.mark.asyncio
async def test_sharing_a_folder_stops_the_agent_that_holds_one(chat: _Chat) -> None:  # noqa: F811
    await _share(chat)
    await _sign_in(chat, _HELD)
    ada = chat.computer("ada")
    await ada.open()
    await ada.say("one")
    session = chat.host.sessions[chat.key]
    running = session.proc
    assert session.env == _HELD and running is not None and running.returncode is None
    asked = ada.prompt("slow two")

    await _share(chat, "bea@corp.example")
    [stop] = _stops(chat)
    runner = SimpleNamespace(_hosts={chat.lease: chat.host})
    await RunnerAgent._stop_for(runner, chat.lease, stop, None)  # type: ignore[arg-type]
    assert running.returncode is not None and session.env == {}
    # The turn it cut ends for whoever waits on it, and the next one says why.
    assert "error" in await ada.answer(asked)
    assert "HTTPS_PROXY" in (await ada.answer(ada.prompt("three")))["error"]["message"]
    # Shared with one more, there is nothing left to stop.
    await _share(chat, "bea@corp.example", "cy@corp.example")
    assert len(_stops(chat)) == 1


@pytest.mark.asyncio
async def test_an_agent_that_holds_none_goes_on_when_a_folder_is_shared(
    chat: _Chat,  # noqa: F811
) -> None:
    await _share(chat)
    ada = chat.computer("ada")
    await ada.open()
    await ada.say("one")
    running = chat.host.sessions[chat.key].proc
    await chat.host.stop_held()
    assert running is not None and running.returncode is None


def test_an_agent_that_can_only_hold_its_sign_in_is_named_as_such() -> None:
    told = held_sign_ins.refusal("strands", {"OPENAI_API_KEY": "sk-1"})
    assert "can't run in a shared folder yet" in told and "sk-1" not in told
