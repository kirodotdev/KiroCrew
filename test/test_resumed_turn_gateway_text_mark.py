"""A resumed turn keeps the gateway-text mark the turn went out with.

A turn that ends ``memory_unavailable`` never sent its prompt, so Resume sends the
turn's own text again. A heartbeat prompt kept across a restart, which the person
sends again with its words unchanged, keeps the mark saying its text is the
gateway's: the turn is the person's, and its text goes out as injected context, so a
picture it names stays a path. Regenerate re-runs that turn the same way, and when
the re-run fails before its prompt was sent, Resume sends the text as context too,
also when the resend fails again. The person's own words, failed and resumed, still
attach their picture.

Each test drives the real heartbeat egress, the real restart, queue edit and drain,
and the real regenerate and continue endpoints into the real ``_run_chat``, with a
client faked at ``stream`` and ``stream_command`` and the memory binding refused
while a failing turn prepares, and runs the real prompt builder over the text each
turn sent.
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
from kiro_crew.dashboard import chat, chat_runner
from kiro_crew.dashboard.chat_api.prompt_queue import api_chat_slot_queue_edit
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
#: The queue entry's and row's meta key, spelled out: the durable queue file keeps it.
_MARK = "textInjected"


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

    Every turn the client streams is answered, so no empty reply is retried as a
    turn of its own.
    """
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    slot = _slot("chat-0")
    state._slots[slot.key] = slot

    def _answer(*_args: Any, **_kwargs: Any) -> Any:
        reply = LLMEvent(kind=EVENT_TEXT_CHUNK, text="The diff is fine.")
        return _async_iter([reply, _complete()])

    client.stream = MagicMock(side_effect=_answer)
    client.stream_command = MagicMock(side_effect=_answer)
    # Synchronous hooks a turn installs; an AsyncMock would answer each with a coroutine.
    client.set_mcp_consent_hook = MagicMock()
    client.set_mcp_report_changed_hook = MagicMock()
    return state, client, slot


class _MemoryBinding:
    """The real agent binding, refused while ``refused`` is set, as a busy memory pool
    refuses it while a turn prepares its prompt."""

    def __init__(self) -> None:
        self.refused = False
        self._real = chat_runner.resolve_agent_bindings

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.refused:
            raise UnknownMemoryStore("the memory pool was busy")
        return self._real(*args, **kwargs)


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


def _restart(slot: Any) -> dict:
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
    return restored


async def _drain(state: Any, slot: Any) -> None:
    assert await queue_drain._start_next_queued_turn(state, slot) is True
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


async def _press(http: TestClient, slot: Any, verb: str) -> None:
    """The dashboard's Regenerate or Resume button, and the turn it starts."""
    resp = await http.post(f"/api/chat/slots/{slot.key}/{verb}")
    assert resp.status == 200, await resp.json()
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


async def _failed_turn(
    state: Any, slot: Any, http: TestClient, case: str, text: str, binding: _MemoryBinding
) -> None:
    """The turn that ends ``memory_unavailable``, started the way *case* names.

    A kept prompt is queued behind a running turn, kept across a restart and sent
    again by the person with its words unchanged; its first run is answered and its
    regenerate fails. The person's own prompt fails on its first run.
    """
    slot._turn_admission_reserved = True
    if case == "kept-heartbeat-prompt":
        await _deliver_heartbeat(state, slot, text)
    else:
        # The person's own words, queued behind the running turn as a send queues them.
        slot.queue_append(text, directive_user_origin=True, directive_owner_origin=True)
    if case == "persons-prompt":
        slot._turn_admission_reserved = False
        binding.refused = True
        await _drain(state, slot)
        return
    kept = _restart(slot)
    resp = await http.patch(
        f"/api/chat/slots/{slot.key}/queue/{kept['id']}", json={"content": kept["content"]}
    )
    assert resp.status == 200, await resp.json()
    slot._turn_admission_reserved = False
    await _drain(state, slot)
    binding.refused = True
    await _press(http, slot, "regenerate")


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize(
    ("case", "failures", "blocks"),
    [
        ("kept-heartbeat-prompt", 1, ["text"]),
        ("kept-heartbeat-prompt", 2, ["text"]),
        ("persons-kept-words", 1, ["text", "image"]),
        ("persons-prompt", 1, ["text", "image"]),
    ],
    ids=[
        "kept-heartbeat-prompt",
        "kept-heartbeat-prompt-whose-resend-fails-too",
        "persons-kept-words",
        "persons-prompt",
    ],
)
@pytest.mark.asyncio
async def test_a_resumed_turn_keeps_the_gateway_text_mark_it_went_out_with(
    tmp_path, case, failures, blocks
):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    binding = _MemoryBinding()
    app = _make_app(state)
    app.router.add_patch("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_edit)
    app.router.add_post("/api/chat/slots/{slot}/continue", chat.api_chat_slot_continue)
    gateways_words = case == "kept-heartbeat-prompt"
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "resolve_agent_bindings", new=binding),
    ):
        async with TestClient(TestServer(app)) as http:
            text = f"The diff is drawn in {shot.as_posix()} now."
            await _failed_turn(state, slot, http, case, text, binding)
            for resend in range(1, failures + 1):
                record = slot._unsent_resends
                assert record is not None, "the failed turn left its text for Resume"
                assert (record[2].get(_MARK) is True) is gateways_words
                # Each resend but the last fails the same way before its prompt is sent.
                binding.refused = resend < failures
                await _press(http, slot, "continue")

    *_earlier, resent = _sent(client)
    assert _blocks(resent) == blocks
    assert shot.as_posix() in resent
    # Each resend lands as a replay row, which keeps the mark its queue entry carried.
    replays = [m for m in slot.messages if (m.get("meta") or {}).get("injectKind") == "user_replay"]
    assert len(replays) == failures
    assert all((row["meta"].get(_MARK) is True) is gateways_words for row in replays)
