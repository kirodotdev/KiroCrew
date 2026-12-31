"""A regenerated heartbeat prompt keeps the gateway-text mark it had on its first run.

A heartbeat prompt queued behind a running turn is kept across a restart without its
kind, so it drains as a user row that keeps the mark saying its text is the
gateway's. That first run takes the text as the gateway's, not as words the person
typed, and sends it as injected context, so a picture it names stays a path.
Regenerate on its answer re-runs it the same way. The heartbeat prompt's own
``inject`` row re-runs as the gateway's text too, and the person's own words, kept
across a restart the same way, re-run as theirs, with their picture attached. A kept
prompt the person sends again with its words unchanged keeps the mark and is theirs,
on its first run and on the regenerate.

Each test drives the real heartbeat egress, the real restart and drain, and the real
regenerate endpoint into the real ``_run_chat``, with a client faked at ``stream`` and
``stream_command``, and runs the real prompt builder over the text each turn sent.
"""

from __future__ import annotations

import asyncio
import base64
import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _async_iter, _complete, _quiet_sel, _runner_state, _slot
from chat_test_helpers import _make_app

from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.acp.types import EVENT_TEXT_CHUNK

# The handlers and the gateway load before any test patches a runner seam: each binds
# those seams by name when it loads, and a load inside a patch would keep the stand-in
# after the patch ends.
from kiro_crew.dashboard import chat, chat_regenerate, chat_runner
from kiro_crew.dashboard.chat_api.prompt_queue import api_chat_slot_queue_edit
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
#: The row meta key the drain writes, spelled out: the durable queue file keeps it.
_MARK = "textInjected"
_REAL_RUN_CHAT = chat_runner._run_chat


def _picture(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "shots" / "shot.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_PNG)
    return path


def _context_builder(tmp_path: pathlib.Path) -> Any:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _chat(tmp_path: pathlib.Path) -> tuple[Any, Any, Any]:
    """A dashboard state, its faked client and an idle chat the endpoints can reach.

    Every turn the client streams is answered, so a regenerate has a reply to
    replace and no empty reply is retried as a turn of its own.
    """
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    slot = _slot("chat-0")
    state._slots[slot.key] = slot

    def _answer(*_args: Any, **_kwargs: Any) -> Any:
        reply = LLMEvent(kind=EVENT_TEXT_CHUNK, text="Both are answered.")
        return _async_iter([reply, _complete()])

    client.stream = MagicMock(side_effect=_answer)
    client.stream_command = MagicMock(side_effect=_answer)
    # Synchronous hooks a turn installs; an AsyncMock would answer each with a coroutine.
    client.set_mcp_consent_hook = MagicMock()
    client.set_mcp_report_changed_hook = MagicMock()
    return state, client, slot


def _sent(client: Any) -> list[str]:
    return [call.args[0] for call in client.stream.call_args_list]


def _blocks(prompt: str) -> list[str]:
    return [block["type"] for block in build_prompt_blocks(prompt)]


async def _deliver_heartbeat(state: Any, slot: Any, result: str) -> None:
    """The heartbeat's ``prompt:dashboard:<slot>`` delivery, through the real egress."""
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch.dashboard_state = state
    orch.slack = None
    orch._owner_id = None
    with patch.object(state, "resolve_slot", return_value=slot):
        await orch._deliver_result("Heartbeat", "CR check", result, "prompt:dashboard:chat-0")


def _restart(slot: Any) -> None:
    """The slot's queue written and read back as a restart does; the card is sent."""
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_SEND_CHOSEN_KEY,
        sanitize_restored_queue,
    )

    on_disk = json.loads(json.dumps(slot.durable_queue_entries()))
    slot._queue[:] = sanitize_restored_queue(on_disk)
    [restored] = slot._queue
    assert restored["kind"] == "", "a restart keeps no kind"
    # The person pressing Send on the restored card (``chat_api.turn_stop``).
    restored[RESTORED_SEND_CHOSEN_KEY] = True


async def _first_run(state: Any, slot: Any, case: str, text: str) -> None:
    """The turn whose answer is regenerated, started the way *case* names."""
    if case == "heartbeat-inject-row":
        await _deliver_heartbeat(state, slot, text)
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
        return
    slot._turn_admission_reserved = True
    if case == "kept-heartbeat-prompt":
        await _deliver_heartbeat(state, slot, text)
    else:
        # The person's own words, queued behind the running turn as a send queues them.
        slot.queue_append(text, directive_user_origin=True, directive_owner_origin=True)
    _restart(slot)
    slot._turn_admission_reserved = False
    assert await queue_drain._start_next_queued_turn(state, slot) is True
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


def _opener_row(slot: Any) -> dict:
    """The one row that opened the regenerated turn."""
    [row] = [m for m in slot.messages if m.get("role") in ("user", "inject")]
    return row


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize(
    ("case", "persons_words", "blocks"),
    [
        ("kept-heartbeat-prompt", False, ["text"]),
        ("heartbeat-inject-row", False, ["text"]),
        ("persons-kept-words", True, ["text", "image"]),
    ],
    ids=["kept-heartbeat-prompt", "heartbeat-inject-row", "persons-kept-words"],
)
@pytest.mark.asyncio
async def test_a_regenerated_heartbeat_prompt_keeps_the_gateway_text_mark_of_its_first_run(
    tmp_path, case, persons_words, blocks
):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    runs: list[dict[str, Any]] = []

    async def _recording_run_chat(*args: Any, **kwargs: Any) -> None:
        # The real turn, with the keywords each start handed it written down.
        runs.append(kwargs)
        await _REAL_RUN_CHAT(*args, **kwargs)

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        # The heartbeat egress, the drain and Regenerate each start a turn by its own name.
        patch.object(chat, "_run_chat", new=_recording_run_chat),
        patch.object(chat_runner, "_run_chat", new=_recording_run_chat),
        patch.object(chat_regenerate, "_run_chat", new=_recording_run_chat),
    ):
        await _first_run(state, slot, case, f"The diff is drawn in {shot.as_posix()} now.")
        marked = (_opener_row(slot).get("meta") or {}).get(_MARK) is True
        async with TestClient(TestServer(_make_app(state))) as http:
            resp = await http.post(f"/api/chat/slots/{slot.key}/regenerate")
            body = await resp.json()
            assert resp.status == 200, body
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    first, regenerated = runs
    assert marked is (case == "kept-heartbeat-prompt")
    # The regenerate takes the text as the person's only when the person wrote it.
    assert regenerated.get("_text_injected", False) is not persons_words
    # Every case's first run had no person's authority over session directives, the
    # person's own card included (a restart handed it back), and neither has its regenerate.
    assert first.get("_directive_user_origin", False) is False
    assert regenerated["_directive_user_origin"] is False
    _, regenerated_prompt = _sent(client)
    assert _blocks(regenerated_prompt) == blocks
    assert shot.as_posix() in regenerated_prompt


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_kept_heartbeat_prompt_sent_again_unchanged_regenerates_as_its_first_run(tmp_path):
    """The person saves the kept card again with its own words, then sends it.

    The words are still the gateway's, so the row keeps the mark, and the edit makes
    the turn the person's. Regenerate re-runs it the same way: theirs, as context.
    """
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    runs: list[dict[str, Any]] = []

    async def _recording_run_chat(*args: Any, **kwargs: Any) -> None:
        runs.append(kwargs)
        await _REAL_RUN_CHAT(*args, **kwargs)

    app = _make_app(state)
    app.router.add_patch("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_edit)
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat, "_run_chat", new=_recording_run_chat),
        patch.object(chat_runner, "_run_chat", new=_recording_run_chat),
        patch.object(chat_regenerate, "_run_chat", new=_recording_run_chat),
    ):
        slot._turn_admission_reserved = True
        await _deliver_heartbeat(state, slot, f"The diff is drawn in {shot.as_posix()} now.")
        _restart(slot)
        [kept] = slot._queue
        async with TestClient(TestServer(app)) as http:
            resp = await http.patch(
                f"/api/chat/slots/{slot.key}/queue/{kept['id']}", json={"content": kept["content"]}
            )
            assert resp.status == 200, await resp.json()
            slot._turn_admission_reserved = False
            assert await queue_drain._start_next_queued_turn(state, slot) is True
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
            assert (_opener_row(slot).get("meta") or {}).get(_MARK) is True
            resp = await http.post(f"/api/chat/slots/{slot.key}/regenerate")
            assert resp.status == 200, await resp.json()
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    first, regenerated = runs
    assert first.get("_directive_user_origin", False) is True
    assert regenerated["_directive_user_origin"] is True
    assert regenerated["_text_injected"] is True
    _, regenerated_prompt = _sent(client)
    assert _blocks(regenerated_prompt) == ["text"]
    assert shot.as_posix() in regenerated_prompt
